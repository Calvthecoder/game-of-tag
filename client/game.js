'use strict';
// 線上紅綠燈 browser client.
// Talks the binary protocol in server/protocol.py, predicts its own movement locally
// (the server validates it), smooths everyone else, and draws the arena on a canvas.

const C_CREATE = 0x01, C_JOIN = 0x02, C_START = 0x03, C_PING = 0x04,
  C_ADD_BOT = 0x05, C_REMOVE_BOT = 0x06, C_ENABLE_RESUME = 0x07, C_RESUME = 0x08, C_LEAVE = 0x09, C_SETTINGS = 0x0A,
  C_POS = 0x10, C_RED = 0x11, C_SHOOT = 0x12, C_TRAP = 0x13;
const S_ROOM = 0x81, S_ERROR = 0x82, S_START = 0x83, S_SNAP = 0x84, S_ITEM = 0x85,
  S_SETPOS = 0x86, S_OVER = 0x87, S_PONG = 0x88, S_AMMO = 0x89, S_TRAP = 0x8A, S_TRAP_READY = 0x8B,
  S_SESSION = 0x8C, S_RESUMED = 0x8D, S_LEFT = 0x8E, S_PRESENCE = 0x8F, S_SETTINGS = 0x90;
const E_RESUME_EXPIRED = 6, E_RESUME_BUSY = 7;
const F_GHOST = 1, F_ALIVE = 2, F_RED = 4, F_FROZEN = 8, F_BOOST = 16, F_SLOW = 32; // bit 5 = slow
const ITEM_SPEED = 0;
const ERRORS = {
  1: '找不到房間，請確認號碼', 2: '這場遊戲已經開始囉', 3: '房間已滿',
  4: '至少需要 4 位玩家，可加入機器人', 5: '等房主按下開始吧', 8: '正在等待離線玩家返回或席位到期',
};
// Keep in sync with WALLS_REL in server/game.py: [cx, cy, halfW, halfH, round] as arena fractions.
const WALLS_REL = [
  [0.297, 0.141, 0.010, 0.041, 0.006],
  [0.703, 0.141, 0.010, 0.041, 0.006],
  [0.422, 0.203, 0.010, 0.072, 0.006],
  [0.578, 0.203, 0.010, 0.072, 0.006],
  [0.266, 0.172, 0.010, 0.010, 0.006],
  [0.734, 0.172, 0.010, 0.010, 0.006],
  [0.172, 0.281, 0.010, 0.025, 0.006],
  [0.500, 0.266, 0.057, 0.010, 0.006],
  [0.828, 0.281, 0.010, 0.025, 0.006],
  [0.125, 0.297, 0.025, 0.010, 0.006],
  [0.391, 0.297, 0.010, 0.010, 0.006],
  [0.609, 0.297, 0.010, 0.010, 0.006],
  [0.875, 0.297, 0.025, 0.010, 0.006],
  [0.297, 0.391, 0.010, 0.010, 0.006],
  [0.703, 0.391, 0.010, 0.010, 0.006],
  [0.203, 0.422, 0.072, 0.010, 0.006],
  [0.797, 0.422, 0.072, 0.010, 0.006],
  [0.266, 0.516, 0.010, 0.072, 0.006],
  [0.734, 0.516, 0.010, 0.072, 0.006],
  [0.188, 0.578, 0.057, 0.010, 0.006],
  [0.812, 0.578, 0.057, 0.010, 0.006],
  [0.297, 0.609, 0.010, 0.010, 0.006],
  [0.703, 0.609, 0.010, 0.010, 0.006],
  [0.141, 0.703, 0.041, 0.010, 0.006],
  [0.391, 0.703, 0.010, 0.010, 0.006],
  [0.609, 0.703, 0.010, 0.010, 0.006],
  [0.859, 0.703, 0.041, 0.010, 0.006],
  [0.172, 0.734, 0.010, 0.010, 0.006],
  [0.500, 0.734, 0.088, 0.010, 0.006],
  [0.828, 0.734, 0.010, 0.010, 0.006],
  [0.422, 0.812, 0.010, 0.057, 0.006],
  [0.578, 0.812, 0.010, 0.057, 0.006],
  [0.281, 0.828, 0.025, 0.010, 0.006],
  [0.719, 0.828, 0.025, 0.010, 0.006],
  [0.297, 0.875, 0.010, 0.025, 0.006],
  [0.703, 0.875, 0.010, 0.025, 0.006],
];
// Keep in sync with WALLS_EXTRA in server/game.py: added on the complex map.
const WALLS_EXTRA = [
  [0.500, 0.380, 0.040, 0.010, 0.006],
  [0.500, 0.620, 0.040, 0.010, 0.006],
  [0.370, 0.500, 0.010, 0.010, 0.006],
  [0.630, 0.500, 0.010, 0.010, 0.006],
];
// The simple map drops the 1x1-tile blocks. Same predicate as is_small_block() in server/game.py.
const isSmallBlock = w => w[2] <= 0.0101 && w[3] <= 0.0101;
// Map complexity 0 = simple, 1 = standard, 2 = complex (same rule as walls_for() in server/game.py).
function wallsFor(level) {
  if (level === 0) return WALLS_REL.filter(w => !isSmallBlock(w));
  if (level === 2) return WALLS_REL.concat(WALLS_EXTRA);
  return WALLS_REL;
}

