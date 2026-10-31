'use strict';
// 線上紅綠燈 browser client.
// Talks the binary protocol in server/protocol.py, predicts its own movement locally
// (the server validates it), smooths everyone else, and draws the arena on a canvas.

const C_CREATE = 0x01, C_JOIN = 0x02, C_START = 0x03, C_PING = 0x04, C_ADD_BOT = 0x05, C_REMOVE_BOT = 0x06, C_POS = 0x10, C_RED = 0x11, C_SHOOT = 0x12;
const S_ROOM = 0x81, S_ERROR = 0x82, S_START = 0x83, S_SNAP = 0x84, S_ITEM = 0x85,
  S_SETPOS = 0x86, S_OVER = 0x87, S_PONG = 0x88, S_AMMO = 0x89;
const F_GHOST = 1, F_ALIVE = 2, F_RED = 4, F_FROZEN = 8, F_BOOST = 16;
const ITEM_SPEED = 0;
const ERRORS = {
  1: 'Room not found', 2: 'That game has already started', 3: 'Room is full',
  4: 'Need at least 4 players to start', 5: 'Only the host can start',
};
// Keep in sync with WALLS_REL in server/game.py: [cx, cy, halfW, halfH, round] as arena fractions.
const WALLS_REL = [
  [0.500, 0.194, 0.080, 0.000, 0.027],
  [0.500, 0.806, 0.080, 0.000, 0.027],
  [0.194, 0.500, 0.000, 0.080, 0.027],
  [0.806, 0.500, 0.000, 0.080, 0.027],
  [0.500, 0.500, 0.027, 0.027, 0.027],
];

const $ = id => document.getElementById(id);
const enc = new TextEncoder(), dec = new TextDecoder();
const touch = matchMedia('(pointer: coarse)').matches || /[?&]touch\b/.test(location.search);
document.body.classList.toggle('touch', touch);

const st = {
  me: -1, host: -1, code: 0, names: new Map(), screen: 'join',
  playing: false, side: 1000, P: null, walls: [],
  players: new Map(),   // id -> {flags, x, y (latest), dx, dy (drawn)}
  items: new Map(),     // id -> {kind, x, y}
  bullets: new Map(),   // id -> {x, y, dx, dy}
  ammo: 0, endAt: 0, totalHumans: 0, winner: -1,
  posDirty: false, lastSend: 0,
  corrections: 0,       // server position corrections received (should stay ~0 when moving normally)
};

// ---- networking ------------------------------------------------------------------------

let ws;
function connect() {
  ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
  ws.binaryType = 'arraybuffer';
  ws.onmessage = e => onMessage(new DataView(e.data));
  ws.onclose = () => {
    const m = 'Disconnected from the server. Reload the page to reconnect.';
    $('joinMsg').textContent = m;
    $('lobbyMsg').textContent = m;
    if (st.screen === 'game') banner('Disconnected', 'Reload the page to reconnect', 1e9);
  };
}
function send(buf) { if (ws && ws.readyState === 1) ws.send(buf); }
function op(code) { send(new Uint8Array([code])); }
function nameBytes() {
  const raw = enc.encode($('nick').value.trim()).slice(0, 24);
  const out = new Uint8Array(raw.length + 1);
  out[0] = raw.length; out.set(raw, 1);
  return out;
}
const q = v => Math.max(0, Math.min(65535, Math.round(v / st.side * 65535)));
const unq = v => v / 65535 * st.side;

function sendPos(x, y) {
  const dv = new DataView(new ArrayBuffer(5));
  dv.setUint8(0, C_POS); dv.setUint16(1, q(x), true); dv.setUint16(3, q(y), true);
  send(dv.buffer);
}

