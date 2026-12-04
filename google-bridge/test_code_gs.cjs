#!/usr/bin/env node
"use strict";

const fs = require("fs");
const path = require("path");
const crypto = require("crypto");
const vm = require("vm");

const SECRET = "test-" + "x".repeat(48);
const sent = [];
const events = [];
const eventState = {
  id: "evt-test-1", summary: "Call", start: null, end: null,
  location: "", description: "", deleted: false,
};

const context = {
  console,
  Date,
  JSON,
  String,
  Number,
  RegExp,
  Error,
  isFinite,
  PropertiesService: {
    getScriptProperties: () => ({ getProperty: () => SECRET }),
  },
  Utilities: {
    computeHmacSha256Signature: (raw, secret) =>
      Array.from(crypto.createHmac("sha256", secret).update(raw, "utf8").digest()),
    base64Decode: (data) => Array.from(Buffer.from(String(data), "base64")),
    newBlob: (bytes, type, name) => ({ bytes, type, name }),
  },
  ContentService: {
    MimeType: { JSON: "application/json" },
    createTextOutput: (text) => ({
      _text: text,
      setMimeType() { return this; },
      getContent() { return this._text; },
    }),
  },
  GmailApp: {
    getInboxUnreadCount: () => 0,
    createDraft: (to, subject, body, options) => {
      sent.push({ to, subject, body, options });
      return {
        send: () => ({
          getId: () => "msg-test-1",
          getThread: () => ({ getId: () => "thread-test-1" }),
        }),
      };
    },
  },
  CalendarApp: {
    getDefaultCalendar: () => ({
      createEvent: (summary, start, end, options) => {
        events.push({ summary, start, end, options });
        eventState.summary = summary;
        eventState.start = start;
        eventState.end = end;
        return {
          getId: () => "evt-test-1",
          getHtmlLink: () => "https://calendar.google.com/event?eid=test",
        };
      },
      getEventById: (id) => id === eventState.id && !eventState.deleted ? {
        getId: () => eventState.id,
        setTitle: (value) => { eventState.summary = value; },
        setTime: (start, end) => { eventState.start = start; eventState.end = end; },
        setLocation: (value) => { eventState.location = value; },
        setDescription: (value) => { eventState.description = value; },
        deleteEvent: () => { eventState.deleted = true; },
      } : null,
    }),
  },
};

const code = fs.readFileSync(path.join(__dirname, "Code.gs"), "utf8");
vm.createContext(context);
vm.runInContext(code + "\nthis.__bridge = { doGet, doPost };", context);
const bridge = context.__bridge;

function envelope(payload, ts = Math.floor(Date.now() / 1000), secret = SECRET) {
  const signed = JSON.stringify(payload);
  const sig = crypto.createHmac("sha256", secret).update(signed, "utf8").digest("hex");
  return JSON.stringify({ data: signed, sig });
}

function post(body) {
  const response = bridge.doPost({ postData: { contents: body } });
  return JSON.parse(response.getContent());
}

const email = post(envelope({
  ts: Math.floor(Date.now() / 1000),
  action: "sendEmail",
  payload: { to: "cliente@example.com", subject: "Ciao", body: "Test", html: "<p>Test</p>" },
}));
if (!email.ok || email.result.id !== "msg-test-1") throw new Error("sendEmail failed");
if (sent[0].to !== "cliente@example.com" || sent[0].options.htmlBody !== "<p>Test</p>") throw new Error("email payload wrong");

const pdfBase64 = Buffer.from("%PDF-1.4 preventivo di prova").toString("base64");
const withAttachment = post(envelope({
  ts: Math.floor(Date.now() / 1000),
  action: "sendEmail",
  payload: {
    to: "cliente@example.com",
    subject: "Preventivo PREV-2026-001",
    body: "In allegato il preventivo.",
    html: "<p>In allegato il preventivo.</p>",
    attachments: [
      { filename: "Preventivo-PREV-2026-001.pdf", mimeType: "application/pdf", data: pdfBase64 },
      { filename: "rotto.pdf", mimeType: "application/pdf" },
    ],
  },
}));
if (!withAttachment.ok || withAttachment.result.attachments !== 1) throw new Error("attachment not sent");
const attached = sent[sent.length - 1];
if (!Array.isArray(attached.options.attachments) || attached.options.attachments.length !== 1) {
  throw new Error("attachment missing from draft");
}
if (attached.options.attachments[0].name !== "Preventivo-PREV-2026-001.pdf") throw new Error("attachment name wrong");
if (attached.options.attachments[0].type !== "application/pdf") throw new Error("attachment mime wrong");
if (attached.options.attachments[0].bytes.length !== Buffer.from("%PDF-1.4 preventivo di prova").length) {
  throw new Error("attachment bytes wrong");
}

