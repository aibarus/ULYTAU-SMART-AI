"""Small planar geometry used for zone tests. Pixel coordinates, y grows downwards."""
from __future__ import annotations

from engine.types import Point, Polygon


def point_in_polygon(p: Point, poly: Polygon) -> bool:
    """Even-odd ray cast. Points exactly on an edge may land either way."""
    x, y = p
    n = len(poly)
    if n < 3:
        return False
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y):
            x_cross = xi + (y - yi) * (xj - xi) / (yj - yi)
            if x < x_cross:
                inside = not inside
        j = i
    return inside


def polygon_area(poly: Polygon) -> float:
    s = 0.0
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


def _clip(poly: list[Point], inside, intersect) -> list[Point]:
    out: list[Point] = []
    n = len(poly)
    for i in range(n):
        cur = poly[i]
        prev = poly[i - 1]
        if inside(cur):
            if not inside(prev):
                out.append(intersect(prev, cur))
            out.append(cur)
        elif inside(prev):
            out.append(intersect(prev, cur))
    return out


def clip_to_rect(poly: Polygon, x1: float, y1: float, x2: float, y2: float) -> list[Point]:
    """Sutherland-Hodgman against an axis-aligned rectangle. The area of the result is exact
    even for a concave subject polygon (degenerate edges may appear but add no area)."""
    pts: list[Point] = [(float(a), float(b)) for a, b in poly]

    def ix(xv):
        return lambda a, b: (xv, a[1] + (b[1] - a[1]) * (xv - a[0]) / (b[0] - a[0]))

    def iy(yv):
        return lambda a, b: (a[0] + (b[0] - a[0]) * (yv - a[1]) / (b[1] - a[1]), yv)

    for inside, inter in (
        (lambda p: p[0] >= x1, ix(x1)),
        (lambda p: p[0] <= x2, ix(x2)),
        (lambda p: p[1] >= y1, iy(y1)),
        (lambda p: p[1] <= y2, iy(y2)),
    ):
        if not pts:
            break
        pts = _clip(pts, inside, inter)
    return pts


def bottom_half_overlap(bbox: tuple[float, float, float, float], poly: Polygon) -> float:
    """Share (0..1) of the lower half of the box that lies inside the polygon."""
    x1, y1, x2, y2 = bbox
    ym = (y1 + y2) / 2.0
    box_area = (x2 - x1) * (y2 - ym)
    if box_area <= 0 or len(poly) < 3:
        return 0.0
    inter = clip_to_rect(poly, x1, ym, x2, y2)
    if len(inter) < 3:
        return 0.0
    return min(1.0, polygon_area(inter) / box_area)


def side_of_line(p: Point, a: Point, b: Point) -> float:
    """> 0: p is on the right of a→b as seen on screen (y down); < 0: on the left; 0: on it."""
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def segments_intersect(p1: Point, p2: Point, q1: Point, q2: Point) -> bool:
    d1 = side_of_line(q1, p1, p2)
    d2 = side_of_line(q2, p1, p2)
    d3 = side_of_line(p1, q1, q2)
    d4 = side_of_line(p2, q1, q2)
    return (d1 * d2 < 0) and (d3 * d4 < 0)
