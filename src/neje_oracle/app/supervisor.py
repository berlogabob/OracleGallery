from __future__ import annotations

import ipaddress
import re
import subprocess
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import httpx

from plotter_core.fluidnc.transport import (
    FluidNCTransport,
)
from plotter_core.machine import (  # noqa: F401 -- re-exported: tests and scripts import these from here
    FLUIDNC_ERROR_HELP,
    MachineService,
    _enrich_fluidnc_error,
    resume_gcode,
    travel_problem,
)

from ..blocks.firebase.repository import FirebaseRemoteRepository
from ..blocks.plotter.daemon import PlotterDaemon
from ..shared.config import FirebaseSettings, OracleSupervisorSettings, PlotterSettings, UploaderSettings
from ..shared.gui_settings import GuiSettings
from ..shared.logging import append_log
from ..shared.models import (
    ComponentState,
    ComponentStatus,
    PlotJobLease,
    PlotStatus,
    PlotterControlState,
    PlotterReadinessState,
    PlotterRuntimeConfig,
    SystemCheckLevel,
    SystemCheckResult,
    SystemMode,
)
from ..shared.modes import mode_to_control
from ..shared.store import OracleRuntimeStore, PlotterStore
from .system_checks import SystemCheckService


class _LocalOnlyPlotterRemote(FirebaseRemoteRepository):
    def __init__(self) -> None:
        pass

    def claim_next_plot_job(
        self,
        consumer_id: str,
        *,
        run_started_at: datetime | None = None,
        allowed_origins: set[str] | list[str] | tuple[str, ...] | None = None,
    ) -> PlotJobLease | None:
        return None

    def requeue_stale_plot_jobs(self, *, stale_after: timedelta, now: datetime | None = None) -> list[str]:
        # No Firestore behind this stand-in, so there is nothing to recover.
        return []

    def update_plot_job(
        self,
        session_id: str,
        status: PlotStatus,
        *,
        sheet_id: str = "",
        sheet_index: int | None = None,
        error: str = "",
    ) -> None:
        return None

    def download_asset(self, storage_path: str, destination: Path) -> None:
        raise RuntimeError("Local-only plotter remote cannot download Firebase assets")


