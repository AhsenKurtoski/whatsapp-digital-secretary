import { createHash } from "node:crypto";

// Outbound: the same text to the same recipient is suppressed for 45 seconds.
const OUTBOUND_DUPLICATE_WINDOW_MS = 45_000;
// Inbound: an admitted message stays "pending" while the gateway runs or
// queues its first copy. Pending duplicates are silent for up to two minutes,
// so a slow queue cannot leak a second model call. Once the first turn has been
// answered, an identical copy is suppressed for a short grace period; after
// that the user can deliberately send the same text again.
const INBOUND_PENDING_WINDOW_MS = 120_000;
const INBOUND_ANSWERED_WINDOW_MS = 15_000;
// Outbound pacing: WhatsApp reads a burst of messages as spam. One reply per
// turn is normal, so these limits only stop a runaway loop; a failed send is
// not counted, otherwise a retry would be cancelled as "too soon".
const OUTBOUND_MIN_GAP_MS = 1_200;
const OUTBOUND_MAX_PER_MINUTE = 8;
const OUTBOUND_MAX_PER_HOUR = 30;
// Il messaggio di cortesia dopo un errore tecnico è una rete di sicurezza, non
// una risposta normale: al massimo uno ogni mezz'ora per destinatario. Senza
// questo limite un avvio del gateway con più errori diventava una raffica di
// scuse identiche, cioè esattamente ciò che il guard dovrebbe impedire.
const FALLBACK_COOLDOWN_MS = 30 * 60_000;
// Oltre questa lunghezza un testo con dettagli tecnici contiene anche contenuto
// reale: sostituirlo con una frase fissa cancellerebbe la risposta al cliente, 
// quindi viene annullato e registrato invece di essere riscritto.
const MIXED_TECHNICAL_LIMIT = 320;
const MAX_OUTBOUND_TRACKED = 200;
const MAX_INBOUND_TRACKED = 500;

const recentReplies = new Map();
const recentInbound = new Map();
const recentSends = new Map();
const recentFallback = new Map();

export function normalize(text) {
  return String(text || "").replace(/\s+/g, " ").trim().toLowerCase();
}

export function fingerprint(text) {
  return createHash("sha256").update(String(text)).digest("hex").slice(0, 16);
}

function messageText(message) {
  if (typeof message?.content === "string") return message.content;
  if (Array.isArray(message?.content)) {
    return message.content
      .map((part) => typeof part === "string" ? part : part?.text || "")
      .join(" ");
  }
  return "";
}

/**
 * A model failure can surface as a "successful" webchat turn with an empty
 * assistant message. Treat that as a failed run so the pending key is released
 * and the user's retry is not mistaken for a duplicate.
 */
export function isFailedAgentRun(event) {
  const messages = Array.isArray(event?.messages) ? event.messages : [];
  const last = messages[messages.length - 1];
  const lastRole = String(last?.role || "").toLowerCase();
  return event?.success === false
    || Boolean(event?.error)
    || (lastRole === "assistant" && !messageText(last).trim());
}

function trimOldest(map, max, timestampOf) {
  if (map.size <= max) return;
  const oldest = [...map.entries()].sort((a, b) => timestampOf(a[1]) - timestampOf(b[1]))[0];
  if (oldest) map.delete(oldest[0]);
}

export function shouldSuppressDuplicate(to, text, now = Date.now()) {
  const recipient = String(to || "").trim().toLowerCase();
  const body = normalize(text);
  if (!recipient || !body) return false;
  const previous = recentReplies.get(recipient);
  if (previous && previous.body === body && now - previous.at < OUTBOUND_DUPLICATE_WINDOW_MS) {
    previous.hits += 1;
    return true;
  }
  recentReplies.set(recipient, { body, at: now, hits: 0 });
  trimOldest(recentReplies, MAX_OUTBOUND_TRACKED, (value) => value.at);
  return false;
}

/**
 * Return true for a duplicate inbound message that must not reach the agent.
 *
 * The key includes sender, conversation and a hash of the normalized body.
 * A missing sender is deliberately never suppressed: it is safer to answer
 * than to drop a message from an unknown identity.
 */
export function shouldSuppressDuplicateInbound(event, now = Date.now()) {
  const sender = String(event?.senderId || event?.sender || "").trim().toLowerCase();
  const body = normalize(event?.content ?? event?.body);
  if (!sender || !body) return false;
  const scope = String(event?.sessionKey || event?.threadId || event?.channel || "").trim().toLowerCase();
  const key = `${scope}|${sender}|${fingerprint(body)}`;
  const previous = recentInbound.get(key);
  if (previous) {
    const answeredAt = previous.answeredAt ?? previous.at;
    const window = previous.state === "answered"
      ? INBOUND_ANSWERED_WINDOW_MS
      : INBOUND_PENDING_WINDOW_MS;
    const since = previous.state === "answered" ? answeredAt : previous.at;
    if (now - since < window) return true;
  }
  recentInbound.set(key, { at: now, state: "pending", scope, sender });
  trimOldest(recentInbound, MAX_INBOUND_TRACKED, (value) => value.at);
  return false;
}

