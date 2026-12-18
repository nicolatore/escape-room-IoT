/* Web app degli spettatori ("Osservatori"), FR12 e FR13.
 *
 * Diretta: Server-Sent Events da /api/stream (enigmi risolti, enigma in corso, tempo).
 * Ingresso: POST /api/join con il codice della partita e un nome.
 * Interventi: POST /api/intervention; il limite per spettatore lo controlla il server (F12).
 */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const fmt = (s) => {
    s = Math.max(0, Math.round(s));
    return `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
  };
  const ENDED = {
    won: "La squadra ha riattivato tutti i sistemi di NOVA. Partita vinta!",
    lost: "Tempo scaduto: il laboratorio è stato sigillato.",
    emergency: "Partita interrotta dal pulsante di emergenza.",
    paused: "Partita in stallo: un nodo della stanza è offline, in attesa di riavvio. Riprende da dove si era fermata.",
    idle: "Nessuna partita in corso. Aspetta che il game master avvii la prossima.",
    unconfigured: "La stanza non è ancora pronta.",
    unknown: "In attesa della stanza…",
  };
  const SENT = {
    hint: "Indizio inviato alla squadra.",
    time_plus: "Tempo aggiunto alla squadra.",
    time_minus: "Tempo tolto alla squadra.",
    disturb: "Luci e suoni attivati nella stanza.",
    freeze: "Enigma bloccato.",
  };

  let view = null;
  let viewAt = 0;
  let me = { joined: false };
  let busy = false;

  // --- timer locale ---------------------------------------------------------------
  setInterval(() => {
    if (!view || view.remaining_s == null) { $("timer").textContent = "--:--"; return; }
    let r = view.remaining_s;
    if (view.status === "running") r -= (performance.now() - viewAt) / 1000;
    $("timer").textContent = fmt(r);
  }, 250);

  // --- rendering --------------------------------------------------------------------
  function render() {
    const v = view || { status: "unknown", solved: [], puzzles_total: 7, limits: {} };
    const running = v.status === "running";
    const total = v.puzzles_total || 7;
    const solved = v.solved || [];

    $("live-badge").classList.toggle("on", running);
    $("live-text").textContent = running ? "In diretta" : v.status === "paused" ? "In stallo" : "Non in onda";
    $("match").textContent = v.match_id ? `Partita ${v.match_id}` : "";
    $("progress-label").textContent = `Enigmi risolti: ${solved.length} su ${total}`;
    const bars = $("bars");
    bars.style.setProperty("--n", total);
    bars.replaceChildren(...Array.from({ length: total }, (_, i) => {
      const s = document.createElement("span");
      if (solved.includes(i + 1)) s.className = "done";
      else if (running && v.current === i + 1) s.className = "cur";
      return s;
    }));
    $("current-card").hidden = !running;
    $("current").textContent = v.title || "–";

    $("ended").hidden = running;
    $("ended-text").textContent = ENDED[v.status] || ENDED.unknown;

    $("join").hidden = !running || me.joined;
    $("actions").hidden = !running || !me.joined;
    $("logout").hidden = !me.joined;

    const lim = v.limits || {};
    $("btn-plus").textContent = `+${lim.time_delta_s || 20} secondi`;
    $("btn-minus").textContent = `−${lim.time_delta_s || 20} secondi`;
    $("btn-freeze").textContent = `Blocca l'enigma per ${lim.freeze_s || 10} s`;
    if (me.joined) {
      $("left").textContent = `Ne restano ${me.remaining} su ${me.max}`;
      $("who").textContent = `Sei l'Osservatore ${me.nickname}`;
      document.querySelectorAll("[data-type]").forEach((b) => { b.disabled = busy || me.remaining <= 0; });
    }
  }

  // --- diretta ----------------------------------------------------------------------
  function connect() {
    const es = new EventSource("/api/stream");
    es.onmessage = (e) => {
      const prev = view && view.match_id;
      try { view = JSON.parse(e.data); } catch (err) { return; }
      viewAt = performance.now();
      if (me.joined && view.match_id !== prev) refreshMe();   // nuova partita: il vecchio ingresso scade
      render();
    };
    es.onerror = () => { $("live-text").textContent = "Riconnessione…"; $("live-badge").classList.remove("on"); };
  }

  async function refreshMe() {
    try { me = await (await fetch("/api/me")).json(); } catch (e) { /* resta quello che c'era */ }
    render();
  }

  // --- ingresso ---------------------------------------------------------------------
  $("join").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("join-error").textContent = "";
    const res = await fetch("/api/join", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code: $("code").value.trim(), nickname: $("nickname").value.trim() }),
    }).catch(() => null);
    if (!res) { $("join-error").textContent = "Server non raggiungibile."; return; }
    const data = await res.json().catch(() => ({}));
    if (!res.ok) { $("join-error").textContent = data.error || "Ingresso non riuscito."; return; }
    me = data;
    render();
  });

  $("logout").addEventListener("click", async () => {
    await fetch("/api/logout", { method: "POST" }).catch(() => null);
    me = { joined: false };
    render();
  });

  // --- interventi -------------------------------------------------------------------
  document.querySelectorAll("[data-type]").forEach((btn) => btn.addEventListener("click", async () => {
    if (busy) return;
    busy = true; render();
    const fb = $("feedback");
    try {
      const res = await fetch("/api/intervention", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ type: btn.dataset.type }),
      });
      const data = await res.json().catch(() => ({}));
      if (res.ok) {
        me = data;
        fb.textContent = SENT[btn.dataset.type] || "Intervento inviato.";
        fb.className = "feedback small";
      } else {
        fb.textContent = data.error || "Intervento non riuscito.";
        fb.className = "feedback small err";
        if (res.status === 401) me = { joined: false };
      }
    } catch (e) {
      fb.textContent = "Server non raggiungibile.";
      fb.className = "feedback small err";
    } finally {
      busy = false; render();
    }
  }));

  refreshMe();
  connect();
})();
