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
  1: '找不到房間，請確認號碼', 2: '這場遊戲已經開始囉', 3: '房間已滿',
  4: '至少需要 4 位玩家，可加入機器人', 5: '等房主按下開始吧',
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
const touch = matchMedia('(any-pointer: coarse)').matches || navigator.maxTouchPoints > 0
  || /[?&]touch\b/.test(location.search);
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
    const m = '連線中斷，請重新整理頁面以連線。';
    $('joinMsg').textContent = m;
    $('lobbyMsg').textContent = m;
    if (st.screen === 'game') banner('連線中斷', '請重新整理頁面，再回來一起玩！', 1e9);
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
          if (p.flags & F_ALIVE && !(flags & F_ALIVE)) banner('被抓到啦！', '先幫夥伴加油，下一局再挑戰！', 2500);
          else if (!(p.flags & F_FROZEN) && flags & F_FROZEN) banner('凍住了！', '稍等一下就能繼續跑', 900);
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
  banner(ghost ? '巫婆出動！' : '快跑，小朋友！',
    ghost ? '追上並抓住所有小朋友！' : (touch ? '躲開巫婆！按「停」就能亮紅燈' : '躲開巫婆！按 Q 亮紅燈，按 E 發射冰凍子彈'), 3200);
}

function onOver(winner) {
  st.playing = false;
  const me = st.players.get(st.me);
  const mine = me ? (me.flags & F_GHOST ? 1 : 0) : -1;
  $('resultTitle').textContent = winner ? '巫婆大獲全勝！' : '小朋友逃脫成功！';
  $('resultTitle').style.color = winner ? '#78549d' : '#4f763d';
  $('resultSub').textContent = mine === winner ? '漂亮！這一局屬於你們 ✦' : '差一點點！再來一局吧。';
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
    li.textContent = /^Bot_\d+$/.test(name) ? `機器人 ${name.split('_')[1]}` : name;
    if (id === st.me) li.className = 'me';
    else if (/^Bot_\d+$/.test(name)) li.className = 'bot';
    const tags = [id === st.host && '房主', id === st.me && '你'].filter(Boolean);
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
  $('lobbyMsg').textContent = n < 4 ? `已集合 ${n} / 4 人，${isHost ? '加入機器人就能先玩囉！' : '等其他夥伴加入吧！'}`
    : isHost ? `${n} 位夥伴準備好了，隨時可以出發！` : '夥伴到齊，等待房主開始…';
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
stickEl.addEventListener('pointerdown', e => {
  if (stick.id !== null) return;
  stick.id = e.pointerId; stickEl.setPointerCapture(e.pointerId); moveStick(e);
});
stickEl.addEventListener('pointermove', e => { if (e.pointerId === stick.id) moveStick(e); });
function resetStick() {
  stick.id = null; stick.x = stick.y = 0; knob.style.transform = '';
}
for (const ev of ['pointerup', 'pointercancel', 'lostpointercapture']) {
  stickEl.addEventListener(ev, e => {
    if (e.pointerId === stick.id) resetStick();
  });
}
addEventListener('blur', resetStick);
document.addEventListener('visibilitychange', () => {
  if (document.hidden) { keys.clear(); resetStick(); }
});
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
  if (!/^\d{6}$/.test(code)) { $('joinMsg').textContent = '請輸入朋友分享的 6 位數房間號碼'; return; }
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
  if (r.width <= 0 || r.height <= 0) return;
  view.dpr = Math.min(devicePixelRatio || 1, 2);
  cv.width = Math.round(r.width * view.dpr);
  cv.height = Math.round(r.height * view.dpr);
  const w = cv.width, h = cv.height;
  // Use the empty side space for desktop player cards. On taller desktop
  // windows reserve room for both cards without changing the world geometry.
  const reserve = !touch && r.width >= 960 ? Math.min(240, r.width * .16) + 28 : 0;
  view.A = Math.min(w - reserve * 2 * view.dpr, h) / 1.1;
  const sideSpace = (r.width - view.A / view.dpr) / 2;
  const showInfo = !touch && sideSpace >= 176 && r.height >= 240;
  $('stage').style.setProperty('--player-panel-width', `${Math.floor(Math.min(240, sideSpace - 28))}px`);
  $('witchPanel').hidden = $('childPanel').hidden = !showInfo;
  view.s = view.A / st.side;
  view.ox = (w - view.A) / 2;
  view.oy = (h - view.A) / 2;
  view.bg = renderArena();
}
// The actual stage changes size after rotation, browser toolbar changes and
// touch-control reflow. Observe it rather than relying only on window.resize.
let layoutFrame = 0;
function scheduleLayout() {
  cancelAnimationFrame(layoutFrame);
  layoutFrame = requestAnimationFrame(() => {
    if (st.screen === 'game' && st.P) layout();
  });
}
addEventListener('resize', scheduleLayout);
if (typeof ResizeObserver !== 'undefined') new ResizeObserver(scheduleLayout).observe($('stage'));
if (window.visualViewport) window.visualViewport.addEventListener('resize', scheduleLayout);


