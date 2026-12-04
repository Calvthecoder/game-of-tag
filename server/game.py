"""Rules and simulation for 線上紅綠燈 (online red-light tag).

The server owns every rule here; clients only predict their own movement.
Distances are world units: the arena is `side` x `side` with (0, 0) at the top-left.
"""
import math
import random
import struct

from protocol import (F_ALIVE, F_BOOST, F_FROZEN, F_GHOST, F_RED, F_SLOW,
                      S_AMMO, S_ITEM, S_SETPOS, S_SNAP, S_START, S_TRAP, S_TRAP_READY)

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
ITEM_SPEED, ITEM_AMMO = 0, 1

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

# Game settings chosen by the host in the lobby (wire values 0/1/2; 1 is the default).
DIFFICULTY_DEFAULT = MAP_DEFAULT = ITEMS_DEFAULT = 1
DEFAULT_SETTINGS = (DIFFICULTY_DEFAULT, MAP_DEFAULT, ITEMS_DEFAULT)   # (bot difficulty, map complexity, item speed)
ITEM_SPEED_MULT = (0.7, 1.0, 1.4)   # slow / standard / fast: spawn frequency, so the period is divided by it

# Extra walls for the "complex" map. Keep in sync with WALLS_EXTRA in client/game.js.
# They keep >= 0.07 of the arena free around them and stay off every item spawn point and corner.
WALLS_EXTRA = [
    (0.500, 0.380, 0.040, 0.010, 0.006),
    (0.500, 0.620, 0.040, 0.010, 0.006),
    (0.370, 0.500, 0.010, 0.010, 0.006),
    (0.630, 0.500, 0.010, 0.010, 0.006),
]


def is_small_block(w):
    """The 'simple' map drops the 1x1-tile blocks. Same predicate as isSmallBlock() in client/game.js."""
    return w[2] <= 0.0101 and w[3] <= 0.0101


def walls_for(level):
    """Relative walls for map complexity 0 = simple, 1 = standard, 2 = complex."""
    if level == 0:
        return [w for w in WALLS_REL if not is_small_block(w)]
    if level == 2:
        return WALLS_REL + WALLS_EXTRA
    return list(WALLS_REL)


def valid_settings(values):
    return len(values) == 3 and all(v in (0, 1, 2) for v in values)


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
    }


def ghost_count(n):
    return 1 + max(0, n - 3) // 6           # spec 2.2


def arena_side(n):
    return BASE_SIDE * math.sqrt(1 + 0.2 * max(0, n - 4))   # spec 2.12: +20% area per extra player


def scaled_walls(side, level=MAP_DEFAULT):
    return [tuple(v * side for v in w) for w in walls_for(level)]


def push_out(x, y, r, walls, side):
    """Move a circle out of every wall and back inside the arena."""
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
    return min(max(x, r), side - r), min(max(y, r), side - r)


def hits_wall(x, y, r, walls):
    for cx, cy, hx, hy, rr in walls:
        dx = x - min(max(x, cx - hx), cx + hx)
        dy = y - min(max(y, cy - hy), cy + hy)
        if dx * dx + dy * dy < (r + rr) ** 2:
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
        self.ammo = 0
        self.x = self.y = 0.0
        self.face = (0.0, -1.0)
        self.allow = 0.0          # movement budget (world units) for validating client positions
        self.sent = None          # last (flags, qx, qy) broadcast, for delta snapshots
        self.corrected_at = -1.0


class Bullet:
    def __init__(self, bid, ghost, x, y, vx, vy, target, home_until, die_at):
        self.id = bid
        self.ghost = ghost
        self.x, self.y, self.vx, self.vy = x, y, vx, vy
        self.target = target
        self.home_until = home_until
        self.die_at = die_at
        self.split = 0
        self.split_at = 0.0

class Trap:
    """A single-use area hazard; its team is also its wire ID (0 or 1)."""
    def __init__(self, ghost, x, y, t):
        self.ghost = ghost
        self.x, self.y = x, y
        self.arm_at = t + TRAP_ARM_TIME  # first active game time
        self.die_at = t + TRAP_LIFE      # expiration game time
      
