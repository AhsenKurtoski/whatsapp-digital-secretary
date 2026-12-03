# Installare Gina da zero (guida per chi non ha mai usato il terminale)

Questa guida porta dall'installazione alla prima prova, con **pochi comandi** e
spiegati uno per uno. Non serve una carta di credito e non ci sono servizi a
pagamento obbligatori.

Tempo indicativo: 15–20 minuti la prima volta.

---

## 1. Cosa ti serve

- Un computer o server **Linux**, oppure **Windows con WSL2** (Ubuntu).
- **OpenClaw già installato** e collegato al tuo WhatsApp: Gina è una segreteria
  che vive accanto a OpenClaw, non sostituisce WhatsApp.
- **Python 3.11 o superiore** (l'installer controlla e te lo dice).
- Il numero WhatsApp dell'attività e i dati base: nome attività, tuo nome, città,
  servizi, orari. Li chiede la procedura guidata.

Non serve: carta di credito, dominio, database esterno, account cloud a pagamento.

> Se non hai mai aperto un terminale: su Windows installa **Ubuntu da Microsoft
> Store** (è WSL2), aprilo e segui i comandi qui sotto dentro quella finestra.
> La guida completa per Windows è in [`docs/WSL.md`](docs/WSL.md).

---

## 2. Scarica il progetto

Apri il terminale e incolla questi due comandi, uno alla volta:

```bash
git clone https://github.com/AhsenKurtoski/whatsapp-digital-secretary.git
cd whatsapp-digital-secretary
```

Il primo scarica il progetto, il secondo entra nella cartella. Da qui in poi
resta in quella cartella.

Se `git` non è installato: `sudo apt update && sudo apt install -y git`.

---

## 3. Un comando solo

```bash
bash install.sh
```

È il comando principale. L'installer:

1. controlla Python e systemd;
2. installa da solo `cryptography` e `pypdf` se mancano (pip utente o venv);
3. se manca la configurazione dell'attività, apre la **procedura guidata** e ti
   fa le domande una alla volta;
4. installa dashboard, timer, plugin di sicurezza, helper Google e collegamento
   al gateway;
5. verifica che i tool e la dashboard rispondano;
6. stampa i **prossimi passi**.

Rispondi alle domande della procedura guidata con i dati veri della tua attività.
Non inventare prezzi o servizi: sono quelli che il bot userà con i clienti.

### Le chiavi AI

La procedura guidata crea `~/.openclaw/secretary/secrets.env`. Per leggere
vocali, foto e PDF servono chiavi **gratuite** (Groq e/o Google AI Studio) oppure
i motori locali. Apri il file con:

```bash
nano ~/.openclaw/secretary/secrets.env
```

Incolla una chiave per riga, salva con `Ctrl+O`, invio, ed esci con `Ctrl+X`.
Poi:

```bash
systemctl --user restart openclaw-gateway
```

Le chiavi non vanno mai incollate nella chat, in una issue o in un file del
repository.

---

## 4. Apri la dashboard

L'installer stampa un indirizzo simile a:

```
http://127.0.0.1:8787
```

Aprilo nel browser **sullo stesso computer** (o tramite il tunnel descritto in
[`docs/REMOTE_ACCESS.md`](docs/REMOTE_ACCESS.md), se lavori da un server). Il token è in:

```bash
cat ~/.openclaw/secretary/dashboard_token
```

Incollalo nella pagina di accesso. Da quel momento la dashboard è privata e
protetta.

Nella scheda **Conoscenza** puoi aggiungere listino e FAQ: ogni voce deve avere
una **fonte** (listino 2026, pagina servizi, documento…). Senza fonte non si
salva. Le modifiche valgono dal messaggio successivo e resta una copia
`knowledge.json.bak`, ripristinabile con un pulsante.

---

## 5. Prova che funzioni davvero

Un solo controllo, senza inviare niente:

```bash
python3 ~/.openclaw/secretary/phone_check.py
```

Deve finire con `Esito: pronto`. Poi, dal telefono, prova:

1. un **vocale** di 10 secondi con un dato (nome, orario, richiesta);
2. una **foto** di un foglio con nome e richiesta;
3. un **PDF** con testo vero dentro;
4. una domanda coperta dal listino: la risposta deve citare `Fonte: …`.

La checklist completa, con esiti attesi e cosa fare se qualcosa non torna, è nel
documento «Prova dal telefono» e in [`docs/TESTING.md`](docs/TESTING.md).

---

## 6. Se qualcosa non va

| Messaggio | Cosa significa | Cosa fare |
| --- | --- | --- |
| `python3: command not found` | Python non è installato o non è nel PATH | `sudo apt install -y python3 python3-venv` |
| `Python 3.11+ richiesto` | versione troppo vecchia | aggiorna Python (su Ubuntu: `sudo apt install python3`) |
| `externally-managed-environment` (PEP 668) | il sistema vieta pip globale | `sudo apt install python3-cryptography python3-pypdf`, oppure crea un venv e riattivalo |
| `systemd non disponibile` | non sei su Linux/WSL2 con systemd | usa Linux/WSL2, non PowerShell |
| `openclaw non trovato` | OpenClaw non è installato o non è nel PATH | installa OpenClaw e collega WhatsApp, poi rilancia `bash install.sh` |
| `Configurazione assente` | la procedura guidata non è partita (terminale non interattivo) | `python3 setup.py --wizard`, poi `bash install.sh` |
| dashboard non si apre | servizio fermo o porta occupata | `systemctl --user status openclaw-dashboard --no-pager` |
| token rifiutato | il token è cambiato | rileggi `~/.openclaw/secretary/dashboard_token` e riprova |
| il bot non legge i vocali | manca un motore | `python3 phone_check.py` e segui la lista «Cosa fare adesso» |

Se non capisci un errore, **non cancellare file a caso**: esegui

```bash
python3 ~/.openclaw/secretary/doctor.py
```

e incolla solo le righe del controllo che fallisce (senza chiavi o dati di
clienti).

---

## 7. Aggiornare

Dalla cartella del progetto:

```bash
git pull --ff-only
bash install.sh
python3 ~/.openclaw/secretary/doctor.py --short
```

`install.sh` ricopia il codice aggiornato e riavvia i servizi. I tuoi dati
(memorie, listino, preventivi, token) restano.

---

## 8. Backup e ripristino

- Il backup cifrato giornaliero si attiva con `bash install.sh --with-timer`.
- La chiave del backup è in `~/.openclaw/secretary/backup.key`: **senza quella
  chiave i backup non si aprono**. Copiala in un posto sicuro, fuori dal computer.
- Per verificare che un backup sia ripristinabile:

```bash
python3 scripts/restore_drill.py
```

- Per ripristinare il listino da una modifica sbagliata: dashboard → Conoscenza →
  **Ripristina backup**. La copia `knowledge.json.bak` viene creata a ogni
  salvataggio.

---

## 9. Cosa l'installer non fa (per trasparenza)

- Non attiva WhatsApp Cloud API: richiede un metodo di pagamento e resta fuori
  dal vincolo «niente carta». Gina usa il collegamento OpenClaw già esistente.
- Non installa `poppler-utils`/`tesseract` con `sudo` al posto tuo: se mancano,
  i PDF scansionati restano non letti (fail-closed, il bot lo dice) e
  `phone_check.py` spiega il comando `apt` esatto.
- Non crea un dominio pubblico né configura un reverse proxy: la dashboard è
  locale; per l'accesso da fuori segui [`docs/REMOTE_ACCESS.md`](docs/REMOTE_ACCESS.md).
- Non può verificare al posto tuo che le API gratuite rispondano: lo controlla
  `phone_check.py` con una chiave vera.

---

## 10. Dove trovare il resto

| Cosa | Dove |
| --- | --- |
| Panoramica e funzioni | [`README.it.md`](README.it.md) |
| Installazione Windows/WSL2 | [`docs/WSL.md`](docs/WSL.md) |
| Accesso da fuori casa | [`docs/REMOTE_ACCESS.md`](docs/REMOTE_ACCESS.md) |
| Prove dal telefono | [`docs/TESTING.md`](docs/TESTING.md) |
| Sicurezza e limiti dichiarati | [`SECURITY.md`](SECURITY.md), [`docs/AUDIT.md`](docs/AUDIT.md) |
| Avvio rapido | [`docs/QUICKSTART.md`](docs/QUICKSTART.md) |
