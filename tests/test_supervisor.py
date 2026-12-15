from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from neje_oracle.app.supervisor import SupervisorService
from nejedraw_common.config import FirebaseSettings, OracleSupervisorSettings, PlotterSettings
from nejedraw_common.gui_settings import GuiSettings
from nejedraw_common.models import (
    ComponentStatus,
    FluidNCCommandResult,
    FluidNCControllerState,
    FluidNCProbeResult,
    FluidNCState,
    PlotterReadinessState,
    PlotterRuntimeConfig,
    PlotterRuntimeState,
    RuntimeStatus,
    SystemMode,
)
from nejedraw_common.store import OracleRuntimeStore, PlotterStore
from plotter_core.machine import live_pen_up


class EmptyRemote:
    def __init__(self) -> None:
        self.skipped_before = None

    def claim_next_plot_job(self, consumer_id: str, *, run_started_at=None):
        return None

    def skip_pending_before(self, cutoff, *, reason: str = "before_run_started_at") -> int:
        self.skipped_before = cutoff
        return 0


class DryTransport:
    def __init__(self, settings: PlotterSettings) -> None:
        self.settings = settings
        self.commands: list[str] = []

    def probe(self, *, timeout_seconds: float = 2.0):
        return FluidNCProbeResult(
            http_online=True,
            telnet_online=True,
            ok=True,
            message="fake fluidnc online",
            controller=FluidNCControllerState(state=FluidNCState.IDLE),
        )

    def feed_hold(self):
        return FluidNCCommandResult(ok=True, command="!", response_lines=["sent"])

    def unlock_alarm(self):
        self.commands.append("$X")
        return FluidNCCommandResult(ok=True, command="$X", response_lines=["ok"])

    def jog(self, axis: str, distance_mm: float, feed_mm_min: float):
        command = f"$J={axis}{distance_mm}"
        self.commands.append(command)
        return FluidNCCommandResult(ok=True, command=command)

    def pen_up(self):
        self.commands.append(self.settings.pen_up_command)
        return FluidNCCommandResult(ok=True, command=self.settings.pen_up_command, response_lines=["ok"])

    def pen_down(self):
        self.commands.append(self.settings.pen_down_command)
        return FluidNCCommandResult(ok=True, command=self.settings.pen_down_command, response_lines=["ok"])

    def send_command(self, command: str, *, wait_for_ok: bool = True, timeout_seconds=None):
        self.commands.append(command)
        return FluidNCCommandResult(ok=True, command=command, response_lines=["ok"])

    def home(self, axis: str | None = None):
        command = "$H" if axis is None else f"$H={axis.upper()}"
        self.commands.append(command)
        return FluidNCCommandResult(ok=True, command=command, response_lines=["ok"])

    def send_commands(self, commands: list[str], *, timeout_seconds=None):
        self.commands.extend(commands)
        return FluidNCCommandResult(ok=True, command=" ; ".join(commands), response_lines=["ok"] * len(commands))

    def send(self, *, gcode: str, sheet_id: str, dry_run=None, progress_callback=None, should_stop=None, rewrite=None):
        path = self.settings.spool_root / f"{sheet_id}.gcode"
        path.write_text(gcode, encoding="utf-8")
        self.rewrite = rewrite
        if progress_callback:
            total = len(gcode.splitlines())
            progress_callback(total, total)
        return path


class HomeReconnectTransport(DryTransport):
    def __init__(self, settings: PlotterSettings) -> None:
        super().__init__(settings)
        self.probe_count = 0

    def home(self, axis: str | None = None):
        command = "$H" if axis is None else f"$H={axis.upper()}"
        self.commands.append(command)
        return FluidNCCommandResult(ok=False, command=command, error="Connection closed by FluidNC")

    def probe(self, *, timeout_seconds: float = 2.0):
        self.probe_count += 1
        return FluidNCProbeResult(
            http_online=True,
            telnet_online=True,
            ok=True,
            message="fake fluidnc idle after homing",
            controller=FluidNCControllerState(state=FluidNCState.IDLE),
        )


class BusyTransport(DryTransport):
    def probe(self, *, timeout_seconds: float = 2.0):
        return FluidNCProbeResult(
            http_online=True,
            telnet_online=True,
            ok=True,
            message="fake fluidnc running",
            controller=FluidNCControllerState(state=FluidNCState.RUN),
        )


class InvalidConfigUnlockTransport(DryTransport):
    def unlock_alarm(self):
        self.commands.append("$X")
        return FluidNCCommandResult(ok=False, command="$X", error="error:152")


class HomingDisabledTransport(DryTransport):
    def home(self, axis: str | None = None):
        command = "$H" if axis is None else f"$H={axis.upper()}"
        self.commands.append(command)
        return FluidNCCommandResult(ok=False, command=command, error="error:5")


def _plotter_settings(tmp_path: Path) -> PlotterSettings:
    placeholders = tmp_path / "placeholders"
    placeholders.mkdir(parents=True)
    (placeholders / "idle.svg").write_text(
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'>"
        "<path d='M10,10 L90,90' stroke='black' fill='none'/>"
        "</svg>",
        encoding="utf-8",
    )
    tinybee_config = tmp_path / "tinybee.json"
    _write_tinybee_config(tinybee_config)
    return PlotterSettings(
        db_path=tmp_path / "runtime" / "plotter.sqlite3",
        placeholder_root=placeholders,
        spool_root=tmp_path / "spool",
        tinybee_config_path=tinybee_config,
        poll_seconds=10.0,
        dry_run=True,
    )


def _write_tinybee_config(
    path: Path, *, x_travel: float = 255.0, y_travel: float = 440.0, z_travel: float = 25.0
) -> None:
    settings = {
        "Flash": {"Settings": [{"id": "Telnet/Enable", "value": "1"}, {"id": "Telnet/Port", "value": "23"}]},
        "Running": {
            "Config": [
                {"id": "/board", "value": "MKS TinyBee V1.0 XXYYZ"},
                {"id": "/axes/X/max_travel_mm", "value": f"{x_travel:.3f}"},
                {"id": "/axes/Y/max_travel_mm", "value": f"{y_travel:.3f}"},
                {"id": "/axes/Z/max_travel_mm", "value": f"{z_travel:.3f}"},
                {"id": "/axes/X/homing/allow_single_axis", "value": "1"},
                {"id": "/axes/Y/homing/allow_single_axis", "value": "1"},
                {"id": "/axes/Z/homing/allow_single_axis", "value": "1"},
                {"id": "/axes/Z/motor0/rc_servo/pwm_hz", "value": "50"},
            ]
        },
    }
    path.write_text(json.dumps(settings), encoding="utf-8")


def _firebase_settings(tmp_path: Path) -> FirebaseSettings:
    credentials = tmp_path / "firebase.json"
    credentials.write_text("{}", encoding="utf-8")
    return FirebaseSettings(
        project_id="test-project", storage_bucket="test-project.appspot.com", credentials_path=credentials
    )


def _supervisor(tmp_path: Path, transport_cls=DryTransport) -> SupervisorService:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    plotter_settings = _plotter_settings(tmp_path)
    return SupervisorService(
        settings=settings,
        plotter_settings=plotter_settings,
        firebase_settings=_firebase_settings(tmp_path),
        remote_factory=lambda: EmptyRemote(),  # type: ignore[arg-type]
        transport_factory=lambda resolved: transport_cls(resolved),  # type: ignore[arg-type]
    )


