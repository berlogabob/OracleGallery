from __future__ import annotations

import json
import re
import threading
import time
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
from plotter_core.fluidnc.transport import (
    FluidNCTransport,
    PrintStopRequested,
    _should_send_line,
    discover_fluidnc,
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
    gcode: str, work_offset: tuple[float, float, float] | None, x_travel: float, y_travel: float
) -> str | None:
    """Why this absolute G-code would leave the machine's travel from this work zero, or None.

    The soft limit only fires mid-run, as an Alarm; checking the moves up front turns that
    into a refusal the operator can act on (move work zero, pick another anchor, shrink).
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
            problems.append(
                f"{axis} would run {min(values):.1f}..{max(values):.1f} from work zero {axis}{offset:.1f}, "
                f"but the machine only has {-offset:.1f}..{travel - offset:.1f}"
            )
    if not problems:
        return None
    return "Drawing leaves the machine: " + "; ".join(problems) + ". Move work zero or pick another anchor."


# Process-wide: STOP PRINT from any tab must reach the stream another tab started.
_STOP_PRINT = threading.Event()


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
    z_up = gui_settings.z_up_mm
    header = ["G21", "G90", f"G0 Z{z_up:.3f}"]
    if "X" in last and "Y" in last:
        header.append(f"G0 X{last['X']:.3f} Y{last['Y']:.3f}")
    if last.get("Z", z_up) < z_up - 1e-3:
        header.append(f"G1 Z{last['Z']:.3f} F{gui_settings.z_feed_mm_min:.2f}")
    if "F" in last:
        header.append(f"G1 F{last['F']:.2f}")
    return f"; resume from sendable line {sent}\n" + "\n".join(header + commands[sent:]) + "\n"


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
            return f"Resolve system checks before {action}"
        return f"Resolve system check before {action}: {first_critical.name}: {first_critical.message}"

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
            message = f"Set work zero before {action}"
            append_log("plotter", f"{what} print blocked: {message}", level="warning", settings=self.settings)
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

    def print_uploaded_svg(self, gui_settings: GuiSettings, *, svg_bytes: bytes, original_name: str) -> ComponentState:
        blocked = self._print_preflight(gui_settings, action="PRINT SVG", what="Uploaded SVG")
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

        if (blocked := self._travel_block(job.gcode, what="Uploaded SVG")) is not None:
            return blocked
        return self._stream_gcode(job.gcode, sheet_id=job.sheet_id, label=job.label, gui_settings=gui_settings)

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
        kind: str = "Uploaded SVG",
        should_stop: Callable[[], bool] | None = None,
        done_before: int = 0,
        whole_total: int | None = None,
    ) -> ComponentState:
        """Send one G-code document, reporting progress, ETA and the outcome.

        Shared by the uploaded-SVG print and the calibration sheets: the probe, the runtime
        state a screen reads, the planner-simulated time left and the plot_jobs row are the
        same work whatever produced the lines. `kind` is only the noun in the messages.
        """
        plotter_store = PlotterStore(self.plotter_settings.db_path)
        # A caller with its own stop (the frame trace) is not a job anyone resumes.
        resumable = should_stop is None
        _STOP_PRINT.clear()
        if should_stop is None:
            should_stop = _STOP_PRINT.is_set
        acked = {"lines": 0}
        sent_indices = sendable_line_indices(gcode)
        total_lines = len(sent_indices)
        # Simulated once before the first line goes out (~0.2s for 45k lines) so
        # record_progress only has to look up an index, not re-run the planner per line.
        try:
            stream_times = line_times(gcode, limits_for(gui_settings))
        except Exception:  # noqa: BLE001 -- eta is a nicety; a bad line must not block the print
            stream_times = []
        started_at = datetime.now(tz=UTC).isoformat()

        def record_progress(sent: int, total: int) -> None:
            acked["lines"] = sent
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
        try:
            gcode_path = self.transport_factory(self.plotter_settings).send(
                gcode=gcode,
                sheet_id=sheet_id,
                dry_run=False,
                progress_callback=record_progress,
                should_stop=should_stop,
            )
        except PrintStopRequested:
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
            return self.runtime_store.set_component(
                "print", ComponentStatus.ERROR, message=message, last_error=str(exc)
            )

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

    def resume_paused_print(self, gui_settings: GuiSettings) -> ComponentState:
        """Stream the rest of the paused print: back to where it stopped, pen as it was."""
        point = self.paused_print()
        if point is None:
            return self.runtime_store.set_component("print", ComponentStatus.WARNING, message="No paused print")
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
        return self._stream_gcode(
            resume_gcode(gcode, sent, gui_settings),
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

    def set_work_zero(self) -> ComponentState:
        if not self._manual_control_allowed("set work zero"):
            return self.runtime_store.load_component_state("ready")
        config = self.runtime_store.load_plotter_config()
        command = self._work_zero_command(config)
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
            PlotterReadinessState(message="Emergency stop sent; readiness cleared")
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
            match = re.search(r"\[G54:(-?[\d.]+),(-?[\d.]+),(-?[\d.]+)\]", reply)
            return (float(match[1]), float(match[2]), float(match[3])) if match else None
        except Exception:  # noqa: BLE001
            return None

    def is_printing(self) -> bool:
        """True while a sheet is actively streaming to the controller."""
        return PlotterStore(self.plotter_settings.db_path).load_runtime_state().status == RuntimeStatus.PRINTING

    def _manual_control_allowed(self, action: str) -> bool:
        state = PlotterStore(self.plotter_settings.db_path).load_runtime_state()
        if state.status == RuntimeStatus.PRINTING:
            self.runtime_store.set_component(
                "fluidnc", ComponentStatus.WARNING, message=f"{action} blocked while plotter is printing"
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
