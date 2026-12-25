"""Single controller for the Oracle operator GUI.

`GuiContext` holds the shared mutable UI state (field/label dicts, element handles)
and every page-level handler as a method. Workspaces receive one `ctx` instead of a
long list of threaded callbacks, and the FluidNC/motion handlers live here exactly
once instead of being copied across service.py, connection, and calibration.

ponytail: one context object beats ~30 threaded callbacks — this is a plain
state+supervisor bundle, not a DI framework.
"""

from __future__ import annotations

import asyncio
import copy
import functools
import subprocess
import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

from nicegui import run, ui

from nejedraw_common import telemetry
from nejedraw_common.config import ensure_dir
from nejedraw_common.gui_settings import (
    GUI_DEFAULTS,
    WORK_ZERO_ANCHORS,
    GuiSettings,
    gui_settings_to_plotter_config,
    z_pulse_range,
)
from nejedraw_common.models import ComponentStatus, RuntimeStatus, SystemCheckLevel, SystemMode
from nejedraw_common.modes import mode_policy
from nejedraw_common.origin_markers import ALL_ORIGINS
from nejedraw_common.symbols import list_base_symbols, load_symbol_scales, save_symbol_scales
from nejedraw_common.z_positions import ZPositions, pulse_for_z, real_mm_between, z_for_pulse
from plotter_core.gcode.layout import layout_capacity
from plotter_core.gcode.pen_cal import (
    Z_ABSOLUTE_FLOOR_MM,
    frame_gcode,
    generate_pen_cal_sheet,
    generate_z_range_sheet,
    outline_gcode,
)
from plotter_core.gcode.sampling import compute_effective_sample_step

from ...app.supervisor import SupervisorService
from .settings_io import (
    load_gui_settings,
    save_gui_settings,
    save_oracle_plotter_config,
)
from .support import (
    _field_or_default,
    canvas_map_svg,
    draw_chip_text,
    format_progress,
    plain_modal_state,
    read_plotter_status,
    read_upload_event_payload,
)
from .ui import (
    card,
    danger_action_button,
    helper_text,
    notify_if_connected,
    primary_action_button,
    safe_action_button,
    toolbar,
)

# The three screens. Anything else -- including the seven module-named tabs these replaced --
# falls back to PRINT, which is where an operator should land anyway.
VALID_WORKSPACES = {"print", "create", "setup"}


def _format_eta_suffix(status: dict[str, Any]) -> str:
    """The trailing "~N min left, done ~HH:MM" once there is a usable live estimate, else "".

    eta_seconds is the *simulated* time left in the G-code currently streaming, not wall
    clock -- see gcode.estimate.line_times. It only means something while the machine is
    actually printing: a leftover estimate from the last job would be read as live, so
    this also gates on `status` still being RuntimeStatus.PRINTING's wire value.
    """
    eta_seconds = status.get("eta_seconds")
    if eta_seconds is None or status.get("status") != RuntimeStatus.PRINTING.value:
        return ""
    minutes = max(0, round(float(eta_seconds) / 60.0))
    done_at = (datetime.now() + timedelta(seconds=float(eta_seconds))).strftime("%H:%M")
    return f" | ~{minutes} min left, done ~{done_at}"


_T = TypeVar("_T")


