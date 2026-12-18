# Cloud: spettatori e statistiche

Il cloud serve solo a chi è fuori dalla stanza: la diretta e gli interventi degli spettatori ("Osservatori", FR12 e FR13) e le statistiche (FR11). La partita non dipende dal cloud: se è spento o internet cade, si gioca lo stesso e i riassunti restano in coda nel bridge.

```
 edge (LAN)                                     cloud
 ┌──────────────┐  bridge MQTT, whitelist  ┌──────────────┐   HTTP + SSE   ┌──────────────┐
 │ Mosquitto    │ ── game/public ────────▶ │ Mosquitto    │ ◀────────────▶ │ telefoni     │
 │ :1883 :9001  │ ── game/access ────────▶ │ :1884        │                │ spettatori   │
 │              │ ── node/+/status ──────▶ │      │       │                └──────────────┘
 │              │ ── game/summary ───────▶ │      │       │
 │              │ ── game/history/clear ─▶ │      ▼       │
 │              │ ◀── spectator/intervention ── backend   │  Flask :8000 + MongoDB
 └──────────────┘                          └──────────────┘
```

- Le soluzioni non escono mai dalla LAN: il bridge porta in alto solo quei cinque topic. `game/history/clear` arriva dal pulsante "Clear statistiche" del game master e cancella riassunti, interventi e spettatori delle partite passate (quelli della partita aperta restano).
- Gli spettatori parlano solo con il backend, via HTTP. La diretta arriva con Server-Sent Events (`/api/stream`); il broker del cloud non è esposto.
- Ogni interazione dall'alto verso la stanza è un `spectator/intervention` già validato (flowchart F12).

## Avvio in locale

Il cloud gira come processo a parte, anche sullo stesso PC dell'edge. Servono MongoDB (lo stesso dell'edge va bene: il database si chiama `escape_cloud`) e un secondo Mosquitto sulla porta 1884. Il bridge è già attivo in `edge/mosquitto/mosquitto.conf` e punta a `127.0.0.1:1884`.

Su Windows (cmd), dalla cartella del repository:

```cmd
cd cloud
pip install -r requirements.txt
"C:\Program Files\mosquitto\mosquitto.exe" -c mosquitto\mosquitto.conf -v
```

In un altro terminale:

```cmd
cd cloud
python app.py
```

Ordine consigliato con l'edge: Mosquitto del cloud, Mosquitto dell'edge, `edge/app.py`, `cloud/app.py`. Funziona anche in un altro ordine: il bridge e i client si ricollegano da soli.

- Web app spettatori: `http://<IP-del-PC>:8000/` dal telefono, sulla stessa rete Wi-Fi (porta 8000 aperta nel firewall di Windows).
- Statistiche e classifica: `http://<IP-del-PC>:8000/stats/`.

Se il cloud gira su un altro PC, cambiate `address` nel bridge dell'edge con l'IP di quel PC.

## Come entra uno spettatore

1. Il game master avvia la partita: l'edge genera un codice di 5 caratteri e lo mostra nella dashboard ("Codice spettatori").
2. Lo spettatore apre la web app, scrive il codice e un nome.
3. Ha 3 interventi per partita (`max_interventions` nel config della stanza): indizio, ±20 s, luci e suoni, blocco dell'enigma per 10 s. Nella stanza compaiono con il suo nome ("L'Osservatore Giulia ha accelerato il Protocollo Eclissi: −20 s").

Il codice viaggia su un topic a parte, `game/access`, e non in `game/public`, perché `game/public` arriva agli spettatori. A ogni nuova partita il codice cambia e chi era dentro deve rientrare.

Limite noto: entrare con un nome diverso dà altri 3 interventi. Rientrare con lo stesso nome invece ritrova il contatore (utile se si perde il cookie).

## API

| Metodo | Endpoint | Chi | Cosa fa |
| --- | --- | --- | --- |
| POST | `/api/join` `{code, nickname}` | spettatore | Entra nella partita; 403 codice sbagliato, 409 nessuna partita |
| GET | `/api/me` | spettatore | Nome e interventi rimasti |
| GET | `/api/live` | chiunque | Enigmi risolti, enigma in corso, tempo, stanza online |
| GET | `/api/stream` | chiunque | Lo stesso, in diretta (SSE) |
| POST | `/api/intervention` `{type}` | spettatore | `hint`, `time_plus`, `time_minus`, `disturb`, `freeze`; 401 / 409 / 400 / 429 come in F12 |
| GET | `/api/stats` | chiunque | Partite, percentuale di vittorie, classifica, tempi medi per enigma |

## File

```
cloud/
├── app.py                 avvio: MongoDB, MQTT, Flask
├── config/cloud.yaml      broker, porta HTTP, MongoDB, chiave dei cookie
├── mosquitto/             broker del cloud (porta 1884)
├── src/
│   ├── live.py            ultimo stato della stanza in memoria
│   ├── store.py           spettatori, interventi, riassunti, statistiche (MongoDB)
│   ├── mqtt_link.py       collegamento al broker del cloud
│   └── api.py             API HTTP (F12, FR11, FR12)
├── web/                   web app spettatori e pagina delle statistiche
└── tests/test_cloud.py    8 test (mongomock)
```

Test: `cd cloud && python -m pytest -q`.

## Pubblicarlo online, più avanti

Il codice non cambia. Servono un server raggiungibile da internet (VPS o PaaS), il broker del cloud con TLS e password (righe commentate in `mosquitto/mosquitto.conf`), le stesse credenziali nel bridge dell'edge, e una `secret_key` vera in `cloud.yaml`.
