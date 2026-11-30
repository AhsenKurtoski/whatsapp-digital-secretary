import assert from "node:assert/strict";
import {
  GUARD_LIMITS,
  classifyOutbound,
  hasPendingInbound,
  isFailedAgentRun,
  isStartupNotice,
  markFallbackSent,
  markInboundAnswered,
  recordOutbound,
  releaseInboundForRecipient,
  releaseInboundForScope,
  resetGuardState,
  shouldSendFallback,
  shouldSuppressDuplicate,
  shouldSuppressDuplicateInbound,
  shouldThrottleOutbound,
} from "./guard.js";

function inbound(text, sender = "+393331112222", session = "whatsapp:owner") {
  return { content: text, senderId: sender, sessionKey: session, channel: "whatsapp" };
}

// Outbound pacing: a real burst is cancelled, a normal reply is not.
resetGuardState();
assert.equal(shouldThrottleOutbound("+393331112222", 1_000).throttled, false);
assert.equal(recordOutbound("+393331112222", 1_000), 1);
const tooSoon = shouldThrottleOutbound("+393331112222", 1_100);
assert.equal(tooSoon.throttled, true, "two messages in the same second are a burst");
assert.equal(tooSoon.reason, "gap");
assert.equal(
  shouldThrottleOutbound("+393331112222", 1_000 + GUARD_LIMITS.outboundMinGapMs).throttled,
  false,
  "after the minimum gap a new message is allowed",
);
assert.equal(
  shouldThrottleOutbound("+393339998888", 1_100).throttled,
  false,
  "another recipient is independent",
);

// Per-minute cap: the ninth message in a minute is cancelled.
resetGuardState();
let pacedAt = 10_000;
for (let index = 0; index < GUARD_LIMITS.outboundMaxPerMinute; index += 1) {
  pacedAt += GUARD_LIMITS.outboundMinGapMs;
  assert.equal(shouldThrottleOutbound("+393331112222", pacedAt).throttled, false, `send ${index} allowed`);
  recordOutbound("+393331112222", pacedAt);
}
const perMinute = shouldThrottleOutbound("+393331112222", pacedAt + GUARD_LIMITS.outboundMinGapMs);
assert.equal(perMinute.throttled, true);
assert.equal(perMinute.reason, "minute");

// Per-hour cap.
resetGuardState();
pacedAt = 100_000;
for (let index = 0; index < GUARD_LIMITS.outboundMaxPerHour; index += 1) {
  pacedAt += 61_000;
  assert.equal(shouldThrottleOutbound("+393331112222", pacedAt).throttled, false);
  recordOutbound("+393331112222", pacedAt);
}
const perHour = shouldThrottleOutbound("+393331112222", pacedAt + 61_000);
assert.equal(perHour.throttled, true);
assert.equal(perHour.reason, "hour");

// A check without a delivery never fills the window: retries must pass.
resetGuardState();
assert.equal(shouldThrottleOutbound("+393331112222", 5_000).throttled, false);
assert.equal(
  shouldThrottleOutbound("+393331112222", 5_100).throttled,
  false,
  "only a delivered message counts",
);
resetGuardState();

// Inbound: the first "1" passes, the next five identical copies are silent.
resetGuardState();
assert.equal(shouldSuppressDuplicateInbound(inbound("1"), 1_000), false);
for (let index = 0; index < 5; index += 1) {
  assert.equal(
    shouldSuppressDuplicateInbound(inbound(" 1 "), 1_000 + index),
    true,
    "the same inbound message must be suppressed",
  );
}

// A different sender, body or conversation is not a duplicate.
assert.equal(shouldSuppressDuplicateInbound(inbound("1", "+393339998888"), 1_100), false);
assert.equal(shouldSuppressDuplicateInbound(inbound("2"), 1_100), false);
assert.equal(shouldSuppressDuplicateInbound(inbound("1", "+393331112222", "whatsapp:other"), 1_100), false);

// A slow gateway queue is still pending, so a copy admitted after 60 seconds
// must not leak to the model. The pending window is not extended by duplicates.
resetGuardState();
const queuedAt = 10_000;
assert.equal(shouldSuppressDuplicateInbound(inbound("slow-queue"), queuedAt), false);
assert.equal(
  shouldSuppressDuplicateInbound(inbound("slow-queue"), queuedAt + 60_000),
  true,
  "a still-pending copy must stay suppressed after a slow queue",
);
assert.equal(
  shouldSuppressDuplicateInbound(
    inbound("slow-queue"),
    queuedAt + GUARD_LIMITS.inboundPendingWindowMs - 1,
  ),
  true,
  "the pending window is measured from the first copy",
);
assert.equal(
  shouldSuppressDuplicateInbound(
    inbound("slow-queue"),
    queuedAt + GUARD_LIMITS.inboundPendingWindowMs,
  ),
  false,
  "an expired pending entry must allow a new request",
);

