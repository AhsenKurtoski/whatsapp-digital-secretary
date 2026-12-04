# GDPR: dati, basi giuridiche, retention e diritti

Gina è self-hosted: i dati restano sul computer del titolare, che ne è il
**titolare del trattamento**. Questo documento descrive cosa viene conservato,
dove, per quanto tempo e come si esercitano i diritti.

## Ruoli

| Soggetto | Ruolo GDPR | Note |
|---|---|---|
| Il titolare dell'attività | Titolare del trattamento | decide finalità e mezzi |
| Chi installa/gestisce il server | Responsabile se esterno | serve un DPA (template sotto) |
| Groq / Google (Gemini, Gmail, Calendar) | Responsabili/sub-responsabili | ricevono solo i dati necessari alla richiesta |
| Il cliente finale | Interessato | può chiedere accesso e cancellazione |

## Basi giuridiche

| Trattamento | Base giuridica | Riferimento |
|---|---|---|
| Rispondere a un messaggio WhatsApp | misure precontrattuali su richiesta dell'interessato | art. 6(1)(b) |
| Preparare un preventivo | misure precontrattuali | art. 6(1)(b) |
| Inviare email/eventi dopo approvazione | esecuzione del contratto o consenso implicito alla richiesta | art. 6(1)(b) |
| Conservare lo storico per assistenza | interesse legittimo del titolare | art. 6(1)(f) |
| Difesa da frodi e abusi | interesse legittimo | art. 6(1)(f) |
| Invio di comunicazioni commerciali | consenso esplicito, separato | art. 6(1)(a) |

Non c'è profilazione pubblicitaria e non c'è trasferimento a terzi per marketing.

## Dove finiscono i dati

| Dato | Dove | Chi lo vede |
|---|---|---|
| Messaggi WhatsApp e transcript | SQLite OpenClaw (`~/.openclaw/agents/...`) sul tuo computer | titolare e operatori autorizzati |
| Memoria per cliente (lingua, fatti, intenti) | `~/.openclaw/secretary/memory/` | dashboard locale |
| Lead, audit, alert | `~/.openclaw/secretary/*.jsonl` | dashboard locale |
| Preventivi e PDF | `~/.openclaw/secretary/quotes/` | dashboard locale, cliente via email |
| Email e calendario | account Google del titolare | titolare |
| Testo dei messaggi per la risposta | provider AI configurato (Groq/Gemini), via API | il provider, secondo i suoi termini |
| Testo dei PDF allegati | estratto in memoria da `pdf_scan.py` per la sola risposta; non salvato su disco né nei log | provider AI, come il testo del messaggio |

Il provider AI riceve il testo necessario a generare la risposta. Non viene usato
da questo progetto per addestrare modelli, ma **leggi i termini del provider**:
per dati molto sensibili disattiva il provider o usa un modello locale.

## Vocali, immagini e trascrizioni (v1.5)

- **Cosa si tratta**: il file audio o immagine in ingresso, il testo trascritto o letto con
  OCR, e il verdetto del firewall. Il file non viene conservato dal software: serve alla
  richiesta e viene rilasciato.
- **Dove finisce**: in memoria per costruire la risposta. Se il motore è locale
  (whisper.cpp, tesseract) nessun dato esce dalla macchina; se è un fornitore configurato
  (Groq, Google AI Studio) il file viene inviato a quel fornitore per la sola richiesta.
- **Base giuridica**: esecuzione di un contratto o misure precontrattuali (art. 6.1.b) per
  la richiesta del cliente; consenso o legittimo interesse per i dati accessori, come già
  documentato per la chat.
- **Retention**: nessuna copia del file; il testo non viene salvato su disco. Restano solo i
  fatti che il cliente conferma e che il titolare sceglie di ricordare, soggetti alla
  retention della memoria descritta sotto. La cancellazione (`gdpr.py`) copre anche quei
  fatti.
- **Informativa**: il titolare deve dire ai clienti che i vocali vengono trascritti e che
  possono essere elaborati da un fornitore AI. La pagina pubblica del progetto lo dichiara
  (privacy, sezione 9); il titolare resta responsabile della propria informativa.
- **Trasparenza AI**: il bot si presenta come assistente digitale (Regolamento UE sull'IA,
  art. 50). Non deve essere presentato ai clienti come una persona.
- **Sub-responsabili**: se si usa un fornitore di trascrizione, va aggiunto all'elenco dei
  sub-responsabili del titolare con il Paese di trattamento e le garanzie contrattuali.

## Retention

- Predefinita: **180 giorni** (`data_retention_days` in `config.json`).
- I backup cifrati ruotano a 7 copie (configurabile).
- I log tecnici ruotano a 512 KB / 2000 righe.
- L'audit della dashboard (`user_audit.jsonl`) ruota a 1 MB in segmenti numerati
  (`user_audit.0001.jsonl`, …): nessuna voce viene tagliata e la catena di hash resta
  verificabile con `python3 identity.py --verify-audit`.
- La memoria per cliente viene eliminata dal job di retention o su richiesta.