def test_oracle_runtime_store_roundtrip(tmp_path: Path) -> None:
    store = OracleRuntimeStore(tmp_path / "oracle.sqlite3")
    config = PlotterRuntimeConfig(layout_mode="grid", sheet_width_mm=300, sheet_height_mm=200, cell_diameter_mm=50)

    store.save_plotter_config(config)
    store.set_component("plotter", ComponentStatus.RUNNING, message="ok", heartbeat=True, started=True)

    assert store.load_plotter_config().layout_mode == "grid"
    assert store.load_plotter_config().cell_diameter_mm == 50
    assert store.load_component_state("plotter").status == ComponentStatus.RUNNING
    assert store.load_component_state("plotter").heartbeat_at is not None


def test_supervisor_starts_and_stops_local_plotter_once(tmp_path: Path) -> None:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    plotter_settings = replace(_plotter_settings(tmp_path), poll_seconds=0.01)
    supervisor = SupervisorService(
        settings=settings,
        plotter_settings=plotter_settings,
        remote_factory=lambda: EmptyRemote(),  # type: ignore[arg-type]
        transport_factory=lambda resolved: DryTransport(resolved),  # type: ignore[arg-type]
    )

    first = supervisor.start_plotter(PlotterRuntimeConfig(dry_run=True))
    second = supervisor.start_plotter(PlotterRuntimeConfig(dry_run=True))

    assert first.status == ComponentStatus.RUNNING
    assert second.status == ComponentStatus.RUNNING
    assert supervisor.refresh_all_status()["plotter"].status == ComponentStatus.RUNNING

    stopped = supervisor.stop_plotter()

    assert stopped.status == ComponentStatus.STOPPED


def test_stop_plotter_keeps_still_running_daemon_references(tmp_path: Path) -> None:
    class StuckDaemon:
        stop_requested = False

        def stop(self) -> None:
            self.stop_requested = True

    class StuckThread:
        def join(self, *, timeout: float | None = None) -> None:
            assert timeout == 5.0

        def is_alive(self) -> bool:
            return True

    supervisor = _supervisor(tmp_path)
    daemon = StuckDaemon()
    thread = StuckThread()
    supervisor._plotter_daemon = daemon  # type: ignore[assignment]
    supervisor._plotter_thread = thread  # type: ignore[assignment]

    stopped = supervisor.stop_plotter()

    assert stopped.status == ComponentStatus.WARNING
    assert daemon.stop_requested is True
    assert supervisor._plotter_thread is thread
    assert supervisor._plotter_daemon is daemon

    restarted = supervisor.start_plotter()

    assert restarted.status == ComponentStatus.RUNNING
    assert "already running" in restarted.message.lower()
    assert supervisor._plotter_thread is thread


def test_refresh_all_status_preserves_plotter_error(tmp_path: Path) -> None:
    class LiveThread:
        def is_alive(self) -> bool:
            return True

    supervisor = _supervisor(tmp_path)
    supervisor.runtime_store.set_component("plotter", ComponentStatus.ERROR, message="Plotter failed")
    supervisor._plotter_thread = LiveThread()  # type: ignore[assignment]

    states = supervisor.refresh_all_status()

    assert states["plotter"].status == ComponentStatus.ERROR


def test_start_system_uses_local_idle_remote_when_firebase_missing_in_dry_run(tmp_path: Path) -> None:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    supervisor = SupervisorService(
        settings=settings,
        plotter_settings=_plotter_settings(tmp_path),
        remote_factory=lambda: (_ for _ in ()).throw(RuntimeError("firebase unavailable")),
        transport_factory=lambda resolved: DryTransport(resolved),  # type: ignore[arg-type]
    )

    states = supervisor.start_system(PlotterRuntimeConfig(dry_run=True))

    assert states["plotter"].status == ComponentStatus.RUNNING
    assert states["queue"].status == ComponentStatus.WARNING
    assert "local idle" in states["queue"].message.lower()
    supervisor.stop_plotter()


def test_start_system_reports_plotter_start_failure_in_real_mode(tmp_path: Path) -> None:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    supervisor = SupervisorService(
        settings=settings,
        plotter_settings=_plotter_settings(tmp_path),
        remote_factory=lambda: (_ for _ in ()).throw(RuntimeError("firebase unavailable")),
        transport_factory=lambda resolved: DryTransport(resolved),  # type: ignore[arg-type]
    )

    states = supervisor.start_system(PlotterRuntimeConfig(dry_run=False))

    assert states["plotter"].status == ComponentStatus.ERROR
    assert states["system"].status == ComponentStatus.ERROR
    assert "firebase unavailable" in states["plotter"].last_error


def test_real_print_requires_system_checks_and_work_zero(tmp_path: Path) -> None:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    supervisor = SupervisorService(
        settings=settings,
        plotter_settings=_plotter_settings(tmp_path),
        firebase_settings=_firebase_settings(tmp_path),
        remote_factory=lambda: EmptyRemote(),  # type: ignore[arg-type]
        transport_factory=lambda resolved: DryTransport(resolved),  # type: ignore[arg-type]
    )

    blocked = supervisor.start_print(GuiSettings(system_mode=SystemMode.EXHIBITION.value))
    assert blocked.status == ComponentStatus.WARNING
    assert supervisor.runtime_store.load_print_control().print_enabled is False

    supervisor.runtime_store.save_plotter_readiness(
        PlotterReadinessState(work_zero_set=True, plotter_ready=True, message="ready")
    )
    started = supervisor.start_print(GuiSettings(system_mode=SystemMode.EXHIBITION.value))

    assert started.status == ComponentStatus.RUNNING
    assert supervisor.runtime_store.load_print_control().print_enabled is True
    assert supervisor.runtime_store.load_print_control().dry_run is False


def test_print_uploaded_svg_sends_direct_gcode_when_fluidnc_idle(tmp_path: Path) -> None:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    plotter_settings = _plotter_settings(tmp_path)
    transport = DryTransport(plotter_settings)
    supervisor = SupervisorService(
        settings=settings,
        plotter_settings=plotter_settings,
        remote_factory=lambda: EmptyRemote(),  # type: ignore[arg-type]
        transport_factory=lambda resolved: transport,  # type: ignore[arg-type]
    )
    supervisor.runtime_store.save_plotter_readiness(
        PlotterReadinessState(work_zero_set=True, plotter_ready=True, message="ready")
    )
    svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'>"
        "<path d='M10,10 L90,90' stroke='black' fill='none'/>"
        "</svg>"
    )

    state = supervisor.print_uploaded_svg(
        GuiSettings(system_mode=SystemMode.TEST.value, sheet_width_mm=200, sheet_height_mm=120, cell_diameter_mm=80),
        svg_bytes=svg.encode("utf-8"),
        original_name="label-test.svg",
    )

    assert state.status == ComponentStatus.STOPPED
    gcode_files = list(plotter_settings.spool_root.glob("testsvg_*.gcode"))
    assert len(gcode_files) == 1
    gcode = gcode_files[0].read_text(encoding="utf-8")
    assert "direct SVG LABEL TEST" in gcode
    assert "G0 Z" in gcode
    assert "G0 X0 Y0" in gcode
    runtime = PlotterStore(plotter_settings.db_path).load_runtime_state()
    assert runtime.status == RuntimeStatus.OPERATOR_PAUSED
    assert runtime.sheet_progress_percent == 100.0