// Lobby settings: [key, label, option labels, description per option]. Values are wire values 0/1/2.
const SETTING_DEFS = [
  ['difficulty', '難度', 'BOT LEVEL', ['簡單', '普通', '困難'],
    ['機器人反應慢、很少用技能', '機器人行為維持標準', '機器人反應快，會用紅燈、冰凍子彈與陷阱']],
  ['map', '地圖複雜度', 'MAP', ['簡單', '標準', '複雜'],
    ['拿掉小方塊，視野開闊', '經典草原地圖', '多了幾道矮牆，路線更曲折']],
  ['items', '道具生成', 'ITEMS', ['慢', '標準', '快'],
    ['道具 0.7 倍頻率', '道具 1.0 倍頻率', '道具 1.4 倍頻率']],
];
const SETTINGS_DEFAULT = [1, 1, 1];

const $ = id => document.getElementById(id);
const enc = new TextEncoder(), dec = new TextDecoder();
const touch = matchMedia('(any-pointer: coarse)').matches || navigator.maxTouchPoints > 0
  || /[?&]touch\b/.test(location.search);
const demo = new URLSearchParams(location.search).has('demo');
document.body.classList.toggle('touch', touch);

const st = {
  me: -1, host: -1, code: 0, names: new Map(), offline: new Set(), screen: 'join',
  settings: SETTINGS_DEFAULT.slice(),   // [difficulty, map, items] as last announced by the server
  playing: false, side: 1000, P: null, walls: [],
  players: new Map(),   // id -> {flags, x, y (latest), dx, dy (drawn)}
  items: new Map(),     // id -> {kind, x, y}
  bullets: new Map(),   // id -> {x, y, dx, dy}
  traps: new Map(),     // team/id -> {ghost, x, y, born}
  trapReady: [true, true], // team 0 = humans, 1 = ghosts
  ammo: 0, endAt: 0, totalHumans: 0, winner: -1,
  posDirty: false, lastSend: 0,
  corrections: 0,       // server position corrections received (should stay ~0 when moving normally)
};

// ---- networking ------------------------------------------------------------------------

let ws, token = null, graceMs = 0;
let reconnecting = false, leaving = false, retryTimer = 0, attemptTimer = 0, leaveTimer = 0;
let retryUntil = 0, restoreStarted = null, demoPaused = false;
const network = { status: '連線中', rtt: '—', restoreBytes: 0, recoveryReport: '' };

function updateNetwork() {
  const online = ws && ws.readyState === WebSocket.OPEN;
  $('connectionHint').textContent = reconnecting ? network.status
    : st.offline.size ? st.offline.size + ' 位玩家暫時離線' : '';
  $('networkStatus').textContent = network.status;
  $('networkRtt').textContent = network.rtt;
  const report = $('recoveryReport');
  report.textContent = network.recoveryReport;
  report.hidden = !network.recoveryReport;
  $('demoDisconnect').hidden = !demo;
  $('demoDisconnect').disabled = !online || !st.playing || reconnecting || leaving || !token;
  for (const button of document.querySelectorAll('[data-leave]')) button.disabled = !online || reconnecting || leaving;
  $('createBtn').disabled = $('joinBtn').disabled = !online || reconnecting;
  $('reconnectBtn').hidden = online || reconnecting || st.screen !== 'join';
}

function connect() {
  const socket = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
  ws = socket;
  socket.binaryType = 'arraybuffer';
  if (reconnecting) {
    attemptTimer = setTimeout(() => {
      if (socket === ws && reconnecting) socket.close(1000);
    }, 3000);
  }
  $('reconnectBtn').hidden = true;
  $('createBtn').disabled = $('joinBtn').disabled = true;
  socket.onopen = () => {
    if (socket !== ws) return;
    if (reconnecting) {
      const request = new Uint8Array(5 + token.length);
      request[0] = C_RESUME;
      new DataView(request.buffer).setUint32(1, st.code, true);
      request.set(token, 5);
      network.restoreBytes = 0;
      network.status = '新 WebSocket 已連線，正在同步';
      send(request);
    } else {
      network.status = 'WebSocket 已連線';
      $('joinMsg').textContent = '';
      op(C_ENABLE_RESUME);
    }
    updateNetwork();
  };
  socket.onmessage = e => {
    if (socket !== ws) return;
    if (demo && reconnecting) network.restoreBytes += e.data.byteLength;
    onMessage(new DataView(e.data));
  };
  socket.onclose = () => {
    if (socket !== ws) return;
    clearTimeout(attemptTimer);
    pings.clear();
    network.rtt = '—';
    $('ping').textContent = '';
    if (!leaving && token && (st.playing || reconnecting)) {
      scheduleRecovery();
    } else {
      home(leaving ? '已返回首頁，可重新連線。' : '連線中斷，請重新連線。');
    }
  };
}

function scheduleRecovery() {
  const now = performance.now();
  if (!reconnecting) {
    reconnecting = true;
    retryUntil = now + graceMs + 10000;
    restoreStarted = null;
    network.recoveryReport = '';
    keys.clear();
    resetStick();
    st.posDirty = false;
    $('banner').classList.remove('show');
  }
  if (now >= retryUntil) {
    home('重連等待時間結束，請重新連線。');
    return;
  }
  const delay = demoPaused ? 5000 : 500;
  demoPaused = false;
  network.status = delay === 5000 ? '測試斷線 5 秒，稍後重連' : '連線中斷，正在嘗試回到原局';
  updateNetwork();
  retryTimer = setTimeout(() => {
    if (demo && restoreStarted === null) restoreStarted = performance.now();
    connect();
  }, delay);
}