function onMessage(dv) {
  switch (dv.getUint8(0)) {
    case S_ROOM: {
      st.code = dv.getUint32(1, true); st.me = dv.getUint8(5); st.host = dv.getUint8(6);
      const n = dv.getUint8(8);
      st.names.clear();
      let off = 9;
      for (let i = 0; i < n; i++) {
        const id = dv.getUint8(off), len = dv.getUint8(off + 1);
        st.names.set(id, dec.decode(new Uint8Array(dv.buffer, off + 2, len)));
        off += 2 + len;
      }
      for (const id of st.players.keys()) if (!st.names.has(id)) st.players.delete(id);   // left mid-game
      renderLobby();
      if (st.screen === 'join') show('lobby');
      break;
    }
    case S_ERROR: {
      const m = ERRORS[dv.getUint8(1)] || 'Error';
      $('joinMsg').textContent = m; $('lobbyMsg').textContent = m;
      $('lobbyMsg').classList.remove('info');
      break;
    }
    case S_START: onStart(dv); break;
    case S_SNAP: {
      const n = dv.getUint8(1);
      let off = 2;
      for (let i = 0; i < n; i++, off += 6) {
        const id = dv.getUint8(off), flags = dv.getUint8(off + 1);
        const x = unq(dv.getUint16(off + 2, true)), y = unq(dv.getUint16(off + 4, true));
        let p = st.players.get(id);
        if (!p) { p = { flags, x, y, dx: x, dy: y }; st.players.set(id, p); }
        if (id === st.me) {
          if (p.flags & F_ALIVE && !(flags & F_ALIVE)) banner('CAUGHT!', 'You are out. Keep watching.', 2500);
          else if (!(p.flags & F_FROZEN) && flags & F_FROZEN) banner('FROZEN', '', 900);
        } else { p.x = x; p.y = y; }
        p.flags = flags;
      }
      const m = dv.getUint8(off++);
      const seen = new Map();
      for (let i = 0; i < m; i++, off += 5) {
        const id = dv.getUint8(off), x = unq(dv.getUint16(off + 1, true)), y = unq(dv.getUint16(off + 3, true));
        const b = st.bullets.get(id) || { dx: x, dy: y };
        b.x = x; b.y = y; b.ghost = id >= 128;
        seen.set(id, b);
      }
      st.bullets = seen;
      break;
    }
    case S_ITEM:
      if (dv.getUint8(1)) {
        st.items.set(dv.getUint8(2), {
          kind: dv.getUint8(3), x: unq(dv.getUint16(4, true)), y: unq(dv.getUint16(6, true)), born: performance.now(),
        });
      } else st.items.delete(dv.getUint8(2));
      break;
    case S_SETPOS: {
      const me = st.players.get(st.me);
      if (me) { me.x = me.dx = unq(dv.getUint16(1, true)); me.y = me.dy = unq(dv.getUint16(3, true)); }
      st.corrections++;
      break;
    }
    case S_AMMO: st.ammo = dv.getUint8(1); updateAmmo(); break;
    case S_OVER: onOver(dv.getUint8(1)); break;
    case S_PONG: {
      const sent = pings.get(dv.getUint16(1, true));
      if (sent !== undefined) $('ping').textContent = `${(performance.now() - sent).toFixed(1)} ms`;
      break;
    }
  }
}

function onStart(dv) {
  const secs = dv.getUint16(1, true), k = dv.getUint8(3);
  const f = [];
  for (let i = 0; i < k; i++) f.push(dv.getFloat32(4 + i * 4, true));
  const [side, unit, playerR, boostSize, itemR, bulletR, hSpd, gSpd, hBoost, gBoost] = f;
  st.side = side;
  st.P = { unit, playerR, boostSize, itemR, bulletR, hSpd, gSpd, hBoost, gBoost };
  st.walls = WALLS_REL.map(w => w.map(v => v * side));
  st.players.clear(); st.items.clear(); st.bullets.clear();
  let off = 4 + k * 4;
  const n = dv.getUint8(off++);
  st.totalHumans = 0;
  for (let i = 0; i < n; i++, off += 6) {
    const id = dv.getUint8(off), flags = dv.getUint8(off + 1);
    const x = unq(dv.getUint16(off + 2, true)), y = unq(dv.getUint16(off + 4, true));
    st.players.set(id, { flags, x, y, dx: x, dy: y });
    if (!(flags & F_GHOST)) st.totalHumans++;
  }
  st.ammo = 0; updateAmmo();
  st.endAt = performance.now() + secs * 1000;
  st.playing = true;
  $('result').hidden = true;
  show('game');
  const ghost = st.players.get(st.me).flags & F_GHOST;
  $('redBtn').hidden = !!ghost;
  layout();
  banner(ghost ? 'You are a GHOST' : 'You are a HUMAN',
    ghost ? 'Catch every human!' : (touch ? 'Run! Red button = red light' : 'Run! Press Q for red light'), 2600);
}

