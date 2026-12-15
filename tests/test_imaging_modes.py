from __future__ import annotations

import io
import math
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from neje_oracle.blocks.imaging.modes import (
    MODES,
    hatch,
    image_to_polylines,
    image_to_svg,
    load_tone,
    order_serpentine,
    polylines_to_svg,
    tone_to_polylines,
    travel_length_mm,
    travel_preview_svg,
)
from plotter_core.gcode.svg_gcode import generate_absolute_svg_gcode


def _png(image: Image.Image) -> bytes:
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


@pytest.mark.parametrize("mode", ["hatch", "contour"])
def test_tone_to_polylines_matches_image_to_polylines(mode):
    """image_to_polylines is now load_tone + tone_to_polylines. Same tone in, same strokes out --
    proves the split is behaviour-preserving rather than merely compiling."""
    gradient = np.tile(np.linspace(0, 255, 60, dtype=np.uint8), (60, 1))
    data = _png(Image.fromarray(gradient, mode="L"))
    tone = load_tone(data, width_mm=60.0, height_mm=60.0, cell_mm=1.0)
    assert tone_to_polylines(tone, mode=mode) == image_to_polylines(
        data, mode=mode, width_mm=60.0, height_mm=60.0, cell_mm=1.0
    )


def test_unknown_mode_is_reported_before_the_image_is_read():
    """The guard must stay in front of load_tone: a typo'd mode with an unreadable payload should
    say which is wrong, not blame the bytes."""
    with pytest.raises(ValueError, match="unknown mode"):
        image_to_polylines(b"not an image", mode="nope", width_mm=10.0, height_mm=10.0)


def _bucket_draw_lengths(polylines: list[list[tuple[float, float]]], width_mm: float) -> list[float]:
    buckets = [0.0] * 8
    bucket_width = width_mm / len(buckets)
    boundaries = [bucket_width * index for index in range(1, len(buckets))]
    for polyline in polylines:
        for start, end in zip(polyline, polyline[1:], strict=False):
            length = math.dist(start, end)
            if length == 0:
                continue
            parameters = [0.0, 1.0]
            if start[0] != end[0]:
                parameters.extend(
                    (boundary - start[0]) / (end[0] - start[0])
                    for boundary in boundaries
                    if 0 < (boundary - start[0]) / (end[0] - start[0]) < 1
                )
            parameters.sort()
            for first, second in zip(parameters, parameters[1:], strict=False):
                midpoint = start[0] + (end[0] - start[0]) * (first + second) / 2
                bucket = min(7, max(0, int(midpoint / bucket_width)))
                buckets[bucket] += length * (second - first)
    return buckets


def test_all_modes_registered() -> None:
    assert set(MODES) == {
        "halftone",
        "hatch",
        "dither",
        "contour",
        "trace",
        "crosshatch",
        "flow",
        "spiral",
        "wave",
        "stipple",
        "squiggle",
        "tsp",
        "ridgeline",
        "matrix",
        "engraving",
        "wordart",
        "circuit",
        "maze",
        "weave",
        "moire",
        "voronoi",
        "dotdot",
        "scribble",
        "shatter",
        "ripple",
        "sunburst",
        "scales",
        "bricks",
        "stitch",
        "guilloche",
        "edges",
        "hilbert",
        "ascii",
        "truchet",
        "rings",
        "lowpoly",
        "barcode",
        "quadtree",
        "circlepack",
        "stringart",
    }


def test_solid_white_produces_no_ink() -> None:
    data = _png(Image.new("L", (64, 64), 255))
    for mode in MODES:
        assert image_to_polylines(data, mode=mode, width_mm=64, height_mm=64) == []