// Missing identity or empty media-only content is never dropped.
assert.equal(shouldSuppressDuplicateInbound({ content: "1" }, 2_000), false);
assert.equal(shouldSuppressDuplicateInbound({ senderId: "+393331112222", content: "  " }, 2_000), false);

// A failed agent run releases the key, so the user's retry reaches the model.
resetGuardState();
assert.equal(shouldSuppressDuplicateInbound(inbound("retry"), 3_000), false);
assert.equal(shouldSuppressDuplicateInbound(inbound("retry"), 3_100), true);
assert.equal(releaseInboundForScope("whatsapp:owner"), 1);
assert.equal(
  shouldSuppressDuplicateInbound(inbound("retry"), 3_200),
  false,
  "retry must pass after a failed run",
);

// A model failure can arrive as success with an empty assistant message.
assert.equal(isFailedAgentRun({
  success: true,
  messages: [{ role: "assistant", content: "ok" }],
}), false);
assert.equal(isFailedAgentRun({
  success: true,
  messages: [{ role: "assistant", content: [{ type: "text", text: "ok" }] }],
}), false);
assert.equal(isFailedAgentRun({
  success: true,
  messages: [{ role: "assistant", content: "  " }],
}), true);
assert.equal(isFailedAgentRun({ success: false }), true);
assert.equal(isFailedAgentRun({ success: true, error: "provider down" }), true);

// A successful run starts the answered grace period at completion time, not at
// the original receipt: a queued duplicate just before or after the answer is
// still silent for the short answered window.
resetGuardState();
assert.equal(shouldSuppressDuplicateInbound(inbound("answered"), 4_000), false);
assert.equal(shouldSuppressDuplicateInbound(inbound("answered"), 50_000), true);
assert.equal(markInboundAnswered("whatsapp:owner", 51_000), 1);
assert.equal(shouldSuppressDuplicateInbound(inbound("answered"), 51_100), true);
assert.equal(
  shouldSuppressDuplicateInbound(
    inbound("answered"),
    51_000 + GUARD_LIMITS.inboundAnsweredWindowMs - 1,
  ),
  true,
);
assert.equal(
  shouldSuppressDuplicateInbound(
    inbound("answered"),
    51_000 + GUARD_LIMITS.inboundAnsweredWindowMs,
  ),
  false,
  "after the answered grace period the user may repeat the text",
);

// A completion marks only the oldest pending message in a conversation: a
// second distinct message still queued must keep its full pending window.
resetGuardState();
assert.equal(shouldSuppressDuplicateInbound(inbound("first"), 60_000), false);
assert.equal(shouldSuppressDuplicateInbound(inbound("second"), 61_000), false);
assert.equal(markInboundAnswered("whatsapp:owner", 62_000), 1);
assert.equal(shouldSuppressDuplicateInbound(inbound("first"), 63_000), true);
assert.equal(
  shouldSuppressDuplicateInbound(inbound("second"), 63_000),
  true,
  "the second message is still pending, not answered",
);
assert.equal(
  shouldSuppressDuplicateInbound(inbound("first"), 62_000 + GUARD_LIMITS.inboundAnsweredWindowMs),
  false,
  "the answered grace period expires independently",
);
assert.equal(
  shouldSuppressDuplicateInbound(
    inbound("second"),
    62_000 + GUARD_LIMITS.inboundAnsweredWindowMs,
  ),
  true,
  "the queued message keeps the longer pending window",
);

// Fallback release by recipient for channels without a session key.
resetGuardState();
assert.equal(shouldSuppressDuplicateInbound(inbound("recipient"), 5_000), false);
assert.equal(releaseInboundForRecipient("+393331112222"), 1);
assert.equal(shouldSuppressDuplicateInbound(inbound("recipient"), 5_100), false);

// Outbound: the existing guard still cancels repeated identical replies.
resetGuardState();
assert.equal(shouldSuppressDuplicate("+393331112222", "Ciao, come posso aiutarti?", 5_000), false);
assert.equal(shouldSuppressDuplicate("+393331112222", "  ciao,   come posso aiutarti? ", 5_100), true);
assert.equal(shouldSuppressDuplicate("+393339998888", "Ciao, come posso aiutarti?", 5_100), false);
assert.equal(
  shouldSuppressDuplicate("+393331112222", "Ciao, come posso aiutarti?", 5_000 + GUARD_LIMITS.outboundWindowMs),
  false,
  "the outbound window must expire",
);