function onOver(winner) {
  st.playing = false;
  const me = st.players.get(st.me);
  const mine = me ? (me.flags & F_GHOST ? 1 : 0) : -1;
  $('resultTitle').textContent = winner ? 'GHOSTS WIN' : 'HUMANS WIN';
  $('resultTitle').style.color = winner ? '#c49bff' : '#6be04f';
  $('resultSub').textContent = mine === winner ? 'Your team won!' : 'Your team lost.';
  $('result').hidden = false;
  $('banner').classList.remove('show');
}

const pings = new Map();
let pingSeq = 0;
setInterval(() => {
  pingSeq = (pingSeq + 1) & 0xffff;
  pings.set(pingSeq, performance.now());
  if (pings.size > 10) pings.delete(pings.keys().next().value);
  const dv = new DataView(new ArrayBuffer(3));
  dv.setUint8(0, C_PING); dv.setUint16(1, pingSeq, true);
  send(dv.buffer);
}, 2000);

// ---- screens -----------------------------------------------------------------------------

function show(name) {
  st.screen = name;
  for (const s of document.querySelectorAll('.screen')) s.classList.toggle('active', s.id === name);
}

function renderLobby() {
  $('roomCode').textContent = String(st.code).padStart(6, '0');
  const list = $('playerList');
  list.textContent = '';
  for (const [id, name] of st.names) {
    const li = document.createElement('li');
    li.textContent = name;
    if (id === st.me) li.className = 'me';
    else if (/^Bot_\d+$/.test(name)) li.className = 'bot';
    const tags = [id === st.host && 'host', id === st.me && 'you'].filter(Boolean);
    if (tags.length) {
      const t = document.createElement('span');
      t.className = 'tag'; t.textContent = `(${tags.join(', ')})`;
      li.append(t);
    }
    list.append(li);
  }
  const isHost = st.me === st.host, n = st.names.size;
  $('startBtn').hidden = !isHost;
  $('botControls').hidden = !isHost;
  $('addBotBtn').disabled = n >= 32;
  $('removeBotBtn').disabled = ![...st.names.values()].some(v => /^Bot_\d+$/.test(v));
  $('startBtn').disabled = n < 4;
  $('lobbyMsg').classList.add('info');
  $('lobbyMsg').textContent = n < 4 ? `Waiting for players (${n}/4)…`
    : isHost ? `${n} players ready` : 'Waiting for the host to start…';
}

let bannerTimer = 0;
function banner(title, sub, ms) {
  const b = $('banner');
  b.textContent = title;
  if (sub) { const s = document.createElement('small'); s.textContent = sub; b.append(s); }
  b.classList.add('show');
  clearTimeout(bannerTimer);
  bannerTimer = setTimeout(() => b.classList.remove('show'), ms);
}

function updateAmmo() {
  $('ammo').textContent = $('ammoKeys').textContent = `x${st.ammo}`;
  $('fireBtn').classList.toggle('empty', st.ammo === 0);
}

// ---- input -------------------------------------------------------------------------------

const keys = new Set();
const stick = { x: 0, y: 0, id: null };

addEventListener('keydown', e => {
  if (st.screen !== 'game' || e.target.tagName === 'INPUT') return;
  keys.add(e.code);
  if (e.code === 'KeyQ' && !e.repeat) op(C_RED);
  if (e.code === 'KeyE' && !e.repeat) op(C_SHOOT);
  if (e.code.startsWith('Arrow') || e.code === 'Space') e.preventDefault();
});
addEventListener('keyup', e => keys.delete(e.code));
addEventListener('blur', () => keys.clear());

function inputVector() {
  let x = stick.x, y = stick.y;
  if (keys.has('KeyA') || keys.has('ArrowLeft')) x -= 1;
  if (keys.has('KeyD') || keys.has('ArrowRight')) x += 1;
  if (keys.has('KeyW') || keys.has('ArrowUp')) y -= 1;
  if (keys.has('KeyS') || keys.has('ArrowDown')) y += 1;
  const m = Math.hypot(x, y);
  return m > 1 ? [x / m, y / m] : [x, y];
}

