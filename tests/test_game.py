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
import re
import struct
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "server"))

import game  # noqa: E402
import server  # noqa: E402
from game import (BOOST_SIZE, DEFAULT_SETTINGS, ITEM_AMMO, ITEM_SPAWNS, ITEM_SPEED, PLAYER_R, WALLS_EXTRA,  # noqa: E402
                  WALLS_REL, arena_side, balance, ghost_count, hits_wall, push_out, scaled_walls, walls_for, Game)
from bots import BOT_LEVELS, Bot  # noqa: E402
from navigation import Navigation, arena_navigation  # noqa: E402
from protocol import (C_ADD_BOT, C_CREATE, C_ENABLE_RESUME, C_JOIN, C_LEAVE, C_POS, C_RED,  # noqa: E402
                      C_REMOVE_BOT, C_RESUME, C_SETTINGS, C_SHOOT, C_START, C_TRAP, E_IN_GAME, E_NEED_PLAYERS,
                      E_NO_ROOM, E_NOT_HOST, E_RESUME_BUSY, E_RESUME_EXPIRED, F_ALIVE, F_BOOST, F_FROZEN,
                      F_GHOST, F_RED, F_SLOW, S_AMMO, S_ERROR, S_ITEM, S_LEFT, S_OVER, S_PRESENCE,
                      S_RESUMED, S_ROOM, S_SESSION, S_SETPOS, S_SETTINGS, S_SNAP, S_START, S_TRAP, S_TRAP_READY,
                      open_ws, pack_name, ws_frame, ws_read)

