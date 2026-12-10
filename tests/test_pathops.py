"""Acceptance tests for the budgeted one-line joiner (shared/pathops.py).

Contract: join_with_budget(polylines, max_lifts, speck_mm=0.0, simplify_mm=0.0)
- polylines: list[list[tuple[float, float]]] in mm; one polyline == one pen-down stroke.
- max_lifts: allowed pen lifts between strokes -> output has at most max_lifts + 1 strokes.
- Merging is greedy shortest-jump-first over stroke endpoints (either end, reversal allowed),
  so the longest jumps are the ones left as pen lifts.
- speck_mm: strokes whose bbox diagonal is below this are dropped before joining.
- simplify_mm: Douglas-Peucker tolerance applied to the joined output.
- Input must never be mutated.
"""

import copy
import math
import random
import time

from nejedraw_common.pathops import join_with_budget


def _points(polylines):
    return {point for polyline in polylines for point in polyline}


def _strokes(n, rng, span=200.0):
    out = []
    for _ in range(n):
        x, y = rng.uniform(0, span), rng.uniform(0, span)
        out.append([(x, y), (x + rng.uniform(1, 5), y + rng.uniform(1, 5))])
    return out


def test_empty_input():
    assert join_with_budget([], 0) == []


def test_budget_zero_is_single_stroke():
    strokes = _strokes(5, random.Random(1))
    original = copy.deepcopy(strokes)
    joined = join_with_budget(strokes, 0)
    assert len(joined) == 1
    assert _points(original) <= _points(joined)
    assert strokes == original  # input not mutated


def test_budget_is_respected():
    strokes = _strokes(10, random.Random(2))
    joined = join_with_budget(strokes, 3)
    assert len(joined) <= 4
    assert _points(strokes) <= _points(joined)


def test_ample_budget_is_identity():
    strokes = _strokes(6, random.Random(3))
    assert join_with_budget(strokes, len(strokes) - 1) == strokes
    assert join_with_budget(strokes, 1024) == strokes


def test_shortest_jump_merges_first():
    near_a = [(0.0, 0.0), (1.0, 0.0)]
    near_b = [(1.1, 0.0), (2.0, 0.0)]
    far = [(100.0, 0.0), (101.0, 0.0)]
    joined = join_with_budget([near_a, near_b, far], 1)
    assert len(joined) == 2
    merged = max(joined, key=len)
    assert _points([near_a, near_b]) <= set(merged)
    assert [tuple(p) for p in min(joined, key=len)] == far


def test_speck_drop():
    speck = [(50.0, 50.0), (50.05, 50.05)]
    real = [(0.0, 0.0), (10.0, 0.0)]
    joined = join_with_budget([real, speck], 1024, speck_mm=0.5)
    assert joined == [real]


def test_simplify_collinear():
    wiggly = [[(0.0, 0.0), (1.0, 0.001), (2.0, 0.0), (3.0, 0.001), (4.0, 0.0)]]
    joined = join_with_budget(wiggly, 1024, simplify_mm=0.1)
    assert len(joined) == 1
    assert len(joined[0]) == 2
    assert joined[0][0] == (0.0, 0.0) and joined[0][-1] == (4.0, 0.0)


def test_thousand_strokes_under_two_seconds():
    strokes = _strokes(1000, random.Random(4))
    start = time.monotonic()
    joined = join_with_budget(strokes, 10)
    assert time.monotonic() - start < 2.0
    assert len(joined) <= 11


def test_flat_anisotropic_cloud_joins_fast():
    # A wide, flat hatch (200 x 2 mm) must not degrade the endpoint grid to a
    # single row of overcrowded cells.
    rng = random.Random(9)
    strokes = []
    for _ in range(2000):
        x, y = rng.uniform(0, 200.0), rng.uniform(0, 2.0)
        strokes.append([(x, y), (x + rng.uniform(0.5, 2.0), y)])
    start = time.monotonic()
    joined = join_with_budget(strokes, 10)
    assert time.monotonic() - start < 2.0
    assert len(joined) <= 11


def _pen_up_travel(polylines, start=(0.0, 0.0)) -> float:  # type: ignore[no-untyped-def]
    total, here = 0.0, start
    for stroke in polylines:
        total += math.dist(here, stroke[0])
        here = stroke[-1]
    return total


def test_order_strokes_draws_the_nearest_stroke_next_and_flips_it() -> None:
    """Generation order sent the pen across the sheet and back between neighbouring strokes."""
    from nejedraw_common.pathops import order_strokes  # noqa: PLC0415

    far, near_backwards, middle = [(100.0, 0.0), (110.0, 0.0)], [(5.0, 0.0), (1.0, 0.0)], [(50.0, 0.0), (60.0, 0.0)]
    ordered = order_strokes([far, near_backwards, middle])

    assert ordered == [[(1.0, 0.0), (5.0, 0.0)], middle, far]
    assert _pen_up_travel(ordered) < _pen_up_travel([far, near_backwards, middle])


def test_order_strokes_keeps_every_stroke_and_joins_touching_ones() -> None:
    import random  # noqa: PLC0415

    from nejedraw_common.pathops import order_strokes  # noqa: PLC0415

    random.seed(3)
    strokes = [[(random.uniform(0, 200), random.uniform(0, 200)) for _ in range(3)] for _ in range(500)]
    ordered = order_strokes(strokes, merge_mm=0.0)
    assert sorted(map(sorted, ordered)) == sorted(map(sorted, strokes))
    assert _pen_up_travel(ordered) < _pen_up_travel(strokes) / 5

    touching = order_strokes([[(0.0, 0.0), (10.0, 0.0)], [(10.05, 0.0), (20.0, 0.0)]])
    assert touching == [[(0.0, 0.0), (10.0, 0.0), (20.0, 0.0)]]