const stickEl = $('stick'), knob = $('knob');
function moveStick(e) {
  const r = stickEl.getBoundingClientRect(), rad = r.width / 2;
  let x = (e.clientX - r.left - rad) / rad, y = (e.clientY - r.top - rad) / rad;
  const m = Math.hypot(x, y);
  if (m > 1) { x /= m; y /= m; }
  const live = m > 0.15;   // dead zone
  stick.x = live ? x : 0; stick.y = live ? y : 0;
  knob.style.transform = `translate(${x * rad * 0.55}px, ${y * rad * 0.55}px)`;
}
stickEl.addEventListener('pointerdown', e => { stick.id = e.pointerId; stickEl.setPointerCapture(e.pointerId); moveStick(e); });
stickEl.addEventListener('pointermove', e => { if (e.pointerId === stick.id) moveStick(e); });
for (const ev of ['pointerup', 'pointercancel']) {
  stickEl.addEventListener(ev, e => {
    if (e.pointerId !== stick.id) return;
    stick.id = null; stick.x = stick.y = 0; knob.style.transform = '';
  });
}
$('redBtn').addEventListener('pointerdown', e => { e.preventDefault(); op(C_RED); });
$('fireBtn').addEventListener('pointerdown', e => { e.preventDefault(); op(C_SHOOT); });

// ---- join / lobby buttons ------------------------------------------------------------------

try { $('nick').value = localStorage.getItem('nick') || ''; } catch { /* storage blocked */ }
if (!$('nick').value) $('nick').value = `Player_#${String(Math.floor(Math.random() * 99) + 1).padStart(2, '0')}`;
function rememberNick() { try { localStorage.setItem('nick', $('nick').value.trim()); } catch { /* ignore */ } }

$('code').addEventListener('input', e => { e.target.value = e.target.value.replace(/\D/g, '').slice(0, 6); });
$('code').addEventListener('keydown', e => { if (e.key === 'Enter') $('joinBtn').click(); });
$('joinBtn').addEventListener('click', () => {
  const code = $('code').value;
  if (!/^\d{6}$/.test(code)) { $('joinMsg').textContent = 'Enter the 6-digit room number'; return; }
  rememberNick();
  const name = nameBytes();
  const buf = new Uint8Array(5 + name.length);
  new DataView(buf.buffer).setUint32(1, Number(code), true);
  buf[0] = C_JOIN; buf.set(name, 5);
  send(buf);
});
$('createBtn').addEventListener('click', () => {
  rememberNick();
  const name = nameBytes();
  const buf = new Uint8Array(1 + name.length);
  buf[0] = C_CREATE; buf.set(name, 1);
  send(buf);
});
$('startBtn').addEventListener('click', () => op(C_START));
$('addBotBtn').addEventListener('click', () => op(C_ADD_BOT));
$('removeBotBtn').addEventListener('click', () => op(C_REMOVE_BOT));
$('againBtn').addEventListener('click', () => { $('result').hidden = true; renderLobby(); show('lobby'); });

// ---- simulation (own player only; must match server/game.py) ---------------------------------

function radius(flags) { return st.P.playerR * (flags & F_BOOST ? st.P.boostSize : 1); }
function speed(flags) {
  const P = st.P, g = flags & F_GHOST;
  return (flags & F_BOOST ? (g ? P.gBoost : P.hBoost) : (g ? P.gSpd : P.hSpd)) * P.unit;
}
function pushOut(x, y, r) {
  for (const [cx, cy, hx, hy, rr] of st.walls) {
    const qx = Math.min(Math.max(x, cx - hx), cx + hx), qy = Math.min(Math.max(y, cy - hy), cy + hy);
    const dx = x - qx, dy = y - qy, m = r + rr, d2 = dx * dx + dy * dy;
    if (d2 >= m * m) continue;
    if (d2 > 1e-12) { const d = Math.sqrt(d2); x = qx + dx / d * m; y = qy + dy / d * m; }
    else if (hx - Math.abs(x - cx) < hy - Math.abs(y - cy)) x = cx + (x >= cx ? 1 : -1) * (hx + m);
    else y = cy + (y >= cy ? 1 : -1) * (hy + m);
  }
  return [Math.min(Math.max(x, r), st.side - r), Math.min(Math.max(y, r), st.side - r)];
}