class Client:
    """Headless player. Tracks what a browser would know."""

    def __init__(self, name):
        self.name = name
        self.me = self.code = self.host = None
        self.members = 0
        self.playing_flag = 0
        self.flags = {}
        self.seen = {}           # pid -> OR of every flag value ever seen (catches short freezes)
        self.errors = []
        self.setpos = 0
        self.ammo = 0
        self.items = {}
        self.winner = None
        self.starts = 0
        self.pos = None
        self.closed = False
        self.token = None
        self.offline = set()
        self.restored = None
        self.left = False
        self.settings = None      # last S_SETTINGS (difficulty, map, items)
        self.start_settings = None  # settings carried by the latest S_START
        self.settings_msgs = 0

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
            self.code, self.me, self.host, self.playing_flag, self.members = struct.unpack_from("<IBBBB", d, 1)
        elif op == S_ERROR:
            self.errors.append(d[1])
        elif op == S_SESSION:
            self.token = d[3:]
        elif op == S_PRESENCE:
            self.offline = set(d[1:])
        elif op == S_SETTINGS:
            self.settings = tuple(d[1:4])
            self.settings_msgs += 1
        elif op == S_RESUMED:
            self.restored = struct.unpack_from("<BIIB", d, 1)
        elif op == S_LEFT:
            self.left = True
        elif op == S_START:
            k = d[3]
            f = struct.unpack_from(f"<{k}f", d, 4)
            self.side, self.unit, self.r, self.boost_size = f[:4]
            self.speeds = f[6:10]
            self.slow_factor = f[11] if k > 11 else 1.0  # S_START slow multiplier
            self.traps, self.trap_ready = {}, [True, True]  # per-round trap state
            self.start_settings = tuple(int(v) for v in f[16:19])   # map level, difficulty, item speed
            self.walls = scaled_walls(self.side, self.start_settings[0] if k > 16 else 1)
            off = 4 + 4 * k
            self.flags, self.seen, self.items, self.ammo, self.winner = {}, {}, {}, 0, None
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
            for _ in range(steps):
                x, y = push_out(x + dx / d * dist / steps, y + dy / d * dist / steps, r, self.walls, self.side)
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
        server.RESUME_SECONDS = 15
        server.PEER_TIMEOUT_SECONDS = 8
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

    async def client(self, name, resumable=False):
        c = Client(name)
        await c.connect(self.port)
        self.clients.append(c)
        if resumable:
            c.send(bytes([C_ENABLE_RESUME]))
        return c

    async def lobby(self, n, resumable=False):
        host = await self.client("host", resumable)
        host.send(bytes([C_CREATE]) + pack_name(host.name))
        await until(lambda: host.code, what="room created")
        cs = [host]
        for i in range(1, n):
            c = await self.client(f"p{i}", resumable)
            c.send(struct.pack("<BI", C_JOIN, host.code) + pack_name(c.name))
            cs.append(c)
        await until(lambda: all(c.members == n for c in cs), what="everyone in lobby")
        return cs, server.rooms[host.code]

    async def started(self, n=4, resumable=False):
        cs, room = await self.lobby(n, resumable)
        cs[0].send(bytes([C_START]))
        await until(lambda: all(c.starts == 1 for c in cs), what="game start")
        g = room.game
        g.next_speed = g.next_ammo = 1e9     # no random items unless a test drops one
        ghosts = [c for c in cs if c.ghost]
        humans = [c for c in cs if not c.ghost]
        return cs, room, g, ghosts, humans

    async def test_resume_sees_red_light_rescue_trap_and_current_timer(self):
        cs, room, g, ghosts, humans = await self.started(resumable=True)
        a, b, c = humans
        self.place(g, ghosts[0], .92, .92)
        self.place(g, a, .50, .50)
        self.place(g, b, .50, .40)
        self.place(g, c, .08, .92)
        a.send(bytes([C_RED]))
        await until(lambda: b.flags[a.me] & F_RED, what="red light visible")
        self.assertEqual(len(a.token), 16)
        a.close()
        await until(lambda: a.me in b.offline, what="reserved seat visible")
        self.assertIn(a.me, g.players)
        b.send(bytes([C_TRAP]))
        await until(lambda: 0 in c.traps, what="trap placed while A is offline")
        self.place(g, b, .50, .50)
        await until(lambda: not b.flags[a.me] & F_RED, what="A rescued while its socket was closed")
        g.players[a.me].ammo = 2
        g.items[230] = (ITEM_SPEED, .08 * g.side, .08 * g.side)

        restored = await self.client("new socket")
        restored.send(struct.pack("<BI", C_RESUME, room.code) + a.token)
        await until(lambda: restored.restored is not None, what="full recovery before acknowledgement")
        self.assertEqual(restored.me, a.me)
        self.assertEqual(restored.code, a.code)
        self.assertEqual(restored.members, len(cs))
        self.assertFalse(restored.my_flags & F_RED)
        self.assertEqual(restored.ammo, 2)
        self.assertEqual(restored.items[230], ITEM_SPEED)
        self.assertIn(0, restored.traps)
        self.assertFalse(restored.trap_ready[0])
        active, tick, remaining_ms, total_humans = restored.restored
        self.assertEqual((active, total_humans), (1, 3))
        self.assertGreater(tick, 0)
        self.assertLess(remaining_ms, 180000)
        await until(lambda: a.me not in b.offline, what="seat online again")
        impostor = await self.client("duplicate socket")
        impostor.send(struct.pack("<BI", C_RESUME, room.code) + a.token)
        await until(lambda: impostor.errors == [E_RESUME_BUSY], what="one socket per seat")
        self.assertFalse(restored.closed)

    async def test_expired_seat_cannot_be_resumed(self):
        server.RESUME_SECONDS = .1
        _, room, g, _, humans = await self.started(resumable=True)
        a = humans[0]
        a.close()
        await until(lambda: a.me not in room.members, what="seat expires")
        self.assertNotIn(a.me, g.players)
        retry = await self.client("retry")
        retry.send(struct.pack("<BI", C_RESUME, room.code) + a.token)
        await until(lambda: retry.errors == [E_RESUME_EXPIRED], what="expired reply")

    async def test_silent_open_socket_is_detected_and_seat_is_reserved(self):
        server.PEER_TIMEOUT_SECONDS = .5
        host = await self.client("host", resumable=True)
        host.send(bytes([C_CREATE]) + pack_name(host.name))
        await until(lambda: host.token is not None, what="resumable room created")
        room = server.rooms[host.code]
        for i in range(3):
            guest = await self.client(f"p{i}")
            guest.send(struct.pack("<BI", C_JOIN, host.code) + pack_name(guest.name))
        await until(lambda: host.members == 4, what="lobby full enough")
        host.send(bytes([C_START]))
        await until(lambda: host.starts == 1, what="round started")
        # Leave the client's socket open and send no heartbeat or input.
        await until(lambda: host.closed and host.me in room.offline_ids(), what="silent socket detected")
        self.assertIn(host.me, room.game.players)

    async def test_resume_returns_to_room_if_round_ends_while_offline(self):
        game.GAME_SECONDS = 1
        cs, room, g, ghosts, humans = await self.started(resumable=True)
        g.players[ghosts[0].me].frozen_until = 1e9
        a, b, _ = humans
        a.close()
        await until(lambda: a.me in b.offline, what="seat reserved")
        await until(lambda: all(c.winner == 0 for c in cs if c is not a), what="round ends")
        self.assertIsNone(room.game)
        retry = await self.client("retry")
        retry.send(struct.pack("<BI", C_RESUME, room.code) + a.token)
        await until(lambda: retry.restored is not None, what="lobby recovery")
        self.assertEqual(retry.restored, (0, 0, 0, 0))
        self.assertEqual(retry.me, a.me)
        self.assertEqual(retry.starts, 0)

    async def test_explicit_leave_transfers_host_and_reuses_socket(self):
        (host, guest), room = await self.lobby(2, resumable=True)
        old_token = host.token
        host.send(bytes([C_LEAVE]))
        await until(lambda: host.left and guest.members == 1, what="leave acknowledged")
        self.assertEqual(guest.host, guest.me)
        self.assertFalse(guest.offline)
        host.send(struct.pack("<BI", C_RESUME, room.code) + old_token)
        await until(lambda: host.errors == [E_RESUME_EXPIRED], what="old token rejected")
        host.send(struct.pack("<BI", C_JOIN, room.code) + pack_name(host.name))
        await until(lambda: guest.members == host.members == 2 and host.token != old_token,
                    what="same socket used to join with a new token")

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

    async def test_witch_bot_chases_around_wall_over_websocket(self):
        cs, room = await self.lobby(3)
        host, target, _ = cs
        host.send(bytes([C_ADD_BOT]))
        await until(lambda: host.members == 4, what="bot joined")
        bot = room.bots[0]
        host.send(bytes([C_START]))
        await until(lambda: bot.playing and target.starts, what="round started")
        g = room.game
        g.next_speed = g.next_ammo = math.inf
        for p in g.players.values():
            p.ghost = p.id == bot.me
            p.alive = p.id in (bot.me, target.me)
        hunter, victim = g.players[bot.me], g.players[target.me]
        hunter.x, hunter.y = (381.9, 205)
        victim.x, victim.y = (485, 205)
        # The hunter just grew while beside the wall, where its larger
        # body overlaps it. It still needs to move out along the corridor.
        hunter.boost_until = g.t + 4
        self.assertFalse(hits_wall(hunter.x, hunter.y, PLAYER_R, g.walls))
        self.assertTrue(hits_wall(hunter.x, hunter.y, PLAYER_R * BOOST_SIZE, g.walls))
        g._correct(hunter, force=True)
        room.flush()
        await until(lambda: not victim.alive, timeout=5, what="bot catches target behind the wall")
        self.assertGreater(hunter.x, 422)

    async def test_human_bot_escapes_along_wall(self):
        cs, room = await self.lobby(3)
        host = cs[0]
        host.send(bytes([C_ADD_BOT]))
        await until(lambda: host.members == 4, what="bot joined")
        bot = room.bots[0]
        host.send(bytes([C_START]))
        await until(lambda: bot.playing and host.starts, what="round started")
        g = room.game
        g.next_speed = g.next_ammo = math.inf
        for p in g.players.values():
            p.ghost = p.id == host.me
            p.alive = p.id in (bot.me, host.me)
        runner, witch = g.players[bot.me], g.players[host.me]
        runner.x, runner.y = (381.9, 205)
        witch.x, witch.y = (274, 222)
        self.assertFalse(hits_wall(witch.x, witch.y, PLAYER_R, g.walls))
        g._correct(runner, force=True)
        room.flush()
        await until(lambda: abs(runner.y - 205) > 55, timeout=3, what="bot retreats along an open corridor")
        self.assertTrue(runner.alive)

    async def test_human_bots_keep_moving_and_pick_up_spawned_items(self):
        cs, room = await self.lobby(1)
        host = cs[0]
        for _ in range(3):
            host.send(bytes([C_ADD_BOT]))
        await until(lambda: host.members == 4, what="three bots joined")
        host.send(bytes([C_START]))
        await until(lambda: host.starts and all(bot.playing for bot in room.bots), what="round started")
        g = room.game
        g.next_speed = g.next_ammo = math.inf
        witch = g.players[host.me]
        witch.ghost = True
        witch.x, witch.y = (500, 920)
        starts = [(85, 235), (915, 235), (485, 205)]
        drops = [(ITEM_AMMO, 140.6, 140.6), (ITEM_SPEED, 859.4, 140.6), (ITEM_AMMO, 359.4, 140.6)]
        runners = [g.players[bot.me] for bot in room.bots]
        for iid, (runner, start, item) in enumerate(zip(runners, starts, drops)):
            runner.ghost = False
            runner.x, runner.y = start
            g._correct(runner, force=True)
            g.items[iid] = item
            g.out.append((None, g._item_spawn(iid, item)))
        room.flush()
        await until(lambda: not g.items, what="all three bots collect their items")
        for runner, start in zip(runners, starts):
            self.assertTrue(runner.alive)
            self.assertGreater(math.dist((runner.x, runner.y), start), 30)
        self.assertEqual([runner.ammo for runner in runners], [1, 0, 1])
        self.assertTrue(g.boosted(runners[1]))

    async def test_witch_bot_collects_nearby_ammo_then_resumes_chase(self):
        cs, room = await self.lobby(3)
        host, target, _ = cs
        host.send(bytes([C_ADD_BOT]))
        await until(lambda: host.members == 4, what="bot joined")
        bot = room.bots[0]
        host.send(bytes([C_START]))
        await until(lambda: bot.playing and target.starts, what="round started")
        g = room.game
        g.next_speed = g.next_ammo = math.inf
        for p in g.players.values():
            p.ghost = p.id == bot.me
            p.alive = p.id in (bot.me, target.me)
        hunter, victim = g.players[bot.me], g.players[target.me]
        hunter.x, hunter.y = (500, 500)
        victim.x, victim.y = (500, 325)
        g._correct(hunter, force=True)
        g.items[0] = (ITEM_AMMO, 609.4, 609.4)
        g.out.append((None, g._item_spawn(0, g.items[0])))
        room.flush()
        await until(lambda: not g.items, what="witch diverts to the snowflake")
        self.assertTrue(victim.alive)
        await until(lambda: not victim.alive, what="witch chases after collecting the item")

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
        # Start in the clear north lane before steering around the new map walls.
        self.place(g, h, 0.32, 0.06)
        self.assertFalse(hits_wall(*h.pos, PLAYER_R, g.walls))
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


    # ---- lobby settings ------------------------------------------------------------------

    async def test_settings_default_sync_and_host_only(self):
        cs, room = await self.lobby(4)
        host, guests = cs[0], cs[1:]
        await until(lambda: all(c.settings == (1, 1, 1) for c in cs), what="default settings broadcast")
        self.assertEqual(room.settings, DEFAULT_SETTINGS)

        guests[0].send(bytes([C_SETTINGS, 2, 2, 2]))
        await until(lambda: guests[0].errors == [E_NOT_HOST], what="guest refused")
        self.assertEqual(room.settings, (1, 1, 1))

        host.send(bytes([C_SETTINGS, 2, 0, 2]))
        await until(lambda: all(c.settings == (2, 0, 2) for c in cs), what="change reaches everyone")
        self.assertEqual(room.settings, (2, 0, 2))

        for bad in (bytes([C_SETTINGS, 3, 1, 1]), bytes([C_SETTINGS, 1, 1]), bytes([C_SETTINGS, 1, 1, 1, 1]),
                    bytes([C_SETTINGS, 255, 0, 0])):
            host.send(bad)
        await asyncio.sleep(0.15)
        self.assertEqual(room.settings, (2, 0, 2))
        self.assertTrue(all(c.settings == (2, 0, 2) for c in cs))

        late = await self.client("late")
        late.send(struct.pack("<BI", C_JOIN, host.code) + pack_name(late.name))
        await until(lambda: late.settings == (2, 0, 2), what="late joiner sees current settings")

    async def test_host_handover_keeps_settings_and_new_host_can_change_them(self):
        cs, room = await self.lobby(3)
        cs[0].send(bytes([C_SETTINGS, 0, 2, 0]))
        await until(lambda: all(c.settings == (0, 2, 0) for c in cs), what="settings set")
        cs[0].close()
        await until(lambda: cs[1].host == cs[1].me, what="new host")
        self.assertEqual(room.settings, (0, 2, 0))
        cs[1].send(bytes([C_SETTINGS, 2, 2, 2]))
        await until(lambda: cs[2].settings == (2, 2, 2), what="new host's change")

    async def test_settings_apply_to_round_and_cannot_change_mid_round(self):
        cs, room = await self.lobby(1)
        host = cs[0]
        for _ in range(3):
            host.send(bytes([C_ADD_BOT]))
        await until(lambda: host.members == 4, what="bots in lobby")
        host.send(bytes([C_SETTINGS, 2, 2, 2]))
        await until(lambda: host.settings == (2, 2, 2), what="settings chosen")
        host.send(bytes([C_START]))
        await until(lambda: host.starts == 1, what="start")
        g = room.game
        self.assertEqual(g.settings, (2, 2, 2))
        self.assertEqual((g.difficulty, g.map_level, g.item_level), (2, 2, 2))
        self.assertEqual(host.start_settings, (2, 2, 2))
        self.assertEqual(len(host.walls), len(walls_for(2)))
        self.assertEqual(len(g.walls), len(WALLS_REL) + len(WALLS_EXTRA))
        self.assertEqual(g.item_mult, 1.4)
        await until(lambda: all(b.playing for b in room.bots), what="bots started")
        self.assertTrue(all(b.difficulty == 2 and b.map_level == 2 and b.cfg is BOT_LEVELS[2] for b in room.bots))
        self.assertTrue(all(len(b.walls) == len(g.walls) for b in room.bots))

        host.send(bytes([C_SETTINGS, 0, 0, 0]))     # ignored while the round runs
        await asyncio.sleep(0.15)
        self.assertEqual(room.settings, (2, 2, 2))
        self.assertEqual(g.settings, (2, 2, 2))

    async def test_settings_survive_the_round_and_next_round_uses_new_ones(self):
        game.GAME_SECONDS = 1
        cs, room, g, ghosts, humans = await self.started()
        self.assertEqual(g.settings, (1, 1, 1))
        self.assertEqual(len(g.walls), len(WALLS_REL))
        g.players[ghosts[0].me].frozen_until = 1e9
        await until(lambda: all(c.winner == 0 for c in cs), timeout=3, what="round over")
        await until(lambda: room.game is None, what="back in lobby")
        await until(lambda: all(c.settings == (1, 1, 1) for c in cs), what="lobby shows settings again")

        cs[0].send(bytes([C_SETTINGS, 0, 0, 0]))
        await until(lambda: all(c.settings == (0, 0, 0) for c in cs), what="changed in lobby")
        cs[0].send(bytes([C_START]))
        await until(lambda: all(c.starts == 2 and c.winner is None for c in cs), what="second round")
        g2 = room.game
        self.assertIsNot(g2, g)
        self.assertEqual(g2.settings, (0, 0, 0))
        self.assertEqual(len(g2.walls), len(walls_for(0)))
        self.assertTrue(all(c.start_settings == (0, 0, 0) for c in cs))
        self.assertEqual(len(cs[0].walls), len(walls_for(0)))

    async def test_complex_map_movement_has_no_corrections_and_walls_block(self):
        cs, room = await self.lobby(4)
        cs[0].send(bytes([C_SETTINGS, 1, 2, 1]))
        await until(lambda: all(c.settings == (1, 2, 1) for c in cs), what="complex map chosen")
        cs[0].send(bytes([C_START]))
        await until(lambda: all(c.starts == 1 for c in cs), what="start")
        g = room.game
        g.next_speed = g.next_ammo = 1e9
        for c in cs:   # the client's own wall list must be the server's list, wall for wall
            self.assertEqual(c.walls, g.walls)
        # A human pressed against the new horizontal bar stays outside it even if the client claims otherwise.
        bar = g.walls[len(WALLS_REL)]   # (0.5, 0.38) bar
        human = next(c for c in cs if not c.ghost)
        p = g.players[human.me]
        p.x, p.y = bar[0], bar[1] - bar[3] - bar[4] - PLAYER_R - 6
        p.allow = 1e6
        g.move(human.me, bar[0], bar[1])    # try to walk straight into the bar
        self.assertFalse(hits_wall(p.x, p.y, PLAYER_R - 0.5, g.walls))