def test_print_uploaded_svg_blocks_when_fluidnc_not_idle(tmp_path: Path) -> None:
    supervisor = _supervisor(tmp_path, transport_cls=BusyTransport)
    supervisor.runtime_store.save_plotter_readiness(
        PlotterReadinessState(work_zero_set=True, plotter_ready=True, message="ready")
    )
    svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'>"
        "<path d='M10,10 L90,90' stroke='black' fill='none'/>"
        "</svg>"
    )

    state = supervisor.print_uploaded_svg(GuiSettings(), svg_bytes=svg.encode("utf-8"), original_name="busy.svg")

    assert state.status == ComponentStatus.WARNING
    assert "Idle" in state.message
    assert not list(supervisor.plotter_settings.spool_root.glob("testsvg_*.gcode"))


def test_emergency_stop_disables_print_and_clears_readiness(tmp_path: Path) -> None:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    plotter_settings = _plotter_settings(tmp_path)
    supervisor = SupervisorService(
        settings=settings,
        plotter_settings=plotter_settings,
        remote_factory=lambda: EmptyRemote(),  # type: ignore[arg-type]
        transport_factory=lambda resolved: DryTransport(resolved),  # type: ignore[arg-type]
    )
    supervisor.runtime_store.save_plotter_readiness(
        PlotterReadinessState(work_zero_set=True, plotter_ready=True, message="ready")
    )
    supervisor.start_print(GuiSettings(system_mode=SystemMode.TEST.value))

    state = supervisor.emergency_stop_fluidnc()

    assert state.status == ComponentStatus.WARNING
    assert supervisor.runtime_store.load_print_control().print_enabled is False
    assert supervisor.runtime_store.load_plotter_readiness().plotter_ready is False


def test_an_emergency_stop_that_never_left_does_not_say_sent(tmp_path: Path) -> None:
    """Audit 2026-12-10 F-005: offline, the rail still read 'Emergency stop sent'."""

    class Unreachable(DryTransport):
        def feed_hold(self):  # type: ignore[no-untyped-def]
            return FluidNCCommandResult(ok=False, command="!", error="[Errno 61] Connection refused")

    supervisor = SupervisorService(
        settings=OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3"),
        plotter_settings=_plotter_settings(tmp_path),
        remote_factory=lambda: EmptyRemote(),  # type: ignore[arg-type]
        transport_factory=lambda resolved: Unreachable(resolved),  # type: ignore[arg-type]
    )

    state = supervisor.emergency_stop_fluidnc()

    assert state.status == ComponentStatus.ERROR
    assert "NOT sent" in supervisor.runtime_store.load_plotter_readiness().message


def test_jog_blocked_while_printing(tmp_path: Path) -> None:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    plotter_settings = _plotter_settings(tmp_path)
    PlotterStore(plotter_settings.db_path).save_runtime_state(PlotterRuntimeState(status=RuntimeStatus.PRINTING))
    supervisor = SupervisorService(
        settings=settings,
        plotter_settings=plotter_settings,
        remote_factory=lambda: EmptyRemote(),  # type: ignore[arg-type]
        transport_factory=lambda resolved: DryTransport(resolved),  # type: ignore[arg-type]
    )

    supervisor.jog_fluidnc("X", 1.0, 1000)

    assert supervisor.runtime_store.load_component_state("fluidnc").status == ComponentStatus.WARNING


def test_manual_control_pauses_enabled_print_before_jog(tmp_path: Path) -> None:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    plotter_settings = _plotter_settings(tmp_path)
    supervisor = SupervisorService(
        settings=settings,
        plotter_settings=plotter_settings,
        remote_factory=lambda: EmptyRemote(),  # type: ignore[arg-type]
        transport_factory=lambda resolved: DryTransport(resolved),  # type: ignore[arg-type]
    )
    supervisor.runtime_store.save_plotter_readiness(
        PlotterReadinessState(work_zero_set=True, plotter_ready=True, message="ready")
    )
    supervisor.start_print(GuiSettings(system_mode=SystemMode.TEST.value))
    assert supervisor.runtime_store.load_print_control().print_enabled is True

    state = supervisor.jog_fluidnc("X", 5.0, 1000)

    assert state.status == ComponentStatus.RUNNING
    assert supervisor.runtime_store.load_print_control().print_enabled is False


def test_manual_z_control_uses_absolute_servo_z_not_jog(tmp_path: Path) -> None:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    plotter_settings = _plotter_settings(tmp_path)
    transport = DryTransport(plotter_settings)
    supervisor = SupervisorService(
        settings=settings,
        plotter_settings=plotter_settings,
        remote_factory=lambda: EmptyRemote(),  # type: ignore[arg-type]
        transport_factory=lambda resolved: transport,  # type: ignore[arg-type]
    )
    supervisor.runtime_store.save_plotter_config(PlotterRuntimeConfig(use_z_servo=True, z_down_mm=-12.0))

    up = supervisor.pen_up_fluidnc()
    down = supervisor.pen_down_fluidnc()

    assert up.status == ComponentStatus.RUNNING
    assert down.status == ComponentStatus.RUNNING
    assert transport.commands == [
        "G21",
        "G90",
        "G54",
        "G0 Z0.000",
        "G21",
        "G90",
        "G54",
        # Honours the configured z_down_mm (-12.0) at the configured feed, matching the
        # sheet G-code path. Previously this was a hardcoded rapid "G0 Z-25.000", which
        # ignored the config and slammed the servo to a depth the operator never chose.
        "G1 Z-12.000 F1000.00",
    ]
    assert all(not command.startswith("$J=") for command in transport.commands)


def test_set_work_zero_migrates_legacy_z_zero_for_servo(tmp_path: Path) -> None:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    plotter_settings = _plotter_settings(tmp_path)
    transport = DryTransport(plotter_settings)
    supervisor = SupervisorService(
        settings=settings,
        plotter_settings=plotter_settings,
        remote_factory=lambda: EmptyRemote(),  # type: ignore[arg-type]
        transport_factory=lambda resolved: transport,  # type: ignore[arg-type]
    )
    supervisor.runtime_store.save_plotter_config(PlotterRuntimeConfig(work_zero_command="G10 L20 P1 X0 Y0 Z0"))

    supervisor.set_work_zero()

    assert transport.commands == ["G10 L20 P1 X0 Y0"]


def test_set_work_zero_sets_ready_state(tmp_path: Path) -> None:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    plotter_settings = _plotter_settings(tmp_path)
    supervisor = SupervisorService(
        settings=settings,
        plotter_settings=plotter_settings,
        remote_factory=lambda: EmptyRemote(),  # type: ignore[arg-type]
        transport_factory=lambda resolved: DryTransport(resolved),  # type: ignore[arg-type]
    )
    supervisor.runtime_store.save_plotter_config(PlotterRuntimeConfig(work_zero_command="G10 L20 P1 X0 Y0"))

    state = supervisor.set_work_zero()

    assert state.status == ComponentStatus.RUNNING
    readiness = supervisor.runtime_store.load_plotter_readiness()
    assert readiness.work_zero_set is True
    assert readiness.plotter_ready is True


def test_new_run_keeps_work_zero(tmp_path: Path) -> None:
    # NEW RUN used to wipe work zero, so START PRINT refused after it (2026-09-25).
    supervisor = _supervisor(tmp_path)
    supervisor.runtime_store.save_plotter_readiness(
        PlotterReadinessState(work_zero_set=True, plotter_ready=True, message="ready")
    )

    supervisor.reset_run_baseline()

    readiness = supervisor.runtime_store.load_plotter_readiness()
    assert readiness.work_zero_set is True
    assert readiness.plotter_ready is True


