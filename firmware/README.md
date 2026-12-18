# Firmware dei nodi

| Sketch | Scheda | Enigmi | Attuatori |
| --- | --- | --- | --- |
| `N1/N1.ino` | Lolin NodeMCU v3 (ESP8266) | E1 RFID, E3 tilt switch, E7 bottone A, tilt switch sul coperchio (forzatura) | servo della scatola |
| `N2/N2.ino` | Arduino Uno R4 WiFi | E2 fiamma, E4 IR, E5 due Hall, E6 joystick, E7 bottone B | LED RGB, luce della stanza, buzzer |

I nodi non conoscono le regole del gioco. Leggono i sensori, mandano all'edge **solo i cambi di stato** ed eseguono i comandi confermandoli con un ack. Le soluzioni stanno solo nel `room_config.json` dell'edge.

## Prima di caricare

1. **Librerie** (Library Manager dell'IDE Arduino):
   - `PubSubClient` di Nick O'Leary (quella del Lab 6)
   - `ArduinoJson` di Benoit Blanchon, versione 7.x
   - solo N1: `MFRC522` di GithubCommunity
   - solo N2: `IRremote` di Armin Joachimsmeyer, versione 4.x
2. **Schede**: "NodeMCU 1.0 (ESP-12E Module)" per N1, "Arduino UNO R4 WiFi" per N2.
3. **Credenziali**: in ogni cartella copiate `secrets.example.h` in `secrets.h` e scriveteci rete WiFi e IP del laptop. `secrets.h` è nel `.gitignore`, quindi non finisce su GitHub.
4. **Broker raggiungibile dalla LAN**: Mosquitto ascolta già su tutte le interfacce (porta 1883), ma su Windows va aperta la porta 1883 nel firewall per le reti private. L'IP del laptop si legge con `ipconfig`.

## Collegamenti

### N1 – NodeMCU (tutto a 3,3 V)

| Componente | Pin | Note |
| --- | --- | --- |
| RC522 | SDA→D8, SCK→D5, MOSI→D7, MISO→D6, RST→D0, 3.3V→3V3 | mai al 5 V |
| Tilt switch E3 (`tilt_1`) | D1 ↔ GND | dentro l'oggetto, dritto quando l'oggetto è dritto |
| Tilt switch coperchio (`box_lid`) | D2 ↔ GND | sotto il coperchio, dritto quando il coperchio è chiuso |
| Bottone A (`btn_a`) | D3 ↔ GND | non tenerlo premuto all'accensione (D3 decide il boot) |
| Servo (`servo_1`) | segnale→D4 | +5 V da alimentatore esterno, GND in comune con la NodeMCU |
| Pulsante di emergenza | RX ↔ pulsante ↔ GND | vedi sotto |

I tilt switch usano il pull-up interno: dritti chiudono il contatto (LOW), inclinati o capovolti lo aprono (HIGH). Per E3 "up" è l'oggetto dritto, "down" capovolto. Il tilt switch del coperchio fa partire un allarme di forzatura (`{"type":"tamper","sensor":"box_lid"}`) se il coperchio si apre mentre il servo tiene la scatola chiusa, cioè prima di E1. Dopo E1 o durante l'emergenza non scatta. Gli angoli del servo (0° chiuso, 90° aperto) si cambiano in cima allo sketch.

### N2 – Uno R4 WiFi

| Componente | Pin | Note |
| --- | --- | --- |
| Sensore di fiamma (`flame_1`) | AO→A0, VCC→5V | fiamma = valore **sotto** la soglia |
| Ricevitore IR (`ir_1`) | OUT→D2, VCC→5V | |
| Hall n. 1 e n. 2 (`hall_1`, `hall_2`) | AO→A1 e A2, VCC→5V | calamita giusta = valore **sopra** la soglia |
| Joystick (`joystick`) | VRx→A3, VRy→A4, +5V→5V | all'accensione misura il centro (sul Serial: "Joystick, centro: …", circa 512,512); se è sbagliato si corregge da solo dopo 1,5 s di levetta ferma |
| Bottone B (`btn_b`) | D4 ↔ GND | |
| LED RGB (`led_rgb`) | blu→D10, rosso→D11 | resistenze da 220 Ω, comune a GND |
| Luce della stanza (`room_led`) | D5 | LED con resistenza |
| Buzzer | D8 | passivo; per un buzzer attivo `BUZZER_ACTIVE true` |
| Pulsante di emergenza | A5 | vedi sotto |

### Pulsante di emergenza (FR10)

Un solo pulsante, letto da **tutte e due** le schede, così ognuna mette in sicurezza i propri attuatori anche senza rete:

```
 3.3V di N2 ──[10 kΩ]──┬──────────── A5 di N2
                       ├──────────── RX di N1
                       └──[pulsante]── GND (GND di N1 e N2 in comune)
```

- La resistenza va al **3.3V** dell'R4, **mai al 5V**: la stessa linea entra nella NodeMCU, che regge solo 3,3 V.
- N2 legge la linea con `analogRead` (premuto = sotto 300), perché sull'R4 3,3 V non sono sicuri come livello alto digitale.
- Su N1 il pin RX diventa un ingresso: per questo il monitor seriale di N1 **trasmette soltanto** (va benissimo per il debug), e il caricamento dello sketch funziona normalmente purché il pulsante non sia premuto.
- Per provare N2 **senza** il pulsante collegato mettete `EMERGENCY_WIRED false`, altrimenti A5 scollegato fa scattare l'emergenza a caso.

Cosa fa ciascun nodo quando il pulsante è premuto per 20 ms:

- **N1** apre la scatola e poi stacca il servo, così il coperchio si apre anche a mano.
- **N2** spegne buzzer, effetti e LED RGB e accende la luce della stanza al massimo.
- Poi entrambi mandano `{"type":"emergency"}`, in coda se la rete non c'è. Restano in emergenza fino al `reset` del game master, che viene rifiutato finché il pulsante è ancora premuto. Durante l'emergenza N1 non accetta `lock`: la scatola resta aperta.

## Messaggi MQTT

Tutti i topic hanno il prefisso `escape/room1/`.

| Topic | Verso | Payload |
| --- | --- | --- |
| `node/N1/event`, `node/N2/event` | nodo → edge | `{"seq":…, "type":"input"\|"action", "sensor":"rfid_1", "value":"04A1B2C3"}`<br>`{"seq":…, "type":"ack", "cmd_id":"c-3f9a-0007"}`<br>`{"seq":…, "type":"emergency"}`<br>`{"seq":…, "type":"tamper", "sensor":"box_lid"}` (solo N1) |
| `node/<id>/status` | nodo → edge (retained, anche come *last will*) | `{"online":true\|false, "battery":null}` |
| `node/<id>/cmd` | edge → nodo | N1: `{"cmd_id","action":"unlock"\|"lock","target":"servo_1"}`<br>N2: `{"cmd_id","action":"set","target":"led_rgb","value":"red"\|"blue"\|"off"}`<br>tutti e due: `{"cmd_id","action":"reset"}` |
| `node/<id>/config` | edge → nodo (retained) | soglie e debounce dei sensori, presi da `sensor_params` del config |
| `fx/cmd` | edge → N2 | `{"effect":"victory"\|"defeat"\|"disturb", "duration_ms":…}` |

Valori mandati per sensore:

| Sensore | Tipo | Valore | Quando |
| --- | --- | --- | --- |
| `rfid_1` | input | UID in esadecimale maiuscolo, es. `04A1B2C3` | a ogni tag appoggiato; lo stesso tag tenuto fermo non si rimanda |
| `tilt_1` | action | `up` / `down` | quando l'orientamento cambia e resta fermo per 300 ms (`debounce_ms` nel config) |
| `flame_1`, `hall_1`, `hall_2` | action | `1` / `0` | sui cambi di stato |
| `ir_1` | input | `0`…`9`, `OK` (tasto PLAY/PAUSE), nomi degli altri tasti | a ogni tasto; il tasto tenuto premuto non ripete |
| `joystick` | action | `up` / `down` / `left` / `right` | quando la levetta supera la soglia o cambia direzione; tenuta inclinata, la mossa si ripete ogni `repeat_ms` (dopo 350 ms) |
| `btn_a`, `btn_b` | action | `1` | alla pressione |

Altre scelte:

- **`seq` parte da un numero casuale** a ogni accensione: l'edge scarta i `seq` già visti, e ripartire da 1 dopo un riavvio farebbe scartare eventi buoni.
- **Comandi ripetuti**: se l'edge ritrasmette un `cmd_id` già eseguito, il nodo rimanda solo l'ack. Per questo il `cmd_id` contiene un prefisso casuale scelto a ogni avvio dell'edge (`c-3f9a-0007`): dopo un riavvio i numeri ripartono, ma gli id non coincidono con quelli che i nodi ricordano.
- **Dopo un `reset` o una riconnessione** i nodi rimandano lo stato attuale del tilt switch di E3, della fiamma e degli Hall, perché l'edge lo azzera a inizio partita.
- **PubSubClient pubblica solo con QoS 0.** Per non perdere eventi quando la rete cade, i nodi li tengono in una piccola coda e li mandano alla riconnessione, scartando quelli più vecchi di 5 s. I bottoni di E7 non vanno in coda: arrivando insieme in ritardo sembrerebbero simultanei. Per i comandi l'affidabilità la dà già l'ack con ritrasmissione dell'edge.
- **Risparmio energetico**: niente deep sleep. N1 usa il *modem sleep* dell'ESP8266, che tiene il WiFi agganciato.

## Prima prova

1. Avviate Mosquitto e l'edge come da README principale.
2. Su un altro terminale guardate tutto il traffico:
   ```
   mosquitto_sub -h localhost -t "escape/room1/#" -v
   ```
3. Accendete un nodo: devono comparire `node/N1/status {"online":true,…}` e poi, muovendo i sensori, gli eventi.
4. **UID dei tag**: E1 usa due tag, già scritti in `edge/config/room_config.json` (`solution.sequence`: prima `2ACCD380`, il blu, poi `B9A16CE5`, il rosso). Se cambiate tag, appoggiateli e copiate lì gli UID che compaiono nel monitor seriale, **senza i due punti** e in maiuscolo.
5. **Joystick che non va in una direzione**: mettete `JOY_DEBUG true` in cima a `N2.ino` e guardate il Serial Monitor. Ogni 250 ms stampa le letture (`dx=…/soglia`, `dy=…/soglia`) e ogni mossa mandata (`joy mossa up`). Spingendo in su `dy` deve diventare negativo e superare la soglia; se diventa positivo, l'asse è invertito (`JOY_INVERT_Y true`). Sul display, una mossa contro un muro fa lampeggiare di rosso la cella colpita.
6. **Regolazioni**, in cima a `N2.ino`: se il joystick ha le direzioni scambiate (`JOY_INVERT_X`, `JOY_INVERT_Y`), se la calamita abbassa il valore invece di alzarlo (`HALL_INVERT`), se il LED RGB è ad anodo comune (`LED_COMMON_ANODE`). Le soglie invece si cambiano in `sensor_params` del config, senza ricaricare lo sketch.
7. **Partita di prova**: avviate una partita dall'API del game master e giocatela con i sensori veri.

## Da verificare sulla scheda

- Gli sketch hanno superato un controllo di sintassi, ma non sono stati compilati con i core ESP8266 e Renesas né provati sull'hardware.
- Sull'R4 il ricevitore IR e `tone()` usano entrambi un timer: se il telecomando smette di funzionare mentre suona il buzzer, ditemelo.
- Sull'R4 `WiFi.begin` blocca per qualche secondo, e lo sketch lo riprova ogni 10 s finché la rete non torna. In quei secondi N2 non legge niente, nemmeno il pulsante di emergenza: N2 però comanda solo luci e buzzer, mentre la scatola sta su N1, che si riconnette senza bloccare il loop.