function roundRect(c, x, y, w, h, r) {
  c.beginPath();
  c.roundRect ? c.roundRect(x, y, w, h, r) : c.rect(x, y, w, h);
}

// The arena never changes during a round, so draw it once to an offscreen canvas.
function renderArena() {
  const off = document.createElement('canvas');
  off.width = cv.width; off.height = cv.height;
  const c = off.getContext('2d'), { A, ox, oy } = view;
  const bw = A * 0.018;
  c.imageSmoothingEnabled = false;
  c.fillStyle = '#acbc8e';
  c.fillRect(ox-bw+5, oy-bw+7, A+bw*2, A+bw*2);
  c.fillStyle = '#49613c';
  c.fillRect(ox-bw, oy-bw, A+bw*2, A+bw*2);
  c.fillStyle = '#e0eac2'; c.fillRect(ox, oy, A, A);
  const tile = A/20;
  for (let row=0; row<20; row++) {
    for (let col=0; col<20; col++) {
      const x = ox+col*tile, y = oy+row*tile, u = tile/12;
      if ((row+col)%2===0) {
        c.fillStyle = '#dce6bb'; c.fillRect(x,y,tile,tile);
      }
      if ((row*7+col*11)%13===0) {
        c.fillStyle = '#b2c68c';
        c.fillRect(x+3*u,y+6*u,u,3*u);
        c.fillRect(x+5*u,y+4*u,u,5*u);
        c.fillRect(x+7*u,y+7*u,u,2*u);
      }
      // Tiny, low-contrast wildflowers belong to the ground, not the walls.
      if ((row*13+col*7)%61===0) {
        c.fillStyle = '#91ae73'; c.fillRect(x+8*u,y+7*u,u,3*u);
        c.fillStyle = '#fff6d5';
        c.fillRect(x+7*u,y+5*u,3*u,3*u);
        c.fillStyle = '#d4b76f'; c.fillRect(x+8*u,y+6*u,u,u);
      }
    }
  }
  st.walls.forEach((wall,index) => drawBushWall(c,wall,index));
  return off;
}

// Chunky leaf pixels follow the existing solid collider. Small edge notches
// create a jagged hedge silhouette; no smooth ellipse or rounded path is drawn.
function drawBushWall(c, [cx,cy,hx,hy,rr], variant) {
  const { s,ox,oy } = view;
  const w = (hx+rr)*2, h = (hy+rr)*2, unit = rr/8;
  const cols = Math.ceil(w/unit), rows = Math.ceil(h/unit);
  const pw = w/cols, ph = h/rows, x0 = cx-w/2, y0 = cy-h/2;
  const palettes = [
    ['#354f35','#496d40','#60894a','#80a65c','#a6c77b'],
    ['#3a5137','#506e42','#739451','#92b463','#b6ce84'],
    ['#314d3d','#466b49','#5e8953','#81a66a','#a9c78a'],
  ];
  const colors = palettes[variant%palettes.length];
  for (let row=0; row<rows; row++) {
    for (let col=0; col<cols; col++) {
      const dx=-w/2+(col+.5)*pw, dy=-h/2+(row+.5)*ph;
      const qx=Math.max(Math.abs(dx)-hx,0), qy=Math.max(Math.abs(dy)-hy,0);
      const edge=rr-Math.hypot(qx,qy);
      // Deterministic two-pixel leaf tips break up the long straight edges.
      const notch = ((Math.floor(col/2)*3+Math.floor(row/2)*5+variant)%5===0) ? unit*1.5 : 0;
      if (edge<notch) continue;
      const lx=(col+Math.floor(row/7)*3+variant*2)%8, ly=(row+variant)%7;
      let shade=2;
      // Repeated pointed leaf fans: pale tips, green sides, dark stems.
      if (ly===0 && lx>=3 && lx<=4) shade=4;
      else if (ly===1 && lx>=2 && lx<=5) shade=3;
      else if (ly===2 && lx>=1 && lx<=6) shade=3;
      else if (ly>=4 && (lx===3 || lx===4)) shade=1;
      else if (lx===0 && ly>=3) shade=1;
      if (edge<unit*1.1) shade=dy>0 ? 0 : 1;
      else if (edge<unit*2 && dy<0) shade=3;
      if (dy>h*.31 && shade>1) shade--;
      c.fillStyle=colors[shade];
      const x=Math.round(ox+(x0+col*pw)*s), y=Math.round(oy+(y0+row*ph)*s);
      const ex=Math.round(ox+(x0+(col+1)*pw)*s), ey=Math.round(oy+(y0+(row+1)*ph)*s);
      c.fillRect(x,y,ex-x,ey-y);
    }
  }
}

