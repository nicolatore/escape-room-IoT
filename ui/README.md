# Interfacce della stanza

Due pagine statiche servite dall'edge (Flask, porta 5000). Non serve installare niente: basta avviare l'edge e Mosquitto come nel README principale.

| Pagina | Indirizzo | Chi la usa | Da dove prende i dati |
| --- | --- | --- | --- |
| Display giocatori | `http://<edge>:5000/player/` | la squadra, a tutto schermo (F11) | MQTT su WebSocket (porta 9001): `game/state` e `game/alert` |
| Dashboard game master | `http://<edge>:5000/gm/` | il game master, con il token di `config/edge.yaml` | API HTTP `/api/game/...`, aggiornate ogni secondo |

La web app degli spettatori non sta qui: va nel cloud, insieme al backend degli interventi.

## Display giocatori (`player/`)

Mostra solo quello che la squadra deve vedere, con i testi della storyline "Protocollo NOVA":

- schermata di attesa, apertura di NOVA all'avvio (20 s, o finché qualcuno tocca lo schermo), vittoria con il tempo impiegato, tempo scaduto, emergenza;
- timer, sistemi riattivati, indovinello dell'enigma in corso firmato "– E.L.";
- E4 ed E6 non hanno la porta: al suo posto c'è un pannello a tutta scena. Risolto l'enigma, il pannello diventa verde ("Accesso consentito") e si passa alla stanza dopo;
- E4: quattro caselle grandi che si riempiono mentre si digita sul telecomando; con il codice sbagliato tremano e compare "Porta chiusa: il broker non risponde.". Il codice (1883, la porta di MQTT senza TLS) si ricava dall'indovinello;
- E6: labirinto (25 × 17 celle, strada minima di 52 mosse, disegnato su canvas). La sonda si muove libera in tutte e quattro le direzioni, anche all'indietro; i muri la fermano, senza errori e senza ritorno all'inizio: il muro colpito lampeggia di rosso. Si vedono la scia delle celle già attraversate e l'uscita verde;
- "Memoria di NOVA": i messaggi di riattivazione (`reveal` nel config);
- indizi dell'enigma in corso (NOVA, sala di controllo, Osservatore), interventi degli spettatori, enigma congelato;
- dopo E4 lo sfondo cambia: la squadra è "entrata" nello studio del professore.

Il display non invia niente: i giocatori agiscono sugli oggetti. Si può puntare a un altro broker con `?broker=ws://192.168.1.10:9001` e cambiare prefisso con `&prefix=escape/room1/`.

## Dashboard del game master (`gm/`)

- codice spettatori della partita in corso, da dare a chi segue dalla web app del cloud;
- avvio partita (con il nome della squadra), reset della stanza (va confermato con una seconda pressione), sblocco dell'enigma attivo, indizio libero;
- "Clear statistiche": cancella tutto lo storico delle partite, sul laptop e nel cloud (va confermato con una seconda pressione; la partita in corso non viene toccata);
- tabella degli enigmi con stato, tempo, indizi usati; per E4 il codice digitato, per E6 quanti passi mancano all'uscita;
- avvisi con suono (emergenza, tentativi a caso, forzatura, nodo offline, comando non confermato, batteria);
- stato dei nodi con l'ultimo contatto e i comandi in attesa di conferma, interventi degli spettatori;
- caricamento di un nuovo `room_config.json` a stanza ferma, con gli errori di validazione;
- anteprima del display giocatori.

Il token resta nella scheda del browser (sessionStorage) finché non si chiude o si preme "Esci". Il browser blocca i suoni finché la pagina non è stata toccata: il clic su "Entra" basta a sbloccarli.

## File

```
ui/
├── index.html          pagina iniziale con i due link
├── shared/mqtt.min.js  MQTT.js 5.17 (licenza MIT in mqtt.LICENSE.md): niente CDN, la demo funziona offline
├── player/             display giocatori
└── gm/                 dashboard del game master
```

## Modifiche all'edge fatte per le interfacce

- `game/state` ora contiene anche `puzzle_id`, `duration_s`, `puzzles_total`, `elapsed_s` a partita finita e, per E6, il labirinto `maze` (righe di `#` muro, `.` corridoio, `S` partenza, `E` uscita), la posizione `maze_pos` `[x, y]`, le celle visitate `maze_visited` e i passi minimi all'uscita `maze_left` e l'ultima mossa ricevuta `maze_last` (`{dir, wall, t}`, anche contro un muro), mostrati al GM (tutto resta nella LAN: il bridge verso il cloud lascia passare solo `game/public`);
- un tentativo sbagliato su E1 o E4 mette `last_event.type = "error"`, così il display può dirlo;
- `GET /api/game/state` restituisce anche `interventions` e `server_time`;
- `src/application/ui_routes.py` serve le pagine.
- `room_config.json` ha indovinelli, indizi e messaggi di riattivazione presi dalla storyline al posto dei segnaposto.
