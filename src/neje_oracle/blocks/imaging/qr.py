"""QR codes as pen strokes: text in, single-pen polylines out.

A QR code is a grid of dark squares, and a plotter has no fill. Each dark module is inked
by a zigzag hatch spaced under one pen width, inset half a nib from the module edge so the
ink lands on the module boundary rather than spilling past it -- spill is what closes the
light gaps between modules and makes a plotted code unreadable.

The hatch runs one stroke per horizontal run of dark modules in a row (not one per module,
not one per scanline): the zigzag turns inside the run, so a run of any length costs one pen
lift. Runs are visited row by row, alternating direction, so travel stays short.

`dots` draws every data module as a filled round dot instead, but keeps the three finder
patterns solid: a scanner locates the code by those squares and their 1:1:3:1:1 ratio.
"""

from __future__ import annotations

import math

import qrcode
from qrcode.constants import ERROR_CORRECT_H, ERROR_CORRECT_L, ERROR_CORRECT_M, ERROR_CORRECT_Q
from qrcode.exceptions import DataOverflowError

Polylines = list[list[tuple[float, float]]]

ERROR_LEVELS = {"L": ERROR_CORRECT_L, "M": ERROR_CORRECT_M, "Q": ERROR_CORRECT_Q, "H": ERROR_CORRECT_H}
STYLES = ("fill", "dots")
# Hatch pitch as a fraction of the pen width. Under 1.0 neighbouring passes overlap, which
# is what turns parallel lines into a solid black a camera reads as one module.
HATCH_OVERLAP = 0.75
# A module narrower than the nib cannot leave a light module between two dark ones.
MIN_MODULE_PER_PEN = 1.0
FINDER = 7


def qr_matrix(text: str, *, error_correction: str = "M", border: int = 4) -> list[list[bool]]:
    """The module grid, quiet zone included. True is a dark module."""
    if not text:
        raise ValueError("Type the text or link to encode first.")
    level = ERROR_LEVELS.get(error_correction.upper())
    if level is None:
        raise ValueError(f"Unknown error correction {error_correction!r}; use one of {', '.join(ERROR_LEVELS)}.")
    code = qrcode.QRCode(error_correction=level, border=max(0, int(border)))
    code.add_data(text)
    try:
        code.make(fit=True)
    except (DataOverflowError, ValueError) as exc:
        raise ValueError("Too much text for one QR code. Shorten it or lower the error correction.") from exc
    return [[bool(cell) for cell in row] for row in code.get_matrix()]


def _is_finder(row: int, col: int, n: int, border: int) -> bool:
    """Inside one of the three 7x7 position squares (plus its 1-module separator)."""
    r, c = row - border, col - border
    size = n - 2 * border
    near_top, near_left = r < FINDER + 1, c < FINDER + 1
    near_bottom, near_right = r >= size - FINDER - 1, c >= size - FINDER - 1
    return (near_top and near_left) or (near_top and near_right) or (near_bottom and near_left)


def _zigzag(x0: float, x1: float, y0: float, y1: float, pen: float) -> list[tuple[float, float]]:
    """One stroke filling the rectangle [x0,x1] x [y0,y1] edge to edge with a nib of `pen`."""
    left, right = x0 + pen / 2, x1 - pen / 2
    top, bottom = y0 + pen / 2, y1 - pen / 2
    if right < left:
        left = right = (x0 + x1) / 2
    if bottom < top:
        top = bottom = (y0 + y1) / 2
    passes = max(1, math.ceil((bottom - top) / (pen * HATCH_OVERLAP)) + 1) if bottom > top else 1
    step = (bottom - top) / (passes - 1) if passes > 1 else 0.0
    points: list[tuple[float, float]] = []
    for index in range(passes):
        y = top + index * step
        ends = [(left, y), (right, y)]
        points.extend(ends if index % 2 == 0 else ends[::-1])
    if len(points) == 2 and points[0] == points[1]:
        # A module exactly one nib wide: a dot is a zero-length stroke the print path drops.
        points[1] = (points[1][0] + 1e-3, points[1][1])
    return points


def _dot(cx: float, cy: float, diameter: float, pen: float) -> list[tuple[float, float]]:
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


def qr_polylines(
    text: str,
    *,
    size_mm: float,
    pen_width_mm: float,
    style: str = "fill",
    error_correction: str = "M",
    border: int = 4,
) -> tuple[Polylines, float]:
    """Polylines for the code, and the side of the drawing in mm (quiet zone included).

    `size_mm` is the code itself, finder edge to finder edge; the quiet zone adds `border`
    modules of blank paper on each side. Raises ValueError with an operator-readable reason
    when the code cannot be drawn at this size with this pen.
    """
    if style not in STYLES:
        raise ValueError(f"Unknown QR style {style!r}; use one of {', '.join(STYLES)}.")
    pen = float(pen_width_mm)
    if pen <= 0:
        raise ValueError("Pen width must be above zero.")
    border = max(0, int(border))
    matrix = qr_matrix(text, error_correction=error_correction, border=border)
    n = len(matrix)
    modules = n - 2 * border
    module = float(size_mm) / modules
    if module < pen * MIN_MODULE_PER_PEN:
        smallest = pen * MIN_MODULE_PER_PEN * modules
        raise ValueError(
            f"{modules}x{modules} modules at {size_mm:.0f} mm is {module:.2f} mm per module, under the "
            f"{pen:.2f} mm pen. Make it at least {math.ceil(smallest)} mm, shorten the text, "
            "or lower the error correction."
        )

    polylines: Polylines = []
    for row in range(n):
        y0, y1 = row * module, (row + 1) * module
        runs: list[tuple[int, int]] = []
        col = 0
        while col < n:
            if not matrix[row][col]:
                col += 1
                continue
            if style == "dots" and not _is_finder(row, col, n, border):
                runs.append((col, col + 1))
                col += 1
                continue
            start = col
            while col < n and matrix[row][col] and (style == "fill" or _is_finder(row, col, n, border)):
                col += 1
            runs.append((start, col))
        if row % 2:
            runs.reverse()
        for start, end in runs:
            x0, x1 = start * module, end * module
            if style == "dots" and not _is_finder(row, start, n, border):
                polylines.append(_dot((x0 + x1) / 2, (y0 + y1) / 2, module * 0.9, pen))
            else:
                stroke = _zigzag(x0, x1, y0, y1, pen)
                polylines.append(stroke[::-1] if row % 2 else stroke)
    return polylines, n * module
