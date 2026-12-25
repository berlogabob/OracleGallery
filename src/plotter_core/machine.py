from __future__ import annotations

import contextlib
import functools
import json
import math
import re
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from nejedraw_common.config import OracleSupervisorSettings, PlotterSettings
from nejedraw_common.gui_settings import GuiSettings
from nejedraw_common.logging import append_log
from nejedraw_common.models import (
    ComponentState,
    ComponentStatus,
    FluidNCCommandResult,
    FluidNCProbeResult,
    FluidNCState,
    PlotStatus,
    PlotterReadinessState,
    PlotterRuntimeConfig,
    PlotterRuntimeState,
    RuntimeStatus,
    SystemCheckLevel,
    SystemCheckResult,
)
from nejedraw_common.store import OracleRuntimeStore, PlotterStore
from plotter_core.fluidnc.board_print import LeftDrawing, print_from_board
from plotter_core.fluidnc.transport import (
    FluidNCTransport,
    PrintStopRequested,
    _g54_offset,
    _should_send_line,
    discover_fluidnc,
    is_failure_response,
    settings_for_fluidnc_host,
)
from plotter_core.gcode.direct_svg import create_direct_svg_print_job_from_gui
from plotter_core.gcode.estimate import (
    gcode_stream_eta_seconds,
    limits_for,
    line_times,
    remaining_seconds,
    sendable_line_indices,
)
from plotter_core.gcode.pen_cal import Z_ABSOLUTE_FLOOR_MM


def travel_problem(
    gcode: str,
    work_offset: tuple[float, float, float] | None,
    x_travel: float,
    y_travel: float,
) -> str | None:
    """Why this absolute G-code would leave the machine's travel from this work zero, or None.

    The soft limit only fires mid-run, as an Alarm; checking the moves up front turns that
    into a refusal the operator can act on (move work zero, pick another anchor, shrink).
    This is the whole print gate: the drawing, placed by its anchor at work zero, on the canvas.
    """
    if work_offset is None:
        return None
    x = y = 0.0
    xs: list[float] = []
    ys: list[float] = []
    for line in gcode.splitlines():
        if not re.match(r"\s*G[01]\b", line):
            continue
        if (mx := re.search(r"X(-?[\d.]+)", line)) is not None:
            x = float(mx.group(1))
            xs.append(x)
        if (my := re.search(r"Y(-?[\d.]+)", line)) is not None:
            y = float(my.group(1))
            ys.append(y)
    problems = []
    for axis, values, offset, travel in (("X", xs, work_offset[0], x_travel), ("Y", ys, work_offset[1], y_travel)):
        if not values:
            continue
        low, high = min(values) + offset, max(values) + offset
        if low < -0.01 or high > travel + 0.01:
            # The numbers alone left the operator pressing PRINT again (2026-12-10): say where
            # work zero has to be. Rounded inward, so the range named really fits.
            first, last = math.ceil(-min(values) * 10) / 10, math.floor((travel - max(values)) * 10) / 10
            fix = (
                f"it fits with work zero between {axis}{first:.1f} and {axis}{last:.1f}"
                if first <= last
                else f"it is {max(values) - min(values):.1f} mm, more than the machine's {travel:.1f}"
            )
            problems.append(
                f"{axis} would run {min(values):.1f}..{max(values):.1f} from work zero {axis}{offset:.1f}, "
                f"but the machine only has {-offset:.1f}..{travel - offset:.1f} ({fix})"
            )
    if not problems:
        return None
    return (
        "Drawing leaves the machine: "
        + "; ".join(problems)
        + ". Jog there and SET WORK ZERO, pick another anchor, or make the drawing smaller."
    )


# The board settings the GUI may change: XY acceleration and the canvas (max travel).
CONTROLLER_SETTING_KEYS: dict[str, str] = {
    "x_accel": "$/axes/x/acceleration_mm_per_sec2",
    "y_accel": "$/axes/y/acceleration_mm_per_sec2",
    "x_travel": "$/axes/x/max_travel_mm",
    "y_travel": "$/axes/y/max_travel_mm",
}


def parse_setting_lines(lines: list[str]) -> dict[str, float]:
    """`/axes/x/max_travel_mm=255` lines as {"/axes/x/max_travel_mm": 255.0}, keys lower-cased."""
    found: dict[str, float] = {}
    for line in lines:
        name, sep, value = line.partition("=")
        if sep:
            with contextlib.suppress(ValueError):
                found[name.strip().lstrip("$").lower()] = float(value.strip())
    return found


# Process-wide: STOP PRINT from any tab must reach the stream another tab started.
_STOP_PRINT = threading.Event()
# Process-wide: two PRINT presses (double click, two tabs) both passed preflight, because
# the stream only starts after the G-code is built; the second then failed over the first.
MAX_TRAVEL_GROWTH = 1.1
_PRINT_JOB = threading.Lock()


def _one_print_at_a_time(method: Callable[..., ComponentState]) -> Callable[..., ComponentState]:
    """Refuse a print entry point while another runs; clear STOP before its slow preflight."""

    @functools.wraps(method)
    def wrapper(self: MachineService, *args: object, **kwargs: object) -> ComponentState:
        if not _PRINT_JOB.acquire(blocking=False):
            return self.runtime_store.set_component(
                "print", ComponentStatus.WARNING, message="A print is already running; stop it first"
            )
        try:
            # Cleared here, not when streaming starts: a STOP pressed while the SVG is still
            # being built must cancel the print, not be wiped just before the first line.
            _STOP_PRINT.clear()
            return method(self, *args, **kwargs)
        finally:
            _PRINT_JOB.release()

    return wrapper


def _homing_disconnect_is_recoverable(result: FluidNCCommandResult) -> bool:
    command = result.command.strip().upper()
    message = result.message.lower()
    return command.startswith("$H") and (
        "closed" in message
        or "reset" in message
        or "timed out" in message
        or "connection" in message
        or "broken pipe" in message
    )


# Only the codes this machine has actually produced, counted from logs/oracle_supervisor.log
# (2026-05-13 -> 2026-08-11). Not a transcription of the whole GRBL table: an explanation
# for a code that has never fired here is a guess, and a wrong guess sends the operator
# somewhere useless. Longest key first so "error:152" is not matched by "error:15".
FLUIDNC_ERROR_HELP: tuple[tuple[str, str], ...] = (
    (
        "error:152",
        "FluidNC reports an invalid configuration. This is also what a panicked board looks like: "
        "it boots a built-in default with no motor pins. The system check restarts it automatically; "
        "you can also press RESTART BOARD (SETUP - MACHINE) or power-cycle the controller, then "
        "confirm $CD reports the real board before printing.",
    ),
    (
        "error:162",
        "FluidNC rejected a setting command ($nnn=). The G-code is trying to change controller "
        "settings mid-print, which this setup does not do -- regenerate it.",
    ),
    (
        "error:19",
        "FluidNC rejected the homing request for that axis. Home all axes together, or check that "
        "the axis has a limit switch configured.",
    ),
    (
        "error:5",
        "FluidNC homing is not enabled/configured. Skip homing for this setup, jog to the physical "
        "origin, lift the pen, then set work zero.",
    ),
    (
        "error:9",
        "FluidNC is locked and ignoring motion. Press UNLOCK ALARM, then home before printing -- "
        "the position reference is gone until you do.",
    ),
    (
        "alarm: homing fail approach",
        "The axis never reached its limit switch. Check the switch wiring and that nothing is "
        "blocking travel, then home again.",
    ),
    (
        "alarm: abort cycle",
        "Motion was aborted mid-cycle (soft reset or E-STOP). Home before the next print: the "
        "position reference is no longer trustworthy.",
    ),
    (
        "alarm: soft limit",
        "The G-code asked the machine to move outside its travel. Check the sheet size and the "
        "work-zero offset against echodraw/hardware/GEOMETRY.md -- the drawing does not fit.",
    ),
    (
        "alarm:2",
        "Soft limit hit: the commanded move is outside machine travel. Check sheet size and "
        "work-zero offset against echodraw/hardware/GEOMETRY.md.",
    ),
    (
        "[msg:err: reset to continue]",
        "The controller is in Alarm and refused the command. Press UNLOCK ALARM, then home.",
    ),
    # Not controller codes: the socket errors of a board that is off or off the network.
    # '[Errno 61] Connection refused' alone was the whole answer to a jog (audit 2026-12-10 F-005).
    (
        "connection refused",
        "The plotter is not reachable, so nothing was sent. Check its power and WiFi, then press CONNECT.",
    ),
    (
        "no route to host",
        "The plotter is not reachable, so nothing was sent. Check its power and WiFi, then press CONNECT.",
    ),
)


