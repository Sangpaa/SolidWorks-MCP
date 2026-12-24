"""Columns through triangle meshes: where a straight line along a direction runs
through a part's material. Pure Python, no SolidWorks.

Two questions come down to it: can a part leave an assembly along a straight
line (assembly_order), and can a tool coming from a side reach a face
(machining). Triangles are (a, b, c, ...) with corners in mm; the corners run
anticlockwise seen from outside, or the outward normal follows them.
"""

import math


def frame_along(direction) -> tuple:
    """(u, v, d): right-handed unit axes with d along `direction`."""
    length = math.hypot(*direction)
    d = tuple(c / length for c in direction)
    k = min(range(3), key=lambda i: abs(d[i]))
    side = [0.0, 0.0, 0.0]
    side[k] = 1.0
    u = cross(side, d)
    length = math.hypot(*u)
    u = tuple(c / length for c in u)
    return u, cross(d, u), d


def cross(a, b) -> tuple:
    return a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]


def dot(a, b) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


class Columns:
    """A mesh seen along a direction, ready to be asked for its material above
    and below any point of the plane across it."""

    def __init__(self, triangles, axes):
        self.axes = axes
        self.faces = []  # (x0, y0, x1, y1, x2, y2, z0, dz1, dz2, 1/area2, entering)
        self.corners = []
        for tri in triangles:
            p = [tuple(dot(corner, axis) for axis in axes) for corner in tri[:3]]
            (x0, y0, z0), (x1, y1, z1), (x2, y2, z2) = p
            self.corners.append((p, tri))
            area2 = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
            if abs(area2) < 1e-9:
                continue  # seen edge-on
            up = dot(tri[3], axes[2]) > 0 if len(tri) > 3 else area2 > 0
            self.faces.append((x0, y0, x1, y1, x2, y2, z0, z1 - z0, z2 - z0, 1.0 / area2, not up))
        every = [q for p, _ in self.corners for q in p]
        if not every:
            raise ValueError("a mesh without triangles")
        self.low = tuple(min(q[i] for q in every) for i in range(3))
        self.high = tuple(max(q[i] for q in every) for i in range(3))
        self._bin()

    def _bin(self):
        count = max(1, min(64, int(math.sqrt(len(self.faces) + 1))))
        self.nx = self.ny = count
        self.wx = max((self.high[0] - self.low[0]) / count, 1e-6)
        self.wy = max((self.high[1] - self.low[1]) / count, 1e-6)
        self.cells = {}
        for face in self.faces:
            xs, ys = (face[0], face[2], face[4]), (face[1], face[3], face[5])
            for i in range(self._cell(min(xs), 0), self._cell(max(xs), 0) + 1):
                for j in range(self._cell(min(ys), 1), self._cell(max(ys), 1) + 1):
                    self.cells.setdefault((i, j), []).append(face)

    def _cell(self, value, axis) -> int:
        width, count = (self.wx, self.nx) if axis == 0 else (self.wy, self.ny)
        return max(0, min(count - 1, int((value - self.low[axis]) / width)))

    def at(self, x, y) -> list | None:
        """[(bottom, top), ...] of the material on the line through (x, y),
        lowest first; None where the line runs through an edge and the mesh
        does not say."""
        if not (self.low[0] <= x <= self.high[0] and self.low[1] <= y <= self.high[1]):
            return []
        hits = []
        for x0, y0, x1, y1, x2, y2, z0, dz1, dz2, scale, entering in self.cells.get((self._cell(x, 0), self._cell(y, 1)), ()):
            s = ((x - x0) * (y2 - y0) - (x2 - x0) * (y - y0)) * scale
            if s < 0.0 or s > 1.0:
                continue
            t = ((x1 - x0) * (y - y0) - (x - x0) * (y1 - y0)) * scale
            if t < 0.0 or s + t > 1.0:
                continue
            hits.append((z0 + s * dz1 + t * dz2, 0 if entering else 1))
        hits.sort()
        spans, depth, start = [], 0, 0.0
        for z, leaving in hits:
            if leaving:
                depth -= 1
                if depth < 0:
                    # two touching surfaces sorted the wrong way round, or an edge
                    return self._recount(hits)
                if depth == 0:
                    spans.append((start, z))
            else:
                if depth == 0:
                    start = z
                depth += 1
        return spans if depth == 0 else None

    @staticmethod
    def _recount(hits) -> list | None:
        """Once more with surfaces less than a micrometre apart taken as one height."""
        hits = sorted((round(z, 3), leaving) for z, leaving in hits)
        spans, depth, start = [], 0, 0.0
        for z, leaving in hits:
            if leaving:
                depth -= 1
                if depth < 0:
                    return None
                if depth == 0:
                    spans.append((start, z))
            else:
                if depth == 0:
                    start = z
                depth += 1
        return spans if depth == 0 else None

    def outline_points(self, inset) -> list:
        """Points just beside, either side of, the edges the mesh shows along the
        direction. A step or lip lies between two such edges, however narrow,
        so points beside them find it where a grid would step over it."""
        sides = {}
        for p, tri in self.corners:
            facing = dot(tri[3], self.axes[2]) if len(tri) > 3 else (
                (p[1][0] - p[0][0]) * (p[2][1] - p[0][1]) - (p[2][0] - p[0][0]) * (p[1][1] - p[0][1]))
            sign = 0 if abs(facing) < 1e-6 else (1 if facing > 0 else -1)
            for k in range(3):
                a, b = p[k], p[(k + 1) % 3]
                key = tuple(sorted((tuple(round(c, 3) for c in a), tuple(round(c, 3) for c in b))))
                sides.setdefault(key, []).append(sign)
        points = {}
        for (a, b), signs in sides.items():
            if len(signs) == 2 and signs[0] == signs[1]:
                continue
            dx, dy = b[0] - a[0], b[1] - a[1]
            length = math.hypot(dx, dy)
            if length < 1e-6:
                continue
            for t in (0.5,) if length < 20 * inset else (0.1, 0.37, 0.63, 0.9):
                x, y = a[0] + t * dx, a[1] + t * dy
                for side in (inset, -inset):
                    q = (x - dy / length * side, y + dx / length * side)
                    points.setdefault((round(q[0] / inset), round(q[1] / inset)), q)
        return list(points.values())
