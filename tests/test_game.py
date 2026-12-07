"""End-to-end tests: the real server on a local port, real WebSocket clients speaking the binary protocol.

    python3 tests/test_game.py

Clients move the way the browser does (60 fps, local collision, position packets). The tests reach into
the server's Game object only to stage a situation (put a ghost next to someone, drop an item, stop
random item spawns); every rule itself is exercised through the network.
"""
import asyncio
import math
import os
import random
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))

import game  # noqa: E402
import server  # noqa: E402
from game import (BLACKHOLE_LIFE, BLACKHOLE_MAX_ACTIVE, BLACKHOLE_R, BUBBLE_LIFE, BUBBLE_MAX_ACTIVE,  # noqa: E402
                  ITEM_AMMO, ITEM_BLACKHOLE, ITEM_BUBBLE, ITEM_INK, ITEM_SPEED, ITEM_TORNADO,
                  PLAYER_R, TORNADO_LIFE, WALLS_REL,
                  arena_side, balance, ghost_count, hits_wall, push_out, scaled_walls, Game)
from protocol import (BULLET_BLACKHOLE, BULLET_BUBBLE, BULLET_FREEZE, BULLET_INK, BULLET_TORNADO,  # noqa: E402
                      C_ADD_BOT, C_REMOVE_BOT, C_CREATE, C_JOIN, C_POS, C_RED,
                      C_SET_MODE, C_SHOOT, C_START, C_TRAP, E_IN_GAME, E_NEED_PLAYERS, E_NO_ROOM, E_NOT_HOST,
                      F_ALIVE, F_BOOST, F_FROZEN, F_GHOST, F_INK, F_RED, F_SLOW, F_STUN,
                      MODE_EASY, MODE_HARD, MODE_NORMAL,
                      S_AMMO, S_BLACKHOLE, S_BUBBLE, S_ERROR, S_ITEM, S_OVER, S_ROOM, S_SETPOS, S_SNAP,
                      S_START, S_TORNADO, S_TRAP, S_TRAP_READY, open_ws, pack_name, ws_frame, ws_read)


class _BubbleObj:
    def __init__(self, x, y, r):
        self.x, self.y, self.r = x, y, r

class Client:
    """Headless player. Tracks what a browser would know."""

    def __init__(self, name):
        self.name = name
        self.me = self.code = self.host = None
        self.members = 0
        self.mode = MODE_EASY
        self.playing_flag = 0
        self.flags = {}
        self.seen = {}           # pid -> OR of every flag value ever seen (catches short freezes)
        self.errors = []
        self.setpos = 0
        self.ammo = 0
        self.ammo_counts = {}
        self.items = {}
        self.bubbles = {}
        self.blackholes = {}
        self.tornados = {}
        self.bubble_r = 0.0
        self.winner = None
        self.starts = 0
        self.pos = None
        self.closed = False

    async def connect(self, port):
        self.reader, self.writer = await open_ws("127.0.0.1", port)
        self.task = asyncio.create_task(self._read())

    async def _read(self):
        try:
            while True:
                _, d = await ws_read(self.reader)
                self._handle(d)
        except (asyncio.IncompleteReadError, ConnectionError):
            self.closed = True

    def _set_flags(self, pid, fl):
        self.flags[pid] = fl
        self.seen[pid] = self.seen.get(pid, 0) | fl

    def _handle(self, d):
        op = d[0]
        if op == S_ROOM:
            self.code, self.me, self.host, self.playing_flag, self.mode, self.members = struct.unpack_from("<IBBBBB", d, 1)
        elif op == S_ERROR:
            self.errors.append(d[1])
        elif op == S_START:
            k = d[3]
            f = struct.unpack_from(f"<{k}f", d, 4)
            self.side, self.unit, self.r, self.boost_size = f[:4]
            self.speeds = f[6:10]
            self.slow_factor = f[11] if k > 11 else 1.0  # S_START slow multiplier
            self.bubble_r = f[18] if k > 18 else 0.0
            self.traps, self.trap_ready = {}, [True, True]  # per-round trap state
            self.walls = scaled_walls(self.side)
            off = 4 + 4 * k
            self.flags, self.seen, self.items, self.bubbles, self.blackholes, self.tornados, self.ammo, self.winner = {}, {}, {}, {}, {}, {}, 0, None
            self.ammo_counts = {}
            for i in range(d[off]):
                pid, fl, x, y = struct.unpack_from("<BBHH", d, off + 1 + i * 6)
                self._set_flags(pid, fl)
                if pid == self.me:
                    self.pos = [x / 65535 * self.side, y / 65535 * self.side]
            self.starts += 1
        elif op == S_SNAP:
            for i in range(d[1]):
                pid, fl, _, _ = struct.unpack_from("<BBHH", d, 2 + i * 6)
                self._set_flags(pid, fl)
        elif op == S_SETPOS:
            x, y = struct.unpack_from("<HH", d, 1)
            self.pos = [x / 65535 * self.side, y / 65535 * self.side]
            self.setpos += 1
        elif op == S_AMMO:
            self.ammo = d[1]
            if len(d) >= 7:
                special_key = BULLET_BLACKHOLE if self.ghost else BULLET_TORNADO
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
        elif op == S_BLACKHOLE:
            if d[1]:
                bid, x, y = struct.unpack_from("<BHH", d, 2)
                self.blackholes[bid] = (x / 65535 * self.side, y / 65535 * self.side)
            else:
                self.blackholes.pop(d[2], None)
        elif op == S_TORNADO:
            self.tornados = {}
            for i in range(d[1]):
                tid, x, y = struct.unpack_from("<BHH", d, 2 + i * 5)
                self.tornados[tid] = (x / 65535 * self.side, y / 65535 * self.side)
        elif op == S_ITEM:
            if d[1]:
                self.items[d[2]] = d[3]
            else:
                self.items.pop(d[2], None)
        elif op == S_TRAP:  # mirror the browser trap event decoder
            if d[1]:
                team, x, y = struct.unpack_from("<BHH", d, 2)
                self.traps[team] = (x / 65535 * self.side, y / 65535 * self.side)
            else:
                self.traps.pop(d[2], None)
        elif op == S_TRAP_READY:  # team readiness broadcast
            self.trap_ready[d[1]] = bool(d[2])

        elif op == S_OVER:
            self.winner = d[1]

    def send(self, payload):
        self.writer.write(ws_frame(payload, masked=True))

    @property
    def my_flags(self):
        return self.flags.get(self.me, 0)

    @property
    def ghost(self):
        return bool(self.my_flags & F_GHOST)

    def speed(self):
        fl = self.my_flags
        v = self.speeds[(2 if fl & F_BOOST else 0) + (1 if fl & F_GHOST else 0)] * self.unit
        return v * self.slow_factor if fl & F_SLOW and not fl & F_BOOST else v  # boost has priority

    async def walk(self, tx, ty, max_seconds=5.0, jitter=True, stop_at=None):
        """Move toward (tx, ty) exactly like client/game.js: real frame times, local collision, 5-byte POS."""
        loop = asyncio.get_running_loop()
        last = start = loop.time()
        while loop.time() - start < max_seconds:
            await asyncio.sleep(random.uniform(0.008, 0.022) if jitter else 1 / 60)
            now = loop.time()
            dt = min(0.05, now - last)
            last = now
            if stop_at and stop_at():
                return True
            fl = self.my_flags
            if not fl & F_ALIVE or fl & (F_RED | F_FROZEN):
                continue
            x, y = self.pos
            dx, dy = tx - x, ty - y
            d = math.hypot(dx, dy)
            if d < 2:
                return True
            dist = min(d, self.speed() * dt)
            r = self.r * (self.boost_size if fl & F_BOOST else 1)
            steps = math.ceil(dist / self.r) or 1
            active_bubbles = () if fl & F_BOOST else tuple(self.bubbles.values())
            for _ in range(steps):
                x, y = push_out(x + dx / d * dist / steps, y + dy / d * dist / steps, r, self.walls, self.side, active_bubbles)
            self.pos = [x, y]
            self.send(struct.pack("<BHH", C_POS, round(x / self.side * 65535), round(y / self.side * 65535)))
        return False

    def close(self):
        self.writer.close()