function home(message) {
  clearTimeout(retryTimer);
  clearTimeout(attemptTimer);
  clearTimeout(leaveTimer);
  token = null;
  reconnecting = leaving = demoPaused = false;
  st.playing = st.posDirty = false;
  if (st.code) $('code').value = String(st.code);
  st.code = 0;
  st.me = st.host = -1;
  st.P = null;
  st.names.clear();
  st.offline.clear();
  st.settings = SETTINGS_DEFAULT.slice();
  st.players.clear();
  st.traps.clear();
  st.bullets.clear();
  st.items.clear();
  keys.clear();
  resetStick();
  $('result').hidden = true;
  $('banner').classList.remove('show');
  $('joinMsg').textContent = message;
  network.status = ws && ws.readyState === WebSocket.OPEN ? 'WebSocket 已連線' : '未連線';
  network.recoveryReport = '';
  show('join');
  updateNetwork();
}

function leaveRoom() {
  if (leaving || reconnecting || !st.code || ws.readyState !== WebSocket.OPEN) return;
  if (st.playing && !window.confirm('退出這一局並回到首頁？')) return;
  leaving = true;
  keys.clear();
  resetStick();
  op(C_LEAVE);
  updateNetwork();
  leaveTimer = setTimeout(() => ws.close(1000), 3000);
}

function send(buf) {
  if (!ws || ws.readyState !== WebSocket.OPEN) return false;
  ws.send(buf);
  return true;
}
function op(code) { return send(new Uint8Array([code])); }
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
      const code = dv.getUint8(1);
      if (reconnecting && code === E_RESUME_BUSY) {
        ws.close(1000);
        break;
      }
      if (reconnecting && code === E_RESUME_EXPIRED) {
        home('原局席位已到期或已關閉。可以加入新房間。');
        op(C_ENABLE_RESUME);
        break;
      }
      const m = ERRORS[code] || 'Error';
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
    case S_TRAP: // spawn/remove a trap using its team ID
      if (dv.getUint8(1)) {
        const team = dv.getUint8(2);
        const age = dv.byteLength >= 9 ? dv.getUint16(7, true) : 0;
        st.traps.set(team, { ghost: !!team, x: unq(dv.getUint16(3, true)), y: unq(dv.getUint16(5, true)), born: performance.now() - age });
      } else st.traps.delete(dv.getUint8(2));
      break;
    case S_TRAP_READY: // server-owned team cooldown state
      st.trapReady[dv.getUint8(1)] = !!dv.getUint8(2);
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
      const seq = dv.getUint16(1, true), sent = pings.get(seq);
      if (pings.delete(seq)) {
        $('ping').textContent = network.rtt = (performance.now() - sent).toFixed(1) + ' ms';
        updateNetwork();
      }
      break;
    }
    case S_SESSION:
      graceMs = dv.getUint16(1, true);
      token = new Uint8Array(dv.buffer.slice(3));
      updateNetwork();
      break;
    case S_PRESENCE:
      st.offline = new Set(new Uint8Array(dv.buffer, 1));
      renderLobby();
      updateNetwork();
      break;
    case S_RESUMED: {
      const now = performance.now(), inGame = !!dv.getUint8(1);
      clearTimeout(attemptTimer);
      reconnecting = false;
      network.status = 'WebSocket 已連線';
      if (demo) {
        const outcome = inGame ? '已回到同一局' : '已回到原房間大廳';
        const duration = (now - restoreStarted).toFixed(1);
        network.recoveryReport = `${outcome} · 恢復 ${duration} ms · 補同步 ${network.restoreBytes} B`;
      }
      st.playing = inGame;
      if (inGame) {
        st.endAt = now + dv.getUint32(6, true);
        st.totalHumans = dv.getUint8(10);
        banner('已回到同一局', '倒數和場上狀態已同步', 1400);
      } else {
        $('result').hidden = true;
        show('lobby');
        renderLobby();
      }
      updateNetwork();
      break;
    }
    case S_SETTINGS:
      if (dv.byteLength >= 4) {
        st.settings = [dv.getUint8(1), dv.getUint8(2), dv.getUint8(3)];
        renderSettings();
      }
      break;
    case S_LEFT:
      home('已退出房間。可以建立或加入新房間。');
      break;
  }
}

