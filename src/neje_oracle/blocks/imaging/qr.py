"""QR codes as pen strokes: text in, single-pen polylines out.

A QR code is a grid of dark squares, and a plotter has no fill. Every style below inks a
dark module with strokes inset half a nib from the module edge, so the ink lands on the
module boundary rather than spilling past it -- spill is what closes the light gaps between
modules and makes a plotted code unreadable.

A scanner reads a module by sampling near its centre, after locating the code by the three
finder squares (and, from version 2, the alignment squares). That is the budget every
creative style spends: the function patterns are always drawn solid, the centre of every
dark module is always inked, and the centre of every light module is always left bare.
Everything else -- the shape of a dark module, what crosses the light ones -- is free.

Styles (dark data modules):
- ``fill``: solid squares. One zigzag stroke per horizontal run, so a run costs one pen lift.
- ``dots``: a round dot per module, spiralled solid.
- ``bars``: horizontal runs as rounded-end bars, 65% of a module tall.
- ``connected``: a circuit look -- a slimmer bar along each run, joined vertically to the
  dark module below.
- ``squares``: each module as concentric square outlines, visibly lined.
- ``diagonal``: each run hatched at 45 degrees, alternating direction row by row, so the
  code reads as herringbone.

``double exposure`` lays a second drawing (any line art, usually a picture through an IMAGE
mode) through the code: its strokes are clipped out of the function patterns and out of a
bare square at the centre of each light module, and dark data modules shrink to a core square
the same size, so the picture shows through everywhere the scanner does not look.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import qrcode
import qrcode.util
from qrcode.constants import ERROR_CORRECT_H, ERROR_CORRECT_L, ERROR_CORRECT_M, ERROR_CORRECT_Q
from qrcode.exceptions import DataOverflowError

Point = tuple[float, float]
Polylines = list[list[Point]]

ERROR_LEVELS = {"L": ERROR_CORRECT_L, "M": ERROR_CORRECT_M, "Q": ERROR_CORRECT_Q, "H": ERROR_CORRECT_H}
STYLES = ("fill", "dots", "bars", "connected", "squares", "diagonal")
FRAMES = ("none", "lines", "ticks")
# Hatch pitch as a fraction of the pen width. Under 1.0 neighbouring passes overlap, which
# is what turns parallel lines into a solid black a camera reads as one module.
HATCH_OVERLAP = 0.75
# The visible-line styles space their lines wider than solid, but never so wide that a dark
# module reads as light once a camera blurs it: about two thirds of the module stays inked.
LINED_PITCH = 1.5
# How far solid rows reach past their top and bottom edge (see _zigzag). 0.15 of a 0.5 mm
# nib is 0.075 mm: invisible against a module, and enough to close the seam between rows.
ROW_BLEED = 0.15
# A module narrower than the nib cannot leave a light module between two dark ones.
MIN_MODULE_PER_PEN = 1.0
FINDER = 7
# Double exposure: the side of the bare (light) or inked (dark) square at each module centre,
# as a fraction of the module. Smaller shows more picture; at 0.6 zxing and OpenCV both read every
# overlay tried (hatch, flow, crosshatch, spiral); at 0.4-0.5 only zxing did.
DEFAULT_CORE = 0.6
# Frame lines sit outside the quiet zone, spaced this many modules apart.
FRAME_GAP_MODULES = 1.0


@dataclass(frozen=True)
class QrGrid:
    """The module grid, quiet zone included, and which modules the scanner locates by."""

    matrix: list[list[bool]]  # True is a dark module
    function: list[list[bool]]  # finder, separator, timing and alignment modules
    border: int

    @property
    def n(self) -> int:
        return len(self.matrix)


def qr_matrix(text: str, *, error_correction: str = "M", border: int = 4) -> list[list[bool]]:
    """The module grid, quiet zone included. True is a dark module."""
    return qr_grid(text, error_correction=error_correction, border=border).matrix


def qr_grid(text: str, *, error_correction: str = "M", border: int = 4) -> QrGrid:
    if not text:
        raise ValueError("Type the text or link to encode first.")
    level = ERROR_LEVELS.get(error_correction.upper())
    if level is None:
        raise ValueError(f"Unknown error correction {error_correction!r}; use one of {', '.join(ERROR_LEVELS)}.")
    border = max(0, int(border))
    code = qrcode.QRCode(error_correction=level, border=border)
    code.add_data(text)
    try:
        code.make(fit=True)
    except (DataOverflowError, ValueError) as exc:
        raise ValueError("Too much text for one QR code. Shorten it or lower the error correction.") from exc
    matrix = [[bool(cell) for cell in row] for row in code.get_matrix()]
    n = len(matrix)
    size = n - 2 * border
    function = [[False] * n for _ in range(n)]

    def mark(r0: int, c0: int, r1: int, c1: int) -> None:
        for r in range(max(0, r0), min(size, r1)):
            for c in range(max(0, c0), min(size, c1)):
                function[r + border][c + border] = True

    for r0, c0 in ((0, 0), (0, size - FINDER - 1), (size - FINDER - 1, 0)):
        mark(r0, c0, r0 + FINDER + 1, c0 + FINDER + 1)
    mark(6, 0, 7, size)  # timing row
    mark(0, 6, size, 7)  # timing column
    centres = qrcode.util.pattern_position(code.version or 1)
    for row in centres:
        for col in centres:
            overlaps_finder = (row < 9 and col < 9) or (row < 9 and col > size - 10) or (row > size - 10 and col < 9)
            if not overlaps_finder:
                mark(row - 2, col - 2, row + 3, col + 3)
    return QrGrid(matrix=matrix, function=function, border=border)


# -- stroke primitives -------------------------------------------------------------------


def _zigzag(
    x0: float, x1: float, y0: float, y1: float, pen: float, pitch: float | None = None, bleed: float = 0.0
) -> list[Point]:
    """One stroke filling the rectangle [x0,x1] x [y0,y1] edge to edge with a nib of `pen`.

    `bleed` lets the top and bottom passes reach that far past the edge. Two dark rows each
    stopping exactly on their shared edge leave a hairline wherever the nib runs a little
    thin, and a hairline through a dark module is what a crisp scan trips on.
    """
    left, right = x0 + pen / 2, x1 - pen / 2
    top, bottom = y0 + pen / 2 - bleed, y1 - pen / 2 + bleed
    if right < left:
        left = right = (x0 + x1) / 2
    if bottom < top:
        top = bottom = (y0 + y1) / 2
    pitch = pen * HATCH_OVERLAP if pitch is None else pitch
    passes = max(1, math.ceil((bottom - top) / pitch) + 1) if bottom > top else 1
    step = (bottom - top) / (passes - 1) if passes > 1 else 0.0
    points: list[Point] = []
    for index in range(passes):
        y = top + index * step
        ends = [(left, y), (right, y)]
        points.extend(ends if index % 2 == 0 else ends[::-1])
    return _nonzero(points)


def _vzigzag(x0: float, x1: float, y0: float, y1: float, pen: float) -> list[Point]:
    """`_zigzag` with the passes running vertically."""
    return [(x, y) for y, x in _zigzag(y0, y1, x0, x1, pen)]


def _nonzero(points: list[Point]) -> list[Point]:
    # A stroke exactly one nib wide collapses to a point: a zero-length stroke the print
    # path drops. Nudge it to a dot the plotter will actually put down.
    if len(points) == 2 and points[0] == points[1]:
        points[1] = (points[1][0] + 1e-3, points[1][1])
    return points


def _dot(cx: float, cy: float, diameter: float, pen: float) -> list[Point]:
    """One stroke filling a round dot: a spiral from the rim inward."""
    outer = max(0.0, diameter / 2 - pen / 2)
    pitch = pen * HATCH_OVERLAP
    turns = max(1, math.ceil(outer / pitch)) if outer > 0 else 0
    if turns == 0:
        return [(cx, cy), (cx + 1e-3, cy)]
    steps = max(12, turns * 24)
    points = []
    for index in range(steps + 1):
        t = index / steps
        radius = outer * (1 - t)
        angle = 2 * math.pi * turns * t
        points.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    return points


def _capsule(x0: float, x1: float, cy: float, height: float, pen: float) -> list[Point]:
    """A horizontal bar with round ends: stadium outlines shrinking inward to the centre line."""
    outer = max(0.0, height / 2 - pen / 2)
    pitch = pen * HATCH_OVERLAP
    rings = max(0, math.ceil(outer / pitch))
    left, right = x0 + height / 2, x1 - height / 2
    if right < left:
        left = right = (x0 + x1) / 2
    points: list[Point] = []
    for index in range(rings + 1):
        radius = outer * (1 - index / rings) if rings else 0.0
        if radius <= 1e-9:
            points.extend([(left, cy), (right, cy)])
            break
        steps = 10
        for k in range(steps + 1):  # right cap, top to bottom
            a = -math.pi / 2 + math.pi * k / steps
            points.append((right + radius * math.cos(a), cy + radius * math.sin(a)))
        for k in range(steps + 1):  # left cap, bottom to top
            a = math.pi / 2 + math.pi * k / steps
            points.append((left + radius * math.cos(a), cy + radius * math.sin(a)))
    return _nonzero(points)


def _square_rings(x0: float, y0: float, side: float, pen: float) -> list[Point]:
    """Concentric square outlines from the module edge inward, ending on a centre dot.

    Ring pitch is tighter than the other lined styles: on a module only a few nibs wide, a
    1.5-nib pitch leaves no room for even one ring and the module degrades to a lone dot.
    """
    pitch = pen * 1.25
    half = side / 2 - pen / 2
    cx, cy = x0 + side / 2, y0 + side / 2
    points: list[Point] = []
    while half > pitch / 2:
        points.extend([(cx - half, cy - half), (cx + half, cy - half), (cx + half, cy + half), (cx - half, cy + half)])
        points.append((cx - half, cy - half + pitch))  # step in, not a closed loop
        half -= pitch
    points.extend([(cx, cy), (cx + 1e-3, cy)])
    return points


def _diagonal(x0: float, x1: float, y0: float, y1: float, pen: float, flip: bool) -> list[Point]:
    """A rectangle hatched at 45 degrees, one zigzag stroke, inset half a nib."""
    left, right, top, bottom = x0 + pen / 2, x1 - pen / 2, y0 + pen / 2, y1 - pen / 2
    if right <= left or bottom <= top:
        return _zigzag(x0, x1, y0, y1, pen)
    # Lines x - y = c (or x + y = c when flipped), c stepping across the rectangle.
    pitch = pen * LINED_PITCH * math.sqrt(2)
    width, height = right - left, bottom - top
    count = max(1, math.ceil((width + height) / pitch))
    step = (width + height) / count
    points: list[Point] = []
    for index in range(count + 1):
        c = index * step  # distance along the diagonal family, 0 .. width + height
        # Endpoints of the line in rectangle-local coordinates (u right, v down).
        a = (max(0.0, c - height), min(c, height))
        b = (min(c, width), max(0.0, c - width))
        ends = [a, b] if index % 2 == 0 else [b, a]
        for u, v in ends:
            y = top + v if flip else bottom - v
            points.append((left + u, y))
    # A spine along the middle: the hatch alone can pass either side of a module's centre,
    # and the centre is the one spot the scanner samples. It reads as the herringbone's rib.
    cy = (y0 + y1) / 2
    last_x = points[-1][0]
    spine = [(right, cy), (left, cy)] if abs(last_x - right) < abs(last_x - left) else [(left, cy), (right, cy)]
    return points + spine


# -- the code ----------------------------------------------------------------------------


def _runs(cells: list[bool], keep: list[bool]) -> list[tuple[int, int]]:
    """Maximal [start, end) runs of dark cells that `keep` allows."""
    runs: list[tuple[int, int]] = []
    col = 0
    while col < len(cells):
        if cells[col] and keep[col]:
            start = col
            while col < len(cells) and cells[col] and keep[col]:
                col += 1
            runs.append((start, col))
        else:
            col += 1
    return runs


def _style_strokes(grid: QrGrid, module: float, pen: float, style: str) -> Polylines:
    n, matrix, function = grid.n, grid.matrix, grid.function
    polylines: Polylines = []
    for row in range(n):
        y0, y1 = row * module, (row + 1) * module
        is_function = function[row]
        is_data = [not f for f in is_function]
        strokes: list[tuple[float, list[Point]]] = []  # (x, stroke) so the row can be ordered
        # Solid runs ignore the function/data split: splitting a run there would inset both
        # halves and open a nib-wide light gap inside one dark stretch.
        solid = [True] * n if style == "fill" else is_function
        for start, end in _runs(matrix[row], solid):
            strokes.append((start * module, _zigzag(start * module, end * module, y0, y1, pen, bleed=pen * ROW_BLEED)))
        if style == "fill":
            pass  # drawn above
        elif style in ("bars", "connected"):
            height = module * (0.65 if style == "bars" else 0.5)
            for start, end in _runs(matrix[row], is_data):
                inset = (module - height) / 2
                strokes.append(
                    (start * module, _capsule(start * module + inset, end * module - inset, (y0 + y1) / 2, height, pen))
                )
            if style == "connected" and row + 1 < n:
                for col in range(n):
                    below_dark = matrix[row + 1][col] and not function[row + 1][col]
                    if matrix[row][col] and is_data[col] and below_dark:
                        cx = (col + 0.5) * module
                        strokes.append(
                            (
                                col * module,
                                _vzigzag(cx - height / 2, cx + height / 2, y0 + module / 2, y1 + module / 2, pen),
                            )
                        )
        elif style == "diagonal":
            for start, end in _runs(matrix[row], is_data):
                strokes.append(
                    (start * module, _diagonal(start * module, end * module, y0, y1, pen, flip=bool(row % 2)))
                )
        else:  # per-module styles
            for col in range(n):
                if not (matrix[row][col] and is_data[col]):
                    continue
                x0 = col * module
                if style == "dots":
                    stroke = _dot(x0 + module / 2, (y0 + y1) / 2, module * 0.9, pen)
                else:
                    stroke = _square_rings(x0, y0, module, pen)
                strokes.append((x0, stroke))
        strokes.sort(key=lambda item: item[0], reverse=bool(row % 2))
        polylines.extend(stroke[::-1] if row % 2 and style == "fill" else stroke for _, stroke in strokes)
    return polylines


def _exposure_strokes(
    grid: QrGrid, module: float, pen: float, style: str, overlay: Polylines, core: float
) -> Polylines:
    """Function patterns solid, a core per data module, and the overlay clipped around them."""
    n, matrix, function = grid.n, grid.matrix, grid.function
    side = core * module
    inset = (module - side) / 2
    polylines: Polylines = []
    for row in range(n):
        y0, y1 = row * module, (row + 1) * module
        for start, end in _runs(matrix[row], function[row]):
            polylines.append(_zigzag(start * module, end * module, y0, y1, pen, bleed=pen * ROW_BLEED))
        for col in range(n):
            if matrix[row][col] and not function[row][col]:
                x0 = col * module
                if style == "dots":
                    polylines.append(_dot(x0 + module / 2, (y0 + y1) / 2, side, pen))
                else:
                    polylines.append(_zigzag(x0 + inset, x0 + module - inset, y0 + inset, y1 - inset, pen))
    polylines.extend(_clip_overlay(grid, module, pen, overlay, core))
    return polylines


def _clip_overlay(grid: QrGrid, module: float, pen: float, overlay: Polylines, core: float) -> Polylines:
    """The overlay with every point that would ink a protected area removed.

    Protected: everything outside the code (the quiet zone), every function module, and a
    `core`-sized square at the centre of each light data module. The test is a raster mask
    at a quarter nib, grown by half a nib, so a stroke's ink -- not just its centre line --
    stays clear. Segments are walked at that resolution and split where they enter a hole.
    """
    n, border = grid.n, grid.border
    res = max(pen / 4, module / 40)
    px = math.ceil(n * module / res) + 1
    protected = np.zeros((px, px), dtype=bool)

    def block(x0: float, y0: float, x1: float, y1: float) -> None:
        grow = pen / 2
        c0, r0 = max(0, int((x0 - grow) / res)), max(0, int((y0 - grow) / res))
        c1, r1 = min(px, math.ceil((x1 + grow) / res) + 1), min(px, math.ceil((y1 + grow) / res) + 1)
        protected[r0:r1, c0:c1] = True

    lo, hi = border * module, (n - border) * module
    protected[:, :] = True
    protected[int(lo / res) + 1 : int(hi / res), int(lo / res) + 1 : int(hi / res)] = False
    inset = (1 - core) * module / 2
    for row in range(n):
        for col in range(n):
            x0, y0 = col * module, row * module
            if grid.function[row][col]:
                block(x0, y0, x0 + module, y0 + module)
            elif not grid.matrix[row][col]:
                block(x0 + inset, y0 + inset, x0 + module - inset, y0 + module - inset)

    def free(x: float, y: float) -> bool:
        c, r = int(x / res), int(y / res)
        return 0 <= r < px and 0 <= c < px and not protected[r, c]

    clipped: Polylines = []
    for polyline in overlay:
        current: list[Point] = []
        for (ax, ay), (bx, by) in zip(polyline, polyline[1:], strict=False):
            steps = max(1, math.ceil(math.hypot(bx - ax, by - ay) / res))
            for k in range(steps + (1 if (bx, by) == polyline[-1] else 0)):
                t = k / steps
                x, y = ax + (bx - ax) * t, ay + (by - ay) * t
                if free(x, y):
                    current.append((x, y))
                elif current:
                    if len(current) > 1:
                        clipped.append(_simplify_collinear(current))
                    current = []
        if len(current) > 1:
            clipped.append(_simplify_collinear(current))
    return clipped


def _simplify_collinear(points: list[Point]) -> list[Point]:
    """Drop the walk's intermediate points where the line runs straight."""
    if len(points) < 3:
        return points
    kept = [points[0]]
    for prev, here, nxt in zip(points, points[1:], points[2:], strict=False):
        cross = (here[0] - prev[0]) * (nxt[1] - here[1]) - (here[1] - prev[1]) * (nxt[0] - here[0])
        if abs(cross) > 1e-9:
            kept.append(here)
    kept.append(points[-1])
    return kept