async def until(cond, timeout=3.0, what="condition"):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while not cond():
        if loop.time() > end:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(0.005)


class ServerTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        server.rooms.clear()
        game.GAME_SECONDS = 180
        self.srv = await asyncio.start_server(server.handle, "127.0.0.1", 0)
        self.port = self.srv.sockets[0].getsockname()[1]
        server.PORT = self.port
        self.clients = []

    async def asyncTearDown(self):
        for c in self.clients:
            c.close()
        for room in list(server.rooms.values()):
            if room.task:
                room.task.cancel()
        self.srv.close()
        await self.srv.wait_closed()

    async def client(self, name):
        c = Client(name)
        await c.connect(self.port)
        self.clients.append(c)
        return c

    async def lobby(self, n):
        host = await self.client("host")
        host.send(bytes([C_CREATE]) + pack_name(host.name))
        await until(lambda: host.code, what="room created")
        cs = [host]
        for i in range(1, n):
            c = await self.client(f"p{i}")
            c.send(struct.pack("<BI", C_JOIN, host.code) + pack_name(c.name))
            cs.append(c)
        await until(lambda: all(c.members == n for c in cs), what="everyone in lobby")
        return cs, server.rooms[host.code]

    async def started(self, n=4, mode=MODE_EASY):
        cs, room = await self.lobby(n)
        if mode != MODE_EASY:
            cs[0].send(bytes([C_SET_MODE, mode]))
            await until(lambda: all(c.mode == mode for c in cs), what="mode sync")
        cs[0].send(bytes([C_START]))
        await until(lambda: all(c.starts == 1 for c in cs), what="game start")
        g = room.game
        g.next_speed = g.next_ammo = g.next_bubble = 1e9     # no random items unless a test drops one
        ghosts = [c for c in cs if c.ghost]
        humans = [c for c in cs if not c.ghost]
        return cs, room, g, ghosts, humans

    def place(self, g, c, fx, fy):
        """Teleport a player (test staging only) and tell its client, like a SETPOS would."""
        p = g.players[c.me]
        p.x, p.y = fx * g.side, fy * g.side
        c.pos = [p.x, p.y]
    async def test_trap_network_sync(self):
        """Verify spawn, cooldown, slow and removal over real WebSocket connections."""
        cs, room, g, ghosts, humans = await self.started()
        h, teammate, ghost = humans[0], humans[1], ghosts[0]
        self.place(g, h, .5, .5)
        self.place(g, teammate, .5, .4)
        self.place(g, ghost, .5, .65)
        h.send(bytes([C_TRAP, 255]))
        await asyncio.sleep(.05)
        self.assertFalse(g.traps)
        h.send(bytes([C_TRAP]))
        await until(lambda: all(0 in c.traps and not c.trap_ready[0] for c in cs), what="trap broadcast")
        self.assertAlmostEqual(cs[0].traps[0][0], g.side / 2, delta=.02)
        teammate.send(bytes([C_TRAP]))
        self.place(g, h, .1, .1)
        self.place(g, teammate, .5, .5)
        await asyncio.sleep(game.TRAP_ARM_TIME + .1)
        self.assertIn(False, g.traps)
        self.assertFalse(g.slowed(g.players[teammate.me]))
        self.place(g, teammate, .1, .2)
        self.place(g, ghost, .5, .55)
        await until(lambda: all(0 not in c.traps and c.flags[ghost.me] & F_SLOW for c in cs), what="slow and removal broadcast")
        self.assertAlmostEqual(ghost.speed(), game.UNIT_SPEED * game.SLOW_FACTOR)
        await until(lambda: all(not c.flags[ghost.me] & F_SLOW for c in cs), what="slow expires")
        self.assertFalse(ghost.trap_ready[0])
        g.trap_cd_until[False] = g.t + game.DT
        await until(lambda: all(c.trap_ready[0] for c in cs), what="team cooldown broadcast")

    # ---- lobby ------------------------------------------------------------------------------

    async def test_lobby_flow_and_errors(self):
        stranger = await self.client("x")
        stranger.send(struct.pack("<BI", C_JOIN, 999999) + pack_name("x"))
        await until(lambda: stranger.errors == [E_NO_ROOM], what="no-room error")

        cs, room = await self.lobby(3)
        self.assertTrue(100000 <= cs[0].code <= 999999)
        self.assertEqual({c.me for c in cs}, {0, 1, 2})
        cs[1].send(bytes([C_START]))
        await until(lambda: cs[1].errors == [E_NOT_HOST], what="not-host error")
        cs[0].send(bytes([C_START]))
        await until(lambda: cs[0].errors == [E_NEED_PLAYERS], what="need-4 error")

        stranger.send(struct.pack("<BI", C_JOIN, cs[0].code) + pack_name("x"))
        await until(lambda: cs[0].members == 4, what="4th player")
        cs[0].send(bytes([C_START]))
        await until(lambda: all(c.starts == 1 for c in cs + [stranger]), what="start")
        self.assertEqual(sum(1 for c in cs + [stranger] if c.ghost), 1)

        late = await self.client("late")
        late.send(struct.pack("<BI", C_JOIN, cs[0].code) + pack_name("late"))
        await until(lambda: late.errors == [E_IN_GAME], what="in-progress error")

    async def test_duplicate_names_get_numbered(self):
        cs, room = await self.lobby(3)
        twin = await self.client("host")
        twin.send(struct.pack("<BI", C_JOIN, cs[0].code) + pack_name("host"))
        await until(lambda: cs[0].members == 4, what="twin joined")
        self.assertIn("host_2", [n for n, _ in room.members.values()])

    async def test_host_adds_bots_and_plays_with_them(self):
        cs, room = await self.lobby(1)
        host = cs[0]
        for _ in range(3):
            host.send(bytes([C_ADD_BOT]))
        await until(lambda: host.members == 4, what="3 bots in lobby")
        self.assertEqual(sorted(n for n, _ in room.members.values() if n != "host"), ["Bot_1", "Bot_2", "Bot_3"])
        self.assertEqual(room.host, host.me)
        host.send(bytes([C_REMOVE_BOT]))
        await until(lambda: host.members == 3, what="bot removed")
        host.send(bytes([C_ADD_BOT]))
        await until(lambda: host.members == 4, what="bot re-added")
        host.send(bytes([C_START]))
        await until(lambda: host.starts == 1, what="start with bots")
        g = room.game
        bot_ids = room.bot_pids()
        start = {pid: (g.players[pid].x, g.players[pid].y) for pid in bot_ids}
        await asyncio.sleep(1.0)
        moved = [pid for pid in bot_ids if g.players[pid].alive and
                 math.hypot(g.players[pid].x - start[pid][0], g.players[pid].y - start[pid][1]) > 30]
        self.assertTrue(moved, "bots should be moving around")

    async def test_only_host_adds_bots_and_bots_leave_with_people(self):
        cs, room = await self.lobby(2)
        cs[1].send(bytes([C_ADD_BOT]))
        await until(lambda: cs[1].errors == [E_NOT_HOST], what="not-host error")
        cs[0].send(bytes([C_ADD_BOT]))
        cs[0].send(bytes([C_ADD_BOT]))
        await until(lambda: cs[1].members == 4, what="bots joined")
        cs[0].close()
        await until(lambda: cs[1].members == 3 and cs[1].host == cs[1].me, what="human becomes host, not a bot")
        cs[1].close()
        await until(lambda: room.code not in server.rooms, what="room closed once only bots remained")

    async def test_host_leaves_lobby(self):
        cs, room = await self.lobby(3)
        cs[0].close()
        await until(lambda: cs[1].members == 2, what="host gone")
        self.assertEqual(cs[1].host, cs[1].me)   # next player becomes host

    # ---- movement ---------------------------------------------------------------------------

    async def test_normal_movement_is_never_corrected(self):
        cs, room, g, ghosts, humans = await self.started()
        g.players[ghosts[0].me].frozen_until = 1e9
        h = humans[0]
        self.place(g, h, 0.30, 0.10)
        # into the top bar and slide along it, then around the arena edge and back
        for tx, ty in [(0.70, 0.22), (0.95, 0.05), (0.95, 0.95), (0.40, 0.55)]:
            await h.walk(tx * g.side, ty * g.side, max_seconds=2.5)
        await asyncio.sleep(0.1)
        self.assertEqual(h.setpos, 0)
        sp = g.players[h.me]
        self.assertLess(math.hypot(sp.x - h.pos[0], sp.y - h.pos[1]), 1.0)

    async def test_speed_hack_is_clamped(self):
        cs, room, g, ghosts, humans = await self.started()
        h = humans[0]
        await asyncio.sleep(0.3)
        start = g.players[h.me].x
        h.send(struct.pack("<BHH", C_POS, 65000, round(g.players[h.me].y / g.side * 65535)))
        await until(lambda: h.setpos >= 1, what="correction")
        moved = abs(g.players[h.me].x - start)
        self.assertLessEqual(moved, g.speed(g.players[h.me]) * 0.5 + 1)

    async def test_boost_speed_and_size_without_corrections(self):
        cs, room, g, ghosts, humans = await self.started()
        g.players[ghosts[0].me].frozen_until = 1e9
        h = humans[0]
        self.place(g, h, 0.08, 0.08)
        g.items[200] = (ITEM_SPEED, h.pos[0], h.pos[1])
        await until(lambda: h.my_flags & F_BOOST, what="boost flag")
        self.assertEqual(h.items, {})
        boost_time = g.bal["human_boost_time"]
        self.assertAlmostEqual(g.radius(g.players[h.me]), PLAYER_R * 1.3)
        # keep running back and forth across the moment the boost ends
        loop = asyncio.get_running_loop()
        end = loop.time() + boost_time + 0.6
        while loop.time() < end:
            tx = 0.92 if h.pos[0] < g.side / 2 else 0.08
            await h.walk(tx * g.side, 0.08 * g.side, max_seconds=end - loop.time())
        self.assertFalse(h.my_flags & F_BOOST)
        self.assertEqual(h.setpos, 0)

    # ---- red light, catching, rescue --------------------------------------------------------

    async def test_red_light_protects_and_rescue_frees(self):
        cs, room, g, ghosts, humans = await self.started()
        ghost, (a, b, c) = ghosts[0], humans
        gp = g.players[ghost.me]
        gp.frozen_until = 1e9
        self.place(g, a, 0.35, 0.40)
        self.place(g, b, 0.65, 0.40)
        self.place(g, c, 0.92, 0.92)
        self.place(g, ghost, 0.08, 0.92)
        await asyncio.sleep(0.05)

        a.send(bytes([C_RED]))
        await until(lambda: all(x.flags[a.me] & F_RED for x in cs), what="red flag everywhere")
        before = (g.players[a.me].x, g.players[a.me].y)
        a.send(struct.pack("<BHH", C_POS, round(0.45 * 65535), round(0.40 * 65535)))
        await until(lambda: a.setpos >= 1, what="red player pushed back")
        self.assertEqual((g.players[a.me].x, g.players[a.me].y), before)

        gp.frozen_until = 0                    # ghost sits right on the red human
        gp.x, gp.y = before
        await asyncio.sleep(0.2)
        self.assertTrue(a.flags[a.me] & F_ALIVE)
        gp.x, gp.y = 0.08 * g.side, 0.92 * g.side
        gp.frozen_until = 1e9

        await b.walk(*before, max_seconds=3, stop_at=lambda: not b.flags[a.me] & F_RED)
        await until(lambda: not a.flags[a.me] & F_RED, what="rescue")
        self.assertTrue(b.flags[b.me] & F_ALIVE)

    async def test_ghost_catches_human(self):
        cs, room, g, ghosts, humans = await self.started()
        ghost, h = ghosts[0], humans[0]
        for i, other in enumerate(humans[1:]):
            self.place(g, other, 0.92, 0.08 + 0.84 * i)
        self.place(g, h, 0.35, 0.35)
        self.place(g, ghost, 0.08, 0.35)
        g.players[h.me].frozen_until = 1e9     # sitting duck
        await ghost.walk(0.35 * g.side, 0.35 * g.side, max_seconds=3,
                         stop_at=lambda: not ghost.flags[h.me] & F_ALIVE)
        await until(lambda: all(not x.flags[h.me] & F_ALIVE for x in cs), what="caught everywhere")
        self.assertTrue(all(x.flags[o.me] & F_ALIVE for x in cs for o in humans[1:]))

    # ---- freeze bullets ---------------------------------------------------------------------

    async def test_ghost_bullet_splits_and_freezes_three_humans(self):
        cs, room, g, ghosts, humans = await self.started()
        ghost = ghosts[0]
        self.place(g, ghost, 0.06, 0.07)
        for c, fx in zip(humans, (0.40, 0.65, 0.92)):
            self.place(g, c, fx, 0.07)
            g.players[c.me].allow = 0
        g.items[201] = (ITEM_AMMO, g.players[ghost.me].x, g.players[ghost.me].y)
        await until(lambda: ghost.ammo == 1, what="ammo pickup")
        ghost.send(bytes([C_SHOOT]))
        await until(lambda: ghost.ammo == 0, what="ammo spent")
        await asyncio.sleep(0.06)
        self.assertEqual(len(g.bullets), 3)                       # 3 humans < 5 x 1 ghost -> 3 pieces
        self.assertEqual(len({b.target for b in g.bullets}), 3)   # each on a different human
        await until(lambda: all(ghost.seen[h.me] & F_FROZEN for h in humans), timeout=3, what="all frozen")
        await until(lambda: not any(ghost.flags[h.me] & F_FROZEN for h in humans), timeout=3, what="thaw")

    async def test_boosted_player_is_immune_and_frozen_ghost_cannot_catch(self):
        cs, room, g, ghosts, humans = await self.started()
        ghost, (a, b, c) = ghosts[0], humans
        self.place(g, ghost, 0.06, 0.07)
        self.place(g, a, 0.40, 0.07)
        self.place(g, b, 0.92, 0.50)
        self.place(g, c, 0.92, 0.92)
        g.players[a.me].boost_until = 1e9
        g.items[202] = (ITEM_AMMO, g.players[ghost.me].x, g.players[ghost.me].y)
        await until(lambda: ghost.ammo == 1, what="ghost ammo")
        ghost.send(bytes([C_SHOOT]))
        await asyncio.sleep(1.5)
        self.assertFalse(ghost.seen[a.me] & F_FROZEN)   # spec 2.5: boosted = immune

        # a human shoots the ghost; a frozen ghost can't catch
        g.players[a.me].boost_until = 0
        g.items[203] = (ITEM_AMMO, g.players[a.me].x, g.players[a.me].y)
        await until(lambda: a.ammo == 1, what="human ammo")
        a.send(bytes([C_SHOOT]))
        await until(lambda: a.flags[ghost.me] & F_FROZEN, timeout=2, what="ghost frozen")
        gp = g.players[ghost.me]
        gp.x, gp.y = g.players[a.me].x, g.players[a.me].y
        await asyncio.sleep(0.2)
        self.assertTrue(a.flags[a.me] & F_ALIVE)

    async def test_ghost_cannot_red_light(self):
        cs, room, g, ghosts, humans = await self.started()
        ghosts[0].send(bytes([C_RED]))
        await asyncio.sleep(0.1)
        self.assertFalse(g.players[ghosts[0].me].red)

    # ---- endings ----------------------------------------------------------------------------

    async def test_all_red_means_ghosts_win(self):
        cs, room, g, ghosts, humans = await self.started()
        for h in humans:
            h.send(bytes([C_RED]))
        await until(lambda: all(c.winner == 1 for c in cs), what="ghosts win")
        await until(lambda: cs[0].playing_flag == 0, what="room back to lobby")

    async def test_time_up_means_humans_win_and_room_can_replay(self):
        game.GAME_SECONDS = 1
        cs, room, g, ghosts, humans = await self.started()
        g.players[ghosts[0].me].frozen_until = 1e9
        await until(lambda: all(c.winner == 0 for c in cs), timeout=3, what="humans win")
        await until(lambda: room.game is None, what="game cleared")
        cs[0].send(bytes([C_START]))
        await until(lambda: all(c.starts == 2 and c.winner is None for c in cs), what="second round")

    async def test_ghost_leaving_ends_game(self):
        cs, room, g, ghosts, humans = await self.started()
        ghosts[0].close()
        await until(lambda: all(h.winner == 0 for h in humans), what="humans win")
        await until(lambda: humans[0].members == 3, what="room info")

    async def test_nine_players_two_ghosts_and_four_way_split(self):
        cs, room, g, ghosts, humans = await self.started(9)
        self.assertEqual(len(ghosts), 2)
        self.assertAlmostEqual(g.side, arena_side(9))
        # kill humans down to 5 vs 1 alive ghost -> 4 pieces (spec 2.6)
        for h in humans[5:]:
            g.players[h.me].alive = False
        g.players[ghosts[1].me].alive = False
        sh = g.players[ghosts[0].me]
        sh.ammo = 1
        ghosts[0].send(bytes([C_SHOOT]))
        await until(lambda: len(g.bullets) == 4, timeout=1, what="4-way split")

    async def test_mode_switching_and_permissions(self):
        cs, room = await self.lobby(4)
        self.assertEqual(cs[0].mode, MODE_EASY)
        cs[1].send(bytes([C_SET_MODE, MODE_NORMAL]))
        await until(lambda: cs[1].errors == [E_NOT_HOST], what="non-host mode error")
        cs[0].send(bytes([C_SET_MODE, MODE_NORMAL]))
        await until(lambda: all(c.mode == MODE_NORMAL for c in cs), what="normal mode broadcast")
        cs[0].send(bytes([C_START]))
        await until(lambda: all(c.starts == 1 for c in cs), what="normal start")
        self.assertEqual(room.game.mode, MODE_NORMAL)
        self.assertEqual(room.game.ammo_cap, 8)
        self.assertEqual(room.game.max_items, 12)

    async def test_ammo_caps_and_independent_shooting(self):
        cs, room, g, ghosts, humans = await self.started(mode=MODE_NORMAL)
        h = humans[0]
        self.place(g, h, 0.5, 0.5)
        for i in range(9):
            g.items[10 + i] = (ITEM_AMMO if i < 6 else ITEM_BUBBLE, g.players[h.me].x, g.players[h.me].y)
        await until(lambda: h.ammo == 8, what="normal ammo cap 8")
        self.assertEqual(len(g.items), 1)   # 9th item stays on map when full
        self.assertEqual(h.ammo_counts[BULLET_FREEZE], 6)
        self.assertEqual(h.ammo_counts[BULLET_BUBBLE], 2)
        # Move away from the leftover 9th item before firing, otherwise it is immediately picked up.
        self.place(g, h, 0.2, 0.2)
        # Fire bubble bullet directly without needing to fire freeze bullets first
        h.send(bytes([C_SHOOT, BULLET_BUBBLE]))
        await until(lambda: h.ammo == 7 and h.ammo_counts[BULLET_BUBBLE] == 1, what="bubble bullet fired")

    async def test_bubble_network_sync_and_blocking(self):
        cs, room, g, ghosts, humans = await self.started(mode=MODE_NORMAL)
        h, ghost = humans[0], ghosts[0]
        self.place(g, h, 0.4, 0.5)
        self.place(g, ghost, 0.6, 0.5)
        g.players[h.me].face = (1.0, 0.0)
        g.players[h.me].ammo_counts[BULLET_BUBBLE] = 1
        h.send(bytes([C_SHOOT, BULLET_BUBBLE]))
        await until(lambda: all(len(c.bubbles) == 1 for c in cs), what="bubble spawned everywhere")

    async def test_ink_bullet_network_sync_and_immunity(self):
        cs, room, g, ghosts, humans = await self.started(mode=MODE_HARD)
        h, ghost = humans[0], ghosts[0]
        self.place(g, h, 0.4, 0.5)
        self.place(g, ghost, 0.6, 0.5)
        g.items[50] = (ITEM_INK, g.players[h.me].x, g.players[h.me].y)
        await until(lambda: h.ammo_counts.get(BULLET_INK, 0) == 1, what="ink ammo pickup")
        h.send(bytes([C_SHOOT, BULLET_INK]))
        await until(lambda: all(c.flags[ghost.me] & F_INK for c in cs), timeout=3, what="ghost inked")
        # Boosted player is immune to ink
        g.players[h.me].boost_until = g.t + 5.0
        g.players[ghost.me].ammo_counts[BULLET_INK] = 1
        ghost.send(bytes([C_SHOOT, BULLET_INK]))
        await asyncio.sleep(0.5)
        self.assertFalse(h.seen[h.me] & F_INK)

    async def test_blackhole_rules_and_network_sync(self):
        cs, room, g, ghosts, humans = await self.started(mode=MODE_HARD)
        h, ghost = humans[0], ghosts[0]
        # Human picks up blackhole item -> clears item, gains 0 ammo
        self.place(g, h, 0.5, 0.5)
        g.items[60] = (ITEM_BLACKHOLE, g.players[h.me].x, g.players[h.me].y)
        await until(lambda: 60 not in g.items, what="human cleared blackhole item")
        self.assertEqual(g.players[h.me].ammo, 0)
        # Witch picks up blackhole item and casts at (0.5, 0.5)
        self.place(g, ghost, 0.5, 0.5)
        self.place(g, h, 0.56, 0.5)   # 60 units away (> 2*PLAYER_R=48, < BLACKHOLE_R=72)
        g.items[61] = (ITEM_BLACKHOLE, g.players[ghost.me].x, g.players[ghost.me].y)
        await until(lambda: ghost.ammo_counts.get(BULLET_BLACKHOLE, 0) == 1, what="witch blackhole pickup")
        ghost.send(bytes([C_SHOOT, BULLET_BLACKHOLE]))
        await until(lambda: all(len(c.blackholes) == 1 for c in cs), what="blackhole broadcast")
        start_x = g.players[h.me].x
        await asyncio.sleep(0.25)
        self.assertLess(g.players[h.me].x, start_x)   # pulled toward blackhole center
        # Max 2 active blackholes (3rd removes oldest)
        g.players[ghost.me].ammo_counts[BULLET_BLACKHOLE] = 2
        ghost.send(bytes([C_SHOOT, BULLET_BLACKHOLE]))
        ghost.send(bytes([C_SHOOT, BULLET_BLACKHOLE]))
        await until(lambda: len(g.blackholes) == BLACKHOLE_MAX_ACTIVE, what="max 2 blackholes")
        self.assertEqual(len(g.blackholes), 2)

    async def test_tornado_rules_and_network_sync(self):
        cs, room, g, ghosts, humans = await self.started(n=9, mode=MODE_HARD)
        h, g1, g2 = humans[0], ghosts[0], ghosts[1]
        # Witch picks up tornado item -> clears item, gains 0 ammo
        self.place(g, g1, 0.5, 0.5)
        g.items[70] = (ITEM_TORNADO, g.players[g1.me].x, g.players[g1.me].y)
        await until(lambda: 70 not in g.items, what="witch cleared tornado item")
        self.assertEqual(g.players[g1.me].ammo, 0)
        # Human picks up tornado and fires toward g1 & g2 lined up along x-axis
        self.place(g, h, 0.35, 0.5)
        self.place(g, g1, 0.45, 0.5)
        self.place(g, g2, 0.52, 0.5)
        g.items[71] = (ITEM_TORNADO, g.players[h.me].x, g.players[h.me].y)
        await until(lambda: h.ammo_counts.get(BULLET_TORNADO, 0) == 1, what="human tornado pickup")
        h.send(bytes([C_SHOOT, BULLET_TORNADO]))
        await until(lambda: all(c.flags[g1.me] & F_STUN and c.flags[g2.me] & F_STUN for c in cs),
                    timeout=3, what="both witches carried and stunned")
        self.assertGreater(g.players[g1.me].x, 0.45 * g.side + 30)


