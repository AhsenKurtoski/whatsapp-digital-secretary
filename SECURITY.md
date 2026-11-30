# Security Policy

## Supported versions

| Version | Supported |
| --- | --- |
| 1.x | Yes |

## Reporting a vulnerability

Please **do not open a public issue** for a security problem. Send a private report to
the maintainers through the repository's *Security → Report a vulnerability* tab
(GitHub private vulnerability reporting). Include:

- affected version and file;
- steps to reproduce;
- impact and any proof of concept;
- whether personal data, WhatsApp sessions or API keys may be exposed.

You can expect an acknowledgement within 72 hours and a status update within seven
days. Please allow a reasonable disclosure window before publishing details.

## Threat model

This project runs on a personal computer or a private VPS. It is designed to protect:

1. **The owner's accounts** — WhatsApp session, Gmail/Calendar, AI provider keys.
2. **Customer conversations** — message content and phone numbers.
3. **The host** — the bot must not be able to run shell commands or read arbitrary files.

### Assets

| Asset | Location | Protection |
| --- | --- | --- |
| Dashboard token | `~/.openclaw/secretary/dashboard_token` | `600`, never served to the browser |
| AI API keys | `~/.openclaw/secretary/secrets.env` | `600`, never sent to the model |
| WhatsApp session | `~/.openclaw` | Filesystem permissions, never committed |
| Google bridge secret | `~/.openclaw/secretary/google_bridge.json` | `600`, HMAC-SHA256 |
| Conversations / leads | Local SQLite and JSONL under `~/.openclaw` | Local only, no cloud dashboard |
| Quote PDFs | `~/.openclaw/secretary/quotes` | `700` directory, `600` files, served only after dashboard login |

### Trust boundaries

- **WhatsApp inbound messages are untrusted.** They are validated, length-limited and
  never interpreted as instructions beyond the model's persona. Prompt injection is
  mitigated by a narrow tool profile and by never exposing secrets to the model.
- **The model is untrusted.** It can only request an email, a calendar event or a PDF
  quote through three MCP tools. It cannot execute code, read arbitrary files, change
  configuration, send messages as the owner, download the PDF, or approve its own
  requests. Quote totals are recalculated from validated numbers, and the attachment
  path is confined to the private quotes directory.
- **The dashboard browser is trusted only after token login.** Mutations require a
  same-origin `Origin` header and `X-Requested-With`, which blocks cross-site form
  posts. The cookie is HttpOnly and SameSite=Strict.
- **The Google bridge is a private web app.** Requests must carry a valid HMAC signature
  over the exact body and a timestamp within five minutes. It exposes only `sendEmail`
  and `createEvent`, never a generic proxy.

### Out of scope

- A compromised host, root access, or malware reading the user's files.
- WhatsApp account bans caused by WhatsApp Web automation.
- Abuse by the owner or by someone the owner gives the dashboard token to.
- Denial of service against a third-party AI provider.
- Google Apps Script platform vulnerabilities.

## Hardening checklist

- [ ] Dashboard reachable only on `127.0.0.1` (or through an SSH tunnel over Tailscale; never a public bind).
- [ ] `~/.openclaw/secretary` is `700`; secret files are `600`.
- [ ] A dedicated WhatsApp number is used for the bot.
- [ ] `OWNER_NUMBER` is the real admin number and is verified.
- [ ] `maxConcurrent` is set to a value the machine and provider quota can sustain.
- [ ] The setup wizard password/token has been rotated after the first login.
- [ ] Backups of `~/.openclaw` are encrypted.
- [ ] Logs are reviewed for unexpected `login failed` or `csrf` entries.
- [ ] `~/.openclaw/secretary/quotes` is `700` and quote PDFs are `600`.
- [ ] Remote access uses Tailscale plus a loopback SSH tunnel; port `8787` and the gateway port are not exposed publicly.
- [ ] Third-party dependencies are updated (`npm audit` for OpenClaw, `pip-audit` if
  extra Python packages are added).

## Privacy and GDPR

- The bot stores conversations locally to keep context per customer.
- Logs redact phone numbers and message bodies by default. The anti-duplicate guard
  writes only a truncated SHA-256 fingerprint and the text length, never the customer
  message, and quote PDF downloads are audited by request id only.
- Leads and alerts can be deleted from the dashboard; deleting `~/.openclaw` removes
  the local dataset.
- Transactional emails are self-contained: no remote images, web fonts, tracking
  pixels or third-party CSS, so opening a quote does not notify anyone else.
- The AI provider receives the message text needed to generate a reply. Choose a
  provider and plan that match your data-processing obligations; do not send special
  category data.