def test_home_recovers_when_fluidnc_closes_connection_during_homing(tmp_path: Path) -> None:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    plotter_settings = _plotter_settings(tmp_path)
    transport = HomeReconnectTransport(plotter_settings)
    supervisor = SupervisorService(
        settings=settings,
        plotter_settings=plotter_settings,
        remote_factory=lambda: EmptyRemote(),  # type: ignore[arg-type]
        transport_factory=lambda resolved: transport,  # type: ignore[arg-type]
    )

    state = supervisor.home_fluidnc()

    assert state.status == ComponentStatus.RUNNING
    assert "$H" in transport.commands
    assert transport.probe_count >= 1
    assert "homing complete" in state.message.lower()


def test_home_xy_button_uses_full_homing_command(tmp_path: Path) -> None:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    plotter_settings = _plotter_settings(tmp_path)
    transport = DryTransport(plotter_settings)
    supervisor = SupervisorService(
        settings=settings,
        plotter_settings=plotter_settings,
        remote_factory=lambda: EmptyRemote(),  # type: ignore[arg-type]
        transport_factory=lambda resolved: transport,  # type: ignore[arg-type]
    )

    state = supervisor.home_xy_fluidnc()

    assert state.status == ComponentStatus.RUNNING
    assert "$H" in transport.commands
    assert "$H=XY" not in transport.commands


def test_unlock_alarm_sends_x_without_requiring_alarm_probe(tmp_path: Path) -> None:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    plotter_settings = _plotter_settings(tmp_path)
    transport = DryTransport(plotter_settings)
    supervisor = SupervisorService(
        settings=settings,
        plotter_settings=plotter_settings,
        remote_factory=lambda: EmptyRemote(),  # type: ignore[arg-type]
        transport_factory=lambda resolved: transport,  # type: ignore[arg-type]
    )

    state = supervisor.unlock_fluidnc_alarm()

    assert state.status == ComponentStatus.RUNNING
    assert "$X" in transport.commands


def test_unlock_alarm_explains_invalid_fluidnc_config(tmp_path: Path) -> None:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    plotter_settings = _plotter_settings(tmp_path)
    transport = InvalidConfigUnlockTransport(plotter_settings)
    supervisor = SupervisorService(
        settings=settings,
        plotter_settings=plotter_settings,
        remote_factory=lambda: EmptyRemote(),  # type: ignore[arg-type]
        transport_factory=lambda resolved: transport,  # type: ignore[arg-type]
    )

    state = supervisor.unlock_fluidnc_alarm()

    assert state.status == ComponentStatus.ERROR
    assert "$X" in transport.commands
    assert "invalid configuration" in state.message.lower()


def test_home_explains_disabled_fluidnc_homing(tmp_path: Path) -> None:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    plotter_settings = _plotter_settings(tmp_path)
    transport = HomingDisabledTransport(plotter_settings)
    supervisor = SupervisorService(
        settings=settings,
        plotter_settings=plotter_settings,
        remote_factory=lambda: EmptyRemote(),  # type: ignore[arg-type]
        transport_factory=lambda resolved: transport,  # type: ignore[arg-type]
    )

    state = supervisor.home_fluidnc()

    assert state.status == ComponentStatus.ERROR
    assert "$H" in transport.commands
    assert "homing is not enabled" in state.message.lower()


def test_start_print_blocked_without_ready_state(tmp_path: Path) -> None:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    supervisor = SupervisorService(
        settings=settings,
        plotter_settings=_plotter_settings(tmp_path),
        remote_factory=lambda: EmptyRemote(),  # type: ignore[arg-type]
        transport_factory=lambda resolved: DryTransport(resolved),  # type: ignore[arg-type]
    )

    blocked = supervisor.start_print(GuiSettings(system_mode=SystemMode.TEST.value))

    assert blocked.status == ComponentStatus.WARNING
    assert supervisor.runtime_store.load_print_control().print_enabled is False


def test_stop_print_disables_printing_in_both_stores(tmp_path: Path) -> None:
    """STOP PRINT must reach the store the daemon actually polls.

    The daemon re-reads print_enabled from PlotterStore, so writing only the oracle
    runtime store would leave the sheet streaming.
    """
    supervisor = _supervisor(tmp_path)
    control = supervisor.runtime_store.load_print_control()
    control.print_enabled = True
    control.operator_paused = False
    supervisor.runtime_store.save_print_control(control)
    PlotterStore(supervisor.plotter_settings.db_path).save_control_state(control)

    state = supervisor.stop_print()

    assert state.status == ComponentStatus.STOPPED
    assert supervisor.runtime_store.load_print_control().print_enabled is False
    assert PlotterStore(supervisor.plotter_settings.db_path).load_control_state().print_enabled is False


def test_is_printing_reflects_plotter_runtime_state(tmp_path: Path) -> None:
    supervisor = _supervisor(tmp_path)
    store = PlotterStore(supervisor.plotter_settings.db_path)

    store.save_runtime_state(PlotterRuntimeState(status=RuntimeStatus.OPERATOR_PAUSED))
    assert supervisor.is_printing() is False

    store.save_runtime_state(PlotterRuntimeState(status=RuntimeStatus.PRINTING))
    assert supervisor.is_printing() is True


def _probe_in_state(state: FluidNCState, position: tuple[float, float, float]) -> FluidNCProbeResult:
    return FluidNCProbeResult(
        http_online=True,
        telnet_online=True,
        ok=True,
        message=state.value,
        controller=FluidNCControllerState(state=state, machine_position=position),
    )


def _alarm_probe() -> FluidNCProbeResult:
    return _probe_in_state(FluidNCState.ALARM, (0.0, 0.0, 0.0))


def _idle_probe() -> FluidNCProbeResult:
    return _probe_in_state(FluidNCState.IDLE, (0.0, 0.0, 0.0))


def test_controller_alarm_invalidates_readiness(tmp_path: Path) -> None:
    """A panic/reboot must not leave the app reporting "plotter ready".

    Observed live 2026-08-07: FluidNC panicked mid-print and came back in Alarm with its
    position reference gone, while readiness still said work_zero_set/plotter_ready True
    and the UI invited START PRINT.
    """
    supervisor = _supervisor(tmp_path)
    supervisor.runtime_store.save_plotter_readiness(
        PlotterReadinessState(work_zero_set=True, plotter_ready=True, message="Work zero set; plotter ready")
    )

    supervisor.check_fluidnc(_alarm_probe())

    readiness = supervisor.runtime_store.load_plotter_readiness()
    assert readiness.homing_required is True
    assert readiness.plotter_ready is False
    assert readiness.work_zero_set is True  # G54 survives; only homing is needed


def test_unlocking_an_alarm_does_not_make_the_plotter_printable(tmp_path: Path) -> None:
    """$X clears the alarm to Idle without restoring the reference.

    This is the hazard path: after a reboot the head sat at ~(129, 142) while the
    controller believed 0,0,0. Unlock made it read Idle, which was the single condition
    guarding START PRINT.
    """
    supervisor = _supervisor(tmp_path)
    supervisor.runtime_store.save_plotter_readiness(
        PlotterReadinessState(work_zero_set=True, plotter_ready=True, message="Work zero set; plotter ready")
    )
    supervisor.check_fluidnc(_alarm_probe())

    # Operator presses UNLOCK; controller now reports Idle again.
    supervisor.check_fluidnc(_idle_probe())

    blocked = supervisor.start_print(GuiSettings(system_mode=SystemMode.TEST.value))
    assert blocked.status == ComponentStatus.WARNING
    assert "HOME ALL" in blocked.message
    assert supervisor.runtime_store.load_print_control().print_enabled is False