def test_monotonic_ink_vs_brightness() -> None:
    """Ink density must fall as the image gets lighter — for the tone modes.

    trace, edges, ridgeline and dotdot are excluded on purpose, not because they fail: none is
    a tone renderer. trace follows strokes, and a smooth gradient has none; edges and ridgeline respond
    to changes in darkness, which a linear gradient holds constant. Their own suites cover them
    (tests/test_imaging_trace.py, tests/test_mode_edges.py, tests/test_mode_ridgeline.py).
    """
    gradient = np.tile(np.arange(256, dtype=np.uint8), (64, 1))
    data = _png(Image.fromarray(gradient, mode="L"))
    tone = load_tone(data, width_mm=80, height_mm=20, cell_mm=1)
    for name, mode in MODES.items():
        # edges draws where brightness changes and ridgeline turns tone into displacement;
        # a linear gradient has constant change, so neither is an ink-follows-darkness mode.
        # dotdot's ink is mostly its numerals, and how much ink a number costs depends on how
        # many digits it has, not on the tone under it -- its own suite pins the point density
        # instead (tests/test_mode_dotdot.py). sunburst is radial and this check measures
        # VERTICAL STRIPS: its outermost strips are reached by only a narrow wedge of rays, so
        # the darkest strip reads slightly under its neighbour even though ink falls to zero
        # across the sheet. tests/test_mode_sunburst.py measures it with that geometry in mind.
        # stringart draws one thread from rim to rim: ink lands along a chord's whole length,
        # including the paper it only crosses to reach the dark side, so a vertical strip
        # counts through-traffic. tests/test_mode_stringart.py measures where the thread
        # spends its length instead, which is the same claim without the geometry in the way.
        if name in ("trace", "edges", "ridgeline", "dotdot", "sunburst", "stringart"):
            continue
        if name == "halftone":
            polylines = mode(tone, angle_deg=0.0)
        elif name == "contour":
            polylines = mode(tone, bands=8)
        else:
            polylines = mode(tone)
        buckets = _bucket_draw_lengths(polylines, tone.width_mm)
        assert buckets[0] > buckets[-1], (name, buckets)
        # flow gets a looser bar between adjacent buckets, not a free pass: the overall
        # fall is still asserted above. The scanline modes lay down a fine threshold ladder
        # and quantise smoothly, whereas flow places whole streamlines — at the light end
        # its spacing is ~3 mm, so a 10 mm bucket holds about three lines and one line
        # either way is a third of the bucket. That is placement granularity, not a break
        # in the density-from-darkness mapping.
        tolerance = 1.4 if name == "flow" else 1.15
        assert all(right <= left * tolerance + 0.01 for left, right in zip(buckets, buckets[1:], strict=False)), (
            name,
            buckets,
        )


def test_hatch_coverage_on_solid_black() -> None:
    data = _png(Image.new("L", (64, 64), 0))
    tone = load_tone(data, width_mm=100, height_mm=100, cell_mm=1)
    draw, _ = travel_length_mm(hatch(tone, line_spacing_mm=2.0, angle_deg=0.0))
    assert draw == pytest.approx(5_000, rel=0.05)


def test_gcode_roundtrip_all_modes(tmp_path: Path) -> None:
    y, x = np.indices((64, 64))
    pixels = ((17 * x + 31 * y + x * y) % 256).astype(np.uint8)
    data = _png(Image.fromarray(pixels, mode="L"))
    width_mm = 40.0
    height_mm = 30.0

    for mode in MODES:
        svg_path = tmp_path / f"{mode}.svg"
        svg_path.write_text(
            image_to_svg(
                data,
                mode=mode,
                width_mm=width_mm,
                height_mm=height_mm,
                cell_mm=1.0,
            )
        )
        gcode = generate_absolute_svg_gcode(
            svg_path,
            sample_step_mm=1.0,
            travel_rate=5_000.0,
            draw_rate=1_800.0,
            pen_up_command="M5",
            pen_down_command="M3 S15",
        )
        assert "G21" in gcode and "G90" in gcode
        assert "M3 S15" in gcode and "M5" in gcode
        for line in gcode.splitlines():
            if not line.startswith(("G0 X", "G1 X")):
                continue
            coordinates = {part[0]: float(part[1:]) for part in line.split()[1:]}
            assert -0.01 <= coordinates["X"] <= width_mm + 0.01
            assert -0.01 <= coordinates["Y"] <= height_mm + 0.01


