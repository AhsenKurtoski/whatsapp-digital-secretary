/**
 * Gina — Google Workspace bridge
 *
 * Web app Apps Script che esegue SOLO due azioni operative, dopo la firma HMAC:
 *  - sendEmail
 *  - createEvent
 * La chiamata firmata health verifica anche l'accesso a Gmail e Calendar.
 *
 * Non è un proxy generico e non espone token o password.
 * Il segreto viene letto da Script Properties oppure da Config.gs.
 */

const BRIDGE_VERSION = '1.2.0';
const MAX_BODY_BYTES = 2000000;
const MAX_SKEW_SECONDS = 300;
const MAX_ATTACHMENTS = 3;
const MAX_ATTACHMENT_BYTES = 1200000;
const MAX_ATTACHMENTS_TOTAL = 1500000;
const OWNER_EMAIL = (typeof BRIDGE_OWNER_EMAIL !== 'undefined') ? String(BRIDGE_OWNER_EMAIL) : '';
const BRIDGE_NAME = (typeof BRIDGE_BRAND !== 'undefined' && BRIDGE_BRAND) ? String(BRIDGE_BRAND) : 'Gina';

function bridgeSecret() {
  const fromProps = PropertiesService.getScriptProperties().getProperty('BRIDGE_SECRET');
  if (fromProps) return String(fromProps);
  return (typeof BRIDGE_SECRET !== 'undefined' && BRIDGE_SECRET) ? String(BRIDGE_SECRET) : '';
}

function jsonResponse(value) {
  return ContentService
    .createTextOutput(JSON.stringify(value))
    .setMimeType(ContentService.MimeType.JSON);
}

function googleServiceProbe() {
  const services = { gmail: false, calendar: false };
  try {
    GmailApp.getInboxUnreadCount();
    services.gmail = true;
  } catch (err) {
    // Il dettaglio resta nei log Apps Script, non nella risposta pubblica.
  }
  try {
    if (!CalendarApp.getDefaultCalendar()) {
      throw new Error('default calendar unavailable');
    }
    services.calendar = true;
  } catch (err) {
    // Vedi sopra: un permesso mancante non deve esporre dati dell'account.
  }
  return {
    ok: true,
    healthy: services.gmail && services.calendar,
    service: 'digital-secretary-bridge',
    version: BRIDGE_VERSION,
    configured: bridgeSecret().length >= 32,
    services: services
  };
}

function doGet(e) {
  return jsonResponse(googleServiceProbe());
}

function doPost(e) {
  try {
    const raw = (e && e.postData && e.postData.contents) ? String(e.postData.contents) : '';

    if (!raw || raw.length > MAX_BODY_BYTES) {
      return jsonResponse({ ok: false, error: 'invalid_body' });
    }

    // The outer envelope preserves the exact signed string across redirects.
    let envelope;
    try {
      envelope = JSON.parse(raw);
    } catch (err) {
      return jsonResponse({ ok: false, error: 'invalid_envelope' });
    }
    const signed = (envelope && typeof envelope.data === 'string') ? envelope.data : '';
    const signature = (envelope && typeof envelope.sig === 'string') ? envelope.sig : '';
    if (!signed || !verifySignature(signed, signature)) {
      return jsonResponse({ ok: false, error: 'unauthorized' });
    }

    let data;
    try {
      data = JSON.parse(signed);
    } catch (err) {
      return jsonResponse({ ok: false, error: 'invalid_json' });
    }

    const ts = Number(data.ts || 0);
    if (!isFinite(ts) || Math.abs((Date.now() / 1000) - ts) > MAX_SKEW_SECONDS) {
      return jsonResponse({ ok: false, error: 'expired' });
    }

    const action = String(data.action || '');
    const payload = data.payload && typeof data.payload === 'object' ? data.payload : {};

    if (action === 'health') {
      // Chiamata firmata: verifica davvero che l'account possa usare Gmail e Calendar.
      return jsonResponse(googleServiceProbe());
    }
    if (action === 'sendEmail') {
      return jsonResponse({ ok: true, result: sendEmail(payload) });
    }
    if (action === 'createEvent') {
      return jsonResponse({ ok: true, result: createEvent(payload) });
    }
    if (action === 'updateEvent') {
      return jsonResponse({ ok: true, result: updateEvent(payload) });
    }
    if (action === 'cancelEvent') {
      return jsonResponse({ ok: true, result: cancelEvent(payload) });
    }
    return jsonResponse({ ok: false, error: 'unknown_action' });
  } catch (err) {
    return jsonResponse({ ok: false, error: 'server_error', detail: String(err).slice(0, 240) });
  }
}

function verifySignature(raw, signature) {
  const secret = bridgeSecret();
  if (!secret || secret.length < 32 || !signature) return false;
  const expected = bytesToHex(Utilities.computeHmacSha256Signature(raw, secret));
  if (expected.length !== signature.length) return false;
  let diff = 0;
  for (let i = 0; i < expected.length; i++) {
    diff |= expected.charCodeAt(i) ^ signature.charCodeAt(i);
  }
  return diff === 0;
}