// Il limite locale dei preventivi è 1,2 MB: il bridge deve accettarli tutti.
const largePdf = Buffer.alloc(1100000, 7);
const withLargeAttachment = post(envelope({
  ts: Math.floor(Date.now() / 1000),
  action: "sendEmail",
  payload: {
    to: "cliente@example.com",
    subject: "Preventivo grande",
    body: "In allegato.",
    attachments: [
      { filename: "Preventivo-grande.pdf", mimeType: "application/pdf", data: largePdf.toString("base64") },
    ],
  },
}));
if (!withLargeAttachment.ok || withLargeAttachment.result.attachments !== 1) {
  throw new Error("large attachment not sent");
}
const largeAttached = sent[sent.length - 1].options.attachments[0];
if (largeAttached.bytes.length !== largePdf.length) throw new Error("large attachment truncated");

const event = post(envelope({
  ts: Math.floor(Date.now() / 1000),
  action: "createEvent",
  payload: {
    summary: "Call",
    start: "2026-10-28T10:00:00+01:00",
    end: "2026-10-28T10:30:00+01:00",
    attendees: ["cliente@example.com"],
  },
}));
if (!event.ok || event.result.id !== "evt-test-1") throw new Error("createEvent failed");
if (events[0].options.guests !== "cliente@example.com") throw new Error("guest missing");

const updated = post(envelope({
  ts: Math.floor(Date.now() / 1000),
  action: "updateEvent",
  payload: {
    event_id: "evt-test-1",
    summary: "Call aggiornata",
    start: "2026-10-28T11:00:00+01:00",
    end: "2026-10-28T11:30:00+01:00",
    location: "Meet",
  },
}));
if (!updated.ok || !updated.result.updated) throw new Error("updateEvent failed");
if (eventState.summary !== "Call aggiornata") throw new Error("event title not updated");

const cancelled = post(envelope({
  ts: Math.floor(Date.now() / 1000),
  action: "cancelEvent",
  payload: { event_id: "evt-test-1" },
}));
if (!cancelled.ok || !cancelled.result.deleted || !eventState.deleted) {
  throw new Error("cancelEvent failed");
}

const bad = post(envelope({
  ts: Math.floor(Date.now() / 1000),
  action: "sendEmail",
  payload: { to: "cliente@example.com", subject: "x", body: "x" },
}, Math.floor(Date.now() / 1000), "wrong-" + "y".repeat(48)));
if (bad.ok || bad.error !== "unauthorized") throw new Error("bad signature accepted");

const expired = post(envelope({
  ts: Math.floor(Date.now() / 1000) - 999,
  action: "sendEmail",
  payload: { to: "cliente@example.com", subject: "x", body: "x" },
}));
if (expired.ok || expired.error !== "expired") throw new Error("expired request accepted");

const health = JSON.parse(bridge.doGet({}).getContent());
if (!health.ok || health.service !== "digital-secretary-bridge") throw new Error("health failed");
if (health.healthy !== true || health.services.gmail !== true || health.services.calendar !== true) {
  throw new Error("health did not probe Gmail and Calendar");
}
const signedHealth = post(envelope({
  ts: Math.floor(Date.now() / 1000),
  action: "health",
  payload: {},
}));
if (!signedHealth.ok || !signedHealth.healthy || !signedHealth.services.calendar) {
  throw new Error("signed health failed");
}

console.log("Code.gs handlers: OK");
console.log("sent:", sent.length, "events:", events.length);
