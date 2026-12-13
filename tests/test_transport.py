from __future__ import annotations

import os
import socket
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from nejedraw_common.config import PlotterSettings
from nejedraw_common.models import FluidNCCommandResult, FluidNCProbeResult, FluidNCState
from plotter_core.fluidnc.transport import (
    RX_BUFFER,
    FluidNCTransport,
    discover_fluidnc,
    parse_status_response,
    settings_for_fluidnc_host,
)


class FakeFluidNCServer:
    def __init__(
        self,
        *,
        error_command: str = "",
        suppress_ok_command: str = "",
        close_command: str = "",
        status_states: list[str] | None = None,
    ) -> None:
        self.error_command = error_command
        self.suppress_ok_command = suppress_ok_command
        self.close_command = close_command
        self.status_states = status_states or ["Idle"]
        self.status_queries = 0
        self._status_lock = threading.Lock()
        self.commands: list[str] = []
        self.realtime: list[bytes] = []
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self.host = "127.0.0.1"
        self.port = 0

    def __enter__(self) -> FakeFluidNCServer:
        self._thread.start()
        assert self._ready.wait(timeout=2)
        return self

    def __exit__(self, *args: object) -> None:
        self._stop.set()
        try:
            with socket.create_connection((self.host, self.port), timeout=0.2):
                pass
        except OSError:
            pass
        self._thread.join(timeout=2)

    def _run(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind((self.host, 0))
            server.listen()
            server.settimeout(0.2)
            self.port = int(server.getsockname()[1])
            self._ready.set()
            while not self._stop.is_set():
                try:
                    conn, _ = server.accept()
                except TimeoutError:
                    continue
                threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(0.2)
            buffer = b""
            while not self._stop.is_set():
                try:
                    data = conn.recv(1024)
                except TimeoutError:
                    continue
                if not data:
                    break
                if b"!" in data:
                    self.realtime.append(b"!")
                if b"~" in data:
                    self.realtime.append(b"~")
                if b"\x18" in data:
                    self.realtime.append(b"\x18")
                while b"?" in data:
                    conn.sendall(self._next_status_response())
                    data = data.replace(b"?", b"", 1)
                buffer += data
                while b"\n" in buffer:
                    raw, buffer = buffer.split(b"\n", 1)
                    command = raw.decode("utf-8", "replace").strip()
                    if not command:
                        continue
                    self.commands.append(command)
                    if command == self.close_command:
                        return
                    if command == self.suppress_ok_command:
                        continue
                    if command == self.error_command:
                        conn.sendall(b"error:2\r\n")
                    elif command == "$G":
                        conn.sendall(b"[GC:G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0]\r\nok\r\n")
                    else:
                        conn.sendall(b"ok\r\n")

    def _next_status_response(self) -> bytes:
        with self._status_lock:
            index = min(self.status_queries, len(self.status_states) - 1)
            state = self.status_states[index]
            self.status_queries += 1
        return f"<{state}|MPos:1.000,2.000,3.000|FS:0,0|Ov:100,100,100>\r\n".encode()


def _settings(
    tmp_path: Path,
    server: FakeFluidNCServer,
    *,
    idle_timeout_seconds: float = 0.5,
    streaming: str = "ok_wait",
    ack_timeout_seconds: float = 0.5,
) -> PlotterSettings:
    return PlotterSettings(
        spool_root=tmp_path / "spool",
        fluidnc_http_url="",
        fluidnc_telnet_host=server.host,
        fluidnc_telnet_port=server.port,
        fluidnc_connect_timeout_seconds=0.5,
        fluidnc_ack_timeout_seconds=ack_timeout_seconds,
        fluidnc_idle_timeout_seconds=idle_timeout_seconds,
        fluidnc_streaming=streaming,
        dry_run=False,
    )


class FakeCharCountServer:
    """Minimal FluidNC-like server for exercising GRBL character-counting
    streaming: acks lag behind sends (one ack per short delay) so more than
    one line ends up outstanding at once, and it tracks the outstanding byte
    count the client is allowed to hold so tests can assert it stays within
    RX_BUFFER.
    """

    def __init__(self, *, ack_delay_seconds: float = 0.02, error_on_command: str = "") -> None:
        self.ack_delay_seconds = ack_delay_seconds
        self.error_on_command = error_on_command
        self.commands: list[str] = []
        self.max_outstanding_bytes = 0
        self.max_outstanding_lines = 0
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self.host = "127.0.0.1"
        self.port = 0

    def __enter__(self) -> FakeCharCountServer:
        self._thread.start()
        assert self._ready.wait(timeout=2)
        return self

    def __exit__(self, *args: object) -> None:
        self._stop.set()
        try:
            with socket.create_connection((self.host, self.port), timeout=0.2):
                pass
        except OSError:
            pass
        self._thread.join(timeout=2)

    def _run(self) -> None:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind((self.host, 0))
            server.listen()
            server.settimeout(0.2)
            self.port = int(server.getsockname()[1])
            self._ready.set()
            while not self._stop.is_set():
                try:
                    conn, _ = server.accept()
                except TimeoutError:
                    continue
                self._handle(conn)

    def _handle(self, conn: socket.socket) -> None:
        conn.settimeout(0.05)
        buffer = b""
        pending: list[str] = []
        outstanding_bytes = 0
        with conn:
            while not self._stop.is_set():
                try:
                    data = conn.recv(4096)
                    if not data:
                        break
                    while b"?" in data:
                        conn.sendall(b"<Idle|MPos:0.000,0.000,0.000|FS:0,0|Ov:100,100,100>\r\n")
                        data = data.replace(b"?", b"", 1)
                    buffer += data
                    while b"\n" in buffer:
                        raw, buffer = buffer.split(b"\n", 1)
                        command = raw.decode("utf-8", "replace").strip()
                        if not command:
                            continue
                        if command == "$G":
                            # Probe's modal-state query; answer immediately, it is
                            # not part of the char-counting g-code stream.
                            conn.sendall(b"[GC:G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0]\r\nok\r\n")
                            continue
                        self.commands.append(command)
                        pending.append(command)
                        outstanding_bytes += len(command) + 1
                        self.max_outstanding_bytes = max(self.max_outstanding_bytes, outstanding_bytes)
                        self.max_outstanding_lines = max(self.max_outstanding_lines, len(pending))
                except TimeoutError:
                    pass

                if pending:
                    time.sleep(self.ack_delay_seconds)
                    command = pending.pop(0)
                    outstanding_bytes -= len(command) + 1
                    if command == self.error_on_command:
                        conn.sendall(b"error:9\r\n")
                        return
                    conn.sendall(b"ok\r\n")


def test_parse_status_response() -> None:
    state = parse_status_response("<Idle|MPos:1.000,2.000,3.000|FS:4,5|Ov:100,90,80>")

    assert state.state == FluidNCState.IDLE
    assert state.machine_position == (1.0, 2.0, 3.0)
    assert state.feed_rate == 4.0
    assert state.spindle_speed == 5.0
    assert state.overrides == (100, 90, 80)


def test_probe_parses_status_and_modal_state(tmp_path: Path) -> None:
    with FakeFluidNCServer() as server:
        transport = FluidNCTransport(_settings(tmp_path, server))
        probe = transport.probe()

    assert probe.online
    assert probe.telnet_online
    assert probe.controller.state == FluidNCState.IDLE
    assert probe.controller.machine_position == (1.0, 2.0, 3.0)
    assert "G90" in probe.controller.modal_state


def test_probe_accepts_status_when_modal_query_times_out(tmp_path: Path) -> None:
    with FakeFluidNCServer(suppress_ok_command="$G") as server:
        transport = FluidNCTransport(_settings(tmp_path, server))
        probe = transport.probe()

    assert probe.online
    assert probe.controller.state == FluidNCState.IDLE
    assert "Timed out waiting for ok after $G" in probe.last_error


def test_discover_fluidnc_finds_controller_on_candidate_host(tmp_path: Path) -> None:
    with FakeFluidNCServer() as server:
        probe = discover_fluidnc(
            _settings(tmp_path, server),
            hosts=[server.host],
            timeout_seconds=0.2,
            max_workers=1,
        )

    assert probe.online
    assert probe.telnet_host == server.host
    assert probe.telnet_port == server.port


def test_settings_for_fluidnc_host_updates_http_and_telnet(tmp_path: Path) -> None:
    with FakeFluidNCServer() as server:
        settings = settings_for_fluidnc_host(_settings(tmp_path, server), "10.60.149.74")

    assert settings.fluidnc_http_url == "http://10.60.149.74"
    assert settings.fluidnc_telnet_host == "10.60.149.74"
    assert settings.fluidnc_host == "10.60.149.74"


def test_send_waits_for_ok_for_each_line(tmp_path: Path) -> None:
    with FakeFluidNCServer() as server:
        transport = FluidNCTransport(_settings(tmp_path, server))
        progress: list[tuple[int, int]] = []
        transport.send(
            gcode="; comment\nG0 X0\nG1 X1\n",
            sheet_id="sheet",
            dry_run=False,
            progress_callback=lambda sent, total: progress.append((sent, total)),
        )

    assert "G0 X0" in server.commands
    assert "G1 X1" in server.commands
    assert "; comment" not in server.commands
    assert progress[-1] == (2, 2)


def test_send_waits_for_idle_after_final_ack(tmp_path: Path) -> None:
    with FakeFluidNCServer(status_states=["Idle", "Run", "Run", "Idle"]) as server:
        transport = FluidNCTransport(_settings(tmp_path, server, idle_timeout_seconds=1.0))
        gcode_path = transport.send(gcode="G1 X1\n", sheet_id="sheet", dry_run=False)

    assert gcode_path.exists()
    assert server.status_queries >= 4


def test_send_times_out_waiting_for_idle_after_final_ack(tmp_path: Path) -> None:
    with FakeFluidNCServer(status_states=["Idle", "Run"]) as server:
        transport = FluidNCTransport(_settings(tmp_path, server, idle_timeout_seconds=0.15))
        with pytest.raises(RuntimeError, match="Timed out waiting for motion to complete"):
            transport.send(gcode="G1 X1\n", sheet_id="sheet", dry_run=False)


def test_send_waits_out_a_hold_after_final_ack(tmp_path: Path) -> None:
    """EMERGENCY STOP in the last buffered moves is the same feed hold as mid-stream: the print waits
    for RESUME and then finishes. It used to fail here, with the moves still queued on the board."""
    held = ["Hold"] * 4  # 4 queries 0.25 s apart: longer than the 0.6 s idle timeout on its own
    with FakeFluidNCServer(status_states=["Idle", *held, "Run", "Idle"]) as server:
        transport = FluidNCTransport(_settings(tmp_path, server, idle_timeout_seconds=0.6))
        gcode_path = transport.send(gcode="G1 X1\n", sheet_id="sheet", dry_run=False)

    assert gcode_path.exists()


def test_send_fails_when_a_hold_after_final_ack_ends_in_alarm(tmp_path: Path) -> None:
    with FakeFluidNCServer(status_states=["Idle", "Hold", "Alarm"]) as server:
        transport = FluidNCTransport(_settings(tmp_path, server, idle_timeout_seconds=1.0))
        with pytest.raises(RuntimeError, match="entered Alarm while waiting for motion to complete"):
            transport.send(gcode="G1 X1\n", sheet_id="sheet", dry_run=False)


def test_send_rewrites_each_line_as_it_goes_out(tmp_path: Path) -> None:
    """How a setting changed during a print reaches the lines still to go: read at send time."""
    lift = {"mm": -1.0}

    def rewrite(line: str) -> str:
        if line != "G0 Z0.000":
            return line
        lift["mm"] -= 1.0
        return f"G0 Z{lift['mm']:.3f}"

    for streaming in ("char_count", "ok_wait"):
        lift["mm"] = -1.0
        with FakeFluidNCServer() as server:
            FluidNCTransport(_settings(tmp_path, server, streaming=streaming)).send(
                gcode="G0 Z0.000\nG1 X1\nG0 Z0.000\nG1 X2\n",
                sheet_id=f"lift_{streaming}",
                dry_run=False,
                rewrite=rewrite,
            )
        sent = [command for command in server.commands if command.startswith("G")]  # not the stream's own $G
        assert sent == ["G0 Z-2.000", "G1 X1", "G0 Z-3.000", "G1 X2"], streaming


def test_send_fails_on_fluidnc_error(tmp_path: Path) -> None:
    with FakeFluidNCServer(error_command="G1 X1") as server:
        transport = FluidNCTransport(_settings(tmp_path, server))
        with pytest.raises(RuntimeError, match="rejected line"):
            transport.send(gcode="G1 X1\n", sheet_id="sheet", dry_run=False)


def test_send_fails_on_ack_timeout(tmp_path: Path) -> None:
    with FakeFluidNCServer(suppress_ok_command="G1 X1") as server:
        transport = FluidNCTransport(_settings(tmp_path, server))
        with pytest.raises(RuntimeError, match="Timed out waiting for ok"):
            transport.send(gcode="G1 X1\n", sheet_id="sheet", dry_run=False)


def test_control_commands_send_expected_payloads(tmp_path: Path) -> None:
    with FakeFluidNCServer() as server:
        transport = FluidNCTransport(_settings(tmp_path, server))
        assert transport.home().ok
        assert transport.home("XY").ok
        assert transport.unlock_alarm().ok
        assert transport.jog("X", 1, 1000).ok
        assert transport.feed_hold().ok
        assert transport.cycle_start().ok
        assert transport.soft_reset().ok
        time.sleep(0.1)

    assert "$H" in server.commands
    assert "$H=XY" in server.commands
    assert "$X" in server.commands
    assert "$J=G91 G21 X1.000 F1000" in server.commands
    assert b"!" in server.realtime
    assert b"~" in server.realtime
    assert b"\x18" in server.realtime


def test_home_returns_quickly_when_fluidnc_closes_connection(tmp_path: Path) -> None:
    with FakeFluidNCServer(close_command="$H") as server:
        transport = FluidNCTransport(_settings(tmp_path, server))
        result = transport.home()

    assert result.ok is False
    assert "$H" in server.commands
    assert "closed" in result.message.lower()


def test_send_commands_uses_one_connection_for_modal_preamble(tmp_path: Path) -> None:
    with FakeFluidNCServer() as server:
        transport = FluidNCTransport(_settings(tmp_path, server))
        result = transport.send_commands(["G21", "G90", "G54", "G0 Z-25"])

    assert result.ok
    assert server.commands[-4:] == ["G21", "G90", "G54", "G0 Z-25"]


def test_char_count_streaming_uses_sliding_window_within_rx_buffer(tmp_path: Path) -> None:
    with FakeCharCountServer(ack_delay_seconds=0.02) as server:
        transport = FluidNCTransport(_settings(tmp_path, server, streaming="char_count"))
        progress: list[tuple[int, int]] = []
        gcode = "\n".join(f"G0 X{i}" for i in range(40)) + "\n"
        transport.send(
            gcode=gcode,
            sheet_id="sheet",
            dry_run=False,
            progress_callback=lambda acked, total: progress.append((acked, total)),
        )

    assert len(server.commands) == 40
    # Window must hold more than one unacked line in flight (character-count
    # streaming, not one-at-a-time), but the buffer cap must have been hit
    # too -- otherwise this would just be "send everything up front".
    assert server.max_outstanding_lines > 1
    assert server.max_outstanding_lines < 40
    assert server.max_outstanding_bytes <= RX_BUFFER
    assert progress[-1] == (40, 40)
    assert [acked for acked, _ in progress] == sorted(acked for acked, _ in progress)


def test_char_count_streaming_never_exceeds_rx_buffer(tmp_path: Path) -> None:
    with FakeCharCountServer(ack_delay_seconds=0.03) as server:
        transport = FluidNCTransport(_settings(tmp_path, server, streaming="char_count"))
        gcode = "\n".join(f"G1 X{i} Y{i} F1000" for i in range(30)) + "\n"
        transport.send(gcode=gcode, sheet_id="sheet", dry_run=False)

    assert len(server.commands) == 30
    assert server.max_outstanding_bytes <= RX_BUFFER


def test_char_count_streaming_raises_on_mid_stream_error_naming_line_index(tmp_path: Path) -> None:
    with FakeCharCountServer(ack_delay_seconds=0.01, error_on_command="G0 X5") as server:
        transport = FluidNCTransport(_settings(tmp_path, server, streaming="char_count"))
        gcode = "\n".join(f"G0 X{i}" for i in range(10)) + "\n"
        with pytest.raises(RuntimeError, match=r"rejected line 6: G0 X5 :: error:9"):
            transport.send(gcode=gcode, sheet_id="sheet", dry_run=False)


def test_char_count_streaming_times_out_like_ok_wait(tmp_path: Path) -> None:
    with FakeFluidNCServer(suppress_ok_command="G1 X1") as server:
        transport = FluidNCTransport(_settings(tmp_path, server, streaming="char_count", ack_timeout_seconds=0.3))
        with pytest.raises(RuntimeError, match="rejected line 1: G1 X1 :: Timed out waiting for ok after G1 X1"):
            transport.send(gcode="G1 X1\n", sheet_id="sheet", dry_run=False)


def test_prune_spool_removes_only_expired_files(tmp_path: Path) -> None:
    from plotter_core.fluidnc.transport import prune_spool

    old = tmp_path / "gui_sheet_old.gcode"
    recent = tmp_path / "gui_sheet_recent.gcode"
    nested = tmp_path / "uploaded_svg" / "old.svg"
    nested.parent.mkdir()
    for path in (old, recent, nested):
        path.write_text("G21\n", encoding="utf-8")

    stale = time.time() - (40 * 86_400)
    os.utime(old, (stale, stale))
    os.utime(nested, (stale, stale))

    assert prune_spool(tmp_path, retention_days=30) == 2
    assert not old.exists()
    assert not nested.exists()
    assert recent.exists(), "files inside the retention window must survive"


def test_prune_spool_disabled_and_missing_dir_are_safe(tmp_path: Path) -> None:
    from plotter_core.fluidnc.transport import prune_spool

    stale_file = tmp_path / "old.gcode"
    stale_file.write_text("G21\n", encoding="utf-8")
    ancient = time.time() - (400 * 86_400)
    os.utime(stale_file, (ancient, ancient))

    assert prune_spool(tmp_path, retention_days=0) == 0
    assert stale_file.exists(), "retention_days=0 must disable pruning entirely"
    assert prune_spool(tmp_path / "does-not-exist", retention_days=30) == 0


def test_parse_status_response_reads_work_offset() -> None:
    state = parse_status_response("<Idle|MPos:10.000,10.000,0.000|FS:0,0|WCO:5.000,5.000,0.000>")

    assert state.work_offset == (5.0, 5.0, 0.0)
    assert state.machine_position == (10.0, 10.0, 0.0)


def test_parse_status_response_without_work_offset_reports_none() -> None:
    """FluidNC only emits WCO periodically; a missing field is not a zero offset."""
    state = parse_status_response("<Idle|MPos:10.000,10.000,0.000|FS:0,0>")

    assert state.work_offset is None


def test_read_board_identity_extracts_board_line_from_config_dump(tmp_path: Path) -> None:
    transport = FluidNCTransport(PlotterSettings(spool_root=tmp_path / "spool", fluidnc_http_url=""))
    dump = [
        "board: MKS TinyBee V1.0 XXYYZ",
        "name: NEJE",
        "stepping: ",
        "  engine: I2S_STATIC",
    ]
    transport.send_command = lambda *a, **k: FluidNCCommandResult(  # type: ignore[method-assign]
        ok=True, command="$CD", response_lines=dump
    )

    assert transport.read_board_identity() == "MKS TinyBee V1.0 XXYYZ"


def test_read_board_identity_reports_fallback_config(tmp_path: Path) -> None:
    """The panic fallback dump that the live board produced on 2026-08-07."""
    transport = FluidNCTransport(PlotterSettings(spool_root=tmp_path / "spool", fluidnc_http_url=""))
    transport.send_command = lambda *a, **k: FluidNCCommandResult(  # type: ignore[method-assign]
        ok=True, command="$CD", response_lines=["board: None", "name: Default (Test Drive)"]
    )

    assert transport.read_board_identity() == "None"


def test_read_board_identity_returns_none_when_command_fails(tmp_path: Path) -> None:
    transport = FluidNCTransport(PlotterSettings(spool_root=tmp_path / "spool", fluidnc_http_url=""))
    transport.send_command = lambda *a, **k: FluidNCCommandResult(  # type: ignore[method-assign]
        ok=False, command="$CD", error="unreachable"
    )

    assert transport.read_board_identity() is None


def test_read_board_identity_accepts_dump_without_terminating_ok(tmp_path: Path) -> None:
    """$CD returns ~200 lines and often misses its "ok" inside the ack window.

    Verified against the real board: send_command reported ok=False with the full dump in
    response_lines. Gating on ok made this return None on a healthy controller, which would
    have silently disabled the fallback-config detection it exists to provide.
    """
    transport = FluidNCTransport(PlotterSettings(spool_root=tmp_path / "spool", fluidnc_http_url=""))
    transport.send_command = lambda *a, **k: FluidNCCommandResult(  # type: ignore[method-assign]
        ok=False,
        command="$CD",
        response_lines=["board: MKS TinyBee V1.0 XXYYZ", "name: None", "off_on_alarm: false"],
        error="off_on_alarm: false",
    )

    assert transport.read_board_identity() == "MKS TinyBee V1.0 XXYYZ"


def test_restart_board_sends_bye_and_waits_for_reconnect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """$Bye reboots the ESP32; restart_board must poll until the board answers again.

    This is the remote recovery from FluidNC's post-panic fallback config: the panic
    skip lasts exactly one boot, so a software restart loads the real config without
    a walk to the power switch (validated on the live board 2026-08-19).
    """
    monkeypatch.setattr("plotter_core.fluidnc.transport.time.sleep", lambda seconds: None)
    with FakeFluidNCServer() as server:
        transport = FluidNCTransport(_settings(tmp_path, server))
        result = transport.restart_board(reboot_wait_seconds=5.0)
        assert result.ok
        assert "$Bye" in server.commands


def test_restart_board_fails_when_controller_never_comes_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("plotter_core.fluidnc.transport.time.sleep", lambda seconds: None)
    with FakeFluidNCServer() as server:
        transport = FluidNCTransport(_settings(tmp_path, server))
        monkeypatch.setattr(transport, "probe", lambda **kwargs: FluidNCProbeResult())
        result = transport.restart_board(reboot_wait_seconds=0.3)
        assert not result.ok
        assert "did not come back" in result.message


def test_send_stops_gracefully_mid_stream_when_asked(tmp_path: Path) -> None:
    """STOP PRINT must land between lines, not at row boundaries.

    Observed live 2026-08-19: the operator pressed STOP PRINT twice during a
    dense row and the machine drew on for minutes until E-STOP. The stream now
    consults should_stop per line and raises PrintStopRequested once drained.
    """
    from plotter_core.fluidnc.transport import PrintStopRequested

    calls = {"n": 0}

    def stop_after_two() -> bool:
        calls["n"] += 1
        return calls["n"] > 2

    gcode = "\n".join(f"G1 X{i}" for i in range(20)) + "\n"
    with FakeFluidNCServer() as server:
        transport = FluidNCTransport(_settings(tmp_path, server))
        with pytest.raises(PrintStopRequested):
            transport.send(gcode=gcode, sheet_id="sheet", dry_run=False, should_stop=stop_after_two)
        sent = [c for c in server.commands if c.startswith("G1 X")]
        assert 0 < len(sent) < 20


def test_char_count_stream_stops_gracefully_and_drains_outstanding(tmp_path: Path) -> None:
    from plotter_core.fluidnc.transport import PrintStopRequested

    calls = {"n": 0}

    def stop_after_three() -> bool:
        calls["n"] += 1
        return calls["n"] > 3

    gcode = "\n".join(f"G1 X{i}" for i in range(50)) + "\n"
    with FakeCharCountServer() as server:
        transport = FluidNCTransport(_settings(tmp_path, server, streaming="char_count", ack_timeout_seconds=1.0))
        with pytest.raises(PrintStopRequested):
            transport.send(gcode=gcode, sheet_id="sheet", dry_run=False, should_stop=stop_after_three)
        sent = [c for c in server.commands if c.startswith("G1 X")]
        assert 0 < len(sent) < 50


def test_send_keeps_the_mac_awake_only_while_streaming(monkeypatch):
    from plotter_core.fluidnc import transport as transport_module

    launched: list[list[str]] = []

    class FakeCaffeinate:
        terminated = False

        def __init__(self, args):
            launched.append(args)

        def terminate(self):
            FakeCaffeinate.terminated = True

    monkeypatch.setattr(transport_module.shutil, "which", lambda name: "/usr/bin/caffeinate")
    monkeypatch.setattr(transport_module.subprocess, "Popen", FakeCaffeinate)
    with transport_module._keep_awake():
        assert launched and launched[0][:2] == ["/usr/bin/caffeinate", "-i"]
        assert not FakeCaffeinate.terminated
    assert FakeCaffeinate.terminated

    monkeypatch.setattr(transport_module.shutil, "which", lambda name: None)
    launched.clear()
    with transport_module._keep_awake():
        pass
    assert not launched


class _StreamSocket:
    """Stands in for the socket a running print owns."""

    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def sendall(self, data: bytes) -> None:
        self.sent.append(data)


@pytest.fixture
def streaming_board(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """A print is streaming; any new socket to the board fails the test."""
    from plotter_core.fluidnc import transport as module  # noqa: PLC0415

    def no_new_socket(*_args, **_kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("opened a second connection to the board during a print")

    monkeypatch.setattr(module.socket, "create_connection", no_new_socket)
    stream = _StreamSocket()
    monkeypatch.setattr(module.BOARD, "stream_conn", stream)
    monkeypatch.setattr(module.BOARD, "last_status", "<Run|MPos:10.000,20.000,-12.500|FS:3000,0>")
    return stream


def test_probe_during_a_print_reads_the_stream_and_opens_no_socket(tmp_path: Path, streaming_board) -> None:  # type: ignore[no-untyped-def]
    """2026-11-27: a probe on a second connection mid-print panicked the board twice."""
    transport = FluidNCTransport(PlotterSettings(spool_root=tmp_path / "spool", fluidnc_http_url="http://x"))

    probe = transport.probe()

    assert probe.online and probe.controller.state == FluidNCState.RUN
    assert probe.controller.machine_position[:2] == (10.0, 20.0)
    assert streaming_board.sent == [b"?"]


def test_commands_during_a_print_are_refused_and_feed_hold_rides_the_stream(tmp_path: Path, streaming_board) -> None:  # type: ignore[no-untyped-def]
    transport = FluidNCTransport(PlotterSettings(spool_root=tmp_path / "spool", fluidnc_http_url=""))

    refused = transport.send_commands(["G0 Z0"])
    held = transport.feed_hold()

    assert not refused.ok and "streaming" in refused.message
    assert held.ok and streaming_board.sent == [b"!"]
    assert not discover_fluidnc(transport.settings, hosts=["10.0.0.1"]).online


def test_a_burst_of_probes_opens_one_socket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A page load probed 7 times in 2 s; the ESP32's socket pool does not survive that."""
    from plotter_core.fluidnc import transport as module  # noqa: PLC0415

    opened: list[float] = []

    def fake_probe_body(self, timeout_seconds):  # type: ignore[no-untyped-def]
        opened.append(1)
        raise OSError("refused")

    monkeypatch.setattr(module.FluidNCTransport, "_connect", fake_probe_body)
    transport = FluidNCTransport(PlotterSettings(spool_root=tmp_path / "spool", fluidnc_http_url=""))
    for _ in range(5):
        transport.probe()
    assert len(opened) == 5  # failed probes are not cached: an offline board is retried

    module.BOARD.last_probe = (time.monotonic(), transport.host, FluidNCProbeResult(ok=True, message="cached"))
    assert transport.probe().message == "cached"
    transport.send_commands(["G0 Z0"])  # any command invalidates the cached state
    assert module.BOARD.last_probe is None


def test_a_second_program_cannot_claim_the_board(tmp_path: Path) -> None:
    """Two GUIs polling one board at once preceded a reset on 2026-11-27."""
    from plotter_core.fluidnc import transport as module  # noqa: PLC0415

    lock = tmp_path / "board.lock"
    module.claim_board("neje-gui", lock)
    try:
        with pytest.raises(SystemExit, match=r"already in use by neje-gui \(pid \d+\)"):
            module.claim_board("neje-draw", lock)
    finally:
        module._CLAIM.pop().close()  # type: ignore[attr-defined]
    module.claim_board("neje-draw", lock)  # free again once the holder is gone
    module._CLAIM.pop().close()  # type: ignore[attr-defined]


def test_an_ok_split_across_two_reads_still_acks_the_line(tmp_path: Path) -> None:
    """A status report mid-print can leave "o" at the end of one recv and "k" in the next."""

    class SplitSocket:
        def __init__(self) -> None:
            self.chunks = [b"<Run|MPos:1.000,2.000,3.000|FS:0,0>\r\no", b"k\r\n"]

        def sendall(self, _data: bytes) -> None:
            pass

        def gettimeout(self) -> float:
            return 1.0

        def settimeout(self, _value: float) -> None:
            pass

        def recv(self, _size: int) -> bytes:
            return self.chunks.pop(0) if self.chunks else b""

    transport = FluidNCTransport(PlotterSettings(spool_root=tmp_path, fluidnc_http_url=""))
    result = transport._send_regular_command_on_connection(SplitSocket(), "G1 Z-12.5", timeout_seconds=2.0)  # type: ignore[arg-type]
    assert result.ok, result.message


class _ScriptedBoard:
    """A stream socket whose replies are decided per send: `reply(data) -> bytes to queue`."""

    def __init__(self, reply: Callable[[bytes], bytes]) -> None:
        self.reply, self.sent, self.inbox = reply, [], b""

    def sendall(self, data: bytes) -> None:
        self.sent.append(data)
        self.inbox += self.reply(data)

    def gettimeout(self) -> float:
        return 0.05

    def settimeout(self, _value: float) -> None:
        pass

    def recv(self, _size: int) -> bytes:
        if not self.inbox:
            time.sleep(0.01)
            raise TimeoutError
        data, self.inbox = self.inbox, b""
        return data


def test_a_lost_ok_on_an_idle_board_is_recovered_by_resending_the_line(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """13 prints since May died with the board Idle at the unacknowledged line's position."""
    monkeypatch.setattr("plotter_core.fluidnc.transport.LOST_OK_PROBE_SECONDS", 0.05)
    moves: list[bytes] = []

    def reply(data: bytes) -> bytes:
        if data == b"?":
            return b"<Idle|MPos:1.000,2.000,-12.500|FS:0,0>\r\n"
        moves.append(data)
        return b"" if len(moves) == 1 else b"ok\r\n"  # the first ok never arrives

    board = _ScriptedBoard(reply)
    transport = FluidNCTransport(PlotterSettings(spool_root=tmp_path, fluidnc_http_url=""))
    result = transport._stream_line(board, "G1 Z-12.500 F1500.00", timeout_seconds=2.0, resendable=True, where="t")  # type: ignore[arg-type]
    assert result.ok and moves == [b"G1 Z-12.500 F1500.00\n"] * 2


class _OneLineAtATimeBoard(_ScriptedBoard):
    """Delivers one reply line per recv, so a late ok arrives after the one before it."""

    def recv(self, _size: int) -> bytes:
        if not self.inbox:
            time.sleep(0.01)
            raise TimeoutError
        head, sep, rest = self.inbox.partition(b"\n")
        self.inbox = rest
        return head + sep


def test_a_late_ok_after_a_resend_is_not_taken_as_the_next_lines_ok(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """The first send's ok arrives late, after the resend's: the stream went a line ahead."""
    monkeypatch.setattr("plotter_core.fluidnc.transport.LOST_OK_PROBE_SECONDS", 0.05)
    moves: list[bytes] = []

    def reply(data: bytes) -> bytes:
        if data == b"?":
            return b"<Idle|MPos:1.000,2.000,0.000|FS:0,0>\r\n"
        moves.append(data)
        if len(moves) == 1:
            return b""
        if len(moves) == 2:
            return b"ok\r\nok\r\n"  # the resend's ok, then the late one
        return b"error:9\r\n"  # the next line's own answer

    board = _OneLineAtATimeBoard(reply)
    transport = FluidNCTransport(PlotterSettings(spool_root=tmp_path, fluidnc_http_url=""))
    first = transport._stream_line(board, "G1 X1", timeout_seconds=2.0, resendable=True, where="t")  # type: ignore[arg-type]
    second = transport._stream_line(board, "G1 X2", timeout_seconds=2.0, resendable=True, where="t")  # type: ignore[arg-type]
    assert first.ok
    assert not second.ok and second.error == "error:9"


def test_a_line_that_is_unsafe_to_repeat_still_times_out(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr("plotter_core.fluidnc.transport.LOST_OK_PROBE_SECONDS", 0.05)
    board = _ScriptedBoard(lambda data: b"<Idle|MPos:0.000,0.000,0.000|FS:0,0>\r\n" if data == b"?" else b"")
    transport = FluidNCTransport(PlotterSettings(spool_root=tmp_path, fluidnc_http_url=""))
    result = transport._stream_line(board, "G92 X0", timeout_seconds=0.4, resendable=False, where="t")  # type: ignore[arg-type]
    assert not result.ok and "Timed out" in result.message
    assert board.sent.count(b"G92 X0\n") == 1


def test_a_moving_board_is_not_a_stall(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """A full planner holds the ok back while a long move runs; Run status keeps the line alive."""
    monkeypatch.setattr("plotter_core.fluidnc.transport.LOST_OK_PROBE_SECONDS", 0.05)
    started = time.monotonic()

    def reply(data: bytes) -> bytes:
        if data != b"?":
            return b""
        return b"ok\r\n" if time.monotonic() - started > 0.6 else b"<Run|MPos:5.000,5.000,0.000|FS:3000,0>\r\n"

    transport = FluidNCTransport(PlotterSettings(spool_root=tmp_path, fluidnc_http_url=""))
    result = transport._stream_line(_ScriptedBoard(reply), "G1 X100", timeout_seconds=0.3, resendable=True, where="t")  # type: ignore[arg-type]
    assert result.ok


def test_a_held_board_waits_for_resume_instead_of_timing_out(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """E-STOP is a feed hold; RESUME after 10 s used to find the stream already failed."""
    monkeypatch.setattr("plotter_core.fluidnc.transport.LOST_OK_PROBE_SECONDS", 0.05)
    started = time.monotonic()

    def reply(data: bytes) -> bytes:
        if data != b"?":
            return b""
        return b"ok\r\n" if time.monotonic() - started > 0.6 else b"<Hold:0|MPos:5.000,5.000,0.000|FS:0,0>\r\n"

    transport = FluidNCTransport(PlotterSettings(spool_root=tmp_path, fluidnc_http_url=""))
    result = transport._stream_line(_ScriptedBoard(reply), "G1 X100", timeout_seconds=0.3, resendable=True, where="t")  # type: ignore[arg-type]
    assert result.ok


def test_an_alarm_fails_the_line_at_once_with_the_reason(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr("plotter_core.fluidnc.transport.LOST_OK_PROBE_SECONDS", 0.05)
    board = _ScriptedBoard(lambda data: b"<Alarm|MPos:0.000,0.000,0.000|FS:0,0>\r\n" if data == b"?" else b"")
    transport = FluidNCTransport(PlotterSettings(spool_root=tmp_path, fluidnc_http_url=""))
    started = time.monotonic()
    result = transport._stream_line(board, "G1 X1", timeout_seconds=5.0, resendable=True, where="t")  # type: ignore[arg-type]
    assert not result.ok and "Alarm" in result.message
    assert time.monotonic() - started < 2.0
    assert board.sent.count(b"G1 X1\n") == 1  # never resent into an alarm


def test_an_ok_lost_twice_on_an_idle_board_is_assumed(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr("plotter_core.fluidnc.transport.LOST_OK_PROBE_SECONDS", 0.05)
    board = _ScriptedBoard(lambda data: b"<Idle|MPos:0.000,0.000,0.000|FS:0,0>\r\n" if data == b"?" else b"")
    transport = FluidNCTransport(PlotterSettings(spool_root=tmp_path, fluidnc_http_url=""))
    result = transport._stream_line(board, "G1 X1", timeout_seconds=2.0, resendable=True, where="t")  # type: ignore[arg-type]
    assert result.ok and "ok (assumed)" in result.response_lines
    assert board.sent.count(b"G1 X1\n") == 2


def test_dumping_the_trace_survives_a_concurrent_append(tmp_path: Path) -> None:
    from plotter_core.fluidnc.transport import BOARD

    for index in range(300):
        BOARD.record("tx", f"G1 X{index}")
    stop = threading.Event()

    def append() -> None:
        while not stop.is_set():
            BOARD.record("rx", "ok")

    writer = threading.Thread(target=append)
    writer.start()
    try:
        for _ in range(20):
            assert BOARD.dump_trace("test", tmp_path) is not None
    finally:
        stop.set()
        writer.join()


def test_the_board_identity_is_read_once_per_half_minute(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """One panic read $CD six times in seven seconds and wrote a dump file each time."""
    transport = FluidNCTransport(PlotterSettings(spool_root=tmp_path, fluidnc_http_url=""))
    reads: list[str] = []

    def send_command(command, **_kwargs):  # type: ignore[no-untyped-def]
        reads.append(command)
        return FluidNCCommandResult(ok=True, command=command, response_lines=["board: None"])

    monkeypatch.setattr(transport, "send_command", send_command)
    assert [transport.read_board_identity() for _ in range(6)] == ["None"] * 6
    assert reads == ["$CD"]
    assert len(list((tmp_path.parent / "logs" / "fluidnc_resets").glob("cd_dump_*"))) == 1