/** Release pending entries for a session after a failed agent run. */
export function releaseInboundForScope(scope) {
  const normalized = String(scope || "").trim().toLowerCase();
  if (!normalized) return 0;
  let released = 0;
  for (const [key, entry] of recentInbound) {
    if (entry.scope === normalized) {
      recentInbound.delete(key);
      released += 1;
    }
  }
  return released;
}

/** Fallback release for channels that only expose the recipient on failures. */
export function releaseInboundForRecipient(recipient) {
  const normalized = String(recipient || "").trim().toLowerCase();
  if (!normalized) return 0;
  let released = 0;
  for (const [key, entry] of recentInbound) {
    if (entry.sender === normalized) {
      recentInbound.delete(key);
      released += 1;
    }
  }
  return released;
}

/** Mark the oldest pending turn and start its short answered grace period. */
export function markInboundAnswered(scope, now = Date.now()) {
  const normalized = String(scope || "").trim().toLowerCase();
  if (!normalized) return 0;
  let targetKey = "";
  let target = null;
  for (const [key, entry] of recentInbound) {
    if (entry.scope !== normalized || entry.state === "answered") continue;
    if (!target || entry.at < target.at) {
      targetKey = key;
      target = entry;
    }
  }
  if (!target) return 0;
  target.state = "answered";
  target.answeredAt = now;
  recentInbound.set(targetKey, target);
  return 1;
}

function sendStamps(to, now) {
  const recipient = String(to || "").trim().toLowerCase();
  if (!recipient) return null;
  const stamps = (recentSends.get(recipient) || []).filter((ts) => now - ts < 3_600_000);
  return { recipient, stamps };
}

/**
 * Decide whether this outbound message would be part of a burst.
 * Returns { throttled, reason } and never throws: a guard that breaks the
 * plugin would stop every reply.
 */
export function shouldThrottleOutbound(to, now = Date.now()) {
  const state = sendStamps(to, now);
  if (!state) return { throttled: false, reason: "" };
  const { stamps } = state;
  const last = stamps[stamps.length - 1];
  if (last !== undefined && now - last < OUTBOUND_MIN_GAP_MS) {
    return { throttled: true, reason: "gap" };
  }
  if (stamps.filter((ts) => now - ts < 60_000).length >= OUTBOUND_MAX_PER_MINUTE) {
    return { throttled: true, reason: "minute" };
  }
  if (stamps.length >= OUTBOUND_MAX_PER_HOUR) {
    return { throttled: true, reason: "hour" };
  }
  return { throttled: false, reason: "" };
}

/** Record a delivered message so the next burst check sees it. */
export function recordOutbound(to, now = Date.now()) {
  const state = sendStamps(to, now);
  if (!state) return 0;
  state.stamps.push(now);
  recentSends.set(state.recipient, state.stamps);
  trimOldest(recentSends, MAX_OUTBOUND_TRACKED, (value) => value[value.length - 1] || 0);
  return state.stamps.length;
}

export function resetGuardState() {
  recentReplies.clear();
  recentInbound.clear();
  recentSends.clear();
  recentFallback.clear();
}

/**
 * Messaggi che il gateway produce da solo all'avvio (banner, stato, QR): non
 * sono risposte a un cliente e non devono diventare un messaggio di cortesia.
 * Riconoscerli qui evita che un "gateway ready" finisca su WhatsApp.
 */
const STARTUP_PATTERNS = [
  /^\s*(openclaw|gateway)\b[^\n]{0,80}\b(started|ready|online|listening|avviat\w*|pronto|in ascolto)\b/i,
  /\b(gateway|service)\s+(started|ready|online|listening)\b/i,
  /\blistening on\b[^\n]{0,40}\b(port|http|ws|socket)\b/i,
  /\bconnected to whatsapp\b|\bwhatsapp\s+(connected|ready|logged in)\b/i,
  /\b(scan|scansiona)\s+(the\s+)?qr\b/i,
  /^\s*\[(info|debug)\]\s*(openclaw|gateway)\b/i,
];

export function isStartupNotice(text) {
  const body = String(text || "").trim();
  if (!body) return false;
  return STARTUP_PATTERNS.some((re) => re.test(body));
}

/**
 * C'è un turno del cliente ancora in attesa per questa conversazione?
 * Se non c'è, un errore tecnico non va raccontato al cliente con una frase di
 * cortesia: non stava rispondendo a nessuno.
 */