class SupervisorService(MachineService):
    def __init__(
        self,
        *,
        settings: OracleSupervisorSettings | None = None,
        plotter_settings: PlotterSettings | None = None,
        uploader_settings: UploaderSettings | None = None,
        firebase_settings: FirebaseSettings | None = None,
        runtime_store: OracleRuntimeStore | None = None,
        remote_factory: Callable[[], FirebaseRemoteRepository] | None = None,
        transport_factory: Callable[[PlotterSettings], FluidNCTransport] | None = None,
    ) -> None:
        self.settings = settings or OracleSupervisorSettings()
        self.uploader_settings = uploader_settings or UploaderSettings()
        self.firebase_settings = firebase_settings or FirebaseSettings()
        self.runtime_store = runtime_store or OracleRuntimeStore(self.settings.runtime_db_path)
        self.plotter_settings = self._apply_saved_fluidnc_endpoint(plotter_settings or PlotterSettings())
        self.remote_factory = remote_factory or (lambda: FirebaseRemoteRepository(self.firebase_settings))
        self.transport_factory = transport_factory or (lambda resolved_settings: FluidNCTransport(resolved_settings))
        self._plotter_daemon: PlotterDaemon | None = None
        self._plotter_thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def start_system(self, config: PlotterRuntimeConfig) -> dict[str, ComponentState]:
        self.runtime_store.save_plotter_config(config)
        self.runtime_store.save_print_control(
            PlotterControlState(
                print_enabled=False, operator_paused=True, run_mode=config.run_mode, dry_run=config.dry_run
            )
        )
        append_log("system", "Start system requested", settings=self.settings)
        self.reset_run_baseline()
        self.runtime_store.set_component(
            "system", ComponentStatus.STARTING, message="Starting supervised system", started=True
        )
        firebase_state = self.check_firebase()
        macmini_state = self.check_macmini_agent()
        if macmini_state.status != ComponentStatus.OFFLINE:
            macmini_state = self.start_macmini_uploader()
        fluidnc_state = self.check_fluidnc()
        plotter_state = self.start_plotter(config)
        queue_state = self.runtime_store.load_component_state("queue")
        if queue_state.status != ComponentStatus.WARNING:
            self.runtime_store.set_component("queue", ComponentStatus.RUNNING, message="Queue transport via Firebase")
        self.runtime_store.set_component("print", ComponentStatus.STOPPED, message="Print disabled until START PRINT")
        component_states = {
            "firebase": firebase_state,
            "macmini_uploader": macmini_state,
            "fluidnc": fluidnc_state,
            "plotter": plotter_state,
        }
        if plotter_state.status == ComponentStatus.ERROR:
            self.runtime_store.set_component(
                "system",
                ComponentStatus.ERROR,
                message="Supervisor started with plotter error",
                last_error=plotter_state.last_error,
            )
        elif any(
            state.status in {ComponentStatus.ERROR, ComponentStatus.WARNING, ComponentStatus.OFFLINE}
            for state in component_states.values()
        ):
            self.runtime_store.set_component(
                "system", ComponentStatus.WARNING, message="Supervisor running with warnings", heartbeat=True
            )
        else:
            self.runtime_store.set_component(
                "system", ComponentStatus.RUNNING, message="Supervisor is running", heartbeat=True
            )
        return self.refresh_all_status()

    def stop_system(self) -> dict[str, ComponentState]:
        append_log("system", "Stop system requested", level="warning", settings=self.settings)
        self.stop_plotter()
        self.stop_macmini_uploader()
        self.runtime_store.save_print_control(PlotterControlState(print_enabled=False, operator_paused=True))
        self.runtime_store.save_plotter_readiness(PlotterReadinessState(message="System stopped"))
        self.runtime_store.set_component("live_generator", ComponentStatus.STOPPED, message="Live generation stopped")
        self.runtime_store.set_component("queue", ComponentStatus.STOPPED, message="Queue stopped with system")
        self.runtime_store.set_component("print", ComponentStatus.STOPPED, message="Print stopped by operator")
        self.runtime_store.set_component("system", ComponentStatus.STOPPED, message="System stopped by operator")
        return self.refresh_all_status()

    def reset_run_baseline(self) -> ComponentState:
        started_at = datetime.now(tz=UTC)
        self.runtime_store.save_run_started_at(started_at)
        # A new run is a queue boundary, not a machine one: G54 lives in controller flash,
        # so work zero and any homing requirement carry over instead of resetting.
        previous = self.runtime_store.load_plotter_readiness()
        self.runtime_store.save_plotter_readiness(
            PlotterReadinessState(
                work_zero_set=previous.work_zero_set,
                plotter_ready=previous.plotter_ready,
                homing_required=previous.homing_required,
                message="New run baseline created",
            )
        )
        skipped = 0
        try:
            skipped = self.remote_factory().skip_pending_before(started_at)
        except Exception as exc:  # noqa: BLE001
            append_log("queue", f"Baseline skip unavailable: {exc}", level="warning", settings=self.settings)
            return self.runtime_store.set_component(
                "queue",
                ComponentStatus.WARNING,
                message=f"Run baseline set; old Firebase jobs not skipped: {exc}",
                last_error=str(exc),
            )
        append_log(
            "queue",
            f"Run baseline set at {started_at.isoformat()}; skipped {skipped} old pending job(s)",
            settings=self.settings,
        )
        return self.runtime_store.set_component(
            "queue", ComponentStatus.RUNNING, message=f"Run baseline set; skipped {skipped} old job(s)", heartbeat=True
        )

    def set_system_mode(self, mode: SystemMode) -> ComponentState:
        mode = SystemMode(mode)
        self.runtime_store.save_system_mode(mode)
        control = mode_to_control(mode, print_enabled=False)
        self.runtime_store.save_print_control(control)
        PlotterStore(self.plotter_settings.db_path).save_control_state(control)
        append_log("system", f"System mode changed to {mode.value}", settings=self.settings)
        return self.runtime_store.set_component("system", ComponentStatus.STOPPED, message=f"Mode set to {mode.value}")

    def run_system_check(self, gui_settings: GuiSettings) -> SystemCheckResult:
        mode = gui_settings.mode
        append_log("checks", f"System check started for {mode.value}", settings=self.settings)
        service = SystemCheckService(
            supervisor_settings=self.settings,
            plotter_settings=self.plotter_settings,
            uploader_settings=self.uploader_settings,
            firebase_settings=self.firebase_settings,
            fluidnc_checker=self._system_check_fluidnc,
            work_offset_provider=self._current_work_offset,
            board_identity_provider=self._live_board_identity,
            on_fallback_config=self._record_fallback_config,
        )
        result = service.run(mode=mode, gui_settings=gui_settings)
        # FluidNC skips config.yaml for exactly one boot after a panic; a $Bye restart boots
        # the real config again. The machine runs unattended, so it must heal itself instead
        # of waiting for someone to walk over and power-cycle it. One attempt only: if the
        # restart does not clear the fallback, the original CRITICAL check (with its
        # power-cycle advice) stands and printing stays blocked.
        fallen_back = any(check.detail.get("fallback_config") for check in result.checks)
        if fallen_back and self.recover_fallback_config():
            result = service.run(mode=mode, gui_settings=gui_settings)
        self.runtime_store.save_system_check_result(result)
        status = ComponentStatus.RUNNING
        level = "info"
        if result.status == SystemCheckLevel.WARNING:
            status = ComponentStatus.WARNING
            level = "warning"
        elif result.status == SystemCheckLevel.CRITICAL:
            status = ComponentStatus.ERROR
            level = "error"
        critical_count = sum(1 for check in result.checks if check.level == SystemCheckLevel.CRITICAL)
        warning_count = sum(1 for check in result.checks if check.level == SystemCheckLevel.WARNING)
        ok_count = sum(1 for check in result.checks if check.level == SystemCheckLevel.OK)
        message = (
            f"System check {result.status.value}: {critical_count} critical, {warning_count} warning, {ok_count} ok"
        )
        append_log("checks", message, level=level, settings=self.settings)
        for check in result.checks:
            append_log(
                "checks",
                f"{check.level.value}: {check.name}: {check.message}",
                level=check.level.value if check.level != SystemCheckLevel.OK else "info",
                settings=self.settings,
            )
        self.runtime_store.set_component("checks", status, message=message, heartbeat=True)
        return result

    def start_print(self, gui_settings: GuiSettings) -> ComponentState:
        gui_settings.apply_system_mode()
        mode = gui_settings.mode
        control = mode_to_control(mode, print_enabled=True)
        system_check = self.run_system_check(gui_settings)
        if system_check.has_critical:
            message = self._system_check_block_message(system_check, "START PRINT")
            append_log("plotter", f"Start print blocked: {message}", level="warning", settings=self.settings)
            return self.runtime_store.set_component("print", ComponentStatus.WARNING, message=message)
        readiness = self.runtime_store.load_plotter_readiness()
        if not readiness.work_zero_set:
            append_log("plotter", "Start print blocked: work zero is not set", level="warning", settings=self.settings)
            return self.runtime_store.set_component(
                "print", ComponentStatus.WARNING, message="Set work zero before START PRINT"
            )
        if readiness.homing_required:
            # The controller alarmed since the last home, so its position is not trustworthy
            # even if it now reports Idle -- $X clears an alarm without restoring reference.
            append_log(
                "plotter", "Start print blocked: homing required after alarm", level="warning", settings=self.settings
            )
            return self.runtime_store.set_component(
                "print",
                ComponentStatus.WARNING,
                message="Controller alarmed since the last homing cycle; HOME ALL before START PRINT",
            )
        if not control.dry_run:
            fluidnc_state = self.check_fluidnc()
            if fluidnc_state.status != ComponentStatus.RUNNING:
                append_log(
                    "plotter", "Start print blocked: FluidNC not Idle/online", level="warning", settings=self.settings
                )
                return self.runtime_store.set_component(
                    "print", ComponentStatus.WARNING, message="FluidNC must be online and Idle before plotter motion"
                )
        self.runtime_store.save_print_control(control)
        PlotterStore(self.plotter_settings.db_path).save_control_state(control)
        append_log(
            "plotter",
            f"Print enabled in {mode.value}",
            level="warning" if not control.dry_run else "info",
            settings=self.settings,
        )
        return self.runtime_store.set_component(
            "print", ComponentStatus.RUNNING, message=f"Print enabled: {mode.value}", heartbeat=True
        )

    def start_plotter(self, config: PlotterRuntimeConfig | None = None) -> ComponentState:
        with self._lock:
            if self._plotter_thread and self._plotter_thread.is_alive():
                return self.runtime_store.set_component(
                    "plotter", ComponentStatus.RUNNING, message="Plotter already running", heartbeat=True
                )
            if config is not None:
                self.runtime_store.save_plotter_config(config)
            self.runtime_store.set_component(
                "plotter", ComponentStatus.STARTING, message="Starting local plotter daemon", started=True
            )
            try:
                plotter_store = PlotterStore(self.plotter_settings.db_path)
                remote = self._create_plotter_remote(config)
                transport = self.transport_factory(self.plotter_settings)
                self._plotter_daemon = PlotterDaemon(
                    self.plotter_settings,
                    plotter_store,
                    remote,
                    transport,
                    oracle_store=self.runtime_store,
                )
                self._plotter_thread = threading.Thread(target=self._plotter_daemon.run_forever, daemon=True)
                self._plotter_thread.start()
            except Exception as exc:  # noqa: BLE001
                return self.runtime_store.set_component(
                    "plotter", ComponentStatus.ERROR, message="Plotter failed to start", last_error=str(exc)
                )
        return self.runtime_store.set_component(
            "plotter", ComponentStatus.RUNNING, message="Local plotter daemon running", heartbeat=True
        )

    def _create_plotter_remote(self, config: PlotterRuntimeConfig | None) -> FirebaseRemoteRepository:
        try:
            return self.remote_factory()
        except Exception as exc:
            local_only_allowed = config is None or config.dry_run or config.run_mode == "test"
            if not local_only_allowed:
                raise
            append_log(
                "queue",
                f"Firebase unavailable; plotter daemon will use local idle symbols only: {exc}",
                level="warning",
                settings=self.settings,
            )
            self.runtime_store.set_component(
                "queue",
                ComponentStatus.WARNING,
                message="Firebase unavailable; using local idle symbols only",
                last_error=str(exc),
                heartbeat=True,
            )
            return _LocalOnlyPlotterRemote()

    def stop_plotter(self) -> ComponentState:
        with self._lock:
            daemon = self._plotter_daemon
            thread = self._plotter_thread
            if daemon is not None:
                daemon.stop()
            if thread is not None:
                thread.join(timeout=5.0)
                if thread.is_alive():
                    return self.runtime_store.set_component(
                        "plotter",
                        ComponentStatus.WARNING,
                        message="Stop requested; daemon still finishing current motion",
                    )
            self._plotter_daemon = None
            self._plotter_thread = None
        return self.runtime_store.set_component(
            "plotter", ComponentStatus.STOPPED, message="Local plotter daemon stopped"
        )

    def check_firebase(self) -> ComponentState:
        firebase = self.firebase_settings
        if not firebase.enabled:
            append_log("system", "Firebase is not configured", level="warning", settings=self.settings)
            return self.runtime_store.set_component(
                "firebase", ComponentStatus.WARNING, message="Firebase is not configured"
            )
        append_log("system", f"Firebase configured: {firebase.project_id}", settings=self.settings)
        return self.runtime_store.set_component(
            "firebase", ComponentStatus.RUNNING, message=f"Configured: {firebase.project_id}", heartbeat=True
        )

    def check_macmini_agent(self) -> ComponentState:
        agent_url = self._macmini_agent_url()
        if not agent_url:
            return self.runtime_store.set_component(
                "macmini_uploader", ComponentStatus.OFFLINE, message="NEJE_MACMINI_AGENT_URL is not set"
            )
        try:
            payload = httpx.get(
                f"{agent_url.rstrip('/')}/status",
                timeout=self.settings.macmini_agent_timeout_seconds,
                trust_env=False,
            ).json()
        except Exception as exc:  # noqa: BLE001
            append_log("uploader", f"Mac mini uploader offline: {exc}", level="warning", settings=self.settings)
            return self.runtime_store.set_component(
                "macmini_uploader",
                ComponentStatus.OFFLINE,
                message="Mac mini uploader agent offline",
                last_error=str(exc),
            )
        status = ComponentStatus.RUNNING if payload.get("running") else ComponentStatus.STOPPED
        message = str(payload.get("message") or payload.get("status") or "Mac mini uploader agent reachable")
        append_log("uploader", f"Mac mini uploader status: {message}", settings=self.settings)
        return self.runtime_store.set_component("macmini_uploader", status, message=message, heartbeat=True)

    def start_macmini_uploader(self) -> ComponentState:
        return self._post_macmini_control("start")

    def stop_macmini_uploader(self) -> ComponentState:
        return self._post_macmini_control("stop")

    def restart_macmini_uploader(self) -> ComponentState:
        return self._post_macmini_control("restart")

    def scan_macmini_once(self) -> ComponentState:
        agent_url = self._macmini_agent_url()
        if not agent_url:
            discovered = self.discover_macmini_uploader()
            if discovered.status == ComponentStatus.OFFLINE:
                return discovered
            agent_url = self._macmini_agent_url()
        if not agent_url:
            return self.runtime_store.set_component(
                "macmini_uploader", ComponentStatus.OFFLINE, message="Mac mini uploader was not found"
            )
        try:
            payload = httpx.post(
                f"{agent_url.rstrip('/')}/scan-once",
                timeout=self.settings.macmini_agent_timeout_seconds,
                trust_env=False,
            ).json()
        except Exception as exc:  # noqa: BLE001
            append_log(
                "uploader",
                f"Mac mini scan failed: {exc}; trying LAN discovery",
                level="warning",
                settings=self.settings,
            )
            discovered = self.discover_macmini_uploader()
            agent_url = self._macmini_agent_url()
            if discovered.status == ComponentStatus.OFFLINE or not agent_url:
                return self.runtime_store.set_component(
                    "macmini_uploader",
                    ComponentStatus.OFFLINE,
                    message="Mac mini scan failed and discovery found no uploader",
                    last_error=str(exc),
                )
            try:
                payload = httpx.post(
                    f"{agent_url.rstrip('/')}/scan-once",
                    timeout=self.settings.macmini_agent_timeout_seconds,
                    trust_env=False,
                ).json()
            except Exception as retry_exc:  # noqa: BLE001
                append_log(
                    "uploader", f"Mac mini scan retry failed: {retry_exc}", level="warning", settings=self.settings
                )
                return self.runtime_store.set_component(
                    "macmini_uploader",
                    ComponentStatus.OFFLINE,
                    message="Mac mini scan failed",
                    last_error=str(retry_exc),
                )
        append_log(
            "uploader", f"Mac mini scan imported {len(payload.get('imported', []))} session(s)", settings=self.settings
        )
        return self.runtime_store.set_component(
            "macmini_uploader",
            ComponentStatus.RUNNING,
            message=f"Scan imported {len(payload.get('imported', []))} session(s)",
            heartbeat=True,
        )

    def discover_macmini_uploader(self) -> ComponentState:
        candidates = _candidate_macmini_agent_urls(self._macmini_agent_url())
        append_log(
            "uploader",
            f"Scanning LAN for Mac mini uploader across {len(candidates)} candidate host(s)",
            settings=self.settings,
        )
        discovered_url = _discover_uploader_url(candidates, timeout_seconds=0.25)
        if not discovered_url:
            return self.runtime_store.set_component(
                "macmini_uploader",
                ComponentStatus.OFFLINE,
                message="No Mac mini uploader found on this LAN",
                last_error="No /health response on port 8790",
            )
        self.runtime_store.save_json(
            "macmini_agent",
            {
                "url": discovered_url,
                "updated_at": datetime.now(tz=UTC).isoformat(),
            },
        )
        append_log("uploader", f"Discovered Mac mini uploader: {discovered_url}", settings=self.settings)
        return self.runtime_store.set_component(
            "macmini_uploader",
            ComponentStatus.STOPPED,
            message=f"Discovered uploader at {discovered_url}",
            heartbeat=True,
        )

    # Thermal printer control. ponytail: still shells out to printer_connect.py — this just
    # relocates the existing subprocess behind the supervisor so the GUI has one facade. Inline
    # the BLE/ESP32 path only if the subprocess boundary ever actually hurts.
    _THERMAL_REPO_ROOT = Path(__file__).resolve().parents[3]

    def save_thermal_printer_url(self, url: str) -> None:
        self.runtime_store.save_json("thermal_printer", {"url": url.strip()})

    def _run_thermal(
        self, action: str, *, esp32_url: str = "", extra_args: tuple[str, ...] = (), timeout: float = 90.0
    ) -> tuple[bool, str]:
        script = self._THERMAL_REPO_ROOT / "ESP32-BTN_Printer" / "tools" / "printer_connect.py"
        url_args = ["--esp32", esp32_url] if esp32_url.strip() else []
        command = [sys.executable, str(script), action, *url_args, *extra_args]
        try:
            result = subprocess.run(
                command, cwd=self._THERMAL_REPO_ROOT, text=True, capture_output=True, timeout=timeout, check=False
            )
        except Exception as exc:  # noqa: BLE001
            return False, str(exc)
        output = (result.stdout + "\n" + result.stderr).strip()
        return result.returncode == 0, output

    def thermal_status(self, *, esp32_url: str = "") -> tuple[bool, str]:
        return self._run_thermal("status", esp32_url=esp32_url, timeout=20.0)

    def thermal_connect(self, *, esp32_url: str = "") -> tuple[bool, str]:
        return self._run_thermal("connect", esp32_url=esp32_url, timeout=45.0)

    def thermal_test(self, *, message: str = "ORACLE THERMAL TEST", esp32_url: str = "") -> tuple[bool, str]:
        return self._run_thermal("test", esp32_url=esp32_url, extra_args=("--message", message), timeout=60.0)

    def thermal_print_receipt(self, session_dir: Path, *, esp32_url: str = "") -> tuple[bool, str]:
        preview_png = self._THERMAL_REPO_ROOT / "reports" / f"{session_dir.name}_thermal_preview.png"
        return self._run_thermal(
            "receipt",
            esp32_url=esp32_url,
            extra_args=(str(session_dir), "--preview-png", str(preview_png)),
            timeout=120.0,
        )

    def latest_receipt_session_dir(self) -> Path | None:
        session_root = self._THERMAL_REPO_ROOT / "assets" / "sessions"
        if not session_root.exists():
            return None
        candidates = [path for path in session_root.iterdir() if path.is_dir() and any(path.glob("*_receipt.txt"))]
        return max(candidates, key=lambda path: path.stat().st_mtime) if candidates else None

    def refresh_all_status(self) -> dict[str, ComponentState]:
        states = self.runtime_store.load_all_component_states()
        for name in (
            "system",
            "macmini_uploader",
            "firebase",
            "plotter",
            "fluidnc",
            "queue",
            "print",
            "ready",
            "live_generator",
        ):
            states.setdefault(name, self.runtime_store.load_component_state(name))
        if (
            self._plotter_thread
            and self._plotter_thread.is_alive()
            and states["plotter"].status not in (ComponentStatus.ERROR, ComponentStatus.WARNING)
        ):
            states["plotter"] = self.runtime_store.set_component(
                "plotter",
                ComponentStatus.RUNNING,
                message=states["plotter"].message or "Local plotter daemon running",
                heartbeat=True,
            )
        return states

    def _post_macmini_control(self, action: str) -> ComponentState:
        agent_url = self._macmini_agent_url()
        if not agent_url:
            if action in {"start", "restart"}:
                discovered = self.discover_macmini_uploader()
                agent_url = self._macmini_agent_url()
                if discovered.status != ComponentStatus.OFFLINE and agent_url:
                    return self._post_macmini_control(action)
            return self.runtime_store.set_component(
                "macmini_uploader", ComponentStatus.OFFLINE, message="NEJE_MACMINI_AGENT_URL is not set"
            )
        try:
            payload = httpx.post(
                f"{agent_url.rstrip('/')}/control/{action}",
                timeout=self.settings.macmini_agent_timeout_seconds,
                trust_env=False,
            ).json()
        except Exception as exc:  # noqa: BLE001
            append_log("uploader", f"Mac mini uploader {action} failed: {exc}", level="warning", settings=self.settings)
            return self.runtime_store.set_component(
                "macmini_uploader",
                ComponentStatus.OFFLINE,
                message=f"Mac mini uploader {action} failed",
                last_error=str(exc),
            )
        running = bool(payload.get("running", action != "stop"))
        append_log("uploader", f"Mac mini uploader {action}: {payload.get('message', '')}", settings=self.settings)
        return self.runtime_store.set_component(
            "macmini_uploader",
            ComponentStatus.RUNNING if running else ComponentStatus.STOPPED,
            message=str(payload.get("message") or f"Mac mini uploader {action}"),
            heartbeat=True,
        )

    def _macmini_agent_url(self) -> str:
        saved = str(self.runtime_store.load_json("macmini_agent", {}).get("url") or "").strip()
        return saved or self.settings.macmini_agent_url