```bash
python3 gdpr.py --retention 180            # anteprima, nessuna modifica
python3 gdpr.py --retention 180 --apply    # applica
```

Aggiungi il job al timer notturno (es. `systemd` o cron):

```cron
30 3 * * * cd ~/whatsapp-digital-secretary && python3 gdpr.py --retention 180 --apply
```

## Diritti dell'interessato

```bash
# Accesso / portabilità: esporta tutto in JSON
python3 gdpr.py --export +393331112222 --out mario.json

# Cancellazione (diritto all'oblio): memoria, lead, audit, richieste e PDF
python3 gdpr.py --delete +393331112222 --yes

# Inventario dei dati conservati
python3 gdpr.py --report
```

Dalla dashboard (admin) le stesse azioni sono in `POST /api/gdpr/export` e
`POST /api/gdpr/delete` con `confirm: "DELETE"`; ogni operazione è registrata
nell'audit per utente.

## Copertura della cancellazione

`gdpr.py --delete` elimina il contatto da ogni archivio che contiene il suo
numero o il suo testo. La tabella dice anche cosa **non** cancella e perché:
un diritto all'oblio che lascia indietro una coda di invii falliti non è
completo.

| Archivio | Cosa contiene | `--delete` | Retention |
|---|---|---|---|
| `memory/contacts/*.json` (cifrato AES-256-GCM) | fatti, lingua, intenti, messaggi recenti | sì | sì (`last_seen`) |
| `leads.jsonl` | contatti raccolti, punteggio, intento | sì | sì (`ts`) |
| `lead_audit.jsonl` | storico delle decisioni sui lead | sì | sì (`ts`) |
| `alerts.jsonl` | avvisi operativi (handoff, errori) | sì | sì (`ts`) |
| `approvals.jsonl` | email, appuntamenti e preventivi in coda | sì | sì (`created_at`) |
| `quotes/*.pdf` | PDF dei preventivi | sì (quelli collegati) | seguono la richiesta |
| `outbound_queue.json` | invii falliti in attesa di retry | sì (`target`) | sì (`created_ts`) |
| `webhooks_queue.json` | eventi webhook falliti in attesa di retry | sì (nel corpo `data`) | sì (24 ore, poi scartati) |
| SQLite OpenClaw (`~/.openclaw/agents/…`) | conversazioni WhatsApp complete | **no**: strumenti OpenClaw | policy del gateway |
| `user_audit.jsonl` | chi ha fatto cosa nella dashboard | no (rendicontazione) | rotazione a 1 MB |
| backup cifrati | copie cifrate dello stato | no | rotazione a 7 copie |

L'inventario (`python3 gdpr.py --report`) riporta quanti file e quante righe
contiene ogni archivio, senza stampare i dati dei clienti.

## Retention in pratica

- Finestra predefinita: **180 giorni** (`data_retention_days` in `config.json`).
- `python3 gdpr.py --retention 180` mostra quanti elementi scadrebbero; con
  `--apply` li elimina davvero (memoria, lead, audit, alert, approvazioni, coda).
- Una riga senza data valida non viene cancellata a caso: resta, e il conteggio
  la esclude. Meglio conservare un dato che distruggerne uno ancora in uso.
- I backup cifrati non vengono riscritti dalla retention: scadono con la
  rotazione. Se un cliente chiede la cancellazione e i backup sono ancora
  conservati, il titolare deve saperlo (è nel registro sotto).

## Procedura per una richiesta dell'interessato

1. **Identità.** Chiedi conferma dal numero o dall'email con cui il cliente ha
   scritto; non accettare una richiesta che arriva da un terzo senza prova.
2. **Accesso/portabilità.** `python3 gdpr.py --export <numero> --out <file>`
   produce JSON con memoria, lead, audit e approvazioni. Consegnalo in modo
   sicuro (link temporaneo o file cifrato), non come allegato in chiaro.
3. **Cancellazione.** `python3 gdpr.py --delete <numero> --yes`. Poi cancella le
   conversazioni dal gateway OpenClaw e, se richiesto, i backup che le
   contengono (la rotazione li elimina, ma non immediatamente).
4. **Risposta.** Entro **un mese** (prorogabile di due per richieste complesse),
   indicando cosa è stato cancellato e cosa resta per obblighi di legge.
5. **Registra.** Annota richiesta, data e esito nel registro dei trattamenti: è
   la prova che il diritto è stato esercitato.

## Registro dei trattamenti (minimo)

| Finalità | Dati | Base giuridica | Conservazione | Destinatari |
|---|---|---|---|---|
| Rispondere ai clienti | numero, testo, nome | art. 6(1)(b) | 180 giorni | provider AI, WhatsApp |
| Preventivi | dati cliente, voci, importi, PDF | art. 6(1)(b) | 180 giorni + obblighi fiscali | cliente, Google (email) |
| Appuntamenti | nome, email, orari | art. 6(1)(b) | 180 giorni | Google Calendar |
| Sicurezza e audit | azioni admin, impronte | art. 6(1)(f) | rotazione 1 MB | nessuno |
| Backup | copia cifrata di quanto sopra | art. 6(1)(f) | 7 copie | destinazione scelta dal titolare |