export function hasPendingInbound(context = {}, now = Date.now()) {
  const scope = String(context?.scope || context?.sessionKey || "").trim().toLowerCase();
  const recipient = String(context?.recipient || context?.to || "").trim().toLowerCase();
  if (!scope && !recipient) return false;
  for (const entry of recentInbound.values()) {
    if (entry.state !== "pending") continue;
    // Un pending scaduto non è più una risposta in corso: la finestra è la
    // stessa usata per la deduplica in ingresso.
    if (now - entry.at > INBOUND_PENDING_WINDOW_MS) continue;
    if ((scope && entry.scope === scope) || (recipient && entry.sender === recipient)) return true;
  }
  return false;
}

/** Il messaggio di cortesia è già stato inviato di recente a questo numero? */
export function shouldSendFallback(key, now = Date.now()) {
  const recipient = String(key || "").trim().toLowerCase();
  if (!recipient) return { allowed: false, reason: "no_recipient" };
  const last = recentFallback.get(recipient);
  if (last !== undefined && now - last < FALLBACK_COOLDOWN_MS) {
    return { allowed: false, reason: "fallback_cooldown" };
  }
  return { allowed: true, reason: "" };
}

export function markFallbackSent(key, now = Date.now()) {
  const recipient = String(key || "").trim().toLowerCase();
  if (!recipient) return false;
  recentFallback.set(recipient, now);
  trimOldest(recentFallback, MAX_OUTBOUND_TRACKED, (value) => value);
  return true;
}

// Solo guasti veri. I nomi dei provider (groq, gemini, openclaw…) non sono
// errori: un messaggio che li cita può essere una risposta legittima, e
// sostituirla con una frase fissa era il modo in cui il testo di cortesia
// finiva su WhatsApp anche quando non c'era niente di rotto.
const ERROR_PATTERNS = [
  /⚠️/u,
  /\bthe ai service\b/i,
  /\bshort break\b/i,
  /\brate[\s-]?limit/i,
  /\b429\b|\b503\b/,
  /RESOURCE_EXHAUSTED/,
  /\bquota\b.*\b(api|model|free|tier)\b|\b(api|model|free|tier)\b.*\bquota\b/i,
  /\bcontext (overflow|length|window)\b/i,
  /\bprovider (error|returned|unavailable|failed)\b/i,
  /\bapi[ _-]?key\b|\bchiave api\b/i,
  /\bbilling (error|problem)\b/i,
  /\binternal (server )?error\b/i,
  /\bECONN(RESET|REFUSED)\b/,
  /\bETIMEDOUT\b/,
];

/**
 * Decide cosa fare di un messaggio in uscita che contiene un errore tecnico.
 *
 * - `send`: testo normale, nessun guasto;
 * - `cancel`: niente da mandare (banner d'avvio, errore senza un cliente in
 *   attesa, cortesia già inviata da poco, testo misto troppo lungo);
 * - `fallback`: risposta a un cliente che ha scritto, sostituita con la frase
 *   di cortesia (una sola volta per destinatario nel cooldown).
 *
 * La regola che conta: un errore non diventa un messaggio al cliente se non
 * c'era una domanda a cui rispondere. Era questo il "molte richieste" a vuoto.
 */
export function classifyOutbound(text, context = {}, now = Date.now()) {
  const body = typeof text === "string" ? text : "";
  if (!body.trim()) return { action: "send", reason: "empty" };
  if (isStartupNotice(body)) return { action: "cancel", reason: "startup_notice" };
  if (!ERROR_PATTERNS.some((re) => re.test(body))) return { action: "send", reason: "clean" };
  if (body.length > MIXED_TECHNICAL_LIMIT) {
    return { action: "cancel", reason: "mixed_technical" };
  }
  if (!hasPendingInbound(context, now)) {
    return { action: "cancel", reason: "no_pending_inbound" };
  }
  const key = context?.recipient || context?.scope || "";
  const gate = shouldSendFallback(key, now);
  if (!gate.allowed) return { action: "cancel", reason: gate.reason };
  return { action: "fallback", reason: "technical_reply", key: String(key) };
}

export const GUARD_LIMITS = Object.freeze({
  outboundWindowMs: OUTBOUND_DUPLICATE_WINDOW_MS,
  outboundMinGapMs: OUTBOUND_MIN_GAP_MS,
  outboundMaxPerMinute: OUTBOUND_MAX_PER_MINUTE,
  outboundMaxPerHour: OUTBOUND_MAX_PER_HOUR,
  inboundPendingWindowMs: INBOUND_PENDING_WINDOW_MS,
  inboundAnsweredWindowMs: INBOUND_ANSWERED_WINDOW_MS,
  fallbackCooldownMs: FALLBACK_COOLDOWN_MS,
  mixedTechnicalLimit: MIXED_TECHNICAL_LIMIT,
  maxOutboundTracked: MAX_OUTBOUND_TRACKED,
  maxInboundTracked: MAX_INBOUND_TRACKED,
});
