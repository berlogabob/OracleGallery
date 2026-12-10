"""Two-point registration: put a drawing onto two marks already on the paper.

The operator jogs to mark A and mark B; the drawing's own A and B land on them, rotated,
scaled and moved (a similarity transform). The same transform is what a camera will feed
later (roadmap Tier 3 #9). Points are complex numbers: z' = k*z + t, where k carries
rotation and scale in one value.
"""

from __future__ import annotations

import cmath
from dataclasses import dataclass

Point = tuple[float, float]

MIN_SPAN_MM = 10.0  # marks closer than this amplify a 0.1 mm jog error into a visible twist


@dataclass(frozen=True)
class Registration:
    k: complex
    t: complex

    @property
    def scale(self) -> float:
        return abs(self.k)

    @property
    def rotation_deg(self) -> float:
        return cmath.phase(self.k) * 180.0 / cmath.pi

    def apply(self, point: Point) -> Point:
        z = self.k * complex(*point) + self.t
        return z.real, z.imag

    def apply_all(self, polylines: list[list[Point]]) -> list[list[Point]]:
        return [[self.apply(point) for point in polyline] for polyline in polylines]


def register_two_points(drawing_a: Point, drawing_b: Point, machine_a: Point, machine_b: Point) -> Registration:
    """The transform taking the drawing's A and B exactly onto the measured machine A and B."""
    da, db, ma, mb = (complex(*p) for p in (drawing_a, drawing_b, machine_a, machine_b))
    for name, span in (("drawing", abs(db - da)), ("measured", abs(mb - ma))):
        if span < MIN_SPAN_MM:
            raise ValueError(f"{name} marks are {span:.1f} mm apart; need at least {MIN_SPAN_MM:g} mm")
    k = (mb - ma) / (db - da)
    return Registration(k=k, t=ma - k * da)