Il registro completo va tenuto dal titolare (art. 30 GDPR): questo è il minimo
che il progetto può documentare.

## Violazione di dati (data breach)

Se un dispositivo o un account viene compromesso:

1. revoca il token (`python3 identity.py --revoke <nome>`) e le sessioni dalla
   dashboard, ruota le chiavi AI e le credenziali Google;
2. conserva i log (`user_audit.jsonl`, `guard.log`) senza modificarli;
3. valuta l'impatto su numeri, conversazioni e preventivi coinvolti;
4. se c'è rischio per i diritti delle persone, notifica al Garante entro **72
   ore** e, se il rischio è elevato, informa gli interessati.

## Misure di sicurezza tecniche

- memoria dei contatti cifrata AES-256-GCM, chiave in `memory.key` (0600);
- dashboard con token hashato, ruoli, 2FA TOTP opzionale, lockout sul login;
- audit concatenato con hash e verifica (`identity.py --verify-audit`);
- backup cifrati con verifica di integrità e ripristino testato;
- firewall prompt e guardia anti-raffica sui messaggi;
- lettura deterministica dei PDF prima del modello: un file cifrato o illeggibile va in
  quarantena e il testo estratto non viene conservato;
- header di sicurezza e niente segreti nel repository (`gitleaks` in CI).

Dettaglio completo in [`SECURITY.md`](../SECURITY.md) e
[`docs/SECURITY-MODEL.md`](SECURITY-MODEL.md).

## Sub-responsabili

| Fornitore | Trattamento | Garanzia da chiedere |
|---|---|---|
| Groq / Google (modello AI) | testo dei messaggi per generare la risposta | DPA, esclusione dell'addestramento, regione di elaborazione |
| Google (Gmail, Calendar) | email e appuntamenti approvati | DPA Google Workspace |
| WhatsApp / Meta | trasporto dei messaggi | termini del servizio |
| Destinazione dei backup | copia cifrata | DPA e cifratura a riposo |

Non ci sono cessioni a terzi per marketing e non c'è profilazione pubblicitaria.

**Cosa non viene cancellato automaticamente**: i messaggi nel database OpenClaw
e la sessione WhatsApp. Per una cancellazione completa elimina anche la sessione
del contatto da OpenClaw o usa la rotazione del numero (vedi
[`WHATSAPP_BAN.md`](WHATSAPP_BAN.md)); il comando `gdpr.py` ti dice quali file
restano e dove sono.

## Misure di sicurezza

- Dashboard solo su `127.0.0.1`, token locale, cookie HttpOnly, CSRF.
- Token utente salvati come SHA-256, ruoli admin/operatore/lettura.
- Backup cifrati AES-256-GCM (scrypt), chiave separata in `backup.key` (0600).
- Audit per utente di approvazioni, handoff, utenti, webhook e cancellazioni.
- Webhook firmati HMAC-SHA256, solo HTTPS.
- Nessun dato cliente nei log applicativi: i transcript sono redatti.

## DPA (template)

```text
ACCORDO SUL TRATTAMENTO DEI DATI PERSONALI (art. 28 GDPR)

Titolare: ______________________ (l'Attività)
Responsabile: __________________ (fornitore/consulente)

1. Oggetto: installazione, manutenzione e assistenza della segreteria digitale
   self-hosted descritta nel repository.
2. Durata: fino alla revoca dell'incarico.
3. Natura e finalità: trattamento dei dati dei clienti per risposte WhatsApp,
   preventivi, email e appuntamenti.
4. Categorie di interessati: clienti e potenziali clienti.
5. Dati trattati: nome, numero di telefono, email, contenuto dei messaggi,
   richieste commerciali.
6. Obblighi del responsabile:
   a. trattare i dati solo su istruzione documentata del titolare;
   b. garantire riservatezza delle persone autorizzate;
   c. adottare misure tecniche e organizzative adeguate (art. 32);
   d. notificare senza ritardo violazioni dei dati personali;
   e. assistere il titolare nell'esercizio dei diritti degli interessati;
   f. cancellare o restituire i dati alla fine del servizio;
   g. non trasferire i dati a terzi senza autorizzazione scritta.
7. Sub-responsabili: provider AI e Google Workspace, elencati nell'allegato.
8. Trasferimenti extra-UE: indicare garanzie (SCC) se applicabili.
9. Audit: il titolare può chiedere evidenze delle misure adottate.

Firma titolare: ______________  Firma responsabile: ______________
Data: ______________
```

## Cosa fare in caso di violazione

1. Contieni l'accesso (revoca token, scollega WhatsApp, ripristina un backup pulito).
2. Valuta rischio e categorie di dati coinvolti.
3. Notifica al Garante entro 72 ore se il rischio è rilevante.
4. Informa gli interessati se il rischio è elevato.
5. Registra l'incidente e le misure adottate.
