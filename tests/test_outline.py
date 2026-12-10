"""The outline trace: walk the paper and the artwork with the pen up, before a long print.

A sheet here runs for hours, and nothing used to answer "does the drawing fit, and is the
origin where I think it is" until ink was already on paper.
"""

from __future__ import annotations

import re

import pytest

from nejedraw_common.config import PlotterSettings
from nejedraw_common.gui_settings import GuiSettings
from plotter_core.gcode.direct_svg import build_svg_polylines
from plotter_core.gcode.pen_cal import convex_hull, frame_gcode, outline_gcode

_DIAGONAL = (
    b"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100' width='100mm' height='100mm'>"
    b"<path d='M10,10 L90,90' stroke='black' fill='none'/></svg>"
)
_EMPTY = (
    b"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100' width='100mm' height='100mm'>"
    b"<title>nothing drawable</title></svg>"
)


def _settings() -> GuiSettings:
    return GuiSettings(
        sheet_width_mm=200.0,
        sheet_height_mm=120.0,
        sheet_margin_mm=5.0,
        direct_svg_origin_x_mm=25.0,
        direct_svg_origin_y_mm=25.0,
    )


def _moves(gcode: str) -> list[tuple[float, float]]:
    moves = []
    for line in gcode.splitlines():
        match = re.match(r"G0 X(-?[\d.]+) Y(-?[\d.]+)", line.strip())
        if match:
            moves.append((float(match.group(1)), float(match.group(2))))
    return moves


def test_the_field_rectangle_is_the_sheet_inset_by_its_margin() -> None:
    settings = _settings()

    corners = _moves(outline_gcode(settings, PlotterSettings()))[:5]

    assert corners == [(30.0, 30.0), (195.0, 30.0), (195.0, 115.0), (30.0, 115.0), (30.0, 30.0)]


def test_the_pen_never_goes_down() -> None:
    """The one outcome that would make this worse than not checking: a fed Z would put ink
    on the sheet the operator is about to print on."""
    gcode = outline_gcode(_settings(), PlotterSettings(), svg_bytes=_DIAGONAL)

    assert "G1 Z" not in gcode
    assert not re.search(r"^G1 ", gcode, flags=re.MULTILINE), "an outline must not draw at all"
    depths = [float(value) for value in re.findall(r"^G0 Z(-?[\d.]+)", gcode, flags=re.MULTILINE)]
    assert depths, "the pen has to be commanded up at least once"
    assert all(depth >= _settings().z_up_mm for depth in depths)


def test_the_artwork_rectangle_is_the_geometry_the_print_would_send() -> None:
    settings = _settings()

    art = _moves(outline_gcode(settings, PlotterSettings(), svg_bytes=_DIAGONAL))[5:10]

    points = [point for polyline in build_svg_polylines(settings, _DIAGONAL) for point in polyline]
    # top-left anchor: the strokes' own corner sits on the origin
    x0 = settings.direct_svg_origin_x_mm
    y0 = settings.direct_svg_origin_y_mm
    x1 = x0 + max(x for x, _ in points) - min(x for x, _ in points)
    y1 = y0 + max(y for _, y in points) - min(y for _, y in points)
    assert art == [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]


def test_an_svg_with_nothing_drawable_traces_only_the_paper() -> None:
    gcode = outline_gcode(_settings(), PlotterSettings(), svg_bytes=_EMPTY)

    assert "artwork bounds" not in gcode
    assert len(_moves(gcode)) == 6  # four corners, the closing corner, and home


def test_the_head_comes_home() -> None:
    assert outline_gcode(_settings(), PlotterSettings()).strip().endswith("G0 X0 Y0")


_SQUARE_WITH_INSIDE = (
    b"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100' width='100mm' height='100mm'>"
    b"<path d='M10,10 L60,10 L60,60 L10,60 Z' stroke='black' fill='none'/>"
    b"<path d='M30,30 L40,40' stroke='black' fill='none'/></svg>"
)