def _frame(n: int, module: float, pen: float, frame: str) -> tuple[Polylines, float]:
    """Ornament outside the quiet zone, and how far it pushes the drawing out on each side."""
    if frame == "none":
        return [], 0.0
    gap = FRAME_GAP_MODULES * module
    side = n * module
    lines: Polylines = []
    if frame == "lines":
        for index in (1, 2):
            d = index * gap
            lines.append([(-d, -d), (side + d, -d), (side + d, side + d), (-d, side + d), (-d, -d)])
        return lines, 2 * gap + pen / 2
    # ticks: a ruler of short marks, one per module, longer every fifth.
    d = gap
    for index in range(n + 1):
        length = gap * (1.0 if index % 5 == 0 else 0.5)
        t = index * module
        lines.append([(t, -d), (t, -d - length)])
        lines.append([(side + d, t), (side + d + length, t)])
        lines.append([(side - t, side + d), (side - t, side + d + length)])
        lines.append([(-d, side - t), (-d - length, side - t)])
    return lines, 2 * gap + pen / 2


def qr_polylines(
    text: str,
    *,
    size_mm: float,
    pen_width_mm: float,
    style: str = "fill",
    error_correction: str = "M",
    border: int = 4,
    frame: str = "none",
    overlay: Polylines | None = None,
    core: float = DEFAULT_CORE,
) -> tuple[Polylines, float]:
    """Polylines for the code, and the side of the drawing in mm (quiet zone and frame included).

    `size_mm` is the code itself, finder edge to finder edge; the quiet zone adds `border`
    modules of blank paper on each side. `overlay` (polylines in the code's own mm, quiet
    zone included, so 0..side) turns on double exposure. Raises ValueError with an
    operator-readable reason when the code cannot be drawn at this size with this pen.
    """
    if style not in STYLES:
        raise ValueError(f"Unknown QR style {style!r}; use one of {', '.join(STYLES)}.")
    if frame not in FRAMES:
        raise ValueError(f"Unknown QR frame {frame!r}; use one of {', '.join(FRAMES)}.")
    pen = float(pen_width_mm)
    if pen <= 0:
        raise ValueError("Pen width must be above zero.")
    grid = qr_grid(text, error_correction=error_correction, border=border)
    n, border = grid.n, grid.border
    modules = n - 2 * border
    module = float(size_mm) / modules
    # Double exposure draws a core, not a whole module, so the nib must fit the core.
    need = MIN_MODULE_PER_PEN / (core if overlay is not None else 1.0)
    if module < pen * need:
        smallest = pen * need * modules
        raise ValueError(
            f"{modules}x{modules} modules at {size_mm:.0f} mm is {module:.2f} mm per module, too small for the "
            f"{pen:.2f} mm pen. Make it at least {math.ceil(smallest)} mm, shorten the text, "
            "or lower the error correction."
        )

    if overlay is not None:
        polylines = _exposure_strokes(grid, module, pen, style, overlay, core)
    else:
        polylines = _style_strokes(grid, module, pen, style)
    ornament, margin = _frame(n, module, pen, frame)
    side = n * module
    if margin:
        polylines = [[(x + margin, y + margin) for x, y in line] for line in ornament + polylines]
    return polylines, side + 2 * margin
