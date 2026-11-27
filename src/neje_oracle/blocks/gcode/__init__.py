"""Moved to plotter_core.gcode (drawing-tool split, step 3). Kept importable for one release.

The old dotted paths resolve to the SAME module objects, so a monkeypatch through an old
path still reaches the code that runs. shortcut: delete this package in step 6.
"""

import importlib
import sys

for _name in ["direct_svg", "estimate", "layout", "pen_cal", "sampling", "svg_gcode", "svg_metadata"]:
    sys.modules[f"{__name__}.{_name}"] = importlib.import_module(f"plotter_core.gcode.{_name}")
sys.modules[__name__] = importlib.import_module("plotter_core.gcode")
