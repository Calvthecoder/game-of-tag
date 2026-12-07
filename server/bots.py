"""Bot players, so the game can be tested without four people.

    python3 server/bots.py 3 --room 123456   # add 3 bots to your room, then press START yourself
    python3 server/bots.py 4                 # self-test: 4 bots create a room, play one round, print stats

Bots speak the same binary protocol as the browser client.
"""
import argparse
import asyncio
import math
import random
import struct
import time

from game import DT, push_out, scaled_walls
from protocol import (BULLET_BLACKHOLE, BULLET_BUBBLE, BULLET_FREEZE, BULLET_INK, BULLET_TORNADO,
                      C_CREATE, C_JOIN, C_PING, C_POS, C_RED, C_SHOOT, C_START,
                      F_ALIVE, F_BOOST, F_FROZEN, F_GHOST, F_RED, F_SLOW, F_STUN,
                      S_AMMO, S_BUBBLE, S_ERROR, S_ITEM, S_OVER, S_PONG, S_ROOM,
                      S_SETPOS, S_SNAP, S_START, open_ws, pack_name, ws_frame, ws_read)


class _BubbleObj:
    def __init__(self, x, y, r):
        self.x, self.y, self.r = x, y, r


class Bot:
    def __init__(self, name, host, port):
        self.name, self.host, self.port = name, host, port
        self.me = -1
        self.code = None
        self.members = 0
        self.playing = False
        self.players = {}     # id -> [flags, x, y]
        self.items = {}
        self.bubbles = {}
        self.bubble_r = 0.0
        self.ammo = 0
        self.ammo_counts = {BULLET_FREEZE: 0, BULLET_BUBBLE: 0}
        self.winner = None
        self.bytes_in = 0
        self.msgs_in = 0
        self.rtts = []
        self.ping_sent = {}
        self.closed = False
        self.joined = asyncio.Event()
        self.over = asyncio.Event()

    def send(self, payload):
        self.writer.write(ws_frame(payload, masked=True))

    def close(self):
        self.closed = True
        if hasattr(self, "writer"):
            self.writer.close()

    async def connect(self, room=None):
        self.reader, self.writer = await open_ws(self.host, self.port)
        if room is None:
            self.send(bytes([C_CREATE]) + pack_name(self.name))
        else:
            self.send(struct.pack("<BI", C_JOIN, room) + pack_name(self.name))
        asyncio.create_task(self.recv_loop())
        asyncio.create_task(self.act_loop())

    async def recv_loop(self):
        try:
            while True:
                _, d = await ws_read(self.reader)
                self.bytes_in += len(d) + 2
                self.msgs_in += 1
                self.handle(d)
        except (asyncio.IncompleteReadError, ConnectionError):
            self.closed = True
            self.over.set()

    def handle(self, d):
        op = d[0]
        if op == S_ROOM:
            self.code, self.me, self.host, _, self.mode, self.members = struct.unpack_from("<IBBBBB", d, 1)
            self.joined.set()
        elif op == S_ERROR:
            print(f"{self.name}: server error {d[1]}")
            self.over.set()
        elif op == S_START:
            secs, k = struct.unpack_from("<HB", d, 1)
            f = struct.unpack_from(f"<{k}f", d, 4)
            self.side, self.unit, self.r, self.boost_size = f[0], f[1], f[2], f[3]
            self.speeds = f[6:10]
            self.slow_factor = f[11] if k > 11 else 1.0  # S_START slow multiplier
            self.bubble_r = f[18] if k > 18 else 0.0
            self.walls = scaled_walls(self.side)
            off = 4 + 4 * k
            n = d[off]
            self.players = {}
            for i in range(n):
                pid, fl, x, y = struct.unpack_from("<BBHH", d, off + 1 + i * 6)
                self.players[pid] = [fl, x / 65535 * self.side, y / 65535 * self.side]
            self.items, self.bubbles, self.ammo, self.winner = {}, {}, 0, None
            self.ammo_counts = {BULLET_FREEZE: 0, BULLET_BUBBLE: 0}
            self.target = None
            self.playing = True
        elif op == S_SNAP:
            n = d[1]
            for i in range(n):
                pid, fl, x, y = struct.unpack_from("<BBHH", d, 2 + i * 6)
                p = self.players.setdefault(pid, [fl, 0.0, 0.0])
                p[0] = fl
                if pid != self.me:
                    p[1], p[2] = x / 65535 * self.side, y / 65535 * self.side
        elif op == S_SETPOS:
            x, y = struct.unpack_from("<HH", d, 1)
            me = self.players[self.me]
            me[1], me[2] = x / 65535 * self.side, y / 65535 * self.side
        elif op == S_ITEM:
            if d[1]:
                iid, kind, x, y = struct.unpack_from("<BBHH", d, 2)
                self.items[iid] = (x / 65535 * self.side, y / 65535 * self.side)
            else:
                self.items.pop(d[2], None)
        elif op == S_AMMO:
            self.ammo = d[1]
            if len(d) >= 7:
                ghost = bool(self.players.get(self.me, [0])[0] & F_GHOST)
                special_key = BULLET_BLACKHOLE if ghost else BULLET_TORNADO
                self.ammo_counts = {
                    BULLET_FREEZE: d[3], BULLET_BUBBLE: d[4],
                    BULLET_INK: d[5], special_key: d[6],
                }
            else:
                self.ammo_counts = {BULLET_FREEZE: d[1], BULLET_BUBBLE: 0, BULLET_INK: 0}
        elif op == S_BUBBLE:
            if d[1]:
                bid, x, y = struct.unpack_from("<BHH", d, 2)
                self.bubbles[bid] = _BubbleObj(x / 65535 * self.side, y / 65535 * self.side, self.bubble_r)
            else:
                self.bubbles.pop(d[2], None)
        elif op == S_PONG:
            seq = struct.unpack_from("<H", d, 1)[0]
            if seq in self.ping_sent:
                self.rtts.append((time.perf_counter() - self.ping_sent.pop(seq)) * 1000)
        elif op == S_OVER:
            self.winner = d[1]
            self.playing = False
            self.over.set()

    def nearest(self, x, y, pred):
        best, bd = None, 1e18
        for pid, (fl, px, py) in self.players.items():
            if pid != self.me and pred(fl):
                dd = (px - x) ** 2 + (py - y) ** 2
                if dd < bd:
                    best, bd = (px, py), dd
        return best, math.sqrt(bd)

    async def act_loop(self):
        seq = 0
        last_ping = 0.0
        while not self.closed:
            await asyncio.sleep(DT)
            now = time.perf_counter()
            if now - last_ping > 1.0:
                seq = (seq + 1) & 0xFFFF
                self.ping_sent[seq] = now
                self.send(struct.pack("<BH", C_PING, seq))
                last_ping = now
            if not self.playing or self.me not in self.players:
                continue
            fl, x, y = self.players[self.me]
            if not fl & F_ALIVE or fl & (F_RED | F_FROZEN | F_STUN):
                continue
            ghost = bool(fl & F_GHOST)
            enemy = (lambda f: f & F_ALIVE and not f & F_GHOST and not f & F_RED) if ghost else \
                    (lambda f: f & F_ALIVE and f & F_GHOST)
            foe, dist = self.nearest(x, y, enemy)
            if ghost:
                goal = foe
            else:
                friend, fd = self.nearest(x, y, lambda f: f & F_ALIVE and f & F_RED and not f & F_GHOST)
                if foe and dist < 70 and random.random() < 0.05:
                    self.send(bytes([C_RED]))
                    continue
                if foe and dist < 220:
                    goal = (2 * x - foe[0], 2 * y - foe[1])   # run away
                elif friend:
                    goal = friend                             # go rescue
                elif self.items:
                    goal = min(self.items.values(), key=lambda p: (p[0] - x) ** 2 + (p[1] - y) ** 2)
                else:
                    if self.target is None or random.random() < 0.01:
                        self.target = (random.uniform(0, self.side), random.uniform(0, self.side))
                    goal = self.target
            if self.ammo and foe and dist < 350:
                if self.ammo_counts.get(BULLET_FREEZE, 0) > 0:
                    self.send(bytes([C_SHOOT, BULLET_FREEZE]))
                elif self.ammo_counts.get(BULLET_INK, 0) > 0:
                    self.send(bytes([C_SHOOT, BULLET_INK]))
                elif ghost and self.ammo_counts.get(BULLET_BLACKHOLE, 0) > 0 and dist < 120:
                    self.send(bytes([C_SHOOT, BULLET_BLACKHOLE]))
                elif not ghost and self.ammo_counts.get(BULLET_TORNADO, 0) > 0:
                    self.send(bytes([C_SHOOT, BULLET_TORNADO]))
                elif self.ammo_counts.get(BULLET_BUBBLE, 0) > 0:
                    self.send(bytes([C_SHOOT, BULLET_BUBBLE]))
            if goal is None:
                continue
            dx, dy = goal[0] - x, goal[1] - y
            d = math.hypot(dx, dy)
            if d < 1:
                continue
            boost = bool(fl & F_BOOST)
            v = self.speeds[(2 if boost else 0) + (1 if ghost else 0)] * self.unit * DT
            if not boost and fl & F_SLOW:  # match the server-validated slow speed
                v *= self.slow_factor
            a = math.atan2(dy, dx) + random.uniform(-0.4, 0.4)
            r = self.r * (self.boost_size if boost else 1)
            active_bubbles = () if boost else tuple(self.bubbles.values())
            nx, ny = push_out(x + math.cos(a) * v, y + math.sin(a) * v, r, self.walls, self.side, active_bubbles)
            self.players[self.me][1:] = [nx, ny]
            self.send(struct.pack("<BHH", C_POS, round(nx / self.side * 65535), round(ny / self.side * 65535)))


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("count", type=int, nargs="?", default=4)
    ap.add_argument("--room", type=int, help="join this room instead of creating one")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()

    bots = [Bot(f"Bot_{i + 1}", args.host, args.port) for i in range(args.count)]
    if args.room:
        for b in bots:
            await b.connect(args.room)
        print(f"{len(bots)} bots joined room {args.room}. Ctrl+C to remove them.")
        await asyncio.Event().wait()

    await bots[0].connect()
    await bots[0].joined.wait()
    print(f"room {bots[0].code} created")
    for b in bots[1:]:
        await b.connect(bots[0].code)
        await b.joined.wait()
    while bots[0].members < len(bots):
        await asyncio.sleep(0.05)
    bots[0].send(bytes([C_START]))
    t0 = time.perf_counter()
    await asyncio.gather(*(b.over.wait() for b in bots))
    secs = time.perf_counter() - t0
    winner = {1: "GHOSTS", 0: "HUMANS"}.get(bots[0].winner, "?")
    rtts = [r for b in bots for r in b.rtts]
    print(f"{winner} win after {secs:.1f}s")
    for b in bots:
        fl = b.players.get(b.me, [0])[0]
        role = "ghost" if fl & F_GHOST else ("human alive" if fl & F_ALIVE else "human caught")
        print(f"  {b.name:7} {role:13} received {b.bytes_in / secs:7.0f} B/s in {b.msgs_in / secs:5.1f} msg/s")
    if rtts:
        print(f"round trip: avg {sum(rtts) / len(rtts):.2f} ms, max {max(rtts):.2f} ms ({len(rtts)} pings)")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