def test_feed_hold_does_not_require_rehoming(tmp_path: Path) -> None:
    """Hold preserves MPos and G54, so it must not force a re-home."""
    supervisor = _supervisor(tmp_path)
    supervisor.runtime_store.save_plotter_readiness(
        PlotterReadinessState(work_zero_set=True, plotter_ready=True, message="Work zero set; plotter ready")
    )

    supervisor.check_fluidnc(_probe_in_state(FluidNCState.HOLD, (57.5, 45.2, -17.4)))

    assert supervisor.runtime_store.load_plotter_readiness().homing_required is False


def test_set_work_zero_does_not_clear_an_outstanding_homing_requirement(tmp_path: Path) -> None:
    supervisor = _supervisor(tmp_path)
    supervisor.runtime_store.save_plotter_readiness(
        PlotterReadinessState(work_zero_set=True, plotter_ready=True, message="ready")
    )
    supervisor.check_fluidnc(_alarm_probe())

    supervisor.set_work_zero()

    readiness = supervisor.runtime_store.load_plotter_readiness()
    assert readiness.homing_required is True
    assert readiness.plotter_ready is False


def test_full_homing_clears_the_requirement_and_keeps_work_zero(tmp_path: Path) -> None:
    """Homing is what restores safety; G54 lives in flash so no re-zero is needed."""
    supervisor = _supervisor(tmp_path)
    supervisor.runtime_store.save_plotter_readiness(
        PlotterReadinessState(work_zero_set=True, plotter_ready=True, message="ready")
    )
    supervisor.check_fluidnc(_alarm_probe())
    assert supervisor.runtime_store.load_plotter_readiness().homing_required is True

    supervisor.home_fluidnc()

    readiness = supervisor.runtime_store.load_plotter_readiness()
    assert readiness.homing_required is False
    assert readiness.work_zero_set is True
    assert readiness.plotter_ready is True


def test_single_axis_homing_does_not_clear_the_requirement(tmp_path: Path) -> None:
    """$H=Z restores nothing about XY, so it must not mark the machine safe."""
    supervisor = _supervisor(tmp_path)
    supervisor.runtime_store.save_plotter_readiness(
        PlotterReadinessState(work_zero_set=True, plotter_ready=True, message="ready")
    )
    supervisor.check_fluidnc(_alarm_probe())

    supervisor.home_fluidnc("Z")

    assert supervisor.runtime_store.load_plotter_readiness().homing_required is True


class FallbackConfigTransport(DryTransport):
    """Board stuck in the post-panic fallback config until restarted with $Bye."""

    def __init__(self, settings: PlotterSettings) -> None:
        super().__init__(settings)
        self.restarted = False

    def read_board_identity(self) -> str:
        return "MKS TinyBee V1.0 XXYYZ" if self.restarted else "None"

    def restart_board(self, *, reboot_wait_seconds: float = 30.0):
        self.commands.append("$Bye")
        self.restarted = True
        return FluidNCCommandResult(ok=True, command="$Bye", response_lines=["online"])


class StuckFallbackTransport(FallbackConfigTransport):
    """$Bye succeeds but the board keeps reporting the fallback config."""

    def read_board_identity(self) -> str:
        return "None"


def _supervisor_with_transport(tmp_path: Path, transport_cls) -> tuple[SupervisorService, DryTransport]:
    settings = OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3")
    plotter_settings = _plotter_settings(tmp_path)
    transport = transport_cls(plotter_settings)
    supervisor = SupervisorService(
        settings=settings,
        plotter_settings=plotter_settings,
        firebase_settings=_firebase_settings(tmp_path),
        remote_factory=lambda: EmptyRemote(),  # type: ignore[arg-type]
        transport_factory=lambda resolved: transport,  # type: ignore[arg-type]
    )
    return supervisor, transport


def test_system_check_auto_restarts_board_out_of_fallback_config(tmp_path: Path) -> None:
    """The unattended self-heal: fallback config detected -> $Bye -> clean re-check.

    FluidNC skips config.yaml for exactly one boot after a panic, so a software
    restart recovers the real config without anyone walking to the power switch.
    """
    supervisor, transport = _supervisor_with_transport(tmp_path, FallbackConfigTransport)

    result = supervisor.run_system_check(GuiSettings(sheet_width_mm=200.0, sheet_height_mm=200.0))

    assert "$Bye" in transport.commands
    tinybee = next(c for c in result.checks if c.name == "tinybee hardware")
    assert not tinybee.detail.get("fallback_config")
    # The reboot dropped the position reference: printing must wait for a home.
    assert supervisor.runtime_store.load_plotter_readiness().homing_required


def test_system_check_keeps_critical_when_restart_does_not_clear_fallback(tmp_path: Path) -> None:
    supervisor, transport = _supervisor_with_transport(tmp_path, StuckFallbackTransport)

    result = supervisor.run_system_check(GuiSettings(sheet_width_mm=200.0, sheet_height_mm=200.0))

    assert transport.commands.count("$Bye") == 1
    tinybee = next(c for c in result.checks if c.name == "tinybee hardware")
    assert tinybee.detail.get("fallback_config")


class HomeBrownoutTransport(DryTransport):
    """$H dies with a dropped connection and the board comes back in Alarm.

    The brownout signature: the disconnect used to be treated as "home carried on
    fine" and recorded as a successful home on a board that had actually reset.
    """

    def home(self, axis: str | None = None):
        command = "$H" if axis is None else f"$H={axis.upper()}"
        self.commands.append(command)
        return FluidNCCommandResult(ok=False, command=command, error="Connection closed by FluidNC")

    def probe(self, *, timeout_seconds: float = 2.0):
        return FluidNCProbeResult(
            http_online=True,
            telnet_online=True,
            ok=True,
            message="fake fluidnc alarm",
            controller=FluidNCControllerState(state=FluidNCState.ALARM),
        )


def test_homing_disconnect_into_alarm_is_not_recorded_as_homed(tmp_path: Path) -> None:
    supervisor, _ = _supervisor_with_transport(tmp_path, HomeBrownoutTransport)
    supervisor.runtime_store.save_plotter_readiness(
        PlotterReadinessState(homing_required=True, message="alarm before homing")
    )

    supervisor.home_fluidnc()

    assert supervisor.runtime_store.load_plotter_readiness().homing_required


def test_manual_pen_moves_clamp_to_servo_travel(tmp_path: Path) -> None:
    """A profile depth past the 25mm servo travel must not reach the board:
    it trips the soft limit into Alarm or stalls the servo against its stop."""
    supervisor, transport = _supervisor_with_transport(tmp_path, DryTransport)
    supervisor.runtime_store.save_plotter_config(PlotterRuntimeConfig(use_z_servo=True, z_down_mm=-40.0, z_up_mm=5.0))

    supervisor.pen_down_fluidnc()
    supervisor.pen_up_fluidnc()

    assert any(command.startswith("G1 Z-25.000") for command in transport.commands)
    assert "G0 Z0.000" in transport.commands


def test_go_to_work_zero_lifts_the_pen_before_it_moves(tmp_path: Path) -> None:
    supervisor, transport = _supervisor_with_transport(tmp_path, DryTransport)
    supervisor.runtime_store.save_plotter_config(PlotterRuntimeConfig(use_z_servo=True, z_up_mm=0.0))

    supervisor.go_to_work_zero_fluidnc()

    assert "G0 X0 Y0" in transport.commands
    assert transport.commands.index("G0 Z0.000") < transport.commands.index("G0 X0 Y0")


