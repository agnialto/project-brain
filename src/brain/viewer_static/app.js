/* Project Brain graph viewer. Same layout and interactions as the PRD prototype, fed by the local API.
   No external requests: everything below talks to this origin only. */
(function () {
  'use strict';

  const TYPE_COLORS = { Project: '#7F77DD', Component: '#1D9E75', Decision: '#378ADD', Failure: '#E24B4A', Constraint: '#BA7517', Task: '#639922', Session: '#888780' };
  const TYPES = Object.keys(TYPE_COLORS);
  const STATUSES = ['confirmed', 'scanned', 'inferred'];
  const CLUSTER_COLORS = ['#7F77DD', '#1D9E75', '#D85A30', '#378ADD', '#BA7517', '#D4537E'];
  const GRAY = '#888780';
  const VERB = { PART_OF: 'PART OF', DEPENDS_ON: 'DEPENDS ON', TOUCHES: 'TOUCHES', DECIDED_BECAUSE: 'DECIDED BECAUSE', CAUSED_BY: 'CAUSED BY', FIXED_BY: 'FIXED BY', SUPERSEDES: 'SUPERSEDES', BLOCKS: 'BLOCKS', RELATES_TO: 'RELATES TO' };
  const MAX_LABELS = 200;
  const REVIEW_RENDER_CAP = 200;
  const REPEL = 3200;
  const REPEL_RANGE2 = 250000;
  const THETA2 = 0.81;

  const TOKEN = (function () {
    const m = /[#&]token=([^&]+)/.exec(location.hash);
    return m ? decodeURIComponent(m[1]) : '';
  })();

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const clamp = (v, a, b) => (v < a ? a : (v > b ? b : v));
  const short = (s, n) => { s = String(s); return s.length > n ? s.slice(0, n - 1) + '…' : s; };
  const enc = encodeURIComponent;

  /* ---------- API ---------- */
  function api(method, path, body) {
    const opts = { method: method, headers: { 'X-Brain-Token': TOKEN }, cache: 'no-store' };
    if (body !== undefined) { opts.headers['Content-Type'] = 'application/json'; opts.body = JSON.stringify(body); }
    return fetch(path, opts).then((res) => res.json().catch(() => ({})).then((data) => {
      if (!res.ok) { const e = new Error(data.error || ('HTTP ' + res.status)); e.status = res.status; throw e; }
      return data;
    }));
  }
  function banner(msg, isError) {
    const el = $('banner');
    el.textContent = msg || '';
    el.hidden = !msg;
    el.classList.toggle('error', !!isError);
  }
  $('banner').addEventListener('click', () => { banner(''); });
  function fail(err) { banner(err && err.status === 401 ? 'The token is missing or wrong. Open the address that "brain view" printed.' : 'Error: ' + (err && err.message || err), true); }

  /* ---------- state ---------- */
  const cv = $('cv');
  const S = {
    pid: null, project: null, clusters: {}, stats: null, cap: 600,
    nodes: [], edges: [], byId: {}, adj: {}, vis: [], vedges: [],
    types: {}, status: {}, showSuper: false, labels: true, colorBy: 'type', query: '',
    selected: null, hover: null, k: 1, tx: 0, ty: 0, alpha: 0, running: false, settling: false, userMoved: false,
    w: 800, h: 520, dpr: 1, drag: null, pan: null, tab: 'graph', detail: {}, review: null, doctor: null, brief: null,
    editing: null, perf: {}
  };
  let theme = { bg: '#ffffff', text: '#1f1e1c', edge: '#888780' };
  function readTheme() {
    try {
      const cs = getComputedStyle(document.documentElement);
      theme = { bg: cs.getPropertyValue('--card').trim() || '#ffffff', text: cs.getPropertyValue('--text').trim() || '#1f1e1c', edge: cs.getPropertyValue('--muted').trim() || '#888780' };
    } catch (e) { /* keep defaults */ }
  }

  const clusterKeys = () => Object.keys(S.clusters);
  function colorOf(n) {
    if (S.colorBy === 'cluster') {
      if (!n.cluster) { return GRAY; }
      return CLUSTER_COLORS[clusterKeys().indexOf(n.cluster) % CLUSTER_COLORS.length];
    }
    return TYPE_COLORS[n.type] || GRAY;
  }
  const radius = (n) => 6 + n.imp * 1.7;
  const REDUCED = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  const BORN_MS = 900;
  const isVisible = (n) => !!(S.types[n.type] && S.status[n.status] && (S.showSuper || !n.until));

  function refreshVisible() {
    S.nodes.forEach((n) => { n._v = isVisible(n); });
    S.vis = S.nodes.filter((n) => n._v);
    S.vedges = S.edges.filter((e) => e.s._v && e.t._v);
  }
  function rebuildIndex() {
    S.byId = {}; S.adj = {};
    S.nodes.forEach((n) => { S.byId[n.id] = n; S.adj[n.id] = []; });
    S.edges.forEach((e) => {
      S.adj[e.s.id].push({ other: e.t, type: e.type, dir: 'out' });
      S.adj[e.t.id].push({ other: e.s, type: e.type, dir: 'in' });
    });
  }

  /* ---------- loading ---------- */
  function applyGraph(g, keep) {
    const prev = keep ? S.byId : {};
    const keys = Object.keys(g.clusters);
    const spread = Math.max(1, Math.sqrt(g.nodes.length / 120));
    S.project = g.project; S.clusters = g.clusters; S.stats = g.stats;
    S.nodes = g.nodes.map((n) => {
      const old = prev[n.id];
      if (old) { n.x = old.x; n.y = old.y; } else {
        const ci = n.cluster ? keys.indexOf(n.cluster) : -1;
        const ang = ci >= 0 ? (ci / keys.length) * Math.PI * 2 : Math.random() * Math.PI * 2;
        const rad = (ci >= 0 ? 150 + Math.random() * 60 : 20 + Math.random() * 120) * spread;
        n.x = Math.cos(ang) * rad + (Math.random() - 0.5) * 40; n.y = Math.sin(ang) * rad + (Math.random() - 0.5) * 40;
      }
      n.vx = 0; n.vy = 0; n.dragging = false;
      return n;
    });
    const byId = {};
    S.nodes.forEach((n) => { byId[n.id] = n; });
    S.edges = g.edges.map((e) => ({ s: byId[e[0]], t: byId[e[1]], type: e[2] })).filter((e) => e.s && e.t);
    if (keep && !REDUCED) {
      // The one signature moment: a note that arrives while you watch grows out of the note it is linked to.
      const now = performance.now();
      S.nodes.forEach((n) => {
        if (prev[n.id]) { return; }
        const link = S.edges.find((e) => (e.s === n && prev[e.t.id]) || (e.t === n && prev[e.s.id]));
        if (link) { const anchor = link.s === n ? link.t : link.s; n.x = anchor.x + (Math.random() - 0.5) * 30; n.y = anchor.y + (Math.random() - 0.5) * 30; }
        n.born = now;
      });
      if (S.nodes.some((n) => n.born)) { bornLoop(); }
    }
    rebuildIndex();
    if (!keep) {
      TYPES.forEach((t) => { S.types[t] = true; });
      STATUSES.forEach((s) => { S.status[s] = true; });
      S.showSuper = false; S.query = ''; S.selected = null; S.hover = null; S.colorBy = 'type'; S.detail = {}; S.editing = null;
    } else if (S.selected && !S.byId[S.selected]) { S.selected = null; }
    refreshVisible();
  }

  function bornLoop() {
    if (S.bornRunning) { return; }
    S.bornRunning = true;
    const go = () => {
      draw();
      const now = performance.now();
      if (S.nodes.some((n) => n.born && now - n.born < BORN_MS)) { requestAnimationFrame(go); } else { S.bornRunning = false; }
    };
    requestAnimationFrame(go);
  }

  function loadProject(pid, keep) {
    const t0 = performance.now();
    S.pid = pid;
    if (S.onProjectLoaded) { S.onProjectLoaded(); }
    return api('GET', '/api/graph?project=' + enc(pid)).then((g) => {
      applyGraph(g, keep);
      S.perf.graphMs = Math.round(performance.now() - t0);
      banner(S.project.state === 'onboarding' ? 'This project is in onboarding. The graph shows the draft; decide each item in the Review tab, then run "brain review --commit".' : '');
      buildFilters(); renderStats(); renderDetail();
      resize();
      if (!keep) { S.userMoved = false; fit(); }
      draw();
      S.perf.firstDrawMs = Math.round(performance.now() - t0);
      if (!keep) { layout(); } else { kick(0.4); }
      return Promise.all([fetchBrief(), fetchReview(), fetchDoctor()]);
    }).catch(fail);
  }
  function fetchBrief() { return api('GET', '/api/brief?project=' + enc(S.pid)).then((b) => { S.brief = b; S.cap = b.cap; renderStats(); renderBrief(); }); }
  function fetchReview() { return api('GET', '/api/review?project=' + enc(S.pid)).then((r) => { S.review = r; renderReview(); }); }
  function fetchDoctor() { return api('GET', '/api/doctor?project=' + enc(S.pid)).then((d) => { S.doctor = d; renderDoctor(); }); }
  function refetchGraphKeepingLayout() { return api('GET', '/api/graph?project=' + enc(S.pid)).then((g) => { applyGraph(g, true); buildFilters(); renderStats(); renderDetail(); kick(0.4); draw(); }); }

  /* ---------- physics (Barnes-Hut repulsion) ---------- */
  function newCell(x, y, s) { return { x: x, y: y, s: s, m: 0, cx: 0, cy: 0, n: null, k: null }; }
  function place(c, n, depth) {
    const h = c.s / 2, qx = n.x >= c.x + h ? 1 : 0, qy = n.y >= c.y + h ? 1 : 0, i = qy * 2 + qx;
    let ch = c.k[i];
    if (!ch) { ch = c.k[i] = newCell(c.x + qx * h, c.y + qy * h, h); }
    insert(ch, n, depth + 1);
  }
  function insert(c, n, depth) {
    c.cx = (c.cx * c.m + n.x) / (c.m + 1); c.cy = (c.cy * c.m + n.y) / (c.m + 1); c.m++;
    if (c.k === null) {
      if (c.n === null) { c.n = n; return; }
      if (depth > 30) { return; }  // coincident points: count the mass, stop splitting
      const old = c.n; c.n = null; c.k = [null, null, null, null];
      place(c, old, depth);
    }
    place(c, n, depth);
  }
  function push(c, n, a) {
    if (c.m === 0) { return; }
    let dx = n.x - c.cx, dy = n.y - c.cy, d2 = dx * dx + dy * dy;
    if (c.k === null) {
      if (c.n === n) { return; }
      if (d2 < 1) { dx = Math.random() - 0.5; dy = Math.random() - 0.5; d2 = 1; }
    } else if (c.s * c.s >= THETA2 * d2) {
      for (let i = 0; i < 4; i++) { if (c.k[i]) { push(c.k[i], n, a); } }
      return;
    }
    if (d2 > REPEL_RANGE2) { return; }
    const d = Math.sqrt(d2), f = REPEL * c.m / d2 * a;
    n.vx += dx / d * f; n.vy += dy / d * f;
  }
  function step() {
    const vis = S.vis, a = S.alpha;
    if (!vis.length) { return; }
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    const cent = {}, cnt = {};
    for (let i = 0; i < vis.length; i++) {
      const v = vis[i];
      if (v.x < x0) { x0 = v.x; } if (v.x > x1) { x1 = v.x; } if (v.y < y0) { y0 = v.y; } if (v.y > y1) { y1 = v.y; }
      if (v.cluster) {
        const c = cent[v.cluster] || (cent[v.cluster] = { x: 0, y: 0 });
        c.x += v.x; c.y += v.y; cnt[v.cluster] = (cnt[v.cluster] || 0) + 1;
      }
    }
    const root = newCell(x0, y0, Math.max(x1 - x0, y1 - y0, 1) + 1);
    for (let i = 0; i < vis.length; i++) { insert(root, vis[i], 0); }
    for (let i = 0; i < vis.length; i++) {
      const n = vis[i];
      push(root, n, a);
      n.vx -= n.x * 0.012 * a; n.vy -= n.y * 0.012 * a;
      if (n.cluster) { const c = cent[n.cluster], q = cnt[n.cluster]; n.vx += (c.x / q - n.x) * 0.03 * a; n.vy += (c.y / q - n.y) * 0.03 * a; }
    }
    for (let i = 0; i < S.vedges.length; i++) {
      const e = S.vedges[i];
      const dx = e.t.x - e.s.x, dy = e.t.y - e.s.y, d = Math.sqrt(dx * dx + dy * dy) || 1;
      const f = (d - 85) * 0.05 * a, fx = dx / d * f, fy = dy / d * f;
      e.s.vx += fx; e.s.vy += fy; e.t.vx -= fx; e.t.vy -= fy;
    }
    for (let i = 0; i < vis.length; i++) {
      const v = vis[i];
      if (v.dragging) { v.vx = 0; v.vy = 0; continue; }
      v.vx = clamp(v.vx * 0.78, -24, 24); v.vy = clamp(v.vy * 0.78, -24, 24);
      v.x += v.vx; v.y += v.vy;
    }
  }
  /* Small graphs settle at once; larger ones in time slices so the first frame is never delayed. */
  function layout() {
    const n = S.vis.length;
    const iters = n <= 150 ? 300 : clamp(Math.round(300 * Math.sqrt(500 / n)), 50, 300);
    S.alpha = 1;
    if (n <= 150) {
      for (let i = 0; i < iters; i++) { step(); S.alpha *= 0.985; }
      S.alpha = 0; if (!S.userMoved) { fit(); } draw(); return;
    }
    let i = 0; const t0 = performance.now();
    S.settling = true; $('hint').textContent = 'Laying out ' + n + ' nodes…';
    const frame = () => {
      const f0 = performance.now();
      while (i < iters && performance.now() - f0 < 10) { step(); S.alpha *= 0.985; i++; }
      if (!S.userMoved && i % 10 === 0) { fit(); }
      draw();
      if (i < iters && S.settling) { requestAnimationFrame(frame); } else {
        S.alpha = 0; S.settling = false; if (!S.userMoved) { fit(); } draw();
        S.perf.layoutMs = Math.round(performance.now() - t0);
        $('hint').textContent = 'Scroll to zoom. Drag the background to pan. Drag a node to move it. Click a node for details.';
      }
    };
    requestAnimationFrame(frame);
  }
  function kick(a) {
    S.alpha = Math.max(S.alpha, a);
    if (!S.running && !S.settling) { S.running = true; requestAnimationFrame(tick); }
  }
  function tick() {
    step(); draw();
    S.alpha *= 0.96;
    if (S.alpha > 0.02) { requestAnimationFrame(tick); } else { S.running = false; draw(); }
  }

  /* ---------- view ---------- */
  function resize() {
    const stage = $('stage'), w = stage.clientWidth || 800, h = stage.clientHeight || 520, dpr = window.devicePixelRatio || 1;
    S.w = w; S.h = h; S.dpr = dpr;
    cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr);
  }
  function fit() {
    const vis = S.vis;
    if (!vis.length) { S.k = 1; S.tx = S.w / 2; S.ty = S.h / 2; return; }
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    vis.forEach((n) => { x0 = Math.min(x0, n.x); y0 = Math.min(y0, n.y); x1 = Math.max(x1, n.x); y1 = Math.max(y1, n.y); });
    const bw = Math.max(x1 - x0, 60) + 120, bh = Math.max(y1 - y0, 60) + 120;
    S.k = clamp(Math.min(S.w / bw, S.h / bh), 0.05, 1.6);
    S.tx = S.w / 2 - ((x0 + x1) / 2) * S.k; S.ty = S.h / 2 - ((y0 + y1) / 2) * S.k;
  }
  function centerOn(n) { S.tx = S.w / 2 - n.x * S.k; S.ty = S.h / 2 - n.y * S.k; }
  const toWorld = (sx, sy) => ({ x: (sx - S.tx) / S.k, y: (sy - S.ty) / S.k });
  function pick(sx, sy) {
    const p = toWorld(sx, sy);
    for (let i = S.vis.length - 1; i >= 0; i--) {
      const n = S.vis[i], dx = n.x - p.x, dy = n.y - p.y, r = radius(n) + 3 / S.k;
      if (dx * dx + dy * dy <= r * r) { return n; }
    }
    return null;
  }
  function neighborSet(id) {
    const set = {}; set[id] = true;
    (S.adj[id] || []).forEach((a) => { set[a.other.id] = true; });
    return set;
  }
  function matchSet(q) {
    const set = {}; let any = false;
    S.vis.forEach((n) => { if ((n.title + ' ' + n.summary).toLowerCase().indexOf(q) !== -1) { set[n.id] = true; any = true; } });
    return { set: set, any: any };
  }

  function arrow(ctx, a, b, r) {
    const dx = b.x - a.x, dy = b.y - a.y, d = Math.sqrt(dx * dx + dy * dy) || 1, ux = dx / d, uy = dy / d;
    const px = b.x - ux * (r + 2), py = b.y - uy * (r + 2), s = 8 / S.k;
    ctx.beginPath(); ctx.moveTo(px, py);
    ctx.lineTo(px - ux * s - uy * s * 0.5, py - uy * s + ux * s * 0.5);
    ctx.lineTo(px - ux * s + uy * s * 0.5, py - uy * s - ux * s * 0.5);
    ctx.closePath(); ctx.fillStyle = '#BA7517'; ctx.fill();
  }

  function draw() {
    const ctx = cv.getContext('2d');
    if (!ctx) { return; }
    ctx.setTransform(S.dpr, 0, 0, S.dpr, 0, 0);
    ctx.clearRect(0, 0, S.w, S.h);
    ctx.save(); ctx.translate(S.tx, S.ty); ctx.scale(S.k, S.k);
    const vx0 = -S.tx / S.k, vy0 = -S.ty / S.k, vx1 = (S.w - S.tx) / S.k, vy1 = (S.h - S.ty) / S.k;
    const focus = S.hover || S.selected, nb = focus ? neighborSet(focus) : null;
    const q = S.query.trim().toLowerCase(), ms = q ? matchSet(q) : null;
    const E = S.vedges;
    const inView = (e) => Math.max(e.s.x, e.t.x) >= vx0 && Math.min(e.s.x, e.t.x) <= vx1 && Math.max(e.s.y, e.t.y) >= vy0 && Math.min(e.s.y, e.t.y) <= vy1;

    /* edges: a few batched paths, not one stroke per edge */
    const sup = [];
    ctx.setLineDash([]); ctx.strokeStyle = theme.edge;
    ctx.globalAlpha = focus ? 0.07 : 0.4; ctx.lineWidth = 1 / S.k; ctx.beginPath();
    for (let i = 0; i < E.length; i++) {
      const e = E[i];
      if (e.type === 'SUPERSEDES') { sup.push(e); continue; }
      if (focus && (e.s.id === focus || e.t.id === focus)) { continue; }
      if (inView(e)) { ctx.moveTo(e.s.x, e.s.y); ctx.lineTo(e.t.x, e.t.y); }
    }
    ctx.stroke();
    if (focus) {
      ctx.globalAlpha = 0.95; ctx.lineWidth = 2 / S.k; ctx.beginPath();
      for (let i = 0; i < E.length; i++) {
        const e = E[i];
        if (e.type !== 'SUPERSEDES' && (e.s.id === focus || e.t.id === focus)) { ctx.moveTo(e.s.x, e.s.y); ctx.lineTo(e.t.x, e.t.y); }
      }
      ctx.stroke();
    }
    ctx.strokeStyle = '#BA7517'; ctx.setLineDash([5 / S.k, 4 / S.k]);
    sup.forEach((e) => {
      const inc = focus && (e.s.id === focus || e.t.id === focus);
      ctx.globalAlpha = focus ? (inc ? 0.95 : 0.07) : 0.6; ctx.lineWidth = (inc ? 2 : 1) / S.k;
      ctx.beginPath(); ctx.moveTo(e.s.x, e.s.y); ctx.lineTo(e.t.x, e.t.y); ctx.stroke();
    });
    ctx.setLineDash([]);
    sup.forEach((e) => { ctx.globalAlpha = focus ? 0.5 : 0.9; arrow(ctx, e.s, e.t, radius(e.t)); });

    /* nodes */
    const shown = [];
    const nowT = performance.now();
    const soft = S.vis.length <= 600;  // glow only while it is cheap
    const margin = 24 / S.k;
    for (let i = 0; i < S.vis.length; i++) {
      const n = S.vis[i];
      if (n.x < vx0 - margin || n.x > vx1 + margin || n.y < vy0 - margin || n.y > vy1 + margin) { continue; }
      shown.push(n);
      const age = n.born ? nowT - n.born : BORN_MS;
      const t = Math.min(1, age / BORN_MS);
      const r = radius(n) * (t < 1 ? 1 + 2.2 * Math.pow(t - 1, 3) + 1.2 * Math.pow(t - 1, 2) : 1) * (t < 0.12 ? t / 0.12 : 1);
      const dim = (focus && !nb[n.id]) || (ms && !ms.set[n.id]);
      ctx.globalAlpha = dim ? 0.16 : (n.until ? 0.5 : 1);
      ctx.beginPath(); ctx.arc(n.x, n.y, r, 0, Math.PI * 2);
      ctx.fillStyle = colorOf(n);
      if (soft && !dim) { ctx.shadowColor = colorOf(n); ctx.shadowBlur = (n.id === focus ? 22 : 10) * S.dpr; }
      ctx.fill();
      ctx.shadowBlur = 0; ctx.shadowColor = 'transparent';
      ctx.lineWidth = 1.5 / S.k; ctx.strokeStyle = theme.bg; ctx.stroke();
      if (n.status === 'inferred' || n.draft) {
        ctx.setLineDash([3 / S.k, 3 / S.k]); ctx.lineWidth = 2 / S.k; ctx.strokeStyle = theme.text; ctx.stroke(); ctx.setLineDash([]);
      }
      if (n.stale) {
        ctx.beginPath(); ctx.arc(n.x + r * 0.75, n.y - r * 0.75, 3.5 / S.k, 0, Math.PI * 2);
        ctx.fillStyle = '#EF9F27'; ctx.fill();
      }
      if (ms && ms.set[n.id]) {
        ctx.globalAlpha = 1; ctx.lineWidth = 3 / S.k; ctx.strokeStyle = '#EF9F27';
        ctx.beginPath(); ctx.arc(n.x, n.y, r + 4 / S.k, 0, Math.PI * 2); ctx.stroke();
      }
      if (t < 1) {
        ctx.globalAlpha = (1 - t) * 0.8; ctx.lineWidth = 2 / S.k; ctx.strokeStyle = theme.text;
        ctx.beginPath(); ctx.arc(n.x, n.y, r + (6 + 26 * t) / S.k, 0, Math.PI * 2); ctx.stroke();
      }
      if (n.id === S.selected) {
        ctx.globalAlpha = 1; ctx.lineWidth = 3 / S.k; ctx.strokeStyle = '#378ADD';
        ctx.beginPath(); ctx.arc(n.x, n.y, r + 5 / S.k, 0, Math.PI * 2); ctx.stroke();
      }
    }

    /* labels: culled to what is on screen, important, matched or focused, and capped */
    if (S.labels) {
      const wanted = shown.filter((n) => (focus && nb[n.id]) || (ms && ms.set[n.id]) || n.id === S.selected ||
        (S.vis.length > 3000 ? S.k >= 1.2 && n.imp >= 3 : (S.k >= 0.8 || n.imp >= 4)));
      wanted.sort((a, b) => ((b.id === S.selected) - (a.id === S.selected)) || (b.imp - a.imp));
      ctx.font = (11 / S.k) + 'px system-ui, sans-serif'; ctx.textAlign = 'center'; ctx.textBaseline = 'top';
      wanted.slice(0, MAX_LABELS).forEach((n) => {
        const dim = (focus && !nb[n.id]) || (ms && !ms.set[n.id]);
        ctx.globalAlpha = dim ? 0.2 : 1;
        const label = short(n.title, 28), y = n.y + radius(n) + 3 / S.k;
        ctx.lineWidth = 3 / S.k; ctx.strokeStyle = theme.bg; ctx.strokeText(label, n.x, y);
        ctx.fillStyle = theme.text; ctx.fillText(label, n.x, y);
      });
    }
    ctx.restore();
    ctx.globalAlpha = 1;
  }

  /* ---------- pointer handling ---------- */
  function localXY(ev) { const r = cv.getBoundingClientRect(); return { x: ev.clientX - r.left, y: ev.clientY - r.top }; }
  let hoverQueued = false;
  cv.addEventListener('pointerdown', (ev) => {
    const p = localXY(ev), n = pick(p.x, p.y);
    try { cv.setPointerCapture(ev.pointerId); } catch (e) { /* ignore */ }
    S.userMoved = true; S.settling = false;
    if (n) { n.dragging = true; S.drag = { node: n, moved: false, sx: p.x, sy: p.y }; }
    else { S.pan = { moved: false, sx: p.x, sy: p.y, tx: S.tx, ty: S.ty }; cv.style.cursor = 'grabbing'; }
  });
  cv.addEventListener('pointermove', (ev) => {
    const p = localXY(ev);
    if (S.drag) {
      const w = toWorld(p.x, p.y);
      if (Math.abs(p.x - S.drag.sx) + Math.abs(p.y - S.drag.sy) > 3) { S.drag.moved = true; }
      S.drag.node.x = w.x; S.drag.node.y = w.y;
      kick(0.3); draw();
    } else if (S.pan) {
      if (Math.abs(p.x - S.pan.sx) + Math.abs(p.y - S.pan.sy) > 3) { S.pan.moved = true; }
      S.tx = S.pan.tx + (p.x - S.pan.sx); S.ty = S.pan.ty + (p.y - S.pan.sy);
      draw();
    } else if (!hoverQueued) {
      hoverQueued = true;
      requestAnimationFrame(() => {
        hoverQueued = false;
        const n = pick(p.x, p.y), id = n ? n.id : null;
        cv.style.cursor = n ? 'pointer' : 'grab';
        if (id !== S.hover) { S.hover = id; draw(); }
      });
    }
  });
  function endPointer() {
    if (S.drag) { S.drag.node.dragging = false; if (!S.drag.moved) { select(S.drag.node.id); } S.drag = null; }
    else if (S.pan) { if (!S.pan.moved) { select(null); } S.pan = null; cv.style.cursor = 'grab'; }
  }
  cv.addEventListener('pointerup', endPointer);
  cv.addEventListener('pointercancel', endPointer);
  cv.addEventListener('pointerleave', () => { if (!S.drag && !S.pan && S.hover) { S.hover = null; draw(); } });
  cv.addEventListener('wheel', (ev) => {
    ev.preventDefault();
    const p = localXY(ev), w = toWorld(p.x, p.y);
    const k = clamp(S.k * (ev.deltaY < 0 ? 1.12 : 1 / 1.12), 0.03, 3);
    S.k = k; S.tx = p.x - w.x * k; S.ty = p.y - w.y * k; S.userMoved = true;
    draw();
  }, { passive: false });

  /* ---------- selection and detail ---------- */
  function select(id) {
    S.selected = id;
    renderDetail(); draw();
    if (id && !S.detail[id]) {
      api('GET', '/api/node/' + enc(id) + '?project=' + enc(S.pid)).then((d) => { S.detail[id] = d; if (S.selected === id) { renderDetail(); } }).catch(() => {});
    }
  }
  function ensureVisible(n) {
    S.types[n.type] = true; S.status[n.status] = true;
    if (n.until) { S.showSuper = true; }
    refreshVisible(); buildFilters();
  }

  function dot(cls) { return '<span class="dot ' + cls + '"></span>'; }

  function buildFilters() {
    const counts = { type: {}, status: {} };
    S.nodes.forEach((n) => {
      counts.type[n.type] = (counts.type[n.type] || 0) + 1;
      counts.status[n.status] = (counts.status[n.status] || 0) + 1;
    });
    let h = '<h2>Filters</h2>';
    h += '<label class="small muted" for="q">Search nodes</label><input type="search" id="q" placeholder="Title or summary" value="' + esc(S.query) + '"><div id="qcount" class="small muted"></div>';
    h += '<fieldset><legend>Color by</legend>';
    h += '<label class="row"><input type="radio" name="colorby" value="type"' + (S.colorBy === 'type' ? ' checked' : '') + '> Node type</label>';
    h += '<label class="row"><input type="radio" name="colorby" value="cluster"' + (S.colorBy === 'cluster' ? ' checked' : '') + '> Cluster</label></fieldset>';
    h += '<fieldset><legend>' + (S.colorBy === 'cluster' ? 'Clusters' : 'Node types') + '</legend>';
    if (S.colorBy === 'cluster') {
      clusterKeys().slice(0, 40).forEach((k, i) => { h += '<div class="row">' + dot('cc' + (i % CLUSTER_COLORS.length)) + esc(S.clusters[k]) + '</div>'; });
      if (clusterKeys().length > 40) { h += '<div class="small muted">and ' + (clusterKeys().length - 40) + ' more</div>'; }
      h += '<div class="row">' + dot('') + 'No cluster</div></fieldset><fieldset><legend>Show node types</legend>';
      TYPES.forEach((t) => { h += '<label class="row"><input type="checkbox" data-kind="type" data-val="' + t + '"' + (S.types[t] ? ' checked' : '') + '> ' + t + '<span class="n">' + (counts.type[t] || 0) + '</span></label>'; });
    } else {
      TYPES.forEach((t) => { h += '<label class="row"><input type="checkbox" data-kind="type" data-val="' + t + '"' + (S.types[t] ? ' checked' : '') + '>' + dot('t-' + t) + t + '<span class="n">' + (counts.type[t] || 0) + '</span></label>'; });
    }
    h += '</fieldset><fieldset><legend>Status</legend>';
    STATUSES.forEach((s) => { h += '<label class="row"><input type="checkbox" data-kind="status" data-val="' + s + '"' + (S.status[s] ? ' checked' : '') + '> ' + s + '<span class="n">' + (counts.status[s] || 0) + '</span></label>'; });
    h += '</fieldset><fieldset><legend>Display</legend>';
    h += '<label class="row"><input type="checkbox" id="showSuper"' + (S.showSuper ? ' checked' : '') + '> Show superseded</label>';
    h += '<label class="row"><input type="checkbox" id="showLabels"' + (S.labels ? ' checked' : '') + '> Show labels</label></fieldset>';
    h += '<h3>Reading the graph</h3><div class="small muted">Dashed ring: inferred or draft, not yet approved. Faded: superseded. Amber dot: stale source. Dashed amber arrow: supersedes.</div>';
    $('filters').innerHTML = h;
    updateQCount();
  }
  function updateQCount() {
    const el = $('qcount'); if (!el) { return; }
    const q = S.query.trim().toLowerCase();
    if (!q) { el.textContent = ''; return; }
    const c = Object.keys(matchSet(q).set).length;
    el.textContent = c + (c === 1 ? ' match' : ' matches');
  }

  function renderDetail() {
    const el = $('detail'), n = S.selected ? S.byId[S.selected] : null;
    if (!n) {
      const byType = {};
      S.nodes.forEach((x) => { byType[x.type] = (byType[x.type] || 0) + 1; });
      let h = '<h2>' + esc(S.project ? S.project.name : '') + '</h2><div class="muted small">Click a node to see its details here.</div><h3>Contents</h3><ul class="plain">';
      TYPES.forEach((t) => { if (byType[t]) { h += '<li>' + dot('t-' + t) + ' ' + t + ': ' + byType[t] + '</li>'; } });
      el.innerHTML = h + '</ul>';
      return;
    }
    const d = S.detail[n.id];
    let h = '<h2>' + esc(n.title) + '</h2><div class="chips">';
    h += '<span class="chip">' + dot('t-' + n.type) + n.type + '</span><span class="chip">' + n.status + '</span>';
    if (n.draft) { h += '<span class="chip warn">draft</span>'; }
    if (n.until) { h += '<span class="chip warn">superseded</span>'; }
    if (n.stale) { h += '<span class="chip warn">stale source</span>'; }
    h += '</div><p>' + esc(n.summary) + '</p><dl>';
    h += '<dt>Valid from</dt><dd>' + esc(n.from) + '</dd><dt>Valid until</dt><dd>' + (n.until ? esc(n.until) : 'current') + '</dd>';
    if (n.cluster) { h += '<dt>Cluster</dt><dd>' + esc(S.clusters[n.cluster] || n.cluster) + '</dd>'; }
    if (n.state) { h += '<dt>State</dt><dd>' + esc(n.state) + '</dd>'; }
    if (n.next) { h += '<dt>Next step</dt><dd>' + esc(n.next) + '</dd>'; }
    if (n.sev) { h += '<dt>Severity</dt><dd>' + esc(n.sev) + '</dd>'; }
    if (n.fix) { h += '<dt>Fix</dt><dd>' + esc(n.fix) + '</dd>'; }
    if (d) { h += '<dt>Importance</dt><dd>' + Number(d.importance).toFixed(2) + '</dd><dt>Read</dt><dd>' + d.access_count + ' times</dd>'; }
    h += '</dl>';
    if (d && d.stale) { h += '<div class="small muted">Stale: source ' + esc(d.stale.reason) + ' (' + esc(d.stale.path) + ').</div>'; }
    if (d && d.body) { h += '<h3>Details</h3><div class="small body-text" data-body="1"></div>'; }
    h += '<h3>Source</h3>';
    if (!d) { h += '<div class="muted small">Loading…</div>'; }
    else { h += d.refs.length ? '<ul class="plain mono">' + d.refs.map((r) => '<li>' + esc(r) + '</li>').join('') + '</ul>' : '<div class="muted small">No file references (a user statement).</div>'; }
    if (d && (d.chain.replaces.length || d.chain.replaced_by.length)) {
      h += '<h3>Supersession chain</h3><ul class="plain">';
      d.chain.replaces.forEach((c) => { h += '<li><button type="button" class="link" data-goto="' + esc(c.id) + '"><span class="edge">REPLACES</span>' + esc(c.title) + '</button></li>'; });
      d.chain.replaced_by.forEach((c) => { h += '<li><button type="button" class="link" data-goto="' + esc(c.id) + '"><span class="edge">REPLACED BY</span>' + esc(c.title) + '</button></li>'; });
      h += '</ul>';
    }
    const adj = S.adj[n.id] || [];
    h += '<h3>Connections (' + adj.length + ')</h3>';
    h += adj.length ? '<ul class="plain">' + adj.slice(0, 100).map((a) => {
      const lab = a.dir === 'out' ? VERB[a.type] + ' →' : '← ' + VERB[a.type];
      return '<li><button type="button" class="link" data-goto="' + esc(a.other.id) + '"><span class="edge">' + lab + '</span>' + esc(a.other.title) + '</button></li>';
    }).join('') + '</ul>' + (adj.length > 100 ? '<div class="small muted">and ' + (adj.length - 100) + ' more</div>' : '') : '<div class="muted small">No connections. Doctor lists this as an orphan.</div>';
    el.innerHTML = h;
    const bodyEl = el.querySelector('[data-body]');
    if (bodyEl && d) { bodyEl.textContent = d.body; }
  }

  /* ---------- header stats, brief, review, doctor ---------- */
  function renderStats() {
    const s = S.stats; if (!s) { return; }
    const items = [['Nodes', s.nodes], ['Edges', s.edges], ['Clusters', s.clusters], ['Superseded', s.superseded], ['Pending review', s.pending], ['L0 tokens', s.l0_tokens + ' / ' + S.cap]];
    $('stats').innerHTML = items.map((i) => '<span class="stat">' + i[0] + '<b>' + esc(i[1]) + '</b></span>').join('');
    $('tabbtn-review').textContent = 'Review (' + s.pending + ')';
  }
  function renderBrief() {
    const b = S.brief; if (!b) { return; }
    const pct = Math.min(100, Math.round(b.tokens / b.cap * 100));
    let h = '<h2>Briefing preview (L0)</h2><div class="muted small">This is the exact text an agent receives at the start of a session. Only confirmed and scanned nodes that are still current appear here.</div>';
    h += '<pre class="brief"></pre><div class="small">' + b.tokens + ' of ' + b.cap + ' tokens (estimated as characters divided by 4)' + (b.dropped ? '; ' + b.dropped + ' lower-priority lines did not fit' : '') + '</div>';
    h += '<div class="bar' + (b.tokens > b.cap ? ' over' : '') + '" role="img" aria-label="' + pct + ' percent of the token cap"><i></i></div>';
    h += '<p class="muted small">' + b.inferred_left_out + ' inferred item' + (b.inferred_left_out === 1 ? ' is' : 's are') + ' left out until approved in the Review tab.</p>';
    const el = $('tab-brief'); el.innerHTML = h;
    el.querySelector('pre').textContent = b.text;
    el.querySelector('.bar i').style.width = pct + '%';
  }
  function renderReview() {
    const r = S.review; if (!r) { return; }
    let h = '<h2>Review queue</h2><div class="muted small">Items waiting for a decision. Nothing here reaches an agent until you approve it. Only you can approve, edit or reject; agents have no tool for this.</div>';
    if (!r.items.length) { h += '<div class="empty">Nothing is waiting for review.</div>'; }
    else if (r.state === 'onboarding' && r.undecided === 0) { h += '<div class="note">Everything is decided. Run <span class="mono">brain review --commit</span> to make it live.</div>'; }
    if (r.items.length > REVIEW_RENDER_CAP) { h += '<div class="note">Showing the first ' + REVIEW_RENDER_CAP + ' of ' + r.items.length + ' items. Decide these and the rest will follow.</div>'; }
    r.items.slice(0, REVIEW_RENDER_CAP).forEach((it) => {
      const editing = S.editing === it.id;
      h += '<div class="card" data-item="' + esc(it.id) + '"><div class="chips"><span class="chip">' + (TYPE_COLORS[it.type] ? dot('t-' + it.type) : '') + esc(it.type) + '</span><span class="chip">' + esc(it.status) + '</span><span class="chip">' + esc(it.source) + '</span>';
      if (it.decision === 'approved') { h += '<span class="chip">approved</span>'; }
      h += '</div><strong>' + esc(it.title) + '</strong><div>' + esc(it.summary) + '</div>';
      if (editing) {
        h += '<div class="edit"><label class="small muted">Title<input type="text" data-field="title" value="' + esc(it.title) + '"></label>';
        h += '<label class="small muted">Summary (300 characters at most)<textarea data-field="summary" maxlength="300">' + esc(it.summary) + '</textarea></label></div>';
        h += '<div class="actions"><button type="button" class="btn-ok" data-act="save" data-id="' + esc(it.id) + '">Save</button><button type="button" data-act="cancel" data-id="' + esc(it.id) + '">Cancel</button></div>';
      } else {
        h += '<div class="actions">';
        if (it.decision !== 'approved') { h += '<button type="button" class="btn-ok" data-act="approve" data-id="' + esc(it.id) + '">Approve</button>'; }
        if (it.source !== 'proposal') { h += '<button type="button" data-act="edit" data-id="' + esc(it.id) + '">Edit</button>'; }
        h += '<button type="button" class="btn-no" data-act="reject" data-id="' + esc(it.id) + '">Reject</button>';
        if (S.byId[it.id]) { h += '<button type="button" data-goto="' + esc(it.id) + '">Show in graph</button>'; }
        h += '</div>';
      }
      h += '</div>';
    });
    $('tab-review').innerHTML = h;
  }
  function decide(id, action, body) {
    return api('POST', '/api/review/' + enc(id) + '/' + action + '?project=' + enc(S.pid), body || {}).then((res) => {
      S.stats = res.stats; S.editing = null; banner('');
      return Promise.all([fetchReview(), fetchBrief(), fetchDoctor(), refetchGraphKeepingLayout()]);
    }).catch(fail);
  }

  function renderDoctor() {
    const d = S.doctor; if (!d) { return; }
    const list = (items, fn) => (items.length ? '<ul class="plain">' + items.slice(0, 200).map(fn).join('') + '</ul>' : '<div class="empty">None</div>');
    const go = (id, inner) => (S.byId[id] ? '<button type="button" class="link" data-goto="' + esc(id) + '">' + inner + '</button>' : inner);
    let h = '<h2>Doctor report</h2><div class="muted small">Same checks as <span class="mono">brain doctor</span>. Each item names the node and one suggested action.</div>';
    h += '<h3>Stale nodes (' + d.stale.length + ')</h3>' + list(d.stale, (n) => '<li>' + go(n.id, '<strong>' + esc(n.title) + '</strong> <span class="muted">source ' + esc(n.reason) + ' (' + esc(n.path) + '). ' + esc(n.action) + '.</span>') + '</li>');
    h += '<h3>Contradictions (' + d.contradictions.length + ')</h3>' + list(d.contradictions, (c) => '<li>' + go(c.a, '<strong>' + esc(c.a_title) + '</strong> (' + esc(c.a_choice) + ') conflicts with <strong>' + esc(c.b_title) + '</strong> (' + esc(c.b_choice) + ') <span class="muted">' + esc(c.action) + '.</span>') + '</li>');
    h += '<h3>Orphans (' + d.orphans.length + ')</h3>' + list(d.orphans, (n) => '<li>' + go(n.id, '<strong>' + esc(n.title) + '</strong> <span class="muted">' + esc(n.action) + '.</span>') + '</li>');
    h += '<h3>Token-cap violations (' + d.cap_violations.length + ')</h3>' + list(d.cap_violations, (v) => '<li><strong>' + esc(v.kind) + '</strong> ' + esc(v.id || '') + ' <span class="muted">' + esc(v.action) + '.</span></li>');
    h += '<h3>Merge proposals (' + d.merge_proposals.length + ')</h3>' + list(d.merge_proposals, (p) => '<li class="mono">' + esc(p.drop) + ' into ' + esc(p.keep) + ' (similarity ' + esc(p.similarity) + ') <span class="muted">Decide in the Review tab.</span></li>');
    $('tab-doctor').innerHTML = h;
  }

  /* ---------- events ---------- */
  function showTab(name) {
    S.tab = name;
    ['graph', 'brief', 'review', 'doctor'].forEach((t) => {
      const on = t === name;
      $('tab-' + t).hidden = !on; $('tabbtn-' + t).setAttribute('aria-selected', on ? 'true' : 'false');
    });
    if (name === 'graph') { resize(); draw(); }
    enter($('tab-' + name));
  }
  function enter(el) {
    if (!el || REDUCED) { return; }
    el.classList.remove('enter'); void el.offsetWidth; el.classList.add('enter');
  }
  window.__brainEnter = enter;
  (function legend() {
    const box = $('legend'); if (!box) { return; }
    box.innerHTML = TYPES.filter((t) => t !== 'Session').map((t) => '<span><i class="dot t-' + t + '"></i>' + t + '</span>').join('');
  })();
  function goto(id) {
    const n = S.byId[id]; if (!n) { return; }
    ensureVisible(n); showTab('graph');
    S.selected = id; centerOn(n); S.userMoved = true;
    renderDetail(); draw();
    select(id);
  }

  document.querySelector('.tabs').addEventListener('click', (ev) => { const b = ev.target.closest('button[data-tab]'); if (b) { showTab(b.getAttribute('data-tab')); } });
  $('project').addEventListener('change', (ev) => { history.replaceState(null, '', '#token=' + enc(TOKEN) + '&project=' + enc(ev.target.value)); loadProject(ev.target.value, false); });
  $('btn-fit').addEventListener('click', () => { S.userMoved = false; fit(); draw(); });
  $('btn-relayout').addEventListener('click', () => { S.settling = false; S.userMoved = false; layout(); });

  $('filters').addEventListener('change', (ev) => {
    const t = ev.target;
    if (t.name === 'colorby') { S.colorBy = t.value; buildFilters(); draw(); return; }
    if (t.id === 'showSuper') { S.showSuper = t.checked; refreshVisible(); kick(0.5); draw(); updateQCount(); return; }
    if (t.id === 'showLabels') { S.labels = t.checked; draw(); return; }
    const kind = t.getAttribute('data-kind'), val = t.getAttribute('data-val');
    if (kind === 'type') { S.types[val] = t.checked; }
    if (kind === 'status') { S.status[val] = t.checked; }
    refreshVisible();
    if (S.selected && S.byId[S.selected] && !S.byId[S.selected]._v) { S.selected = null; renderDetail(); }
    kick(0.5); draw(); updateQCount();
  });
  $('filters').addEventListener('input', (ev) => { if (ev.target.id === 'q') { S.query = ev.target.value; updateQCount(); draw(); } });
  $('filters').addEventListener('keydown', (ev) => {
    if (ev.target.id === 'q' && ev.key === 'Enter') {
      const q = S.query.trim().toLowerCase(); if (!q) { return; }
      const ids = Object.keys(matchSet(q).set);
      if (ids.length) { const n = S.byId[ids[0]]; S.selected = n.id; centerOn(n); S.userMoved = true; renderDetail(); draw(); select(n.id); }
    }
  });
  $('detail').addEventListener('click', (ev) => { const b = ev.target.closest('[data-goto]'); if (b) { goto(b.getAttribute('data-goto')); } });
  $('tab-doctor').addEventListener('click', (ev) => { const g = ev.target.closest('[data-goto]'); if (g) { goto(g.getAttribute('data-goto')); } });
  $('tab-review').addEventListener('click', (ev) => {
    const g = ev.target.closest('[data-goto]'); if (g) { goto(g.getAttribute('data-goto')); return; }
    const a = ev.target.closest('[data-act]'); if (!a) { return; }
    const id = a.getAttribute('data-id'), act = a.getAttribute('data-act');
    if (act === 'edit') { S.editing = id; renderReview(); return; }
    if (act === 'cancel') { S.editing = null; renderReview(); return; }
    if (act === 'save') {
      const card = a.closest('.card');
      decide(id, 'edit', { title: card.querySelector('[data-field=title]').value, summary: card.querySelector('[data-field=summary]').value });
      return;
    }
    decide(id, act);
  });

  window.addEventListener('resize', () => { resize(); draw(); });
  if (typeof ResizeObserver !== 'undefined') { new ResizeObserver(() => { if (S.tab === 'graph') { resize(); draw(); } }).observe($('stage')); }
  if (window.matchMedia) {
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    if (mq.addEventListener) { mq.addEventListener('change', () => { readTheme(); draw(); }); }
  }

  /* ---------- live refresh: poll a cheap change signal and reload when the project changed ---------- */
  let lastVersion = null, refreshing = false;
  function pollVersion() {
    if (!S.pid || refreshing || document.hidden) { return; }
    api('GET', '/api/version?project=' + enc(S.pid)).then((r) => {
      if (lastVersion === null || r.version === lastVersion) { lastVersion = r.version; return; }
      lastVersion = r.version; refreshing = true;
      return Promise.all([refetchGraphKeepingLayout(), fetchBrief(), fetchReview(), fetchDoctor()]).then(() => { refreshing = false; }, (e) => { refreshing = false; throw e; });
    }).catch(() => { refreshing = false; });
  }
  setInterval(pollVersion, 4000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) { pollVersion(); } });
  S.onProjectLoaded = () => { lastVersion = null; };

  /* ---------- start ---------- */
  readTheme();
  if (!TOKEN) { banner('No token in the address. Open the address that "brain view" printed.', true); return; }
  api('GET', '/api/projects').then((res) => {
    const sel = $('project');
    res.projects.forEach((p) => { const o = document.createElement('option'); o.value = p.id; o.textContent = p.name + ' (' + p.state + ')'; sel.appendChild(o); });
    if (!res.projects.length) { banner('No projects are registered yet. Run "brain init" in a project folder.', true); return; }
    const wanted = (/[#&]project=([^&]+)/.exec(location.hash) || [])[1];
    const start = [wanted && decodeURIComponent(wanted), res.current, res.projects[0].id].find((id) => id && res.projects.some((p) => p.id === id));
    sel.value = start;
    return loadProject(start, false);
  }).catch(fail);
  S.bench = { step: step, draw: draw, fit: fit, kick: kick };  // lets a test time frame cost without a visible window
  window.__brainState = S;
})();
