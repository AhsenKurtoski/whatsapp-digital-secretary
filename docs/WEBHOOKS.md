# Webhook: firma, timestamp e anti-replay

Gli eventi escono dalla macchina solo verso endpoint che hai configurato tu
(`python3 webhooks.py --add ...`). Ogni consegna porta quattro intestazioni:

| Header | Esempio | Significato |
|---|---|---|
| `X-Gina-Event` | `lead.created` | Nome dell'evento |
| `X-Gina-Delivery` | `evt-1a2b3c…` | Id stabile dell'evento, uguale nei retry |
| `X-Gina-Timestamp` | `1764500000` | Secondi Unix della firma |
| `X-Gina-Signature` | `sha256=…` | HMAC-SHA256 di `<timestamp>.<corpo esatto>` |

La firma copre **timestamp e corpo**, non solo il corpo: una firma sul solo
corpo può essere riprodotta per sempre da chi la intercetta. La versione
precedente (firma sul solo corpo, senza timestamp) resta accettata durante la
transizione di 30 giorni, poi si rifiuta con `allow_legacy=False`.

## Verifica in Python

```python
import webhooks  # dal repository, oppure copia le due funzioni

ok = webhooks.verify(
    body=request_body,                 # bytes esatti ricevuti
    signature_value=headers["X-Gina-Signature"],
    timestamp=headers["X-Gina-Timestamp"],
    secret=MY_WEBHOOK_SECRET,
    tolerance=300,                     # 5 minuti
    allow_legacy=False,                # True solo durante la transizione
)
if not ok["ok"]:
    # ok["reason"] dice perché: "missing" | "invalid" | "stale" | "legacy"
    return 400
```

## Verifica in Node

```js
import crypto from "node:crypto";

function verifyGinaWebhook(body, headers, secret, toleranceSeconds = 300) {
  const stamp = headers["x-gina-timestamp"];
  const received = headers["x-gina-signature"] || "";
  if (!stamp) return { ok: false, reason: "missing" };
  const expected = "sha256=" + crypto
    .createHmac("sha256", secret)
    .update(`${stamp}.`)
    .update(body)                     // body come Buffer, mai come JSON riserializzato
    .digest("hex");
  if (received.length !== expected.length) return { ok: false, reason: "invalid" };
  if (!crypto.timingSafeEqual(Buffer.from(received), Buffer.from(expected))) {
    return { ok: false, reason: "invalid" };
  }
  const age = Math.abs(Date.now() / 1000 - Number(stamp));
  if (age > toleranceSeconds) return { ok: false, reason: "stale" };
  return { ok: true, reason: "ok" };
}
```

## Regole per chi riceve

1. Verifica sulla **stringa esatta** del corpo: non riserializzare il JSON.
2. Rifiuta `invalid`, `missing` e `stale`. Un `stale` è un replay o un retry
   troppo lento: rispondere 200 lo farebbe sembrare consegnato.
3. Usa `X-Gina-Delivery` (o `id` nel corpo) come chiave idempotente: i retry
   rimandano lo stesso id, quindi un evento già processato va scartato con 200.
4. Rispondi entro 5 secondi: la consegna ha timeout breve. Se fallisce, Gina
   mette l'evento in `webhooks_queue.json` e lo ritenta con backoff; dopo 24 ore
   o 6 tentativi lo scarta e lo registra.
5. Ruota il secret con `webhooks.py --remove` + `--add` (il secret nuovo viene
   stampato una sola volta).

## Coda e diagnosi

```bash
python3 webhooks.py --queue    # eventi in attesa, tentativi e più vecchio
python3 webhooks.py --flush    # forza un tentativo adesso
python3 webhooks.py --deliveries
```

Il watchdog ritenta la coda ogni cinque minuti. La coda contiene il corpo
dell'evento e il secret dell'endpoint: file `0600`, come il resto dello stato.

## Cosa non fa

Il timestamp non cripta nulla e non autentica il contenuto oltre la firma: chi
conosce il secret può firmare qualsiasi cosa. Tieni il secret fuori dal codice e
dal repository, e usa solo endpoint HTTPS (in HTTP è accettato solo loopback per
i test).