function updateSelf(dt, now) {
  const me = st.players.get(st.me);
  if (!me) return;
  const f = me.flags;
  if (f & F_ALIVE && !(f & (F_RED | F_FROZEN))) {
    const [ix, iy] = inputVector();
    if (ix || iy) {
      // small sub-steps so fast boosts slide along walls the same way the server does
      const dist = speed(f) * dt, steps = Math.ceil(dist / st.P.playerR) || 1;
      let x = me.x, y = me.y;
      for (let i = 0; i < steps; i++) [x, y] = pushOut(x + ix * dist / steps, y + iy * dist / steps, radius(f));
      me.x = me.dx = x; me.y = me.dy = y;
      st.posDirty = true;
    }
  }
  if (st.posDirty && now - st.lastSend >= 15) {   // at most ~60 position packets per second
    sendPos(me.x, me.y);
    st.posDirty = false; st.lastSend = now;
  }
}

function smooth(dt) {
  const k = 1 - Math.exp(-dt * 28), kb = 1 - Math.exp(-dt * 45);
  for (const [id, p] of st.players) {
    if (id === st.me) continue;
    p.dx += (p.x - p.dx) * k; p.dy += (p.y - p.dy) * k;
  }
  for (const b of st.bullets.values()) { b.dx += (b.x - b.dx) * kb; b.dy += (b.y - b.dy) * kb; }
}

// ---- rendering ---------------------------------------------------------------------------

const cv = $('cv'), ctx = cv.getContext('2d');
const view = { dpr: 1, s: 1, ox: 0, oy: 0, A: 0, bg: null };

function layout() {
  const r = $('stage').getBoundingClientRect();
  view.dpr = Math.min(devicePixelRatio || 1, 2);
  cv.width = Math.round(r.width * view.dpr);
  cv.height = Math.round(r.height * view.dpr);
  const w = cv.width, h = cv.height;
  view.A = Math.min(w, h) / 1.1;   // floor size; leaves room for the glowing border
  view.s = view.A / st.side;
  view.ox = (w - view.A) / 2;
  view.oy = (h - view.A) / 2;
  view.bg = renderArena();
}
addEventListener('resize', () => { if (st.screen === 'game') layout(); });

function roundRect(c, x, y, w, h, r) {
  c.beginPath();
  c.roundRect ? c.roundRect(x, y, w, h, r) : c.rect(x, y, w, h);
}

// The arena never changes during a round, so draw it once to an offscreen canvas.
function renderArena() {
  const off = document.createElement('canvas');
  off.width = cv.width; off.height = cv.height;
  const c = off.getContext('2d'), { A, ox, oy, s } = view;
  const bw = A * 0.021;
  c.save();
  c.shadowColor = 'rgba(140, 220, 255, .55)'; c.shadowBlur = A * 0.04;
  roundRect(c, ox - bw, oy - bw, A + 2 * bw, A + 2 * bw, A * 0.035);
  c.fillStyle = '#b3f0ff'; c.fill();
  c.restore();
  const g = c.createRadialGradient(ox + A / 2, oy + A / 2, A * 0.1, ox + A / 2, oy + A / 2, A * 0.75);
  g.addColorStop(0, '#1a176a'); g.addColorStop(1, '#2a2e85');
  roundRect(c, ox, oy, A, A, A * 0.015);
  c.fillStyle = g; c.fill();
  for (const [cx, cy, hx, hy, rr] of st.walls) {
    const x = ox + (cx - hx - rr) * s, y = oy + (cy - hy - rr) * s;
    const w = (hx + rr) * 2 * s, h = (hy + rr) * 2 * s;
    c.save();
    c.shadowColor = 'rgba(150, 225, 255, .75)'; c.shadowBlur = A * 0.045;
    roundRect(c, x, y, w, h, rr * s);
    c.fillStyle = '#b3f0ff'; c.fill();
    c.restore();
    if (hx && hy) {   // centre block: purple glass inside
      const ih = (hx + rr * 0.1) * s;
      const ig = c.createRadialGradient(ox + cx * s, oy + cy * s, 0, ox + cx * s, oy + cy * s, ih * 1.4);
      ig.addColorStop(0, '#7b4fe6'); ig.addColorStop(1, '#7aa6f0');
      roundRect(c, ox + cx * s - ih, oy + cy * s - ih, ih * 2, ih * 2, rr * s * 0.5);
      c.fillStyle = ig; c.fill();
    } else {          // bars: thin gradient line along the core
      const x1 = ox + (cx - hx) * s, y1 = oy + (cy - hy) * s, x2 = ox + (cx + hx) * s, y2 = oy + (cy + hy) * s;
      const lg = c.createLinearGradient(x1, y1, x2, y2);
      lg.addColorStop(0, '#86d3ff'); lg.addColorStop(0.5, '#7b4fe6'); lg.addColorStop(1, '#86d3ff');
      c.strokeStyle = lg; c.lineWidth = rr * s * 0.4; c.lineCap = 'round';
      c.beginPath(); c.moveTo(x1, y1); c.lineTo(x2, y2); c.stroke();
    }
  }
  return off;
}

