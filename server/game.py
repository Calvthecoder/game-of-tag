"""Rules and simulation for 線上紅綠燈 (online red-light tag).

The server owns every rule here; clients only predict their own movement.
Distances are world units: the arena is `side` x `side` with (0, 0) at the top-left.
"""
import math
import random
import struct

from protocol import (BULLET_BLACKHOLE, BULLET_BUBBLE, BULLET_FREEZE, BULLET_INK, BULLET_TORNADO,
                      F_ALIVE, F_BOOST, F_FROZEN, F_GHOST, F_INK, F_RED, F_SLOW, F_STUN,
                      MODE_EASY, MODE_HARD, MODE_NORMAL,
                      S_AMMO, S_BLACKHOLE, S_BUBBLE, S_ITEM, S_SETPOS, S_SNAP, S_START,
                      S_TORNADO, S_TRAP, S_TRAP_READY)

TICK_HZ = 60
DT = 1.0 / TICK_HZ
GAME_SECONDS = 180          # spec 2.7 (the mockups show 05:00; the written spec wins)
BASE_SIDE = 1000.0          # arena side with 4 players
UNIT_SPEED = 220.0          # world units per second for a speed value of 1.0
PLAYER_R = 24.0
BOOST_SIZE = 1.3            # spec 2.5: +30% size while boosted
ITEM_R = 20.0
BULLET_R = 9.0
BULLET_HOMING = 0.5         # spec 2.6: seconds of target tracking
BULLET_SPLIT_DELAY = 0.03   # spec 2.6: ghost bullets split after this
BULLET_LIFE = 4.0
TRAP_R = 32.0              # trap radius in world units
TRAP_ARM_TIME = 0.5         # seconds before the trap becomes active
TRAP_LIFE = 8.0             # seconds from placement until expiration
TRAP_COOLDOWN = 12.0        # shared cooldown per team, in seconds
SLOW_FACTOR = 0.75          # multiply normal speed by 0.75 (25% slower)
SLOW_DURATION = 1.5         # seconds of slow after triggering
MAX_ITEMS = 8               # not in the spec; keeps the map from filling up
MIN_PLAYERS = 4
MAX_PLAYERS = 32
ITEM_SPEED, ITEM_AMMO, ITEM_BUBBLE, ITEM_INK, ITEM_TORNADO, ITEM_BLACKHOLE = 0, 1, 2, 3, 4, 5

# Mode configuration (Easy preserves original behavior)
MODE_AMMO_CAP = {MODE_EASY: None, MODE_NORMAL: 8, MODE_HARD: 5}
MODE_MAX_ITEMS = {MODE_EASY: 8, MODE_NORMAL: 12, MODE_HARD: 16}
MODE_BULLETS = {
    MODE_EASY: (BULLET_FREEZE,),
    MODE_NORMAL: (BULLET_FREEZE, BULLET_BUBBLE),
    MODE_HARD: (BULLET_FREEZE, BULLET_BUBBLE, BULLET_INK, BULLET_TORNADO, BULLET_BLACKHOLE),
}

# Bubble Barrier (V0.2) adjustable parameters
BUBBLE_INTERVAL = 15.0      # seconds between bubble ammo spawns
BUBBLE_LIFE = 3.0           # seconds before a spawned bubble disappears
BUBBLE_SPEED_FACTOR = 0.7   # fraction of freeze bullet speed
BUBBLE_MAX_ACTIVE = 4       # max simultaneous bubbles on the arena
BUBBLE_SIZE_TILES = 1.0     # diameter in 32x32 map tiles (1.0 => radius = side / 64)

# Hard Mode adjustable parameters
INK_INTERVAL = (24.0, 30.0)
BLACKHOLE_INTERVAL = (24.0, 30.0)
BLACKHOLE_R = 72.0          # diameter 144 world units
BLACKHOLE_PULL_FACTOR = 1.0 / 3.0   # 33.3% of human base speed
BLACKHOLE_LIFE = 15.0
BLACKHOLE_MAX_ACTIVE = 2
TORNADO_INTERVAL = (9.0, 12.0)
TORNADO_SPEED_FACTOR = 1.33 # 133% of human base speed
TORNADO_LIFE = 2.0
TORNADO_R = PLAYER_R        # capture radius (adjustable)

# Walls as rounded rectangles in arena fractions: (cx, cy, half_w, half_h, round_r).
# Decomposed from the 32x32 map layout. Keep in sync with WALLS_REL in client/game.js.
WALLS_REL = [
    (0.297, 0.141, 0.010, 0.041, 0.006),
    (0.703, 0.141, 0.010, 0.041, 0.006),
    (0.422, 0.203, 0.010, 0.072, 0.006),
    (0.578, 0.203, 0.010, 0.072, 0.006),
    (0.266, 0.172, 0.010, 0.010, 0.006),
    (0.734, 0.172, 0.010, 0.010, 0.006),
    (0.172, 0.281, 0.010, 0.025, 0.006),
    (0.500, 0.266, 0.057, 0.010, 0.006),
    (0.828, 0.281, 0.010, 0.025, 0.006),
    (0.125, 0.297, 0.025, 0.010, 0.006),
    (0.391, 0.297, 0.010, 0.010, 0.006),
    (0.609, 0.297, 0.010, 0.010, 0.006),
    (0.875, 0.297, 0.025, 0.010, 0.006),
    (0.297, 0.391, 0.010, 0.010, 0.006),
    (0.703, 0.391, 0.010, 0.010, 0.006),
    (0.203, 0.422, 0.072, 0.010, 0.006),
    (0.797, 0.422, 0.072, 0.010, 0.006),
    (0.266, 0.516, 0.010, 0.072, 0.006),
    (0.734, 0.516, 0.010, 0.072, 0.006),
    (0.188, 0.578, 0.057, 0.010, 0.006),
    (0.812, 0.578, 0.057, 0.010, 0.006),
    (0.297, 0.609, 0.010, 0.010, 0.006),
    (0.703, 0.609, 0.010, 0.010, 0.006),
    (0.141, 0.703, 0.041, 0.010, 0.006),
    (0.391, 0.703, 0.010, 0.010, 0.006),
    (0.609, 0.703, 0.010, 0.010, 0.006),
    (0.859, 0.703, 0.041, 0.010, 0.006),
    (0.172, 0.734, 0.010, 0.010, 0.006),
    (0.500, 0.734, 0.088, 0.010, 0.006),
    (0.828, 0.734, 0.010, 0.010, 0.006),
    (0.422, 0.812, 0.010, 0.057, 0.006),
    (0.578, 0.812, 0.010, 0.057, 0.006),
    (0.281, 0.828, 0.025, 0.010, 0.006),
    (0.719, 0.828, 0.025, 0.010, 0.006),
    (0.297, 0.875, 0.010, 0.025, 0.006),
    (0.703, 0.875, 0.010, 0.025, 0.006),
]