def _instrumented(name: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Wrap an async task handler with task_start/task_ok/task_fail telemetry.

    A handler that returns bool reports that bool as the outcome (print_svg_payload
    returns False on a refused print without raising).
    """

    def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        async def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
            started = time.monotonic()
            telemetry.log_event("task_start", task=name)
            try:
                result = await fn(self, *args, **kwargs)
            except Exception as exc:
                telemetry.log_event(
                    "task_fail", task=name, duration_s=round(time.monotonic() - started, 2), error=str(exc)[:200]
                )
                raise
            ok = result if isinstance(result, bool) else True
            telemetry.log_event(
                "task_ok" if ok else "task_fail", task=name, duration_s=round(time.monotonic() - started, 2)
            )
            return result

        return wrapper

    return decorate


# The Oracle half (Firebase queue, symbol sheets) loads on first use, so neje-draw, which
# never calls these, runs without it. Module-level names keep the tests' monkeypatch targets.


def read_queue_status(**kwargs: Any) -> dict[str, Any]:
    from oracle.firebase.queue_status import read_queue_status as read  # noqa: PLC0415

    return read(**kwargs)


def generate_dry_run_sheet(*args: Any, **kwargs: Any) -> Any:
    from oracle.plotter.dry_run import generate_dry_run_sheet as generate  # noqa: PLC0415

    return generate(*args, **kwargs)


def build_preview_svg(*args: Any, **kwargs: Any) -> str:
    from .preview import build_preview_svg as build  # noqa: PLC0415

    return build(*args, **kwargs)


def build_realtime_preview_svg(*args: Any, **kwargs: Any) -> str:
    from .preview import build_realtime_preview_svg as build  # noqa: PLC0415

    return build(*args, **kwargs)


_SHARED_SUPERVISORS: dict[object, SupervisorService] = {}


def shared_supervisor() -> SupervisorService:
    """One supervisor per process, not per browser tab.

    Each tab used to build its own, so a print, a plotter daemon or a discovered FluidNC
    endpoint lived only in the tab that made it: STOP in another tab did nothing, and a
    second tab could start a second daemon on the board's one connection. Keyed by the
    class so a test that swaps SupervisorService still gets its own.
    """
    factory = SupervisorService
    if factory not in _SHARED_SUPERVISORS:
        _SHARED_SUPERVISORS[factory] = factory()
    return _SHARED_SUPERVISORS[factory]


_SHARED_SETTINGS: dict[str, GuiSettings] = {}


def shared_gui_settings() -> GuiSettings:
    """One GuiSettings per process, like the supervisor: every tab reads and writes the same.

    Each tab used to load its own copy and save the whole of it, so a tab open since the
    morning wrote its stale Z pulses over ones another tab had just tuned.
    """
    if "settings" not in _SHARED_SETTINGS:
        _SHARED_SETTINGS["settings"] = load_gui_settings()
    return _SHARED_SETTINGS["settings"]


class GuiContext:
    """Owns shared GUI state and every page-level handler."""

    async def _blocking(self, func: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
        """Run a blocking call off the event loop and require a result.

        nicegui's ``run.io_bound`` is typed Optional because it yields None when the
        task is cancelled (client disconnect, shutdown). Callers that consume the
        result would otherwise raise ``AttributeError: 'NoneType' has no attribute
        'status'`` deep inside a handler, losing the print outcome silently. Narrow it
        once here. Fire-and-forget calls keep using ``run.io_bound`` directly, since
        cancellation is harmless there.
        """
        result = await run.io_bound(func, *args, **kwargs)
        if result is None:
            name = getattr(func, "__name__", repr(func))
            raise RuntimeError(f"{name} was cancelled before returning a result")
        return result

    def __init__(self, *, oracle: bool = True) -> None:
        # False for neje-draw: the drawing tool, with no Firebase queue, sheet preview or
        # exhibition services. Everything Oracle-only the context reads goes through _queue().
        self.oracle = oracle
        self.supervisor = shared_supervisor()
        self.settings = shared_gui_settings()
        if not oracle:
            self.settings.system_mode = SystemMode.TEST.value  # nothing to queue from: never require Firebase
        # What this tab's widgets show. A pull writes only the fields whose widgets moved
        # since then, so an untouched stale widget never overwrites another tab's change.
        self._widget_view = asdict(self.settings)
        self.scales = load_symbol_scales()
        self.symbols = list_base_symbols()

        # Set by CREATE's TRACE FRAME for one strip action: print_svg_payload flies the
        # drawing's hull pen-up instead of printing it. Every CREATE source prints through
        # print_svg_payload, so one flag covers them all.
        self.frame_only = False
        # LOOP checkbox: TRACE FRAME keeps circling until STOP or PRINT. _frame_stop ends the
        # loop after the lap in flight; _frame_task lets PRINT wait for that lap to finish.
        self.frame_loop = False
        self._frame_stop = False
        self._frame_task: asyncio.Task[Any] | None = None
        self._print_running = False
        self._controller_state = ""  # the board's own word from the last probe: Idle, Run, Hold:0, Alarm
        self._pen_change_after_stop = False
        self.trace_button: Any = None
        # Live print progress readout for CREATE's strip, shown only while a sheet draws.
        self.print_progress_card: Any = None
        self.print_progress_bar: Any = None
        self.print_progress_label: Any = None
        self.print_progress_note: Any = None  # a print from the card: may this Mac sleep, is the link down

        # Shared mutable UI state, populated as workspaces render.
        self.fields: dict[str, Any] = {}
        self.plotter_labels: dict[str, Any] = {}
        self.queue_labels: dict[str, Any] = {}
        self.thermal_printer_labels: dict[str, Any] = {}
        self.fluidnc_labels: dict[str, Any] = {}
        self.gcode_labels: dict[str, Any] = {}
        self.ready_labels: dict[str, Any] = {}
        self.live_labels: dict[str, Any] = {}
        self.uploaded_svg: dict[str, Any] = {"name": "", "bytes": b""}
        self.run_profile_select: Any = None
        # What the machine rail's primary button will do when pressed, kept in step with
        # the readiness state machine in refresh_status().
        self.next_action_key = "watch"
        self.next_action_button: Any = None
        self.next_action_hint: Any = None
        self.blockers_label: Any = None
        self.position_label: Any = None
        # Z-tune card: live machine Z readout and its backing value. The value is only
        # ever taken from a FluidNC MPos report, never from commanded moves, so the
        # capture buttons write what the machine says, not what we asked for.
        self.machine_z_label: Any = None
        self.machine_real_mm_label: Any = None
        self._machine_z: float | None = None
        # Last MPos XY and G54 offset the board reported. WCO arrives only every few status
        # reports, so it is kept rather than blanked between them.
        self._machine_xy: tuple[float, float] | None = None
        self._work_offset: tuple[float, float] | None = None
        self.canvas_map: Any = None
        self.render_cards: list[Any] = []  # every CREATE render card (ui.RenderCard), registered as built
        # W x H of the strokes the active CREATE pane last rendered; drawn on the canvas map.
        self.drawing_mm: tuple[float, float] | None = None
        self._position_poll_busy = False
        # SETUP › MACHINE board settings: x_accel, y_accel, x_travel, y_travel. Not GUI
        # settings -- the board's config file is their only home.
        self.controller_fields: dict[str, Any] = {}

        store = self.supervisor.runtime_store
        saved_workspace = str(store.load_json("gui_workspace", {"tab": "print"}).get("tab", "print"))
        if not oracle and saved_workspace == "print":
            saved_workspace = "create"  # the drawing tool has no PRINT (sheet queue) screen
        self.active_workspace = {"value": saved_workspace if saved_workspace in VALID_WORKSPACES else "print"}
        self.preview_mode = {"value": "preview"}

        # Dedup state for the FluidNC offline toast: only notify once per offline
        # transition instead of on every status check (CONNECT click, periodic
        # probe after another action, etc). The live-strip "Now" metric stays as
        # the persistent indicator while this stays quiet in between transitions.
        self._fluidnc_offline_notified = False
        # The probe's last verdict. The audit found the offline state communicated by four
        # conflicting signals (F-004) and the Next-action card recommending a jog while the
        # machine was unreachable (F-005); this one flag lets the chip, the blockers line
        # and the next-action hint all say the same thing.
        self._fluidnc_offline = False

        # Element handles assigned during layout / workspace build.
        self.preview: Any = None
        self.preview_progress_label: Any = None
        self.progress: Any = None
        self.capacity_label: Any = None
        self.system_check_label: Any = None
        self.logs_view: Any = None
        self.uploaded_svg_label: Any = None
        self.offline_banner: Any = None
        # A stopped print says where it stands and carries its own way on (audit 2026-12-10 F-004, F-018).
        self.print_banner: Any = None
        self.print_banner_label: Any = None
        self.print_banner_resume: Any = None
        self.print_banner_cancel: Any = None
        self._print_locked: list[tuple[Any, bool, Callable[[], bool] | None]] = []
        self._drawing_only: list[Any] = []  # controls that act on the stream of a drawing: see only_while_drawing
        self.z_row_commit: dict[str, Callable[[], None]] = {}  # SETUP > PEN's Z rows: commit as a typed edit does
        self._streaming = False  # the last refresh_status saw a print streaming (any tab's)
        self._refusals: list[Any] = []  # persistent refusal toasts still on screen
        self._probed = False  # no answer from the board yet, online or offline: the chip says CONNECTING
        self._board_values: dict[str, float] = {}  # controller settings as last read, to tell what a write changes
        # board states -> the SETUP > MACHINE button that clears them
        self.recovery_buttons: dict[tuple[str, ...], Any] = {}
        self.workspace_tabs: Any = None

    # ---- settings persistence -------------------------------------------------

    def pull_settings_from_fields(self) -> None:
        """Copy into the shared settings only what this tab's widgets changed."""
        scratch = GuiSettings(**copy.deepcopy(self._widget_view))
        self._pull_widgets_into(scratch)
        view = asdict(scratch)
        for key, value in view.items():
            if value != self._widget_view.get(key):
                setattr(self.settings, key, value)
        self._widget_view = view

    def _pull_widgets_into(self, settings: GuiSettings) -> None:
        fields = self.fields
        settings.apply_system_mode()
        settings.layout_mode = str(fields["layout_mode"].value)
        settings.cell_diameter_mm = _field_or_default(fields, "cell_diameter_mm")
        settings.gap_mm = _field_or_default(fields, "gap_mm")
        settings.organic_enabled = bool(fields["organic_enabled"].value)
        settings.organic_cell_size_mm = _field_or_default(fields, "organic_cell_size_mm")
        settings.organic_rotation_ramp = _field_or_default(fields, "organic_rotation_ramp")
        settings.organic_scale_ramp = _field_or_default(fields, "organic_scale_ramp")
        settings.organic_seed = int(_field_or_default(fields, "organic_seed"))
        settings.randomness = _field_or_default(fields, "randomness")
        settings.randomness_fine = _field_or_default(fields, "randomness_fine")
        settings.include_rings = bool(fields["include_rings"].value)
        settings.include_markers = bool(fields["include_markers"].value)
        # Guarded, unlike the calibration fields above: the generative workspace is not
        # always built (tests render subsets), so these two may legitimately be absent.
        if (stream_switch := fields.get("stream_enabled")) is not None:
            settings.stream_enabled = bool(stream_switch.value)
        if (stream_interval := fields.get("stream_interval_seconds")) is not None:
            settings.stream_interval_seconds = float(stream_interval.value or GUI_DEFAULTS["stream_interval_seconds"])
        settings.marker_diameter_mm = _field_or_default(fields, "marker_diameter_mm")
        settings.sample_step_mm = _field_or_default(fields, "sample_step_mm")
        settings.sample_density_exponent = _field_or_default(fields, "sample_density_exponent")
        settings.sample_min_step_mm = _field_or_default(fields, "sample_min_step_mm")
        settings.sample_max_step_mm = _field_or_default(fields, "sample_max_step_mm")
        settings.streaming_mode = str(fields["streaming_mode"].value or GUI_DEFAULTS["streaming_mode"])
        settings.show_origins = [
            origin
            for origin in ALL_ORIGINS
            if bool(fields.get(f"show_origin:{origin}") and fields[f"show_origin:{origin}"].value)
        ] or list(ALL_ORIGINS)
        settings.print_origins = [
            origin
            for origin in ALL_ORIGINS
            if bool(fields.get(f"print_origin:{origin}") and fields[f"print_origin:{origin}"].value)
        ] or list(ALL_ORIGINS)
        settings.sheet_width_mm = _field_or_default(fields, "sheet_width_mm")
        settings.sheet_height_mm = _field_or_default(fields, "sheet_height_mm")
        settings.sheet_margin_mm = _field_or_default(fields, "sheet_margin_mm")
        settings.global_scale = _field_or_default(fields, "global_scale")
        settings.travel_rate = _field_or_default(fields, "travel_rate")
        settings.draw_rate = _field_or_default(fields, "draw_rate")
        settings.xy_acceleration_mm_s2 = _field_or_default(fields, "xy_acceleration_mm_s2")
        # z_down_mm / z_up_mm / z_fix_mm are NOT pulled here: they are derived from the five
        # pulse fields below (sync_z_from_pulses, run inside save_gui_settings), and no
        # widget writes them directly any more -- see the "Z positions (us)" card.
        settings.z_top_mech_us = int(_field_or_default(fields, "z_top_mech_us"))
        settings.z_top_soft_us = int(_field_or_default(fields, "z_top_soft_us"))
        settings.z_load_us = int(_field_or_default(fields, "z_load_us"))
        settings.z_bottom_soft_us = int(_field_or_default(fields, "z_bottom_soft_us"))
        settings.z_bottom_mech_us = int(_field_or_default(fields, "z_bottom_mech_us"))
        settings.z_feed_mm_min = _field_or_default(fields, "z_feed_mm_min")
        # Pen profile fields. pen_width_mm existed on GuiSettings long before it was
        # pulled here, which is why it had no working GUI control: a widget missing from
        # this method silently never persists.
        settings.pen_width_mm = _field_or_default(fields, "pen_width_mm")
        settings.pen_down_dwell_ms = _field_or_default(fields, "pen_down_dwell_ms")
        settings.direct_svg_origin_x_mm = _field_or_default(fields, "direct_svg_origin_x_mm")
        settings.direct_svg_origin_y_mm = _field_or_default(fields, "direct_svg_origin_y_mm")
        if (control := fields.get("print_from_card")) is not None:
            settings.print_from_card = bool(control.value)
        if "sheet_x_mm" in fields:  # SETUP › SHEET may not be built
            settings.sheet_x_mm = _field_or_default(fields, "sheet_x_mm")
            settings.sheet_y_mm = _field_or_default(fields, "sheet_y_mm")
        # Image workspace. Guarded like the stream pair above, and for the same reason: this
        # tab is not always built. image_quality is absent on purpose — its widget is a preset
        # index, so image.py mirrors the name straight onto settings instead.
        if (control := fields.get("image_mode")) is not None:
            settings.image_mode = str(control.value)
        if (control := fields.get("image_source")) is not None:
            settings.image_source = str(control.value)
        if (control := fields.get("image_width_mm")) is not None:
            settings.image_width_mm = float(control.value or GUI_DEFAULTS["image_width_mm"])
        if (control := fields.get("image_height_mm")) is not None:
            settings.image_height_mm = float(control.value or GUI_DEFAULTS["image_height_mm"])
        if (control := fields.get("image_cell_mm")) is not None:
            settings.image_cell_mm = float(control.value or GUI_DEFAULTS["image_cell_mm"])
        if (control := fields.get("image_detail")) is not None:
            settings.image_detail = float(control.value or GUI_DEFAULTS["image_detail"])
        if (control := fields.get("image_gamma")) is not None:
            settings.image_gamma = float(control.value or GUI_DEFAULTS["image_gamma"])
        if (control := fields.get("image_invert")) is not None:
            settings.image_invert = bool(control.value)
        if (control := fields.get("image_show_travel")) is not None:
            settings.image_show_travel = bool(control.value)
        if (control := fields.get("sheet_cell_width_mm")) is not None:
            settings.sheet_cell_width_mm = float(control.value or GUI_DEFAULTS["sheet_cell_width_mm"])
        if (control := fields.get("sheet_cell_height_mm")) is not None:
            settings.sheet_cell_height_mm = float(control.value or GUI_DEFAULTS["sheet_cell_height_mm"])
        if (control := fields.get("sheet_gap_mm")) is not None:
            # `or` would turn a deliberate 0 into the default, and 0 is the setting that butts
            # the cells together — the whole point of the control.
            settings.sheet_gap_mm = float(control.value if control.value is not None else GUI_DEFAULTS["sheet_gap_mm"])
        if (control := fields.get("sheet_padding_mm")) is not None:
            settings.sheet_padding_mm = float(
                control.value if control.value is not None else GUI_DEFAULTS["sheet_padding_mm"]
            )
        if (control := fields.get("sheet_shape")) is not None:
            settings.sheet_shape = str(control.value)
        if (control := fields.get("motif_mode")) is not None:
            settings.motif_mode = str(control.value)
        if (control := fields.get("motif_cell_mm")) is not None:
            settings.motif_cell_mm = float(control.value or GUI_DEFAULTS["motif_cell_mm"])
        if (control := fields.get("motif_despeckle_mm")) is not None:
            # Same zero-is-meaningful case: 0 mm is "keep every speck".
            settings.motif_despeckle_mm = float(
                control.value if control.value is not None else GUI_DEFAULTS["motif_despeckle_mm"]
            )
        if (control := fields.get("motif_simplify_mm")) is not None:
            settings.motif_simplify_mm = float(
                control.value if control.value is not None else GUI_DEFAULTS["motif_simplify_mm"]
            )

    def _save_settings(self) -> None:
        save_gui_settings(self.settings)
        save_oracle_plotter_config(self.settings)

    def save_settings(self) -> None:
        """Persist without re-reading every widget.

        pull_settings_from_fields() indexes the calibration fields directly, so it only
        works once that workspace has been built. Controls that already hold their own
        value save through here instead of depending on an unrelated tab existing.
        """
        self._save_settings()

    def persist_and_refresh(self) -> None:
        self.pull_settings_from_fields()
        self._save_settings()
        self.update_preview()
        if self.capacity_label is not None:
            self.capacity_label.set_text(f"{layout_capacity(self.settings)} cells")
        self.update_gcode_detail_labels()
        self.refresh_canvas_map()
        self.refresh_status()
        self.refresh_component_status()

    def update_gcode_detail_labels(self) -> None:
        if not self.gcode_labels:
            return
        settings = self.settings
        effective_step = compute_effective_sample_step(
            sample_step_mm=settings.sample_step_mm,
            cell_diameter_mm=settings.cell_diameter_mm,
            sample_reference_cell_mm=settings.sample_reference_cell_mm,
            sample_density_exponent=settings.sample_density_exponent,
            sample_min_step_mm=settings.sample_min_step_mm,
            sample_max_step_mm=settings.sample_max_step_mm,
        )
        points_per_100mm = 100.0 / max(effective_step, 0.001)
        if effective_step <= 0.25:
            load = "VERY FINE"
        elif effective_step <= 0.75:
            load = "FINE"
        elif effective_step <= 1.5:
            load = "NORMAL"
        else:
            load = "LIGHT"
        self.gcode_labels["effective"].set_text(f"{effective_step:.2f} mm")
        self.gcode_labels["points"].set_text(f"{points_per_100mm:.0f} pts / 100 mm")
        self.gcode_labels["load"].set_text(load)
        self.gcode_labels["limits"].set_text(f"{settings.sample_min_step_mm:g} to {settings.sample_max_step_mm:g} mm")

    def update_scales_from_fields(self) -> None:
        self.pull_settings_from_fields()
        for symbol in self.symbols:
            self.scales[symbol.name] = float(self.fields[f"scale:{symbol.name}"].value or 1.0)
        self._save_settings()
        save_symbol_scales(self.scales)
        self.update_preview()

    # ---- SVG upload / print ---------------------------------------------------

    async def handle_svg_upload(self, event: Any) -> None:
        try:
            name, data = await read_upload_event_payload(event)
        except Exception as exc:  # noqa: BLE001
            ui.notify(f"SVG upload failed: {exc}", color="negative")
            return
        if not data:
            ui.notify("SVG upload failed: uploaded file is empty", color="negative")
            return
        self.uploaded_svg["name"] = name
        self.uploaded_svg["bytes"] = data
        self.apply_print_locks()
        self.uploaded_svg_label.set_text(f"Selected: {name}")
        ui.notify(f"Selected SVG: {name}", color="positive")

    async def print_uploaded_svg(self) -> None:
        if not self.uploaded_svg["bytes"]:
            ui.notify("Choose an SVG file first", color="warning")
            return
        self.pull_settings_from_fields()
        self._save_settings()
        progress = ui.notification("Printing...", color="info")
        ok = await self._run_print(
            self.supervisor.print_uploaded_svg,
            self.settings,
            svg_bytes=self.uploaded_svg["bytes"],
            original_name=str(self.uploaded_svg["name"] or "uploaded.svg"),
        )
        if not ok and not progress.is_deleted:
            progress.dismiss()
        if ok:
            self.uploaded_svg["bytes"] = b""
            self.uploaded_svg["name"] = ""
            self.uploaded_svg_label.set_text("No SVG selected")
            self.apply_print_locks()

    @_instrumented("print_svg")
    async def print_svg_payload(self, svg_bytes: bytes, name: str) -> bool:
        """Print an SVG built in-process (line text, image conversion). Returns success."""
        if not svg_bytes:
            ui.notify("Nothing to print yet", color="warning")
            return False
        self.pull_settings_from_fields()
        self._save_settings()
        if self.frame_only:
            self.frame_only = False
            return await self._trace_frame(svg_bytes)
        if self._frame_task is not None:  # PRINT during a looping trace: finish the lap, then print
            self._frame_stop = True
            ui.notify("Finishing the frame lap, then printing...", color="info")
            await self._frame_task
        progress = ui.notification("Printing...", color="info")
        ok = await self._run_print(
            self.supervisor.print_uploaded_svg, self.settings, svg_bytes=svg_bytes, original_name=name
        )
        if not ok and not progress.is_deleted:
            progress.dismiss()  # 'Printing...' beside the refusal said both at once (audit 2026-12-10 F-010)
        return ok

    async def _run_print(self, start: Any, *args: Any, **kwargs: Any) -> bool:
        # A print button pressed during a print is refused by the supervisor. That refused
        # call must not clear the flag of the print still streaming: CHANGE PEN reads it, and
        # went dead for the rest of the print (audit 2026-12-10 F-002).
        mine = not self._print_running
        self._print_running = True
        self.apply_print_locks()  # at once, not at the next 2 s status tick: a second press lands in between
        try:
            state = await self._blocking(start, *args, **kwargs)
        finally:
            if mine:
                self._print_running = False
                self.apply_print_locks()
        if mine and self._pen_change_after_stop:
            self._pen_change_after_stop = False
            if self.supervisor.paused_print() is not None:
                await self._pen_change_dialog()
                return True
        ok = state.status == ComponentStatus.STOPPED
        paused = None if ok or state.status != ComponentStatus.ERROR else self.supervisor.paused_print()
        # Why a print or a resume did not finish, with its reason: task_fail alone could not turn
        # the plotter-only questions of the audit (F-004 e-stop recovery, F-006 resume refusal)
        # into counts from real prints (audit 2026-12-10 recommendation 10).
        telemetry.log_event(
            "print_outcome",
            task=getattr(start, "__name__", str(start)),
            outcome="finished" if ok else "failed" if paused is not None else "refused" if mine else "refused_busy",
            reason="" if ok else str(state.last_error or state.message)[:200],
            resume_line=None if paused is None else paused.get("done", paused.get("sent")),
        )
        if ok:
            # A stream only returns after the board reported Idle. Without this the chip kept the last
            # state polled during the print -- HOLD, after a resumed emergency stop -- until the next probe.
            self._controller_state = "Idle"
            ui.notify(state.message, color="positive")
        elif paused is not None:
            self._failed_print_dialog(state.last_error or state.message, paused)
        else:
            self.notify_refusal(state.last_error or state.message, error=state.status == ComponentStatus.ERROR)
        self.refresh_status()
        self.refresh_logs()
        return ok

    async def follow_card_print(self) -> None:
        """The plotter drew on from its card while this program was closed: show it again."""
        if self.supervisor.card_print_waiting():
            await self._run_print(self.supervisor.follow_card_print, self.settings)

    def _failed_print_dialog(self, reason: str, paused: dict[str, object]) -> None:
        """A failed print already saved where to pick up; offer that in one press.

        Recovering meant CHANGE PEN -> park -> DONE, or a script: a dropped WiFi link at 2 a.m.
        cost the rest of the night. RESUME re-runs the full preflight (board Idle, travel).
        """
        line = paused.get("done", paused.get("sent"))
        with (
            ui.dialog().props("persistent") as dialog,
            card("PRINT FAILED", f"{reason.rstrip('.')}. Resume from line {line}?"),
        ):

            async def resume() -> None:
                dialog.close()
                ui.notify(f"Resuming from line {line}...", color="info")
                await self._run_print(self.supervisor.resume_paused_print, self.settings)

            with toolbar():
                safe_action_button("NOT NOW", dialog.close)
                primary_action_button(f"RESUME FROM LINE {line}", resume)  # the way on, not a danger
        dialog.open()

    async def generate_dry_run(self) -> None:
        self.pull_settings_from_fields()
        try:
            output = await self._blocking(generate_dry_run_sheet, self.settings)
        except Exception as exc:  # noqa: BLE001
            ui.notify(f"G-code generation failed: {exc}", color="negative")
            return
        ui.notify(
            f"{Path(output['gcode']).name} written to the spool. Press START TEST PRINT to plot it.",
            color="positive",
        )
        self.refresh_status()

    async def generate_pen_cal(self) -> None:
        """Write the pen calibration sheet for the fitted pen."""
        self.pull_settings_from_fields()
        try:
            output = await self._blocking(generate_pen_cal_sheet, self.settings)
        except Exception as exc:  # noqa: BLE001
            # A sheet that will not fit the bed raises rather than being clipped, and
            # that is a normal outcome when the ladders are widened.
            ui.notify(f"Pen calibration sheet failed: {exc}", color="negative")
            return
        ui.notify(f"Pen calibration G-code: {output['gcode']}", color="positive")
        self.refresh_status()

    async def _print_sheet(self, build: Any, *, label: str, building: str) -> None:
        """Build a calibration sheet, then stream it. The generate buttons' missing half.

        A sheet was generated into the spool and there the trail ended: nothing in the app
        could send a .gcode file, so the operator had to stream it by hand. Building here
        rather than printing whatever is in the spool means the sheet always matches the
        settings on screen.
        """
        self.pull_settings_from_fields()
        self._save_settings()
        ui.notify(f"{building}...", color="info")
        try:
            output = await self._blocking(build, self.settings)
        except Exception as exc:  # noqa: BLE001 -- a sheet that will not fit the bed raises, and that is normal
            ui.notify(f"{building} failed: {exc}", color="negative")
            return
        await self._run_print(
            self.supervisor.print_gcode_file, Path(output["gcode"]), label=label, gui_settings=self.settings
        )
        self.refresh_logs()

    def print_pen_cal(self) -> None:
        self.confirm_action(
            "PRINT PEN CAL SHEET",
            "Builds the ladder sheet for the fitted pen and plots it now. Needs work zero set and an Idle machine.",
            lambda: self._print_sheet(
                generate_pen_cal_sheet, label=f"pen cal {self.settings.pen_profile or 'unsaved'}", building="Pen cal"
            ),
            destructive=False,
        )

    def print_z_range(self) -> None:
        self.confirm_action(
            "PRINT Z RANGE SHEET",
            "Sweeps pen-down depth from 0 to -12mm and then tests pen-up clearance. Use after a "
            "mechanics change, on a sheet you do not mind losing.",
            lambda: self._print_sheet(generate_z_range_sheet, label="z range", building="Z range sheet"),
            destructive=False,
        )

    async def trace_outline(self) -> None:
        """Walk the paper's border, and the artwork's, with the pen up.

        The cheapest possible answer to "does it fit, and is the origin right" -- a minute
        of travel against the hours a sheet takes.
        """
        self.pull_settings_from_fields()
        self._save_settings()
        svg_bytes = self.uploaded_svg["bytes"] or None
        gcode = outline_gcode(self.settings, self.supervisor.plotter_settings, svg_bytes=svg_bytes)
        path = self.supervisor.plotter_settings.spool_root / "outline_trace.gcode"
        ensure_dir(path.parent)
        path.write_text(gcode, encoding="utf-8")
        ui.notify("Tracing the outline, pen up...", color="info")
        state = await self._blocking(
            self.supervisor.print_gcode_file, path, label="outline trace", gui_settings=self.settings
        )
        ui.notify(
            state.message if state.status == ComponentStatus.STOPPED else (state.last_error or state.message),
            color="positive" if state.status == ComponentStatus.STOPPED else "warning",
        )
        self.refresh_status()
        self.refresh_logs()

    def _set_trace_button(self, text: str) -> None:
        if self.trace_button is not None:
            self.trace_button.set_text(text)

    def tracing(self) -> bool:
        """A frame trace owns the controller: nothing else may open a connection until it ends."""
        if self._frame_task is None:
            return False
        ui.notify("A frame trace is running -- press STOP TRACE first.", color="warning")
        return True

    async def _trace_frame(self, svg_bytes: bytes) -> bool:
        """Fly the hull of what PRINT would draw, pen up, then home. Nothing is drawn."""
        try:
            gcode = frame_gcode(
                self.settings, self.supervisor.plotter_settings, svg_bytes, return_home=not self.frame_loop
            )
        except ValueError as exc:  # same refusals as the print path: empty or off the sheet
            ui.notify(str(exc), color="warning")
            return False
        path = self.supervisor.plotter_settings.spool_root / "frame_trace.gcode"
        ensure_dir(path.parent)
        path.write_text(gcode, encoding="utf-8")
        ui.notify("Looping the frame, pen up..." if self.frame_loop else "Tracing the frame, pen up...", color="info")
        self._frame_stop = False
        self._frame_task = asyncio.current_task()
        self._set_trace_button("STOP TRACE")
        try:
            first = True
            while True:
                state = await self._blocking(
                    self.supervisor.print_gcode_file,
                    path,
                    label="frame trace",
                    gui_settings=self.settings,
                    preflight=first,
                    should_stop=lambda: self._frame_stop,
                )
                first = False
                ok = state.status == ComponentStatus.STOPPED
                # print_stop_requested: STOP PRINT pressed in another tab ends the loop too.
                if not ok or not self.frame_loop or self._frame_stop or self.supervisor.print_stop_requested():
                    break
            if ok and (self.frame_loop or self._frame_stop):  # loop laps and a stopped lap end off home
                home = path.with_name("frame_home.gcode")
                home.write_text("G90\nG0 X0 Y0\n", encoding="utf-8")
                await self._blocking(
                    self.supervisor.print_gcode_file,
                    home,
                    label="frame home",
                    gui_settings=self.settings,
                    preflight=False,
                    # Any own stop marks it as not resumable: without one, finishing this move
                    # deleted the paused print's resume point. Never true: it must run after a stop.
                    should_stop=lambda: False,
                )
        finally:
            self._frame_task = None
            self._set_trace_button("TRACE FRAME")
        ui.notify(state.message if ok else (state.last_error or state.message), color="positive" if ok else "warning")
        self.refresh_status()
        return ok

    # ---- preview & status -----------------------------------------------------

    def update_preview(self, status: dict[str, Any] | None = None, queue: dict[str, Any] | None = None) -> None:
        if self.preview is None:
            return
        if self.preview_mode["value"] == "printing":
            status = status if status is not None else read_plotter_status()
            queue = queue if queue is not None else self._queue()
            self.preview.content = build_realtime_preview_svg(self.settings, status, queue)
        else:
            # Real sheets are mostly filler, and filler cells are drawn with a second ring
            # (svg_gcode.ring_radii_mm). Asking for a sheet of nothing but user cells drew
            # one ring per cell on screen while the pen put two on the paper, and stamped
            # every origin dot in the user corner. Ask for the mix the daemon will claim.
            queue = queue if queue is not None else self._queue()
            capacity = layout_capacity(self.settings)
            pending = int(queue.get("pendingUserAfterBaseline", queue.get("pendingAfterBaseline", 0)) or 0)
            user_count = max(0, min(pending, capacity))
            self.preview.content = build_preview_svg(
                self.settings,
                user_count=user_count,
                idle_count=capacity - user_count,
                randomize_symbols=True,
            )
        self.preview.update()

    def _queue(self) -> dict[str, Any]:
        return read_queue_status(ttl_seconds=30.0) if self.oracle else {}

    def refresh_status(self) -> None:
        status = read_plotter_status()
        queue = self._queue()
        total = int(status.get("processed_symbols", 0) or 0)
        pending_users = int(queue.get("pendingUserAfterBaseline", queue.get("pendingAfterBaseline", 0)) or 0)
        progress_percent = float(status.get("sheet_progress_percent", status.get("gcode_progress_percent", 0.0)) or 0.0)
        current_row = int(status.get("current_row_index", 0) or 0)
        current_cell_in_row = int(status.get("current_cell_in_row", 0) or 0)
        row_cell_count = int(status.get("row_cell_count", 0) or 0)
        self.update_preview(status, queue)
        if self.progress is not None:
            self.progress.value = min(max(progress_percent / 100.0, 0.0), 1.0)
        progress_text = format_progress(status, datetime.now(tz=UTC))
        if self.print_progress_card is not None:
            self.print_progress_card.set_visibility(bool(progress_text))
            self.print_progress_bar.value = min(
                max(float(status.get("gcode_progress_percent", 0.0) or 0.0) / 100.0, 0.0), 1.0
            )
            self.print_progress_label.set_text(progress_text)
            note = str(status.get("note") or "")
            self.print_progress_note.set_text(note)
            self.print_progress_note.set_visibility(bool(note))
        print_enabled = bool(status.get("print_enabled"))
        status_text = str(status.get("status", "-") or "-").replace("_", " ")
        if self.plotter_labels:
            self.plotter_labels["sheet"].set_text(str(status.get("current_sheet_id") or "no sheet yet"))
            self.plotter_labels["cells"].set_text(
                f"{total}/{layout_capacity(self.settings)} cells · "
                f"user {status.get('user_count', 0)} · idle {status.get('idle_count', 0)}"
            )
            self.plotter_labels["message"].set_text(str(status.get("message", "-") or "-"))
        if self.queue_labels:
            active = int(queue.get("leased", 0) or 0) + int(queue.get("plotting", 0) or 0)
            self.queue_labels["state"].set_text("ONLINE" if queue.get("online") else "OFFLINE")
            self.queue_labels["pending"].set_text(str(pending_users))
            self.queue_labels["active"].set_text(str(active))
            self.queue_labels["failed"].set_text(f"{queue.get('failed', 0)} / {queue.get('skipped', 0)}")
            self.queue_labels["message"].set_text(str(queue.get("message", "-") or "-"))
        readiness = self.supervisor.runtime_store.load_plotter_readiness()
        queue_online = bool(queue.get("online"))
        blockers: list[str] = []
        if self._fluidnc_offline:
            # First, because it blocks everything below it: no jog, no zero, no print.
            blockers.append("plotter offline")
        if not readiness.work_zero_set:
            blockers.append("work zero")
        if not queue_online:
            blockers.append("queue")
        if "idle" not in status_text.lower() and "paused" not in status_text.lower():
            blockers.append("FluidNC")
        if not print_enabled:
            blockers.append("print paused")
        require_firebase = self.settings.system_mode == SystemMode.EXHIBITION.value
        if self.run_profile_select is not None and self.run_profile_select.value != require_firebase:
            # START TEST PRINT drops the requirement on the operator's behalf; the switch
            # is the only place that says so, so it has to follow.
            self.run_profile_select.value = require_firebase
        # Computed whether or not anything is rendered: the machine rail's primary button
        # reads it, and the rail exists independently of the live strip.
        if not readiness.work_zero_set:
            next_action, self.next_action_key = "Set work zero", "work_zero"
        elif not print_enabled:
            next_action, self.next_action_key = "Start print", "start_print"
        elif pending_users:
            next_action, self.next_action_key = "Print queued sessions", "start_print"
        else:
            next_action, self.next_action_key = "Watch next sheet", "watch"
        # The bar's fact tiles are gone; each fact now has one home. Work zero: the rail's
        # readiness line and the blockers list. Queue online-ness: the blockers list, with
        # detail on PRINT. Sheet id: PRINT's canvas readouts. State: the chip.
        chip_text = status_text
        if not self.oracle:
            paused = self.supervisor.paused_print() if "paused" in status_text else None
            chip_text = draw_chip_text(status_text, self._controller_state, paused)
            if not self._probed:  # cold start: the board has not answered yet, so IDLE would be a guess
                chip_text = "connecting"
        self._set_state_chip(chip_text)
        printing = status.get("status") == RuntimeStatus.PRINTING.value
        self._refresh_print_banner(printing)
        self._streaming = printing
        streaming = printing or self._print_running or self._frame_task is not None
        self.apply_print_locks()
        if self.offline_banner is not None:
            self.offline_banner.set_visibility(self._fluidnc_offline)
        if self.ready_labels.get("motion_hint") is not None:
            # The card used to state one static reason ('Blocked while G-code streams.')
            # whatever the actual state was (F-004 residual).
            if self._fluidnc_offline:
                motion_hint = "Offline — connect on SETUP first."
            elif streaming or "run" in status_text.lower():
                motion_hint = "Locked while the plotter is printing. STOP PRINT first."
            else:
                motion_hint = ""  # nothing to explain; the line only appears with a reason (rail height, F-023)
            self.ready_labels["motion_hint"].set_text(motion_hint)
            self.ready_labels["motion_hint"].set_visibility(bool(motion_hint))
        if self.blockers_label is not None:
            self.blockers_label.set_text(f"blockers: {' · '.join(blockers)}" if blockers else "nothing blocking")
        if self.next_action_button is not None:
            # The button renders only when starting a print, which is the one action whose
            # home is this button. For "set work zero" the hint points at the rail's own
            # SET WORK ZERO control instead of duplicating it -- the audit found that pair
            # rendered two identical buttons two cards apart in the same rail.
            if self.next_action_key == "start_print":
                self.next_action_button.set_text(next_action.upper())
                self.next_action_button.set_visibility(True)
                hint = ""
            elif self._fluidnc_offline:
                # Jogging advice while the machine is unreachable is the wrong next step.
                self.next_action_button.set_visibility(False)
                hint = "Connect the plotter first: SETUP → MACHINE → CONNECT."
            elif self.next_action_key == "work_zero":
                self.next_action_button.set_visibility(False)
                hint = "Jog to the paper origin, then SET WORK ZERO below."
            else:
                self.next_action_button.set_visibility(False)
                hint = "Sheet is drawing."
            if self.next_action_hint is not None:
                self.next_action_hint.set_text(hint)
                self.next_action_hint.set_visibility(bool(hint))
        if self.ready_labels:
            message = readiness.message
            if message == "Not ready":  # the default said nothing about why (audit 2026-12-10 F-010)
                message = "Not ready: plotter offline" if self._fluidnc_offline else "Not ready: set work zero"
            self.ready_labels["message"].set_text(message)
        if self.preview_progress_label is not None:
            if self.preview_mode["value"] == "printing":
                self.preview_progress_label.set_text(
                    f"{status.get('status', '-')} | {progress_percent:.1f}% | "
                    f"pending real {pending_users} | "
                    f"row {current_row}/{status.get('row_count', 0)} | cell {current_cell_in_row}/{row_cell_count} | "
                    f"{status.get('gcode_lines_sent', 0)}/{status.get('gcode_lines_total', 0)} G-code lines | "
                    f"{total}/{layout_capacity(self.settings)} cells in last sheet"
                    f"{_format_eta_suffix(status)}"
                )
            else:
                # Say what this actually is. Geometry, ring counts and the user/filler mix
                # are now the real ones; which symbol lands in which cell is still decided
                # when the sheet is built, so the caption promises layout and nothing more.
                capacity = layout_capacity(self.settings)
                filler = max(0, capacity - min(pending_users, capacity))
                self.preview_progress_label.set_text(
                    f"layout preview | {capacity} cells | "
                    f"{min(pending_users, capacity)} queued, {filler} filler | "
                    "symbols picked at print time"
                )
        self.refresh_component_status()

    def refresh_component_status(self) -> None:
        """Poll component health so the supervisor's stores stay current.

        This used to also paint a Firebase tile in the status bar; the tile is gone --
        Firebase health surfaces through the blockers line and the system check, and
        whether it is *required* is the run profile's fact.
        """
        self.supervisor.refresh_all_status()

    def refresh_logs(self) -> None:
        from nejedraw_common.logging import read_logs

        if self.logs_view is None:
            return
        selected = str(self.fields["log_filter"].value or "all") if "log_filter" in self.fields else "all"
        self.logs_view.value = "\n".join(read_logs(category_filter=selected, limit=100))
        self.logs_view.update()

    def open_logs(self) -> None:
        subprocess.run(["open", str(self.supervisor.settings.logs_root)], check=False)

    # ---- system lifecycle -----------------------------------------------------

    @_instrumented("start_system")
    async def start_system(self) -> None:
        self.pull_settings_from_fields()
        self._save_settings()
        await run.io_bound(self.supervisor.start_system, gui_settings_to_plotter_config(self.settings))
        # START SYSTEM means print: the queue runs until the operator presses STOP.
        # start_print still refuses (and says why) without work zero, homing or an Idle controller.
        await self.start_print()

    async def _start_print_if_system_running(self) -> None:
        """Work zero was the last blocker once the system is up; don't make the operator ask twice."""
        system = self.supervisor.runtime_store.load_component_state("system")
        control = self.supervisor.runtime_store.load_print_control()
        if system.status in {ComponentStatus.RUNNING, ComponentStatus.WARNING} and not control.print_enabled:
            await self.start_print()

    @_instrumented("stop_system")
    async def stop_system(self) -> None:
        await run.io_bound(self.supervisor.stop_system)
        ui.notify("System stopped safely", color="warning")
        self.refresh_status()

    async def reset_baseline(self) -> None:
        state = await self._blocking(self.supervisor.reset_run_baseline)
        ui.notify(state.message, color="positive" if state.status == ComponentStatus.RUNNING else "warning")
        self.refresh_status()

    def set_system_mode(self, mode: SystemMode, *, notify: bool = True) -> None:
        self.settings.system_mode = mode.value
        self.settings.apply_system_mode()
        self._save_settings()
        self.supervisor.set_system_mode(self.settings.mode)
        if notify:
            ui.notify(f"Run profile: {mode_policy(self.settings.mode).label}.", color="warning")
        self.refresh_status()

    def run_profile_changed(self, value: Any) -> None:
        """One switch, one difference: whether a run requires the Firebase queue."""
        mode = SystemMode.EXHIBITION if bool(value) else SystemMode.TEST
        if mode != self.settings.mode:
            self.set_system_mode(mode)

    def workspace_changed(self, value: Any) -> None:
        """Record which workspace is open. Navigation changes nothing else.

        This used to derive the system mode from the tab name -- TEST for tests/generative/
        image, EXHIBITION for everything else -- so merely opening a tab to look at it
        silently rewrote Firebase and test-tool policy, and persisted that. The guard added
        for the mid-print case only narrowed the blast radius; the coupling itself was the
        bug. Mode is an operator decision, made in the run-profile selector in service.py.
        """
        # A refusal belongs to the screen it happened on; it used to follow the operator to the
        # next one until OK was pressed (audit 2026-12-10 F-015).
        for note in self._refusals:
            if not note.is_deleted:
                note.dismiss()
        self._refusals.clear()
        workspace = _workspace_name(value)
        if workspace in VALID_WORKSPACES:
            self.active_workspace["value"] = workspace
            self.supervisor.runtime_store.save_json("gui_workspace", {"tab": workspace})
            telemetry.log_event("screen_switch", screen=workspace)

    def preview_mode_changed(self, value: Any) -> None:
        mode = str(value or "preview")
        self.preview_mode["value"] = mode if mode in {"preview", "printing"} else "preview"
        self.supervisor.runtime_store.save_json("gui_preview_mode", {"mode": self.preview_mode["value"]})
        self.update_preview()

    def restore_workspace(self) -> None:
        if self.workspace_tabs is None:
            return
        self.workspace_tabs.value = self.active_workspace["value"]
        self.workspace_tabs.update()

    async def run_system_check(self, *, notify_success: bool = False) -> bool:
        self.pull_settings_from_fields()
        self._save_settings()
        result = await self._blocking(self.supervisor.run_system_check, self.settings)
        self.refresh_system_check_result()
        self.refresh_component_status()
        self.refresh_logs()
        if result.has_critical:
            first_critical = next((check for check in result.checks if check.level == SystemCheckLevel.CRITICAL), None)
            message = first_critical.message if first_critical is not None else "System is not ready"
            ui.notify(f"Cannot start: {message}", color="negative")
            return False
        if notify_success:
            ui.notify("System check passed", color="positive" if result.status == SystemCheckLevel.OK else "warning")
        return True

    def refresh_system_check_result(self) -> None:
        if self.system_check_label is None:
            return
        result = self.supervisor.runtime_store.load_system_check_result()
        if not result:
            self.system_check_label.set_text("System check: not run")
            return
        critical = sum(1 for check in result.checks if check.level == SystemCheckLevel.CRITICAL)
        warnings = sum(1 for check in result.checks if check.level == SystemCheckLevel.WARNING)
        ok_count = sum(1 for check in result.checks if check.level == SystemCheckLevel.OK)
        self.system_check_label.set_text(f"System check: {critical} blocked · {warnings} warnings · {ok_count} ok")

    async def start_print(self) -> None:
        self.pull_settings_from_fields()
        self._save_settings()
        if self.tracing():
            return
        ui.notify("Checking plotter before START PRINT...", color="info")
        if not await self.run_system_check():
            self.refresh_status()
            return
        plotter_state = await self._blocking(
            self.supervisor.start_plotter, gui_settings_to_plotter_config(self.settings)
        )
        if plotter_state.status == ComponentStatus.ERROR:
            ui.notify(f"Cannot start: {plotter_state.last_error or plotter_state.message}", color="negative")
            self.refresh_status()
            self.refresh_logs()
            return
        state = await self._blocking(self.supervisor.start_print, self.settings)
        ui.notify(state.message, color="positive" if state.status == ComponentStatus.RUNNING else "warning")
        self.refresh_status()

    async def start_test_print(self) -> None:
        if self.tracing():
            return
        self.set_system_mode(SystemMode.TEST, notify=False)
        self.pull_settings_from_fields()
        self._save_settings()
        ui.notify("Checking FluidNC before TEST PRINT...", color="info")
        probe = await self._blocking(self.supervisor.probe_fluidnc, scan=False)
        if probe is None:
            ui.notify("FluidNC must be connected and Idle before START TEST PRINT.", color="warning")
            self.refresh_status()
            self.refresh_logs()
            return
        self.update_fluidnc_labels(
            {**probe.to_dict(), "online": probe.online, "host": probe.telnet_host, "port": probe.telnet_port}
        )
        self.supervisor.check_fluidnc(probe)
        if not (probe.online and probe.controller.is_idle):
            ui.notify("FluidNC must be connected and Idle before START TEST PRINT.", color="warning")
            self.refresh_status()
            self.refresh_logs()
            return
        if not await self.run_system_check():
            return
        plotter_state = await self._blocking(
            self.supervisor.start_plotter, gui_settings_to_plotter_config(self.settings)
        )
        if plotter_state.status == ComponentStatus.ERROR:
            ui.notify(f"Cannot start test print: {plotter_state.last_error or plotter_state.message}", color="negative")
            self.refresh_status()
            self.refresh_logs()
            return
        state = await self._blocking(self.supervisor.start_print, self.settings)
        ui.notify(
            f"TEST PRINT: {state.message}", color="positive" if state.status == ComponentStatus.RUNNING else "warning"
        )
        self.refresh_status()
        self.refresh_logs()

    # ---- FluidNC / motion (one copy, shared by connection + calibration) ------

    # Glyph first, colour second. ISA-101 and the high-performance-HMI literature both
    # insist state is never encoded by colour alone -- an operator glancing across a room,
    # or one of the ~8% of men with a colour vision deficiency, has to read it either way.
    _STATE_MARKS = (
        ("alarm", "\u25b2", "state-danger"),
        ("error", "\u25b2", "state-danger"),
        ("hold", "\u25ae\u25ae", "state-warn"),
        ("paus", "\u25ae\u25ae", "state-warn"),
        # 'printing' matched nothing here and fell through to the offline cross (audit 2026-12-10 F-001).
        ("print", "\u25b6", "state-run"),
        ("prepar", "\u25b6", "state-run"),
        ("run", "\u25b6", "state-run"),
        ("jog", "\u25b6", "state-run"),
        ("idle", "\u25cf", "state-ok"),
        ("connect", "\u25cb", "state-offline"),
    )

    def _set_state_chip(self, status_text: str) -> None:
        chip = self.live_labels.get("fluidnc")
        if chip is None:
            return
        if self._fluidnc_offline:
            # Connection state outranks run state: 'OPERATOR PAUSED' on an unreachable
            # machine reads as a resumable pause, which the audit found operators could
            # not tell apart from disconnection without the toast (F-004).
            chip.set_text("\u2715  OFFLINE")
            chip.classes(replace="state-chip state-offline")
            return
        lowered = status_text.lower()
        glyph, tone = "\u2715", "state-offline"
        for needle, mark, css in self._STATE_MARKS:
            if needle in lowered:
                glyph, tone = mark, css
                break
        chip.set_text(f"{glyph}  {status_text.upper()}")
        chip.classes(replace=f"state-chip {tone}")

    def update_fluidnc_labels(self, result: dict[str, Any]) -> None:
        labels = self.fluidnc_labels
        if "webui" in labels:
            labels["webui"].set_text("online" if result.get("http_online") else "offline")
        if "telnet" in labels:
            labels["telnet"].set_text("online" if result.get("telnet_online") else "offline")
        self._controller_state = str(result.get("controller_state") or "")
        board = self._controller_state.split(":")[0].strip().lower()
        for states, button in self.recovery_buttons.items():
            button.set_enabled(board in states or board not in ("idle", "run", "jog", "home", "alarm", "hold", "door"))
        if "state" in labels:
            labels["state"].set_text(self._controller_state or "Unknown")
        if "mpos" in labels:
            labels["mpos"].set_text(_format_gui_tuple(result.get("machine_position")))
        position = result.get("machine_position")
        if isinstance(position, (list, tuple)) and len(position) >= 2:
            self._machine_xy = (float(position[0]), float(position[1]))
        offset = result.get("work_offset")
        if isinstance(offset, (list, tuple)) and len(offset) >= 2:
            self._work_offset = (float(offset[0]), float(offset[1]))
        if self.position_label is not None:
            # The position readout belongs in the persistent bar, not buried in the
            # connection details: knowing where the head is matters most while jogging,
            # which happens from every screen. Machine coordinates (canvas), then work zero.
            if isinstance(position, (list, tuple)) and len(position) >= 3:
                here = f"X {position[0]:.1f} · Y {position[1]:.1f} · Z {position[2]:.1f}"
            else:
                here = "X — · Y — · Z —"
            zero = (
                f"ZERO X {self._work_offset[0]:.1f} · Y {self._work_offset[1]:.1f}"
                if self._work_offset is not None
                else "ZERO —"
            )
            self.position_label.set_text(f"{here}   {zero}")
        self.refresh_canvas_map()
        z_position = result.get("machine_position")
        if isinstance(z_position, (list, tuple)) and len(z_position) >= 3:
            self._machine_z = float(z_position[2])
        # Reported in the servo's own microseconds, not the machine's millimetres: the Z
        # "mm" are an interpolation across a made-up travel, and the only lengths worth
        # showing an operator are the pulse and the millimetres measured off the nib.
        pulse = pulse_for_z(self._machine_z, z_pulse_range(self.settings)) if self._machine_z is not None else None
        if self.machine_z_label is not None:
            self.machine_z_label.set_text(f"{pulse}" if pulse is not None else "-")
        if self.machine_real_mm_label is not None:
            below = (
                real_mm_between(
                    self.settings.z_top_soft_us, pulse, self.settings.z_real_span_mm, self.settings.z_real_span_us
                )
                if pulse is not None
                else None
            )
            self.machine_real_mm_label.set_text(f"{below:+.2f}" if below is not None else "-")
        if "pins" in labels:
            labels["pins"].set_text(str(result.get("pins") or "none"))
        if "modal" in labels:
            labels["modal"].set_text(plain_modal_state(str(result.get("modal_state") or "")))
        if "target" in labels:
            labels["target"].set_text(f"{result.get('http_url') or '-'} · {result.get('host')}:{result.get('port')}")
        if "message" in labels:
            labels["message"].set_text(str(result.get("message") or result.get("last_error") or "-"))

    def confirm_action(self, title: str, message: str, action: Any, *, destructive: bool = True) -> None:
        with ui.dialog() as dialog, card():
            ui.label(title).classes("text-sm font-bold")
            helper_text(message)

            async def confirmed() -> None:
                dialog.close()
                try:
                    result = action()
                    if hasattr(result, "__await__"):
                        await result
                except Exception as exc:  # noqa: BLE001
                    ui.notify(f"{title} failed: {exc}", color="negative")
                    self.refresh_status()
                    self.refresh_logs()

            with ui.row().classes("gap-2"):
                safe_action_button("Cancel", dialog.close)
                # Red is for a confirm that loses or aborts something; a routine one is the way forward.
                (danger_action_button if destructive else primary_action_button)("Confirm", confirmed)
        dialog.open()

    def _notify_fluidnc_offline(self, detail: str) -> None:
        """Show one friendly, dismissible offline notice per offline transition.

        The raw technical detail (host:port, timeout kind) is demoted to a
        secondary caption here and is also already routed to the logs view via
        supervisor.check_fluidnc()/refresh_logs(). Repeated checks while still
        offline (CONNECT re-clicks, incidental probes after other FluidNC
        actions) are suppressed until the state flips back online.
        """
        if self._fluidnc_offline_notified:
            return
        self._fluidnc_offline_notified = True
        # Transient: it marks the moment of the transition. The persistent fact is the
        # offline banner (reflows layout) and the OFFLINE chip -- a sticky floating toast
        # occluded whatever sat under it (F-006, F-102).
        ui.notify(
            "Plotter offline — check power and WiFi, then press CONNECT on SETUP.",
            caption=detail,
            type="negative",
            close_button="DISMISS",
            timeout=8000,
        )

    async def fluidnc_action(
        self, label: str, action: Any, *, refresh_probe: bool = True, success_message: str | None = None
    ) -> None:
        ui.notify(f"Sending {label}...", color="info")
        telemetry.log_event("task_start", task=f"fluidnc:{label}")
        try:
            state = await self._blocking(action)
        except Exception as exc:  # noqa: BLE001
            telemetry.log_event("task_fail", task=f"fluidnc:{label}", error=str(exc)[:200])
            ui.notify(f"{label} failed: {exc}", color="negative")
            self.refresh_status()
            self.refresh_logs()
            self.restore_workspace()
            return
        telemetry.log_event(
            "task_ok" if state.status == ComponentStatus.RUNNING else "task_fail",
            task=f"fluidnc:{label}",
        )
        if state.status == ComponentStatus.RUNNING and success_message:
            ui.notify(success_message, color="positive")
        else:
            ui.notify(state.message, color="positive" if state.status == ComponentStatus.RUNNING else "warning")
        if refresh_probe or state.status == ComponentStatus.ERROR:
            # After a failure too: a failed homing leaves the board in Alarm while the chip
            # said IDLE, and UNLOCK is only offered for the state the GUI last saw.
            await self.check_fluidnc(scan=False)
        self.refresh_status()
        self.refresh_logs()
        self.restore_workspace()

    async def check_fluidnc(self, *, scan: bool = False, pressed: bool = False) -> None:
        if self._frame_task is not None or self._print_running or self.supervisor.is_printing():
            return  # a second connection mid-stream crashed the board (2026-11-27)
        if pressed:  # a pressed CONNECT always ends in a result, also the tenth time offline (audit 2026-12-10 F-020)
            self._fluidnc_offline_notified = False
        # The check at page load is quiet: the chip reads CONNECTING, then the offline banner or
        # IDLE says the result. Its two toasts ('Looking...' under a red 'Plotter offline') sat over
        # the rail and repeated the banner word for word (critique 2026-12-15).
        quiet = not pressed and not self._probed
        if not quiet:
            notify_if_connected("Looking for the plotter...", color="info")
        try:
            probe = await self._blocking(self.supervisor.probe_fluidnc, scan=scan)
        except Exception as exc:  # noqa: BLE001
            self._probed = True
            notify_if_connected(f"FluidNC check failed: {exc}", color="negative")
            self.refresh_logs()
            self.restore_workspace()
            return
        self._probed = True
        if probe is None:  # ponytail: no configured endpoint yet — offline, not an error
            self._fluidnc_offline = True
            self.update_fluidnc_labels({"controller_state": "Offline", "message": "No FluidNC endpoint configured"})
            self._notify_fluidnc_offline("No FluidNC endpoint configured yet.")
            self.refresh_logs()
            self.restore_workspace()
            return
        self.supervisor.check_fluidnc(probe)
        result = {**probe.to_dict(), "online": probe.online, "host": probe.telnet_host, "port": probe.telnet_port}
        self.update_fluidnc_labels(result)
        self._fluidnc_offline = not probe.online
        if probe.online:
            self._fluidnc_offline_notified = False
            if not quiet:
                notify_if_connected(probe.message, color="positive")
        elif not quiet:
            self._notify_fluidnc_offline(probe.message)
        self.refresh_logs()
        self.restore_workspace()

    async def scan_fluidnc(self) -> None:
        await self.check_fluidnc(scan=True, pressed=True)

    def set_work_zero(self) -> None:
        self.confirm_action(
            "SET WORK ZERO",
            "First jog the pen to the point of the paper where the drawing's anchor (top-left unless changed "
            "below the jog keys) should land. Confirm: where the pen stands now becomes the drawing's zero. "
            "Pen height is not changed.",
            self._set_work_zero_then_print,
            destructive=False,
        )

    async def _set_work_zero_then_print(self) -> None:
        await self.fluidnc_action("set work zero", self.supervisor.set_work_zero, success_message="Work zero set")
        if self.supervisor.runtime_store.load_plotter_readiness().work_zero_set:
            await self._start_print_if_system_running()

    def home_xy(self) -> None:
        self.confirm_action(
            "HOME ALL",
            "The head travels to the homing corner on every axis. Keep the bed clear.",
            lambda: self.fluidnc_action(
                "home all", self.supervisor.home_xy_fluidnc, refresh_probe=False, success_message="Homed all axes"
            ),
            destructive=False,
        )

    def home_axis(self, axis: str) -> None:
        self.confirm_action(
            f"HOME {axis}",
            f"The head travels to the {axis} end of the homing corner. Keep the bed clear. "
            "If the plotter refuses, use HOME ALL.",
            lambda: self.fluidnc_action(
                f"home {axis}",
                lambda: self.supervisor.home_fluidnc(axis),
                refresh_probe=False,
                success_message=f"Homed {axis}",
            ),
            destructive=False,
        )

    async def poll_position(self) -> None:
        """Keep the bar's X/Y/Z live during a print, from the stream's own status reports.

        Only while printing, where the probe opens no socket. Idle, every probe is a new telnet
        socket plus an HTTP GET; at one per 1.5 s the board panicked into its default config
        five times on 2026-12-09. Between prints the bar updates after each jog/zero action.
        """
        if self._position_poll_busy or self._fluidnc_offline or not self.supervisor.is_printing():
            return
        self._position_poll_busy = True
        try:
            probe = await self._blocking(self.supervisor.probe_fluidnc, scan=False)
        finally:
            self._position_poll_busy = False
        if probe is not None and probe.online:
            self.update_fluidnc_labels(probe.to_dict())

    def refresh_canvas_map(self) -> None:
        if self.canvas_map is None:
            return
        plotter = self.supervisor.plotter_settings
        self.canvas_map.set_content(
            canvas_map_svg(
                (plotter.machine_x_travel_mm, plotter.machine_y_travel_mm),
                self._work_offset,
                self._machine_xy,
                drawing=self.drawing_mm,
                anchor=WORK_ZERO_ANCHORS.get(self.settings.work_zero_anchor, (0.0, 0.0)),
                width_px=140,  # a footprint, not a drawing: at 180 the rail ran 40px past an 800px window
            )
        )

    def sheet_corner_here(self) -> None:
        """The pen is on the paper's top-left corner: record it as the sheet position."""
        if self._machine_xy is None:
            ui.notify("No pen position from the board yet", color="warning")
            return
        self.fields["sheet_x_mm"].set_value(round(self._machine_xy[0], 1))
        self.fields["sheet_y_mm"].set_value(round(self._machine_xy[1], 1))

    async def load_controller_settings(self, *, pressed: bool = False) -> None:
        if self._print_running or self._frame_task is not None or self.supervisor.is_printing():
            return  # the read is a second conversation with a board that is busy streaming
        # Not _blocking: it raises on None, and None is this call's own 'the board did not answer'.
        # That raise was swallowed here, so READ FROM BOARD offline said nothing (audit 2026-12-10 F-020).
        values = await run.io_bound(self.supervisor.read_controller_settings)
        if values is None:
            if pressed:  # the read on page load stays quiet: the offline banner already says why
                notify_if_connected(
                    "The plotter did not answer, so nothing was read. Press CONNECT, then READ FROM BOARD again.",
                    color="warning",
                )
            return
        self._board_values = dict(values)
        for name, value in values.items():
            if name in self.controller_fields:
                self.controller_fields[name].set_value(value)
        self.refresh_canvas_map()
        self._adopt_board_acceleration(values)

    def _adopt_board_acceleration(self, values: dict[str, float]) -> None:
        """Estimates must use the acceleration the board runs, not the one the GUI remembers.

        2026-12-09: the board read 135 mm/s2 again while the GUI estimated with 150 -- a reboot
        or panic brings back whatever the board's config file holds, and nothing said so.
        """
        board = min(values.get("x_accel", 0.0), values.get("y_accel", values.get("x_accel", 0.0)))
        if board <= 0 or abs(board - self.settings.xy_acceleration_mm_s2) < 0.5:
            return
        was = self.settings.xy_acceleration_mm_s2
        self.settings.xy_acceleration_mm_s2 = board
        if "xy_acceleration_mm_s2" in self.fields:
            self.fields["xy_acceleration_mm_s2"].set_value(board)
        self._save_settings()
        notify_if_connected(
            f"Board runs acceleration {board:g} mm/s2, not {was:g}: estimates now use the board's value. "
            "To change what the board runs, use WRITE TO BOARD.",
            color="warning",
        )

    def write_controller_settings(self) -> None:
        values = {
            name: float(field.value) for name, field in self.controller_fields.items() if field.value not in (None, "")
        }
        changed = {name: value for name, value in values.items() if value != self._board_values.get(name)}
        if not self._board_values or not changed:
            # The dialog read 'Set {} on the controller' and still offered the write (audit 2026-12-10 F-019).
            ui.notify(
                "Nothing to write: press READ FROM BOARD first, then change a value."
                if not self._board_values
                else "Nothing to write: the fields match what the board runs.",
                color="warning",
            )
            return
        listed = ", ".join(
            f"{name.replace('_', ' ')} {self._board_values[name]:g} \u2192 {value:g}" for name, value in changed.items()
        )
        self.confirm_action(
            "WRITE TO BOARD",
            f"Set {listed} on the controller and save its config file. The running config is backed up "
            "to logs/fluidnc_backup first.",
            lambda: self._write_controller_settings(changed),
        )

    async def _write_controller_settings(self, values: dict[str, float]) -> None:
        ok, message = await self._blocking(self.supervisor.write_controller_settings, values)
        ui.notify(message, color="positive" if ok else "negative")
        await self.load_controller_settings()
        if ok and "x_accel" in values:
            # Plot-time estimates must use what the board now runs.
            self.settings.xy_acceleration_mm_s2 = min(values["x_accel"], values.get("y_accel", values["x_accel"]))
            if "xy_acceleration_mm_s2" in self.fields:
                self.fields["xy_acceleration_mm_s2"].set_value(self.settings.xy_acceleration_mm_s2)
            self._save_settings()

    async def jog(self, axis: str, sign: float) -> None:
        distance = sign * float(self.fields["jog_step"].value or 1)
        feed = float(self.fields["jog_feed"].value or 1000)
        await self.fluidnc_action(
            f"jog {axis}",
            lambda: self.supervisor.jog_fluidnc(axis, distance, feed),
            refresh_probe=False,
            success_message=f"Jogged {axis} {distance:+g}mm",
        )

    async def jog_x_negative(self) -> None:
        await self.jog("X", -1)

    async def jog_x_positive(self) -> None:
        await self.jog("X", 1)

    async def jog_y_negative(self) -> None:
        await self.jog("Y", -1)

    async def jog_y_positive(self) -> None:
        await self.jog("Y", 1)

    async def jog_z(self, sign: float) -> None:
        """One Z-tune step. Refuses to leave [floor, 0] instead of clamping silently:

        a jog that lands somewhere other than where the operator asked is worse than
        one that says why it will not move.
        """
        # The step is in SERVO MICROSECONDS, like every Z position: millimetres here were a
        # scale the machine made up (25 Z units measure 6.8 mm of real pen travel), so a
        # 0.1 mm step meant nothing an operator could see or check against a rule.
        step_us = abs(float(self.fields["z_step"].value or 10))
        step = abs(z_for_pulse(0, z_pulse_range(self.settings)) - z_for_pulse(step_us, z_pulse_range(self.settings)))
        if self._machine_z is None:
            await self.check_fluidnc(scan=False)
        if self._machine_z is None:
            ui.notify("Machine Z unknown - connect FluidNC first (CONNECT on SETUP).", color="warning")
            return
        target = self._machine_z + sign * step
        if target < Z_ABSOLUTE_FLOOR_MM or target > 0.0:
            ui.notify(
                f"Z jog refused: {target:.2f} mm is outside {Z_ABSOLUTE_FLOOR_MM:g}..0 mm.",
                color="warning",
            )
            return
        feed = float(self.settings.z_feed_mm_min or 1000.0)
        # refresh_probe=True, unlike XY jogs: the whole point of a Z step is reading
        # the new machine Z back off the status report.
        await self.fluidnc_action(
            "jog Z",
            lambda: self.supervisor.jog_fluidnc("Z", sign * step, feed),
            refresh_probe=True,
            success_message=f"Jogged Z {sign * step:+g}mm",
        )

    async def jog_z_up(self) -> None:
        await self.jog_z(1)

    async def jog_z_down(self) -> None:
        await self.jog_z(-1)

    async def capture_z_us(self, field_key: str) -> None:
        """Write the machine's reported Z into one of the five pulse fields, via pulse_for_z.

        Writes the widget, not settings, because commit_z_position re-reads every widget through persist_and_refresh and would
        clobber a value set on settings directly.
        """
        if self._machine_z is None:
            await self.check_fluidnc(scan=False)
        if self._machine_z is None:
            ui.notify("Machine Z unknown - connect FluidNC first (CONNECT on SETUP).", color="warning")
            return
        control = self.fields.get(field_key)
        if control is None:
            ui.notify(f"No {field_key} control on this screen.", color="warning")
            return
        pulse_us = pulse_for_z(self._machine_z, z_pulse_range(self.settings))
        control.value = pulse_us
        control.update()
        # commit_z_position notifies its own refusal (and reverts the widget) when the
        # captured pulse would invert the five-position order, so nothing more to say here.
        if self.commit_z_position(field_key):
            ui.notify(f"{field_key} = {pulse_us} us - SAVE AS PROFILE to keep it.", color="positive")

    def commit_z_position(self, key: str) -> bool:
        """Validate the five Z pulse widgets as a set and persist only if they are in order.

        Reads every position field, not just `key`, because ZPositions.problems() is a
        property of the whole ordered set, not of one value. Refused rather than clamped:
        clamping would quietly move a position the operator just measured off the machine,
        and an inverted pair here drives the pen through the paper or through its own
        mechanical stop.
        """
        fields = self.fields
        candidate = ZPositions(
            top_mech_us=int(fields["z_top_mech_us"].value or 0),
            top_soft_us=int(fields["z_top_soft_us"].value or 0),
            load_us=int(fields["z_load_us"].value or 0),
            bottom_soft_us=int(fields["z_bottom_soft_us"].value or 0),
            bottom_mech_us=int(fields["z_bottom_mech_us"].value or 0),
        )
        problems = candidate.problems()
        if problems:
            # ctx.settings holds exactly the last value that DID commit -- persist_and_refresh
            # only ever runs from the success branch below -- so it is the correct value to
            # revert the widget to, with no separate "last known good" bookkeeping needed.
            # The Z fields commit on blur/Enter, so this reassignment does not re-enter.
            fields[key].value = getattr(self.settings, key)
            fields[key].update()
            ui.notify(problems[0], color="negative")
            return False
        self.persist_and_refresh()
        if getattr(self.supervisor, "pen_up_mm", None) is not None:
            # A drawing is streaming: its lifts follow from the next one sent (machine.live_pen_up).
            self.supervisor.pen_up_mm = self.settings.z_up_mm
        return True

    def nudge_pen_up(self, sign: int) -> None:
        """Move pen-up (Top soft) one Z step while a drawing prints, to find the lowest lift that clears.

        Nothing is sent to the board: the stream writes the height into each lift as it goes out.
        """
        control = self.fields["z_top_soft_us"]
        # Pulses rise as the pen goes down: ZPositions.problems() orders the five that way.
        wanted = int(control.value or 0) - sign * abs(int(self.fields["z_step"].value or 10))
        control.value = wanted
        control.update()
        self.z_row_commit["z_top_soft_us"]()  # validates the five as a set, saves, refreshes the mm column
        if int(self.settings.z_top_soft_us) == wanted:
            ui.notify(f"Pen-up {wanted} us (Z {self.settings.z_up_mm:.2f}): from the next lift.", color="info")

    async def goto_z_position(self, field_key: str) -> None:
        """Move the servo to one of the five named positions, by its pulse field.

        The two mechanical marks are reachable on purpose: measuring the real travel with a
        rule means parking at each end. The pen comes out of the holder first -- the bottom
        mark is where the arm rests against its own stop.
        """
        control = self.fields.get(field_key)
        if control is None:
            ui.notify(f"No {field_key} control on this screen.", color="warning")
            return
        pulses = z_pulse_range(self.settings)
        target = z_for_pulse(float(control.value or 0), pulses)
        target = min(0.0, max(Z_ABSOLUTE_FLOOR_MM, target))
        await self.fluidnc_action(
            f"go to {field_key}",
            lambda: self.supervisor.goto_z_fluidnc(target),
            refresh_probe=True,
            success_message=f"At {target:.2f} mm",
        )

    async def goto_load(self) -> None:
        """Move to the saved pen-load position so the holder clamps against the plate."""
        await self.fluidnc_action(
            "pen load",
            self.supervisor.pen_load_fluidnc,
            refresh_probe=True,
            success_message="At pen load",
        )

    async def pen_up(self) -> None:
        await self.fluidnc_action(
            "pen up", self.supervisor.pen_up_fluidnc, refresh_probe=False, success_message="Pen up"
        )

    async def go_to_work_zero(self) -> None:
        await self.fluidnc_action(
            "go to work zero",
            self.supervisor.go_to_work_zero_fluidnc,
            refresh_probe=False,
            success_message="At work zero",
        )

    async def pen_down(self) -> None:
        await self.fluidnc_action(
            "pen down", self.supervisor.pen_down_fluidnc, refresh_probe=False, success_message="Pen down"
        )

    def unlock_alarm(self) -> None:
        self.confirm_action(
            "UNLOCK ALARM",
            "Clears the plotter's alarm. Nothing moves. Home again before the next print.",
            lambda: self.fluidnc_action("unlock", self.supervisor.unlock_fluidnc_alarm),
            destructive=False,
        )

    @_instrumented("stop_print")
    async def stop_print(self) -> None:
        busy = self._print_running or self._frame_task is not None or self.supervisor.is_printing()
        if not self.oracle and not busy:
            # It used to answer 'Stop requested; draining the last moves' and pause nothing
            # (audit 2026-12-10 F-007). In the Oracle GUI the same button also pauses the queue.
            ui.notify("Nothing is printing.", color="warning")
            return
        self._frame_stop = True  # a looping frame trace must not start another lap
        state = await self._blocking(self.supervisor.stop_print)
        ui.notify(state.message, color="warning")
        self.refresh_status()
        self.refresh_logs()

    @_instrumented("change_pen")
    async def change_pen(self) -> None:
        """Pause the print at a line, park, let the operator swap the pen, resume from that line."""
        if self._frame_task is not None:
            ui.notify("Stop the frame trace first", color="warning")
            return
        if self._print_running:
            # One FluidNC connection while streaming: the stream itself stops and parks next.
            self._pen_change_after_stop = True
            await self._blocking(self.supervisor.stop_print)
            ui.notify("Finishing the buffered moves, then parking for the pen change...", color="info")
            return
        await self._pen_change_dialog()

    def only_while_drawing(self, element: Any) -> Any:
        """Enable a control only while a drawing is streaming: it acts on that stream and nothing else."""
        self._drawing_only.append(element)
        return element

    def lock_while_printing(
        self, element: Any, *, during_trace: bool = True, ready: Callable[[], bool] | None = None
    ) -> Any:
        """Disable a control for the length of a print instead of refusing it after the press.

        `ready` also disables it while there is nothing for it to act on (audit 2026-12-10 F-021).
        """
        self._print_locked.append((element, during_trace, ready))
        return element

    def apply_print_locks(self) -> None:
        tracing = self._frame_task is not None
        busy = self._streaming or self._print_running or tracing
        for element, during_trace, ready in self._print_locked:
            # The CREATE strip stays live during a frame trace: the same button stops it, and PRINT ends a loop.
            free = not busy or (tracing and not during_trace)
            element.set_enabled(free and (ready is None or ready()))
        for element in self._drawing_only:
            element.set_enabled(getattr(self.supervisor, "pen_up_mm", None) is not None)

    def _refresh_print_banner(self, printing: bool) -> None:
        if self.print_banner is None:
            return
        paused = None if printing or self._print_running else self.supervisor.paused_print()
        if printing and self._controller_state.lower().startswith("hold"):
            text = (
                "EMERGENCY STOP: the plotter is holding mid-print. RESUME continues from where it stopped. "
                "To abandon the print instead: SETUP \u2192 MACHINE \u2192 RESET / ABORT."
            )
            resume, cancel = "RESUME", False
        elif paused is not None:
            line = paused.get("done", paused.get("sent"))
            total = paused.get("whole") or paused.get("total")
            text = f"Print paused at line {line} of {total}: {paused.get('label', '')}"
            resume, cancel = f"RESUME FROM LINE {line}", True
        else:
            self.print_banner.set_visibility(False)
            return
        self.print_banner_label.set_text(text)
        self.print_banner_resume.set_text(resume)
        self.print_banner_cancel.set_visibility(cancel)
        self.print_banner.set_visibility(True)

    async def banner_resume(self) -> None:
        if self.supervisor.is_printing():  # holding mid-print: the stream is alive and waits for cycle start
            self.resume_after_hold()
            return
        paused = self.supervisor.paused_print()
        if paused is None:
            self.refresh_status()
            return
        ui.notify(f"Resuming from line {paused.get('done', paused.get('sent'))}...", color="info")
        await self._run_print(self.supervisor.resume_paused_print, self.settings)

    def cancel_paused_print(self) -> None:
        async def forget() -> None:
            state = await self._blocking(self.supervisor.discard_paused_print)
            ui.notify(state.message, color="warning")
            self.refresh_status()

        self.confirm_action(
            "CANCEL PRINT",
            "This forgets where the print stopped. It cannot be resumed afterwards; the paper keeps what is drawn.",
            forget,
        )

    def notify_refusal(self, message: str, *, error: bool = False) -> None:
        """A refused or failed print stays on screen until dismissed: a 5 s toast read as
        "DONE does nothing" on 2026-11-27, when the resume was refused for an Alarm."""
        if any(not note.is_deleted and note.message == message for note in self._refusals):
            return  # PRINT pressed again: the same refusal is still on screen, a second copy adds nothing
        self._refusals.append(
            ui.notification(message, color="negative" if error else "warning", timeout=0, close_button="OK")
        )

    async def _pen_change_dialog(self) -> None:
        state = await self._blocking(self.supervisor.park_for_pen_change)
        self.refresh_status()
        if state.status == ComponentStatus.ERROR:
            self.notify_refusal(state.last_error or state.message, error=True)
            return
        paused = self.supervisor.paused_print()
        where = f" The print resumes from line {paused.get('done', paused['sent'])}." if paused else ""
        with (
            ui.dialog().props("persistent") as dialog,
            card("CHANGE PEN", f"Swap the pen and seat it on the plate, then press DONE.{where}"),
        ):

            async def done() -> None:
                dialog.close()
                await self._blocking(self.supervisor.pen_up_fluidnc)
                if self.supervisor.paused_print() is not None:
                    ui.notify("Resuming the print...", color="info")
                    await self._run_print(self.supervisor.resume_paused_print, self.settings)
                self.refresh_status()

            async def pen_up_only() -> None:
                dialog.close()
                await self._blocking(self.supervisor.pen_up_fluidnc)
                self.refresh_status()

            with toolbar():
                safe_action_button("Pen up, don't resume", pen_up_only).set_visibility(paused is not None)
                primary_action_button("DONE", done)
        dialog.open()

    @_instrumented("emergency_stop")
    async def emergency_stop(self) -> None:
        state = await self._blocking(self.supervisor.emergency_stop_fluidnc)
        if state.status == ComponentStatus.ERROR:
            # The bare socket error ('[Errno 61] Connection refused') told nobody the machine may still be moving.
            self.notify_refusal(
                f"EMERGENCY STOP NOT SENT: the plotter is unreachable. Cut its power if it is moving. ({state.message})",
                error=True,
            )
        else:
            ui.notify(state.message, color="negative")
        self.refresh_status()
        self.refresh_logs()

    def resume_after_hold(self) -> None:
        self.confirm_action(
            "RESUME AFTER HOLD",
            "The plotter continues from where it stopped. Confirm only when the bed is clear.",
            lambda: self.fluidnc_action("resume", self.supervisor.resume_fluidnc),
            destructive=False,
        )

    def soft_reset(self) -> None:
        self.confirm_action(
            "SOFT RESET / ABORT",
            "Aborts whatever the plotter is doing and resets its controller. Work zero must be set again "
            "before the next print.",
            lambda: self.fluidnc_action("soft reset", self.supervisor.soft_reset_fluidnc),
        )

    def restart_board(self) -> None:
        self.confirm_action(
            "RESTART BOARD",
            "Reboots the controller board (about 10 seconds). Use when it is stuck in its fallback "
            "config (error:152). Home again afterwards.",
            lambda: self.fluidnc_action("restart board", self.supervisor.restart_fluidnc_board),
        )

    # ---- Mac mini uploader ----------------------------------------------------

    async def start_macmini(self) -> None:
        await run.io_bound(self.supervisor.start_macmini_uploader)
        self.refresh_component_status()

    async def stop_macmini(self) -> None:
        await run.io_bound(self.supervisor.stop_macmini_uploader)
        self.refresh_component_status()

    async def restart_macmini(self) -> None:
        await run.io_bound(self.supervisor.restart_macmini_uploader)
        self.refresh_component_status()

    async def scan_macmini(self) -> None:
        await run.io_bound(self.supervisor.scan_macmini_once)
        self.refresh_component_status()

    # ---- thermal printer (through the supervisor facade) ----------------------

    def _thermal_url(self) -> str:
        url = str(self.fields["thermal_printer_url"].value or "").strip()
        self.supervisor.save_thermal_printer_url(url)
        return url

    def _update_thermal_label(self, message: str) -> None:
        if self.thermal_printer_labels:
            self.thermal_printer_labels["message"].set_text(message[:220] or "-")

    def latest_receipt_session_dir(self) -> Path | None:
        return self.supervisor.latest_receipt_session_dir()

    async def thermal_printer_status(self) -> None:
        url = self._thermal_url()
        ok, output = await self._blocking(self.supervisor.thermal_status, esp32_url=url)
        self._update_thermal_label(output)
        ui.notify(
            "Thermal printer status updated" if ok else "Thermal printer offline", color="positive" if ok else "warning"
        )

    async def thermal_printer_connect(self) -> None:
        url = self._thermal_url()
        ok, output = await self._blocking(self.supervisor.thermal_connect, esp32_url=url)
        self._update_thermal_label(output)
        ui.notify(
            "Thermal printer connected" if ok else "Thermal printer connection failed",
            color="positive" if ok else "warning",
        )

    async def thermal_printer_test_receipt(self) -> None:
        url = self._thermal_url()
        ok, output = await self._blocking(self.supervisor.thermal_test, message="ORACLE THERMAL TEST", esp32_url=url)
        self._update_thermal_label(output)
        ui.notify("Thermal test sent" if ok else "Thermal test failed", color="positive" if ok else "warning")

    async def _thermal_print_session(self, session_dir: Path | None) -> None:
        if session_dir is None or not session_dir.exists():
            ui.notify("No receipt session folder found", color="warning")
            return
        url = self._thermal_url()
        ok, output = await self._blocking(self.supervisor.thermal_print_receipt, session_dir, esp32_url=url)
        self._update_thermal_label(output)
        ui.notify(
            f"Thermal receipt sent: {session_dir.name}" if ok else "Thermal receipt failed",
            color="positive" if ok else "warning",
        )

    async def thermal_printer_print_latest(self) -> None:
        await self._thermal_print_session(self.latest_receipt_session_dir())

    async def thermal_printer_print_selected(self) -> None:
        raw = str(self.fields["thermal_session_dir"].value or "").strip()
        await self._thermal_print_session(Path(raw).expanduser() if raw else self.latest_receipt_session_dir())


def _format_gui_tuple(value: Any) -> str:
    if not value:
        return "-"
    try:
        return ",".join(f"{float(item):.3f}" for item in value)
    except Exception:  # noqa: BLE001
        return str(value)


def _workspace_name(value: Any) -> str:
    if isinstance(value, str):
        return value
    for attribute in ("name", "value"):
        resolved = getattr(value, attribute, None)
        if isinstance(resolved, str):
            return resolved
    return str(value)
