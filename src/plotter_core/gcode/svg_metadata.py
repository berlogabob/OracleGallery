"""The data-neje-* attributes a normalized SVG carries: scale, base diameter, canvas, offset.

Read by G-code generation, written by the Oracle's symbol normalizer, so it lives on the
shared side.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

CANONICAL_CANVAS_SIZE = 1000.0

CANONICAL_BASE_DIAMETER = 720.0


@dataclass(frozen=True)
class NormalizedSvgMetadata:
    normalized: bool
    scale: float
    base_diameter: float
    canvas_size: float
    center_y_offset: float = 0.0


def _read_float_attr(element: ET.Element, key: str, default: float) -> float:
    raw_value = element.get(key)
    if raw_value is None:
        return default
    try:
        return float(raw_value)
    except ValueError:
        return default


def read_normalized_svg_metadata(svg_path: Path) -> NormalizedSvgMetadata:
    root = ET.parse(svg_path).getroot()
    return NormalizedSvgMetadata(
        normalized=root.get("data-neje-normalized") == "true",
        scale=_read_float_attr(root, "data-neje-scale", 1.0),
        base_diameter=_read_float_attr(root, "data-neje-base-diameter", CANONICAL_BASE_DIAMETER),
        canvas_size=_read_float_attr(root, "data-neje-canvas-size", CANONICAL_CANVAS_SIZE),
        center_y_offset=_read_float_attr(root, "data-neje-center-y-offset", 0.0),
    )
