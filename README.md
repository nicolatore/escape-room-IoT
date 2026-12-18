# Smart Escape Room

Progetto del corso Internet of Things (Prof. Nitti, UniCa, A.A. 2026/27).

Un'escape room in cui gli oggetti della stanza sono "intelligenti": due nodi (N1 ESP8266, N2 Arduino Uno R4 WiFi) rilevano le azioni dei giocatori, un laptop (edge) fa girare il Digital Twin della stanza con tutta la logica di gioco, e un cloud serve spettatori e statistiche.

| Cartella | Contenuto | Stato |
| --- | --- | --- |
| `edge/` | Digital Twin, servizi, API del game master, broker MQTT, simulatore dei nodi | Fatto, con test |
| `firmware/` | Sketch di N1 e N2 (vedi [firmware/README.md](firmware/README.md)) | Provato sulle schede |
| `ui/` | Display giocatori e dashboard GM, servite dall'edge (vedi [ui/README.md](ui/README.md)) | Fatto, provato con il simulatore |
| `cloud/` | Web app e backend degli spettatori, statistiche (vedi [cloud/README.md](cloud/README.md)) | Fatto, in locale |

## Edge in breve

L'edge parte dallo scheletro del lab 8 ([Net4uCA/InternetOfThings_Architecture_Database_lecture](https://github.com/Net4uCA/InternetOfThings_Architecture_Database_lecture)) e ne mantiene i livelli:

```
edge/
├── app.py                         avvio: MongoDB, DT, gateway MQTT, timer, Flask
├── config/
│   ├── edge.yaml                  broker, porta HTTP, token del game master
│   ├── database.yaml              MongoDB (dallo scheletro)
│   └── room_config.json           il file di configurazione della stanza (FR5)
├── src/
│   ├── virtualization/            livello Virtualization
│   │   ├── templates/             template YAML: room, puzzle, node
│   │   ├── digital_replica/       DR Factory e Schema Registry (scheletro, piccola correzione)
│   │   ├── node_controller.py     controller della DR Nodo (F1)
│   │   └── config_validation.py   controlli sul config (F15)
│   ├── services/                  livello Services
│   │   ├── puzzle_evaluation.py   Valutazione enigmi (F2-F7)
│   │   ├── game_flow.py           Avanzamento partita (F2, F10, F14)
│   │   ├── timer_hints.py         Timer e indizi (F9)
│   │   ├── anti_tampering.py      Anti-forzatura (F8)
│   │   ├── interventions.py       Interventi (F13)
│   │   └── node_monitoring.py     Monitoraggio nodi (F11, F16)
│   ├── digital_twin/
│   │   └── escape_room.py         DT "Escape room": 10 DR + 6 servizi
│   └── application/
│       ├── api.py                 API del lab (/api/dt, /api/dr)
│       ├── game_api.py            API del game master (/api/game/...)
│       ├── mqtt_gateway.py        collegamento al broker
│       ├── ui_routes.py           serve le pagine di ui/ (/player, /gm)
│       └── runtime.py             montaggio del DT e timer
├── mosquitto/mosquitto.conf       broker locale, WebSocket, bridge (commentato)
├── tools/simulate_node.py         simula N1 e N2 via MQTT
└── tests/test_game.py             22 test di partita
```

### Avvio

Servono Python 3.10+, MongoDB e Mosquitto in locale.

```bash
cd edge
pip install -r requirements.txt
mosquitto -c mosquitto/mosquitto.conf -v      # terminale 1
python app.py                                 # terminale 2
```

Poi aprite `http://localhost:5000/player/` (display giocatori) e `http://localhost:5000/gm/` (dashboard del game master, con il token).

Prima della demo cambiate il token in `config/edge.yaml`.

### Provare senza hardware

```bash
TOKEN="cambia-questo-token"
curl -X POST localhost:5000/api/game/start -H "Authorization: Bearer $TOKEN" \
     -H "Content-Type: application/json" -d '{"team":"Prova"}'
python tools/simulate_node.py --demo          # gioca tutti e 7 gli enigmi
curl localhost:5000/api/game/state -H "Authorization: Bearer $TOKEN"
```

Senza `--demo` il simulatore è interattivo (`tag 2ACCD380`, `key 4`, `move up`, `both`, `emergency`, …: l'elenco è in testa al file).

### Test

```bash
cd edge && python -m pytest -q
```

I test usano un MongoDB finto (mongomock) e un orologio finto: coprono partita vinta e persa, errori a raffica (FR9), finestra di simultaneità (E7), interventi degli spettatori, comandi con conferma, duplicati MQTT, nodo che va offline e torna, emergenza e configurazione.

## API del game master

Tutte con header `Authorization: Bearer <token>`.

| Metodo | Percorso | Effetto |
| --- | --- | --- |
| POST | `/api/game/start` `{"team"}` | Nuova partita |
| POST | `/api/game/hint` `{"text"}` | Indizio ai giocatori |
| POST | `/api/game/unlock` | Considera risolto l'enigma attivo |
| POST | `/api/game/reset` | Stanza allo stato iniziale |
| POST | `/api/game/config` | Carica un nuovo `room_config.json` (solo a stanza ferma) |
| GET | `/api/game/state` | Stato completo per la dashboard |

## Nodo offline: pausa e ripresa

Se un nodo va offline (lo dice il suo *last will* su `node/<id>/status`) la partita passa allo stato `paused`: il timer si ferma, gli eventi dei nodi non risolvono enigmi (gli stati dei sensori si registrano comunque) e spettatori e game master non possono intervenire. Quando tutti i nodi sono di nuovo online la partita torna `running` dallo stesso enigma: la scadenza, l'attivazione dell'enigma (per l'indizio automatico) e un eventuale blocco si spostano in avanti della durata della pausa, che non conta neanche nel tempo totale delle statistiche. Al ritorno l'edge rimanda al nodo lo stato degli attuatori (servo, LED).

Il pulsante di emergenza è letto da tutti e due i nodi sulla stessa linea, e un nodo spento la tira giù: l'altro nodo vedrebbe un'emergenza finta. Per questo un'emergenza segnalata da un solo nodo, con l'altro ancora online, mette la partita in pausa e si conferma così:

- arriva anche dall'altro nodo → emergenza vera, fine partita;
- l'altro nodo va offline → era spento: emergenza annullata (alert `emergency_cancelled`); quando torna, il nodo che l'aveva segnalata riceve `reset` e lo stato dei suoi attuatori, e la partita riprende;
- l'altro nodo si ricollega (pubblica di nuovo `online`) → si è riavviato, anche se il broker non ha fatto in tempo a darlo offline: stesso caso di sopra. A ogni `online`, anche senza un `offline` prima, l'edge rimanda al nodo lo stato degli attuatori;
- nessuna delle due entro 15 s (`EMERGENCY_CONFIRM_S`) → emergenza vera.

I nodi mettono comunque in sicurezza i loro attuatori da soli, subito: la verifica riguarda solo lo stato della partita.

## Note per il firmware

- Ogni messaggio su `node/<id>/event` porta un `seq` che cresce di 1; dopo un riavvio riparte da 1 (l'edge lo sa dallo `status` online).
- Ogni comando su `node/<id>/cmd` va confermato con un evento `ack` con lo stesso `cmd_id`, ed eseguito una volta sola anche se arriva due volte.
- Dopo un `reset` (e all'avvio) i sensori a stato (fiamma, tilt switch di E3, hall) ripubblicano il loro stato attuale.
