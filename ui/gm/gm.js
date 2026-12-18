/* Dashboard del game master (FR5, FR7, FR9, FR10, FR14).
 *
 * Usa solo le API HTTP dell'edge (/api/game/...), con il token di config/edge.yaml:
 *   GET  /api/game/state   ogni secondo: partita, enigmi, nodi, avvisi, interventi
 *   POST /api/game/start | hint | unlock | reset | config | stats/clear
 * Gli avvisi nuovi suonano (Web Audio, nessun file).
 */
(function () {
  "use strict";

  const POLL_MS = 1000;
  const STATUS = {
    running: "In corso", paused: "In stallo", won: "Vinta", lost: "Tempo scaduto", emergency: "Emergenza",
    idle: "Stanza pronta", unconfigured: "Non configurata",
  };
  const PUZZLE = { locked: "Non attivo", active: "In corso", frozen: "Congelato", solved: "Risolto" };
  const ALERT = {
    emergency: "Emergenza", brute_force: "Tentativi a caso", tamper: "Possibile forzatura",
    node_offline: "Nodo offline", command_failed: "Comando non confermato", battery_low: "Batteria bassa",
    emergency_cancelled: "Emergenza annullata",
  };
  const INTERVENTION = { time: "tempo", hint: "indizio", disturb: "disturbo luci e suoni", freeze: "congelamento" };

  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  };
  const fmt = (s) => {
    s = Math.max(0, Math.round(s));
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  };
  const clock = (t) => new Date(t * 1000).toLocaleTimeString("it-IT");
  const store = {
    get(k) { try { return sessionStorage.getItem(k); } catch (e) { return null; } },
    set(k, v) { try { v == null ? sessionStorage.removeItem(k) : sessionStorage.setItem(k, v); } catch (e) { /* niente */ } },
  };

  let token = store.get("gm-token");
  let data = null;
  let offset = 0;                 // orologio dell'edge - orologio del browser (s)
  let pollTimer = null;
  let seenAlerts = null;          // chiavi degli avvisi già mostrati
  let sound = true;
  let audio = null;

  // --- suono ------------------------------------------------------------------
  function beep(critical) {
    if (!sound || !audio) return;
    const n = critical ? 3 : 1;
    for (let i = 0; i < n; i++) {
      const o = audio.createOscillator(), g = audio.createGain();
      const t0 = audio.currentTime + i * 0.28;
      o.frequency.value = critical ? 1046 : 740;
      g.gain.setValueAtTime(0.0001, t0);
      g.gain.exponentialRampToValueAtTime(0.3, t0 + 0.02);
      g.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.22);
      o.connect(g).connect(audio.destination);
      o.start(t0); o.stop(t0 + 0.25);
    }
  }
  function unlockAudio() {
    try { audio = audio || new (window.AudioContext || window.webkitAudioContext)(); audio.resume(); } catch (e) { audio = null; }
  }
  $("btn-sound").addEventListener("click", () => {
    unlockAudio();
    sound = !sound;
    $("btn-sound").textContent = sound ? "Suono attivo" : "Suono spento";
    $("btn-sound").setAttribute("aria-pressed", String(sound));
  });

  // --- API --------------------------------------------------------------------
  async function api(path, body) {
    const opt = { method: body === undefined ? "GET" : "POST", headers: { Authorization: `Bearer ${token}` } };
    if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
    const res = await fetch(`/api/game/${path}`, opt);
    let json = {};
    try { json = await res.json(); } catch (e) { /* risposta vuota */ }
    if (res.status === 401) { logout("Token non valido."); throw new Error("401"); }
    if (!res.ok) {
      const msg = [json.error || `Errore ${res.status}`, ...(json.details || [])].join(" · ");
      throw new Error(msg);
    }
    return json;
  }

  function showError(msg) {
    const b = $("api-error");
    b.textContent = msg;
    b.hidden = !msg;
    if (msg) setTimeout(() => { if (b.textContent === msg) b.hidden = true; }, 8000);
  }

  async function command(path, body, btn) {
    if (btn) btn.disabled = true;
    try {
      await api(path, body || {});
      showError("");
      await poll();
      return true;
    } catch (e) {
      if (e.message !== "401") showError(e.message);
      return false;
    } finally {
      if (btn) btn.disabled = false;
      if (data) render(data);
    }
  }

  // --- accesso ----------------------------------------------------------------
  function logout(msg) {
    token = null;
    store.set("gm-token", null);
    clearInterval(pollTimer);
    $("app").hidden = true;
    $("login").hidden = false;
    $("login-error").textContent = msg || "";
    $("preview").replaceChildren();
  }

  async function login() {
    seenAlerts = null;
    try {
      await poll(true);
    } catch (e) {
      if (e.message !== "401") $("login-error").textContent = "Edge non raggiungibile.";
      return;
    }
    store.set("gm-token", token);
    $("login").hidden = true;
    $("app").hidden = false;
    clearInterval(pollTimer);
    pollTimer = setInterval(() => poll().catch(() => {}), POLL_MS);
    mountPreview();
  }

  $("login-form").addEventListener("submit", (e) => {
    e.preventDefault();
    unlockAudio();
    token = $("token").value.trim();
    $("login-error").textContent = "";
    login();
  });
  $("btn-logout").addEventListener("click", () => logout(""));

  // --- polling ----------------------------------------------------------------
  async function poll(strict) {
    try {
      const d = await api("state");
      offset = (d.server_time || Date.now() / 1000) - Date.now() / 1000;
      data = { ...d, receivedAt: performance.now() };
      $("conn").textContent = `Collegato all'edge · aggiornato ${new Date().toLocaleTimeString("it-IT")}`;
      $("conn").classList.remove("error");
      render(data);
    } catch (e) {
      if (e.message !== "401") {
        $("conn").textContent = "Edge non raggiungibile";
        $("conn").classList.add("error");
      }
      if (strict) throw e;
    }
  }
  const serverNow = () => Date.now() / 1000 + offset;

  // --- rendering --------------------------------------------------------------
  function render(d) {
    const s = d.state || {};
    const running = s.status === "running";

    $("match").textContent = s.match_id ? `Partita ${s.match_id}${s.team ? " · " + s.team : ""}` : "Nessuna partita";
    const paused = s.status === "paused";
    $("status").textContent = (STATUS[s.status] || s.status || "–") + (paused && s.pause_reason ? ` · ${s.pause_reason}` : "")
      + (s.status === "emergency" && s.emergency_by ? ` · segnalata da ${s.emergency_by}` : "");
    $("access-code").textContent = (running || paused) && s.access_code ? s.access_code : "–";
    $("status").className = `badge ${s.status || ""}`;
    $("btn-start").disabled = running || paused || s.status === "unconfigured";
    $("team").disabled = running || paused;
    $("btn-unlock").disabled = !running;
    $("btn-emergency").disabled = !(running || paused);
    $("btn-hint").disabled = !running;
    $("cfg").disabled = running || paused;
    $("cfg-version").textContent = d.config_version != null ? `Versione ${d.config_version} attiva` : "Nessuna configurazione";

    renderPuzzles(d, s);
    renderAlerts(d.alerts || []);
    renderNodes(d.nodes || []);
    renderInterventions(d.interventions || []);
    tick();
  }

  function tick() {
    if (!data) return;
    const s = data.state || {};
    let r = s.remaining_s;
    if (r == null) { $("timer").textContent = "--:--"; return; }
    if (s.status === "running") r -= (performance.now() - data.receivedAt) / 1000;
    $("timer").textContent = fmt(r);
  }
  setInterval(tick, 250);

  function renderPuzzles(d, s) {
    const now = serverNow();
    $("puzzles").replaceChildren(...(d.puzzles || []).map((p) => {
      const cur = s.status === "running" && s.puzzle_id === p.id;
      const tr = el("tr", cur ? "current" : "");
      let label = PUZZLE[p.status] || p.status || "–";
      if (s.status !== "running" && (p.status === "active" || p.status === "frozen")) label = "Non risolto";
      if (cur && s.input !== undefined) {
        label += ` · codice ${(s.input || "").padEnd(s.code_length || 4, "_")}`;
      } else if (cur && s.maze) {
        label += s.maze_left != null ? ` · ${s.maze_left} passi dall'uscita` : "";
        const ARROW = { up: "su", down: "giù", left: "sinistra", right: "destra" };
        if (s.maze_last) label += ` · ultima mossa ${ARROW[s.maze_last.dir] || s.maze_last.dir}${s.maze_last.wall ? " (muro)" : ""}`;
      }
      let time = "–";
      if (p.status === "solved" && p.activated_at && p.solved_at) time = fmt(p.solved_at - p.activated_at);
      else if ((p.status === "active" || p.status === "frozen") && p.activated_at && s.status === "running") time = fmt(now - p.activated_at);
      const name = p.name.replace(/^E\d+\s*·\s*/, "");
      const pill = el("span", `pill ${p.status || ""}`, label);
      const tdState = el("td"); tdState.append(pill);
      tr.append(el("td", null, p.id), el("td", null, name), el("td", null, (p.node || []).join(", ")),
                tdState, el("td", "num", time), el("td", "num", p.status === "locked" ? "–" : String(p.hints_used || 0)));
      return tr;
    }));
  }

  function renderAlerts(alerts) {
    const key = (a) => `${a.type}@${a.t}`;
    const fresh = seenAlerts ? alerts.filter((a) => !seenAlerts.has(key(a))) : [];
    seenAlerts = new Set(alerts.map(key));
    if (fresh.length) beep(fresh.some((a) => a.level === "critical" || a.type === "brute_force" || a.type === "tamper"));
    if (!alerts.length) { $("alerts").replaceChildren(el("p", "muted", "Nessun avviso.")); return; }
    const freshKeys = new Set(fresh.map(key));
    $("alerts").replaceChildren(...alerts.slice().reverse().slice(0, 8).map((a) => {
      const div = el("div", `alert ${a.type} ${a.level || ""}${freshKeys.has(key(a)) ? " new" : ""}`);
      const where = a.puzzle || a.node || "";
      div.append(el("b", null, `${where ? where + " · " : ""}${ALERT[a.type] || a.type}`),
                 el("span", null, `${a.detail} · ${clock(a.t)}`));
      return div;
    }));
  }

  function renderNodes(nodes) {
    const now = serverNow();
    $("nodes").replaceChildren(...nodes.map((n) => {
      const div = el("div", "node");
      const info = el("div");
      const ago = n.last_seen ? `Ultimo contatto ${Math.max(0, Math.round(now - n.last_seen))} s fa` : "Mai visto";
      const pend = n.pending_cmds ? ` · ${n.pending_cmds} comandi in attesa di conferma` : "";
      info.append(el("p", null, `${n.id} · ${n.board || ""}`), el("p", "muted small", ago + pend));
      const pill = el("span", `pill ${n.online ? "online" : "offline"}`, n.online ? "Online" : "Offline");
      pill.style.alignSelf = "center";
      div.append(info, pill);
      return div;
    }));
  }

  function renderInterventions(list) {
    if (!list.length) { $("interventions").replaceChildren(el("p", "muted", "Nessun intervento.")); return; }
    $("interventions").replaceChildren(...list.slice().reverse().map((i) => {
      const p = el("p", "line");
      p.append(el("span", null, `${i.spectator || "spettatore"} · ${INTERVENTION[i.type] || i.type}`),
               el("span", "muted", clock(i.at)));
      return p;
    }));
  }

  // --- comandi ----------------------------------------------------------------
  $("start-form").addEventListener("submit", (e) => {
    e.preventDefault();
    command("start", { team: $("team").value.trim() }, $("btn-start"));
  });
  $("btn-unlock").addEventListener("click", () => command("unlock", {}, $("btn-unlock")));
  $("hint-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = $("hint").value.trim();
    if (!text) return;
    if (await command("hint", { text }, $("btn-hint"))) $("hint").value = "";
  });

  // il reset chiede una seconda pressione entro 4 s
  let resetArmed = null;
  $("btn-reset").addEventListener("click", () => {
    const b = $("btn-reset");
    if (!resetArmed) {
      b.textContent = "Confermi il reset?";
      b.classList.add("confirm");
      resetArmed = setTimeout(() => { resetArmed = null; b.textContent = "Reset stanza"; b.classList.remove("confirm"); }, 4000);
      return;
    }
    clearTimeout(resetArmed); resetArmed = null;
    b.textContent = "Reset stanza"; b.classList.remove("confirm");
    command("reset", {}, b);
  });

  // emergenza: chiude la partita per sempre, quindi chiede una seconda pressione entro 4 s
  let emergencyArmed = null;
  $("btn-emergency").addEventListener("click", () => {
    const b = $("btn-emergency");
    if (!emergencyArmed) {
      b.textContent = "Confermi l'emergenza?";
      b.classList.add("confirm");
      emergencyArmed = setTimeout(() => { emergencyArmed = null; b.textContent = "Emergenza"; b.classList.remove("confirm"); }, 4000);
      return;
    }
    clearTimeout(emergencyArmed); emergencyArmed = null;
    b.textContent = "Emergenza"; b.classList.remove("confirm");
    command("emergency/gm", {}, b);
  });

  // cancella lo storico delle partite: non si può annullare, quindi seconda pressione entro 4 s
  let clearArmed = null;
  $("btn-clear-stats").addEventListener("click", async () => {
    const b = $("btn-clear-stats"), out = $("stats-result");
    if (!clearArmed) {
      b.textContent = "Confermi? Cancella tutto lo storico";
      b.classList.add("confirm");
      clearArmed = setTimeout(() => { clearArmed = null; b.textContent = "Clear statistiche"; b.classList.remove("confirm"); }, 4000);
      return;
    }
    clearTimeout(clearArmed); clearArmed = null;
    b.textContent = "Clear statistiche"; b.classList.remove("confirm");
    b.disabled = true;
    try {
      const r = await api("stats/clear", {});
      const n = r.deleted === 1 ? "1 partita cancellata" : `${r.deleted} partite cancellate`;
      out.textContent = `Storico cancellato (${n} sul laptop). Il cloud si svuota appena riceve il comando.`;
      out.className = "small";
    } catch (e) {
      if (e.message !== "401") { out.textContent = e.message; out.className = "small error"; }
    } finally {
      b.disabled = false;
    }
  });

  $("cfg").addEventListener("change", async () => {
    const f = $("cfg").files[0];
    if (!f) return;
    const out = $("cfg-result");
    let cfg;
    try { cfg = JSON.parse(await f.text()); } catch (e) {
      out.textContent = "Il file non è un JSON valido."; out.className = "small error"; return;
    }
    try {
      const r = await api("config", cfg);
      out.textContent = `Caricata la versione ${r.version}.`; out.className = "small";
      await poll();
    } catch (e) {
      if (e.message !== "401") { out.textContent = e.message; out.className = "small error"; }
    } finally {
      $("cfg").value = "";
    }
  });

  // --- anteprima del display --------------------------------------------------
  function mountPreview() {
    const box = $("preview");
    if (box.firstChild) return;
    const f = document.createElement("iframe");
    f.src = "/player/";
    f.title = "Anteprima del display giocatori";
    f.tabIndex = -1;
    box.append(f);
    const fit = () => { f.style.transform = `scale(${box.clientWidth / 1280})`; };
    fit();
    window.addEventListener("resize", fit);
  }

  if (token) login(); else logout("");
})();
