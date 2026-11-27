from __future__ import annotations

import contextlib
import inspect
import json
import os
import tempfile
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, cast

from nejedraw_common.config import OracleSupervisorSettings, PlotterSettings, _repo_root
from nejedraw_common.gui_settings import GUI_DEFAULTS, GuiSettings, NumericGuiDefaultKey
from nejedraw_common.models import RuntimeStatus
from nejedraw_common.store import OracleRuntimeStore, PlotterStore
from plotter_core.gcode.direct_svg import build_svg_gcode
from plotter_core.gcode.estimate import estimate, limits_for

from ..imaging.modes import Polylines, polylines_to_svg


class _NumericField(Protocol):
    @property
    def value(self) -> str | int | float | None: ...


def _field_or_default(fields: Mapping[str, _NumericField], key: NumericGuiDefaultKey) -> float:
    default = cast(int | float, GUI_DEFAULTS.get(key))
    value = fields[key].value
    # Only a cleared field falls back: 0 is a real value (origin 0/0, acceleration 0).
    return float(default if value is None or value == "" else value)


def default_gui_settings_path() -> Path:
    # Env-overridable like every other writable path: save_gui_settings() writes here,
    # so without an override a test that persists settings overwrites the operator's
    # live machine calibration. tests/conftest.py redirects this to a sandbox.
    return Path(os.getenv("NEJE_GUI_SETTINGS_PATH", str(_repo_root() / "runtime" / "gui_settings.json")))


def read_upload_content_bytes(content: Any) -> bytes:
    if isinstance(content, bytes):
        return content
    if isinstance(content, str):
        return content.encode("utf-8")

    if hasattr(content, "seek"):
        with contextlib.suppress(OSError, ValueError):
            content.seek(0)
    value = content.getvalue() if hasattr(content, "getvalue") else content.read()
    if isinstance(value, str):
        return value.encode("utf-8")
    return bytes(value or b"")


async def read_upload_event_payload(event: Any) -> tuple[str, bytes]:
    upload_file = getattr(event, "file", None)
    if upload_file is not None:
        name = str(getattr(upload_file, "name", "") or getattr(event, "name", "") or "uploaded.svg")
        value = upload_file.read()
        if inspect.isawaitable(value):
            value = await value
        if isinstance(value, str):
            return name, value.encode("utf-8")
        return name, bytes(value or b"")

    content = getattr(event, "content", None)
    if content is None:
        raise ValueError("no file content")
    name = str(getattr(event, "name", "") or "uploaded.svg")
    return name, read_upload_content_bytes(content)


def read_plotter_status(db_path: Path | None = None, spool_root: Path | None = None) -> dict[str, Any]:
    plotter_settings = PlotterSettings()
    resolved_db_path = db_path or plotter_settings.db_path
    latest_manifest = latest_spool_manifest(spool_root or plotter_settings.spool_root)
    item_counts = _manifest_item_counts(latest_manifest)
    oracle_store = OracleRuntimeStore(OracleSupervisorSettings().runtime_db_path)
    oracle_control = oracle_store.load_print_control()
    if not resolved_db_path.exists():
        return {
            "status": "daemon_not_started",
            "message": "Plotter daemon has not created runtime state yet",
            "current_sheet_id": "",
            "last_sheet_path": "",
            "print_enabled": oracle_control.print_enabled,
            "operator_paused": oracle_control.operator_paused,
            "run_mode": oracle_control.run_mode,
            "dry_run": oracle_control.dry_run,
            "gcode_lines_sent": 0,
            "gcode_lines_total": 0,
            "gcode_progress_percent": 0.0,
            "current_row_index": 0,
            "row_count": 0,
            "current_cell_index": 0,
            "current_cell_in_row": 0,
            "row_cell_count": 0,
            "cells_completed": 0,
            "rows_completed": 0,
            "sheet_progress_percent": 0.0,
            "eta_seconds": None,
            "print_started_at": "",
            "updated_at": "",
            "latest_manifest": str(latest_manifest) if latest_manifest else "",
            "user_count": item_counts["user"],
            "idle_count": item_counts["idle"],
            "processed_symbols": item_counts["total"],
        }
    store = PlotterStore(resolved_db_path)
    state = store.load_runtime_state()
    control = oracle_store.load_print_control(store.load_control_state())
    return {
        "status": state.status.value,
        "message": state.message,
        "current_sheet_id": state.current_sheet_id,
        "last_sheet_path": state.last_sheet_path,
        "print_enabled": control.print_enabled,
        "operator_paused": control.operator_paused,
        "run_mode": control.run_mode,
        "dry_run": control.dry_run,
        "gcode_lines_sent": state.gcode_lines_sent,
        "gcode_lines_total": state.gcode_lines_total,
        "gcode_progress_percent": state.gcode_progress_percent,
        "eta_seconds": state.eta_seconds,
        "print_started_at": state.print_started_at,
        "current_row_index": state.current_row_index,
        "row_count": state.row_count,
        "current_cell_index": state.current_cell_index,
        "current_cell_in_row": state.current_cell_in_row,
        "row_cell_count": state.row_cell_count,
        "cells_completed": state.cells_completed,
        "rows_completed": state.rows_completed,
        "sheet_progress_percent": state.sheet_progress_percent,
        "updated_at": state.updated_at.isoformat(),
        "latest_manifest": str(latest_manifest) if latest_manifest else "",
        "user_count": item_counts["user"],
        "idle_count": item_counts["idle"],
        "processed_symbols": item_counts["total"],
    }