def test_a_stopped_direct_stream_is_a_graceful_stop_not_a_failure(tmp_path: Path) -> None:
    """STOP TRACE ends the stream through should_stop; the transport raises PrintStopRequested
    only once the controller is Idle, so it must read as stopped, not as an error."""
    from nejedraw_common.models import ComponentStatus  # noqa: PLC0415
    from plotter_core.fluidnc.transport import PrintStopRequested  # noqa: PLC0415

    seen: list[bool] = []

    class StoppingTransport(DryTransport):
        def send(self, *, should_stop=None, **_kwargs):  # type: ignore[no-untyped-def]
            seen.append(should_stop is not None and should_stop())
            raise PrintStopRequested("stopped")

    supervisor, _ = _supervisor_with_transport(tmp_path, StoppingTransport)
    path = tmp_path / "frame_trace.gcode"
    path.write_text("G0 X1 Y1\n", encoding="utf-8")

    state = supervisor.print_gcode_file(
        path, label="frame trace", gui_settings=GuiSettings(), preflight=False, should_stop=lambda: True
    )

    assert seen == [True]
    assert state.status == ComponentStatus.STOPPED
    assert "stopped" in state.message


def test_a_clean_home_clears_a_stale_print_error(tmp_path: Path) -> None:
    """The state chip read ERROR from a dead stream's runtime row after reboot and homing."""
    from nejedraw_common.models import PlotterRuntimeState, RuntimeStatus  # noqa: PLC0415

    supervisor, _ = _supervisor_with_transport(tmp_path, DryTransport)
    store = PlotterStore(supervisor.plotter_settings.db_path)
    store.save_runtime_state(PlotterRuntimeState(status=RuntimeStatus.ERROR, message="Broken pipe"))

    supervisor.home_xy_fluidnc()

    assert store.load_runtime_state().status == RuntimeStatus.OPERATOR_PAUSED


def test_travel_problem_catches_the_soft_limit_run_before_it_starts() -> None:
    """2026-11-27: a centered frame ran Y-132 from work zero Y113 and tripped the soft limit."""
    from neje_oracle.app.supervisor import travel_problem  # noqa: PLC0415

    gcode = "G21\nG90\nG0 Z0\nG0 X-97.049 Y-132.049\nG0 X97 Y132\nG0 X0 Y0\n"
    problem = travel_problem(gcode, (105.0, 113.0, 0.0), 255.0, 440.0)
    assert problem is not None and "Y would run -132.0..132.0" in problem
    assert "X" not in problem.split("Y would")[0].replace("Drawing leaves the machine: ", "")
    assert travel_problem(gcode, (105.0, 140.0, 0.0), 255.0, 440.0) is None
    assert travel_problem(gcode, None, 255.0, 440.0) is None  # no offset known: do not guess


def test_travel_problem_places_the_drawing_by_its_anchor_on_the_canvas() -> None:
    """2026-12-09: 150mm drawing, top-right anchor, work zero at X235 -- it runs X85..235."""
    from neje_oracle.app.supervisor import travel_problem  # noqa: PLC0415

    top_right = "G0 X0 Y0\nG1 X-150 Y150\nG0 X0 Y0\n"  # anchor = the drawing's top-right corner
    assert travel_problem(top_right, (235.0, 0.0, 0.0), 255.0, 440.0) is None
    top_left = "G0 X0 Y0\nG1 X150 Y150\n"
    problem = travel_problem(top_left, (120.0, 0.0, 0.0), 255.0, 440.0)
    assert problem is not None and "X would run 0.0..150.0 from work zero X120.0" in problem
    # 2026-12-10: a 226 mm grid, top-centre at X105. The numbers alone got PRINT pressed again.
    grid = "G0 X-113.2 Y0\nG1 X113.2 Y200\n"
    problem = travel_problem(grid, (105.0, 0.0, 0.0), 255.0, 440.0)
    assert problem is not None and "it fits with work zero between X113.2 and X141.8" in problem
    assert travel_problem(grid, (113.2, 0.0, 0.0), 255.0, 440.0) is None, "the range it names does fit"
    too_wide = travel_problem("G0 X0 Y0\nG1 X300 Y10\n", (0.0, 0.0, 0.0), 255.0, 440.0)
    assert too_wide is not None and "it is 300.0 mm, more than the machine's 255.0" in too_wide


def test_resume_gcode_returns_to_the_stop_with_the_pen_and_feed_it_had() -> None:
    """CHANGE PEN: the rest of the print starts where it stopped, pen down if it was."""
    from neje_oracle.app.supervisor import resume_gcode  # noqa: PLC0415

    gcode = "; head\nG21\nG90\nG0 Z0\nG0 X10 Y20\nG1 Z-12.5 F1500\nG1 X11 Y21 F3000\nG1 X12 Y22\nG0 Z0\n"
    settings = GuiSettings()
    settings.z_up_mm = 0.0
    settings.z_feed_mm_min = 1500.0

    lines = resume_gcode(gcode, 6, settings).splitlines()

    assert lines[1:] == [
        "G21",
        "G90",
        "G0 Z0.000",
        "G0 X11.000 Y21.000",
        "G1 Z-12.500 F1500.00",
        "G1 F3000.00",
        "G1 X12 Y22",
        "G0 Z0",
    ]
    assert "G1 Z-12.500" not in resume_gcode(gcode, 4, settings)  # stopped with the pen up: it stays up


def test_a_stopped_print_records_its_line_and_resumes_from_it(tmp_path: Path) -> None:
    from plotter_core.fluidnc.transport import PrintStopRequested  # noqa: PLC0415

    sent: list[str] = []
    seen: list = []

    class StopAtTwo(DryTransport):
        def send(self, *, gcode, sheet_id, progress_callback=None, should_stop=None, **_kwargs):  # type: ignore[no-untyped-def]
            (self.settings.spool_root / f"{sheet_id}.gcode").write_text(gcode, encoding="utf-8")
            sent.append(gcode)
            if len(sent) == 1:
                progress_callback(2, 4)
                raise PrintStopRequested("stopped")
            progress_callback(1, 99)
            seen.append(PlotterStore(supervisor.plotter_settings.db_path).load_runtime_state())
            return self.settings.spool_root / f"{sheet_id}.gcode"

    supervisor, transport = _supervisor_with_transport(tmp_path, StopAtTwo)
    supervisor.plotter_settings.spool_root.mkdir(parents=True, exist_ok=True)
    supervisor._stream_gcode(
        "G0 X1 Y1\nG1 X2 Y2\nG1 X3 Y3\nG1 X4 Y4\n", sheet_id="job", label="job", gui_settings=GuiSettings()
    )

    assert supervisor.paused_print()["sent"] == 2  # type: ignore[index]
    synced: list[bool] = []
    # the pen-up before a resume must have finished moving before the Idle check (audit 2026-12-10 F-006)
    supervisor._print_preflight = lambda *_a, **_k: synced.append("G4 P0.01" in transport.commands)  # type: ignore[method-assign]
    supervisor.resume_paused_print(GuiSettings())

    assert synced == [True]
    assert sent[1].rstrip().endswith("G1 X3 Y3\nG1 X4 Y4")
    assert supervisor.paused_print() is None  # finished: nothing left to resume
    # progress after a resume counts against the whole drawing, not the remainder
    assert (seen[0].gcode_lines_sent, seen[0].gcode_lines_total) == (3, 4)


def test_work_offset_falls_back_to_g54_when_the_status_line_has_no_wco(tmp_path: Path) -> None:
    """2026-11-27: after a reboot the probe had no WCO, the travel check passed, the board hit a soft limit."""
    from types import SimpleNamespace  # noqa: PLC0415

    class G54Transport(DryTransport):
        def send_commands(self, commands, **_kwargs):  # type: ignore[no-untyped-def]
            return SimpleNamespace(ok=True, message="[G54:105.000,113.000,0.000]\n[G55:0.000,0.000,0.000]\nok")

    supervisor, _ = _supervisor_with_transport(tmp_path, G54Transport)
    supervisor.probe_fluidnc = lambda *a, **k: SimpleNamespace(controller=SimpleNamespace(work_offset=None))  # type: ignore[method-assign]

    assert supervisor._current_work_offset() == (105.0, 113.0, 0.0)


