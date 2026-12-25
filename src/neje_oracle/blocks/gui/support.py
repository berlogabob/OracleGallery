from __future__ import annotations

import contextlib
import inspect
import json
import os
import tempfile
import threading
from collections.abc import Callable, Mapping
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, cast

from nicegui import run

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
        "note": state.note,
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

    Off the main thread (render_card's worker thread) the replay runs in a worker process: it
    is seconds of pure Python, and from a thread it starved the page's event loop of the GIL
    until the browser showed "Connection lost" (GRID 1x1 at max, 2026-12-09).
    """
    return off_gil(_estimate_here, settings, plotter_settings, svg_bytes)


def off_gil[T](fn: Callable[..., T], /, *args: Any, **kwargs: Any) -> T:
    """Run pure-Python CPU work in a worker process when called from a worker thread.

    A thread running it holds the GIL and starves the page's event loop until the browser
    shows "Connection lost"; a thread waiting on a process does not. On the main thread
    (tests, startup) and before the pool exists it simply runs here. `fn` and its arguments
    must be picklable: module-level functions and plain data.
    """
    if threading.current_thread() is not threading.main_thread() and run.process_pool is not None:
        return cpu_pool().submit(fn, *args, **kwargs).result()
    return fn(*args, **kwargs)


def cpu_pool() -> ProcessPoolExecutor:
    """NiceGUI's worker processes (run.cpu_bound's pool): started with the app, killed on shutdown.

    Our own pool outlived every restart as orphaned workers and hung the server's exit.
    """
    if run.process_pool is None:
        raise RuntimeError("the GUI's process pool starts with the app")
    return run.process_pool


def _estimate_here(settings: GuiSettings, plotter_settings: PlotterSettings, svg_bytes: bytes) -> tuple[float, float]:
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


def plain_modal_state(modal: str) -> str:
    """'[GC:G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0]' as the two facts an operator can use.

    The tile showed the raw line, cut off after 'M5 M...' (audit 2026-12-10 F-011).
    """
    words = set(modal.replace("[GC:", " ").replace("]", " ").split())
    names = (("G21", "mm"), ("G20", "inch"), ("G90", "absolute moves"), ("G91", "relative moves"))
    return ", ".join(name for code, name in names if code in words) or "-"


def draw_chip_text(run_status: str, board_state: str, paused: Mapping[str, Any] | None) -> str:
    """What neje-draw's state chip says: the board's state and the print's, never the Oracle queue's.

    The runtime status belongs to the queue. A finished direct print leaves it 'operator paused'
    on purpose, so the queue does not start by itself -- and the chip read OPERATOR PAUSED on an
    idle machine (audit 2026-12-10 F-001). Alarm and Hold outrank the print: after an emergency
    stop the stream is still 'printing' while nothing moves.
    """
    board = board_state.split(":")[0].strip().lower()
    if board in {"alarm", "hold", "door"}:
        return board
    if "paused" in run_status:
        line = (paused or {}).get("done", (paused or {}).get("sent"))
        return "idle" if line is None else f"paused at line {line}"
    return run_status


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


def canvas_map_svg(
    canvas: tuple[float, float],
    work_zero: tuple[float, float] | None,
    pen: tuple[float, float] | None,
    *,
    drawing: tuple[float, float] | None = None,
    anchor: tuple[float, float] = (0.0, 0.0),
    width_px: float = 220.0,
) -> str:
    """The machine's travel (the canvas), work zero and the pen, top-left origin, machine mm.

    `drawing` is the strokes' W x H; it is placed so its `anchor` fraction (WORK_ZERO_ANCHORS)
    sits on work zero, as the print places it, and drawn in danger red when it leaves the canvas.
    """
    canvas_w, canvas_h = canvas
    scale = width_px / canvas_w
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width_px:.0f}" height="{canvas_h * scale + 16:.0f}" '
        f'viewBox="-2 -14 {canvas_w * scale + 4:.1f} {canvas_h * scale + 16:.1f}" font-family="monospace" font-size="12">',
        f'<rect x="0" y="0" width="{canvas_w * scale:.1f}" height="{canvas_h * scale:.1f}" '
        'style="fill:var(--surface);stroke:var(--border)"/>',
        '<text x="0" y="-4" style="fill:var(--text-mid)">0,0</text>'
        f'<text x="{canvas_w * scale:.1f}" y="-4" text-anchor="end" style="fill:var(--text-mid)">'
        f"{canvas_w:g} x {canvas_h:g} mm</text>",
    ]
    if work_zero is not None and drawing is not None:
        left, top = work_zero[0] - anchor[0] * drawing[0], work_zero[1] - anchor[1] * drawing[1]
        fits = left >= 0 and top >= 0 and left + drawing[0] <= canvas_w and top + drawing[1] <= canvas_h
        parts.append(
            f'<rect x="{left * scale:.1f}" y="{top * scale:.1f}" width="{drawing[0] * scale:.1f}" '
            f'height="{drawing[1] * scale:.1f}" style="fill:none;stroke:var({"--accent" if fits else "--danger"});'
            'stroke-width:1.5;stroke-dasharray:4 2"/>'
        )
    if work_zero is not None:
        zx, zy = work_zero[0] * scale, work_zero[1] * scale
        parts.append(
            f'<path d="M{zx - 5:.1f} {zy:.1f}H{zx + 5:.1f}M{zx:.1f} {zy - 5:.1f}V{zy + 5:.1f}" '
            'style="fill:none;stroke:var(--warn);stroke-width:1.5"/>'
        )
    if pen is not None:
        parts.append(f'<circle cx="{pen[0] * scale:.1f}" cy="{pen[1] * scale:.1f}" r="3" style="fill:var(--text)"/>')
    parts.append("</svg>")
    return "".join(parts)
