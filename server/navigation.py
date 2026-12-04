"""A* routes for circular players on the live arena's rounded wall geometry."""
import math
from functools import lru_cache
from heapq import heappop, heappush

from game import push_out

GRID_SIZE = 64  # two navigation cells per tile of the 32 x 32 map
DIRECTIONS = ((1, 0), (0, 1), (-1, 0), (0, -1), (1, 1), (-1, 1), (-1, -1), (1, -1))


def crosses_box(x, y, dx, dy, left, top, right, bottom):
    """Clip a line segment to an axis-aligned rectangle."""
    enter, exit = 0.0, 1.0
    for origin, shift, low, high in ((x, dx, left, right), (y, dy, top, bottom)):
        if not shift:
            if not low <= origin <= high:
                return False
            continue
        first, last = (low - origin) / shift, (high - origin) / shift
        enter = max(enter, min(first, last))
        exit = min(exit, max(first, last))
        if enter > exit:
            return False
    return True


class Navigation:
    def __init__(self, side, walls, radius):
        self.side, self.walls, self.radius = side, walls, radius
        self.step = side / GRID_SIZE
        # Decoded u16 positions may sit a fraction of a unit inside a tangent.
        self.epsilon = side / 65535
        self.boxes = [(cx - hx, cy - hy, cx + hx, cy + hy, radius + rr - self.epsilon)
                      for cx, cy, hx, hy, rr in walls]
        self.points = self._walkable_cells()
        self.waypoints = tuple(self.points.values())
        self.links = {}
        self.components = {}

    def _walkable_cells(self):
        step = self.step
        clearance = self.radius + 0.5
        blocked = set()
        for cx, cy, hx, hy, rr in self.walls:
            reach = clearance + rr
            left = max(0, math.ceil((cx - hx - reach) / step - .5))
            right = min(GRID_SIZE - 1, math.floor((cx + hx + reach) / step - .5))
            top = max(0, math.ceil((cy - hy - reach) / step - .5))
            bottom = min(GRID_SIZE - 1, math.floor((cy + hy + reach) / step - .5))
            for col in range(left, right + 1):
                dx = max(0, abs((col + .5) * step - cx) - hx)
                for row in range(top, bottom + 1):
                    dy = max(0, abs((row + .5) * step - cy) - hy)
                    if dx * dx + dy * dy <= reach * reach:
                        blocked.add((col, row))
        inside = [(i, (i + .5) * step) for i in range(GRID_SIZE)
                  if clearance <= (i + .5) * step <= self.side - clearance]
        return {(col, row): (x, y) for col, x in inside for row, y in inside
                if (col, row) not in blocked}

    def clear(self, start, end):
        x, y = start
        ex, ey = end
        low_x, high_x = sorted((x, ex))
        low_y, high_y = sorted((y, ey))
        low = self.radius - self.epsilon
        if min(low_x, low_y) < low or max(high_x, high_y) > self.side - low:
            return False

        dx, dy = ex - x, ey - y
        length_squared = dx * dx + dy * dy
        for left, top, right, bottom, r in self.boxes:
            if high_x < left - r or low_x > right + r or high_y < top - r or low_y > bottom + r:
                continue
            # The inflated rounded rectangle is the union of two strips and
            # four corner disks. Check the whole segment against that union.
            if (crosses_box(x, y, dx, dy, left - r, top, right + r, bottom)
                    or crosses_box(x, y, dx, dy, left, top - r, right, bottom + r)):
                return False
            for corner_x, corner_y in ((left, top), (left, bottom), (right, top), (right, bottom)):
                ux, uy = corner_x - x, corner_y - y
                t = max(0, min(1, (ux * dx + uy * dy) / length_squared)) if length_squared else 0
                if (ux - t * dx) ** 2 + (uy - t * dy) ** 2 < r * r:
                    return False
        return True

    def anchor(self, point):
        col, row = (int(v / self.step) for v in point)
        local = ((i, j) for i in range(col - 2, col + 3) for j in range(row - 2, row + 3))
        candidates = sorted((cell for cell in local if cell in self.points),
                            key=lambda cell: math.dist(point, self.points[cell]))
        return next((cell for cell in candidates if self.clear(point, self.points[cell])), None)

    def neighbours(self, cell):
        if cell not in self.links:
            x, y = cell
            edges = []
            for dx, dy in DIRECTIONS:
                other = x + dx, y + dy
                if other in self.points and self.clear(self.points[cell], self.points[other]):
                    edges.append((other, math.hypot(dx, dy)))
            self.links[cell] = edges
        return self.links[cell]

    def route(self, start, goal):
        goal = push_out(*goal, self.radius, self.walls, self.side)
        if self.clear(start, goal):
            return [goal]
        origin, target = self.anchor(start), self.anchor(goal)
        if origin is None or target is None:
            return None
        if ((origin in self.components and target not in self.components[origin])
                or (target in self.components and origin not in self.components[target])):
            return None
        frontier = [(math.dist(origin, target), 0.0, origin)]
        costs = {origin: 0.0}
        came_from = {}
        while frontier:
            _, cost, cell = heappop(frontier)
            if cost != costs[cell]:
                continue
            if cell == target:
                break
            for other, distance in self.neighbours(cell):
                new_cost = cost + distance
                if new_cost < costs.get(other, math.inf):
                    costs[other] = new_cost
                    came_from[other] = cell
                    heappush(frontier, (new_cost + math.dist(other, target), new_cost, other))
        else:
            # An exhausted search has visited an entire connected component.
            # Share that knowledge so each bot can reject the same blocked route.
            component = frozenset(costs)
            self.components.update((cell, component) for cell in component)
            return None

        path = [goal, self.points[target]]
        while cell != origin:
            cell = came_from[cell]
            path.append(self.points[cell])
        path.reverse()

        # Skip grid turns whenever the following segment has room for the bot.
        result = []
        index = 0
        while index < len(path):
            last = index
            while last + 1 < len(path) and self.clear(start, path[last + 1]):
                last += 1
            start = path[last]
            result.append(start)
            index = last + 1
        return result


@lru_cache(maxsize=16)
def arena_navigation(side, walls, radius):
    return Navigation(side, walls, radius)