# Fixed item spawn points in arena fractions, matching the yellow tiles in the 32x32 map.
ITEM_SPAWNS = [
    (0.2969, 0.0469), (0.7031, 0.0469),
    (0.1406, 0.1406), (0.3594, 0.1406), (0.5000, 0.1406), (0.6406, 0.1406), (0.8594, 0.1406),
    (0.2656, 0.2656), (0.7344, 0.2656),
    (0.0469, 0.2969), (0.9531, 0.2969),
    (0.1406, 0.3594), (0.8594, 0.3594),
    (0.3906, 0.3906), (0.6094, 0.3906),
    (0.1406, 0.5000), (0.5000, 0.5000), (0.8594, 0.5000),
    (0.3906, 0.6094), (0.6094, 0.6094),
    (0.1406, 0.6406), (0.8594, 0.6406),
    (0.0469, 0.7031), (0.9531, 0.7031),
    (0.2656, 0.7344), (0.7344, 0.7344),
    (0.1406, 0.8594), (0.3594, 0.8594), (0.5000, 0.8594), (0.6406, 0.8594), (0.8594, 0.8594),
    (0.2969, 0.9531), (0.7031, 0.9531),
]

# (K = base-speed bias, L = item bias) per player count, copied from 遊戲數據.xlsx.
# 17-21 and the "22+" row all use (1.03, 2.0).
_SHEET_KL = {
    4: (1.2501, 4.0), 5: (1.2501, 2.3), 6: (1.06, 2.0), 7: (1.06, 1.8), 8: (1.03, 1.6),
    9: (1.03, 1.5), 10: (1.06, 2.0), 11: (1.03, 2.0), 12: (1.03, 1.9), 13: (1.03, 1.85),
    14: (1.03, 1.8), 15: (1.03, 1.75), 16: (1.06, 2.0),
}


def balance(n):
    """Speeds and durations for n players, using the spreadsheet's formulas."""
    k, l = _SHEET_KL.get(n, (1.03, 2.0))
    human_boost_speed = 1 + 2.1 / (1 + 4 / l) + (k - 1)
    ghost_boost_speed = 1 + 1.4 / l
    human_freeze = 1 + 2 / l
    ghost_freeze = 6 / (1 + 4 / l)
    return {
        "human_speed": k,
        "ghost_speed": 1.0,
        "human_freeze": human_freeze,
        "ghost_freeze": ghost_freeze,
        "human_boost_speed": human_boost_speed,
        "human_boost_time": human_freeze / (human_boost_speed - 1) * k * ((6 + l) / 8),
        "ghost_boost_speed": ghost_boost_speed,
        "ghost_boost_time": ghost_freeze / (ghost_boost_speed - 1),
        "human_ink": 3 + 6 / l,
        "ghost_ink": 18 / (1 + 4 / l),
        "tornado_stun": 3 / (1 + 4 / l),
    }


def ghost_count(n):
    return 1 + max(0, n - 3) // 6           # spec 2.2


def arena_side(n):
    return BASE_SIDE * math.sqrt(1 + 0.2 * max(0, n - 4))   # spec 2.12: +20% area per extra player


def scaled_walls(side):
    return [tuple(v * side for v in w) for w in WALLS_REL]


def push_out(x, y, r, walls, side, bubbles=()):
    """Move a circle out of every wall, active bubble, and back inside the arena."""
    for cx, cy, hx, hy, rr in walls:
        qx = min(max(x, cx - hx), cx + hx)
        qy = min(max(y, cy - hy), cy + hy)
        dx, dy = x - qx, y - qy
        m = r + rr
        d2 = dx * dx + dy * dy
        if d2 >= m * m:
            continue
        if d2 > 1e-12:
            d = math.sqrt(d2)
            x, y = qx + dx / d * m, qy + dy / d * m
        elif hx - abs(x - cx) < hy - abs(y - cy):   # centre inside the core: leave along the shallow axis
            x = cx + math.copysign(hx + m, x - cx)
        else:
            y = cy + math.copysign(hy + m, y - cy)
    for b in bubbles:
        dx, dy = x - b.x, y - b.y
        m = r + b.r
        d2 = dx * dx + dy * dy
        if d2 >= m * m:
            continue
        if d2 > 1e-12:
            d = math.sqrt(d2)
            x, y = b.x + dx / d * m, b.y + dy / d * m
        else:
            x = b.x + m
    if bubbles:
        # Re-check static walls so a bubble never pushes a player into a wall.
        for cx, cy, hx, hy, rr in walls:
            qx = min(max(x, cx - hx), cx + hx)
            qy = min(max(y, cy - hy), cy + hy)
            dx, dy = x - qx, y - qy
            m = r + rr
            d2 = dx * dx + dy * dy
            if d2 < m * m:
                if d2 > 1e-12:
                    d = math.sqrt(d2)
                    x, y = qx + dx / d * m, qy + dy / d * m
                elif hx - abs(x - cx) < hy - abs(y - cy):
                    x = cx + math.copysign(hx + m, x - cx)
                else:
                    y = cy + math.copysign(hy + m, y - cy)
    return min(max(x, r), side - r), min(max(y, r), side - r)


