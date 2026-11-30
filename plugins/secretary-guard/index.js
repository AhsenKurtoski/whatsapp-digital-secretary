import { appendFileSync, readFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { definePluginEntry } from "openclaw/plugin-sdk/plugin-entry";
import {
  classifyOutbound,
  fingerprint,
  isFailedAgentRun,
  markFallbackSent,
  markInboundAnswered,
  recordOutbound,
  releaseInboundForRecipient,
  releaseInboundForScope,
  shouldSuppressDuplicate,
  shouldSuppressDuplicateInbound,
  shouldThrottleOutbound,
} from "./guard.js";

// Messaggio di cortesia per un errore tecnico. Non dice "sto ricevendo molte
// richieste" (non è vero e non spiega niente): dice che la risposta non è
// riuscita e invita a riprovare.
const FALLBACK_TEXT =
  "Ciao! In questo momento non riesco a completare la risposta. Riprova tra qualche minuto: leggo il messaggio e ti rispondo. 🙏";

// Nel log non finisce mai il testo del cliente: solo un'impronta e la lunghezza,
// abbastanza per capire un loop senza conservare conversazioni private.

const LIVE_TIMEOUT_MS = 800;
let liveTokenCache = null;
let liveFailureLoggedAt = 0;

function liveBase() {
  return (process.env.GINA_LIVE_URL || "http://127.0.0.1:8787").replace(/\/+$/, "");
}

function liveTokenPath() {
  if (process.env.GINA_LIVE_TOKEN_FILE) return process.env.GINA_LIVE_TOKEN_FILE;
  const stateDir = process.env.OPENCLAW_STATE_DIR;
  return stateDir
    ? join(stateDir, "live_token")
    : join(homedir(), ".openclaw", "secretary", "live_token");
}

function liveToken() {
  if (liveTokenCache) return liveTokenCache;
  try {
    liveTokenCache = readFileSync(liveTokenPath(), "utf8").trim();
  } catch {
    liveTokenCache = "";
  }
  return liveTokenCache;
}

/** Ogni messaggio reale passa dai moduli Python locali, senza bloccare la risposta. */
function notifyLive(kind, payload) {
  if (process.env.GINA_LIVE_DISABLED === "1") return;
  const token = liveToken();
  if (!token) return;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), LIVE_TIMEOUT_MS);
  if (typeof timer.unref === "function") timer.unref();
  fetch(`${liveBase()}/api/live/${kind}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Gina-Live": token },
    body: JSON.stringify(payload),
    signal: controller.signal,
  })
    .then((response) => {
      if (!response.ok) throw new Error(`status ${response.status}`);
    })
    .catch(() => {
      const now = Date.now();
      if (now - liveFailureLoggedAt > 300000) {
        liveFailureLoggedAt = now;
        guardLog(`live_ingest_unavailable kind=${kind}`);
      }
    })
    .finally(() => clearTimeout(timer));
}

function senderKey(event) {
  const raw = String(event?.senderId || event?.from || event?.to || event?.sessionKey || "");
  const match = raw.match(/\+?\d{8,15}/);
  if (match) return match[0];
  if (!raw) return "";
  // Canali senza numero (CLI, web): identificatore locale pseudonimo, stabile
  // per la stessa sessione, così la memoria resta coerente senza inventare un
  // numero di telefono.
  let hash = 0;
  for (let index = 0; index < raw.length; index += 1) {
    hash = (hash * 31 + raw.charCodeAt(index)) >>> 0;
  }
  return `local${hash}`;
}

function guardLog(line) {
  try {
    // OPENCLAW_STATE_DIR permette di verificare il plugin in un gateway di test
    // isolato senza scrivere nel profilo reale dell'utente.
    const stateDir = process.env.OPENCLAW_STATE_DIR;
    const logDir = stateDir ? stateDir : join(homedir(), ".openclaw", "secretary");
    const logPath = join(logDir, "guard.log");
    appendFileSync(logPath, `${new Date().toISOString()} ${line}\n`, { encoding: "utf8", mode: 0o600 });
  } catch {
    // un log non scrivibile non deve bloccare la risposta al cliente
  }
}



export default definePluginEntry({
  id: "secretary-guard",
  name: "Secretary Guard",
  description:
    "Nasconde errori tecnici, ferma le risposte duplicate e scarta le raffiche di messaggi identici prima del modello.",
  register(api) {
    // Inbound claim: OpenClaw chiama questo hook prima del dispatch al modello.
    // Il primo messaggio passa; le copie identiche immediate vengono chiuse in
    // silenzio con { handled: true }, quindi non consumano token e non generano
    // una seconda risposta. Se la versione di OpenClaw non espone l'hook, il
    // plugin continua a funzionare con la sola guardia outbound.
    try {
      api.on("before_dispatch", (event, ctx) => {
        // Alcuni canali mettono l'identità nel contesto invece che nell'evento.
        const inbound = {
          ...event,
          senderId: event?.senderId || ctx?.senderId,
          sessionKey: event?.sessionKey || ctx?.sessionKey,
        };
        // Il primo esemplare di ogni messaggio reale alimenta intento, memoria e
        // cache: il plugin risponde subito al gateway e l'invio è fire-and-forget.
        if (typeof fetch === "function") {
          const phone = senderKey(inbound);
          const text = String(inbound.content ?? inbound.body ?? "");
          if (phone && text.trim()) {
            notifyLive("inbound", {
              phone,
              text,
              name: String(inbound.senderName || inbound.name || ""),
              session_key: String(inbound.sessionKey || ""),
            });
          }
        }
        const body = String(inbound.content ?? inbound.body ?? "");
        if (!shouldSuppressDuplicateInbound(inbound)) return;
        guardLog(`duplicate_inbound_suppressed hash=${fingerprint(body)} len=${body.length}`);
        return { handled: true };
      });
    } catch {
      guardLog("before_dispatch_unavailable");
    }

    // Se il turno fallisce, il prossimo messaggio identico deve poter partire
    // di nuovo: senza questo rilascio la prima copia verrebbe soppressa come
    // se il bot avesse già risposto.
    try {
      api.on("agent_end", (event, ctx) => {
        const scope = ctx?.sessionKey || event?.sessionKey;
        const failed = isFailedAgentRun(event);
        if (!scope) return;
        if (failed) {
          const released = releaseInboundForScope(scope);
          if (released) guardLog(`inbound_released_after_agent_failure scope=${fingerprint(scope)} count=${released}`);
        } else if (event?.success === true) {
          markInboundAnswered(scope);
        }
      });
    } catch {
      guardLog("agent_end_unavailable");
    }

    api.on("message_sending", (event) => {
      const content = event?.content;
      const context = { scope: event?.sessionKey, recipient: event?.to };
      const verdict = classifyOutbound(content, context);
      if (verdict.action === "cancel") {
        guardLog(
          `outbound_cancelled reason=${verdict.reason} hash=${fingerprint(String(content || ""))} len=${String(content || "").length}`,
        );
        // Un turno fallito non ha risposto davvero: il retry del cliente deve
        // poter passare. Un banner d'avvio invece non tocca la coda.
        if (verdict.reason === "technical_reply" || verdict.reason === "no_pending_inbound") {
          releaseInboundForScope(event?.sessionKey);
          releaseInboundForRecipient(event?.to);
        }
        return { cancel: true, cancelReason: verdict.reason };
      }
      if (verdict.action === "fallback") {
        markFallbackSent(verdict.key);
        // Il testo mandato al cliente non contiene la risposta: il prossimo
        // messaggio identico deve poter essere gestito di nuovo.
        releaseInboundForScope(event?.sessionKey);
        releaseInboundForRecipient(event?.to);
        guardLog(`fallback_sent reason=${verdict.reason} hash=${fingerprint(String(content || ""))}`);
        return { content: FALLBACK_TEXT };
      }
      const cleaned = content;
      if (shouldSuppressDuplicate(event?.to, cleaned)) {
        guardLog(`duplicate_suppressed hash=${fingerprint(cleaned)} len=${String(cleaned).length}`);
        return { cancel: true, cancelReason: "duplicate_reply" };
      }
      // Anti-ban: nessuna raffica verso lo stesso numero. Il conteggio avviene
      // solo su un invio riuscito (`message_sent`), così un retry legittimo non
      // viene scambiato per spam.
      const paced = shouldThrottleOutbound(event?.to);
      if (paced.throttled) {
        guardLog(`outbound_paced reason=${paced.reason} hash=${fingerprint(cleaned)}`);
        return { cancel: true, cancelReason: "outbound_paced" };
      }
      // Risposta realmente consegnata: alimenta la memoria e la cache condivisa
      // (solo se generica; il filtro privacy vive in live.py).
      if (typeof fetch === "function" && typeof cleaned === "string" && cleaned.trim()) {
        const phone = senderKey(event);
        if (phone) {
          notifyLive("outbound", {
            phone,
            text: cleaned,
            session_key: String(event?.sessionKey || ""),
          });
        }
      }
    });

    // Osservazione finale della consegna: copre anche i canali che falliscono
    // dopo aver prodotto una risposta ma prima di recapitarla.
    try {
      api.on("message_sent", (event, ctx) => {
        const scope = ctx?.sessionKey || event?.sessionKey;
        if (event?.success !== false) recordOutbound(event?.to || scope);
        if (event?.success === false) {
          releaseInboundForScope(scope);
          releaseInboundForRecipient(event?.to);
        }
        // agent_end is the authoritative success signal: marking here too would
        // advance a second pending message that is still waiting in the queue.
      });
    } catch {
      guardLog("message_sent_unavailable");
    }
  },
});