const COLORS = {
  human: { ring: '#42523a', fill: '#91c876', label: '#344936' },
  ghost: { ring: '#4e365f', fill: '#9470b8', label: '#644181' },
  red: { ring: '#874743', fill: '#f3a69a' },
  frozen: { ring: '#426783', fill: '#c2e2e9' },
};
const PIXEL_CHILD = [
  '....................',
  '.......hhhhhh.......',
  '.....hhhhhhhhhh.....',
  '.....hhhhhhhhhh.....',
  '....hhhhhhhhhhhh....',
  '....hhhhhhhhhhhh....',
  '....hhhhhssssssh....',
  '....hseesssseesh....',
  '....sseesssseess....',
  '....sppsssssspps....',
  '.....sssseessss.....',
  '........ssss........',
  '.....##aa######.....',
  '....#++aaaaa+++#....',
  '...ss++aa++aa++ss...',
  '...ss++++++aa++ss...',
  '...ss++++++aa++ss...',
  '...ss++++++aa++ss...',
  '.....llllllllll.....',
  '.....llllllllll.....',
  '......sss..sss......',
  '......sss..sss......',
  '.....bbbb..bbbb.....',
  '.....####..####.....',
];
const PIXEL_WITCH = [
  '............###.....',
  '..........####......',
  '.........#####......',
  '........#######.....',
  '.......#++++++#.....',
  '.......#++++++#.....',
  '......#aaaggaaa#....',
  '...#tttttttttttt#...',
  '..################..',
  '.....hssssssssh.....',
  '.....hsessssesh.....',
  '.....hppsssspph.....',
  '....hhssseessshh....',
  '....hhh######hhh....',
  '....hh#++++++#hh....',
  '.....++++gg++++.....',
  '.....++++++++++.....',
  '....s#++++++++#s....',
  '....s#++++++++#s....',
  '....#++++++++++#....',
  '....############....',
  '......aaa..aaa......',
  '.....bbbb..bbbb.....',
  '....#####..#####....',
];

function drawPixelPlayer(x, y, r, ghost, col, now, moving) {
  const u = r / 12, bob = moving ? Math.sin(now / 90) * u : 0;
  ctx.fillStyle = '#34493625';
  ctx.fillRect(x-r*.75, y+r*.75, r*1.5, r*.35);
  const pattern = ghost ? PIXEL_WITCH : PIXEL_CHILD;
  const palette = { '#': col.ring, '+': col.fill, h: ghost ? '#b36b48' : '#784d37',
    s: '#ffd4af', e: '#44383c', p: '#eaa099', a: '#f2bf62',
    l: '#d7a367', b: '#654433', t: '#ba91d6', g: '#fff0aa' };
  for (let row = 0; row < pattern.length; row++) {
    for (let c = 0; c < pattern[row].length; c++) {
      const color = palette[pattern[row][c]];
      if (!color) continue;
      ctx.fillStyle = color;
      ctx.fillRect(Math.round(x-pattern[0].length*u/2+c*u), Math.round(y-pattern.length*u/2+row*u+bob), Math.ceil(u), Math.ceil(u));
    }
  }
}