def test_a_fresh_boot_alarm_saves_the_boards_startup_log(tmp_path: Path) -> None:
    """Four resets on 2026-11-27 left no trace: the next boot overwrites $SS."""
    from nejedraw_common.models import (  # noqa: PLC0415
        FluidNCCommandResult,
        FluidNCControllerState,
        FluidNCProbeResult,
        FluidNCState,
    )

    class Board(DryTransport):
        def send_command(self, command, **_kwargs):  # type: ignore[no-untyped-def]
            return FluidNCCommandResult(ok=True, command=command, response_lines=[f"reply to {command}"])

    supervisor, _ = _supervisor_with_transport(tmp_path, Board)
    reset = FluidNCProbeResult(
        ok=True,
        controller=FluidNCControllerState(state=FluidNCState.ALARM, machine_position=(0.0, 0.0, 0.0)),
    )

    supervisor._reconcile_readiness_with_controller(reset)

    saved = list((supervisor.plotter_settings.spool_root.parent / "logs" / "fluidnc_resets").glob("reset_*.txt"))
    assert len(saved) == 1
    assert "reply to $SS" in saved[0].read_text() and "reply to [ESP420]" in saved[0].read_text()


def test_controller_settings_are_backed_up_set_saved_and_read_back(tmp_path: Path) -> None:
    """The GUI changes the board's XY acceleration and canvas: backup first, then $CD=<file>."""
    from nejedraw_common.models import FluidNCCommandResult  # noqa: PLC0415

    board = {
        "/axes/x/acceleration_mm_per_sec2": 135.0,
        "/axes/y/acceleration_mm_per_sec2": 135.0,
        "/axes/x/max_travel_mm": 255.0,
        "/axes/y/max_travel_mm": 440.0,
    }
    sent: list[str] = []

    class Board(DryTransport):
        def send_command(self, command, **_kwargs):  # type: ignore[no-untyped-def]
            sent.append(command)
            return FluidNCCommandResult(ok=True, command=command, response_lines=["board: MKS TinyBee V1.0 XXYYZ"])

        def send_commands(self, commands, **_kwargs):  # type: ignore[no-untyped-def]
            lines = []
            for command in commands:
                sent.append(command)
                key, _, value = command.lstrip("$").partition("=")
                if key == "Config/Filename":
                    lines.append("$Config/Filename=TinyBee-06.yaml")
                elif value:
                    board[key] = float(value)
                else:
                    lines.append(f"${key}={board[key]:g}")
            return FluidNCCommandResult(ok=True, command=";".join(commands), response_lines=lines)

    supervisor, _ = _supervisor_with_transport(tmp_path, Board)
    assert supervisor.read_controller_settings() == {
        "x_accel": 135.0,
        "y_accel": 135.0,
        "x_travel": 255.0,
        "y_travel": 440.0,
    }

    # A panicked board reports FluidNC's default 1000 mm travel; that must not become the canvas.
    supervisor._live_board_identity = lambda: "Default (Test Drive no I/O)"  # type: ignore[method-assign]
    board["/axes/x/max_travel_mm"] = board["/axes/y/max_travel_mm"] = 1000.0
    assert supervisor.read_controller_settings() is None
    assert supervisor.plotter_settings.machine_x_travel_mm == 255.0
    del supervisor._live_board_identity
    board["/axes/x/max_travel_mm"], board["/axes/y/max_travel_mm"] = 255.0, 440.0

    ok, message = supervisor.write_controller_settings({"x_accel": 150.0, "y_accel": 150.0})

    assert ok, message
    assert board["/axes/x/acceleration_mm_per_sec2"] == 150.0
    assert sent.index("$CD") < sent.index("$/axes/x/acceleration_mm_per_sec2=150") < sent.index("$CD=TinyBee-06.yaml")
    assert list((supervisor.plotter_settings.spool_root.parent / "logs" / "fluidnc_backup").glob("running_*.yaml"))
    assert supervisor.write_controller_settings({"x_accel": -1.0}) == (
        False,
        "Refused: invalid settings {'x_accel': -1.0}",
    )
    # A typo for 300 must not become the canvas.
    ok, message = supervisor.write_controller_settings({"x_travel": 3000.0})
    assert not ok and "more than 10% over the board's 255 mm" in message
    assert board["/axes/x/max_travel_mm"] == 255.0


def test_every_probe_carries_the_last_known_work_offset(tmp_path: Path) -> None:
    """The bar read ZERO — forever: WCO is in only one status report in ~10."""
    from types import SimpleNamespace  # noqa: PLC0415

    asked: list[str] = []

    class G54Transport(DryTransport):
        def send_commands(self, commands, **_kwargs):  # type: ignore[no-untyped-def]
            asked.extend(commands)
            return SimpleNamespace(ok=True, message="[G54:235.000,0.000,0.000]\nok")

    supervisor, _ = _supervisor_with_transport(tmp_path, G54Transport)

    def probe(wco):  # type: ignore[no-untyped-def]
        return SimpleNamespace(controller=SimpleNamespace(work_offset=wco))

    first = probe(None)
    supervisor._fill_work_offset(first)
    second = probe(None)
    supervisor._fill_work_offset(second)
    assert first.controller.work_offset == second.controller.work_offset == (235.0, 0.0, 0.0)
    assert asked == ["$#"]  # read once, then kept
    reported = probe((55.0, 0.0, 0.0))
    supervisor._fill_work_offset(reported)
    later = probe(None)
    supervisor._fill_work_offset(later)
    assert later.controller.work_offset == (55.0, 0.0, 0.0)


def test_a_probe_mid_print_never_asks_the_board_for_g54(tmp_path: Path) -> None:
    """The stream owns the board's one socket; the bar's live position must not send `$#` into it."""
    from types import SimpleNamespace  # noqa: PLC0415

    asked: list[str] = []

    class G54Transport(DryTransport):
        def send_commands(self, commands, **_kwargs):  # type: ignore[no-untyped-def]
            asked.extend(commands)
            return SimpleNamespace(ok=True, message="[G54:1.000,2.000,0.000]\nok")

    supervisor, _ = _supervisor_with_transport(tmp_path, G54Transport)
    supervisor.is_printing = lambda: True  # type: ignore[method-assign]
    probe = SimpleNamespace(controller=SimpleNamespace(work_offset=None))
    supervisor._fill_work_offset(probe)
    assert asked == [] and probe.controller.work_offset is None


def _gcode_file(tmp_path: Path) -> Path:
    path = tmp_path / "sheet.gcode"
    path.write_text("G0 X1 Y1\nG1 X2 Y2\n", encoding="utf-8")
    return path


def test_a_failed_print_lifts_the_pen(tmp_path: Path) -> None:
    """A WiFi timeout mid-stroke left the pen soaking the paper until someone came back."""
    from nejedraw_common.models import ComponentStatus  # noqa: PLC0415

    class DropsMidStroke(DryTransport):
        def send(self, **_kwargs):  # type: ignore[no-untyped-def]
            raise RuntimeError("Timed out waiting for ok after G1 X2 Y2")

    supervisor, transport = _supervisor_with_transport(tmp_path, DropsMidStroke)
    supervisor.runtime_store.save_plotter_config(PlotterRuntimeConfig(use_z_servo=True, z_up_mm=0.0))

    state = supervisor.print_gcode_file(_gcode_file(tmp_path), label="job", gui_settings=GuiSettings(), preflight=False)

    assert state.status == ComponentStatus.ERROR
    assert "G0 Z0.000" in transport.commands