def _enrich_fluidnc_error(result: FluidNCCommandResult) -> FluidNCCommandResult:
    """Append a plain-English explanation to a FluidNC failure. Idempotent.

    home_fluidnc enriches before branching, and _record_fluidnc_command enriches again on
    the branch that reaches it -- without the already-explained guard the same sentence
    would be appended twice.
    """
    message = result.message.lower()
    for code, explanation in FLUIDNC_ERROR_HELP:
        if code not in message:
            continue
        if explanation in result.message:
            return result
        return FluidNCCommandResult(
            ok=False,
            command=result.command,
            response_lines=result.response_lines,
            error=f"{result.message} - {explanation}",
        )
    return result


_WORD = re.compile(r"([XYZF])(-?\d+(?:\.\d*)?)")


def resume_gcode(gcode: str, sent: int, gui_settings: GuiSettings) -> str:
    """The rest of `gcode` after its first `sent` sendable lines, with the modal state restored.

    The pen travels up to where the stop left it, lands at the Z it had, and the feed in
    force then is set again, so the first resumed stroke draws exactly as it would have.
    """
    commands = [line.strip() for line in gcode.splitlines() if _should_send_line(line)]
    last: dict[str, float] = {}
    for command in commands[:sent]:
        for letter, value in _WORD.findall(command.split(";")[0]):
            last[letter] = float(value)
    # An M3/M5 pen (use_z_servo off) is a spindle command, not a Z: lift with M5, travel,
    # then repeat the pen command in force, or the rest of the stroke is drawn in the air.
    spindle = next((c for c in reversed(commands[:sent]) if re.match(r"M[345]\b", c, re.I)), None)
    if spindle is not None:
        header = ["G21", "G90", "M5"]
        if "X" in last and "Y" in last:
            header.append(f"G0 X{last['X']:.3f} Y{last['Y']:.3f}")
        if not spindle.upper().startswith("M5"):
            header.append(spindle)
        if "F" in last:
            header.append(f"G1 F{last['F']:.2f}")
        return f"; resume from sendable line {sent}\n" + "\n".join(header + commands[sent:]) + "\n"
    z_up = gui_settings.z_up_mm
    header = ["G21", "G90", f"G0 Z{z_up:.3f}"]
    if "X" in last and "Y" in last:
        header.append(f"G0 X{last['X']:.3f} Y{last['Y']:.3f}")
    if last.get("Z", z_up) < z_up - 1e-3:
        header.append(f"G1 Z{last['Z']:.3f} F{gui_settings.z_feed_mm_min:.2f}")
    if "F" in last:
        header.append(f"G1 F{last['F']:.2f}")
    return f"; resume from sendable line {sent}\n" + "\n".join(header + commands[sent:]) + "\n"


_PEN_UP_LINE = re.compile(r"G0 Z-?\d+(?:\.\d+)?")
_PEN_DOWN_LINE = re.compile(r"G1 Z(-?\d+(?:\.\d+)?) F")


def live_pen_up(gcode: str, height_mm: Callable[[], float | None]) -> Callable[[str], str] | None:
    """A rewriter for transport.send: every pen lift goes to `height_mm()` as it reads when sent.

    The lift height was written into the file before the print, so finding the lowest lift that
    still clears the paper cost a whole drawing per try -- and lifts are about half of this
    machine's plot time. The file's own lift is its most common bare `G0 Z` line: a resumed
    print opens with one more, at whatever the setting is by then.
    None when the file lifts no pen this way (an M3/M5 pen, or nothing drawn).
    """
    lines = [line.strip() for line in gcode.splitlines()]
    lifts = Counter(line for line in lines if _PEN_UP_LINE.fullmatch(line))
    drops = [float(match.group(1)) for line in lines if (match := _PEN_DOWN_LINE.match(line))]
    if not lifts or not drops:
        return None
    written = lifts.most_common(1)[0][0]
    drawing_mm = max(drops)

    def rewrite(line: str) -> str:
        if line != written:
            return line
        height = height_mm()
        # At or below the drawing height a lift is no lift: every travel move would be a stroke.
        # The GUI refuses that long before (ZPositions.problems); this is for whatever else calls.
        return line if height is None or not drawing_mm < height <= 0.0 else f"G0 Z{height:.3f}"

    return rewrite


