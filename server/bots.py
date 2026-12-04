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
from collections import deque

from game import DIFFICULTY_DEFAULT, DT, ITEM_AMMO, ITEM_SPEED, MAP_DEFAULT, push_out, scaled_walls
from navigation import arena_navigation
from protocol import (C_CREATE, C_JOIN, C_PING, C_POS, C_RED, C_SHOOT, C_START, C_TRAP, F_ALIVE, F_BOOST,
                      F_FROZEN, F_GHOST, F_RED, F_SLOW, S_AMMO, S_ERROR, S_ITEM, S_OVER, S_PONG, S_ROOM,
                      S_SETPOS, S_SNAP, S_START, S_TRAP_READY, open_ws, pack_name, ws_frame, ws_read)

# Bot behaviour per lobby difficulty (0 easy, 1 normal, 2 hard). Level 1 is the original behaviour.
#   think     seconds between route re-plans (lower = reacts faster to a moving target)
#   evade     human bots start running when a witch is closer than this
#   red       chance per tick to enter red light when a witch is within `red_range`
#   shoot     freeze-bullet range; shoot_p = chance per tick to fire while in range
#   chase     how much a bot values catching / rescuing, relative to picking up items
#   item      how much a bot values items, relative to chasing
#   pace      fraction of its allowed speed a bot actually walks at
#   trap      chance per tick to drop a slow trap when it is useful (0 = never)
BOT_LEVELS = (
    dict(think=0.50, evade=150, red=0.02, red_range=70, shoot=220, shoot_p=0.15, chase=0.7, item=0.6, pace=0.85, trap=0.0),
    dict(think=0.24, evade=220, red=0.05, red_range=70, shoot=350, shoot_p=1.0, chase=1.0, item=1.0, pace=1.0, trap=0.0),
    dict(think=0.11, evade=290, red=0.12, red_range=95, shoot=470, shoot_p=1.0, chase=1.35, item=1.3, pace=1.0, trap=0.2),
)


