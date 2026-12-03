# Audit verificato: funzionalità, sicurezza e test

Data: 22 novembre 2026. **Revisione 3 dicembre 2026**: aggiornate le voci cambiate da
allora (webhook con timestamp, multimodalità, OCR dei PDF scansionati, orari fuori orario,
KPI delle richieste senza risposta) e riallineati i prossimi passi; le voci che restano
"da provare" non sono state promosse. Metodo: lettura del codice, esecuzione della suite
automatica (`bash scripts/verify.sh`, `python3 -m unittest discover -s tests`, coverage) e
degli script di self-test. Le voci che richiedono account reali o hardware specifico sono
marcate **da provare**, non "fatte": un test simulato non dimostra una consegna reale.

Legenda: **Sì** = implementato e coperto da test · **Parziale** = esiste una parte, manca
un pezzo dichiarato · **No** = assente · **Da provare** = serve la macchina/account reale.

## 1. Funzionalità richieste

| Funzionalità | Stato | Dove | Cosa manca davvero |
|---|---|---|---|
| Prenotazioni avanzate | **Parziale** | `approval_store.validate_calendar`, `dashboard._execute_calendar`, `bridge_client.create_event` | Solo **creazione** con approvazione. Modifica e annullamento di un evento dalla dashboard non esistono |
| Handoff intelligente | **Sì** | `memory.set_handoff`, `conversations.set_handoff`, pulsante **Prendi il controllo**, endpoint `POST /api/conversations/send` | La ripresa automatica del bot dopo chiusura non è configurabile |
| Listino e FAQ modificabili | **Sì** (dashboard) | `knowledge.py` (`inspect`/`upsert`/`remove`/`restore_backup`), `/api/knowledge`, scheda **Conoscenza** | Fonte obbligatoria lato server, filtro anti-istruzioni, voci senza id o rotte mostrate con avviso e corrette in place, ripristino da `.bak`, scrittura atomica 0600, solo admin e con audit. Il bot cita `Fonte: …`; senza voce non risponde e non inventa |
| Orari di lavoro | **Sì** | `live.closed_notice`/`is_closed`, campo `opening_hours` in config, `faq_answer` | Con orari strutturati configurati: risposta deterministica "siamo chiusi, riapriamo …" (con festivi via `closed_dates`) e FAQ orari che non dice "siamo aperti" a negozio chiuso. Senza config o con valori non validi la funzione si disattiva, non inventa |
| Follow-up automatici | **Sì** | `reminders.py`, timer `openclaw-secretary-reminders`, `stats.unanswered_leads`, `docs/ALWAYS_ON.md` | Promemoria anche per le richieste senza risposta dopo `reminder_lead_min_age_hours`; richiede il timer installato (di default c'è) |
| Gestione operatori | **Sì** | `identity.py` ruoli `viewer`/`operator`/`admin`, 403 sulle sezioni admin, audit firmato | — |
| Statistiche commerciali | **Sì** | `stats.py`: conversazioni, lead, preventivi emessi/approvati, `lead_conversion_rate`, valore approvato, handoff, `leads_unanswered`, `leads_unanswered_rate` | "Richiesta persa" è definita sui dati presenti: lead con numero che non ha mai ricevuto una risposta del bot e non è stato preso in mano da un operatore. Un lead senza numero non è attribuibile e resta fuori |
| Multi-business | **No** | — | Una installazione = una attività: una sola config, una sola memoria. Servirebbe partizionare config, memoria e coda per `business_id` |
| Notifiche avanzate | **Parziale** | `monitor.py` (urgenze/overdue), `digest.py`, `/api/alerts`, `/api/health/notify` | Classificazione "cliente importante" non configurabile; le urgenze sono euristiche |
| Ricerca conversazioni | **Sì** | `memory.search`, endpoint `/api/search`, riquadro conversazioni (Invio) | Cerca in messaggi e fatti di tutte le memorie, con dati personali mascherati; la lista caricata resta filtrabile a parte |
| Gestione allegati | **Parziale** | PDF in uscita (`quote_pdf`); in ingresso `pdf_scan.py` + OCR dei PDF scansionati in `media.process`; vocali e foto trascritti/letti ma non archiviati; `media.jsonl` registra solo metadati per le metriche | Foto e audio non sono classificati né archiviati; nessun allegato viene conservato, solo letto per la risposta. L'OCR legge le prime tre pagine di una scansione |

## 2. Sicurezza e privacy

| Verifica | Stato | Evidenza |
|---|---|---|
| Isolamento tra clienti | **Parziale** | Memoria cifrata per numero (`memory.py`, test `test_contact_file_is_encrypted_at_rest`), transcript redatti, ogni endpoint dashboard richiede ruolo. Non è un multi-tenant: chi ha ruolo `viewer`/`operator` vede tutte le conversazioni dell'attività |
| Nessun cliente ottiene dati altrui | **Da provare** | Non esiste una superficie pubblica per clienti: il rischio è lato dashboard. Serve un test avversariale su token condivisi e URL manipolati |
| Prompt injection (messaggi e allegati) | **Parziale** | `prompt_firewall.py` con soglia 2 per fonti non fidate, decodifica dei payload base64, normalizzazione degli omoglifi e scansione dei turni consecutivi (`scan_sequence`), corpus in CI (`tests/test_prompt_firewall.py`); `pdf_scan.py` apre i PDF, estrae testo/metadati/annotazioni e li scansiona (`tests/test_pdf_scan.py`); il testo prodotto dall'OCR dei PDF scansionati passa dallo stesso firewall (`tests/test_pdf_ocr.py`); persona e `docs/SECURITY-MODEL.md`. Un attacco in una forma mai vista può ancora passare |
| Webhook falsificati / replay | **Sì** | Firma HMAC-SHA256 su `<timestamp>.<corpo esatto>` con `X-Gina-Timestamp` e finestra anti-replay di 5 minuti (`webhooks.py`, `docs/WEBHOOKS.md`), confronto a tempo costante; test `tests/test_webhooks_signature.py` (firma, replay vecchio, timestamp non valido, self-test) e `test_gina_platform` | Un replay **dentro** la finestra di 5 minuti resta tecnicamente possibile: la finestra breve riduce l'esposizione, non la azzera. Per azioni critiche resta l'approvazione umana |
| Scadenza e revoca sessioni | **Sì** | `SESSION_TTL = 12h`, cookie `HttpOnly; SameSite=Strict`, `revoke_sessions()`, rotazione token, TOTP 2FA (`identity.py`) | — |
| Cifratura memoria, backup, credenziali | **Sì** | Memoria cifrata, backup scrypt + AES-GCM (`backup.py`), `secrets.env` 600, nessun segreto nel repo; test dedicati | La chiave locale vive in `~/.openclaw/secretary` con permessi 600: chi ha la shell dell'utente ha i dati |
| Export e cancellazione GDPR | **Sì** | `gdpr.py --export`, `--delete`, `--retention --apply`, inventario; test `test_delete_contact_removes_everything` | La cancellazione non riscrive i backup già creati: vanno ruotati |
| Dati personali nei log | **Sì** | Audit con numero ma **non** testo (`test_audit_stores_the_number_but_not_the_text`), redazione transcript, log senza chiavi | I log di OpenClaw/Node sono fuori dal controllo del progetto: vanno controllati a mano |
| Provider AI e conservazione documentati | **Sì** | `docs/GDPR.md`: responsabili, dati inviati, retention 180 giorni, base giuridica | — |
| Autorizzazioni operatori | **Sì** | `identity.role_allows`, 403, audit di ogni azione, test `test_conversations_and_handoff_permissions`, `test_admin_only_sections` | — |

## 3. WhatsApp e integrazioni

| Voce | Stato | Note |
|---|---|---|
| WhatsApp Cloud API ufficiale | **No, per scelta** | Il progetto usa OpenClaw su WhatsApp Web. `docs/WHATSAPP_BAN.md` descrive il rischio di restrizione del numero. Passare alla Cloud API è un cambio di architettura, non una configurazione |
| Stabilità connessione WhatsApp Web | **Da provare** | Watchdog + `Restart=always` coprono il processo, non la sessione: serve osservazione reale di 24–48 h |
| Riconnessione automatica | **Parziale** | `watchdog.py` riavvia gateway e dashboard; la nuova scansione QR resta manuale |
| Vocali e trascrizione | **Sì** (motori da provare) | `media.py`: whisper.cpp locale, Groq, Google AI Studio; testo passato al firewall come `attachment`. La voce è stata aggiornata il 3/12: la riga precedente era ferma a prima della v1.5 |
| Immagini e documenti ricevuti | **Parziale** | OCR di foto e di PDF scansionati (prime tre pagine), firewall su tutto; nessuna archiviazione (vedi "Gestione allegati") |
| Messaggi non consegnati | **Parziale** | `send_message` riporta l'errore di OpenClaw e non scrive in memoria; non c'è coda di retry |
| Webhook: retry e duplicati | **Parziale** | Firma HMAC, log consegne, stato per endpoint (`webhooks.deliveries`); nessun retry automatico né deduplica |
| Limiti di invio e rate limit | **Sì** | `quotas.py` (limiti giornalieri per provider), `rate_limit` dashboard (login, azioni, invio), backoff |
| Gmail con invio reale | **Da provare** | Test con bridge simulato verdi; la consegna reale richiede account e bridge autorizzato |
| Calendar: crea/modifica/elimina | **Parziale / da provare** | Solo creazione con approvazione; modifica ed eliminazione non implementate |

## 4. Test tecnici

| Voce | Stato | Comando / nota |
|---|---|---|
| Tutti i test automatici | **Sì** | `python3 -m unittest discover -s tests` |
| Copertura e regressioni | **Sì** | `bash scripts/coverage.sh`, gate 86% in CI |
| Installazione pulita Linux | **Da provare** | `docs/QUICKSTART.md` su VM nuova; qui i test girano in sandbox, non su una installazione da zero |
| Installazione pulita Windows WSL2 | **Da provare** | `docs/WSL.md` + `scripts/wsl_status.py`; serve il PC dell'utente |
| Macchina 2 GB RAM | **Da provare** | `python3 scripts/lowmem_check.py` + `scripts/footprint.py`; i numeri attuali sono misurati su 16 GB |
| 10 conversazioni contemporanee | **Parziale** | `max_concurrent` limita le chiamate AI; nessun test di carico reale con 10 chat |
| Ingresso offline completo (vocale + scansione → modello) | **Sì** | `tests/test_ingress_offline.py`: file veri, motori simulati da processi, iniezione bloccata, nessun motore → non letto. Non sostituisce la prova dal telefono, ma si rompe in CI se il percorso cambia |
| 50 messaggi in sequenza | **Parziale** | Test di coda e dedup esistono; manca la prova su gateway reale |
| Riavvio improvviso | **Parziale** | `Restart=always`, stato su file/SQLite; nessun test di kill -9 durante una scrittura |
| Backup e ripristino su altra macchina | **Parziale** | `backup.py create/verify/restore`, `scripts/restore_drill.py` (verifica, ripristino, hash) | La prova su un host diverso resta manuale: il drill dimostra archivio e ripristino, non un'altra macchina |
| Dashboard non raggiungibile pubblicamente | **Sì** | Bind su loopback per default, test `test_dashboard_url_is_loopback_only`; l'esposizione richiede `docs/REMOTE_ACCESS.md` e è opt-in |
| E2E con account WhatsApp e Google dedicati | **Da provare** | `docs/E2E.md`; richiede telefoni e account reali |

## 5. Repository e presentazione

| Voce | Stato |
|---|---|
| README coerente con la versione | Corretto: la riga "Latest release" indica la versione in `pyproject.toml` (1.5.0) e linka il changelog |
| README italiano sincronizzato | Sì, entrambi linkano le stesse guide |
| Demo video/GIF | **Manca**: richiede la registrazione sullo schermo dell'utente (`docs/WALKTHROUGH.md`); il repo non contiene il file |
| Case study | **Manca** |
| Diagramma architettura | Presente in `docs/` (testo); nessun diagramma immagine aggiornato |
| Screenshot | Presenti `docs/dashboard-preview*.png`; mancano approvazioni e conversazioni |
| Roadmap | Questo documento, sezione 6 |
| CHANGELOG per versione | Sì, con sezione Unreleased |
| Installazione su macchina pulita | **Da provare** (vedi sezione 4) |
| Licenze dipendenze | MIT per il progetto; dipendenze Python minime, Node/OpenClaw esterno. Manca un controllo automatico licenze in CI |
| About GitHub senza Docker | **Azione manuale**: si cambia solo dalle impostazioni del repository (o con l'integrazione GitHub), non dal codice |

## 6. Prossimi passi, in ordine di rischio

Fatto dopo l'audit del 22/11 (non è più in questa lista): firma dei webhook con timestamp
e finestra anti-replay (`webhooks.py`); OCR dei PDF scansionati; risposta fuori orario;
KPI delle richieste senza risposta; test di ingresso offline in CI.

1. **Test di prompt injection** con un corpus più largo (10–15 attacchi: base64, unicode,
   annotazioni PDF, istruzioni dentro un vocale trascritto): è l'unica difesa verificabile
   senza account.
2. **Prenotazioni complete**: modifica e annullamento evento con la stessa coda di
   approvazione della creazione; oggi esiste solo la creazione.
3. **Canale ufficiale WhatsApp Cloud API**: toglie il rischio di restrizione del numero
   (vedi `docs/WHATSAPP_BAN.md`); è un cambio di architettura, non una configurazione.
4. **Multi-business**: il cambio più grande; richiede `business_id` in config, memoria,
   audit e dashboard. Da pianificare, non improvvisare.

Da provare su hardware e account reali, non da implementare: installazione pulita Linux e
WSL2, macchina da 2 GB, 10 conversazioni in parallelo, backup ripristinato su un altro
host, OCR con poppler/tesseract reali e API Groq/Google reali, prova dal telefono.
6. **Cloud API WhatsApp**: valutazione separata, con costi e verifica di business Meta.