// ── Fallback: il messaggio di cortesia non si spamma all'avvio ───────────────
// Un banner del gateway non è una risposta a un cliente.
resetGuardState();
for (const notice of [
  "OpenClaw gateway ready on port 3000",
  "gateway started",
  "WhatsApp connected",
  "Scan the QR code to log in",
  "[info] openclaw: listening on 127.0.0.1",
]) {
  assert.equal(isStartupNotice(notice), true, notice);
  assert.equal(
    classifyOutbound(notice, { recipient: "+393331112222", scope: "whatsapp:owner" }, 1_000).action,
    "cancel",
    `"${notice}" non deve partire`,
  );
}
assert.equal(isStartupNotice("Ciao! Il tuo preventivo è pronto."), false);

// Un nome di provider citato in una risposta normale non è un errore: prima
// bastava la parola "openclaw" o "gemini" per sostituire tutto il testo.
assert.equal(
  classifyOutbound(
    "Ho controllato su Gemini: il preventivo è corretto e parte con l'email.",
    { recipient: "+393331112222", scope: "whatsapp:owner" },
    1_000,
  ).action,
  "send",
);

// Un guasto tecnico senza nessun cliente in attesa non si manda a nessuno.
const technicalError = "⚠️ The AI service returned 429 rate limit";
assert.equal(hasPendingInbound({ scope: "whatsapp:owner" }, 1_000), false);
const orphan = classifyOutbound(technicalError, { recipient: "+393331112222", scope: "whatsapp:owner" }, 1_000);
assert.equal(orphan.action, "cancel", orphan);
assert.equal(orphan.reason, "no_pending_inbound");

// Con un cliente in attesa diventa una scusa, una sola volta ogni mezz'ora.
resetGuardState();
assert.equal(shouldSuppressDuplicateInbound(inbound("ciao"), 2_000), false);
assert.equal(hasPendingInbound({ scope: "whatsapp:owner" }, 2_100), true);
assert.equal(hasPendingInbound({ scope: "whatsapp:other" }, 2_100), false);
assert.equal(hasPendingInbound({ scope: "whatsapp:owner" }, 2_000 + GUARD_LIMITS.inboundPendingWindowMs + 1), false);

const firstFallback = classifyOutbound(technicalError, { recipient: "+393331112222", scope: "whatsapp:owner" }, 2_200);
assert.equal(firstFallback.action, "fallback", firstFallback);
assert.equal(shouldSendFallback("+393331112222", 2_200).allowed, true);
assert.equal(markFallbackSent(firstFallback.key, 2_200), true);
assert.equal(shouldSendFallback("+393331112222", 2_200 + 60_000).allowed, false, "una scusa ogni mezz'ora");

// Un secondo errore nella stessa mezz'ora viene annullato, non ripetuto.
assert.equal(shouldSuppressDuplicateInbound(inbound("retry"), 2_300), false);
const second = classifyOutbound(technicalError, { recipient: "+393331112222", scope: "whatsapp:owner" }, 2_900);
assert.equal(second.action, "cancel", second);
assert.equal(second.reason, "fallback_cooldown");

// Scaduto il cooldown e con un nuovo messaggio del cliente, si può rispondere.
const afterCooldown = 2_200 + GUARD_LIMITS.fallbackCooldownMs;
assert.equal(shouldSuppressDuplicateInbound(inbound("di nuovo"), afterCooldown), false);
assert.equal(
  classifyOutbound(technicalError, { recipient: "+393331112222", scope: "whatsapp:owner" }, afterCooldown + 100).action,
  "fallback",
);

// Testo misto e lungo: contiene la risposta vera, quindi si annulla invece di
// cancellarla con una frase fissa.
resetGuardState();
assert.equal(shouldSuppressDuplicateInbound(inbound("preventivo"), 5_000), false);
const mixed = `Ciao Mario, ecco il preventivo richiesto: ${"dettaglio ".repeat(60)}provider error 429`;
assert.ok(mixed.length > GUARD_LIMITS.mixedTechnicalLimit);
const longVerdict = classifyOutbound(mixed, { recipient: "+393331112222", scope: "whatsapp:owner" }, 5_100);
assert.equal(longVerdict.action, "cancel", longVerdict);
assert.equal(longVerdict.reason, "mixed_technical");
resetGuardState();

console.log("secretary guard: OK");
console.log(
  `inbound pending ${GUARD_LIMITS.inboundPendingWindowMs} ms · answered ${GUARD_LIMITS.inboundAnsweredWindowMs} ms · outbound ${GUARD_LIMITS.outboundWindowMs} ms`,
);