// Track rendered movement so local prediction and remote interpolation both
// leave their exhaust behind the character, including diagonal movement.
function boostDirection(p, now) {
  const dx = p.dx - (p.jetLastX ?? p.dx), dy = p.dy - (p.jetLastY ?? p.dy);
  const distance = Math.hypot(dx, dy);
  if (distance > .04) {
    p.jetDX = dx / distance; p.jetDY = dy / distance; p.jetMovedAt = now;
  }
  p.jetLastX = p.dx; p.jetLastY = p.dy;
  return {
    dx: p.jetDX ?? 0, dy: p.jetDY ?? -1,
    thrust: Math.max(.3, 1 - (now - (p.jetMovedAt ?? -1000)) / 180),
  };
}

function drawBoostJet(x, y, r, direction, now, seed) {
  ctx.save();
  ctx.translate(x, y);
  ctx.rotate(Math.atan2(-direction.dy, -direction.dx));
  // Square layers preserve the pixel style, with a soft yellow light outside.
  const tick = Math.floor(now / 65) + seed;
  const u = Math.max(1, r * .2);
  const length = (5 + tick % 3) * direction.thrust;
  ctx.shadowColor = '#ffdb42'; ctx.shadowBlur = r * .85;
  for (let i = Math.ceil(length); i >= 0; i--) {
    const half = Math.max(.5, Math.round(2 * (1 - i / (length + 1))));
    ctx.globalAlpha = .3 + .55 * (1 - i / (length + 1));
    ctx.fillStyle = i > length * .65 ? '#efb52e' : '#ffda45';
    ctx.fillRect(r * .5 + i * u, -half * u, u + 1, half * u * 2);
  }
  ctx.globalAlpha = .95;
  ctx.fillStyle = '#fff5a5';
  ctx.fillRect(r * .5, -u, Math.max(u, length * u * .6), u * 2);
  ctx.fillStyle = '#fffde1';
  ctx.fillRect(r * .5, -u * .5, Math.max(u, length * u * .3), u);
  // Small glowing pixels drift away from the exhaust tip.
  if (direction.thrust > .35) {
    for (let i = 0; i < 3; i++) {
      const phase = ((now / 240 + i / 3 + seed * .17) % 1 + 1) % 1;
      ctx.globalAlpha = (1 - phase) * .6;
      ctx.fillStyle = '#f6ca3f';
      const size = u * (1 - phase * .5);
      ctx.fillRect(r * .6 + length * u + phase * r, (i - 1) * u * 1.5, size, size);
    }
  }
  ctx.restore();
}

function draw(now) {
  const { s, ox, oy, A, dpr } = view;
  ctx.clearRect(0, 0, cv.width, cv.height);
  if (view.bg) ctx.drawImage(view.bg, 0, 0);
  if (!st.P) return;
  const X = x => ox + x * s, Y = y => oy + y * s;

  for (const it of st.items.values()) drawItem(X(it.x), Y(it.y), st.P.itemR * s, it, now);

  for (const b of st.bullets.values()) {
    ctx.save();
    ctx.shadowColor = 'transparent'; ctx.shadowBlur = 0;
    const br = Math.max(3 * dpr, st.P.bulletR * s);
    ctx.fillStyle = b.ghost ? '#78549d' : '#426783';
    ctx.fillRect(X(b.dx)-br, Y(b.dy)-br, br*2, br*2);
    ctx.fillStyle = '#fffdf6'; ctx.fillRect(X(b.dx)-br*.4, Y(b.dy)-br*.4, br*.8, br*.8);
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
    const jet = boostDirection(p, now);
    if (st.playing && (f & F_BOOST) && !(f & (F_RED | F_FROZEN))) {
      drawBoostJet(x, y, r, jet, now, id);
    }
    drawPixelPlayer(x, y, r, ghost, col, now,
      !(f & (F_RED | F_FROZEN)) && (id === st.me ? inputVector().some(Boolean) : Math.hypot(p.x-p.dx,p.y-p.dy) > .3));
    if (f & F_FROZEN) drawFlake(x, y, r * 0.55, '#426783', Math.max(1, r * 0.09));
    if (f & F_RED) {
      ctx.fillStyle = '#874743';
      ctx.fillRect(x-r*.12, y-r*.5, r*.24, r*.65);
      ctx.fillRect(x-r*.12, y+r*.3, r*.24, r*.2);
    }
    ctx.font = `700 ${fs}px "PingFang TC", system-ui, sans-serif`;
    ctx.fillStyle = base.label;
    ctx.fillText(st.names.get(id) || '', x, y - r - fs * 0.25);
    if (id === st.me) {
      const ty = y - r - fs * 1.3, tw = fs * 0.75;
      ctx.fillStyle = '#7d5d25';
      ctx.beginPath(); ctx.moveTo(x - fs * 1.2 - tw / 2, ty - tw * 0.9); ctx.lineTo(x - fs * 1.2 + tw / 2, ty - tw * 0.9);
      ctx.lineTo(x - fs * 1.2, ty); ctx.closePath(); ctx.fill();
      ctx.textAlign = 'left';
      ctx.fillText('你', x - fs * 1.2 + tw * 0.6, ty + fs * 0.05);
      ctx.textAlign = 'center';
    }
  }
}