def test_segment_cap_raises() -> None:
    y, x = np.indices((64, 64))
    data = _png(Image.fromarray(((x + y) % 2 * 255).astype(np.uint8), mode="L"))
    with pytest.raises(ValueError, match="max_segments"):
        image_to_polylines(
            data,
            mode="dither",
            width_mm=20,
            height_mm=20,
            cell_mm=0.25,
            max_segments=100,
        )


def test_halftone_at_gui_defaults_survives_a_dense_image() -> None:
    """The shipped defaults must render, not dead-end on the segment cap.

    cell_mm=1.5 used to be the default: 10 000 cells over a 150 mm frame, past the 40k
    cap before a single vertex was placed, so every real photo produced a blank preview.
    """
    noise = np.random.default_rng(0).integers(40, 200, size=(512, 512), dtype=np.uint8)
    data = _png(Image.fromarray(noise, mode="L"))
    polylines = image_to_polylines(data, mode="halftone", width_mm=150.0, height_mm=150.0, cell_mm=3.0)
    assert polylines


def test_travel_preview_is_screen_only_and_never_reaches_the_plotter() -> None:
    """The preview draws pen-up moves in red. If those leak into the print path the pen
    draws every one of them, so the two serializers must stay separate."""
    polylines = [[(0.0, 0.0), (10.0, 0.0)], [(30.0, 30.0), (40.0, 30.0)]]
    printed = polylines_to_svg(polylines, width_mm=50, height_mm=50)
    preview = travel_preview_svg(polylines, width_mm=50, height_mm=50)

    assert "<line" not in printed and "#c4623f" not in printed
    assert 'width="50mm" height="50mm"' in printed
    # One hop from the origin to stroke one, one from stroke one's end to stroke two.
    assert preview.count("<line") == 2
    assert preview.count("<polyline") == printed.count("<polyline")
    # A non-square frame must not be serialized as a square.
    assert 'width="40mm" height="90mm"' in travel_preview_svg(polylines, width_mm=40, height_mm=90)


def test_unknown_mode_raises() -> None:
    data = _png(Image.new("L", (1, 1), 255))
    with pytest.raises(ValueError) as error:
        image_to_polylines(data, mode="no_such_mode", width_mm=10, height_mm=10, cell_mm=1)
    message = str(error.value)
    assert all(name in message for name in MODES)


def test_serpentine_reduces_travel() -> None:
    gradient = np.tile(np.arange(256, dtype=np.uint8), (128, 1))
    tone = load_tone(
        _png(Image.fromarray(gradient, mode="L")),
        width_mm=100,
        height_mm=100,
        cell_mm=1,
    )
    polylines = hatch(tone, line_spacing_mm=2.0, angle_deg=0.0)
    assert travel_length_mm(order_serpentine(polylines))[1] < travel_length_mm(polylines)[1]


def test_conversion_does_not_become_pathologically_slow() -> None:
    """Guard against an accidentally quadratic rewrite, not a benchmark.

    A tight wall-clock bound is the wrong instrument here: this ran in 0.3s on a
    dev laptop and 3.1s on a shared CI runner under `coverage`, whose tracing
    inflates pure-Python loops several-fold. That flakiness teaches people to
    ignore CI, which costs more than the test is worth.

    The budget is therefore generous — it still catches the regression that
    matters (an O(n^2) rewrite is orders of magnitude, not a factor of two) while
    tolerating slow, instrumented, contended hardware.
    """
    gradient = np.tile(np.arange(256, dtype=np.uint8), (1024, 4))
    data = _png(Image.fromarray(gradient, mode="L"))
    budget_seconds = 30.0
    timings = {}
    for mode in MODES:
        started = time.perf_counter()
        image_to_polylines(
            data,
            mode=mode,
            width_mm=200,
            height_mm=200,
            cell_mm=1,
            max_segments=2_000_000,
        )
        timings[mode] = time.perf_counter() - started
        assert timings[mode] < budget_seconds, timings
    print("timings:", ", ".join(f"{mode}={value:.3f}s" for mode, value in timings.items()))