class MachineService:
    """Everything that drives the plotter: FluidNC status, jog, pen, homing, work zero,
    direct prints with stop, pause and resume.

    A mixin for now: SupervisorService supplies the stores and settings below and the
    system check, so the GUI keeps one object. The drawing tool will build this alone.
    """

    settings: OracleSupervisorSettings
    plotter_settings: PlotterSettings
    runtime_store: OracleRuntimeStore
    transport_factory: Callable[[PlotterSettings], FluidNCTransport]
    _work_offset_cache: tuple[float, float, float] | None = None  # G54, read once per change
    # The lift height of the drawing being streamed, None when none is. The operator's screen
    # writes it (SETUP > PEN) and the stream reads it at every lift: see live_pen_up.
    pen_up_mm: float | None = None

    def run_system_check(self, gui_settings: GuiSettings) -> SystemCheckResult:
        raise NotImplementedError

    def _system_check_fluidnc(self, timeout_seconds: float) -> tuple[bool, str]:
        probe = self.transport_factory(self.plotter_settings).probe(timeout_seconds=timeout_seconds)
        message = probe.message
        if probe.online and not probe.controller.is_idle:
            message = f"{probe.message}; controller must be Idle for real print"
        return probe.online and probe.controller.is_idle, message

    def _system_check_block_message(self, result: SystemCheckResult, action: str) -> str:
        first_critical = next((check for check in result.checks if check.level == SystemCheckLevel.CRITICAL), None)
        if first_critical is None:
            return "Not started: a system check failed (see LOGS)"
        return f"Not started: {first_critical.message} ({first_critical.name} check)"

    def stop_print(self) -> ComponentState:
        """Graceful stop: the stream checks this flag between G-code lines, drains the
        few moves already in the controller's buffer, lifts the pen and pauses --
        seconds, not row boundaries. Use emergency_stop_fluidnc() when motion must
        halt mid-move instead.
        """
        _STOP_PRINT.set()
        control = self.runtime_store.load_print_control()
        control.print_enabled = False
        control.operator_paused = True
        self.runtime_store.save_print_control(control)
        PlotterStore(self.plotter_settings.db_path).save_control_state(control)
        append_log("plotter", "Stop print requested by operator", level="warning", settings=self.settings)
        return self.runtime_store.set_component(
            "print", ComponentStatus.STOPPED, message="Stop requested; draining the last moves, then pen up"
        )

    def print_stop_requested(self) -> bool:
        """True from STOP PRINT until the next print starts, whichever tab pressed it."""
        return _STOP_PRINT.is_set()

    def _print_preflight(self, gui_settings: GuiSettings, *, action: str, what: str) -> ComponentState | None:
        """The gate every direct print passes, or the state that says why it may not.

        Checks, work zero and an Idle controller are the same requirements whatever the
        lines are: a calibration sheet drives the pen over the paper exactly as a drawing
        does, so it earns the same refusals rather than a second, laxer path.
        """
        gui_settings.apply_system_mode()
        system_check = self.run_system_check(gui_settings)
        if system_check.has_critical:
            message = self._system_check_block_message(system_check, action)
            append_log("plotter", f"{what} print blocked: {message}", level="warning", settings=self.settings)
            return self.runtime_store.set_component("print", ComponentStatus.WARNING, message=message)
        readiness = self.runtime_store.load_plotter_readiness()
        if not readiness.work_zero_set:
            # Names the control to press, not the internal command: PRINT TEXT answered
            # 'before PRINT SVG' and TRACE FRAME 'before PRINT SHEET' (audit 2026-12-10 F-010).
            message = "Set work zero first: SET WORK ZERO in the left rail, then press the button again"
            append_log(
                "plotter", f"{what} print blocked ({action}): {message}", level="warning", settings=self.settings
            )
            return self.runtime_store.set_component("print", ComponentStatus.WARNING, message=message)
        probe = self.probe_fluidnc()
        self.check_fluidnc(probe)
        if not probe.online:
            message = f"FluidNC is offline; cannot print directly: {probe.message}"
            append_log("plotter", message, level="warning", settings=self.settings)
            return self.runtime_store.set_component(
                "print", ComponentStatus.WARNING, message=message, last_error=probe.last_error
            )
        if not probe.controller.is_idle:
            state = probe.controller.state.value
            message = f"FluidNC is {state}; wait for Idle before {action}"
            append_log("plotter", message, level="warning", settings=self.settings)
            return self.runtime_store.set_component("print", ComponentStatus.WARNING, message=message)
        return None

    @_one_print_at_a_time
    def print_uploaded_svg(self, gui_settings: GuiSettings, *, svg_bytes: bytes, original_name: str) -> ComponentState:
        blocked = self._print_preflight(gui_settings, action="PRINT SVG", what="Drawing")
        if blocked is not None:
            return blocked
        self.paused_print_path.unlink(missing_ok=True)  # a new print supersedes a paused one

        try:
            job = create_direct_svg_print_job_from_gui(
                gui_settings,
                svg_bytes=svg_bytes,
                original_name=original_name,
                output_root=self.plotter_settings.spool_root / "uploaded_svg",
                plotter_settings=self.plotter_settings,
            )
        except Exception as exc:  # noqa: BLE001
            message = f"SVG is not printable: {exc}"
            append_log("plotter", message, level="error", settings=self.settings)
            return self.runtime_store.set_component(
                "print", ComponentStatus.ERROR, message=message, last_error=str(exc)
            )

        if (blocked := self._travel_block(job.gcode, what="Drawing")) is not None:
            return blocked
        return self._stream_gcode(job.gcode, sheet_id=job.sheet_id, label=job.label, gui_settings=gui_settings)

    @_one_print_at_a_time
    def print_gcode_file(
        self,
        path: Path,
        *,
        label: str,
        gui_settings: GuiSettings,
        preflight: bool = True,
        should_stop: Callable[[], bool] | None = None,
    ) -> ComponentState:
        """Stream a G-code file the machine can already run, as the calibration sheets are.

        pen_cal writes its ladders as G-code rather than SVG because an SVG cannot carry a
        per-stroke feed or Z. That left them unprintable from the app: the only print path
        took SVG, so the operator had to stream the spool file by hand. This is the missing
        half, and it is the SVG path's own streaming step with the SVG part removed.
        """
        # preflight=False only for a looping frame trace's later laps: the first lap passed it
        # on the same machine state, and re-running it between laps stopped the loop.
        blocked = self._print_preflight(gui_settings, action="PRINT SHEET", what="G-code sheet") if preflight else None
        if blocked is not None:
            return blocked
        try:
            gcode = path.read_text(encoding="utf-8")
        except OSError as exc:
            # A missing spool file is an ordinary outcome -- the sheet is generated first,
            # and generation can have failed or been pruned -- so it reads as a state the
            # operator sees, not a traceback.
            message = f"Cannot read G-code {path.name}: {exc}"
            append_log("plotter", message, level="error", settings=self.settings)
            return self.runtime_store.set_component(
                "print", ComponentStatus.ERROR, message=message, last_error=str(exc)
            )
        if preflight and (blocked := self._travel_block(gcode, what="G-code sheet")) is not None:
            return blocked
        return self._stream_gcode(
            gcode,
            sheet_id=path.stem,
            label=label,
            gui_settings=gui_settings,
            kind="G-code sheet",
            should_stop=should_stop,
        )

    def _stream_gcode(
        self,
        gcode: str,
        *,
        sheet_id: str,
        label: str,
        gui_settings: GuiSettings,
        kind: str = "Drawing",
        should_stop: Callable[[], bool] | None = None,
        done_before: int = 0,
        whole_total: int | None = None,
        attach: dict[str, object] | None = None,
    ) -> ComponentState:
        """Send one G-code document, reporting progress, ETA and the outcome.

        Shared by the uploaded-SVG print and the calibration sheets: the probe, the runtime
        state a screen reads, the planner-simulated time left and the plot_jobs row are the
        same work whatever produced the lines. `kind` is only the noun in the messages.
        `attach` is the record of a card print this program started before it was restarted.
        """
        plotter_store = PlotterStore(self.plotter_settings.db_path)
        # A caller with its own stop (the frame trace) is not a job anyone resumes.
        resumable = should_stop is None
        if resumable and _STOP_PRINT.is_set():
            message = f"{kind} cancelled before it started: {label}"
            append_log("plotter", message, level="warning", settings=self.settings)
            return self.runtime_store.set_component("print", ComponentStatus.STOPPED, message=message)
        own_stop = should_stop
        # STOP PRINT from any tab stops a frame trace too, not only the tab that started it.
        should_stop = _STOP_PRINT.is_set if own_stop is None else lambda: _STOP_PRINT.is_set() or own_stop()
        from_card = resumable and (attach is not None or gui_settings.print_from_card)
        acked = {"lines": 0 if attach is None else int(str(attach["sent"]))}
        sent_indices = sendable_line_indices(gcode)
        total_lines = len(sent_indices)
        # Simulated once before the first line goes out (~0.2s for 45k lines) so
        # record_progress only has to look up an index, not re-run the planner per line.
        try:
            stream_times = line_times(gcode, limits_for(gui_settings))
        except Exception:  # noqa: BLE001 -- eta is a nicety; a bad line must not block the print
            stream_times = []
        started_at = datetime.now(tz=UTC).isoformat() if attach is None else str(attach["started_at"])
        last_saved = {"at": 0.0}
        note = {"text": ""}

        def show_note(text: str) -> None:
            if text != note["text"]:
                note["text"], last_saved["at"] = text, 0.0
                append_log("plotter", f"{kind} {label}: {text}", settings=self.settings)
                record_progress(acked["lines"], total_lines)

        def record_progress(sent: int, total: int) -> None:
            acked["lines"] = sent  # in memory first: the pause point must not depend on the db
            now = time.monotonic()
            if now - last_saved["at"] < 1.0 and sent < total:
                return
            last_saved["at"] = now
            try:
                save_progress(sent, total)
            except Exception as exc:  # noqa: BLE001 -- a locked or full db must not end the print
                append_log("plotter", f"Progress not saved: {exc}", level="warning", settings=self.settings)

        def save_progress(sent: int, total: int) -> None:
            eta = gcode_stream_eta_seconds(stream_times, sent_indices, sent)
            # A resumed print reports against the whole drawing, not the remainder.
            sent, total = min(done_before + sent, whole_total or total), whole_total or total
            percent = (sent / total * 100.0) if total else 0.0
            plotter_store.save_runtime_state(
                PlotterRuntimeState(
                    status=RuntimeStatus.PRINTING,
                    message=f"Printing {kind} {label}: {sent}/{total} lines",
                    current_sheet_id=sheet_id,
                    gcode_lines_sent=sent,
                    gcode_lines_total=total,
                    gcode_progress_percent=percent,
                    current_row_index=1,
                    row_count=1,
                    current_cell_index=1,
                    current_cell_in_row=1,
                    row_cell_count=1,
                    sheet_progress_percent=percent,
                    eta_seconds=eta,
                    print_started_at=started_at,
                    note=note["text"],
                )
            )

        plotter_store.save_runtime_state(
            PlotterRuntimeState(
                status=RuntimeStatus.PRINTING,
                message=f"Printing {kind} {label}",
                current_sheet_id=sheet_id,
                gcode_lines_total=total_lines,
                row_count=1,
                row_cell_count=1,
                eta_seconds=remaining_seconds(stream_times, 0) if stream_times else None,
                print_started_at=started_at,
            )
        )
        self.runtime_store.set_component(
            "print", ComponentStatus.RUNNING, message=f"Printing {kind}: {label}", heartbeat=True
        )
        # Drawings only: the calibration sheets vary their Z on purpose, line by line.
        # An M3/M5 pen needs no flag here: its file has no Z lift, and live_pen_up returns None.
        # A file on the card is already written: its lifts cannot be tuned while it draws.
        rewrite = live_pen_up(gcode, lambda: self.pen_up_mm) if kind == "Drawing" and not from_card else None
        if rewrite is not None:
            self.pen_up_mm = gui_settings.z_up_mm
        try:
            transport = self.transport_factory(self.plotter_settings)
            if from_card:
                record = {
                    "sheet_id": sheet_id,
                    "label": label,
                    "kind": kind,
                    "done_before": done_before,
                    "whole_total": whole_total,
                    "started_at": started_at,
                }
                gcode_path = print_from_board(
                    transport,
                    gcode=gcode,
                    sheet_id=sheet_id,
                    progress_callback=record_progress,
                    should_stop=should_stop,
                    notice=show_note,
                    on_start=lambda: self._save_card_print(record),
                    attach=attach is not None,
                )
            else:
                gcode_path = transport.send(
                    gcode=gcode,
                    sheet_id=sheet_id,
                    dry_run=False,
                    progress_callback=record_progress,
                    should_stop=should_stop,
                    rewrite=rewrite,
                )
        except LeftDrawing as exc:
            # No outcome yet: the record and the PRINTING state stay for follow_card_print.
            append_log("plotter", f"{kind} {label}: program closed, {exc}", settings=self.settings)
            return self.runtime_store.load_component_state("print")
        except PrintStopRequested:
            self.card_print_path.unlink(missing_ok=True)
            # Graceful: the stream drained and the controller is Idle, not in Alarm.
            message = f"{kind} stopped: {label}"
            if resumable:
                done = done_before + acked["lines"]
                self._record_pause(sheet_id, label, kind, acked["lines"], total_lines, done, whole_total)
                message = f"{kind} paused at line {done}/{whole_total or total_lines}: {label}"
            plotter_store.save_runtime_state(
                PlotterRuntimeState(status=RuntimeStatus.OPERATOR_PAUSED, message=message, current_sheet_id=sheet_id)
            )
            append_log("plotter", message, settings=self.settings)
            if resumable:
                self.pen_up_fluidnc()  # the stream ends Idle wherever it stopped, often mid-stroke
            return self.runtime_store.set_component("print", ComponentStatus.STOPPED, message=message)
        except Exception as exc:  # noqa: BLE001
            self.card_print_path.unlink(missing_ok=True)
            message = f"{kind} print failed: {exc}"
            if resumable and acked["lines"]:
                # The lines still in the board's buffer may not have run: back off past them.
                backed = max(0, acked["lines"] - 20)
                self._record_pause(sheet_id, label, kind, backed, total_lines, done_before + backed, whole_total)
            plotter_store.save_runtime_state(
                PlotterRuntimeState(
                    status=RuntimeStatus.ERROR,
                    message=message,
                    current_sheet_id=sheet_id,
                    gcode_lines_total=total_lines,
                )
            )
            # Direct SVG is how every test sheet and calibration print goes out, and it
            # used to write no plot_jobs row at all -- so a failed print left nothing
            # durable to read afterwards. runtime_state holds only the most recent run.
            plotter_store.record_job_status(sheet_id, PlotStatus.FAILED, sheet_id=sheet_id, error=str(exc))
            append_log("plotter", message, level="error", settings=self.settings)
            if resumable:
                # The board drains its buffer and sits Idle wherever the stream died, often
                # mid-stroke: without this the pen soaks the paper until someone comes back.
                with contextlib.suppress(Exception):
                    self.pen_up_fluidnc()
            return self.runtime_store.set_component(
                "print", ComponentStatus.ERROR, message=message, last_error=str(exc)
            )
        finally:
            self.pen_up_mm = None  # nothing streaming: the screen's lift buttons go quiet

        self.card_print_path.unlink(missing_ok=True)
        plotter_store.save_runtime_state(
            PlotterRuntimeState(
                status=RuntimeStatus.OPERATOR_PAUSED,
                message=f"{kind} finished: {label}",
                current_sheet_id=sheet_id,
                last_sheet_path=str(gcode_path),
                gcode_lines_sent=total_lines,
                gcode_lines_total=total_lines,
                gcode_progress_percent=100.0,
                current_row_index=1,
                row_count=1,
                current_cell_index=1,
                current_cell_in_row=1,
                row_cell_count=1,
                cells_completed=1,
                rows_completed=1,
                sheet_progress_percent=100.0,
            )
        )
        plotter_store.record_job_status(sheet_id, PlotStatus.PRINTED, sheet_id=sheet_id)
        if resumable:
            self.paused_print_path.unlink(missing_ok=True)
        append_log("plotter", f"{kind} printed directly: {label} -> {gcode_path}", settings=self.settings)
        return self.runtime_store.set_component("print", ComponentStatus.STOPPED, message=f"{kind} printed: {label}")

    @property
    def card_print_path(self) -> Path:
        return self.plotter_settings.spool_root / "card_print.json"

    def _save_card_print(self, record: dict[str, object]) -> None:
        self.card_print_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")

    def card_print_waiting(self) -> bool:
        """A drawing was started from the card and nobody follows it: this program was restarted."""
        return self.card_print_path.exists() and not _PRINT_JOB.locked()

    @_one_print_at_a_time
    def follow_card_print(self, gui_settings: GuiSettings) -> ComponentState:
        """Pick up the drawing the plotter kept drawing from its card while this program was gone."""
        try:
            record = json.loads(self.card_print_path.read_text(encoding="utf-8"))
            sheet_id = str(record["sheet_id"])
            gcode = (self.plotter_settings.spool_root / f"{sheet_id}.gcode").read_text(encoding="utf-8")
            done_before = int(record["done_before"])
            label, kind, whole_total = str(record["label"]), str(record["kind"]), record["whole_total"]
            started_at = str(record["started_at"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.card_print_path.unlink(missing_ok=True)
            message = f"Cannot follow the drawing on the plotter's card: {exc}"
            append_log("plotter", message, level="error", settings=self.settings)
            return self.runtime_store.set_component(
                "print", ComponentStatus.ERROR, message=message, last_error=str(exc)
            )
        # The last progress seen: the pause point, should the board turn out to have stopped.
        seen = PlotterStore(self.plotter_settings.db_path).load_runtime_state()
        sent = max(0, seen.gcode_lines_sent - done_before) if seen.current_sheet_id == sheet_id else 0
        return self._stream_gcode(
            gcode,
            sheet_id=sheet_id,
            label=label,
            gui_settings=gui_settings,
            kind=kind,
            done_before=done_before,
            whole_total=whole_total,
            attach={"sent": sent, "started_at": started_at},
        )

    @property
    def paused_print_path(self) -> Path:
        return self.plotter_settings.spool_root / "paused_print.json"

    def _record_pause(
        self,
        sheet_id: str,
        label: str,
        kind: str,
        sent: int,
        total: int,
        done: int | None = None,
        whole: int | None = None,
    ) -> None:
        """Remember where a direct print stopped, on disk so a GUI restart can still resume it.

        `sent`/`total` index the spool file that was streaming (a resume's own file after a
        second pause); `done`/`whole` are the same point against the whole drawing, for display.
        """
        point = {
            "sheet_id": sheet_id,
            "label": label.split(" (from line")[0],
            "kind": kind,
            "sent": sent,
            "total": total,
            "done": sent if done is None else done,
            "whole": whole or total,
        }
        self.paused_print_path.parent.mkdir(parents=True, exist_ok=True)
        self.paused_print_path.write_text(json.dumps(point, indent=2) + "\n", encoding="utf-8")
        append_log("plotter", f"{kind} pause point: line {sent}/{total} of {sheet_id}", settings=self.settings)

    def discard_paused_print(self) -> ComponentState:
        """CANCEL PRINT: forget the resume point of a stopped print."""
        self.paused_print_path.unlink(missing_ok=True)
        append_log("plotter", "Paused print cancelled by operator", level="warning", settings=self.settings)
        return self.runtime_store.set_component("print", ComponentStatus.STOPPED, message="Paused print cancelled")

    def paused_print(self) -> dict[str, object] | None:
        try:
            return json.loads(self.paused_print_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def park_for_pen_change(self) -> ComponentState:
        """Pen up, rapid to the homing corner (machine 0,0), then the pen-load height."""
        lifted = self.pen_up_fluidnc()
        if lifted.status == ComponentStatus.ERROR:
            return lifted
        result = self.transport_factory(self.plotter_settings).send_commands(["G21", "G90", "G53 G0 X0 Y0"])
        parked = self._record_fluidnc_command(result, "Park for pen change")
        if parked.status == ComponentStatus.ERROR:
            return parked
        return self.pen_load_fluidnc()

    @_one_print_at_a_time
    def resume_paused_print(self, gui_settings: GuiSettings) -> ComponentState:
        """Stream the rest of the paused print: back to where it stopped, pen as it was."""
        point = self.paused_print()
        if point is None:
            return self.runtime_store.set_component("print", ComponentStatus.WARNING, message="No paused print")
        # DONE lifts the pen and resumes in one press, so the Idle check below could run while
        # that move was still planned: 'state Run', resume refused (audit 2026-12-10 F-006).
        # A dwell is the controller's own sync point -- it acks once the planner is empty
        # (10 ms, not zero: a zero dwell may be skipped). If it fails, the preflight says why.
        self.transport_factory(self.plotter_settings).send_commands(["G4 P0.01"], timeout_seconds=5.0)
        blocked = self._print_preflight(gui_settings, action="RESUME", what="Paused print")
        if blocked is not None:
            return blocked
        sheet_id, sent = str(point["sheet_id"]), int(str(point["sent"]))
        try:
            gcode = (self.plotter_settings.spool_root / f"{sheet_id}.gcode").read_text(encoding="utf-8")
        except OSError as exc:
            message = f"Cannot read the paused print: {exc}"
            return self.runtime_store.set_component(
                "print", ComponentStatus.ERROR, message=message, last_error=str(exc)
            )
        resumed = resume_gcode(gcode, sent, gui_settings)
        # Work zero can move during a pause; refuse now rather than hit a soft limit mid-print.
        if (blocked := self._travel_block(resumed, what="Paused print")) is not None:
            return blocked
        return self._stream_gcode(
            resumed,
            sheet_id=f"{sheet_id.split('__from')[0]}__from{sent}",
            label=f"{point['label']} (from line {point.get('done', sent)})",
            gui_settings=gui_settings,
            kind=str(point["kind"]),
            done_before=int(str(point.get("done", sent))),
            whole_total=int(str(point.get("whole", point["total"]))),
        )

    def _reconcile_readiness_with_controller(self, probe: FluidNCProbeResult) -> None:
        """Invalidate readiness when the controller says its position reference is gone.

        Readiness used to be latched: set once by set_work_zero() and cleared only by
        app-initiated actions. A panic, a reboot or an externally triggered alarm left the
        UI reporting "Work zero set; plotter ready" on a machine that had lost its
        reference -- observed three separate times during hardware testing on 2026-08-07.

        Alarm is the signal that the reference is gone. Hold is not: a feed hold, and a
        soft reset after it, both preserve MPos and G54, so those must stay ready.
        """
        if not probe.online or probe.controller.state != FluidNCState.ALARM:
            return
        readiness = self.runtime_store.load_plotter_readiness()
        if readiness.homing_required:
            return
        self.runtime_store.save_plotter_readiness(
            PlotterReadinessState(
                work_zero_set=readiness.work_zero_set,
                plotter_ready=False,
                homing_required=True,
                message="Controller alarm: position reference lost. Home before printing.",
            )
        )
        append_log(
            "plotter",
            "Controller reported alarm; homing is required before the next print",
            level="warning",
            settings=self.settings,
        )
        position = probe.controller.machine_position
        if position is not None and all(abs(axis) < 1e-6 for axis in position):
            self._save_reset_evidence()

    def _save_reset_evidence(self) -> Path | None:
        """Alarm at MPos 0,0,0 is a fresh boot: keep what the board says about it.

        The board reset four times on 2026-11-27 and its startup log is overwritten by the
        next boot, so the evidence is gone unless someone reads it at once. $SS is the
        startup log (it names a panic and a skipped config), [ESP420] the chip, free heap
        and WiFi signal. Saved over the same WiFi link, no USB needed.
        """
        sections = []
        transport = self.transport_factory(self.plotter_settings)
        for command in ("$SS", "[ESP420]"):
            result = transport.send_command(command, wait_for_ok=True)
            sections.append(f"## {command}\n" + "\n".join(result.response_lines or [result.message]))
        folder = self.plotter_settings.spool_root.parent / "logs" / "fluidnc_resets"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"reset_{datetime.now(tz=UTC).strftime('%Y%m%dT%H%M%SZ')}.txt"
            path.write_text("\n\n".join(sections) + "\n", encoding="utf-8")
        except OSError:
            return None
        append_log(
            "plotter", f"Board reset detected; startup log saved to {path}", level="warning", settings=self.settings
        )
        return path

    def check_fluidnc(self, probe: FluidNCProbeResult | None = None) -> ComponentState:
        probe = probe or self.probe_fluidnc()
        self._reconcile_readiness_with_controller(probe)
        online = probe.online and probe.controller.is_idle
        status = (
            ComponentStatus.RUNNING if online else ComponentStatus.WARNING if probe.online else ComponentStatus.OFFLINE
        )
        append_log(
            "plotter", f"FluidNC check: {probe.message}", level="info" if online else "warning", settings=self.settings
        )
        return self.runtime_store.set_component(
            "fluidnc",
            status,
            message=probe.message,
            last_error=probe.last_error,
            heartbeat=online,
        )

    def probe_fluidnc(self, *, scan: bool = True) -> FluidNCProbeResult:
        probe = self.transport_factory(self.plotter_settings).probe(
            timeout_seconds=self.plotter_settings.fluidnc_connect_timeout_seconds
        )
        if probe.online:
            self._fill_work_offset(probe)
            self._save_fluidnc_endpoint(probe)
            self.runtime_store.save_json("fluidnc_probe", probe.to_dict())
            return probe
        if not scan:
            self.runtime_store.save_json("fluidnc_probe", probe.to_dict())
            return probe
        append_log(
            "plotter",
            f"FluidNC configured endpoint failed, scanning current subnet: {probe.message}",
            level="warning",
            settings=self.settings,
        )
        discovered = discover_fluidnc(self.plotter_settings)
        if discovered.online:
            self._save_fluidnc_endpoint(discovered)
            append_log(
                "plotter",
                f"FluidNC discovered at {discovered.telnet_host}:{discovered.telnet_port}",
                settings=self.settings,
            )
            self.runtime_store.save_json("fluidnc_probe", discovered.to_dict())
            return discovered
        self.runtime_store.save_json("fluidnc_probe", probe.to_dict())
        return probe

    def _fill_work_offset(self, probe: FluidNCProbeResult) -> None:
        """Give every probe the G54 offset, not only the one status report in ~10 that carries WCO.

        Kept from the last report; read once with `$#` when nothing is known yet (fresh start,
        or right after SET WORK ZERO cleared it).
        """
        if probe.controller.work_offset is not None:
            self._work_offset_cache = probe.controller.work_offset
        elif self._work_offset_cache is None and not self.is_printing():
            # Mid-print the stream owns the socket; the offset waits for the next WCO report.
            try:
                reply = self.transport_factory(self.plotter_settings).send_commands(["$#"]).message
            except Exception:  # noqa: BLE001 -- a probe must not fail over a readout
                reply = ""
            self._work_offset_cache = _g54_offset(reply)
        probe.controller.work_offset = self._work_offset_cache

    def set_work_zero(self) -> ComponentState:
        if not self._manual_control_allowed("set work zero"):
            return self.runtime_store.load_component_state("ready")
        config = self.runtime_store.load_plotter_config()
        command = self._work_zero_command(config)
        self._work_offset_cache = None  # G54 is about to change; the next probe re-reads it
        result = self.transport_factory(self.plotter_settings).send_command(command, wait_for_ok=True)
        if not result.ok:
            self.runtime_store.save_plotter_readiness(
                PlotterReadinessState(message=f"Set work zero failed: {result.message}")
            )
            return self._record_fluidnc_command(result, "Set work zero")
        # Preserve an outstanding homing requirement: zeroing at an unknown position does
        # not make the machine safe, and a fresh PlotterReadinessState would silently
        # default homing_required back to False.
        previous = self.runtime_store.load_plotter_readiness()
        readiness = PlotterReadinessState(
            work_zero_set=True,
            plotter_ready=not previous.homing_required,
            homing_required=previous.homing_required,
            message=(
                "Work zero set, but homing is still required"
                if previous.homing_required
                else "Work zero set; plotter ready"
            ),
        )
        self.runtime_store.save_plotter_readiness(readiness)
        self.runtime_store.set_component("ready", ComponentStatus.RUNNING, message=readiness.message, heartbeat=True)
        return self._record_fluidnc_command(result, "Set work zero")

    def _work_zero_command(self, config: PlotterRuntimeConfig) -> str:
        command = (config.work_zero_command or self.plotter_settings.work_zero_command).strip()
        if (config.use_z_servo or self.plotter_settings.use_z_servo) and command.upper() in {
            "G10 L20 P1 X0 Y0",
            "G10 L20 P1 X0 Y0 Z0",
        }:
            return "G10 L20 P1 X0 Y0"
        return command

    def home_fluidnc(self, axis: str | None = None) -> ComponentState:
        if not self._manual_control_allowed("home"):
            return self.runtime_store.load_component_state("fluidnc")
        label = f"Home {axis or 'all'}"
        result = self.transport_factory(self.plotter_settings).home(axis)
        if not result.ok:
            result = _enrich_fluidnc_error(result)
        if result.ok:
            # Only a full home restores the XY reference; "$H=Z" must not clear the flag.
            return self._record_homing_result(result, label, full_home=axis is None)
        if _homing_disconnect_is_recoverable(result) and self._homing_completed_after_disconnect():
            # A dropped connection mid-home usually means the home carried on fine --
            # but a board browning out mid-home produces the same disconnect and used
            # to be recorded as a successful home. Only believe it once the controller
            # actually reports Idle.
            return self._record_homing_result(result, label, full_home=axis is None)
        return self._record_fluidnc_command(result, label)

    def home_xy_fluidnc(self) -> ComponentState:
        return self.home_fluidnc()

    def jog_fluidnc(self, axis: str, distance: float, feed: float) -> ComponentState:
        if not self._manual_control_allowed("jog"):
            return self.runtime_store.load_component_state("fluidnc")
        result = self.transport_factory(self.plotter_settings).jog(axis, distance, feed)
        return self._record_fluidnc_command(result, f"Jog {axis} {distance:g}mm F{feed:g}")

    def pen_up_fluidnc(self) -> ComponentState:
        if not self._manual_control_allowed("pen up"):
            return self.runtime_store.load_component_state("fluidnc")
        config = self.runtime_store.load_plotter_config()
        if config.use_z_servo or self.plotter_settings.use_z_servo:
            z_up = config.z_up_mm if config.use_z_servo else self.plotter_settings.z_up_mm
            # Clamp to the servo's travel: a target outside 0..-25 trips the board's
            # soft limit into Alarm, or stalls the servo against its mechanical stop.
            z_up = min(0.0, max(Z_ABSOLUTE_FLOOR_MM, z_up))
            command = f"G0 Z{z_up:.3f}"
            result = self.transport_factory(self.plotter_settings).send_commands(["G21", "G90", "G54", command])
            return self._record_fluidnc_command(result, f"Z up servo {command}")
        result = self.transport_factory(self.plotter_settings).pen_up()
        return self._record_fluidnc_command(result, f"Pen up {self.plotter_settings.pen_up_command}")

    def go_to_work_zero_fluidnc(self) -> ComponentState:
        """Pen up, then rapid to work X0 Y0: shows where the chosen anchor point sits on the paper."""
        if not self._manual_control_allowed("go to work zero"):
            return self.runtime_store.load_component_state("fluidnc")
        lifted = self.pen_up_fluidnc()
        if lifted.status == ComponentStatus.ERROR:
            return lifted
        result = self.transport_factory(self.plotter_settings).send_commands(["G21", "G90", "G54", "G0 X0 Y0"])
        return self._record_fluidnc_command(result, "Go to work zero")

    def pen_down_fluidnc(self) -> ComponentState:
        if not self._manual_control_allowed("pen down"):
            return self.runtime_store.load_component_state("fluidnc")
        config = self.runtime_store.load_plotter_config()
        if config.use_z_servo or self.plotter_settings.use_z_servo:
            # Match the sheet G-code path (svg_gcode._pen_down_command): a fed G1, honouring
            # the configured depth and feed. This used to send a hardcoded "G0 Z-25.000",
            # which rapided the servo and ignored z_down_mm entirely.
            z_down = config.z_down_mm if config.use_z_servo else self.plotter_settings.z_down_mm
            z_down = min(0.0, max(Z_ABSOLUTE_FLOOR_MM, z_down))
            z_feed = config.z_feed_mm_min if config.use_z_servo else self.plotter_settings.z_feed_mm_min
            command = f"G1 Z{z_down:.3f} F{z_feed:.2f}"
            result = self.transport_factory(self.plotter_settings).send_commands(["G21", "G90", "G54", command])
            return self._record_fluidnc_command(result, f"Z down servo {command}")
        result = self.transport_factory(self.plotter_settings).pen_down()
        return self._record_fluidnc_command(result, f"Pen down {self.plotter_settings.pen_down_command}")

    def goto_z_fluidnc(self, z_mm: float) -> ComponentState:
        """Move Z to an absolute target, for the Z positions card's GO TO buttons.

        A fed G1 like every other Z move here, never a rapid: rapiding a servo into a stop
        is what killed one in August. Clamped to the axis for the same reason the other
        handlers clamp -- a target past the travel is refused by the board as an Alarm, and
        an Alarm mid-tuning costs a re-home.
        """
        if not self._manual_control_allowed("go to Z"):
            return self.runtime_store.load_component_state("fluidnc")
        config = self.runtime_store.load_plotter_config()
        z_feed = config.z_feed_mm_min if config.use_z_servo else self.plotter_settings.z_feed_mm_min
        target = min(0.0, max(Z_ABSOLUTE_FLOOR_MM, float(z_mm)))
        command = f"G1 Z{target:.3f} F{z_feed:.2f}"
        result = self.transport_factory(self.plotter_settings).send_commands(["G21", "G90", "G54", command])
        return self._record_fluidnc_command(result, f"Go to Z {command}")

    def pen_load_fluidnc(self) -> ComponentState:
        """Move Z to the pen-load position: the holder clamps the pen against a plate.

        A fed G1 like pen-down, not a rapid -- this parks ~1mm off the hard mechanical
        floor and a rapid overshoot there stalls the servo against the shelf. Servo-only:
        the Z tune card that owns the button is hidden when use_z_servo is off.
        """
        if not self._manual_control_allowed("pen load"):
            return self.runtime_store.load_component_state("fluidnc")
        config = self.runtime_store.load_plotter_config()
        if not (config.use_z_servo or self.plotter_settings.use_z_servo):
            return self.runtime_store.load_component_state("fluidnc")
        z_load = min(0.0, max(Z_ABSOLUTE_FLOOR_MM, config.z_fix_mm))
        z_feed = config.z_feed_mm_min if config.use_z_servo else self.plotter_settings.z_feed_mm_min
        command = f"G1 Z{z_load:.3f} F{z_feed:.2f}"
        result = self.transport_factory(self.plotter_settings).send_commands(["G21", "G90", "G54", command])
        return self._record_fluidnc_command(result, f"Z load servo {command}")

    def unlock_fluidnc_alarm(self) -> ComponentState:
        if not self._manual_control_allowed("unlock alarm"):
            return self.runtime_store.load_component_state("fluidnc")
        result = self.transport_factory(self.plotter_settings).unlock_alarm()
        return self._record_fluidnc_command(result, "Unlock alarm")

    def emergency_stop_fluidnc(self) -> ComponentState:
        result = self.transport_factory(self.plotter_settings).feed_hold()
        self.runtime_store.save_plotter_readiness(
            PlotterReadinessState(
                message="Emergency stop sent; readiness cleared"
                if result.ok
                else "Emergency stop NOT sent: plotter unreachable"
            )
        )
        control = self.runtime_store.load_print_control()
        control.print_enabled = False
        control.operator_paused = True
        self.runtime_store.save_print_control(control)
        PlotterStore(self.plotter_settings.db_path).save_control_state(control)
        level = "warning" if result.ok else "error"
        append_log("plotter", f"Emergency stop/feed hold: {result.message}", level=level, settings=self.settings)
        self.runtime_store.set_component(
            "print", ComponentStatus.STOPPED, message="Emergency stop sent; print disabled"
        )
        return self.runtime_store.set_component(
            "fluidnc",
            ComponentStatus.WARNING if result.ok else ComponentStatus.ERROR,
            message="Emergency stop/feed hold sent" if result.ok else result.message,
            last_error="" if result.ok else result.message,
            heartbeat=result.ok,
        )

    def resume_fluidnc(self) -> ComponentState:
        probe = self.probe_fluidnc()
        if not probe.controller.is_hold:
            return self.runtime_store.set_component(
                "fluidnc",
                ComponentStatus.WARNING,
                message=f"Resume skipped: FluidNC state is {probe.controller.state.value}",
            )
        result = self.transport_factory(self.plotter_settings).cycle_start()
        return self._record_fluidnc_command(result, "Resume/cycle start")

    def read_controller_settings(self) -> dict[str, float] | None:
        """XY acceleration and max travel as the board is running them, or None if unreadable."""
        result = self.transport_factory(self.plotter_settings).send_commands(list(CONTROLLER_SETTING_KEYS.values()))
        found = parse_setting_lines(result.response_lines)
        values = {name: found.get(key.lstrip("$")) for name, key in CONTROLLER_SETTING_KEYS.items()}
        if any(value is None for value in values.values()):
            return None
        live_board = self._live_board_identity()
        if live_board is not None and ("TinyBee" not in live_board or "XXYYZ" not in live_board):
            # A panicked board runs FluidNC's built-in default (1000 x 1000 travel, no pins):
            # adopting that as the canvas would pass drawings the machine cannot reach.
            return None
        read = {name: value for name, value in values.items() if value is not None}
        # The canvas is whatever the board says its travel is; every later check reads this.
        self.plotter_settings = replace(
            self.plotter_settings, machine_x_travel_mm=read["x_travel"], machine_y_travel_mm=read["y_travel"]
        )
        return read

    def write_controller_settings(self, values: dict[str, float]) -> tuple[bool, str]:
        """Change the board's XY acceleration / max travel and save its config file.

        Order matters: back up the running config first (no backup, no write), then set,
        then `$CD=<$Config/Filename>` so the change survives a reboot, then read back.
        """
        if not self._manual_control_allowed("write controller settings"):
            return False, "Refused: the plotter is printing"
        unknown = set(values) - set(CONTROLLER_SETTING_KEYS)
        if unknown or any(value <= 0 for value in values.values()):
            return False, f"Refused: invalid settings {values}"
        # The board's travel becomes the canvas every check trusts, so a typo (3000 for 300)
        # would pass drawings past the frame. The physical bed is unknown to software; the
        # last travel the board reported is the best bound, and growing it needs small steps.
        for name, current in (
            ("x_travel", self.plotter_settings.machine_x_travel_mm),
            ("y_travel", self.plotter_settings.machine_y_travel_mm),
        ):
            if name in values and values[name] > current * MAX_TRAVEL_GROWTH:
                return False, (
                    f"Refused: {name} {values[name]:g} mm is more than {MAX_TRAVEL_GROWTH - 1:.0%} over the board's "
                    f"{current:g} mm. Measure the rail; raise it in steps if the machine really is larger."
                )
        transport = self.transport_factory(self.plotter_settings)
        dump = transport.send_command("$CD", wait_for_ok=True)
        if not any(line.strip().startswith("board:") for line in dump.response_lines):
            return False, "Refused: could not read the running config to back it up"
        folder = self.plotter_settings.spool_root.parent / "logs" / "fluidnc_backup"
        folder.mkdir(parents=True, exist_ok=True)
        backup = folder / f"running_{datetime.now(tz=UTC).strftime('%Y%m%dT%H%M%SZ')}.yaml"
        backup.write_text("\n".join(dump.response_lines) + "\n", encoding="utf-8")
        filename_reply = transport.send_commands(["$Config/Filename"])
        match = re.search(r"Config/Filename=(\S+)", "\n".join(filename_reply.response_lines))
        if match is None:
            return False, f"Refused: board did not report its config file name (backup {backup.name})"
        set_result = transport.send_commands(
            [f"{CONTROLLER_SETTING_KEYS[name]}={value:g}" for name, value in values.items()]
        )
        if not set_result.ok or any(is_failure_response(line) for line in set_result.response_lines):
            return False, f"Board refused the change: {set_result.message} (backup {backup.name})"
        transport.send_command(f"$CD={match[1]}", wait_for_ok=True)
        readback = self.read_controller_settings()
        wrong = {
            name: (value, (readback or {}).get(name))
            for name, value in values.items()
            if readback is None or abs(readback[name] - value) > 0.01
        }
        message = (
            f"Saved to {match[1]} (backup {backup.name})"
            if not wrong
            else f"Read back differs: {wrong} (backup {backup.name})"
        )
        append_log("plotter", f"Controller settings {values}: {message}", settings=self.settings)
        return not wrong, message

    def restart_fluidnc_board(self) -> ComponentState:
        """Manual RESTART BOARD button: $Bye reboot to clear the post-panic fallback config."""
        if not self._manual_control_allowed("restart board"):
            return self.runtime_store.load_component_state("fluidnc")
        return self._record_fluidnc_command(self._restart_board_and_verify(), "Restart board ($Bye)")

    def recover_fallback_config(self) -> bool:
        """Automatic recovery from FluidNC's post-panic fallback config.

        Called from run_system_check when the live $CD identity shows the built-in
        default. Unlike the manual path this must not touch print control: pausing
        the print pipeline would turn an unattended self-heal into a silent stop.
        """
        append_log(
            "plotter",
            "Fallback config detected; restarting FluidNC with $Bye",
            level="warning",
            settings=self.settings,
        )
        result = self._restart_board_and_verify()
        append_log(
            "plotter",
            f"Controller restart: {result.message}",
            level="info" if result.ok else "error",
            settings=self.settings,
        )
        return result.ok

    def _restart_board_and_verify(self) -> FluidNCCommandResult:
        result = self.transport_factory(self.plotter_settings).restart_board()
        if not result.ok:
            return result
        # The reboot dropped the position reference. G54 survives in flash, so work
        # zero keeps its state; only homing is forced.
        readiness = self.runtime_store.load_plotter_readiness()
        self.runtime_store.save_plotter_readiness(
            PlotterReadinessState(
                work_zero_set=readiness.work_zero_set,
                homing_required=True,
                message="Controller restarted; home before printing",
            )
        )
        live_board = self._live_board_identity()
        if live_board is None or "TinyBee" not in live_board or "XXYYZ" not in live_board:
            return FluidNCCommandResult(
                ok=False,
                command=result.command,
                response_lines=result.response_lines,
                error=(
                    f"controller restarted but still reports config '{live_board or '<none>'}'; power-cycle the board"
                ),
            )
        return FluidNCCommandResult(
            ok=True,
            command=result.command,
            response_lines=[f"restarted; board {live_board}; homing required"],
        )

    def soft_reset_fluidnc(self) -> ComponentState:
        result = self.transport_factory(self.plotter_settings).soft_reset()
        self.runtime_store.save_plotter_readiness(PlotterReadinessState(message="Soft reset sent; readiness cleared"))
        control = self.runtime_store.load_print_control()
        control.print_enabled = False
        control.operator_paused = True
        self.runtime_store.save_print_control(control)
        PlotterStore(self.plotter_settings.db_path).save_control_state(control)
        return self._record_fluidnc_command(result, "Soft reset/abort")

    def _live_board_identity(self) -> str | None:
        """Board name the controller is actually running, or None if it cannot be asked."""
        try:
            return self.transport_factory(self.plotter_settings).read_board_identity()
        except Exception:  # noqa: BLE001
            return None

    def _record_fallback_config(self, live_board: str) -> str:
        """Count how often the controller has been found in its built-in fallback config.

        Returns a suffix for the check message, so a repeat is visible at the moment it
        matters. `error:152` -- the same signature -- appears on 19 separate days in
        logs/oracle_supervisor.log, which is the difference between "a one-off panic" and
        "this board keeps falling over"; without a counter that only shows up by grepping
        30k log lines. Never raises: a diagnostic must not break the check reporting it.
        """
        try:
            record = self.runtime_store.load_json("fluidnc_fallback_config", {})
            count = int(record.get("count", 0)) + 1
            now = datetime.now(tz=UTC).isoformat()
            self.runtime_store.save_json(
                "fluidnc_fallback_config",
                {
                    "count": count,
                    "live_board": live_board,
                    "first_seen": record.get("first_seen", now),
                    "last_seen": now,
                },
            )
        except Exception:  # noqa: BLE001
            return ""
        if count <= 1:
            return ""
        return f" (seen {count} times, first on {str(record.get('first_seen', ''))[:10]})"

    def _homing_completed_after_disconnect(self, *, timeout_seconds: float = 45.0) -> bool:
        """After a disconnect mid-$H, wait for the controller to prove the home finished."""
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            try:
                controller = self.probe_fluidnc(scan=False).controller
            except Exception:  # noqa: BLE001
                controller = None
            if controller is not None:
                if controller.is_idle:
                    return True
                if controller.is_alarm:
                    return False
            time.sleep(2.0)
        return False

    def _travel_block(self, gcode: str, *, what: str) -> ComponentState | None:
        problem = travel_problem(
            gcode,
            self._current_work_offset(),
            self.plotter_settings.machine_x_travel_mm,
            self.plotter_settings.machine_y_travel_mm,
        )
        if problem is None:
            return None
        append_log("plotter", f"{what} print blocked: {problem}", level="warning", settings=self.settings)
        return self.runtime_store.set_component("print", ComponentStatus.WARNING, message=problem)

    def _current_work_offset(self) -> tuple[float, float, float] | None:
        """G54 offset from the controller, or None if it cannot be read.

        FluidNC reports WCO only periodically, so a miss here is normal and must not fail
        the check -- callers treat None as "no offset information", not "no offset".
        """
        try:
            offset = self.probe_fluidnc().controller.work_offset
            if offset is not None:
                return offset
            # Right after a reboot the status line carries no WCO; $# always lists G54.
            reply = self.transport_factory(self.plotter_settings).send_commands(["$#"]).message
            return _g54_offset(reply)
        except Exception:  # noqa: BLE001
            return None

    def is_printing(self) -> bool:
        """True while a sheet is actively streaming to the controller."""
        return PlotterStore(self.plotter_settings.db_path).load_runtime_state().status == RuntimeStatus.PRINTING

    def _manual_control_allowed(self, action: str) -> bool:
        state = PlotterStore(self.plotter_settings.db_path).load_runtime_state()
        if state.status == RuntimeStatus.PRINTING:
            self.runtime_store.set_component(
                "fluidnc",
                ComponentStatus.WARNING,
                message=f"A print is running: {action} waits until it ends or is stopped",
            )
            return False
        control = self.runtime_store.load_print_control()
        if control.print_enabled:
            control.print_enabled = False
            control.operator_paused = True
            self.runtime_store.save_print_control(control)
            PlotterStore(self.plotter_settings.db_path).save_control_state(control)
            self.runtime_store.set_component(
                "print", ComponentStatus.STOPPED, message=f"Print paused before manual {action}"
            )
            append_log("plotter", f"Print paused before manual {action}", level="warning", settings=self.settings)
        return True

    def _record_fluidnc_command(self, result: FluidNCCommandResult, label: str) -> ComponentState:
        # Explain the code here rather than at each caller: every manual FluidNC action
        # funnels through this method, so one call covers jog, work zero, pen up/down,
        # home, unlock and resume instead of the two sites that used to be wired up.
        if not result.ok:
            result = _enrich_fluidnc_error(result)
        level = "info" if result.ok else "error"
        append_log("plotter", f"FluidNC {label}: {result.message}", level=level, settings=self.settings)
        if not result.ok:
            control = self.runtime_store.load_print_control()
            control.print_enabled = False
            control.operator_paused = True
            self.runtime_store.save_print_control(control)
            PlotterStore(self.plotter_settings.db_path).save_control_state(control)
            self.runtime_store.set_component(
                "print", ComponentStatus.STOPPED, message=f"Print disabled after FluidNC error: {result.message}"
            )
        return self.runtime_store.set_component(
            "fluidnc",
            ComponentStatus.RUNNING if result.ok else ComponentStatus.ERROR,
            message=f"{label}: {result.message}",
            last_error="" if result.ok else result.message,
            heartbeat=result.ok,
        )

    def _clear_homing_requirement(self) -> None:
        readiness = self.runtime_store.load_plotter_readiness()
        if not readiness.homing_required:
            return
        self.runtime_store.save_plotter_readiness(
            PlotterReadinessState(
                work_zero_set=readiness.work_zero_set,
                plotter_ready=readiness.work_zero_set,
                homing_required=False,
                message=(
                    "Homing complete; work zero preserved"
                    if readiness.work_zero_set
                    else "Homing complete; set work zero"
                ),
            )
        )

    def _clear_stale_print_error(self, label: str) -> None:
        """A failed stream leaves runtime status ERROR, and nothing else ever rewrote it: the
        state chip kept showing ERROR after a reboot and a clean home. An Idle controller
        after homing is the evidence that the error is over."""
        store = PlotterStore(self.plotter_settings.db_path)
        state = store.load_runtime_state()
        if state.status != RuntimeStatus.ERROR:
            return
        state.status = RuntimeStatus.OPERATOR_PAUSED
        state.message = f"{label} cleared the last error ({state.message})"
        store.save_runtime_state(state)

    def _record_homing_result(
        self, result: FluidNCCommandResult, label: str, *, full_home: bool = True
    ) -> ComponentState:
        if result.ok:
            append_log(
                "plotter", f"FluidNC {label}: {result.message}; verifying post-home state", settings=self.settings
            )
        else:
            append_log(
                "plotter",
                f"FluidNC {label}: {result.message}; connection closed during homing, probing controller",
                level="warning",
                settings=self.settings,
            )
        probe = self.probe_fluidnc_after_delay()
        if probe.online and probe.controller.state != FluidNCState.UNKNOWN:
            if probe.controller.is_idle:
                if full_home:
                    self._clear_homing_requirement()
                self._clear_stale_print_error(label)
                message = f"{label}: homing complete; FluidNC {probe.controller.state.value}"
                return self.runtime_store.set_component(
                    "fluidnc", ComponentStatus.RUNNING, message=message, heartbeat=True
                )
            self._disable_print_after_fluidnc_issue(f"{label} ended in FluidNC {probe.controller.state.value}")
            return self.runtime_store.set_component(
                "fluidnc",
                ComponentStatus.WARNING,
                message=f"{label}: FluidNC state is {probe.controller.state.value}",
                last_error=probe.last_error,
                heartbeat=True,
            )
        self._disable_print_after_fluidnc_issue(f"{label} post-home probe failed: {probe.message}")
        return self.runtime_store.set_component(
            "fluidnc",
            ComponentStatus.OFFLINE,
            message=f"{label}: connection lost after homing; {probe.message}",
            last_error=probe.last_error or probe.message,
        )

    def probe_fluidnc_after_delay(self) -> FluidNCProbeResult:
        for delay in (0.4, 1.0, 2.0):
            threading.Event().wait(delay)
            probe = self.probe_fluidnc()
            if probe.online and probe.controller.state != FluidNCState.UNKNOWN:
                return probe
        return probe

    def _disable_print_after_fluidnc_issue(self, message: str) -> None:
        control = self.runtime_store.load_print_control()
        control.print_enabled = False
        control.operator_paused = True
        self.runtime_store.save_print_control(control)
        PlotterStore(self.plotter_settings.db_path).save_control_state(control)
        self.runtime_store.set_component("print", ComponentStatus.STOPPED, message=message)

    def _apply_saved_fluidnc_endpoint(self, settings: PlotterSettings) -> PlotterSettings:
        endpoint = self.runtime_store.load_json("fluidnc_endpoint")
        host = str(endpoint.get("host", "") or "")
        if not host:
            return settings
        port = int(endpoint.get("port", settings.fluidnc_telnet_port) or settings.fluidnc_telnet_port)
        http_url = str(endpoint.get("http_url", f"http://{host}") or f"http://{host}")
        return replace(
            settings,
            fluidnc_http_url=http_url,
            fluidnc_telnet_host=host,
            fluidnc_telnet_port=port,
            fluidnc_host=host,
            fluidnc_port=port,
        )

    def _save_fluidnc_endpoint(self, probe: FluidNCProbeResult) -> None:
        self.runtime_store.save_json(
            "fluidnc_endpoint",
            {
                "host": probe.telnet_host,
                "port": probe.telnet_port,
                "http_url": probe.http_url or f"http://{probe.telnet_host}",
                "updated_at": datetime.now(tz=UTC).isoformat(),
            },
        )
        self.plotter_settings = settings_for_fluidnc_host(self.plotter_settings, probe.telnet_host)
