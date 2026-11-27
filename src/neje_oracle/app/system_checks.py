from __future__ import annotations

import contextlib
import json
import tempfile
from collections.abc import Callable
from pathlib import Path

from nejedraw_common.config import (
    FirebaseSettings,
    OracleSupervisorSettings,
    PlotterSettings,
    UploaderSettings,
    ensure_dir,
)
from nejedraw_common.gui_settings import GuiSettings
from nejedraw_common.models import FluidNCCommandResult, SystemCheck, SystemCheckLevel, SystemCheckResult, SystemMode
from nejedraw_common.modes import mode_policy
from nejedraw_common.symbols import default_idle_root, list_base_symbols
from plotter_core.fluidnc.transport import FluidNCTransport

# The same two `$key` reads scripts/z_servo_tune.py uses to print the servo endpoints on
# screen (read_pulse() there). min_pulse_us is the bottom (Z-25), max_pulse_us the top (Z0) --
# see shared/z_positions.py for why the pair is inverted on this machine.
_Z_SERVO_MIN_PULSE_KEY = "$/axes/Z/motor0/rc_servo/min_pulse_us"
_Z_SERVO_MAX_PULSE_KEY = "$/axes/Z/motor0/rc_servo/max_pulse_us"


class SystemCheckService:
    def __init__(
        self,
        *,
        supervisor_settings: OracleSupervisorSettings | None = None,
        plotter_settings: PlotterSettings | None = None,
        uploader_settings: UploaderSettings | None = None,
        firebase_settings: FirebaseSettings | None = None,
        fluidnc_checker: Callable[[float], tuple[bool, str]] | None = None,
        work_offset_provider: Callable[[], tuple[float, float, float] | None] | None = None,
        board_identity_provider: Callable[[], str | None] | None = None,
        # Called with the live board string each time the controller is found running its
        # built-in fallback config. Optional so the existing constructors keep working;
        # the supervisor wires it to the runtime store to count recurrences.
        on_fallback_config: Callable[[str], str] | None = None,
        # Test seam for the live rc_servo pulse read, mirroring fluidnc_checker: when this
        # is None (the production default) the check builds its own FluidNCTransport and
        # reads the board directly, same as _check_fluidnc's default path below. Returns
        # (min_pulse_us, max_pulse_us) or None when the board cannot be asked.
        z_servo_pulse_provider: Callable[[], tuple[int, int] | None] | None = None,
    ) -> None:
        self.supervisor_settings = supervisor_settings or OracleSupervisorSettings()
        self.plotter_settings = plotter_settings or PlotterSettings()
        self.uploader_settings = uploader_settings or UploaderSettings()
        self.firebase_settings = firebase_settings or FirebaseSettings()
        self.fluidnc_checker = fluidnc_checker
        self.work_offset_provider = work_offset_provider
        self.board_identity_provider = board_identity_provider
        self.on_fallback_config = on_fallback_config
        self.z_servo_pulse_provider = z_servo_pulse_provider

    def run(self, *, mode: SystemMode, gui_settings: GuiSettings) -> SystemCheckResult:
        # FluidNC first, though it is reported in its old place: the hardware check asks the
        # board for its servo endpoints, and there is no point spending a connect timeout on
        # that when the probe has just found the board unreachable. This check runs before
        # every print, so the wait is the operator's.
        fluidnc = self._check_fluidnc(mode)
        board_online = fluidnc.level is not SystemCheckLevel.CRITICAL and "offline" not in fluidnc.message.lower()
        checks = [
            self._check_runtime_folder(),
            self._check_symbols(),
            self._check_idle_bank(),
            self._check_uploader_folder(),
            self._check_firebase(mode),
            self._check_tinybee_hardware(mode, gui_settings, board_online=board_online),
            fluidnc,
            self._check_spool_write(),
            self._check_gcode_generation(gui_settings),
        ]
        status = _aggregate_status(checks)
        return SystemCheckResult(status=status, checks=checks)

    def _check_runtime_folder(self) -> SystemCheck:
        runtime_root = self.supervisor_settings.runtime_db_path.parent
        try:
            ensure_dir(runtime_root)
            _assert_writable(runtime_root)
        except Exception as exc:  # noqa: BLE001
            return SystemCheck("runtime folder", SystemCheckLevel.CRITICAL, f"Runtime folder is not writable: {exc}")
        return SystemCheck("runtime folder", SystemCheckLevel.OK, f"Runtime folder writable: {runtime_root}")

    def _check_symbols(self) -> SystemCheck:
        symbols = list_base_symbols()
        if not symbols:
            return SystemCheck("base symbols", SystemCheckLevel.CRITICAL, "No base SVG symbols found")
        return SystemCheck("base symbols", SystemCheckLevel.OK, f"{len(symbols)} base symbol(s) available")

    def _check_idle_bank(self) -> SystemCheck:
        idle_root = default_idle_root()
        idle_count = len(list(idle_root.glob("*.svg"))) if idle_root.exists() else 0
        if idle_count <= 0:
            return SystemCheck(
                "local filler fallback",
                SystemCheckLevel.WARNING,
                "No legacy local filler SVGs found; production uses queue jobs",
            )
        return SystemCheck(
            "local filler fallback",
            SystemCheckLevel.OK,
            f"{idle_count} legacy local filler SVG(s) available as fallback",
        )

    def _check_uploader_folder(self) -> SystemCheck:
        root = self.uploader_settings.session_root
        if not root.exists():
            return SystemCheck(
                "uploader folder", SystemCheckLevel.WARNING, f"Uploader watched folder does not exist yet: {root}"
            )
        if not root.is_dir():
            return SystemCheck("uploader folder", SystemCheckLevel.CRITICAL, f"Uploader path is not a folder: {root}")
        return SystemCheck("uploader folder", SystemCheckLevel.OK, f"Uploader watches {root}")

    def _check_firebase(self, mode: SystemMode) -> SystemCheck:
        if self.firebase_settings.enabled:
            return SystemCheck(
                "firebase config", SystemCheckLevel.OK, f"Firebase configured: {self.firebase_settings.project_id}"
            )
        level = SystemCheckLevel.CRITICAL if mode_policy(mode).firebase_required else SystemCheckLevel.WARNING
        return SystemCheck("firebase config", level, "Firebase credentials/project/bucket are not fully configured")

    def _check_tinybee_hardware(
        self, mode: SystemMode, gui_settings: GuiSettings, *, board_online: bool = False
    ) -> SystemCheck:
        """The board's configured travel and servo endpoints against what the GUI believes.

        `board_online` is opt-in, not opt-out: asking the controller for its live endpoints
        is an enhancement over the cached snapshot, and defaulting it on would make every
        direct caller pay a connect timeout to learn nothing. run() passes it once the
        probe has said the board is there.
        """
        config_path = self.plotter_settings.tinybee_config_path
        if not config_path.exists():
            level = SystemCheckLevel.CRITICAL if mode_policy(mode).real_output_required else SystemCheckLevel.WARNING
            return SystemCheck("tinybee hardware", level, f"TinyBee config JSON not found: {config_path}")
        try:
            payload = json.loads(config_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            return SystemCheck(
                "tinybee hardware", SystemCheckLevel.CRITICAL, f"TinyBee config JSON is unreadable: {exc}"
            )

        values = _flatten_tinybee_settings(payload)
        problems: list[str] = []
        warnings: list[str] = []

        board = str(values.get("/board", ""))
        if "TinyBee" not in board or "XXYYZ" not in board:
            problems.append(f"unexpected board {board or '<missing>'}; expected MKS TinyBee XXYYZ")

        # Everything above describes the checked-in JSON snapshot -- what the board *should*
        # be. Ask the controller what it is actually running. After a FluidNC panic it boots
        # a built-in fallback config with no motor pins and no limits, while every value in
        # the snapshot still looks perfect. Without this the check reports green on a machine
        # that cannot home.
        live_board = self.board_identity_provider() if self.board_identity_provider is not None else None
        fallback_config = False
        if live_board is not None:
            if "TinyBee" not in live_board or "XXYYZ" not in live_board:
                fallback_config = True
                # Count recurrences. error:152 -- the same fallback signature -- appears on
                # 19 separate days in logs/oracle_supervisor.log, so this is not the
                # one-off the single diagnosed panic suggests. A trend is worth seeing.
                history = self.on_fallback_config(live_board) if self.on_fallback_config is not None else ""
                problems.append(
                    f"controller is running config '{live_board or '<none>'}', not {board or 'the expected board'}; "
                    "FluidNC has most likely panicked into its built-in default -- an automatic $Bye restart is "
                    "attempted; if this message persists, power-cycle the board and confirm $CD reports the real "
                    f"board before printing{history}"
                )
            elif board and live_board != board:
                warnings.append(f"controller board '{live_board}' differs from {config_path.name} '{board}'")
        if values.get("Telnet/Enable") != "1":
            problems.append("Telnet/Enable must be 1")
        telnet_port = _float_value(values.get("Telnet/Port"), 0)
        if int(telnet_port) != self.plotter_settings.fluidnc_telnet_port:
            problems.append(
                f"Telnet port {int(telnet_port)} does not match sender port {self.plotter_settings.fluidnc_telnet_port}"
            )

        x_travel = _float_value(values.get("/axes/X/max_travel_mm"), 0)
        y_travel = _float_value(values.get("/axes/Y/max_travel_mm"), 0)
        z_travel = _float_value(values.get("/axes/Z/max_travel_mm"), 0)
        # Work zero consumes travel: a sheet starting at G54 (5, 5) has 5mm less room on
        # each axis. Comparing sheet size against raw travel passed a setup that would
        # have driven past the Y limit switch mid-sheet.
        offset_x, offset_y = 0.0, 0.0
        if self.work_offset_provider is not None:
            work_offset = self.work_offset_provider()
            if work_offset is not None:
                offset_x, offset_y = max(0.0, work_offset[0]), max(0.0, work_offset[1])
        usable_x = x_travel - offset_x
        usable_y = y_travel - offset_y
        offset_note_x = f" from work zero X{offset_x:.1f}" if offset_x else ""
        offset_note_y = f" from work zero Y{offset_y:.1f}" if offset_y else ""
        # Sheet-from-work-zero only makes sense when work zero is the drawing's top-left; for
        # other anchors the print path checks the real moves against travel (travel_problem).
        top_left = gui_settings.work_zero_anchor == "top_left"
        if top_left and usable_x < gui_settings.sheet_width_mm:
            problems.append(
                f"sheet width {gui_settings.sheet_width_mm:.1f}mm exceeds "
                f"{usable_x:.1f}mm of usable X travel{offset_note_x}"
            )
        if top_left and usable_y < gui_settings.sheet_height_mm:
            problems.append(
                f"sheet height {gui_settings.sheet_height_mm:.1f}mm exceeds "
                f"{usable_y:.1f}mm of usable Y travel{offset_note_y}"
            )
        if abs(z_travel - 25.0) > 0.5:
            warnings.append(f"Z travel is {z_travel:.1f}mm; expected 25mm servo travel")

        # The plot-time estimator (plotter_core/gcode/estimate.py, limits_for()) uses the GUI's
        # xy_acceleration_mm_s2 as a stand-in for the controller's own acceleration -- G-code
        # never changes the board's setting, so a stale GUI value just makes every estimate
        # wrong, silently. Only warn when the controller actually reports a value; a raw JSON
        # snapshot without live acceleration keys must not warn on nothing.
        x_accel_raw = values.get("/axes/X/acceleration_mm_per_sec2")
        y_accel_raw = values.get("/axes/Y/acceleration_mm_per_sec2")
        x_accel = _float_value(x_accel_raw, 0.0) if x_accel_raw not in (None, "") else None
        y_accel = _float_value(y_accel_raw, 0.0) if y_accel_raw not in (None, "") else None
        gui_accel = gui_settings.xy_acceleration_mm_s2
        for axis_name, controller_accel in (("X", x_accel), ("Y", y_accel)):
            if controller_accel is None or controller_accel <= 0:
                continue
            if abs(controller_accel - gui_accel) > 0.1 * controller_accel:
                warnings.append(
                    f"Controller {axis_name} acceleration {controller_accel:.0f} mm/s^2 but GUI setting "
                    f"{gui_accel:.0f} -- time estimates will be wrong; set Acceleration to {controller_accel:.0f}"
                )

        for axis in ("X", "Y", "Z"):
            if values.get(f"/axes/{axis}/homing/allow_single_axis") != "1":
                problems.append(f"{axis} single-axis homing is disabled")
        if values.get("/axes/Z/motor0/rc_servo/pwm_hz") in {None, ""}:
            problems.append("Z rc_servo config is missing")

        # shared/z_positions.py derives every millimetre Z target from the GUI's own copy
        # of these two pulse endpoints (gui_settings.z_pulse_top_us/z_pulse_bottom_us) --
        # G-code never reads this JSON, so a re-tune (scripts/z_servo_tune.py) or a horn
        # remount can drift the board away from that copy with nothing else noticing.
        # Live beats cached: the snapshot is only ever as fresh as the last re-export.
        live_pulses = (
            self.z_servo_pulse_provider()
            if self.z_servo_pulse_provider is not None
            else (self._read_live_servo_pulses() if board_online else None)
        )
        cached_min_raw = values.get("/axes/Z/motor0/rc_servo/min_pulse_us")
        cached_max_raw = values.get("/axes/Z/motor0/rc_servo/max_pulse_us")
        cached_pulses: tuple[int, int] | None = None
        if cached_min_raw not in (None, "") and cached_max_raw not in (None, ""):
            cached_pulses = (int(_float_value(cached_min_raw, 0)), int(_float_value(cached_max_raw, 0)))

        board_pulses = live_pulses if live_pulses is not None else cached_pulses
        pulse_source = "live" if live_pulses is not None else ("cached" if cached_pulses is not None else None)
        board_min_us, board_max_us = board_pulses if board_pulses is not None else (None, None)

        if live_pulses is not None and cached_pulses is not None and live_pulses != cached_pulses:
            warnings.append(
                f"cached {config_path.name} rc_servo range (min={cached_pulses[0]}us max={cached_pulses[1]}us) is "
                f"stale -- live controller reports min={live_pulses[0]}us max={live_pulses[1]}us; re-export the snapshot"
            )
        if (
            board_min_us is not None
            and board_max_us is not None
            and (board_max_us != gui_settings.z_pulse_top_us or board_min_us != gui_settings.z_pulse_bottom_us)
        ):
            warnings.append(
                f"Z servo pulse range drifted ({pulse_source}): controller top(Z0)={board_max_us}us "
                f"bottom(Z-25)={board_min_us}us but GUI has top={gui_settings.z_pulse_top_us}us "
                f"bottom={gui_settings.z_pulse_bottom_us}us -- every derived Z position is off by the difference"
            )

        detail = {
            "config_path": str(config_path),
            "board": board,
            "telnet_port": int(telnet_port),
            "x_travel_mm": x_travel,
            "y_travel_mm": y_travel,
            "z_travel_mm": z_travel,
            "x_acceleration_mm_s2": x_accel,
            "y_acceleration_mm_s2": y_accel,
            "gui_xy_acceleration_mm_s2": gui_accel,
            "z_pulse_source": pulse_source,
            "z_pulse_top_us_controller": board_max_us,
            "z_pulse_bottom_us_controller": board_min_us,
            "gui_z_pulse_top_us": gui_settings.z_pulse_top_us,
            "gui_z_pulse_bottom_us": gui_settings.z_pulse_bottom_us,
            "problems": problems,
            "warnings": warnings,
            # Lets the supervisor trigger the automatic $Bye restart without
            # string-matching the message.
            "fallback_config": fallback_config,
        }
        if problems:
            return SystemCheck("tinybee hardware", SystemCheckLevel.CRITICAL, "; ".join(problems), detail=detail)
        if warnings:
            return SystemCheck("tinybee hardware", SystemCheckLevel.WARNING, "; ".join(warnings), detail=detail)
        return SystemCheck(
            "tinybee hardware",
            SystemCheckLevel.OK,
            f"{board}; travel X{x_travel:.0f} Y{y_travel:.0f} Z{z_travel:.0f}; single-axis homing enabled",
            detail=detail,
        )

    def _read_live_servo_pulses(self) -> tuple[int, int] | None:
        """Ask the controller directly for its rc_servo endpoints.

        Same two `$key` reads scripts/z_servo_tune.py's read_pulse() uses to print the
        endpoints on screen. Any transport failure (board off, wrong host, timeout) returns
        None so the caller falls back to the cached JSON snapshot instead of warning on a
        guess -- mirrors _check_fluidnc's default probe path below.
        """
        # Both keys down ONE connection. Every probe costs the ESP32 a fresh socket, and
        # polling it faster than about once a second exhausts its pool -- which reads as a
        # board that has gone offline while it is perfectly healthy (transport.probe's own
        # docstring). A check that runs before every print must not spend two sockets here.
        result = FluidNCTransport(self.plotter_settings).send_commands([_Z_SERVO_MIN_PULSE_KEY, _Z_SERVO_MAX_PULSE_KEY])
        pulses = _parse_pulse_responses(result, (_Z_SERVO_MIN_PULSE_KEY, _Z_SERVO_MAX_PULSE_KEY))
        min_us, max_us = pulses
        if min_us is None or max_us is None:
            return None
        return min_us, max_us

    def _check_fluidnc(self, mode: SystemMode) -> SystemCheck:
        if self.fluidnc_checker is not None:
            online, message = self.fluidnc_checker(1.5)
            detail = {}
        else:
            probe = FluidNCTransport(self.plotter_settings).probe(
                timeout_seconds=self.plotter_settings.fluidnc_connect_timeout_seconds
            )
            online = probe.online and probe.controller.is_idle
            message = probe.message
            detail = probe.to_dict()
            if probe.online and not probe.controller.is_idle:
                message = f"{probe.message}; controller must be Idle for real print"
        if online:
            return SystemCheck("fluidnc", SystemCheckLevel.OK, message, detail=detail)
        level = SystemCheckLevel.CRITICAL if mode_policy(mode).real_output_required else SystemCheckLevel.WARNING
        return SystemCheck("fluidnc", level, message, detail=detail)

    def _check_spool_write(self) -> SystemCheck:
        try:
            ensure_dir(self.plotter_settings.spool_root)
            _assert_writable(self.plotter_settings.spool_root)
        except Exception as exc:  # noqa: BLE001
            return SystemCheck("spool folder", SystemCheckLevel.CRITICAL, f"Spool folder is not writable: {exc}")
        return SystemCheck(
            "spool folder", SystemCheckLevel.OK, f"Spool folder writable: {self.plotter_settings.spool_root}"
        )

    def _check_gcode_generation(self, gui_settings: GuiSettings) -> SystemCheck:
        try:
            from oracle.plotter.dry_run import generate_dry_run_sheet  # noqa: PLC0415

            output = generate_dry_run_sheet(gui_settings)
        except Exception as exc:  # noqa: BLE001
            return SystemCheck("g-code generation", SystemCheckLevel.CRITICAL, f"G-code generation failed: {exc}")
        return SystemCheck("g-code generation", SystemCheckLevel.OK, f"Generated {Path(output['gcode']).name}")


def _assert_writable(path: Path) -> None:
    with tempfile.NamedTemporaryFile(prefix=".neje_check_", dir=path, delete=True) as handle:
        handle.write(b"ok")


def _flatten_tinybee_settings(payload: dict[str, object]) -> dict[str, str]:
    values: dict[str, str] = {}
    for section_value in payload.values():
        if not isinstance(section_value, dict):
            continue
        for items in section_value.values():
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                key = item.get("id")
                if key is None:
                    continue
                values[str(key)] = str(item.get("value", ""))
    return values


def _parse_pulse_responses(result: FluidNCCommandResult, keys: tuple[str, ...]) -> tuple[int | None, ...]:
    """Pull each key's microsecond value out of the `key=value` lines of one batched read.

    Matched by key rather than by position: the board echoes other lines in the same
    stream, and reading the wrong one would silently report the wrong endpoint -- which
    lands as every derived Z position being off.
    """
    found: dict[str, int] = {}
    if not result.ok:
        return tuple(None for _ in keys)
    for line in result.response_lines:
        if "=" not in line:
            continue
        name, _, value = line.partition("=")
        with contextlib.suppress(ValueError):
            found[name.strip().lstrip("$")] = int(float(value.strip()))
    return tuple(found.get(key.lstrip("$")) for key in keys)


def _float_value(value: str | None, default: float) -> float:
    if value is None:
        return default
    try:
        return float(value)
    except ValueError:
        return default


def _aggregate_status(checks: list[SystemCheck]) -> SystemCheckLevel:
    if any(check.level == SystemCheckLevel.CRITICAL for check in checks):
        return SystemCheckLevel.CRITICAL
    if any(check.level == SystemCheckLevel.WARNING for check in checks):
        return SystemCheckLevel.WARNING
    return SystemCheckLevel.OK