def _uniform(value: int, size: int = 128) -> bytes:
    return _png(Image.new("L", (size, size), value))


def test_halftone_covers_rotated_field() -> None:
    """A rotated lattice must still reach the sheet corners, not leave an octagon."""
    polylines = image_to_polylines(
        _uniform(128),
        mode="halftone",
        width_mm=100.0,
        height_mm=100.0,
        cell_mm=2.0,
        angle_deg=45.0,
        max_segments=200_000,
    )
    points = [point for polyline in polylines for point in polyline]
    assert points
    corners = {"tl": False, "tr": False, "bl": False, "br": False}
    for x, y in points:
        if x < 15 and y < 15:
            corners["tl"] = True
        elif x > 85 and y < 15:
            corners["tr"] = True
        elif x < 15 and y > 85:
            corners["bl"] = True
        elif x > 85 and y > 85:
            corners["br"] = True
    assert all(corners.values()), f"rotated halftone left corners bare: {corners}"


def test_hatch_midtone_is_not_solid() -> None:
    """Tone must come from line density; a fixed threshold makes every photo solid."""

    def draw_mm(value: int) -> float:
        polylines = image_to_polylines(
            _uniform(value),
            mode="hatch",
            width_mm=100.0,
            height_mm=100.0,
            cell_mm=0.5,
            line_spacing_mm=1.5,
        )
        return travel_length_mm(polylines)[0]

    black, mid, light = draw_mm(0), draw_mm(128), draw_mm(210)
    assert black > 0
    assert mid < black * 0.8, f"midtone {mid:.0f}mm vs black {black:.0f}mm — no shading"
    assert light < mid, f"light {light:.0f}mm not lighter than mid {mid:.0f}mm"


def test_lift_budget_zero_collapses_any_mode_to_one_stroke() -> None:
    gradient = np.tile(np.linspace(0, 255, 60, dtype=np.uint8), (60, 1))
    data = _png(Image.fromarray(gradient, mode="L"))
    for mode in ("hatch", "contour"):
        polylines = image_to_polylines(data, mode=mode, width_mm=60.0, height_mm=60.0, cell_mm=1.0, lift_budget=0)
        assert len(polylines) == 1, mode


def test_lift_budget_default_changes_nothing() -> None:
    gradient = np.tile(np.linspace(0, 255, 60, dtype=np.uint8), (60, 1))
    data = _png(Image.fromarray(gradient, mode="L"))
    baseline = image_to_polylines(data, mode="hatch", width_mm=60.0, height_mm=60.0, cell_mm=1.0)
    assert (
        image_to_polylines(data, mode="hatch", width_mm=60.0, height_mm=60.0, cell_mm=1.0, lift_budget=1024) == baseline
    )


def test_wave_orientation_and_connect_rows() -> None:
    from neje_oracle.blocks.imaging.modes import wave

    gradient = np.tile(np.linspace(40, 215, 60, dtype=np.uint8), (60, 1))
    data = _png(Image.fromarray(gradient, mode="L"))
    tone = load_tone(data, width_mm=60.0, height_mm=60.0, cell_mm=1.0)

    def _extent(stroke, axis):
        values = [point[axis] for point in stroke]
        return max(values) - min(values)

    horizontal_stroke = max(wave(tone), key=len)
    vertical_stroke = max(wave(tone, orientation="vertical"), key=len)
    assert _extent(horizontal_stroke, 0) > _extent(horizontal_stroke, 1)
    assert _extent(vertical_stroke, 1) > _extent(vertical_stroke, 0)

    assert len(wave(tone, connect_rows=True)) == 1
    assert len(wave(tone, orientation="vertical", connect_rows=True)) == 1