def latest_spool_manifest(spool_root: Path) -> Path | None:
    if not spool_root.exists():
        return None
    manifests = sorted(spool_root.glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    return manifests[0] if manifests else None


def sheet_minutes(
    settings: GuiSettings,
    plotter_settings: PlotterSettings,
    polylines: Polylines,
    width_mm: float,
    height_mm: float,
) -> float:
    """What a sheet of polylines would take to plot, in minutes.

    Lives here rather than in the workspace that needs it so cost estimation keeps to one
    call site (tests/test_operator_metrics.py holds that line). The GRID pane uses it to
    decide whether its ink target has to give way to the operator's time budget.
    """
    svg = polylines_to_svg(polylines, width_mm=width_mm, height_mm=height_mm, pen_width_mm=settings.pen_width_mm)
    xy_seconds, pen_seconds = estimate_svg_seconds(settings, plotter_settings, svg.encode("utf-8"))
    return (xy_seconds + pen_seconds) / 60.0


def estimate_svg_seconds(
    settings: GuiSettings, plotter_settings: PlotterSettings, svg_bytes: bytes
) -> tuple[float, float]:
    """(xy_seconds, pen_seconds) for the G-code the print path would actually send for this SVG.

    Length/feed arithmetic under-reported a 76 min print as 20 min: at the board's real
    acceleration a short segment never reaches its feed, so time is set by acceleration and
    corner speed, not by F. This builds the exact G-code create_direct_svg_print_job_from_gui
    builds -- same helper, same arguments, so the two cannot drift -- and replays it through
    gcode.estimate's FluidNC planner simulation.

    plotter_settings stays a parameter rather than a fresh PlotterSettings() here: callers
    pass the supervisor's live value, and quietly substituting a default would change the
    estimate on any machine configured away from it.

    Raises ValueError exactly when generate_absolute_svg_gcode does, e.g. an SVG that exceeds
    the operator's configured sheet; callers show that message in place of a cost line.
    """
    with tempfile.NamedTemporaryFile(suffix=".svg", delete=False) as handle:
        handle.write(svg_bytes)
        path = Path(handle.name)
    try:
        gcode, _ = build_svg_gcode(path, settings, plotter_settings)
    finally:
        path.unlink(missing_ok=True)
    return estimate(gcode, limits_for(settings))


def _manifest_item_counts(manifest_path: Path | None) -> dict[str, int]:
    if not manifest_path or not manifest_path.exists():
        return {"user": 0, "idle": 0, "total": 0}
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    items = payload.get("items", [])
    if not items and isinstance(payload.get("rows"), list):
        items = [
            item
            for row in payload["rows"]
            if isinstance(row, dict)
            for item in row.get("items", [])
            if isinstance(item, dict)
        ]
    user = sum(1 for item in items if item.get("source_kind") == "user")
    idle = len(items) - user
    return {"user": user, "idle": idle, "total": len(items)}


def format_progress(status: Mapping[str, Any], now: datetime) -> str:
    """The CREATE strip's live progress line: percent, elapsed, and a done-time estimate.

    Only meaningful while the machine is actually drawing, so anything other than
    RuntimeStatus.PRINTING's wire value collapses to "" and the card hides itself.
    Elapsed is whole minutes floored, shown as "1h12m" once an hour has passed and
    "7m" before that; the ETA, when present, is the G-code's simulated time left.
    """
    if status.get("status") != RuntimeStatus.PRINTING.value:
        return ""
    percent = round(float(status.get("gcode_progress_percent") or 0))
    text = f"{percent}%"
    started_at = status.get("print_started_at")
    if started_at:
        elapsed = now - datetime.fromisoformat(started_at)
        total_minutes = int(elapsed.total_seconds() // 60)
        if total_minutes >= 60:
            hours, minutes = divmod(total_minutes, 60)
            elapsed_text = f"{hours}h{minutes}m"
        else:
            elapsed_text = f"{total_minutes}m"
        text += f" · {elapsed_text} elapsed"
    eta_seconds = status.get("eta_seconds")
    if eta_seconds is not None:
        minutes = max(0, round(float(eta_seconds) / 60.0))
        done = (now + timedelta(seconds=float(eta_seconds))).astimezone().strftime("%H:%M")
        text += f" · ~{minutes} min left · done ~{done}"
    return text