function onStart(dv) {
  const secs = dv.getUint16(1, true), k = dv.getUint8(3);
  const f = [];
  for (let i = 0; i < k; i++) f.push(dv.getFloat32(4 + i * 4, true));
  // Trap settings follow the original ten f32 values in S_START.
  const [side, unit, playerR, boostSize, itemR, bulletR, hSpd, gSpd, hBoost, gBoost, trapR = 0, slowFactor = 1, trapArm = 0.5, trapLife = 8, trapCooldown = 12, slowDuration = 1.5,
    mapLevel = 1, difficulty = 1, itemSpeed = 1] = f;
  st.side = side;
  st.P = { unit, playerR, boostSize, itemR, bulletR, hSpd, gSpd, hBoost, gBoost, trapR, slowFactor, trapArm, trapLife, trapCooldown, slowDuration };
  st.settings = [difficulty, mapLevel, itemSpeed];   // the round's settings win over any stale lobby value
  st.mapLevel = mapLevel;
  st.walls = wallsFor(mapLevel).map(w => w.map(v => v * side));
  st.players.clear(); st.items.clear(); st.bullets.clear();
  st.traps.clear(); st.trapReady = [true, true]; // reset for the new round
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
  view.panPtr = null;
  cv.style.cursor = '';
  st.endAt = performance.now() + secs * 1000;
  st.playing = !reconnecting;
  st.posDirty = false;
  $('result').hidden = true;
  show('game');
  const ghost = st.players.get(st.me).flags & F_GHOST;
  $('redBtn').hidden = !!ghost;
  layout();
  if (!reconnecting) {
    network.recoveryReport = '';
    banner(ghost ? '巫婆出動！' : '快跑，小朋友！',
      ghost ? '追上並抓住所有小朋友！' : (touch ? '躲開巫婆！按「停」就能亮紅燈' : '躲開巫婆！按 Q 亮紅燈，按 E 發射冰凍子彈'), 3200);
  }
  updateNetwork();
}

function onOver(winner) {
  st.playing = false;
  st.traps.clear(); // remove remaining trap graphics at round end
  view.panPtr = null;
  cv.style.cursor = '';
  const me = st.players.get(st.me);
  const mine = me ? (me.flags & F_GHOST ? 1 : 0) : -1;
  $('resultTitle').textContent = winner ? '巫婆大獲全勝！' : '小朋友逃脫成功！';
  $('resultTitle').style.color = winner ? '#78549d' : '#4f763d';
  $('resultSub').textContent = mine === winner ? '漂亮！這一局屬於你們 ✦' : '差一點點！再來一局吧。';
  $('result').hidden = false;
  $('banner').classList.remove('show');
  updateNetwork();
}

const pings = new Map();
let pingSeq = 0;
setInterval(() => {
  pingSeq = (pingSeq + 1) & 0xffff;
  const dv = new DataView(new ArrayBuffer(3));
  dv.setUint8(0, C_PING); dv.setUint16(1, pingSeq, true);
  if (send(dv.buffer)) pings.set(pingSeq, performance.now());
  if (pings.size > 10) pings.delete(pings.keys().next().value);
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
    const tags = [id === st.host && '房主', id === st.me && '你', st.offline.has(id) && '離線'].filter(Boolean);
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
  $('startBtn').disabled = n < 4 || st.offline.size > 0;
  renderSettings();
  $('lobbyMsg').classList.add('info');
  $('lobbyMsg').textContent = st.offline.size ? '正在等待離線玩家返回或席位到期。'
    : n < 4 ? `已集合 ${n} / 4 人，${isHost ? '加入機器人就能先玩囉！' : '等其他夥伴加入吧！'}`
      : isHost ? `${n} 位夥伴準備好了，隨時可以出發！` : '夥伴到齊，等待房主開始…';
}

// Build the three setting rows once; renderSettings() only toggles state afterwards.
function buildSettings() {
  const root = $('settingsList');
  SETTING_DEFS.forEach(([key, label, tag, options], row) => {
    const group = document.createElement('div');
    group.className = 'setting-row';
    group.dataset.setting = key;
    const head = document.createElement('div');
    head.className = 'setting-head';
    const title = document.createElement('span');
    title.className = 'setting-name';
    title.id = `setting-${key}`;
    title.textContent = label;
    const en = document.createElement('small');
    en.textContent = tag;
    head.append(title, en);
    const seg = document.createElement('div');
    seg.className = 'segmented';
    seg.setAttribute('role', 'radiogroup');
    seg.setAttribute('aria-labelledby', title.id);
    options.forEach((text, value) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'seg-btn';
      b.dataset.value = String(value);
      b.setAttribute('role', 'radio');
      b.textContent = text;
      b.addEventListener('click', () => changeSetting(row, value));
      seg.append(b);
    });
    const note = document.createElement('p');
    note.className = 'setting-note';
    group.append(head, seg, note);
    root.append(group);
  });
}

function renderSettings() {
  const isHost = st.me === st.host;
  $('settingsPanel').classList.toggle('readonly', !isHost);
  $('settingsHint').textContent = isHost ? '只有房主可以調整，大家會同步看到' : '由房主設定，這裡同步顯示目前選項';
  SETTING_DEFS.forEach(([, , , , notes], row) => {
    const group = $('settingsList').children[row];
    if (!group) return;
    const value = st.settings[row];
    for (const b of group.querySelectorAll('.seg-btn')) {
      const on = Number(b.dataset.value) === value;
      b.classList.toggle('on', on);
      b.setAttribute('aria-checked', String(on));
      b.setAttribute('aria-disabled', String(!isHost));
      b.tabIndex = isHost ? 0 : -1;
    }
    group.querySelector('.setting-note').textContent = notes[value] || '';
  });
}