class Game:
    def __init__(self, members, rng=random, settings=DEFAULT_SETTINGS):
        """members: list of (player id, name). settings: (bot difficulty, map complexity, item speed)."""
        n = len(members)
        self.rng = rng
        self.settings = tuple(settings) if valid_settings(settings) else DEFAULT_SETTINGS
        self.difficulty, self.map_level, self.item_level = self.settings
        self.bal = balance(n)
        self.side = arena_side(n)
        self.walls = scaled_walls(self.side, self.map_level)
        self.players = {pid: Player(pid, name) for pid, name in members}
        ghosts = ghost_count(n)
        self.total_humans = n - ghosts
        for pid in rng.sample(list(self.players), ghosts):
            self.players[pid].ghost = True
        self._spawn_players()
        self.item_rate = max(1.0, 1 + (n - 8) / 8)   # spec 2.11
        self.item_mult = ITEM_SPEED_MULT[self.item_level]   # lobby setting, stacks with the player-count rate
        self.bullet_speed = 2 * self.bal["human_speed"] * UNIT_SPEED
        self.t = 0.0
        self.items = {}           # id -> (type, x, y)
        self.bullets = []
        self.traps = {}           # bool team -> Trap (at most one per team)
        self.trap_cd_until = {False: 0.0, True: 0.0}  # humans, ghosts -> next ready time
        self._item_id = 0
        self._bullet_id = 0
        self._had_bullets = False
        self.next_speed = self._period(12, 15)
        self.next_ammo = self._period(6, 8)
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
                | (F_SLOW if self.slowed(p) else 0))

    def _touching(self, a, b):
        r = self.radius(a) + self.radius(b)
        return (a.x - b.x) ** 2 + (a.y - b.y) ** 2 < r * r

    def _period(self, lo, hi):
        p = self.rng.uniform(lo, hi)
        if GAME_SECONDS - self.t <= 60:   # spec 2.7: last minute spawns 30% faster
            p *= 0.7
        return self.t + p / (self.item_rate * self.item_mult)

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
        if not p.alive or p.red or self.frozen(p):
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
        for _ in range(steps):
            old_x, old_y = p.x, p.y
            p.x, p.y = push_out(p.x + dx / steps, p.y + dy / steps, r, self.walls, self.side)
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

    def shoot(self, pid):
        p = self.players.get(pid)
        if p is None or not p.alive or p.ammo <= 0:
            return
        p.ammo -= 1
        self.out.append((p.id, struct.pack("<BB", S_AMMO, p.ammo)))
        targets = self._targets(p.ghost, p.x, p.y)
        vx, vy = p.face
        if targets:
            vx, vy = self._dir_to(p.x, p.y, targets[0])
        b = self._new_bullet(p.ghost, p.x, p.y, vx, vy, targets[0].id if targets else None)
        if p.ghost:
            humans = sum(1 for h in self.players.values() if not h.ghost and h.alive)
            ghosts = sum(1 for g in self.players.values() if g.ghost and g.alive)
            b.split = 4 if humans >= 5 * ghosts else 3
            b.split_at = self.t + BULLET_SPLIT_DELAY
        self.bullets.append(b)
    def place_trap(self, pid):
        """Validate a one-byte request; use only the server-known position."""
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
        self.out.append((None, self._trap_spawn(team, self.traps[team])))
        self.out.append((None, bytes([S_TRAP_READY, int(team), 0])))

    def _remove_trap(self, team):
        """Remove a trap once and broadcast its team ID."""
        if self.traps.pop(team, None) is not None:
            self.out.append((None, bytes([S_TRAP, 0, int(team)])))

    def _try_trap(self, p, old_x=None, old_y=None):
        """Test the enemy trap against a point or the accepted movement segment."""
        if self.winner is not None or not p.alive or p.red or self.frozen(p) or self.boosted(p) or self.slowed(p):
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

    def _new_bullet(self, ghost, x, y, dx, dy, target, home_until=None):
        self._bullet_id = (self._bullet_id + 1) & 0x7F
        s = self.bullet_speed
        return Bullet(self._bullet_id, ghost, x, y, dx * s, dy * s, target,
                      self.t + BULLET_HOMING if home_until is None else home_until, self.t + BULLET_LIFE)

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
            nb = self._new_bullet(b.ghost, b.x, b.y, dx, dy, target, b.home_until)
            nb.die_at = b.die_at
            parts.append(nb)
        return parts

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
        for b in pending:
            if b.target is not None and t < b.home_until:
                tp = self.players.get(b.target)
                if tp and tp.alive and not tp.red:
                    dx, dy = self._dir_to(b.x, b.y, tp)
                    b.vx, b.vy = dx * s, dy * s
            b.x += b.vx * DT
            b.y += b.vy * DT
            if (t >= b.die_at or not (0 < b.x < self.side and 0 < b.y < self.side)
                    or hits_wall(b.x, b.y, BULLET_R, self.walls)):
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
                hit.frozen_until = t + (self.bal["ghost_freeze"] if hit.ghost else self.bal["human_freeze"])
                self._correct(hit, force=True)

    # ---- items ---------------------------------------------------------------------------

    def _add_item(self, kind):
        if len(self.items) >= MAX_ITEMS:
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
            self.out.append((None, self._item_spawn(iid, self.items[iid])))
            return

    def _pickups(self):
        for iid, (kind, x, y) in list(self.items.items()):
            for p in self.players.values():
                r = ITEM_R + self.radius(p)
                if p.alive and not p.red and (p.x - x) ** 2 + (p.y - y) ** 2 < r * r:
                    del self.items[iid]
                    self.out.append((None, struct.pack("<BBB", S_ITEM, 0, iid)))
                    if kind == ITEM_SPEED:
                        p.boost_until = self.t + (self.bal["ghost_boost_time"] if p.ghost else self.bal["human_boost_time"])
                        p.slow_until = 0.0  # a speed boost immediately clears slow
                    else:
                        p.ammo = min(255, p.ammo + 1)
                        self.out.append((p.id, struct.pack("<BB", S_AMMO, p.ammo)))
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
        self._update_bullets()
        self._pickups()
        self._update_traps()  # check traps after item pickups, before tag contacts
        self._touches()
        self._check_win()

    def _touches(self):
        ps = list(self.players.values())
        ghosts = [g for g in ps if g.ghost and g.alive and not self.frozen(g)]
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

    def _trap_spawn(self, team, trap):
        return struct.pack("<BBBHH", S_TRAP, 1, int(team), self.q(trap.x), self.q(trap.y))

    def _item_spawn(self, iid, item):
        kind, x, y = item
        return struct.pack("<BBBBHH", S_ITEM, 1, iid, kind, self.q(x), self.q(y))

    def start_message(self, remaining_seconds=None):
        b = self.bal
        floats = (self.side, UNIT_SPEED, PLAYER_R, BOOST_SIZE, ITEM_R, BULLET_R,
                  b["human_speed"], b["ghost_speed"], b["human_boost_speed"], b["ghost_boost_speed"],
                  TRAP_R, SLOW_FACTOR, TRAP_ARM_TIME, TRAP_LIFE, TRAP_COOLDOWN, SLOW_DURATION,  # trap config, f32
                  self.map_level, self.difficulty, self.item_level)  # settings: indices 16-18
        seconds = GAME_SECONDS if remaining_seconds is None else remaining_seconds
        head = struct.pack(f"<BHB{len(floats)}f", S_START, seconds, len(floats), *floats)
        entries = bytearray()
        for p in self.players.values():
            state = (self.flags(p), self.q(p.x), self.q(p.y))
            if remaining_seconds is None:
                p.sent = state
            entries.extend(struct.pack("<BBHH", p.id, *state))
        return head + bytes([len(self.players)]) + entries

    def remaining_ms(self):
        return max(0, round((GAME_SECONDS - self.t) * 1000))

    def resume_messages(self, pid):
        """Full baseline for one connection, without marking room deltas as sent."""
        yield self.start_message(remaining_seconds=(self.remaining_ms() + 999) // 1000)
        for iid, item in self.items.items():
            yield self._item_spawn(iid, item)
        for team, trap in self.traps.items():
            age_ms = max(0, round((self.t - (trap.die_at - TRAP_LIFE)) * 1000))
            yield self._trap_spawn(team, trap) + struct.pack("<H", age_ms)
        for team, ready_at in self.trap_cd_until.items():
            yield bytes([S_TRAP_READY, int(team), int(self.t >= ready_at)])
        yield bytes([S_AMMO, self.players[pid].ammo])
        yield self._snapshot_payload([])

    def _snapshot_payload(self, changed):
        bullets = self.bullets[:255]
        return (bytes([S_SNAP, len(changed)]) + b"".join(changed) + bytes([len(bullets)])
                + b"".join(struct.pack("<BHH", b.id | (0x80 if b.ghost else 0), self.q(b.x), self.q(b.y))
                           for b in bullets))

    def snapshot(self):
        """Delta snapshot: only players whose flags or position changed, plus live bullets."""
        changed = []
        for p in self.players.values():
            state = (self.flags(p), self.q(p.x), self.q(p.y))
            if state != p.sent:
                p.sent = state
                changed.append(struct.pack("<BBHH", p.id, *state))
        if not changed and not self.bullets and not self._had_bullets:
            return None
        self._had_bullets = bool(self.bullets)
        return self._snapshot_payload(changed)