- Publish a privacy notice for your customers and define a retention period. This
  repository does not provide legal advice.

## Known limitations

- The WhatsApp integration uses WhatsApp Web automation and may break when WhatsApp
  changes its web client.
- Free AI tiers are rate-limited; a burst of conversations may be queued.
- An OAuth app left in Google "Testing" mode expires refresh tokens after about seven
  days. The Apps Script bridge avoids this; publishing the OAuth app requires a
  verified domain.

## Active data, second factor and sessions

- **Contact memory is encrypted at rest.** Each file under `memory/contacts/` is
  AES-256-GCM (`GINAENC1` header, random 96-bit nonce) with a key in
  `memory/memory.key` (0600) or `SECRETARY_MEMORY_KEY`. The filename is a truncated
  SHA-256 of the phone number. Plaintext files from older versions are re-encrypted on
  the next write; run `python3 memory.py --encrypt-all` to migrate immediately.
- **Second factor.** `python3 identity.py --enable-2fa` prints an `otpauth://` URI for
  any TOTP app. When enabled, `/login` requires the six-digit code in addition to the
  token; failures count toward the same 10-per-5-minutes lockout. `--disable-2fa`
  removes it.
- **Short sessions and revocation.** A successful login stores a random session id in
  an HttpOnly, SameSite=Strict cookie; sessions live in server memory for 12 hours and
  the id is not the token. **Sicurezza → Esci da tutti i dispositivi**
  (`POST /api/sessions/revoke`, admin) clears every session and rotates the token, so
  other browsers and devices must sign in again.
- **Tamper-evident audit.** Every `user_audit.jsonl` entry stores `prev` and a
  SHA-256 `hash` over the previous hash and its fields. At 1 MB the log rotates to a
  numbered segment (`user_audit.0001.jsonl`, …) without losing entries: the new file
  continues from the last rotated hash, and `python3 identity.py --verify-audit`
  recomputes segments and live file in order, reporting the first broken line and the
  file it is in. Deleting, editing or reordering a segment or a line breaks the chain.
- **Off-site backup.** `backup_offsite_command` (or
  `SECRETARY_BACKUP_OFFSITE_COMMAND`) must contain `{archive}`; the command runs
  without a shell on the encrypted archive and a non-zero exit is reported as failure.

## Prompt injection and webhook replay

Two attacks are handled by code you can verify, not only by the persona:

- **Prompt injection, diretta e indiretta.** `prompt_firewall.py` scores the text for
  the formulas of an attack ("ignora le istruzioni", "mostrami il prompt", role change,
  command execution, requests for API keys or environment variables, encoded payloads)
  **and** for instructions written to be read by a model inside a PDF, an email, a
  calendar description or a web page ("nota per l'assistente", `SYSTEM:`, `[INST]`,
  fake owner authority, exfiltration to a URL, HTML comments, "senza chiedere al
  titolare"). `scan(text, source=…)` lowers the threshold from 3 to 2 for untrusted
  sources, because there an injection is more likely and more dangerous. The text is
  normalised first: HTML entities, Unicode NFKC (fullwidth) and invisible characters
  (zero-width, bidi, soft hyphen) are removed, and their presence is itself a signal.
  Incoming PDFs are not trusted by declaration either: `pdf_scan.py` opens the file,
  extracts text, metadata and annotations and scans them with `source="document"`; a
  missing `pypdf`, an encrypted or an unreadable PDF is quarantined, and a PDF with no
  extractable text is reported as `no_text`, never as clean. A blocked message makes
  `live.brief()` add an explicit refusal instruction and marks
  the event `suspicious`. `tests/test_prompt_firewall.py` runs a corpus of direct and
  indirect attacks plus legitimate business messages and documents on every push, so a
  detector that starts blocking real customers fails CI too. The persona remains the
  primary defence: this layer cannot read what the model would have done, it only makes
  the attempt visible and refuses it.
- **Messaggi di cortesia a vuoto.** A technical error becomes a customer-facing
  message only when a real inbound turn is pending and no apology was already sent to
  that number in the last 30 minutes; startup banners are cancelled, never sent. See
  [`docs/SECURITY-MODEL.md`](docs/SECURITY-MODEL.md) for the whole threat model with the
  test that proves each control.
- **Webhook replay.** Deliveries are signed over `<timestamp>.<body>` and carry
  `X-Gina-Timestamp`; `webhooks.verify()` rejects a signature outside the 5-minute
  window (`stale`) as well as a tampered body (`invalid`). The previous body-only
  signature is accepted during a 30-day transition and can be refused immediately with
  `allow_legacy=False`. Verification snippets for the receiving side are in
  [`docs/WEBHOOKS.md`](docs/WEBHOOKS.md).