def test_convex_hull_drops_interior_points() -> None:
    square = [(0.0, 0.0), (4.0, 0.0), (4.0, 4.0), (0.0, 4.0)]
    assert sorted(convex_hull([*square, (2.0, 2.0), (1.0, 3.0), (4.0, 2.0)])) == sorted(square)


def test_the_frame_is_the_hull_of_the_print_and_the_pen_stays_up() -> None:
    settings = _settings()

    gcode = frame_gcode(settings, PlotterSettings(), _SQUARE_WITH_INSIDE)

    assert not re.search(r"^G1 ", gcode, flags=re.MULTILINE)
    moves = _moves(gcode)
    assert moves[-1] == (0.0, 0.0)
    # top-left anchor: the strokes' corner (10,10 in the SVG) lands on the origin 25,25
    corners = {(25.0, 25.0), (75.0, 25.0), (75.0, 75.0), (25.0, 75.0)}
    assert set(moves[:-1]) == corners, "the interior stroke must not appear, and origin must be applied"
    assert moves[0] == moves[-2], "the frame closes on itself"


def _drawn_points(
    settings: GuiSettings, svg: bytes, plotter_settings: PlotterSettings | None = None
) -> list[tuple[float, float]]:
    import tempfile  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    from plotter_core.gcode.direct_svg import build_svg_gcode  # noqa: PLC0415

    with tempfile.NamedTemporaryFile(suffix=".svg", delete=False) as handle:
        handle.write(svg)
    try:
        gcode, _ = build_svg_gcode(Path(handle.name), settings, plotter_settings or PlotterSettings())
    finally:
        Path(handle.name).unlink()
    body = gcode.strip().splitlines()[:-1]  # the trailing home move is not the drawing
    return [
        (float(m.group(1)), float(m.group(2)))
        for line in body
        if (m := re.match(r"G[01] X(-?[\d.]+) Y(-?[\d.]+)", line.strip()))
    ]


def _bbox(points: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    xs, ys = [x for x, _ in points], [y for _, y in points]
    return min(xs), min(ys), max(xs), max(ys)


def test_top_left_anchor_puts_the_strokes_corner_at_the_origin() -> None:
    """Drawing bounds, not the SVG page: the square starts at 10,10 inside its page."""
    settings = _settings()
    x0, y0, _, _ = _bbox(_drawn_points(settings, _SQUARE_WITH_INSIDE))
    assert (x0, y0) == pytest.approx((25.0, 25.0), abs=0.01)


@pytest.mark.parametrize(
    ("anchor", "fx", "fy"),
    [("middle_center", 0.5, 0.5), ("bottom_right", 1.0, 1.0), ("top_center", 0.5, 0.0), ("middle_left", 0.0, 0.5)],
)
def test_the_chosen_anchor_of_the_drawing_lands_on_the_origin(anchor: str, fx: float, fy: float) -> None:
    settings = _settings()
    settings.work_zero_anchor = anchor
    x0, y0, x1, y1 = _bbox(_drawn_points(settings, _SQUARE_WITH_INSIDE))
    assert (x1 - x0, y1 - y0) == pytest.approx((50.0, 50.0), abs=0.01)
    assert (x0 + fx * (x1 - x0), y0 + fy * (y1 - y0)) == pytest.approx((25.0, 25.0), abs=0.01)


def test_a_centered_drawing_larger_than_the_canvas_is_still_refused() -> None:
    settings = _settings()
    settings.work_zero_anchor = "middle_center"
    canvas = PlotterSettings(machine_x_travel_mm=255.0, machine_y_travel_mm=40.0)  # the square is 50 mm tall
    with pytest.raises(ValueError, match="canvas"):
        _drawn_points(settings, _SQUARE_WITH_INSIDE, canvas)


def test_the_frame_follows_the_anchor() -> None:
    settings = _settings()
    settings.work_zero_anchor = "middle_center"
    moves = _moves(frame_gcode(settings, PlotterSettings(), _SQUARE_WITH_INSIDE))[:-1]
    assert _bbox(moves) == pytest.approx((0.0, 0.0, 50.0, 50.0), abs=0.01)


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