class RulesTest(unittest.TestCase):
    def test_bot_route_uses_clearance_for_normal_and_boosted_players(self):
        walls = tuple(scaled_walls(1000))
        start, goal = (355, 205), (485, 205)
        for radius in (PLAYER_R, PLAYER_R * BOOST_SIZE):
            with self.subTest(radius=radius):
                nav = arena_navigation(1000, walls, radius)
                self.assertFalse(nav.clear(start, goal))
                route = nav.route(start, goal)
                self.assertEqual(route[-1], goal)
                for a, b in zip([start, *route], route):
                    self.assertTrue(nav.clear(a, b))
                    # Also check intermediate positions with the game's collider.
                    for j in range(21):
                        x, y = (u + (v - u) * j / 20 for u, v in zip(a, b))
                        self.assertFalse(hits_wall(x, y, radius, walls))

    def test_bot_route_reports_unreachable_target_across_closed_wall(self):
        wall = ((300, 300, 5, 300, 5),)
        nav = arena_navigation(600, wall, PLAYER_R)
        self.assertIsNone(nav.route((120, 300), (490, 300)))
        self.assertIsNone(nav.route((490, 200), (120, 200)))

    def test_private_recovery_does_not_consume_pending_delta(self):
        g = Game([(i, f"p{i}") for i in range(4)], random.Random(0))
        g.start_message()
        p = g.players[0]
        old = p.sent
        p.x += 1
        list(g.resume_messages(0))
        self.assertEqual(p.sent, old)
        self.assertEqual(g.snapshot()[1], 1)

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

    @staticmethod
    def _js_walls(js, name):
        """Parse `const NAME = [[...], ...];` out of client/game.js into tuples of floats."""
        body = re.search(r"const " + name + r" = \[(.*?)\n\];", js, re.S).group(1)
        return [tuple(float(v) for v in row.split(",")) for row in re.findall(r"\[([^\[\]]+)\]", body)]

    def test_walls_match_client(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "client", "game.js")) as f:
            js = f.read()
        for w in WALLS_REL:
            self.assertIn("[" + ", ".join(f"{v:.3f}" for v in w) + "]", js)
        self.assertEqual(self._js_walls(js, "WALLS_REL"), [tuple(w) for w in WALLS_REL])
        self.assertEqual(self._js_walls(js, "WALLS_EXTRA"), [tuple(w) for w in WALLS_EXTRA])
        # The simple map's filter must be the same predicate on both sides.
        self.assertIn("w[2] <= 0.0101 && w[3] <= 0.0101", js)
        self.assertIn("WALLS_REL.filter(w => !isSmallBlock(w))", js)
        self.assertIn("WALLS_REL.concat(WALLS_EXTRA)", js)

    def test_wall_sets_by_map_complexity(self):
        simple, standard, complex_ = walls_for(0), walls_for(1), walls_for(2)
        self.assertEqual(standard, list(WALLS_REL))
        self.assertEqual(len(simple), 24)
        self.assertEqual(len(complex_), len(WALLS_REL) + 4)
        self.assertTrue(all(w in standard for w in simple))
        self.assertTrue(all(w in complex_ for w in standard))
        self.assertEqual(scaled_walls(1000), scaled_walls(1000, 1))
        self.assertEqual(walls_for(7), standard)          # unknown level falls back to the standard map
        self.assertEqual(len(scaled_walls(1500, 2)), len(complex_))
        self.assertAlmostEqual(scaled_walls(2000, 2)[-1][0], 0.63 * 2000)

    def test_every_map_is_playable(self):
        corners = [(75, 75), (925, 75), (75, 925), (925, 925)]
        for level in (0, 1, 2):
            with self.subTest(level=level):
                walls = tuple(scaled_walls(1000, level))
                for sx, sy in ITEM_SPAWNS:   # items never sit inside (or hard against) a wall
                    self.assertFalse(hits_wall(sx * 1000, sy * 1000, PLAYER_R + 2, walls), (sx, sy))
                for radius in (PLAYER_R, PLAYER_R * BOOST_SIZE):   # normal and boosted bodies
                    nav = Navigation(1000, walls, radius)
                    points = [(sx * 1000, sy * 1000) for sx, sy in ITEM_SPAWNS] + corners
                    for point in points:
                        self.assertIsNotNone(nav.route(corners[0], point), (level, radius, point))
                # Walls may never overlap the spawn corners (0.2 x 0.2 of the arena).
                for cx, cy, hx, hy, rr in walls:
                    self.assertTrue(cx - hx - rr > 200 or cy - hy - rr > 200, "wall in top-left corner zone")
                    self.assertTrue(cx - hx - rr > 200 or cy + hy + rr < 800, "wall in bottom-left corner zone")
                    self.assertTrue(cx + hx + rr < 800 or cy - hy - rr > 200, "wall in top-right corner zone")
                    self.assertTrue(cx + hx + rr < 800 or cy + hy + rr < 800, "wall in bottom-right corner zone")

    def test_spawns_are_clear_on_every_map(self):
        for level in (0, 2):
            for n in (4, 5, 8, 12, 20, 32):
                for seed in range(8):
                    g = Game([(i, f"p{i}") for i in range(n)], random.Random(seed), (1, level, 1))
                    self.assertEqual(len(g.walls), len(walls_for(level)))
                    for p in g.players.values():
                        self.assertFalse(hits_wall(p.x, p.y, PLAYER_R, g.walls), (level, n, seed))
                        self.assertTrue(PLAYER_R <= p.x <= g.side - PLAYER_R and PLAYER_R <= p.y <= g.side - PLAYER_R)

    def test_settings_validation_and_defaults(self):
        self.assertEqual(DEFAULT_SETTINGS, (1, 1, 1))
        g = Game([(i, "p") for i in range(4)])
        self.assertEqual((g.settings, g.difficulty, g.map_level, g.item_level, g.item_mult), ((1, 1, 1), 1, 1, 1, 1.0))
        for bad in ((3, 1, 1), (1, 1), (1, -1, 1), (1, 1, 1, 1), (1.5, 1, 1)):
            self.assertEqual(Game([(i, "p") for i in range(4)], settings=bad).settings, (1, 1, 1))
        self.assertTrue(game.valid_settings((0, 1, 2)))
        self.assertFalse(game.valid_settings((0, 1, 3)))
        start = Game([(i, "p") for i in range(4)], settings=(2, 0, 1)).start_message()
        k = start[3]
        floats = struct.unpack_from(f"<{k}f", start, 4)
        self.assertEqual(k, 19)
        self.assertEqual(tuple(int(v) for v in floats[16:19]), (0, 2, 1))   # map, difficulty, items

    def test_item_speed_multiplier_stacks_with_player_count_and_last_minute(self):
        for level, mult in enumerate((0.7, 1.0, 1.4)):
            for n, rate in ((5, 1), (16, 2)):
                g = Game([(i, "p") for i in range(n)], random.Random(0), (1, 1, level))
                self.assertEqual(g.item_rate, rate)           # player-count rate is untouched
                g.t = 0
                for lo, hi in ((12, 15), (6, 8)):
                    periods = [g._period(lo, hi) for _ in range(150)]
                    self.assertTrue(all(lo / (rate * mult) - 1e-9 <= x <= hi / (rate * mult) + 1e-9 for x in periods))
                g.t = game.GAME_SECONDS - 30                   # last minute: x0.7 on top
                periods = [g._period(12, 15) - g.t for _ in range(150)]
                self.assertTrue(all(12 * 0.7 / (rate * mult) - 1e-9 <= x <= 15 * 0.7 / (rate * mult) + 1e-9
                                    for x in periods))

    def test_faster_item_setting_spawns_more_items(self):
        counts = []
        for level in (0, 1, 2):
            total = 0
            for seed in range(4):
                g = Game([(i, "p") for i in range(4)], random.Random(seed), (1, 1, level))
                for _ in range(int(100 / game.DT)):
                    g.tick()
                    for _, msg in g.out:
                        total += msg[0] == S_ITEM and msg[1] == 1
                    g.out.clear()
                    g.items.clear()     # keep the map from filling so the MAX_ITEMS cap never hides the rate
            counts.append(total)
        self.assertLess(counts[0], counts[1])
        self.assertLess(counts[1], counts[2])

    def test_bot_levels_table(self):
        easy, normal, hard = BOT_LEVELS
        self.assertEqual(normal, dict(think=0.24, evade=220, red=0.05, red_range=70, shoot=350, shoot_p=1.0,
                                      chase=1.0, item=1.0, pace=1.0, trap=0.0))   # the original behaviour
        self.assertGreater(easy["think"], normal["think"])
        self.assertGreater(normal["think"], hard["think"])
        self.assertLess(easy["evade"], normal["evade"])
        self.assertLess(normal["evade"], hard["evade"])
        self.assertLess(easy["shoot"], normal["shoot"])
        self.assertLess(normal["shoot"], hard["shoot"])
        self.assertLess(easy["pace"], 1.0)
        self.assertEqual((easy["trap"], normal["trap"]), (0.0, 0.0))
        self.assertGreater(hard["trap"], 0.0)

    def test_new_bot_defaults_to_normal_and_reads_round_settings(self):
        bot = Bot("Bot_1", "127.0.0.1", 1)
        self.assertEqual((bot.difficulty, bot.cfg), (1, BOT_LEVELS[1]))
        g = Game([(i, "p") for i in range(4)], settings=(2, 2, 0))
        bot.handle(g.start_message())
        self.assertEqual((bot.difficulty, bot.map_level, bot.cfg), (2, 2, BOT_LEVELS[2]))
        self.assertEqual(len(bot.walls), len(walls_for(2)))
        g = Game([(i, "p") for i in range(4)], settings=(0, 0, 2))
        bot.handle(g.start_message())
        self.assertEqual((bot.difficulty, bot.map_level, bot.cfg), (0, 0, BOT_LEVELS[0]))
        self.assertEqual(len(bot.walls), len(walls_for(0)))

    def test_only_hard_bots_place_traps_and_only_when_useful(self):
        bot = Bot("Bot_1", "127.0.0.1", 1)
        bot.me = 0
        human = F_ALIVE
        witch = F_ALIVE | F_GHOST
        bot.players = {0: [human, 100, 100], 1: [witch, 200, 100]}
        with mock.patch("bots.random.random", return_value=0.0):
            for level in (0, 1):
                bot.cfg = BOT_LEVELS[level]
                self.assertFalse(bot.wants_trap(False, (100, 100), (200, 100), 100, 10.0))
            bot.cfg = BOT_LEVELS[2]
            self.assertTrue(bot.wants_trap(False, (100, 100), (200, 100), 100, 10.0))      # witch chasing
            self.assertFalse(bot.wants_trap(False, (100, 100), (200, 100), 40, 10.0))      # too close to bother
            self.assertFalse(bot.wants_trap(False, (100, 100), (500, 100), 400, 10.0))     # far away
            bot.trap_ready[0] = False                                                      # team cooldown
            self.assertFalse(bot.wants_trap(False, (100, 100), (200, 100), 100, 10.0))
            bot.trap_ready[0] = True
            bot.trap_due = 11.0                                                            # just placed one
            self.assertFalse(bot.wants_trap(False, (100, 100), (200, 100), 100, 10.0))
            # A witch drops one beside a red-light child; rescuers must walk onto it.
            bot.me, bot.trap_due = 1, 0.0
            bot.players = {0: [human | F_RED, 150, 100], 1: [witch, 100, 100]}
            self.assertTrue(bot.wants_trap(True, (100, 100), (150, 100), 50, 10.0))
            bot.players[0][0] = human
            self.assertFalse(bot.wants_trap(True, (100, 100), (150, 100), 50, 10.0))
        with mock.patch("bots.random.random", return_value=0.99):                          # the dice say no
            bot.cfg = BOT_LEVELS[2]
            bot.players = {0: [human, 100, 100], 1: [witch, 200, 100]}
            bot.me, bot.trap_due = 0, 0.0
            self.assertFalse(bot.wants_trap(False, (100, 100), (200, 100), 100, 10.0))

    def test_trap_ready_message_updates_bot(self):
        bot = Bot("Bot_1", "127.0.0.1", 1)
        bot.handle(bytes([S_TRAP_READY, 1, 0]))
        self.assertEqual(bot.trap_ready, [True, False])
        bot.handle(bytes([S_TRAP_READY, 1, 1]))
        self.assertEqual(bot.trap_ready, [True, True])


if __name__ == "__main__":
    unittest.main(verbosity=2)