def hits_wall(x, y, r, walls, bubbles=()):
    for cx, cy, hx, hy, rr in walls:
        dx = x - min(max(x, cx - hx), cx + hx)
        dy = y - min(max(y, cy - hy), cy + hy)
        if dx * dx + dy * dy < (r + rr) ** 2:
            return True
    for b in bubbles:
        if (x - b.x) ** 2 + (y - b.y) ** 2 < (r + b.r) ** 2:
            return True
    return False


def _split(k, m):
    return [k // m + (1 if i < k % m else 0) for i in range(m)]


class Player:
    def __init__(self, pid, name):
        self.id = pid
        self.name = name
        self.ghost = False
        self.alive = True
        self.red = False
        self.frozen_until = 0.0
        self.boost_until = 0.0
        self.slow_until = 0.0  # game time at which slow expires
        self.ink_until = 0.0   # game time at which ink overlay expires
        self.stun_until = 0.0  # game time at which tornado stun expires
        self.ammo_counts = {
            BULLET_FREEZE: 0, BULLET_BUBBLE: 0, BULLET_INK: 0,
            BULLET_TORNADO: 0, BULLET_BLACKHOLE: 0,
        }
        self.x = self.y = 0.0
        self.face = (0.0, -1.0)
        self.allow = 0.0          # movement budget (world units) for validating client positions
        self.sent = None          # last (flags, qx, qy) broadcast, for delta snapshots
        self.corrected_at = -1.0

    @property
    def ammo(self):
        return sum(self.ammo_counts.values())

    @ammo.setter
    def ammo(self, value):
        self.ammo_counts[BULLET_FREEZE] = max(0, int(value))


class Bullet:
    def __init__(self, bid, ghost, x, y, vx, vy, target, home_until, die_at, kind=BULLET_FREEZE):
        self.id = bid
        self.ghost = ghost
        self.kind = kind
        self.x, self.y, self.vx, self.vy = x, y, vx, vy
        self.target = target
        self.home_until = home_until
        self.die_at = die_at
        self.split = 0
        self.split_at = 0.0


class Bubble:
    """Temporary circular solid barrier spawned by Bubble Barrier bullets."""
    def __init__(self, bid, x, y, r, die_at):
        self.id = bid
        self.x, self.y, self.r = x, y, r
        self.die_at = die_at


class BlackHole:
    """Witch-only area hazard that pulls non-red, non-boosted humans inward."""
    def __init__(self, bid, x, y, r, die_at):
        self.id = bid
        self.x, self.y, self.r = x, y, r
        self.die_at = die_at


class Tornado:
    """Human-only straight-line vortex that carries non-boosted witches and stuns them."""
    def __init__(self, tid, x, y, vx, vy, r, die_at):
        self.id = tid
        self.x, self.y, self.vx, self.vy = x, y, vx, vy
        self.r = r
        self.die_at = die_at
        self.captured = set()

class Trap:
    """A single-use area hazard; its team is also its wire ID (0 or 1)."""
    def __init__(self, ghost, x, y, t):
        self.ghost = ghost
        self.x, self.y = x, y
        self.arm_at = t + TRAP_ARM_TIME  # first active game time
        self.die_at = t + TRAP_LIFE      # expiration game time
      
class Game:
    def __init__(self, members, rng=random, mode=MODE_EASY):
        """members: list of (player id, name)."""
        n = len(members)
        self.rng = rng
        self.mode = mode
        self.ammo_cap = MODE_AMMO_CAP.get(mode)
        self.max_items = MODE_MAX_ITEMS.get(mode, MAX_ITEMS)
        self.bal = balance(n)
        self.side = arena_side(n)
        self.walls = scaled_walls(self.side)
        self.bubble_r = self.side / 32.0 * BUBBLE_SIZE_TILES * 0.5
        self.players = {pid: Player(pid, name) for pid, name in members}
        for pid in rng.sample(list(self.players), ghost_count(n)):
            self.players[pid].ghost = True
        self._spawn_players()
        self.item_rate = max(1.0, 1 + (n - 8) / 8)   # spec 2.11
        self.bullet_speed = 2 * self.bal["human_speed"] * UNIT_SPEED
        self.t = 0.0
        self.items = {}           # id -> (type, x, y)
        self.bullets = []
        self.bubbles = {}         # id -> Bubble (insertion order = oldest first)
        self.blackholes = {}      # id -> BlackHole (insertion order = oldest first)
        self.tornados = []        # list of active Tornado
        self.traps = {}           # bool team -> Trap (at most one per team)
        self.trap_cd_until = {False: 0.0, True: 0.0}  # humans, ghosts -> next ready time
        self._item_id = 0
        self._bullet_id = 0
        self._bubble_id = 0
        self._bh_id = 0
        self._tornado_id = 0
        self._had_bullets = False
        self._had_tornados = False
        self.next_speed = self._period(12, 15)
        self.next_ammo = self._period(6, 8)
        self.next_bubble = self._period(BUBBLE_INTERVAL, BUBBLE_INTERVAL) if mode != MODE_EASY else 1e9
        self.next_ink = self._period(*INK_INTERVAL) if mode == MODE_HARD else 1e9
        self.next_blackhole = self._period(*BLACKHOLE_INTERVAL) if mode == MODE_HARD else 1e9
        self.next_tornado = self._period(*TORNADO_INTERVAL) if mode == MODE_HARD else 1e9
        self.out = []             # (player id or None for everyone, payload) waiting to be sent
        self.winner = None        # 1 = ghosts, 0 = humans

    # ---- helpers -------------------------------------------------------------------------

    def q(self, v):
        return max(0, min(65535, round(v / self.side * 65535)))

    def unq(self, v):
        return v / 65535 * self.side

    def boosted(self, p):
        return p.boost_until > self.t

    def frozen(self, p):
        return p.frozen_until > self.t
      
    def slowed(self, p):
        """Boosted or eliminated players are never slowed."""
        return p.alive and p.slow_until > self.t and not self.boosted(p)

    def inked(self, p):
        return p.alive and p.ink_until > self.t and not self.boosted(p)

    def stunned(self, p):
        return p.alive and p.stun_until > self.t and not self.boosted(p)
      
    def radius(self, p):
        return PLAYER_R * (BOOST_SIZE if self.boosted(p) else 1)

    def speed(self, p, grace=0.0):
        """grace: keep counting a boost that ended this many seconds ago (the client hears late)."""
        b = self.bal
        # Active boost overrides slow; expired-boost grace must not override slow.
        if self.boosted(p):
            v = b["ghost_boost_speed"] if p.ghost else b["human_boost_speed"]
        elif self.slowed(p):
            v = (b["ghost_speed"] if p.ghost else b["human_speed"]) * SLOW_FACTOR
        elif p.boost_until + grace > self.t:
            v = b["ghost_boost_speed"] if p.ghost else b["human_boost_speed"]
        else:
            v = b["ghost_speed"] if p.ghost else b["human_speed"]
        return v * UNIT_SPEED

    def flags(self, p):
        return ((F_GHOST if p.ghost else 0) | (F_ALIVE if p.alive else 0) | (F_RED if p.red else 0)
                | (F_FROZEN if self.frozen(p) else 0) | (F_BOOST if self.boosted(p) else 0)
                | (F_SLOW if self.slowed(p) else 0) | (F_INK if self.inked(p) else 0)
                | (F_STUN if self.stunned(p) else 0))

    def _touching(self, a, b):
        r = self.radius(a) + self.radius(b)
        return (a.x - b.x) ** 2 + (a.y - b.y) ** 2 < r * r

    def _period(self, lo, hi):
        p = self.rng.uniform(lo, hi)
        if GAME_SECONDS - self.t <= 60:   # spec 2.7: last minute spawns 30% faster
            p *= 0.7
        return self.t + p / self.item_rate

    def _correct(self, p, force=False):
        """Tell a client where the server thinks it is (rate-limited unless forced)."""
        if force or self.t - p.corrected_at >= 0.1:
            p.corrected_at = self.t
            self.out.append((p.id, struct.pack("<BHH", S_SETPOS, self.q(p.x), self.q(p.y))))

    def _spawn_players(self):
        """Spec 2.4: corners never mix teams, ghosts use at most 2 corners, counts stay balanced."""
        ghosts = [p for p in self.players.values() if p.ghost]
        humans = [p for p in self.players.values() if not p.ghost]
        self.rng.shuffle(ghosts)
        self.rng.shuffle(humans)
        options = []
        for gc in (1, 2):
            if gc <= len(ghosts):
                counts = _split(len(ghosts), gc) + _split(len(humans), 4 - gc)
                options.append((max(counts) - min(counts), self.rng.random(), gc))
        gc = min(options)[2]
        groups = [ghosts[i::gc] for i in range(gc)] + [humans[i::4 - gc] for i in range(4 - gc)]
        corners = [0, 1, 2, 3]
        self.rng.shuffle(corners)
        margin = 0.075 * self.side
        step = 2.6 * PLAYER_R
        for corner, group in zip(corners, groups):
            ix = 1 if corner & 1 == 0 else -1
            iy = 1 if corner & 2 == 0 else -1
            bx = margin if ix > 0 else self.side - margin
            by = margin if iy > 0 else self.side - margin
            for i, p in enumerate(group):
                p.x = bx + ix * (i % 3) * step
                p.y = by + iy * (i // 3) * step
                p.face = (ix * 0.7071, iy * 0.7071)

    # ---- client actions ------------------------------------------------------------------

    def move(self, pid, x, y):
        p = self.players.get(pid)
        if p is None:
            return
        if not p.alive or p.red or self.frozen(p) or self.stunned(p):
            self._correct(p)
            return
        dx, dy = x - p.x, y - p.y
        dist = math.hypot(dx, dy)
        if dist < 1e-3:
            return
        p.face = (dx / dist, dy / dist)
        ok = dist <= p.allow + 0.5
        if not ok:   # faster than allowed: only move as far as the budget allows
            dx, dy = p.face[0] * p.allow, p.face[1] * p.allow
        p.allow = max(0.0, p.allow - dist)
        steps = int(math.hypot(dx, dy) / PLAYER_R) + 1   # sub-steps so a burst can't tunnel through a wall
        r = PLAYER_R   # base size: a client that hasn't heard about its boost yet must not be corrected
        active_bubbles = () if self.boosted(p) else tuple(self.bubbles.values())
        for _ in range(steps):
            old_x, old_y = p.x, p.y
            p.x, p.y = push_out(p.x + dx / steps, p.y + dy / steps, r, self.walls, self.side, active_bubbles)
            if self.boosted(p):
                self._break_bubbles(p)
            # Check the entire accepted sub-step, not only the final packet position.
            # Stop the remaining pre-slow movement budget on a hit.
            if self._try_trap(p, old_x, old_y):
                return
        if not ok or abs(p.x - x) > 1 or abs(p.y - y) > 1:
                self._correct(p)
    def red_light(self, pid):
        p = self.players.get(pid)
        if p and not p.ghost and p.alive and not p.red:
            p.red = True

    def _send_ammo(self, p):
        if self.mode == MODE_EASY:
            self.out.append((p.id, struct.pack("<BB", S_AMMO, min(255, p.ammo))))
        else:
            special = p.ammo_counts[BULLET_BLACKHOLE if p.ghost else BULLET_TORNADO]
            self.out.append((p.id, struct.pack(
                "<BBBBBBB", S_AMMO, min(255, p.ammo), self.ammo_cap or 0,
                p.ammo_counts[BULLET_FREEZE], p.ammo_counts[BULLET_BUBBLE],
                p.ammo_counts[BULLET_INK], special)))

    def shoot(self, pid, kind=BULLET_FREEZE):
        p = self.players.get(pid)
        if p is None or not p.alive or self.stunned(p) or kind not in MODE_BULLETS.get(self.mode, (BULLET_FREEZE,)):
            return
        if p.ammo_counts.get(kind, 0) <= 0:
            return
        if kind == BULLET_TORNADO and p.ghost:
            return
        if kind == BULLET_BLACKHOLE and not p.ghost:
            return
        p.ammo_counts[kind] -= 1
        self._send_ammo(p)
        if kind == BULLET_BUBBLE:
            vx, vy = p.face
            b = self._new_bullet(p.ghost, p.x, p.y, vx, vy, None, home_until=0.0,
                                 kind=BULLET_BUBBLE, speed=self.bullet_speed * BUBBLE_SPEED_FACTOR)
            self.bullets.append(b)
            return
        if kind == BULLET_BLACKHOLE:
            self._spawn_blackhole(p.x, p.y)
            return
        if kind == BULLET_TORNADO:
            self._spawn_tornado(p)
            return
        targets = self._targets(p.ghost, p.x, p.y)
        vx, vy = p.face
        if targets:
            vx, vy = self._dir_to(p.x, p.y, targets[0])
        b = self._new_bullet(p.ghost, p.x, p.y, vx, vy, targets[0].id if targets else None, kind=kind)
        if p.ghost:
            if kind == BULLET_INK:
                b.split = 3
            else:
                humans = sum(1 for h in self.players.values() if not h.ghost and h.alive)
                ghosts = sum(1 for g in self.players.values() if g.ghost and g.alive)
                b.split = 4 if humans >= 5 * ghosts else 3
            b.split_at = self.t + BULLET_SPLIT_DELAY
        self.bullets.append(b)
    def place_trap(self, pid):
        """Validate a one-byte request; use only the server-known position (Easy Mode only)."""
        if self.mode != MODE_EASY:
            return
        p = self.players.get(pid)
        if self.winner is not None or p is None or not p.alive or p.red or self.frozen(p):
            return
        team = p.ghost  # False = humans, True = ghosts
        if team in self.traps or self.t < self.trap_cd_until[team]:
            return

        # Keep the entire visible trap inside the arena and outside walls.
        if not (TRAP_R <= p.x <= self.side - TRAP_R and TRAP_R <= p.y <= self.side - TRAP_R):
            return
        if hits_wall(p.x, p.y, TRAP_R, self.walls):
            return

        self.traps[team] = Trap(team, p.x, p.y, self.t)
        self.trap_cd_until[team] = self.t + TRAP_COOLDOWN

        # Broadcast the 7-byte spawn packet and the team cooldown state.
        self.out.append((None, struct.pack("<BBBHH", S_TRAP, 1, int(team), self.q(p.x), self.q(p.y))))
        self.out.append((None, bytes([S_TRAP_READY, int(team), 0])))

    def _remove_trap(self, team):
        """Remove a trap once and broadcast its team ID."""
        if self.traps.pop(team, None) is not None:
            self.out.append((None, bytes([S_TRAP, 0, int(team)])))

    def _try_trap(self, p, old_x=None, old_y=None):
        """Test the enemy trap against a point or the accepted movement segment."""
        if self.mode != MODE_EASY or self.winner is not None or not p.alive or p.red or self.frozen(p) or self.boosted(p) or self.slowed(p):
            return False

        team = not p.ghost  # only enemy traps can trigger
        trap = self.traps.get(team)
        if trap is None or not trap.arm_at <= self.t < trap.die_at:
            return False

        if old_x is None:
            old_x, old_y = p.x, p.y

        dx, dy = p.x - old_x, p.y - old_y
        d2 = dx * dx + dy * dy

        # Project the trap center onto the accepted movement segment.
        u = min(1.0, max(0.0, ((trap.x - old_x) * dx + (trap.y - old_y) * dy) / d2)) if d2 else 0.0

        if (old_x + u * dx - trap.x) ** 2 + (old_y + u * dy - trap.y) ** 2 > (TRAP_R + self.radius(p)) ** 2:
            return False

        p.slow_until = self.t + SLOW_DURATION
        p.allow = 0.0  # discard any movement budget earned at the old speed
        self._remove_trap(team)
        self._correct(p, force=True)
        return True

    def _update_traps(self):
        """Expire traps, test stationary players and announce finished cooldowns."""
        if self.mode != MODE_EASY:
            return
        for team, trap in list(self.traps.items()):
            if self.t >= trap.die_at:
                self._remove_trap(team)

        for p in self.players.values():
            self._try_trap(p)

        for team, ready_at in self.trap_cd_until.items():
            if ready_at and self.t >= ready_at:
                self.trap_cd_until[team] = 0.0
                self.out.append((None, bytes([S_TRAP_READY, int(team), 1])))
    def remove(self, pid):
        self.players.pop(pid, None)

    # ---- bullets -------------------------------------------------------------------------

    def _targets(self, shooter_ghost, x, y):
        """Enemies that can be locked on (alive, not in red light), nearest first."""
        enemies = [p for p in self.players.values() if p.ghost != shooter_ghost and p.alive and not p.red]
        enemies.sort(key=lambda p: (p.x - x) ** 2 + (p.y - y) ** 2)
        return enemies

    @staticmethod
    def _dir_to(x, y, p):
        dx, dy = p.x - x, p.y - y
        d = math.hypot(dx, dy) or 1.0
        return dx / d, dy / d

    def _new_bullet(self, ghost, x, y, dx, dy, target, home_until=None, kind=BULLET_FREEZE, speed=None):
        self._bullet_id = (self._bullet_id + 1) & 0x7F
        s = self.bullet_speed if speed is None else speed
        return Bullet(self._bullet_id, ghost, x, y, dx * s, dy * s, target,
                      self.t + BULLET_HOMING if home_until is None else home_until, self.t + BULLET_LIFE, kind=kind)

    def _split_bullet(self, b):
        """Ghost bullets split into 3 (or 4), each locking onto a different target."""
        targets = self._targets(b.ghost, b.x, b.y)[:b.split]
        base = math.atan2(b.vy, b.vx)
        parts = []
        for i in range(b.split):
            if i < len(targets):
                dx, dy = self._dir_to(b.x, b.y, targets[i])
                target = targets[i].id
            else:   # not enough targets: fan out in straight lines
                a = base + (i - (b.split - 1) / 2) * 0.35
                dx, dy, target = math.cos(a), math.sin(a), None
            nb = self._new_bullet(b.ghost, b.x, b.y, dx, dy, target, b.home_until, kind=b.kind)
            nb.die_at = b.die_at
            parts.append(nb)
        return parts

    def _remove_bubble(self, bid):
        if self.bubbles.pop(bid, None) is not None:
            self.out.append((None, struct.pack("<BBB", S_BUBBLE, 0, bid)))

    def _break_bubbles(self, p):
        pr = self.radius(p)
        for bid, bb in list(self.bubbles.items()):
            if (p.x - bb.x) ** 2 + (p.y - bb.y) ** 2 < (pr + bb.r) ** 2:
                self._remove_bubble(bid)

    def _spawn_bubble(self, hit, b):
        dx, dy = b.x - hit.x, b.y - hit.y
        d = math.hypot(dx, dy)
        if d < 1e-6:
            dx, dy = -b.vx, -b.vy
            d = math.hypot(dx, dy) or 1.0
        nx, ny = dx / d, dy / d
        bx = hit.x + nx * (PLAYER_R + self.bubble_r + 1.0)
        by = hit.y + ny * (PLAYER_R + self.bubble_r + 1.0)
        bx, by = push_out(bx, by, self.bubble_r, self.walls, self.side)
        while len(self.bubbles) >= BUBBLE_MAX_ACTIVE:
            oldest = next(iter(self.bubbles))
            self._remove_bubble(oldest)
        while self._bubble_id in self.bubbles:
            self._bubble_id = (self._bubble_id + 1) & 0xFF
        bid = self._bubble_id
        self._bubble_id = (self._bubble_id + 1) & 0xFF
        bb = Bubble(bid, bx, by, self.bubble_r, self.t + BUBBLE_LIFE)
        self.bubbles[bid] = bb
        self.out.append((None, struct.pack("<BBBHH", S_BUBBLE, 1, bid, self.q(bx), self.q(by))))
        # If pushing out of a wall moved the bubble onto a non-boosted player, separate them cleanly.
        for p in self.players.values():
            if p.alive and not self.boosted(p):
                px, py = push_out(p.x, p.y, PLAYER_R, self.walls, self.side, (bb,))
                if abs(px - p.x) > 1e-3 or abs(py - p.y) > 1e-3:
                    p.x, p.y = px, py
                    self._correct(p, force=True)

    def _update_bubbles_state(self):
        for bid, bb in list(self.bubbles.items()):
            if self.t >= bb.die_at:
                self._remove_bubble(bid)
        for p in self.players.values():
            if p.alive and self.boosted(p):
                self._break_bubbles(p)

    def _remove_blackhole(self, bid):
        if self.blackholes.pop(bid, None) is not None:
            self.out.append((None, struct.pack("<BBB", S_BLACKHOLE, 0, bid)))

    def _spawn_blackhole(self, x, y):
        while len(self.blackholes) >= BLACKHOLE_MAX_ACTIVE:
            oldest = next(iter(self.blackholes))
            self._remove_blackhole(oldest)
        while self._bh_id in self.blackholes:
            self._bh_id = (self._bh_id + 1) & 0xFF
        bid = self._bh_id
        self._bh_id = (self._bh_id + 1) & 0xFF
        self.blackholes[bid] = BlackHole(bid, x, y, BLACKHOLE_R, self.t + BLACKHOLE_LIFE)
        self.out.append((None, struct.pack("<BBBHH", S_BLACKHOLE, 1, bid, self.q(x), self.q(y))))

    def _update_blackholes(self):
        for bid, bh in list(self.blackholes.items()):
            if self.t >= bh.die_at:
                self._remove_blackhole(bid)
        if not self.blackholes:
            return
        pull_step = self.bal["human_speed"] * UNIT_SPEED * BLACKHOLE_PULL_FACTOR * DT
        active_bubbles = tuple(self.bubbles.values())
        for bh in self.blackholes.values():
            for p in self.players.values():
                if p.ghost or not p.alive or p.red or self.boosted(p):
                    continue
                dx, dy = bh.x - p.x, bh.y - p.y
                d = math.hypot(dx, dy)
                if 1e-3 < d <= bh.r:
                    step = min(d, pull_step)
                    nx, ny = push_out(p.x + dx / d * step, p.y + dy / d * step,
                                      PLAYER_R, self.walls, self.side, active_bubbles)
                    if abs(nx - p.x) > 1e-4 or abs(ny - p.y) > 1e-4:
                        p.x, p.y = nx, ny
                        self._correct(p)

    def _spawn_tornado(self, shooter):
        targets = self._targets(False, shooter.x, shooter.y)
        dx, dy = self._dir_to(shooter.x, shooter.y, targets[0]) if targets else shooter.face
        spd = self.bal["human_speed"] * UNIT_SPEED * TORNADO_SPEED_FACTOR
        self._tornado_id = (self._tornado_id + 1) & 0xFF
        self.tornados.append(Tornado(
            self._tornado_id, shooter.x, shooter.y, dx * spd, dy * spd, TORNADO_R, self.t + TORNADO_LIFE))

    def _update_tornados(self):
        t = self.t
        active_bubbles = tuple(self.bubbles.values())
        surviving = []
        for tr in self.tornados:
            tr.x += tr.vx * DT
            tr.y += tr.vy * DT
            if (t >= tr.die_at
                    or not (tr.r < tr.x < self.side - tr.r and tr.r < tr.y < self.side - tr.r)
                    or hits_wall(tr.x, tr.y, tr.r, self.walls, active_bubbles)):
                for pid in tr.captured:
                    wp = self.players.get(pid)
                    if wp and wp.alive:
                        self._correct(wp, force=True)
                continue
            for p in self.players.values():
                if not p.ghost or not p.alive or self.boosted(p):
                    tr.captured.discard(p.id)
                    continue
                if p.id not in tr.captured:
                    r = tr.r + self.radius(p)
                    if (p.x - tr.x) ** 2 + (p.y - tr.y) ** 2 < r * r:
                        tr.captured.add(p.id)
                        self._correct(p, force=True)
                if p.id in tr.captured:
                    p.x, p.y = push_out(tr.x, tr.y, PLAYER_R, self.walls, self.side, active_bubbles)
                    p.stun_until = t + self.bal["tornado_stun"]
                    self._correct(p)
            surviving.append(tr)
        self.tornados = surviving
        if self.tornados or self._had_tornados:
            self._had_tornados = bool(self.tornados)
            ts = self.tornados[:255]
            self.out.append((None, struct.pack("<BB", S_TORNADO, len(ts)) + b"".join(
                struct.pack("<BHH", tr.id, self.q(tr.x), self.q(tr.y)) for tr in ts)))

    def _update_bullets(self):
        t = self.t
        pending = []
        for b in self.bullets:
            if b.split and t >= b.split_at:
                pending.extend(self._split_bullet(b))
            else:
                pending.append(b)
        self.bullets = []
        s = self.bullet_speed
        active_bubbles = tuple(self.bubbles.values())
        for b in pending:
            if b.target is not None and t < b.home_until:
                tp = self.players.get(b.target)
                if tp and tp.alive and not tp.red:
                    dx, dy = self._dir_to(b.x, b.y, tp)
                    b.vx, b.vy = dx * s, dy * s
            b.x += b.vx * DT
            b.y += b.vy * DT
            if (t >= b.die_at or not (0 < b.x < self.side and 0 < b.y < self.side)
                    or hits_wall(b.x, b.y, BULLET_R, self.walls, active_bubbles)):
                continue
            hit = None
            for p in self.players.values():
                # already-frozen players don't soak up the other pieces of a split shot
                if p.ghost != b.ghost and p.alive and not p.red and not self.frozen(p):
                    r = BULLET_R + self.radius(p)
                    if (p.x - b.x) ** 2 + (p.y - b.y) ** 2 < r * r:
                        hit = p
                        break
            if hit is None:
                self.bullets.append(b)
            elif not self.boosted(hit):   # spec 2.5: boosted players are immune
                if b.kind == BULLET_BUBBLE:
                    self._spawn_bubble(hit, b)
                    active_bubbles = tuple(self.bubbles.values())
                elif b.kind == BULLET_INK:
                    hit.ink_until = t + (self.bal["ghost_ink"] if hit.ghost else self.bal["human_ink"])
                else:
                    hit.frozen_until = t + (self.bal["ghost_freeze"] if hit.ghost else self.bal["human_freeze"])
                    self._correct(hit, force=True)

    # ---- items ---------------------------------------------------------------------------

    def _add_item(self, kind):
        if len(self.items) >= self.max_items:
            return
        candidates = [(rx * self.side, ry * self.side) for rx, ry in ITEM_SPAWNS]
        self.rng.shuffle(candidates)
        for x, y in candidates:
            if any((ix - x) ** 2 + (iy - y) ** 2 < (ITEM_R * 2) ** 2 for _, ix, iy in self.items.values()):
                continue
            if any((p.x - x) ** 2 + (p.y - y) ** 2 < (PLAYER_R * 4) ** 2 for p in self.players.values() if p.alive):
                continue
            while self._item_id in self.items:
                self._item_id = (self._item_id + 1) & 0xFF
            iid = self._item_id
            self._item_id = (self._item_id + 1) & 0xFF
            self.items[iid] = (kind, x, y)
            self.out.append((None, struct.pack("<BBBBHH", S_ITEM, 1, iid, kind, self.q(x), self.q(y))))
            return

    def _pickups(self):
        for iid, (kind, x, y) in list(self.items.items()):
            for p in self.players.values():
                r = ITEM_R + self.radius(p)
                if p.alive and not p.red and not self.stunned(p) and (p.x - x) ** 2 + (p.y - y) ** 2 < r * r:
                    if kind != ITEM_SPEED and self.ammo_cap is not None and p.ammo >= self.ammo_cap:
                        # Enemy-exclusive items can still be cleared by the opposing team without using ammo slots.
                        if not ((kind == ITEM_BLACKHOLE and not p.ghost) or (kind == ITEM_TORNADO and p.ghost)):
                            continue
                    del self.items[iid]
                    self.out.append((None, struct.pack("<BBB", S_ITEM, 0, iid)))
                    if kind == ITEM_SPEED:
                        p.boost_until = self.t + (self.bal["ghost_boost_time"] if p.ghost else self.bal["human_boost_time"])
                        p.slow_until = 0.0  # a speed boost immediately clears slow
                        p.ink_until = 0.0
                        p.stun_until = 0.0
                        self._break_bubbles(p)
                    elif kind == ITEM_BUBBLE:
                        p.ammo_counts[BULLET_BUBBLE] = min(255, p.ammo_counts[BULLET_BUBBLE] + 1)
                        self._send_ammo(p)
                    elif kind == ITEM_INK:
                        p.ammo_counts[BULLET_INK] = min(255, p.ammo_counts[BULLET_INK] + 1)
                        self._send_ammo(p)
                    elif kind == ITEM_BLACKHOLE:
                        if p.ghost:
                            p.ammo_counts[BULLET_BLACKHOLE] = min(255, p.ammo_counts[BULLET_BLACKHOLE] + 1)
                            self._send_ammo(p)
                    elif kind == ITEM_TORNADO:
                        if not p.ghost:
                            p.ammo_counts[BULLET_TORNADO] = min(255, p.ammo_counts[BULLET_TORNADO] + 1)
                            self._send_ammo(p)
                    else:
                        p.ammo_counts[BULLET_FREEZE] = min(255, p.ammo_counts[BULLET_FREEZE] + 1)
                        self._send_ammo(p)
                    break

    # ---- main tick -----------------------------------------------------------------------

    def tick(self):
        if self.winner is not None:
            return
        self.t += DT
        for p in self.players.values():
            if p.alive:
                v = self.speed(p, grace=0.3)
                p.allow = min(p.allow + v * DT, v * 0.5)   # tolerate up to 0.5 s of bunched-up packets
        if self.t >= self.next_speed:
            self._add_item(ITEM_SPEED)
            self.next_speed = self._period(12, 15)
        if self.t >= self.next_ammo:
            self._add_item(ITEM_AMMO)
            self.next_ammo = self._period(6, 8)
        if self.mode != MODE_EASY and self.t >= self.next_bubble:
            self._add_item(ITEM_BUBBLE)
            self.next_bubble = self._period(BUBBLE_INTERVAL, BUBBLE_INTERVAL)
        if self.mode == MODE_HARD and self.t >= self.next_ink:
            self._add_item(ITEM_INK)
            self.next_ink = self._period(*INK_INTERVAL)
        if self.mode == MODE_HARD and self.t >= self.next_blackhole:
            self._add_item(ITEM_BLACKHOLE)
            self.next_blackhole = self._period(*BLACKHOLE_INTERVAL)
        if self.mode == MODE_HARD and self.t >= self.next_tornado:
            self._add_item(ITEM_TORNADO)
            self.next_tornado = self._period(*TORNADO_INTERVAL)
        self._update_bubbles_state()
        self._update_blackholes()
        self._update_tornados()
        self._update_bullets()
        self._pickups()
        self._update_traps()  # check traps after item pickups, before tag contacts
        self._touches()
        self._check_win()

    def _touches(self):
        ps = list(self.players.values())
        ghosts = [g for g in ps if g.ghost and g.alive and not self.frozen(g) and not self.stunned(g)]
        humans = [h for h in ps if not h.ghost and h.alive]
        for h in humans:   # spec 2.8: red light protects from ghosts
            if not h.red and any(self._touching(g, h) for g in ghosts):
                h.alive = False
        free = [h for h in humans if h.alive and not h.red]
        for h in humans:   # a free human touching a red-light human releases them
            if h.red and any(self._touching(h, f) for f in free):
                h.red = False

    def _check_win(self):
        humans = [h for h in self.players.values() if not h.ghost and h.alive]
        if not any(g.ghost for g in self.players.values()):
            self.winner = 0   # every ghost left the game
        elif all(h.red for h in humans):
            self.winner = 1   # spec 2.9: everyone caught or frozen in red light
        elif self.t >= GAME_SECONDS:
            self.winner = 0   # spec 2.10

    # ---- messages ------------------------------------------------------------------------

    def _player_entry(self, p):
        p.sent = (self.flags(p), self.q(p.x), self.q(p.y))
        return struct.pack("<BBHH", p.id, *p.sent)

    def start_message(self):
        b = self.bal
        floats = (self.side, UNIT_SPEED, PLAYER_R, BOOST_SIZE, ITEM_R, BULLET_R,
                  b["human_speed"], b["ghost_speed"], b["human_boost_speed"], b["ghost_boost_speed"],
                  TRAP_R, SLOW_FACTOR, TRAP_ARM_TIME, TRAP_LIFE, TRAP_COOLDOWN, SLOW_DURATION,
                  float(self.mode), float(self.ammo_cap or 0), self.bubble_r, BUBBLE_LIFE, BUBBLE_SPEED_FACTOR,
                  BLACKHOLE_R, TORNADO_R)
        head = struct.pack(f"<BHB{len(floats)}f", S_START, GAME_SECONDS, len(floats), *floats)
        return head + bytes([len(self.players)]) + b"".join(self._player_entry(p) for p in self.players.values())

    def snapshot(self):
        """Delta snapshot: only players whose flags or position changed, plus live bullets."""
        changed = []
        for p in self.players.values():
            if (self.flags(p), self.q(p.x), self.q(p.y)) != p.sent:
                changed.append(self._player_entry(p))
        if not changed and not self.bullets and not self._had_bullets:
            return None
        self._had_bullets = bool(self.bullets)
        bullets = self.bullets[:255]
        return (struct.pack("<BB", S_SNAP, len(changed)) + b"".join(changed) + bytes([len(bullets)])
                + b"".join(struct.pack("<BBHH", b.id | (0x80 if b.ghost else 0), b.kind, self.q(b.x), self.q(b.y))
                           for b in bullets))