def test_a_second_print_is_refused_while_one_runs(tmp_path: Path) -> None:
    """Double PRINT, or PRINT in two tabs: the second wrote ERROR over the live print."""
    nested: list = []

    class StartsAnother(DryTransport):
        def send(self, *, sheet_id, **_kwargs):  # type: ignore[no-untyped-def]
            nested.append(
                supervisor.print_gcode_file(
                    _gcode_file(tmp_path), label="again", gui_settings=GuiSettings(), preflight=False
                )
            )
            return self.settings.spool_root / f"{sheet_id}.gcode"

    supervisor, _ = _supervisor_with_transport(tmp_path, StartsAnother)
    supervisor.print_gcode_file(_gcode_file(tmp_path), label="first", gui_settings=GuiSettings(), preflight=False)

    assert "already running" in nested[0].message


def test_stop_pressed_before_streaming_cancels_the_print(tmp_path: Path) -> None:
    """STOP during SVG generation was wiped just before the first line went out."""
    from nejedraw_common.models import ComponentStatus  # noqa: PLC0415

    streamed: list[str] = []

    class Records(DryTransport):
        def send(self, *, gcode, sheet_id, **_kwargs):  # type: ignore[no-untyped-def]
            streamed.append(gcode)
            return self.settings.spool_root / f"{sheet_id}.gcode"

    supervisor, _ = _supervisor_with_transport(tmp_path, Records)

    def preflight_then_stop(*_a, **_k):  # type: ignore[no-untyped-def]
        supervisor.stop_print()

    supervisor._print_preflight = preflight_then_stop  # type: ignore[method-assign]
    state = supervisor.print_gcode_file(_gcode_file(tmp_path), label="job", gui_settings=GuiSettings())

    assert streamed == []
    assert state.status == ComponentStatus.STOPPED and "cancelled" in state.message
    assert supervisor.print_stop_requested()


def test_a_move_with_its_own_stop_leaves_the_paused_print_alone(tmp_path: Path) -> None:
    """Pause, trace the frame: finishing "frame home" deleted the resume point."""

    class Finishes(DryTransport):
        def send(self, *, sheet_id, **_kwargs):  # type: ignore[no-untyped-def]
            return self.settings.spool_root / f"{sheet_id}.gcode"

    supervisor, _ = _supervisor_with_transport(tmp_path, Finishes)
    supervisor.paused_print_path.parent.mkdir(parents=True, exist_ok=True)
    supervisor.paused_print_path.write_text('{"sheet_id": "job", "sent": 2}', encoding="utf-8")

    supervisor.print_gcode_file(
        _gcode_file(tmp_path),
        label="frame home",
        gui_settings=GuiSettings(),
        preflight=False,
        should_stop=lambda: False,
    )

    assert supervisor.paused_print_path.exists()


def test_resume_puts_an_m3_pen_back_down_after_the_travel() -> None:
    """A non-servo pen is M3/M5: resuming mid-stroke drew the rest of it in the air."""
    from neje_oracle.app.supervisor import resume_gcode  # noqa: PLC0415

    gcode = "G21\nG90\nM5\nG0 X10 Y20\nM3 S15\nG1 X11 Y21 F3000\nG1 X12 Y22\nM5\n"
    lines = resume_gcode(gcode, 6, GuiSettings()).splitlines()

    assert lines[1:] == ["G21", "G90", "M5", "G0 X11.000 Y21.000", "M3 S15", "G1 F3000.00", "G1 X12 Y22", "M5"]
    assert "M3 S15" not in resume_gcode(gcode, 3, GuiSettings()).splitlines()[:5]  # pen was up: stays up


def test_cancel_print_forgets_the_resume_point(tmp_path: Path) -> None:
    """Audit 2026-12-10 F-018: a stopped print could only be resumed, never abandoned."""
    supervisor, _ = _supervisor_with_transport(tmp_path, DryTransport)
    supervisor.paused_print_path.parent.mkdir(parents=True, exist_ok=True)
    supervisor.paused_print_path.write_text('{"sent": 5, "total": 9}', encoding="utf-8")
    assert supervisor.paused_print() is not None

    state = supervisor.discard_paused_print()  # the GUI's blocking runner needs a result back

    assert supervisor.paused_print() is None
    assert state.message == "Paused print cancelled"


_LIFTING = """G21
G90
G0 Z0.000
G0 X1.000 Y1.000
G1 Z-12.500 F1500.00
G1 X5.000 Y1.000
G0 Z0.000
G0 X0 Y0
"""


def test_live_pen_up_follows_the_height_as_each_lift_is_sent() -> None:
    """Lifts are about half of the plot time, and their height was fixed in the file: finding the
    lowest one that clears the paper cost a whole drawing per try."""
    height: dict[str, float | None] = {"mm": 0.0}
    rewrite = live_pen_up(_LIFTING, lambda: height["mm"])
    assert rewrite is not None

    assert rewrite("G0 Z0.000") == "G0 Z0.000"
    height["mm"] = -3.7
    assert rewrite("G0 Z0.000") == "G0 Z-3.700"
    # Only the lift: the stroke's own depth and feed, and every XY move, go out as written.
    assert rewrite("G1 Z-12.500 F1500.00") == "G1 Z-12.500 F1500.00"
    assert rewrite("G0 X1.000 Y1.000") == "G0 X1.000 Y1.000"
    # A resumed print opens with a lift at the height set by then; the file's own lift is still
    # the common one and still follows.
    resumed = live_pen_up("G0 Z-3.700\n" + _LIFTING, lambda: -5.0)
    assert resumed is not None and resumed("G0 Z0.000") == "G0 Z-5.000"


def test_live_pen_up_never_writes_a_lift_that_is_not_one() -> None:
    for height in (-12.5, -20.0, 1.0, None):  # at the paper, through it, above the axis, nothing streaming
        rewrite = live_pen_up(_LIFTING, lambda height=height: height)
        assert rewrite is not None and rewrite("G0 Z0.000") == "G0 Z0.000", height
    assert live_pen_up("G21\nM3 S1000\nG1 X5 Y5 F1000\nM5\n", lambda: -3.0) is None, "an M3/M5 pen has no height"


def test_a_drawing_streams_with_the_live_lift_and_a_calibration_sheet_does_not(tmp_path: Path) -> None:
    supervisor, transport = _supervisor_with_transport(tmp_path, DryTransport)
    supervisor.runtime_store.save_plotter_readiness(
        PlotterReadinessState(work_zero_set=True, plotter_ready=True, message="ready")
    )
    settings = GuiSettings(system_mode=SystemMode.TEST.value, sheet_width_mm=200, sheet_height_mm=120)
    svg = "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><path d='M10,10 L90,90' stroke='black' fill='none'/></svg>"

    state = supervisor.print_uploaded_svg(settings, svg_bytes=svg.encode("utf-8"), original_name="lift.svg")

    assert state.status == ComponentStatus.STOPPED
    assert transport.rewrite is not None, "a drawing's lifts follow the setting"
    assert supervisor.pen_up_mm is None, "nothing is streaming any more: the lift buttons go quiet"

    sheet = tmp_path / "ladder.gcode"
    sheet.write_text(_LIFTING, encoding="utf-8")
    supervisor.print_gcode_file(sheet, label="ladder", gui_settings=settings, preflight=False)
    assert transport.rewrite is None, "a calibration sheet varies its Z on purpose"