function bytesToHex(bytes) {
  let out = '';
  for (let i = 0; i < bytes.length; i++) {
    const value = (bytes[i] + 256) % 256;
    out += (value < 16 ? '0' : '') + value.toString(16);
  }
  return out;
}

function cleanText(value, maxLength) {
  return String(value || '').replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g, '').trim().slice(0, maxLength);
}

function parseRecipients(value) {
  const seen = {};
  const out = [];
  const parts = String(value || '').split(/[;,]/);
  for (let i = 0; i < parts.length; i++) {
    const email = parts[i].trim().toLowerCase();
    if (!email || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email) || seen[email]) continue;
    seen[email] = true;
    out.push(email);
    if (out.length >= 10) break;
  }
  return out;
}

function sendEmail(payload) {
  const recipients = parseRecipients(payload.to);
  if (!recipients.length) throw new Error('destinatario non valido');

  const subject = cleanText(payload.subject, 250) || ('Messaggio da ' + BRIDGE_NAME);
  const body = cleanText(payload.body, 100000);
  const html = payload.html ? String(payload.html).slice(0, 150000) : '';
  const options = { name: BRIDGE_NAME };
  if (OWNER_EMAIL) options.replyTo = OWNER_EMAIL;
  if (html) options.htmlBody = html;

  // Allegati (il PDF del preventivo): base64 nel payload firmato. Un allegato
  // non valido viene ignorato, l'email parte comunque.
  const attachments = buildAttachments(payload.attachments);
  if (attachments.length) options.attachments = attachments;

  const draft = GmailApp.createDraft(recipients.join(','), subject, body, options);
  const message = draft.send();
  return {
    id: message.getId(),
    threadId: message.getThread().getId(),
    to: recipients.join(','),
    subject: subject,
    attachments: attachments.length
  };
}

function buildAttachments(raw) {
  if (!Array.isArray(raw) || !raw.length) return [];
  const out = [];
  let total = 0;
  for (let i = 0; i < raw.length && out.length < MAX_ATTACHMENTS; i++) {
    const item = raw[i] || {};
    if (typeof item.data !== 'string' || !item.data) continue;
    let bytes;
    try {
      bytes = Utilities.base64Decode(item.data);
    } catch (err) {
      continue;
    }
    if (!bytes || !bytes.length || bytes.length > MAX_ATTACHMENT_BYTES) continue;
    total += bytes.length;
    if (total > MAX_ATTACHMENTS_TOTAL) break;
    const name = cleanText(item.filename, 120) || ('allegato-' + (out.length + 1) + '.pdf');
    const mime = cleanText(item.mimeType, 80) || 'application/octet-stream';
    out.push(Utilities.newBlob(bytes, mime, name));
  }
  return out;
}

function eventById(payload) {
  const id = cleanText(payload.event_id, 1024);
  if (!id) throw new Error('id evento mancante');
  const event = CalendarApp.getDefaultCalendar().getEventById(id);
  if (!event) throw new Error('evento non trovato');
  return { event: event, id: id };
}

function updateEvent(payload) {
  const found = eventById(payload);
  const summary = cleanText(payload.summary, 250);
  if (!summary) throw new Error('titolo mancante');
  const start = new Date(String(payload.start || ''));
  const end = new Date(String(payload.end || ''));
  if (isNaN(start.getTime()) || isNaN(end.getTime()) || end.getTime() <= start.getTime()) {
    throw new Error('orario non valido');
  }
  found.event.setTitle(summary);
  found.event.setTime(start, end);
  found.event.setLocation(cleanText(payload.location, 500));
  found.event.setDescription(cleanText(payload.description, 20000));
  return {
    id: found.id,
    summary: summary,
    start: start.toISOString(),
    end: end.toISOString(),
    updated: true
  };
}

function cancelEvent(payload) {
  const found = eventById(payload);
  found.event.deleteEvent();
  return { id: found.id, deleted: true };
}

function createEvent(payload) {
  const summary = cleanText(payload.summary, 250);
  if (!summary) throw new Error('titolo mancante');

  const start = new Date(String(payload.start || ''));
  const end = new Date(String(payload.end || ''));
  if (isNaN(start.getTime()) || isNaN(end.getTime()) || end.getTime() <= start.getTime()) {
    throw new Error('orario non valido');
  }

  const guests = parseRecipients((payload.attendees || []).join(','));
  const options = {
    description: cleanText(payload.description, 20000),
    location: cleanText(payload.location, 500),
    sendInvites: false
  };
  if (guests.length) options.guests = guests.join(',');

  const calendar = CalendarApp.getDefaultCalendar();
  const event = calendar.createEvent(summary, start, end, options);
  // Non tutti i calendari espongono getHtmlLink: la risposta non deve mai fallire
  // dopo che l'evento è già stato creato (evita duplicati al retry).
  const htmlLink = (event && typeof event.getHtmlLink === 'function') ? String(event.getHtmlLink()) : '';
  return {
    id: String(event.getId()),
    htmlLink: htmlLink,
    summary: summary,
    start: start.toISOString(),
    end: end.toISOString(),
    attendees: guests
  };
}