function drawItem(x, y, r, it, now) {
  const age = (now - it.born) / 1000;
  const pop = Math.min(1, age * 4), pulse = 1 + 0.07 * Math.sin(now / 180);
  const R = r * pop * pulse;
  ctx.save();
  ctx.shadowColor = 'transparent'; ctx.shadowBlur = 0;
  ctx.fillStyle = it.kind === ITEM_SPEED ? '#ac812e' : '#426783';
  ctx.fillRect(x-R, y-R, R*2, R*2);
  ctx.fillStyle = it.kind === ITEM_SPEED ? '#f6d778' : '#c2e2e9';
  ctx.fillRect(x-R*.78, y-R*.78, R*1.56, R*1.56);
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

// Derive every badge from the server snapshot; multiple effects may coexist.
function playerStatus(flags) {
  if (!(flags & F_ALIVE)) return [{ kind: 'out', label: '出局' }];
  const status = [{ kind: 'alive', label: '存活' }];
  if (flags & F_FROZEN) status.push({ kind: 'frozen', label: '冰凍中' });
  if (flags & F_BOOST) status.push({ kind: 'boost', label: '加速中' });
  if (flags & F_RED) status.push({ kind: 'red', label: '紅燈保護' });
  return status;
}

let lastRosterKey = '';
function updatePlayerPanels() {
  if (touch) return;
  const entries = [...st.players].map(([id,p]) => [id,st.names.get(id) || '玩家',p.flags]);
  const key = JSON.stringify([st.me,entries]);
  if (key === lastRosterKey) return;
  lastRosterKey = key;
  for (const ghost of [true,false]) {
    const team = entries.filter(([, ,flags]) => !!(flags & F_GHOST) === ghost);
    const prefix = ghost ? 'witch' : 'child';
    const alive = team.filter(([, ,flags]) => flags & F_ALIVE).length;
    $(prefix+'Summary').textContent = `${alive} / ${team.length} 存活`;
    const list = $(prefix+'Roster');
    list.textContent = '';
    for (const [id,name,flags] of team) {
      const li = document.createElement('li');
      li.className = 'status-player' + (id === st.me ? ' is-me' : '') + (!(flags & F_ALIVE) ? ' is-out' : '');
      const title = document.createElement('div');
      title.className = 'status-player-name';
      const nick = document.createElement('span');
      nick.className = 'status-nick';
      nick.textContent = /^Bot_\d+$/.test(name) ? `機器人 ${name.split('_')[1]}` : name;
      title.append(nick);
      if (id === st.me) {
        const me = document.createElement('span');
        me.className = 'status-me'; me.textContent = '你'; title.append(me);
      }
      const badges = document.createElement('div');
      badges.className = 'status-badges';
      for (const { kind,label } of playerStatus(flags)) {
        const badge = document.createElement('span');
        badge.className = 'status-badge status-' + kind;
        badge.textContent = label; badges.append(badge);
      }
      li.append(title,badges); list.append(li);
    }
  }
}

let lastTimer = '', lastCount = '';
function updateHud(now) {
  updatePlayerPanels();
  const left = Math.max(0, Math.ceil((st.endAt - now) / 1000));
  const t = st.playing ? `${String(Math.floor(left / 60)).padStart(2, '0')}:${String(left % 60).padStart(2, '0')}` : lastTimer;
  if (t !== lastTimer) {
    $('timer').textContent = lastTimer = t;
    $('timer').parentElement.classList.toggle('low', left <= 30);
  }
  let alive = 0;
  for (const p of st.players.values()) if (!(p.flags & F_GHOST) && p.flags & F_ALIVE) alive++;
  const c = `存活 ${alive} / ${st.totalHumans}`;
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