// Only the host's request is accepted by the server; the echoed S_SETTINGS updates every screen.
function changeSetting(row, value) {
  if (st.me !== st.host || st.me < 0 || st.settings[row] === value) return;
  const next = st.settings.slice();
  next[row] = value;
  send(new Uint8Array([C_SETTINGS, ...next]));
}
buildSettings();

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
  if (e.key === 'Escape') $('networkPanel').hidden = true;
  if (st.screen !== 'game' || !canAct() || e.target.tagName === 'INPUT') return;
  keys.add(e.code);
  if (e.code === 'KeyQ' && !e.repeat) op(C_RED);
  if (e.code === 'KeyE' && !e.repeat) op(C_SHOOT);
  if (e.code === 'KeyR' && !e.repeat) requestTrap(); // keyboard trap skill
  if (e.code.startsWith('Arrow')) e.preventDefault();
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
$('redBtn').addEventListener('pointerdown', e => { e.preventDefault(); if (canAct()) op(C_RED); });
$('fireBtn').addEventListener('pointerdown', e => { e.preventDefault(); if (canAct()) op(C_SHOOT); });
$('trapBtn').addEventListener('pointerdown', e => { e.preventDefault(); requestTrap(); }); // touch trap skill

function canAct() { return st.playing && !reconnecting && !leaving; }

// Local availability preview; the server still validates each request.
function trapStatus(me) {
  if (!canAct() || !st.P || !st.P.trapR || !me || !(me.flags & F_ALIVE)) return '不可使用';
  if (me.flags & (F_RED | F_FROZEN)) return '不可使用';
  if (!st.trapReady[Number(!!(me.flags & F_GHOST))]) return '冷卻中';

  const r = st.P.trapR; // match the server placement boundary and wall checks
  if (me.x < r || me.y < r || me.x > st.side - r || me.y > st.side - r) return '位置受限';

  for (const [cx, cy, hx, hy, rr] of st.walls) {
    const dx = me.x - Math.min(Math.max(me.x, cx - hx), cx + hx);
    const dy = me.y - Math.min(Math.max(me.y, cy - hy), cy + hy);
    if (dx * dx + dy * dy < (r + rr) ** 2) return '位置受限';
  }
  return '可使用';
}

// Send the existing position first, then the one-byte trap request.
function requestTrap() {
  const me = st.players.get(st.me);
  if (trapStatus(me) !== '可使用') return;
  if (st.posDirty) {  // flush our current position before the placement request
    sendPos(me.x, me.y);
    st.posDirty = false; st.lastSend = performance.now();
  }
  op(C_TRAP);
}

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
$('reconnectBtn').addEventListener('click', connect);
for (const button of document.querySelectorAll('[data-leave]')) button.addEventListener('click', leaveRoom);
for (const button of document.querySelectorAll('[data-network]')) {
  button.addEventListener('click', () => {
    $('networkPanel').hidden = !$('networkPanel').hidden;
    updateNetwork();
  });
}
$('closeNetwork').addEventListener('click', () => { $('networkPanel').hidden = true; });
$('demoDisconnect').addEventListener('click', () => {
  if (!demo || !canAct() || !token || ws.readyState !== WebSocket.OPEN) return;
  demoPaused = true;
  ws.close(4000, 'classroom disconnect demo');
});

// ---- simulation (own player only; must match server/game.py) ---------------------------------