def test_flow_dash_mm_breaks_streamlines() -> None:
    from neje_oracle.blocks.imaging.modes import flow

    rng = np.random.default_rng(7)
    blob = rng.integers(30, 220, size=(60, 60), dtype=np.uint8)
    data = _png(Image.fromarray(blob, mode="L"))
    tone = load_tone(data, width_mm=60.0, height_mm=60.0, cell_mm=1.0)

    continuous = flow(tone)
    dashed = flow(tone, dash_mm=3.0)
    assert len(dashed) > len(continuous)

    def _path_length(stroke):
        return sum(math.dist(stroke[i - 1], stroke[i]) for i in range(1, len(stroke)))

    assert max(_path_length(stroke) for stroke in dashed) <= 3.0 * 1.5

    # Dashes must leave real gaps: no consecutive strokes may abut (a zero-length
    # travel is an extra pen lift, not a dash), and skipped gap material means
    # measurably less ink than the continuous version.
    gaps = [math.dist(dashed[i - 1][-1], dashed[i][0]) for i in range(1, len(dashed))]
    assert min(gaps) > 0.05
    assert sum(_path_length(stroke) for stroke in dashed) <= 0.85 * sum(_path_length(stroke) for stroke in continuous)


def test_spiral_turns_stay_apart_and_in_step_on_black() -> None:
    """Neighbouring turns used to wobble out of step and swing past each other, so dark
    areas read as paired lines and moire bands. Along any ray, the gap between consecutive
    turns must stay close to the pitch."""
    from neje_oracle.blocks.imaging.modes import ToneGrid, spiral  # noqa: PLC0415

    pitch = 1.0
    tone = ToneGrid(darkness=np.ones((40, 40)), cell_mm=1.0, width_mm=40.0, height_mm=40.0)
    lines = spiral(tone, pitch_mm=pitch, amplitude_mm=0.6, min_darkness=0.05)
    for ray in (0.3, 1.9, 4.0):
        dx, dy = math.cos(ray), math.sin(ray)
        hits = []
        for line in lines:
            for (x0, y0), (x1, y1) in zip(line, line[1:], strict=False):
                # where the segment crosses the ray's line through the centre, on the ray side
                s0 = (x0 - 20) * dy - (y0 - 20) * dx
                s1 = (x1 - 20) * dy - (y1 - 20) * dx
                if s0 * s1 > 0 or s0 == s1:
                    continue
                t = s0 / (s0 - s1)
                px, py = x0 + t * (x1 - x0) - 20, y0 + t * (y1 - y0) - 20
                along = px * dx + py * dy
                if 5 < along < 18:
                    hits.append(along)
        hits.sort()
        gaps = [b - a for a, b in zip(hits, hits[1:], strict=False)]
        assert len(gaps) > 5, "the ray should cross several turns"
        assert min(gaps) > 0.1 * pitch, f"turns touch along ray {ray}: {min(gaps):.2f} mm"
        assert max(gaps) < 1.9 * pitch, f"turns pair up along ray {ray}: {max(gaps):.2f} mm gap"


