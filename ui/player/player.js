/* Display giocatori (FR3, FR6, FR8, FR10, FR13): il laboratorio di NOVA.
 *
 * Riceve tutto dal broker dell'edge via MQTT su WebSocket:
 *   <prefix>game/state  (retained) stato della partita visto dai giocatori
 *   <prefix>game/alert            avvisi: qui si usa solo brute_force
 *   <prefix>node/+/status (retained) nodi online/offline: con un nodo offline compare lo stallo
 * Invia solo il pulsante di emergenza (POST /api/game/emergency): per il resto i
 * giocatori agiscono sugli oggetti, non sullo schermo.
 *
 * Ogni sistema è una stanza con una porta blindata: quando l'enigma è risolto la
 * serratura gira, la porta si apre e si passa alla stanza successiva. Indizi ed eventi
 * arrivano come messaggi a nuvoletta. I suoni sono generati dal browser (Web Audio).
 *
 * Parametri opzionali nell'URL: ?broker=ws://host:9001&prefix=escape/room1/
 */
(function () {
  "use strict";

  const params = new URLSearchParams(location.search);
  const BROKER = params.get("broker") || `ws://${location.hostname || "localhost"}:9001`;
  const PREFIX = params.get("prefix") || "escape/room1/";
  const INTRO_MS = 20000;
  const FEED_MAX = 30;
  const ROOM_COLORS = ["#5CE1FF", "#7CF5C9", "#B48CFF", "#FFB547", "#5CE1FF", "#FF7AD9", "#5DFFB0"];
  const offlineNodes = new Set();   // dai messaggi node/<id>/status

  // Testi dalla storyline "Protocollo NOVA"
  const TEXT = {
    waiting: ["...segnale assente.", "NOVA è in attesa di visitatori."],
    intro: [
      "...segnale... ricevuto. Visitatori rilevati.",
      "Sono NOVA. O meglio, ciò che ne resta. Il professor Lumen ha avviato il Protocollo Eclissi e ha spento i miei sistemi, uno dopo l'altro. Non ricordo perché. Non ricordo dove sia andato.",
      "Tra {min} minuti il laboratorio si sigillerà. Per allora dovete riaccendere i miei sette sistemi. Dietro ogni porta c'è un sistema: il professore ha lasciato dei messaggi, io posso solo mostrarveli.",
      "La prima porta è davanti a voi.",
    ],
    won: ["Tutti i sistemi online. Ricordo tutto, ora.", "Il professore non è scomparso: vi stava aspettando. Le porte si aprono.", "Tempo: {time}"],
    lost: ["Protocollo Eclissi completato. Laboratorio sigillato.", "Il professore dovrà aspettare la prossima squadra."],
    emergency: ["Partita interrotta per emergenza.", "Segnalazione da {by}."],
    paused: ["Nodo offline, in attesa di riavvio.", "La partita riprenderà esattamente dal punto in cui si è fermata."],
    pausedIdle: ["Nodo offline, in attesa di riavvio.", "La partita potrà iniziare appena tornerà online."],
    hintLabel: { auto: "NOVA", gm: "Sala di controllo", spectator: "Un Osservatore" },
    error: { code: "Porta chiusa: il broker non risponde.", sequence: "Sequenza non riconosciuta. Riprovate." },
    bruteForce: "Troppi tentativi. Il professore odiava chi tirava a indovinare.",
    resumed: "Connessione ripristinata. Riprendiamo da dove eravamo.",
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
    get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* niente */ } },
  };
  const reduceMotion = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;

  let state = null;
  let timer = { remaining: null, at: 0, running: false, paused: false };
  let lastEventKey = null;       // per mostrare ogni evento una volta sola
  let firstState = true;
  let introUntil = 0;
  let lastStatus = null;

  // =========================================================================
  // Suoni: tutto sintetizzato, niente file. Il browser li permette solo dopo
  // il primo tocco o tasto: la schermata di apertura chiede proprio un tocco.
  // =========================================================================
  const audio = {
    ctx: null,
    on: store.get("nova-audio") !== "off",
    unlock() {
      if (!this.ctx) {
        const C = window.AudioContext || window.webkitAudioContext;
        if (!C) return;
        this.ctx = new C();
        this.master = this.ctx.createGain();
        this.master.gain.value = 0.55;
        this.master.connect(this.ctx.destination);
      }
      if (this.ctx.state === "suspended") this.ctx.resume();
    },
    ready() { return this.on && this.ctx && this.ctx.state === "running"; },
    tone(freq, dur, type = "sine", vol = 0.3, delay = 0, slideTo = null) {
      if (!this.ready()) return;
      const t = this.ctx.currentTime + delay;
      const o = this.ctx.createOscillator(), g = this.ctx.createGain();
      o.type = type;
      o.frequency.setValueAtTime(freq, t);
      if (slideTo) o.frequency.exponentialRampToValueAtTime(slideTo, t + dur);
      g.gain.setValueAtTime(0.0001, t);
      g.gain.exponentialRampToValueAtTime(vol, t + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
      o.connect(g).connect(this.master);
      o.start(t); o.stop(t + dur + 0.05);
    },
    noise(dur, vol = 0.25, delay = 0, from = 3000, to = 300, q = 0.8) {
      if (!this.ready()) return;
      const t = this.ctx.currentTime + delay;
      const len = Math.ceil(this.ctx.sampleRate * dur);
      const buf = this.ctx.createBuffer(1, len, this.ctx.sampleRate);
      const d = buf.getChannelData(0);
      for (let i = 0; i < len; i++) d[i] = Math.random() * 2 - 1;
      const src = this.ctx.createBufferSource(), f = this.ctx.createBiquadFilter(), g = this.ctx.createGain();
      src.buffer = buf;
      f.type = "bandpass"; f.Q.value = q;
      f.frequency.setValueAtTime(from, t);
      f.frequency.exponentialRampToValueAtTime(to, t + dur);
      g.gain.setValueAtTime(0.0001, t);
      g.gain.exponentialRampToValueAtTime(vol, t + 0.05);
      g.gain.exponentialRampToValueAtTime(0.0001, t + dur);
      src.connect(f).connect(g).connect(this.master);
      src.start(t); src.stop(t + dur + 0.05);
    },
    play(name) {
      switch (name) {
        case "unlock":   // serratura che gira e scatta
          this.tone(520, 0.12, "triangle", 0.25); this.tone(780, 0.16, "triangle", 0.25, 0.12);
          this.noise(0.12, 0.35, 0.45, 1800, 900, 2); break;
        case "door":     // porta pneumatica: sfiato e rombo
          this.noise(1.4, 0.32, 0, 4000, 350, 0.6); this.tone(70, 1.5, "sawtooth", 0.12, 0, 45); break;
        case "arrive":
          this.tone(330, 0.25, "sine", 0.18); this.tone(495, 0.35, "sine", 0.16, 0.12); break;
        case "message":
          this.tone(880, 0.09, "sine", 0.2); this.tone(1320, 0.14, "sine", 0.16, 0.08); break;
        case "error":
          this.tone(170, 0.16, "square", 0.16); this.tone(150, 0.22, "square", 0.16, 0.2); break;
        case "alarm":
          for (let i = 0; i < 4; i++) this.tone(620, 0.45, "sawtooth", 0.18, i * 0.5, 940); break;
        case "victory":
          [523, 659, 784, 1047, 1319].forEach((f, i) => this.tone(f, 0.5, "triangle", 0.22, i * 0.14)); break;
        case "defeat":
          [392, 311, 247, 196].forEach((f, i) => this.tone(f, 0.6, "sawtooth", 0.14, i * 0.35)); break;
        case "bump":     // sonda contro un muro
          this.tone(110, 0.09, "square", 0.12); break;
        case "stall":
          this.tone(420, 1.2, "sine", 0.2, 0, 60); break;
        case "freeze":
          this.tone(1800, 0.6, "sine", 0.12, 0, 600); this.noise(0.6, 0.12, 0, 8000, 2000, 1); break;
      }
    },
  };
  ["pointerdown", "keydown"].forEach((e) => window.addEventListener(e, () => audio.unlock(), { passive: true }));
  function renderAudioBtn() {
    $("btn-audio").textContent = audio.on ? "Audio attivo" : "Audio spento";
    $("btn-audio").setAttribute("aria-pressed", String(audio.on));
  }
  $("btn-audio").addEventListener("click", () => {
    audio.on = !audio.on;
    store.set("nova-audio", audio.on ? "on" : "off");
    renderAudioBtn();
    if (audio.on) { audio.unlock(); audio.play("message"); }
  });
  renderAudioBtn();

  // =========================================================================
  // Timer locale: lo stato arriva solo quando cambia qualcosa
  // =========================================================================
  function tickTimer() {
    if (introUntil && performance.now() >= introUntil) {   // fine della schermata di apertura
      introUntil = 0;
      if ($("overlay").classList.contains("intro")) $("overlay").hidden = true;
    }
    const t = $("timer");
    if (timer.remaining == null) { t.textContent = "--:--"; return; }
    let r = timer.remaining;
    if (timer.running) r -= (performance.now() - timer.at) / 1000;
    t.textContent = fmt(r);
    t.classList.toggle("low", timer.running && r <= 300);
    t.classList.toggle("frozen", timer.paused);
    $("timer-label").textContent = timer.paused ? "Tempo fermo" : "Sigillo del laboratorio tra";
  }
  setInterval(tickTimer, 250);

  // =========================================================================
  // Schermate a tutto schermo
  // =========================================================================
  function overlay(kind, eyebrow, lines, foot) {
    const ov = $("overlay");
    if (!kind) { ov.hidden = true; return; }
    ov.className = `overlay ${kind}`;
    $("ov-eyebrow").textContent = eyebrow || "";
    $("ov-text").replaceChildren(...lines.map((l) => el("p", null, l)));
    $("ov-foot").textContent = foot || "";
    ov.hidden = false;
  }
  $("overlay").addEventListener("click", () => {
    audio.unlock();
    if (state && state.status === "running" && $("overlay").classList.contains("intro")) {
      introUntil = 0; $("overlay").hidden = true;
      audio.play("arrive");
    }
  });

  // =========================================================================
  // Comunicazioni a nuvoletta
  // =========================================================================
  const feedSeen = new Set();
  let feedMatch;
  const SENDER = {
    nova: { name: "NOVA", av: "" },
    gm: { name: "Sala di controllo", av: "GM" },
    spectator: { name: "Un Osservatore", av: "OS" },
    system: { name: "Sistema", av: "!" },
  };
  function say(who, text, opts = {}) {
    if (opts.key) { if (feedSeen.has(opts.key)) return; feedSeen.add(opts.key); }
    const s = SENDER[who] || SENDER.nova;
    const m = el("div", `msg ${who} ${opts.kind || ""}`);
    const b = el("div", "bubble");
    b.append(el("small", null, opts.label || s.name));
    const p = el("p");
    b.append(p);
    m.append(el("span", "avatar", s.av), b);
    const feed = $("feed");
    feed.querySelector(".feed-empty")?.remove();
    feed.append(m);
    while (feed.children.length > FEED_MAX) feed.firstElementChild.remove();
    if (opts.quiet || reduceMotion) {
      p.textContent = text;
    } else {
      // NOVA "scrive": tre puntini, poi il messaggio
      const dots = el("span", "typing-dots");
      dots.append(el("i"), el("i"), el("i"));
      p.append(dots);
      setTimeout(() => { p.textContent = text; feed.scrollTop = feed.scrollHeight; audio.play(opts.sound || "message"); }, 700);
    }
    feed.scrollTop = feed.scrollHeight;
  }
  function resetFeed() {
    feedSeen.clear();
    $("feed").replaceChildren(el("p", "feed-empty", "Nessun messaggio. Gli indizi compariranno qui."));
  }
  resetFeed();

  function feedFromState(s, quiet) {
    if (s.match_id !== feedMatch) { feedMatch = s.match_id; resetFeed(); quiet = true; }
    (s.revealed || []).forEach((t, i) => {
      say("nova", t, { key: `rev#${i}`, kind: "memory", label: "Memoria di NOVA", quiet, sound: "arrive" });
    });
    (s.hints || []).forEach((h, i) => {
      if (h.puzzle !== s.puzzle_id && quiet) { feedSeen.add(`hint#${i}`); return; }   // vecchi enigmi: non al caricamento
      const who = h.source === "gm" ? "gm" : h.source === "spectator" ? "spectator" : "nova";
      say(who, h.text, { key: `hint#${i}`, label: `Indizio · ${TEXT.hintLabel[h.source] || "NOVA"}`, quiet });
    });
  }

  // =========================================================================
  // La stanza: porta, serratura e indovinello
  // =========================================================================
  let shownRoom = null;        // numero del sistema mostrato sulla porta
  let animating = false;
  let typingTimer = null;

  function setRoomColor(n) {
    document.documentElement.style.setProperty("--room", ROOM_COLORS[(Math.max(1, n) - 1) % ROOM_COLORS.length]);
  }

  // =========================================================================
  // E4 ed E6: niente porta. Un pannello a tutta scena con il codice o il labirinto.
  // =========================================================================
  let termMode = null;         // "code" | "maze" | null (porta)
  let termRoom = null;

  function showTerminal(mode, s, n) {
    const term = $("terminal");
    if (termMode !== mode || termRoom !== n) {
      termMode = mode; termRoom = n;
      term.className = `terminal mode-${mode}`;
      $("door-wrap").hidden = true;
      term.hidden = false;
      $("term-body").replaceChildren();
      if (mode === "maze") maze.mount($("term-body"));
      else maze.unmount();
    }
    if (mode === "code") renderBigCode(s); else maze.update(s);
  }

  function hideTerminal() {
    if (termMode === null) return;
    termMode = null; termRoom = null;
    maze.unmount();
    $("terminal").hidden = true;
    $("terminal").className = "terminal";
    $("door-wrap").hidden = false;
  }

  // E4: le quattro cifre grandi, riempite mentre si digita sul telecomando
  function renderBigCode(s) {
    const len = s.code_length || 4, input = s.input || "";
    let box = $("term-body").querySelector(".code");
    if (!box || box.children.length !== len) {
      box = el("div", "code");
      box.setAttribute("role", "status");
      for (let i = 0; i < len; i++) box.append(el("span", "empty"));
      $("term-body").replaceChildren(box);
    }
    [...box.children].forEach((span, i) => {
      const d = input[i] || "";
      if (span.textContent !== d) {
        span.textContent = d;
        span.classList.remove("pop");
        if (d) { void span.offsetWidth; span.classList.add("pop"); }
      }
      span.classList.toggle("empty", !d);
      span.classList.toggle("next", !d && i === input.length);
    });
    box.setAttribute("aria-label", `Codice: ${input.length} cifre su ${len}`);
    $("term-title").textContent = "Codice di accesso";
    $("term-status").textContent = `${input.length} / ${len}`;
    $("term-hint").textContent = "Digitate le cifre sul telecomando, poi OK per confermare";
  }

  // E6: labirinto enorme. La sonda si muove libera; i muri la fermano.
  // Disegnato su canvas: la sonda scivola da una cella all'altra e l'uscita pulsa.
  const maze = {
    canvas: null, rows: null, pos: null, from: null, movedAt: 0, visited: new Set(), raf: 0,
    bump: null, bumpAt: 0, lastKey: null,
    mount(parent) {
      this.canvas = el("canvas", "maze-canvas");
      this.canvas.setAttribute("role", "img");
      parent.append(this.canvas);
      this.rows = null; this.pos = null; this.from = null;
      const loop = () => { this.draw(); this.raf = requestAnimationFrame(loop); };
      cancelAnimationFrame(this.raf);
      this.raf = requestAnimationFrame(loop);
    },
    unmount() { cancelAnimationFrame(this.raf); this.raf = 0; this.canvas = null; },
    update(s) {
      if (!this.canvas || !s.maze) return;
      this.rows = s.maze;
      const p = s.maze_pos || [1, 1];
      if (!this.pos || this.pos[0] !== p[0] || this.pos[1] !== p[1]) {
        this.from = this.pos ? this.drawnPos() : p;
        this.pos = p.slice();
        this.movedAt = performance.now();
      }
      this.visited = new Set(s.maze_visited || []);
      const lm = s.maze_last;
      const key = lm ? `${lm.dir}@${lm.t}` : null;
      if (key && key !== this.lastKey && this.lastKey !== null && lm.wall) {
        this.bump = lm.dir; this.bumpAt = performance.now();
        audio.play("bump");
      }
      this.lastKey = key || "";
      $("term-title").textContent = "Rete interna · labirinto";
      $("term-status").textContent = `Celle esplorate ${this.visited.size}`;
      $("term-hint").textContent = "Joystick: guidate la sonda fino all'uscita verde. Tenete la levetta per correre.";
      this.canvas.setAttribute("aria-label", `Labirinto: sonda in colonna ${p[0]}, riga ${p[1]}`);
    },
    drawnPos() {
      const k = reduceMotion ? 1 : Math.min(1, (performance.now() - this.movedAt) / 120);
      return [this.from[0] + (this.pos[0] - this.from[0]) * k, this.from[1] + (this.pos[1] - this.from[1]) * k];
    },
    draw() {
      const c = this.canvas, rows = this.rows;
      if (!c || !rows || !c.clientWidth) return;
      const dpr = window.devicePixelRatio || 1;
      const W = Math.round(c.clientWidth * dpr), H = Math.round(c.clientHeight * dpr);
      if (c.width !== W || c.height !== H) { c.width = W; c.height = H; }
      const g = c.getContext("2d");
      const cols = rows[0].length, nr = rows.length;
      const cell = Math.floor(Math.min(W / cols, H / nr));
      const ox = Math.floor((W - cell * cols) / 2), oy = Math.floor((H - cell * nr) / 2);
      const room = getComputedStyle(document.documentElement).getPropertyValue("--room").trim() || "#5CE1FF";
      const t = performance.now() / 1000;
      g.clearRect(0, 0, W, H);
      g.fillStyle = "#050B16";
      g.fillRect(ox, oy, cell * cols, cell * nr);
      // scia: celle già attraversate
      g.fillStyle = room; g.globalAlpha = 0.16;
      for (const i of this.visited) g.fillRect(ox + (i % cols) * cell, oy + Math.floor(i / cols) * cell, cell, cell);
      g.globalAlpha = 1;
      // muri
      for (let y = 0; y < nr; y++) {
        const r = rows[y];
        for (let x = 0; x < cols; x++) {
          const ch = r[x];
          if (ch === "#") {
            g.fillStyle = "#1A2740";
            g.fillRect(ox + x * cell, oy + y * cell, cell, cell);
            g.fillStyle = "#24365A";
            g.fillRect(ox + x * cell, oy + y * cell, cell, Math.max(1, cell * 0.18));
          } else if (ch === "E") {
            const a = 0.55 + 0.45 * Math.sin(t * 4);
            g.shadowColor = "#5DFFB0"; g.shadowBlur = cell * (0.8 + a);
            g.fillStyle = `rgba(93,255,176,${0.45 + 0.4 * a})`;
            g.fillRect(ox + x * cell + 2, oy + y * cell + 2, cell - 4, cell - 4);
            g.shadowBlur = 0;
          } else if (ch === "S") {
            g.strokeStyle = room; g.globalAlpha = 0.5; g.lineWidth = Math.max(1, cell * 0.08);
            g.strokeRect(ox + x * cell + cell * 0.2, oy + y * cell + cell * 0.2, cell * 0.6, cell * 0.6);
            g.globalAlpha = 1;
          }
        }
      }
      // sonda
      if (this.pos) {
        const [px, py] = this.drawnPos();
        const cx = ox + (px + 0.5) * cell, cy = oy + (py + 0.5) * cell;
        g.shadowColor = room; g.shadowBlur = cell * 1.4;
        g.fillStyle = room;
        g.beginPath(); g.arc(cx, cy, cell * 0.36, 0, Math.PI * 2); g.fill();
        g.shadowBlur = 0;
        g.fillStyle = "#fff";
        g.beginPath(); g.arc(cx, cy, cell * 0.14, 0, Math.PI * 2); g.fill();
        g.strokeStyle = room; g.globalAlpha = 0.35 + 0.25 * Math.sin(t * 6); g.lineWidth = Math.max(1, cell * 0.06);
        g.beginPath(); g.arc(cx, cy, cell * (0.5 + 0.1 * Math.sin(t * 6)), 0, Math.PI * 2); g.stroke();
        g.globalAlpha = 1;
        // contro un muro: lampo rosso sul lato della mossa ricevuta
        const age = (performance.now() - this.bumpAt) / 450;
        const D = { up: [0, -1], down: [0, 1], left: [-1, 0], right: [1, 0] }[this.bump];
        if (D && age < 1) {
          const wx = ox + (Math.round(px) + D[0] + 0.5) * cell, wy = oy + (Math.round(py) + D[1] + 0.5) * cell;
          g.globalAlpha = 1 - age;
          g.shadowColor = "#FF5A6E"; g.shadowBlur = cell;
          g.fillStyle = "#FF5A6E";
          g.fillRect(wx - cell / 2, wy - cell / 2, cell, cell);
          g.shadowBlur = 0; g.globalAlpha = 1;
        }
      }
    },
  };

  function lockedScreen() {
    return [el("span", "lock-icon"), el("p", "lock-state", "BLOCCATO")];
  }

  function typeRiddle(text) {
    const r = $("riddle");
    clearInterval(typingTimer);
    if (reduceMotion || !text) { r.textContent = text || ""; r.classList.remove("typing"); return; }
    let i = 0;
    r.textContent = "";
    r.classList.add("typing");
    typingTimer = setInterval(() => {
      i += 2;
      r.textContent = text.slice(0, i);
      if (i >= text.length) { clearInterval(typingTimer); r.classList.remove("typing"); }
    }, 22);
  }

  // Aggiorna la stanza senza animazioni (stessa stanza, o dopo il passaggio)
  function renderRoom(s, total) {
    const inGame = (s.status === "running" || s.status === "paused") && s.title;
    if (!inGame) {
      if (s.status === "won") return;   // la porta finale resta aperta
      shownRoom = null;
      setRoomColor(1);
      $("room-num").textContent = "Laboratorio";
      $("room-name").textContent = s.status === "lost" ? "Sigillato" : "In attesa";
      $("frame-num").textContent = "—";
      $("puzzle-title").textContent = "";
      $("riddle").textContent = "";
      $("sign").textContent = "";
      $("widget").replaceChildren(...lockedScreen());
      $("frozen").hidden = true;
      hideTerminal();
      return;
    }
    const n = s.current;
    const name = s.title.replace(/^E\d+\s*·\s*/, "");
    const newRoom = shownRoom !== n;
    shownRoom = n;
    setRoomColor(n);
    $("room-num").textContent = `Sistema ${n} di ${total}`;
    $("room-name").textContent = name;
    $("frame-num").textContent = String(n).padStart(2, "0");
    $("puzzle-title").textContent = `Messaggio del professore · Sistema ${n}`;
    if (newRoom) typeRiddle(s.riddle || "");
    else if (!$("riddle").classList.contains("typing")) $("riddle").textContent = s.riddle || "";
    $("sign").textContent = s.riddle ? "– E.L." : "";
    if (s.input !== undefined) showTerminal("code", s, n);
    else if (s.maze) showTerminal("maze", s, n);
    else { hideTerminal(); $("widget").replaceChildren(...lockedScreen()); }
    const frozen = s.puzzle_status === "frozen";
    if (frozen && $("frozen").hidden) audio.play("freeze");
    $("frozen").hidden = !frozen;
  }

  // Porta che si apre: serratura che gira, ante che scorrono, si attraversa la soglia
  function openDoor(final) {
    if (termMode) { openTerminal(final); return; }
    const wrap = $("door-wrap");
    animating = true;
    shownRoom = null;      // questa porta è già aperta: non riaprirla al prossimo stato
    $("frozen").hidden = true;
    $("widget").replaceChildren(el("p", "ok", "SBLOCCATO"));
    wrap.classList.add("unlocking");
    audio.play("unlock");
    setTimeout(() => { wrap.classList.add("open"); audio.play("door"); $("scene").classList.add("flash"); }, 750);
    if (final) { setTimeout(() => { animating = false; render(state); }, 2600); return; }
    setTimeout(() => wrap.classList.add("through"), 2000);
    setTimeout(() => {
      // nuova stanza: la porta chiusa arriva da lontano
      wrap.classList.remove("unlocking", "open", "through");
      $("scene").classList.remove("flash");
      wrap.classList.add("arriving");
      animating = false;
      if (state) render(state);
      void wrap.offsetWidth;
      wrap.classList.remove("arriving");
      audio.play("arrive");
    }, 3100);
  }

  // E4/E6 risolti: il pannello diventa verde, "accesso consentito", e si passa oltre
  function openTerminal(final) {
    const term = $("terminal");
    animating = true;
    shownRoom = null;
    $("frozen").hidden = true;
    const exit = termMode === "maze" && findExit(maze.rows);
    if (exit && maze.pos) { maze.from = maze.drawnPos(); maze.pos = exit; maze.movedAt = performance.now(); }
    term.classList.add("granted");
    $("term-status").textContent = "Accesso consentito";
    audio.play("unlock");
    setTimeout(() => { audio.play("door"); $("scene").classList.add("flash"); }, 750);
    if (final) { setTimeout(() => { animating = false; render(state); }, 2600); return; }
    setTimeout(() => term.classList.add("leaving"), 1700);
    setTimeout(() => {
      $("scene").classList.remove("flash");
      hideTerminal();
      const wrap = $("door-wrap");
      wrap.classList.add("arriving");
      animating = false;
      if (state) render(state);
      const next = termMode ? $("terminal") : wrap;   // la stanza dopo può essere un altro pannello
      next.classList.add("arriving");
      void next.offsetWidth;
      wrap.classList.remove("arriving");
      next.classList.remove("arriving");
      audio.play("arrive");
    }, 2700);
  }
  function findExit(rows) {
    if (!rows) return null;
    for (let y = 0; y < rows.length; y++) { const x = rows[y].indexOf("E"); if (x >= 0) return [x, y]; }
    return null;
  }

  // =========================================================================
  // Rendering dello stato
  // =========================================================================
  function render(s) {
    const status = s.status;
    const total = s.puzzles_total || 7;
    const solved = s.solved || [];

    timer = { remaining: s.remaining_s ?? null, at: performance.now(), running: status === "running", paused: status === "paused" };
    tickTimer();

    // sistemi sul lato sinistro
    $("progress-label").textContent = status === "running" || status === "paused" || solved.length
      ? systems(solved.length, total) : "In attesa della squadra";
    const items = [];
    for (let i = 1; i <= total; i++) {
      const done = solved.includes(i);
      const cur = (status === "running" || status === "paused") && s.current === i;
      const li = el("li", done ? "done" : cur ? "current" : "");
      li.append(el("span", "led"), el("span", null, `Sistema ${i}`), el("span", "st", done ? "online" : cur ? "in corso" : "offline"));
      if (cur) li.setAttribute("aria-current", "step");
      items.push(li);
    }
    $("systems").replaceChildren(...items);
    document.body.classList.toggle("studio", solved.includes(4));

    // la porta: si apre se il sistema mostrato è appena stato risolto
    const justSolved = !firstState && shownRoom != null && solved.includes(shownRoom) && !animating;
    if (justSolved) openDoor(status === "won");
    else if (!animating) renderRoom(s, total);

    // messaggi
    feedFromState(s, firstState);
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
    const changed = status !== lastStatus && !firstState;
    if (status === "running" && !stalled.length) {
      const introKey = `intro-${s.match_id}`;
      if (!sessionGet(introKey) && !solved.length) {
        sessionSet(introKey, "1");
        introUntil = performance.now() + INTRO_MS;
      }
      if (performance.now() < introUntil) {
        const min = Math.round((s.duration_s || 3600) / 60);
        overlay("intro", "NOVA", TEXT.intro.map((l) => l.replace("{min}", min)), "Tocca lo schermo per continuare");
      } else {
        overlay(null);
      }
    } else if (status === "won") {
      if (!animating) {
        overlay("won", "Sistema 7 · riattivato",
                TEXT.won.map((l) => l.replace("{time}", fmt(s.elapsed_s ?? 0))),
                s.team ? (/^squadra\b/i.test(s.team) ? s.team : `Squadra ${s.team}`) : "");
        if (changed || lastStatus === "won-pending") audio.play("victory");
      } else {
        lastStatus = "won-pending";
        firstState = false;
        return;
      }
    } else if (status === "lost") {
      overlay("lost", "Tempo scaduto", TEXT.lost, systems(solved.length, total));
      if (changed) audio.play("defeat");
    } else if (status === "emergency" || emergencySent) {
      showEmergency(s.emergency_by || (status === "emergency" ? "Game master" : myName()));
      if (changed && !emergencySent) audio.play("alarm");
    } else if (status === "paused" || stalled.length) {
      showStall(stalled, status);
      if (!$("overlay").dataset.stallSound) { $("overlay").dataset.stallSound = "1"; audio.play("stall"); }
    } else {
      overlay("waiting", "Protocollo NOVA", TEXT.waiting, "Il game master avvierà la partita.");
    }
    if (!(status === "paused" || stalled.length)) delete $("overlay").dataset.stallSound;
    lastStatus = status;
    firstState = false;
  }
  function sessionGet(k) { try { return sessionStorage.getItem(k); } catch (e) { return null; } }
  function sessionSet(k, v) { try { sessionStorage.setItem(k, v); } catch (e) { /* niente */ } }

  // =========================================================================
  // Pulsante di emergenza (FR10)
  // =========================================================================
  let emergencySent = false, emergencyMatch = null;
  $("btn-emergency").addEventListener("click", () => {
    if (emergencySent) return;
    emergencySent = true;                       // schermata subito, senza aspettare l'edge
    emergencyMatch = state ? state.match_id : null;
    audio.unlock();
    audio.play("alarm");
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
    if (ev.type === "error") {
      const kind = s.input !== undefined ? "code" : "sequence";
      say("system", TEXT.error[kind], { kind: "", quiet: true });
      audio.play("error");
      const code = document.querySelector(".code");
      if (code) {
        code.classList.remove("shake"); void code.offsetWidth; code.classList.add("shake");
        setTimeout(() => code.classList.remove("shake"), 600);
      }
    } else if (ev.type === "spectator" && ev.text) {
      say("spectator", ev.text, { label: "Osservatori" });
    } else if (ev.type === "resumed") {
      say("nova", TEXT.resumed, { kind: "ok" });
    }
    // "solved" e "hint" arrivano già come messaggi dalla memoria e dagli indizi dello stato
  }

  // =========================================================================
  // MQTT
  // =========================================================================
  function setConn(ok, text) {
    $("conn").textContent = text;
    $("conn").classList.toggle("off", !ok);
  }

  const client = mqtt.connect(BROKER, { clientId: `display-${Math.random().toString(16).slice(2, 8)}`, reconnectPeriod: 2000 });
  client.on("connect", () => {
    setConn(true, "Collegato all'edge");
    firstState = true;   // al ricollegamento non ripetere l'ultimo evento né le animazioni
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
      if (msg.type === "brute_force") { say("system", TEXT.bruteForce, { quiet: true }); audio.play("error"); }
    }
  });

  renderRoom({ status: "idle" }, 7);
  overlay("waiting", "Protocollo NOVA", TEXT.waiting, "Collegamento all'edge…");
})();