const COLORS = {
  human: { ring: '#3fbf2a', fill: '#dcffd2', label: '#4fd03a' },
  ghost: { ring: '#6a2ff0', fill: '#9a5cff', label: '#ff6ad5' },
  red: { ring: '#ff2b36', fill: '#ff8a8a' },
  frozen: { ring: '#5cc8ff', fill: '#e6f9ff' },
};

function draw(now) {
  const { s, ox, oy, A, dpr } = view;
  ctx.clearRect(0, 0, cv.width, cv.height);
  if (view.bg) ctx.drawImage(view.bg, 0, 0);
  if (!st.P) return;
  const X = x => ox + x * s, Y = y => oy + y * s;

  for (const it of st.items.values()) drawItem(X(it.x), Y(it.y), st.P.itemR * s, it, now);

  for (const b of st.bullets.values()) {
    ctx.save();
    ctx.shadowColor = b.ghost ? '#b48cff' : '#8fe9ff'; ctx.shadowBlur = 14 * dpr;
    ctx.fillStyle = b.ghost ? '#e2ceff' : '#d8f8ff';
    ctx.beginPath(); ctx.arc(X(b.dx), Y(b.dy), Math.max(3 * dpr, st.P.bulletR * s), 0, Math.PI * 2); ctx.fill();
    ctx.restore();
  }

  const fs = Math.max(11 * dpr, A * 0.021);
  ctx.textAlign = 'center'; ctx.textBaseline = 'bottom';
  // others first, you on top
  const order = [...st.players.entries()].sort((a, b) => (a[0] === st.me) - (b[0] === st.me));
  for (const [id, p] of order) {
    if (!(p.flags & F_ALIVE)) continue;
    const f = p.flags, ghost = f & F_GHOST;
    const x = X(p.dx), y = Y(p.dy), r = radius(f) * s;
    const base = ghost ? COLORS.ghost : COLORS.human;
    const col = f & F_RED ? COLORS.red : f & F_FROZEN ? COLORS.frozen : base;
    ctx.save();
    if (f & F_BOOST) { ctx.shadowColor = '#ffd400'; ctx.shadowBlur = r * 1.2; }
    else if (f & F_RED) { ctx.shadowColor = '#ff2b36'; ctx.shadowBlur = r * (0.8 + 0.4 * Math.sin(now / 150)); }
    ctx.fillStyle = col.ring;
    ctx.beginPath(); ctx.arc(x, y, r, 0, Math.PI * 2); ctx.fill();
    ctx.restore();
    ctx.fillStyle = col.fill;
    ctx.beginPath(); ctx.arc(x, y, r * 0.72, 0, Math.PI * 2); ctx.fill();
    if (f & F_FROZEN) drawFlake(x, y, r * 0.55, '#5cc8ff', Math.max(1, r * 0.09));
    ctx.font = `600 ${fs}px "Source Sans 3", "Segoe UI", sans-serif`;
    ctx.fillStyle = base.label;
    ctx.fillText(st.names.get(id) || '', x, y - r - fs * 0.25);
    if (id === st.me) {
      const ty = y - r - fs * 1.3, tw = fs * 0.75;
      ctx.fillStyle = '#ffd400';
      ctx.beginPath(); ctx.moveTo(x - fs * 1.2 - tw / 2, ty - tw * 0.9); ctx.lineTo(x - fs * 1.2 + tw / 2, ty - tw * 0.9);
      ctx.lineTo(x - fs * 1.2, ty); ctx.closePath(); ctx.fill();
      ctx.textAlign = 'left';
      ctx.fillText('YOU', x - fs * 1.2 + tw * 0.6, ty + fs * 0.05);
      ctx.textAlign = 'center';
    }
  }
}