class RulesTest(unittest.TestCase):
    def trap_game(self):
        """Stage one human and one ghost in a wall-free area."""
        g = Game([(i, "p") for i in range(4)], random.Random(1))
        h = next(p for p in g.players.values() if not p.ghost)
        ghost = next(p for p in g.players.values() if p.ghost)
        h.x, h.y = 500, 500
        ghost.x, ghost.y = 500, 550
        return g, h, ghost

    def test_trap_restricted_placement(self):
        """Reject invalid states, invalid locations and finished rounds."""
        g, h, ghost = self.trap_game()
        for attr, value, reset in [("red", True, False), ("alive", False, True), ("frozen_until", 10, 0)]:
            setattr(h, attr, value)
            g.place_trap(h.id)
            self.assertFalse(g.traps)
            setattr(h, attr, reset)
        h.x = 10
        g.place_trap(h.id)
        self.assertFalse(g.traps)
        h.x = 500
        g.winner = 0
        g.place_trap(h.id)
        self.assertFalse(g.traps)
        g.winner = None
        g.place_trap(h.id)
        g.place_trap(ghost.id)
        self.assertEqual(set(g.traps), {False, True})

    def test_trap_arm_immunity_and_expiration(self):
        """Check arming, boost/freeze immunity, single use and team cooldown."""
        g, h, ghost = self.trap_game()
        g.place_trap(h.id)
        self.assertFalse(g._try_trap(ghost))
        g.t = game.TRAP_ARM_TIME
        ghost.boost_until = g.t + 1
        self.assertFalse(g._try_trap(ghost))
        self.assertIn(False, g.traps)
        ghost.boost_until = 0
        ghost.frozen_until = g.t + 1
        self.assertFalse(g._try_trap(ghost))
        ghost.frozen_until = 0
        self.assertTrue(g._try_trap(ghost))
        self.assertNotIn(False, g.traps)
        self.assertTrue(g.flags(ghost) & F_SLOW)
        self.assertEqual(ghost.allow, 0)
        g.place_trap(h.id)
        self.assertFalse(g.traps)
        g.t = ghost.slow_until
        self.assertFalse(g.slowed(ghost))
        g.t = game.TRAP_COOLDOWN
        g._update_traps()
        g.place_trap(h.id)
        g.t += game.TRAP_LIFE
        g._update_traps()
        self.assertFalse(g.traps)

    def test_trap_swept_collision_and_boost_clears(self):
        """Check a crossing movement segment and cancellation by a speed boost."""
        g, h, ghost = self.trap_game()
        g.place_trap(h.id)
        g.t = game.TRAP_ARM_TIME
        ghost.x, ghost.y = 600, 550
        self.assertTrue(g._try_trap(ghost, 400, 550))
        self.assertAlmostEqual(g.speed(ghost, grace=.3), game.UNIT_SPEED * game.SLOW_FACTOR)
        g.items[1] = (ITEM_SPEED, ghost.x, ghost.y)
        g._pickups()
        self.assertEqual(ghost.slow_until, 0)
        self.assertTrue(g.boosted(ghost))
        self.assertFalse(g.flags(ghost) & F_SLOW)

    def test_ghost_count(self):
        self.assertEqual([ghost_count(n) for n in (4, 8, 9, 14, 15, 20, 21, 26, 27)], [1, 1, 2, 2, 3, 3, 4, 4, 5])

    def test_balance_matches_spreadsheet(self):
        b = balance(4)
        expect = {"human_speed": 1.2501, "human_freeze": 1.5, "ghost_freeze": 3, "human_boost_time": 1.802890162,
                  "human_boost_speed": 2.3001, "ghost_boost_time": 8.571428571, "ghost_boost_speed": 1.35}
        for k, v in expect.items():
            self.assertAlmostEqual(b[k], v, places=6, msg=k)
        b = balance(7)
        self.assertAlmostEqual(b["human_boost_time"], 3.0655, places=3)
        self.assertAlmostEqual(b["ghost_boost_time"], 2.39408, places=4)
        self.assertEqual(balance(30), balance(22))

    def test_arena_grows_20_percent_area_per_player(self):
        self.assertAlmostEqual(arena_side(5) ** 2 / arena_side(4) ** 2, 1.2)
        self.assertAlmostEqual(arena_side(10) ** 2 / arena_side(4) ** 2, 2.2)

    def test_spawns(self):
        for n in range(4, 33):
            for seed in range(25):
                g = Game([(i, f"p{i}") for i in range(n)], random.Random(seed))
                corners = {}
                for p in g.players.values():
                    self.assertFalse(hits_wall(p.x, p.y, PLAYER_R, g.walls))
                    self.assertTrue(PLAYER_R <= p.x <= g.side - PLAYER_R and PLAYER_R <= p.y <= g.side - PLAYER_R)
                    corners.setdefault((p.x < g.side / 2, p.y < g.side / 2), set()).add(p.ghost)
                self.assertTrue(all(len(t) == 1 for t in corners.values()), "teams mixed in a corner")
                self.assertLessEqual(sum(1 for t in corners.values() if True in t), 2)
                self.assertEqual(len(corners), 4 if n - ghost_count(n) >= 3 else len(corners))

    def test_item_periods(self):
        g = Game([(i, "p") for i in range(16)], random.Random(0))   # rate = 1 + 8/8 = 2
        self.assertEqual(g.item_rate, 2)
        g.t = 0
        p = [g._period(12, 15) for _ in range(200)]
        self.assertTrue(all(6 <= x <= 7.5 for x in p))
        g.t = game.GAME_SECONDS - 30                                  # last minute: x0.7
        p = [g._period(12, 15) - g.t for _ in range(200)]
        self.assertTrue(all(12 * 0.7 / 2 - 1e-9 <= x <= 15 * 0.7 / 2 + 1e-9 for x in p))
        self.assertEqual(Game([(i, "p") for i in range(5)]).item_rate, 1)

    def test_items_spawn_during_play(self):
        g = Game([(i, "p") for i in range(4)], random.Random(1))
        kinds = []
        for _ in range(int(40 / game.DT)):
            g.tick()
            for pid, msg in g.out:
                if msg[0] == S_ITEM and msg[1] == 1:
                    kinds.append(msg[3])
            g.out.clear()
        self.assertGreaterEqual(kinds.count(ITEM_SPEED), 2)
        self.assertGreaterEqual(kinds.count(ITEM_AMMO), 4)

    def test_mode_ammo_caps_and_max_items(self):
        for mode, cap, max_it in [(MODE_EASY, None, 8), (MODE_NORMAL, 8, 12), (MODE_HARD, 5, 16)]:
            g = Game([(i, "p") for i in range(4)], random.Random(1), mode=mode)
            self.assertEqual(g.ammo_cap, cap)
            self.assertEqual(g.max_items, max_it)
            h = next(p for p in g.players.values() if not p.ghost)
            for k in range(10):
                g.items[k] = (ITEM_AMMO, h.x, h.y)
            g._pickups()
            self.assertEqual(h.ammo, 10 if cap is None else cap)
            h.x, h.y = 500, 500
            g.place_trap(h.id)
            self.assertEqual(bool(g.traps), mode == MODE_EASY)

    def test_bubble_barrier_rules(self):
        g = Game([(i, "p") for i in range(4)], random.Random(1), mode=MODE_NORMAL)
        self.assertAlmostEqual(g.bubble_r, g.side / 64.0)
        g9 = Game([(i, "p") for i in range(9)], random.Random(1), mode=MODE_NORMAL)
        self.assertAlmostEqual(g9.bubble_r, g9.side / 64.0)
        self.assertGreater(g9.bubble_r, g.bubble_r)

        humans = [p for p in g.players.values() if not p.ghost]
        ghost = next(p for p in g.players.values() if p.ghost)
        h, ally = humans[0], humans[1]
        h.x, h.y = 400, 500
        ally.x, ally.y = 460, 500
        ghost.x, ghost.y = 550, 500

        # Teammate does not trigger bubble
        h.face = (1.0, 0.0)
        h.ammo_counts[BULLET_BUBBLE] = 10
        g.shoot(h.id, BULLET_BUBBLE)
        for _ in range(30):
            g.tick()
        # Passes ally and hits ghost -> spawns 1 bubble on incoming (left) side of ghost
        self.assertEqual(len(g.bubbles), 1)
        bb = next(iter(g.bubbles.values()))
        self.assertLess(bb.x, ghost.x)

        # Bubble blocks freeze bullets
        h.ammo_counts[BULLET_FREEZE] = 1
        g.shoot(h.id, BULLET_FREEZE)
        for _ in range(60):
            g.tick()
        self.assertFalse(g.frozen(ghost))

        # Red-light or frozen enemy is ignored by bubble bullet
        ghost.red = True
        g.shoot(h.id, BULLET_BUBBLE)
        for _ in range(40):
            g.tick()
        self.assertEqual(len(g.bubbles), 1)
        ghost.red = False

        # Boosted player breaks bubble on contact (move ghost away so h is not caught)
        ghost.x, ghost.y = 800, 500
        h.boost_until = g.t + 5.0
        h.x, h.y = bb.x, bb.y
        g.tick()
        self.assertEqual(len(g.bubbles), 0)
        h.boost_until = 0.0

        # Max 4 active bubbles (5th removes oldest) and expiration after BUBBLE_LIFE
        # Shoot from different y positions so earlier bubbles do not block later shots.
        for y_pos in (380, 440, 500, 560, 620):
            h.x, h.y = 430, y_pos
            ghost.x, ghost.y = 520, y_pos
            g.shoot(h.id, BULLET_BUBBLE)
            for _ in range(25):
                g.tick()
            self.assertLessEqual(len(g.bubbles), BUBBLE_MAX_ACTIVE)
        self.assertEqual(len(g.bubbles), BUBBLE_MAX_ACTIVE)
        g.t += BUBBLE_LIFE + 0.1
        g.tick()
        self.assertEqual(len(g.bubbles), 0)

    def test_walls_match_client(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "client", "game.js")) as f:
            js = f.read()
        for w in WALLS_REL:
            self.assertIn("[" + ", ".join(f"{v:.3f}" for v in w) + "]", js)


if __name__ == "__main__":
    unittest.main(verbosity=2)