def test_spiral_wave_slope_stays_capped_on_black() -> None:
    """At the start of each doubling band the waves used to be steep (slope ~1.4), so
    in-phase neighbours sat ~0.57*pitch apart across the slope and printed as dark rings.
    The wave's slope relative to the baseline must stay at or under 45 degrees."""
    from neje_oracle.blocks.imaging.modes import ToneGrid, spiral  # noqa: PLC0415

    tone = ToneGrid(darkness=np.ones((80, 80)), cell_mm=1.0, width_mm=80.0, height_mm=80.0)
    (line,) = spiral(tone, pitch_mm=1.0, amplitude_mm=0.6, min_darkness=0.05, one_line=True)
    worst = 0.0
    for (x0, y0), (x1, y1) in zip(line, line[1:], strict=False):
        mx, my = (x0 + x1) / 2 - 40, (y0 + y1) / 2 - 40
        radius = math.hypot(mx, my)
        if radius < 5:
            continue
        radial = abs((x1 - x0) * mx + (y1 - y0) * my) / radius
        tangential = abs((x1 - x0) * my - (y1 - y0) * mx) / radius
        worst = max(worst, radial / max(tangential, 1e-9))
    assert worst < 1.2, f"wave slope {worst:.2f} lets neighbouring turns merge"


def test_spiral_one_line_crosses_white_in_one_stroke() -> None:
    """Pen lifts at 0 must give spiral one pen-down, even through white."""
    from neje_oracle.blocks.imaging.modes import ToneGrid, tone_to_polylines  # noqa: PLC0415

    darkness = np.zeros((40, 40))
    darkness[:, 20:] = 1.0
    tone = ToneGrid(darkness=darkness, cell_mm=1.0, width_mm=40.0, height_mm=40.0)
    assert len(tone_to_polylines(tone, mode="spiral", lift_budget=1024, pitch_mm=1.0)) > 1
    lines = tone_to_polylines(tone, mode="spiral", lift_budget=0, pitch_mm=1.0)
    assert len(lines) == 1
    assert max(math.hypot(x - 20, y - 20) for x, y in lines[0]) <= 20.5


def test_spiral_band_edges_keep_even_spacing() -> None:
    """Where the wave count doubles, an N-cycle turn sat next to a 2N-cycle turn out of step,
    and the gap swung 0.54..1.5*pitch: a ring of paired lines at every band edge. Outside
    the centre, turn-to-turn gaps along any ray must stay near the pitch."""
    from neje_oracle.blocks.imaging.modes import ToneGrid, spiral  # noqa: PLC0415

    tone = ToneGrid(darkness=np.ones((240, 240)), cell_mm=0.5, width_mm=120.0, height_mm=120.0)
    (line,) = spiral(tone, pitch_mm=1.0, min_darkness=0.05, one_line=True)
    points = np.array(line) - 60.0
    gaps: list[float] = []
    for ray in np.linspace(0.0, math.tau, 37)[:-1]:
        dx, dy = math.cos(ray), math.sin(ray)
        a, b = points[:-1], points[1:]
        s0 = a[:, 0] * dy - a[:, 1] * dx
        s1 = b[:, 0] * dy - b[:, 1] * dx
        crossing = (s0 * s1 <= 0) & (s0 != s1)
        t = s0[crossing] / (s0[crossing] - s1[crossing])
        hits = (a[crossing] + (b[crossing] - a[crossing]) * t[:, None]) @ np.array([dx, dy])
        hits = np.sort(hits[(hits > 10) & (hits < 58)])
        gaps.extend(np.diff(hits))
    assert min(gaps) > 0.75, f"turns crowd at a band edge: {min(gaps):.2f} mm"
    assert max(gaps) < 1.25, f"turns pair up at a band edge: {max(gaps):.2f} mm"


def test_travel_preview_starts_at_work_zero_and_keeps_the_start_ring_in_view() -> None:
    """The ring marks where the pen stands at the start: the anchor point, not always the frame's
    corner. The viewBox reaches past the frame so the ring on an edge is not cut in half."""
    polylines = [[(10.0, 5.0), (30.0, 5.0)]]
    centred = travel_preview_svg(polylines, width_mm=40, height_mm=20, start=(20.0, 10.0))

    assert '<circle cx="20.00" cy="10.00"' in centred
    assert 'x1="20.00" y1="10.00" x2="10.00" y2="5.00"' in centred
    assert 'viewBox="-1.5 -1.5 43 23"' in travel_preview_svg(polylines, width_mm=40, height_mm=20)
