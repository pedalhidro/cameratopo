/* atencao.js — counts how long each part of a site is used, as daily sums.
 * Source: danlessa/atencao (client/atencao.js). Sites carry a copy: change it there.
 *
 * Sends only the site, seconds per activity, details such as map layer names,
 * and which activities a session reached. No cookie, no identifier. What it
 * keeps in this browser (when the session began, what it reached) never leaves.
 *
 *   const counter = Atencao.start({
 *     site: "CAMERATOPO",
 *     hosts: ["cameratopo.pedalhidrografi.co"],  // counts nowhere else
 *     activity: () => "BROWSE",                  // what the person is doing now
 *     idle: { READ: 180, WAIT: null },           // seconds; default 60; null = no limit
 *     details: () => ({ LAYER: ["ptl"] }),       // optional: what is showing now
 *   });
 *   counter.select("LAYER", "ptl");              // optional: the person chose it
 *
 * Open a site with ?atencao=eu to stop counting this browser (?atencao=todos undoes it).
 */
(() => {
  "use strict";

  const ENDPOINT = "https://atencao.pedalhidrografi.co/v1";
  const TICK_MS = 1000;
  const MAX_GAP_MS = 5000;            // longer = the computer slept or the page froze
  const FLUSH_S = 60;
  const IDLE_S = 60;
  const SESSION_GAP_MS = 30 * 60e3;   // away longer than this = a new session
  const SESSION_MIN_S = 15;           // shorter visits are not sessions
  const BOT = /bot|crawl|spider|headless|lighthouse|preview|prerender/i;
  const K_SESSION = "atencao:sessao", K_OWN = "atencao:eu";

  const store = {
    get(k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } },
    del(k) { try { localStorage.removeItem(k); } catch (e) { /* private mode */ } },
  };
  const today = () => new Intl.DateTimeFormat("en-CA", { timeZone: "America/Sao_Paulo" }).format(new Date());
  const round = (v) => Math.round(v * 10) / 10;

  function note(text) {
    const d = document.createElement("div");
    d.setAttribute("role", "status");
    d.textContent = text;
    d.style.cssText = "position:fixed;left:50%;top:20px;transform:translateX(-50%);z-index:99999;" +
      "background:#111;color:#fff;padding:10px 16px;border-radius:8px;font:14px/1.4 system-ui,sans-serif;max-width:90vw";
    document.body.appendChild(d);
    setTimeout(() => d.remove(), 5000);
  }

  // ?atencao=eu | todos — kept per browser and per site, then removed from the address.
  function ownDevice() {
    const q = new URLSearchParams(location.search), v = q.get("atencao");
    if (v === "eu") { store.set(K_OWN, "1"); note("Atenção: este navegador não será contado neste site."); }
    if (v === "todos") { store.del(K_OWN); note("Atenção: este navegador voltou a ser contado neste site."); }
    if (v !== null) {
      q.delete("atencao");
      const rest = q.toString();
      history.replaceState(history.state, "", location.pathname + (rest ? "?" + rest : "") + location.hash);
    }
    return store.get(K_OWN) === "1";
  }

  function start(o) {
    const off = { select() {} };
    const test = window.ATENCAO_TEST || null;    // { endpoint } — set only by the test suite
    try {
      if (ownDevice()) return off;
      if (!test && (!o.hosts.includes(location.hostname) || navigator.webdriver || BOT.test(navigator.userAgent))) return off;
    } catch (e) { return off; }
    const endpoint = (test && test.endpoint) || ENDPOINT;

    let last = Date.now(), lastInput = last, current = null;
    let act = {}, starts = {}, detail = {}, pending = 0;

    // ── Session: survives reloads and tabs through localStorage ──
    let session = null;
    function touchSession(now, code, dt) {
      if (!session) { try { session = JSON.parse(store.get(K_SESSION)); } catch (e) { session = null; } }
      if (!session || !Array.isArray(session.codes) || !(now - session.t < SESSION_GAP_MS)) {
        session = { day: today(), codes: [], sent: null, s: 0, t: now };
      }
      session.t = now;
      session.s += dt;
      if (!session.codes.includes(code)) session.codes.push(code);
    }

    function pair(code, name) {
      const group = detail[code] || (detail[code] = {});
      return group[name] || (group[name] = [0, 0]);
    }

    function tick() {
      const now = Date.now();
      let dt = now - last;
      last = now;
      if (document.visibilityState !== "visible" || dt <= 0) return;
      if (dt > MAX_GAP_MS) dt = TICK_MS;
      const code = o.activity();
      const limit = o.idle && code in o.idle ? o.idle[code] : IDLE_S;
      if (limit !== null && now - lastInput > limit * 1000) return;
      const s = dt / 1000;
      if (code !== current) { starts[code] = (starts[code] || 0) + 1; current = code; }
      act[code] = (act[code] || 0) + s;
      const showing = o.details ? o.details() : {};
      for (const k of Object.keys(showing)) for (const name of new Set(showing[k])) pair(k, name)[0] += s;
      touchSession(now, code, s);
      pending += s;
      if (pending >= FLUSH_S) flush();
    }

    function flush() {
      const body = { v: 1, site: o.site };
      const rounded = (m) => Object.fromEntries(Object.entries(m).map(([k, v]) => [k, round(v)]));
      if (Object.keys(act).length) body.act = rounded(act);
      if (Object.keys(starts).length) body.starts = starts;
      if (Object.keys(detail).length) {
        body.detail = {};
        for (const [k, g] of Object.entries(detail)) {
          body.detail[k] = Object.fromEntries(Object.entries(g).map(([n, [s, c]]) => [n, [round(s), c]]));
        }
      }
      if (session) {
        const to = session.codes.slice().sort().join("+");
        if (session.s >= SESSION_MIN_S && to !== session.sent) {
          body.sess = { day: session.day, from: session.sent, to };
          session.sent = to;
        }
        store.set(K_SESSION, JSON.stringify(session));
      }
      act = {}; starts = {}; detail = {}; pending = 0;
      if (!body.act && !body.starts && !body.detail && !body.sess) return;
      const text = JSON.stringify(body);
      // text/plain: no preflight request. Failing to send is fine: the site never notices.
      try {
        if (navigator.sendBeacon && navigator.sendBeacon(endpoint, new Blob([text], { type: "text/plain" }))) return;
        fetch(endpoint, { method: "POST", body: text, keepalive: true, mode: "no-cors" }).catch(() => {});
      } catch (e) { /* offline or blocked */ }
    }

    const safely = (f) => () => { try { f(); } catch (e) { /* never break the site */ } };
    const onInput = (e) => {
      // Browsers fire mouse moves on their own when the page changes under a still cursor.
      if (e.type === "pointermove" && e.pointerType === "mouse" && !e.movementX && !e.movementY) return;
      lastInput = Date.now();
    };
    for (const t of ["pointerdown", "pointermove", "touchmove", "wheel", "scroll", "keydown", "input"]) {
      addEventListener(t, onInput, { capture: true, passive: true });
    }
    document.addEventListener("visibilitychange", safely(() => {
      if (document.visibilityState === "hidden") flush();
      else {
        last = lastInput = Date.now();
        if (store.get(K_SESSION)) session = null;   // reread it: another tab may have moved it on
      }
    }));
    addEventListener("pagehide", safely(flush));
    setInterval(safely(tick), TICK_MS);

    return {
      select(code, name) {
        try { pair(code, name)[1] += 1; } catch (e) { /* never break the site */ }
      },
    };
  }

  window.Atencao = { start };
})();
