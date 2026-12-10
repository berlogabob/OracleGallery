"""GUI settings persistence: load/save GuiSettings + symbol-scale JSON files,
and pushing settings into the oracle runtime store.

Split out of support.py (mechanical extraction, no behavior change) to keep
that module under the repo's file-size budget.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import asdict
from pathlib import Path

from nejedraw_common.config import OracleSupervisorSettings, ensure_parent
from nejedraw_common.gui_settings import (
    GUI_DEFAULTS,
    GuiSettings,
    _repair_xy_acceleration,
    gui_settings_to_plotter_config,
    sync_z_from_pulses,
)
from nejedraw_common.logging import append_log
from nejedraw_common.models import SystemMode
from nejedraw_common.store import OracleRuntimeStore
from nejedraw_common.z_positions import PULSE_CEILING_US, PULSE_FLOOR_US, ZPulseRange, pulse_for_z

from .support import default_gui_settings_path


def load_gui_settings(path: Path | None = None) -> GuiSettings:
    settings_path = path or default_gui_settings_path()
    base = GuiSettings()
    if not settings_path.exists():
        base.apply_system_mode()
        return base
    try:
        payload = json.loads(settings_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("not a JSON object")
    except (OSError, ValueError) as exc:
        # A GUI that will not start needs someone on site; defaults and a kept copy do not.
        settings_path.replace(settings_path.with_suffix(".corrupt.json"))
        append_log("gui", f"Settings unreadable ({exc}); kept as .corrupt.json, using defaults", level="error")
        base.apply_system_mode()
        return base
    merged = asdict(base)
    if "system_mode" not in payload:
        run_mode = str(payload.get("run_mode", base.run_mode))
        if run_mode == "test":
            payload["system_mode"] = SystemMode.TEST.value
        else:
            payload["system_mode"] = SystemMode.EXHIBITION.value
    merged.update({key: value for key, value in payload.items() if key in merged})
    merged["xy_acceleration_mm_s2"] = _repair_xy_acceleration(float(merged.get("xy_acceleration_mm_s2", 0.0) or 0.0))
    _migrate_z_pulses(payload, merged)
    _repair_z_pulses(merged)
    _repair_feeds(merged)
    settings = GuiSettings(**merged)
    settings.apply_system_mode()
    sync_z_from_pulses(settings)
    return settings


def _repair_z_pulses(merged: dict) -> None:
    """Put any Z position that is not a servo pulse back to its default.

    One settings file in the field carried z_top_soft_us = 7, which derives a pen-up height
    of Z+174 mm: past the axis, refused by the board, and enough to make a sheet's estimate
    read 1499 minutes of pen lifts. Whatever wrote it, a value outside the servo's range is
    not a position the operator chose, and silently keeping it costs a print.
    """
    for key in ("z_top_mech_us", "z_top_soft_us", "z_load_us", "z_bottom_soft_us", "z_bottom_mech_us"):
        if not PULSE_FLOOR_US <= int(merged.get(key, 0)) <= PULSE_CEILING_US:
            merged[key] = GUI_DEFAULTS[key]


def _repair_feeds(merged: dict) -> None:
    """A feed of 0, negative, NaN or text becomes G1 F0 / Fnan, which the board refuses mid-job."""
    for key in ("travel_rate", "draw_rate", "z_feed_mm_min"):
        try:
            value = float(merged.get(key, math.nan))
        except (TypeError, ValueError):
            value = math.nan
        merged[key] = value if math.isfinite(value) and value > 0 else GUI_DEFAULTS[key]


def _migrate_z_pulses(payload: dict, merged: dict) -> None:
    """A settings file written before the five named positions has only millimetres.

    Derive the microseconds from them so the first launch after the change leaves the pen
    exactly where it was, instead of snapping to the shipped defaults. The round trip can
    shift a target by up to half a microsecond of rounding -- 0.04 Z units, about 11 microns
    of real pen travel -- which is far below the servo's own dead band.
    """
    if "z_top_soft_us" in payload:
        return
    pulses = ZPulseRange(top_us=int(merged["z_pulse_top_us"]), bottom_us=int(merged["z_pulse_bottom_us"]))
    merged["z_top_soft_us"] = pulse_for_z(float(merged["z_up_mm"]), pulses)
    merged["z_bottom_soft_us"] = pulse_for_z(float(merged["z_down_mm"]), pulses)
    merged["z_load_us"] = pulse_for_z(float(merged["z_fix_mm"]), pulses)
    merged["z_top_mech_us"] = merged["z_top_soft_us"]
    merged["z_bottom_mech_us"] = max(int(merged["z_bottom_soft_us"]), int(merged["z_pulse_bottom_us"]))


def save_gui_settings(settings: GuiSettings, path: Path | None = None) -> None:
    settings.apply_system_mode()
    sync_z_from_pulses(settings)
    settings.xy_acceleration_mm_s2 = _repair_xy_acceleration(settings.xy_acceleration_mm_s2)
    settings_path = path or default_gui_settings_path()
    ensure_parent(settings_path)
    # Temp file then rename: a crash mid-write left truncated JSON and a GUI that would not start.
    tmp_path = settings_path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(asdict(settings), indent=2), encoding="utf-8")
    os.replace(tmp_path, settings_path)


def save_oracle_plotter_config(settings: GuiSettings) -> None:
    settings.apply_system_mode()
    store = OracleRuntimeStore(OracleSupervisorSettings().runtime_db_path)
    store.save_system_mode(settings.mode)
    store.save_plotter_config(gui_settings_to_plotter_config(settings))
    store.save_origin_filters(show_origins=settings.show_origins, print_origins=settings.print_origins)