function drawItem(x, y, r, it, now) {
  const age = (now - it.born) / 1000;
  const pop = Math.min(1, age * 4), pulse = 1 + 0.07 * Math.sin(now / 180);
  const R = r * pop * pulse;
  ctx.save();
  ctx.shadowColor = it.kind === ITEM_SPEED ? '#ffd400' : '#8fe9ff'; ctx.shadowBlur = R;
  ctx.fillStyle = it.kind === ITEM_SPEED ? '#ffcf33' : '#a9e9ff';
  ctx.beginPath(); ctx.arc(x, y, R, 0, Math.PI * 2); ctx.fill();
  ctx.restore();
  if (it.kind === ITEM_SPEED) {   // lightning bolt
    ctx.fillStyle = '#6a3c00';
    ctx.beginPath();
    const u = R / 10;
    ctx.moveTo(x + 1 * u, y - 7 * u); ctx.lineTo(x - 4 * u, y + 1 * u); ctx.lineTo(x, y + 1 * u);
    ctx.lineTo(x - 1 * u, y + 7 * u); ctx.lineTo(x + 4 * u, y - 1 * u); ctx.lineTo(x, y - 1 * u);
    ctx.closePath(); ctx.fill();
  } else drawFlake(x, y, R * 0.65, '#253079', Math.max(1, R * 0.13));
}

function drawFlake(x, y, r, color, lw) {
  ctx.strokeStyle = color; ctx.lineWidth = lw; ctx.lineCap = 'round';
  ctx.beginPath();
  for (let i = 0; i < 3; i++) {
    const a = i * Math.PI / 3 + Math.PI / 2, c = Math.cos(a) * r, d = Math.sin(a) * r;
    ctx.moveTo(x - c, y - d); ctx.lineTo(x + c, y + d);
  }
  ctx.stroke();
}

// ---- HUD + main loop -----------------------------------------------------------------------

let lastTimer = '', lastCount = '';
function updateHud(now) {
  const left = Math.max(0, Math.ceil((st.endAt - now) / 1000));
  const t = st.playing ? `${String(Math.floor(left / 60)).padStart(2, '0')}:${String(left % 60).padStart(2, '0')}` : lastTimer;
  if (t !== lastTimer) {
    $('timer').textContent = lastTimer = t;
    $('timer').parentElement.classList.toggle('low', left <= 30);
  }
  let alive = 0;
  for (const p of st.players.values()) if (!(p.flags & F_GHOST) && p.flags & F_ALIVE) alive++;
  const c = `Human ${alive}/${st.totalHumans}`;
  if (c !== lastCount) $('humanCount').textContent = lastCount = c;
  const me = st.players.get(st.me);
  $('redBtn').classList.toggle('on', !!(me && me.flags & F_RED));
  $('spectate').hidden = !(st.playing && me && !(me.flags & F_ALIVE));
}

let lastFrame = performance.now();
function frame(now) {
  requestAnimationFrame(frame);
  const dt = Math.min(0.05, (now - lastFrame) / 1000);
  lastFrame = now;
  if (st.screen !== 'game' || !st.P) return;
  if (st.playing) updateSelf(dt, now);
  smooth(dt);
  draw(now);
  updateHud(now);
}

connect();
requestAnimationFrame(frame);
