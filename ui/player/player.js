/* Display giocatori (FR3, FR6, FR8, FR10, FR13).
 *
 * Riceve tutto dal broker dell'edge via MQTT su WebSocket:
 *   <prefix>game/state  (retained) stato della partita visto dai giocatori
 *   <prefix>game/alert            avvisi: qui si usano solo emergency e brute_force
 *   <prefix>node/+/status (retained) nodi online/offline: con un nodo offline compare lo stallo
 * Invia solo il pulsante di emergenza (POST /api/game/emergency): per il resto i
 * giocatori agiscono sugli oggetti, non sullo schermo.
 *
 * Parametri opzionali nell'URL: ?broker=ws://host:9001&prefix=escape/room1/
 */
(function () {
  "use strict";

  const params = new URLSearchParams(location.search);
  const BROKER = params.get("broker") || `ws://${location.hostname || "localhost"}:9001`;
  const PREFIX = params.get("prefix") || "escape/room1/";
  const INTRO_MS = 20000;
  const TOAST_MS = 7000;
  const offlineNodes = new Set();   // dai messaggi node/<id>/status

  // Testi dalla storyline "Protocollo NOVA"
  const TEXT = {
    waiting: ["...segnale assente.", "NOVA è in attesa di visitatori."],
    intro: [
      "...segnale... ricevuto. Visitatori rilevati.",
      "Sono NOVA. O meglio, ciò che ne resta. Il professor Lumen ha avviato il Protocollo Eclissi e ha spento i miei sistemi, uno dopo l'altro. Non ricordo perché. Non ricordo dove sia andato.",
      "Tra {min} minuti il laboratorio si sigillerà. Per allora dovete riaccendere i miei sette sistemi. Il professore ha lasciato dei messaggi: io posso solo mostrarveli.",
      "Il primo sta comparendo adesso.",
    ],
    won: ["Tutti i sistemi online. Ricordo tutto, ora.", "Il professore non è scomparso: vi stava aspettando. Le porte si aprono.", "Tempo: {time}"],
    lost: ["Protocollo Eclissi completato. Laboratorio sigillato.", "Il professore dovrà aspettare la prossima squadra."],
    emergency: ["Partita interrotta per emergenza.", "Segnalazione da {by}."],
    paused: ["Nodo offline, in attesa di riavvio.", "La partita riprenderà esattamente dal punto in cui si è fermata."],
    pausedIdle: ["Nodo offline, in attesa di riavvio.", "La partita potrà iniziare appena tornerà online."],
    hint: {
      auto: "Vi vedo esitare. Ho recuperato un frammento dei suoi appunti...",
      gm: "Messaggio dalla sala di controllo.",
      spectator: "Un Osservatore vi manda un frammento degli appunti.",
    },
    hintLabel: { auto: "NOVA", gm: "Sala di controllo", spectator: "Un Osservatore" },
    error: { code: "Canale non trovato.", sequence: "Sequenza non riconosciuta. Riprovate." },
    bruteForce: "Troppi tentativi. Il professore odiava chi tirava a indovinare.",
  };

  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };
  const systems = (n, total) => `${n} ${n === 1 ? "sistema riattivato" : "sistemi riattivati"} su ${total}`;
  const fmt = (s) => {
    s = Math.max(0, Math.round(s));
    return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
  };
  const store = {
    get(k) { try { return sessionStorage.getItem(k); } catch (e) { return null; } },
    set(k, v) { try { sessionStorage.setItem(k, v); } catch (e) { /* niente */ } },
  };

  let state = null;
  let timer = { remaining: null, at: 0, running: false };
  let lastEventKey = null;       // per mostrare ogni evento una volta sola
  let firstState = true;
  let introUntil = 0;
  let toastTimer = null;
  let hintsSeen = 0;

  // --- timer locale: lo stato arriva solo quando cambia qualcosa -----------
  function tickTimer() {
    if (introUntil && performance.now() >= introUntil) {   // fine della schermata di apertura
      introUntil = 0;
      if ($("overlay").classList.contains("intro")) $("overlay").hidden = true;
    }
    if (timer.remaining == null) { $("timer").textContent = "--:--"; return; }
    let r = timer.remaining;
    if (timer.running) r -= (performance.now() - timer.at) / 1000;
    $("timer").textContent = fmt(r);
    $("timer").classList.toggle("low", timer.running && r <= 300);
  }
  setInterval(tickTimer, 250);

  // --- overlay ------------------------------------------------------------
  function overlay(kind, eyebrow, lines, foot) {
    const ov = $("overlay");
    if (!kind) { ov.hidden = true; return; }
    ov.className = `overlay ${kind}`;
    $("ov-eyebrow").textContent = eyebrow || "";
    const box = $("ov-text");
    box.replaceChildren(...lines.map((l) => el("p", null, l)));
    $("ov-foot").textContent = foot || "";
    ov.hidden = false;
  }
  $("overlay").addEventListener("click", () => {
    if (state && state.status === "running") { introUntil = 0; $("overlay").hidden = true; }
  });

  function toast(text, kind) {
    const t = $("toast");
    t.textContent = text;
    t.className = `toast ${kind || ""}`;
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, TOAST_MS);
  }

  // --- widget dell'enigma ---------------------------------------------------
  function renderCode(s) {
    const box = el("div", "code");
    const input = s.input || "";
    for (let i = 0; i < (s.code_length || 4); i++) {
      box.append(el("span", input[i] ? "" : "empty", input[i] || ""));
    }
    const wrap = el("div", "col");
    wrap.append(el("p", "muted", "Codice inserito"), box,
                el("p", "muted", "Premete OK sul telecomando per confermare."));
    return wrap;
  }

  // Labirinto "al buio": si vedono la sonda, la strada già fatta e l'uscita.
  // Una mossa sbagliata non sposta la sonda (il muro la ferma) e non la riporta indietro.
  function renderMaze(s) {
    const D = { up: [0, -1], down: [0, 1], left: [-1, 0], right: [1, 0] };
    const cells = [[0, 0]];
    for (const m of s.maze || []) {
      const [x, y] = cells[cells.length - 1];
      cells.push([x + D[m][0], y + D[m][1]]);
    }
    const PAD = 1;
    const xs = cells.map((c) => c[0]), ys = cells.map((c) => c[1]);
    const minX = Math.min(...xs) - PAD, minY = Math.min(...ys) - PAD;
    const cols = Math.max(...xs) + PAD - minX + 1, rows = Math.max(...ys) + PAD - minY + 1;
    const pos = Math.min(s.maze_pos || 0, cells.length - 1);
    const key = (x, y) => `${x},${y}`;
    const idx = new Map(cells.map((c, i) => [key(c[0], c[1]), i]));
    const grid = el("div", "maze");
    grid.style.gridTemplateColumns = `repeat(${cols}, 1fr)`;
    grid.setAttribute("role", "img");
    grid.setAttribute("aria-label", `Labirinto: passo ${pos} di ${cells.length - 1}`);
    for (let y = minY; y < minY + rows; y++) {
      for (let x = minX; x < minX + cols; x++) {
        const i = idx.get(key(x, y));
        let cls = "";
        if (i === pos) cls = "probe";
        else if (i === cells.length - 1) cls = "exit";
        else if (i !== undefined && i < pos) cls = "seen";
        grid.append(el("div", cls));
      }
    }
    const wrap = el("div", "col");
    wrap.append(grid, el("p", "muted", "Guidate la sonda (il punto luminoso) fino all'uscita verde con il joystick."));
    return wrap;
  }

  // --- rendering ------------------------------------------------------------
  function render(s) {
    const status = s.status;
    const total = s.puzzles_total || 7;
    const solved = s.solved || [];

    // timer
    timer = { remaining: s.remaining_s ?? null, at: performance.now(), running: status === "running" };
    tickTimer();

    // intestazione e avanzamento
    $("progress-label").textContent = status === "running" || solved.length
      ? systems(solved.length, total) : "In attesa della squadra";
    const steps = [];
    for (let i = 1; i <= total; i++) {
      const done = solved.includes(i);
      const cur = status === "running" && s.current === i;
      const li = el("li", done ? "done" : cur ? "current" : "", done ? `✓ S${i}` : cur ? `S${i} · in corso` : `S${i}`);
      if (cur) li.setAttribute("aria-current", "step");
      steps.push(li);
    }
    $("steps").replaceChildren(...steps);
    document.body.classList.toggle("studio", solved.includes(4));

    // enigma in corso
    if (status === "running" && s.title) {
      const name = s.title.replace(/^E\d+\s*·\s*/, "");
      $("puzzle-title").textContent = `Sistema ${s.current} · ${name}`;
      $("riddle").textContent = s.riddle || "";
      $("sign").textContent = s.riddle ? "– E.L." : "";
      let w = null;
      if (s.input !== undefined) w = renderCode(s);
      else if (s.maze) w = renderMaze(s);
      $("widget").replaceChildren(...(w ? [w] : []));
      $("frozen").hidden = s.puzzle_status !== "frozen";
    } else {
      $("puzzle-title").textContent = "";
      $("riddle").textContent = "";
      $("sign").textContent = "";
      $("widget").replaceChildren();
      $("frozen").hidden = true;
    }

    // indizi dell'enigma in corso
    const hints = (s.hints || []).filter((h) => h.puzzle === s.puzzle_id);
    if (hints.length) {
      $("hints").replaceChildren(...hints.map((h, i) => {
        const d = el("div", `hint${i >= hintsSeen ? " new" : ""}`);
        d.append(el("small", null, TEXT.hintLabel[h.source] || "Indizio"), el("p", null, h.text));
        return d;
      }));
    } else {
      $("hints").replaceChildren(el("p", "muted", "Nessun indizio per questo sistema."));
    }
    hintsSeen = hints.length;

    // memoria di NOVA (messaggi di riattivazione e informazioni sbloccate)
    const mem = (s.revealed || []).slice().reverse();
    $("memory-card").hidden = !mem.length || status !== "running";
    $("memory").className = "memory";
    $("memory").replaceChildren(...mem.slice(0, 3).map((t) => el("p", null, t)));

    // evento appena successo
    const ev = s.last_event || {};
    const evKey = ev.t != null ? `${ev.type}@${ev.t}` : null;
    if (evKey && evKey !== lastEventKey && !firstState) onEvent(ev, s);
    lastEventKey = evKey;

    // il pulsante di emergenza c'è solo durante la partita (anche in stallo)
    if (emergencySent && s.match_id !== emergencyMatch) emergencySent = false;  // nuova partita
    $("btn-emergency").hidden = emergencySent || !(status === "running" || status === "paused");

    // schermate a tutto schermo. Lo stallo vale anche a partita ferma: con un nodo
    // offline la stanza non è pronta, qualunque sia lo stato della partita.
    const ended = status === "won" || status === "lost" || status === "emergency";
    const stalled = ended ? [] : [...new Set([...(s.pause_nodes || []), ...offlineNodes])].sort();
    if (status === "running" && !stalled.length) {
      const introKey = `intro-${s.match_id}`;
      if (!store.get(introKey) && !solved.length) {
        store.set(introKey, "1");
        introUntil = performance.now() + INTRO_MS;
      }
      if (performance.now() < introUntil) {
        const min = Math.round((s.duration_s || 3600) / 60);
        overlay("intro", "NOVA", TEXT.intro.map((l) => l.replace("{min}", min)), "Tocca lo schermo per continuare");
      } else {
        overlay(null);
      }
    } else if (status === "won") {
      overlay("won", "Sistema 7 · Doppia chiave: riattivato",
              TEXT.won.map((l) => l.replace("{time}", fmt(s.elapsed_s ?? 0))), s.team ? `Squadra ${s.team}` : "");
    } else if (status === "lost") {
      overlay("lost", "Tempo scaduto", TEXT.lost, systems(solved.length, total));
    } else if (status === "emergency" || emergencySent) {
      showEmergency(s.emergency_by || (status === "emergency" ? "Game master" : myName()));
    } else if (status === "paused" || stalled.length) {
      showStall(stalled, status);
    } else {
      overlay("waiting", "Protocollo NOVA", TEXT.waiting, "Il game master avvierà la partita.");
    }
    firstState = false;
  }

  // --- pulsante di emergenza (FR10) ----------------------------------------
  let emergencySent = false, emergencyMatch = null;
  $("btn-emergency").addEventListener("click", () => {
    if (emergencySent) return;
    emergencySent = true;                       // schermata subito, senza aspettare l'edge
    emergencyMatch = state ? state.match_id : null;
    showEmergency(myName());
    $("btn-emergency").hidden = true;
    const send = (attempt) => fetch("/api/game/emergency", { method: "POST" })
      .catch(() => { if (attempt < 5) setTimeout(() => send(attempt + 1), 1000); });
    send(1);
  });

  // chi ha premuto il pulsante sul display: la squadra, se il GM le ha dato un nome
  function myName() {
    return (state && state.team && state.team.trim()) || "giocatori";
  }

  function showEmergency(by) {
    overlay("emergency", "Emergenza", TEXT.emergency.map((l) => l.replace("{by}", by)),
            "Il game master è stato avvisato. Uscite con calma.");
  }

  function showStall(nodes, status) {
    const inGame = status === "running" || status === "paused";
    overlay("paused", inGame ? "Partita in stallo" : "Stanza in stallo",
            inGame ? TEXT.paused : TEXT.pausedIdle,   // senza dire quale nodo: vedi node/+/status
            inGame ? "Il tempo è fermo. Non toccate niente: il game master è avvisato." : "Il game master è avvisato.");
  }

  function onEvent(ev, s) {
    if (ev.type === "solved") {
      const r = s.revealed || [];
      toast(r.length ? r[r.length - 1] : (ev.text || "Sistema riattivato."), "ok");
    } else if (ev.type === "error") {
      const kind = s.input !== undefined ? "code" : "sequence";
      toast(TEXT.error[kind], "bad");
      const code = document.querySelector(".code");
      if (code) { code.classList.remove("shake"); void code.offsetWidth; code.classList.add("shake"); }
    } else if (ev.type === "hint") {
      toast(TEXT.hint[ev.source] || "Nuovo indizio.");
    } else if (ev.type === "spectator" && ev.text) {
      toast(ev.text);
    }
  }

  // --- MQTT -----------------------------------------------------------------
  function setConn(ok, text) {
    $("conn").textContent = text;
    $("conn").classList.toggle("off", !ok);
  }

  const client = mqtt.connect(BROKER, { clientId: `display-${Math.random().toString(16).slice(2, 8)}`, reconnectPeriod: 2000 });
  client.on("connect", () => {
    setConn(true, "Collegato");
    firstState = true;   // al ricollegamento non ripetere l'ultimo evento
    client.subscribe([`${PREFIX}game/state`, `${PREFIX}game/alert`, `${PREFIX}node/+/status`], { qos: 1 });
    setTimeout(() => {   // broker raggiunto, ma l'edge non ha (ancora) pubblicato lo stato
      if (!state) overlay("waiting", "Protocollo NOVA", TEXT.waiting,
                          "Collegato al broker, ma nessuno stato dall'edge: controllate che app.py sia avviato.");
    }, 4000);
  });
  client.on("reconnect", () => setConn(false, "Riconnessione…"));
  client.on("offline", () => setConn(false, "Edge non raggiungibile"));
  client.on("error", () => setConn(false, "Edge non raggiungibile"));
  client.on("message", (topic, payload) => {
    let msg;
    try { msg = JSON.parse(payload.toString()); } catch (e) { return; }
    const t = topic.slice(PREFIX.length);
    if (t === "game/state") {
      state = msg;
      render(msg);
    } else if (t.startsWith("node/") && t.endsWith("/status")) {
      const id = t.split("/")[1];
      if (msg.online === false) offlineNodes.add(id); else offlineNodes.delete(id);
      if (state) render(state);
      else if (offlineNodes.size) showStall([...offlineNodes].sort(), null);
    } else if (t === "game/alert") {
      if (msg.type === "brute_force") toast(TEXT.bruteForce, "bad");
      // l'emergenza arriva anche come stato "emergency": qui basta il game/state
    }
  });

  overlay("waiting", "Protocollo NOVA", TEXT.waiting, "Collegamento all'edge…");
})();