function radius(flags) { return st.P.playerR * (flags & F_BOOST ? st.P.boostSize : 1); }
function speed(flags) {
  const P = st.P, g = flags & F_GHOST;
  if (flags & F_BOOST) return (g ? P.gBoost : P.hBoost) * P.unit; // boost overrides slow
  return (g ? P.gSpd : P.hSpd) * P.unit * (flags & F_SLOW ? P.slowFactor : 1);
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

const VIEW_SIDE = 800;
const cv = $('cv'), ctx = cv.getContext('2d');
const mm = $('minimap'), mctx = mm.getContext('2d');
const view = { dpr: 1, s: 1, ox: 0, oy: 0, A: 0, bg: null, bgScale: 1, camX: 0, camY: 0, panPtr: null, panLastX: 0, panLastY: 0 };

function viewSide() { return Math.min(VIEW_SIDE, st.side || VIEW_SIDE); }

function isSpectating() {
  const me = st.players.get(st.me);
  return st.screen === 'game' && st.playing && !!(me && !(me.flags & F_ALIVE));
}

function clampCam(x, y) {
  const maxCam = Math.max(0, st.side - viewSide());
  return [Math.min(Math.max(x, 0), maxCam), Math.min(Math.max(y, 0), maxCam)];
}

function updateCamera() {
  if (isSpectating()) {
    [view.camX, view.camY] = clampCam(view.camX, view.camY);
    return;
  }
  const vs = viewSide();
  const me = st.players.get(st.me);
  const cx = me ? me.dx : st.side / 2;
  const cy = me ? me.dy : st.side / 2;
  [view.camX, view.camY] = clampCam(cx - vs / 2, cy - vs / 2);
}

cv.addEventListener('pointerdown', e => {
  if (!isSpectating() || view.panPtr !== null) return;
  if (e.pointerType === 'mouse' && e.button !== 0) return;
  view.panPtr = e.pointerId;
  view.panLastX = e.clientX;
  view.panLastY = e.clientY;
  cv.setPointerCapture(e.pointerId);
  cv.style.cursor = 'grabbing';
});
cv.addEventListener('pointermove', e => {
  if (e.pointerId !== view.panPtr) return;
  if (!isSpectating()) { view.panPtr = null; cv.style.cursor = ''; return; }
  const dx = (e.clientX - view.panLastX) * view.dpr;
  const dy = (e.clientY - view.panLastY) * view.dpr;
  view.panLastX = e.clientX;
  view.panLastY = e.clientY;
  [view.camX, view.camY] = clampCam(view.camX - dx / view.s, view.camY - dy / view.s);
});
function stopPan(e) {
  if (e && e.pointerId !== undefined && e.pointerId !== view.panPtr) return;
  view.panPtr = null;
  cv.style.cursor = isSpectating() ? 'grab' : '';
}
for (const ev of ['pointerup', 'pointercancel', 'lostpointercapture']) {
  cv.addEventListener(ev, stopPan);
}
addEventListener('blur', () => stopPan());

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
  $('witchPanel').hidden = $('childPanel').hidden = $('minimapPanel').hidden = !showInfo;
  if (showInfo) {
    const mr = mm.getBoundingClientRect();
    const ms = Math.max(1, Math.round(mr.width));
    if (mm.width !== ms || mm.height !== ms) { mm.width = ms; mm.height = ms; }
  }
  view.s = view.A / viewSide();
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
  const bgScale = Math.min(view.s, 2048 / st.side);
  view.bgScale = bgScale;
  const bgSize = Math.max(1, Math.round(st.side * bgScale));
  const off = document.createElement('canvas');
  off.width = bgSize; off.height = bgSize;
  const c = off.getContext('2d');
  c.imageSmoothingEnabled = false;
  c.fillStyle = '#e0eac2'; c.fillRect(0, 0, bgSize, bgSize);
  const tile = bgSize / 20;
  for (let row=0; row<20; row++) {
    for (let col=0; col<20; col++) {
      const x = col*tile, y = row*tile, u = tile/12;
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
  drawBoundaryTerrain(c, bgSize, bgScale);
  st.walls.forEach((wall,index) => drawBushWall(c,wall,index,bgScale));
  return off;
}

// Distinct dirt, cobblestone, and wooden fence posts along the 4 arena edges
// give an unmistakable visual cue before players reach the outer wall.
function drawBoundaryTerrain(c, bgSize, s) {
  const band = Math.max(6, Math.round(36 * s));
  const rim = Math.max(3, Math.round(14 * s));
  const step = Math.max(8, Math.round(50 * s));
  const px = Math.max(2, Math.round(4 * s));

  // Inner worn dirt path along all 4 edges
  c.fillStyle = '#d4c394';
  c.fillRect(0, 0, bgSize, band);
  c.fillRect(0, bgSize - band, bgSize, band);
  c.fillRect(0, band, band, bgSize - band * 2);
  c.fillRect(bgSize - band, band, band, bgSize - band * 2);

  // Subtle inner edge line separating grass and boundary path
  c.fillStyle = '#9c875a';
  c.fillRect(band - 1, band - 1, bgSize - band * 2 + 2, 1);
  c.fillRect(band - 1, bgSize - band, bgSize - band * 2 + 2, 1);
  c.fillRect(band - 1, band, 1, bgSize - band * 2);
  c.fillRect(bgSize - band, band, 1, bgSize - band * 2);

  // Outer earth/stone rim
  c.fillStyle = '#745f47';
  c.fillRect(0, 0, bgSize, rim);
  c.fillRect(0, bgSize - rim, bgSize, rim);
  c.fillRect(0, rim, rim, bgSize - rim * 2);
  c.fillRect(bgSize - rim, rim, rim, bgSize - rim * 2);

  // Cobblestone & fence post accents along the perimeter
  for (let pos = Math.round(step / 2); pos < bgSize - step / 2; pos += step) {
    // Top & bottom fence posts + pebbles
    for (const yPost of [rim - px, bgSize - rim - px * 2]) {
      c.fillStyle = '#5b432b';
      c.fillRect(pos - px, yPost, px * 2, px * 3);
      c.fillStyle = '#8b6944';
      c.fillRect(pos - px, yPost, px * 2, px);
    }
    c.fillStyle = '#c2af7e';
    c.fillRect(pos + Math.round(step * 0.4), Math.round((rim + band) / 2), px, px);
    c.fillRect(pos + Math.round(step * 0.4), bgSize - Math.round((rim + band) / 2) - px, px, px);

    // Left & right fence posts + pebbles
    for (const xPost of [rim - px, bgSize - rim - px * 2]) {
      c.fillStyle = '#5b432b';
      c.fillRect(xPost, pos - px, px * 3, px * 2);
      c.fillStyle = '#8b6944';
      c.fillRect(xPost, pos - px, px, px * 2);
    }
    c.fillStyle = '#c2af7e';
    c.fillRect(Math.round((rim + band) / 2), pos + Math.round(step * 0.4), px, px);
    c.fillRect(bgSize - Math.round((rim + band) / 2) - px, pos + Math.round(step * 0.4), px, px);
  }
}

// Chunky leaf pixels follow the existing solid collider. Small edge notches
// create a jagged hedge silhouette; no smooth ellipse or rounded path is drawn.
function drawBushWall(c, [cx,cy,hx,hy,rr], variant, s) {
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
      const x=Math.round((x0+col*pw)*s), y=Math.round((y0+row*ph)*s);
      const ex=Math.round((x0+(col+1)*pw)*s), ey=Math.round((y0+(row+1)*ph)*s);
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

function drawMinimap() {
  if ($('minimapPanel').hidden || !st.P) return;
  const ms = mm.width;
  if (ms <= 0) return;
  const scale = ms / st.side;
  mctx.imageSmoothingEnabled = false;
  mctx.fillStyle = '#e0eac2';
  mctx.fillRect(0, 0, ms, ms);
  // Subtle bush walls
  mctx.fillStyle = '#8fad73';
  for (const [cx, cy, hx, hy, rr] of st.walls) {
    const x = Math.round((cx - hx - rr) * scale);
    const y = Math.round((cy - hy - rr) * scale);
    const w = Math.max(1, Math.round((hx + rr) * 2 * scale));
    const h = Math.max(1, Math.round((hy + rr) * 2 * scale));
    mctx.fillRect(x, y, w, h);
  }
  // Current 500x500 viewport frame
  const vs = viewSide();
  mctx.strokeStyle = 'rgba(73, 97, 60, 0.45)';
  mctx.lineWidth = 1;
  mctx.strokeRect(
    Math.round(view.camX * scale) + 0.5,
    Math.round(view.camY * scale) + 0.5,
    Math.max(1, Math.round(vs * scale) - 1),
    Math.max(1, Math.round(vs * scale) - 1)
  );
  // Items: 1 pixel each (speed = yellow, freeze ammo = blue)
  for (const it of st.items.values()) {
    const ix = Math.min(ms - 1, Math.max(0, Math.round(it.x * scale)));
    const iy = Math.min(ms - 1, Math.max(0, Math.round(it.y * scale)));
    mctx.fillStyle = it.kind === ITEM_SPEED ? '#e6b822' : '#2b6cb0';
    mctx.fillRect(ix, iy, 1, 1);
  }
  // Players (including bots): 4x4 (16 pixels) with dark border and 2x2 (4 pixels) light center
  const order = [...st.players.entries()].sort((a, b) => (a[0] === st.me) - (b[0] === st.me));
  for (const [, p] of order) {
    if (!(p.flags & F_ALIVE)) continue;
    const ghost = p.flags & F_GHOST;
    const bx = Math.min(ms - 4, Math.max(0, Math.round(p.dx * scale) - 2));
    const by = Math.min(ms - 4, Math.max(0, Math.round(p.dy * scale) - 2));
    mctx.fillStyle = ghost ? '#4e365f' : '#344936';
    mctx.fillRect(bx, by, 4, 4);
    mctx.fillStyle = ghost ? '#b894dc' : '#91c876';
    mctx.fillRect(bx + 1, by + 1, 2, 2);
  }
}

function draw(now) {
  const { s, ox, oy, A, dpr } = view;
  ctx.clearRect(0, 0, cv.width, cv.height);
  if (!st.P) return;
  updateCamera();
  const { camX, camY, bgScale } = view;
  const bw = A * 0.018;
  ctx.fillStyle = '#acbc8e';
  ctx.fillRect(ox - bw + 5, oy - bw + 7, A + bw * 2, A + bw * 2);
  ctx.fillStyle = '#49613c';
  ctx.fillRect(ox - bw, oy - bw, A + bw * 2, A + bw * 2);
  ctx.save();
  ctx.beginPath();
  ctx.rect(ox, oy, A, A);
  ctx.clip();
  if (view.bg) {
    const sw = viewSide() * bgScale;
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(view.bg, camX * bgScale, camY * bgScale, sw, sw, ox, oy, A, A);
  }
  const X = x => ox + (x - camX) * s, Y = y => oy + (y - camY) * s;
  for (const trap of st.traps.values()) drawTrap(X(trap.x), Y(trap.y), st.P.trapR * s, trap, now); // below players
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
    if (f & F_SLOW) { // slow indicator under the player
      ctx.save(); ctx.strokeStyle = '#a56520'; ctx.lineWidth = Math.max(2, r * .13);
      ctx.beginPath(); ctx.ellipse(x, y + r * .72, r, r * .32, 0, 0, Math.PI * 2); ctx.stroke(); ctx.restore();
    }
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
  drawBoundaryCue();
  ctx.restore();
  drawMinimap();
}

function drawBoundaryCue() {
  const me = st.players.get(st.me);
  if (!me || !(me.flags & F_ALIVE)) return;
  const { ox, oy, A } = view;
  const warnDist = 120;
  const depth = Math.max(10, A * 0.045);
  const edges = [
    [me.dx, ox, oy, depth, A, 1, 0],
    [st.side - me.dx, ox + A - depth, oy, depth, A, -1, 0],
    [me.dy, ox, oy, A, depth, 0, 1],
    [st.side - me.dy, ox, oy + A - depth, A, depth, 0, -1],
  ];
  for (const [dist, x, y, w, h, gx, gy] of edges) {
    if (dist >= warnDist) continue;
    const alpha = Math.max(0, Math.min(1, 1 - dist / warnDist)) * 0.42;
    const grad = gx
      ? ctx.createLinearGradient(gx > 0 ? x : x + w, y, gx > 0 ? x + w : x, y)
      : ctx.createLinearGradient(x, gy > 0 ? y : y + h, x, gy > 0 ? y + h : y);
    grad.addColorStop(0, `rgba(214, 96, 62, ${alpha.toFixed(3)})`);
    grad.addColorStop(1, 'rgba(214, 96, 62, 0)');
    ctx.fillStyle = grad;
    ctx.fillRect(x, y, w, h);
  }
}

function drawMinimap() {
  if ($('minimapPanel').hidden || !st.P) return;
  const ms = mm.width;
  if (ms <= 0) return;
  const scale = ms / st.side;
  mctx.imageSmoothingEnabled = false;
  mctx.fillStyle = '#e0eac2';
  mctx.fillRect(0, 0, ms, ms);
  // Subtle bush walls
  mctx.fillStyle = '#8fad73';
  for (const [cx, cy, hx, hy, rr] of st.walls) {
    const x = Math.round((cx - hx - rr) * scale);
    const y = Math.round((cy - hy - rr) * scale);
    const w = Math.max(1, Math.round((hx + rr) * 2 * scale));
    const h = Math.max(1, Math.round((hy + rr) * 2 * scale));
    mctx.fillRect(x, y, w, h);
  }
  // Current 500x500 viewport frame
  const vs = viewSide();
  mctx.strokeStyle = 'rgba(73, 97, 60, 0.45)';
  mctx.lineWidth = 1;
  mctx.strokeRect(
    Math.round(view.camX * scale) + 0.5,
    Math.round(view.camY * scale) + 0.5,
    Math.max(1, Math.round(vs * scale) - 1),
    Math.max(1, Math.round(vs * scale) - 1)
  );
  // Items: 1 pixel each (speed = yellow, freeze ammo = blue)
  for (const it of st.items.values()) {
    const ix = Math.min(ms - 1, Math.max(0, Math.round(it.x * scale)));
    const iy = Math.min(ms - 1, Math.max(0, Math.round(it.y * scale)));
    mctx.fillStyle = it.kind === ITEM_SPEED ? '#e6b822' : '#2b6cb0';
    mctx.fillRect(ix, iy, 1, 1);
  }
  // Mark both teams' traps on the minimap.
  for (const trap of st.traps.values()) {
    mctx.fillStyle = trap.ghost ? '#78549d' : '#a56520';
    mctx.fillRect(Math.round(trap.x * scale) - 1, Math.round(trap.y * scale) - 1, 3, 3);
  }
  // Players (including bots): 4x4 (16 pixels) with dark border and 2x2 (4 pixels) light center
  const order = [...st.players.entries()].sort((a, b) => (a[0] === st.me) - (b[0] === st.me));
  for (const [, p] of order) {
    if (!(p.flags & F_ALIVE)) continue;
    const ghost = p.flags & F_GHOST;
    const bx = Math.min(ms - 4, Math.max(0, Math.round(p.dx * scale) - 2));
    const by = Math.min(ms - 4, Math.max(0, Math.round(p.dy * scale) - 2));
    mctx.fillStyle = ghost ? '#4e365f' : '#344936';
    mctx.fillRect(bx, by, 4, 4);
    mctx.fillStyle = ghost ? '#b894dc' : '#91c876';
    mctx.fillRect(bx + 1, by + 1, 2, 2);
  }
}
// Draw a visible trap with a dashed outline while it is arming.
function drawTrap(x, y, r, trap, now) {
  const armed = now - trap.born >= st.P.trapArm * 1000;
  ctx.save();
  ctx.globalAlpha = armed ? 1 : .55;
  const color = trap.ghost ? '#78549d' : '#a56520';
  ctx.fillStyle = trap.ghost ? '#b894dc55' : '#efba5555';
  ctx.strokeStyle = color; ctx.lineWidth = Math.max(1.5, r * .08);
  ctx.setLineDash(armed ? [] : [r * .22, r * .16]);
  ctx.beginPath(); ctx.arc(x, y, r, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
  ctx.setLineDash([]);
  ctx.beginPath(); ctx.moveTo(x-r*.45,y-r*.45); ctx.lineTo(x+r*.45,y+r*.45);
  ctx.moveTo(x-r*.45,y+r*.45); ctx.lineTo(x+r*.45,y-r*.45); ctx.stroke();
  ctx.restore();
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
  if (flags & F_SLOW) status.push({ kind: 'slow', label: '減速中' }); // roster status
  if (flags & F_RED) status.push({ kind: 'red', label: '紅燈保護' });
  return status;
}

let lastRosterKey = '';
function updatePlayerPanels() {
  if (touch) return;
  const entries = [...st.players].map(([id,p]) => [id,st.names.get(id) || '玩家',p.flags]);
  const key = JSON.stringify([st.me, entries, [...st.offline]]);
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
      const status = playerStatus(flags);
      if (st.offline.has(id)) status.push({kind: 'offline', label: '離線'});
      for (const { kind,label } of status) {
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
  const trapState = trapStatus(me); // keep keyboard hint and touch button in sync
  $('trapStatus').textContent = trapState;
  $('trapBtn').textContent = trapState === '可使用' ? '陷阱' : trapState;
  $('trapBtn').disabled = trapState !== '可使用';
  const spectating = isSpectating();
  $('spectate').hidden = !spectating;
  cv.style.cursor = view.panPtr !== null ? 'grabbing' : (spectating ? 'grab' : '');
}

let lastFrame = performance.now();
function frame(now) {
  requestAnimationFrame(frame);
  const dt = Math.min(0.05, (now - lastFrame) / 1000);
  lastFrame = now;
  if (st.screen !== 'game' || !st.P) return;
  if (canAct()) updateSelf(dt, now);
  smooth(dt);
  draw(now);
  updateHud(now);
}

connect();
requestAnimationFrame(frame);