class Bot:
    def __init__(self, name, host, port):
        self.name, self.host, self.port = name, host, port
        self.me = -1
        self.code = None
        self.members = 0
        self.playing = False
        self.players = {}     # id -> [flags, x, y]
        self.items = {}       # id -> (kind, x, y)
        self.ammo = 0
        self.winner = None
        self.bytes_in = 0
        self.msgs_in = 0
        self.rtts = []
        self.ping_sent = {}
        self.closed = False
        self.joined = asyncio.Event()
        self.over = asyncio.Event()
        self.route = deque()
        self.route_due = 0.0
        self.difficulty = DIFFICULTY_DEFAULT   # replaced by this round's setting in S_START
        self.cfg = BOT_LEVELS[self.difficulty]
        self.map_level = MAP_DEFAULT
        self.trap_ready = [True, True]         # team 0 = humans, 1 = ghosts
        self.trap_due = 0.0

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
            self.code, self.me, self.host, _, self.members = struct.unpack_from("<IBBBB", d, 1)
            present = set()
            offset = 9
            for _ in range(self.members):
                present.add(d[offset])
                offset += 2 + d[offset + 1]
            for pid in self.players.keys() - present:
                del self.players[pid]
                self.route_due = 0.0
            self.joined.set()
        elif op == S_ERROR:
            print(f"{self.name}: server error {d[1]}")
            self.over.set()
        elif op == S_START:
            secs, k = struct.unpack_from("<HB", d, 1)
            f = struct.unpack_from(f"<{k}f", d, 4)
            self.side, self.unit, self.r, self.boost_size = f[0], f[1], f[2], f[3]
            self.item_r = f[4]
            self.speeds = f[6:10]
            self.slow_factor = f[11] if k > 11 else 1.0  # S_START slow multiplier
            self.map_level = int(f[16]) if k > 16 else MAP_DEFAULT        # settings travel at indices 16-18
            self.difficulty = int(f[17]) if k > 17 else DIFFICULTY_DEFAULT
            self.cfg = BOT_LEVELS[self.difficulty if self.difficulty in (0, 1, 2) else DIFFICULTY_DEFAULT]
            self.walls = tuple(scaled_walls(self.side, self.map_level))
            self.trap_ready = [True, True]
            self.trap_due = 0.0
            off = 4 + 4 * k
            n = d[off]
            self.players = {}
            for i in range(n):
                pid, fl, x, y = struct.unpack_from("<BBHH", d, off + 1 + i * 6)
                self.players[pid] = [fl, x / 65535 * self.side, y / 65535 * self.side]
            self.items, self.ammo, self.winner = {}, 0, None
            self.target = None
            self.normal_nav = arena_navigation(self.side, self.walls, self.r)
            self.boosted_nav = arena_navigation(self.side, self.walls, self.r * self.boost_size)
            self.nav = None
            self.evading = False
            self.route.clear()
            self.route_due = 0.0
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
            me = self.players.get(self.me)
            if me is not None:
                me[1], me[2] = x / 65535 * self.side, y / 65535 * self.side
                self.route_due = 0.0
        elif op == S_ITEM:
            if d[1]:
                iid, kind, x, y = struct.unpack_from("<BBHH", d, 2)
                self.items[iid] = (kind, x / 65535 * self.side, y / 65535 * self.side)
            else:
                self.items.pop(d[2], None)
            self.route_due = 0.0
        elif op == S_AMMO:
            self.ammo = d[1]
        elif op == S_TRAP_READY:
            self.trap_ready[d[1] & 1] = bool(d[2])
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

    def escape_waypoint(self, position, foe):
        x, y = position
        radius = self.nav.radius
        heading = math.atan2(y - foe[1], x - foe[0])
        options = {}
        angles = [base + i * math.pi / 4 for base in (heading, 0) for i in range(8)]
        for angle in angles:
            for distance in (145, 75, 35, 15):
                aim = (x + distance * math.cos(angle), y + distance * math.sin(angle))
                aim = tuple(min(max(v, radius), self.side - radius) for v in aim)
                dx, dy = aim[0] - x, aim[1] - y
                length_squared = dx * dx + dy * dy
                if length_squared <= 16 or not self.nav.clear(position, aim):
                    continue
                # Prefer keeping distance for the entire move, not just its end.
                fx, fy = foe[0] - x, foe[1] - y
                closest = max(0, min(1, (fx * dx + fy * dy) / length_squared))
                separation = (fx - closest * dx) ** 2 + (fy - closest * dy) ** 2
                options[aim] = (separation, math.dist(aim, foe))
                break
        return max(options, key=options.get, default=None)

    def plan(self, position, ghost, foe, evading):
        nav = self.nav
        if not nav.clear(position, position):
            return [push_out(*position, nav.radius, self.walls, self.side)]
        if evading:
            way = self.escape_waypoint(position, foe)
            return [way] if way is not None else []

        # Compare the walking distance to each goal with its value in world units.
        goals = []
        for pid, (flags, x, y) in self.players.items():
            if pid == self.me or not flags & F_ALIVE or flags & F_GHOST or bool(flags & F_RED) == ghost:
                continue
            other_r = self.r * self.boost_size if flags & F_BOOST else self.r
            goals.append(((x, y), nav.radius + other_r, (175 if ghost else 230) * self.cfg["chase"]))

        flags = self.players[self.me][0]
        speed_value = 155
        if flags & F_BOOST:
            speed_value = 45
        elif flags & F_SLOW:
            speed_value = 220
        ammo_value = 180 / (1 + self.ammo)
        speed_value *= self.cfg["item"]
        ammo_value *= self.cfg["item"]
        item_reach = nav.radius + self.item_r
        for kind, x, y in self.items.values():
            if kind == ITEM_SPEED:
                goals.append(((x, y), item_reach, speed_value))
            elif kind == ITEM_AMMO:
                goals.append(((x, y), item_reach, ammo_value))

        # Only search paths that can beat the best route even in a straight line.
        candidates = sorted((max(0, math.dist(position, goal) - reach) - value, goal, reach, value)
                            for goal, reach, value in goals)
        best_score, best_route = math.inf, None
        for lower_bound, goal, reach, value in candidates:
            if lower_bound >= best_score:
                break
            route = nav.route(position, goal)
            if not route or math.dist(route[-1], goal) >= reach:
                continue
            distance = math.dist(position, route[0])
            distance += sum(math.dist(a, b) for a, b in zip(route, route[1:]))
            score = distance - value
            if score < best_score:
                best_score, best_route = score, route
        if best_route:
            return best_route

        # Wander between navigable positions once there is no chase, rescue or item.
        if self.target is not None and math.dist(position, self.target) > 8:
            route = nav.route(position, self.target)
            if route:
                return route
        for goal in random.sample(nav.waypoints, min(3, len(nav.waypoints))):
            if math.dist(position, goal) < 24:
                continue
            route = nav.route(position, goal)
            if route:
                self.target = goal
                return route
        self.target = None
        return []

    def wants_trap(self, ghost, position, foe, dist, now):
        """Hard bots only. Humans drop a trap behind them while a witch chases; witches drop one
        next to a human in red light, since rescuers have to walk up to it."""
        if now < self.trap_due or not self.trap_ready[int(ghost)] or random.random() >= self.cfg["trap"]:
            return False
        if not ghost:
            return foe is not None and 80 < dist < 200
        for pid, (flags, x, y) in self.players.items():
            if (pid != self.me and flags & F_ALIVE and flags & F_RED and not flags & F_GHOST
                    and math.dist(position, (x, y)) < 130):
                return True
        return False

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
            if not fl & F_ALIVE or fl & (F_RED | F_FROZEN):
                continue
            ghost = bool(fl & F_GHOST)
            enemy = (lambda f: f & F_ALIVE and not f & F_GHOST and not f & F_RED) if ghost else \
                    (lambda f: f & F_ALIVE and f & F_GHOST)
            foe, dist = self.nearest(x, y, enemy)
            boost = bool(fl & F_BOOST)
            position = (x, y)
            # Follow the server's base collision radius until a bot that
            # just boosted has room for its larger body.
            nav = self.boosted_nav if boost and self.boosted_nav.clear(position, position) else self.normal_nav
            if self.nav is not nav:
                self.nav = nav
                self.route_due = 0.0
            cfg = self.cfg
            evading = not ghost and foe is not None and dist < cfg["evade"]
            if (evading and dist < cfg["red_range"] and random.random() < cfg["red"] and self.nav.clear(position, foe)
                    and any(pid != self.me and flags & F_ALIVE and not flags & (F_GHOST | F_RED)
                            for pid, (flags, _, _) in self.players.items())):
                self.send(bytes([C_RED]))
                continue
            if (self.ammo and foe and dist < cfg["shoot"] and self.nav.clear(position, foe)
                    and (cfg["shoot_p"] >= 1.0 or random.random() < cfg["shoot_p"])):
                self.send(bytes([C_SHOOT]))
            if cfg["trap"] and self.wants_trap(ghost, position, foe, dist, now):
                self.send(bytes([C_TRAP]))
                self.trap_ready[int(ghost)] = False   # the server's S_TRAP_READY will confirm
                self.trap_due = now + 1.0
            if now >= self.route_due or evading != self.evading:
                self.route = deque(self.plan(position, ghost, foe, evading))
                self.route_due = now + cfg["think"] + 0.013 * (self.me % 5)
                self.evading = evading
            while self.route and math.dist(position, self.route[0]) < 0.5:
                self.route.popleft()
            if not self.route:
                continue
            way_x, way_y = self.route[0]
            dx, dy = way_x - x, way_y - y
            d = math.hypot(dx, dy)
            v = self.speeds[(2 if boost else 0) + (1 if ghost else 0)] * self.unit * DT
            if not boost and fl & F_SLOW:  # match the server-validated slow speed
                v *= self.slow_factor
            v *= cfg["pace"]
            fraction = min(v / d, 1.0)
            nx, ny = push_out(x + dx * fraction, y + dy * fraction, nav.radius, self.walls, self.side)
            if math.hypot(nx - x, ny - y) < 0.03:
                self.route.clear()
                continue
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