def _candidate_macmini_agent_urls(configured_url: str = "") -> list[str]:
    urls: list[str] = []
    if configured_url:
        urls.append(configured_url.rstrip("/"))
    for host in _candidate_lan_hosts():
        urls.append(f"http://{host}:8790")
    seen: set[str] = set()
    unique: list[str] = []
    for url in urls:
        if url not in seen:
            unique.append(url)
            seen.add(url)
    return unique


def _candidate_lan_hosts() -> list[str]:
    hosts: set[str] = set()
    for address in _local_ipv4_addresses():
        network = ipaddress.ip_network(f"{address}/24", strict=False)
        hosts.update(str(host) for host in network.hosts())
    hosts.discard("127.0.0.1")
    return sorted(hosts, key=lambda value: tuple(int(part) for part in value.split(".")))


def _local_ipv4_addresses() -> list[str]:
    try:
        output = subprocess.run(["ifconfig"], capture_output=True, text=True, check=False).stdout
    except OSError:
        output = ""
    addresses: list[str] = []
    for match in re.finditer(r"\binet\s+(\d+\.\d+\.\d+\.\d+)\b", output):
        address = match.group(1)
        if address.startswith(("127.", "169.254.")):
            continue
        addresses.append(address)
    return sorted(set(addresses), key=lambda value: tuple(int(part) for part in value.split(".")))


def _discover_uploader_url(candidate_urls: list[str], *, timeout_seconds: float) -> str:
    if not candidate_urls:
        return ""
    with ThreadPoolExecutor(max_workers=min(64, len(candidate_urls))) as executor:
        futures = {
            executor.submit(_probe_uploader_url, url, timeout_seconds=timeout_seconds): url for url in candidate_urls
        }
        for future in as_completed(futures):
            if future.result():
                return futures[future]
    return ""


def _probe_uploader_url(url: str, *, timeout_seconds: float) -> bool:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    try:
        payload = httpx.get(f"{url.rstrip('/')}/health", timeout=timeout_seconds, trust_env=False).json()
    except Exception:  # noqa: BLE001
        return False
    service = str(payload.get("service", ""))
    return service in {"standalone-macmini-uploader", "neje-uploader-agent"}


OracleSupervisor = SupervisorService
