from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager, suppress
from dataclasses import replace
from ipaddress import ip_network
from pathlib import Path

import httpx

from nejedraw_common.config import PlotterSettings, ensure_dir
from nejedraw_common.logging import append_log
from nejedraw_common.models import FluidNCCommandResult, FluidNCControllerState, FluidNCProbeResult, FluidNCState

# Silence after which a print line's missing ok is investigated with a status query.
LATE_OK_WINDOW_SECONDS = 1.0
LOST_OK_PROBE_SECONDS = 3.0
IDENTITY_TTL_SECONDS = 30.0
_RESENDABLE_RE = re.compile(r"\s*G0*[014]\b", re.IGNORECASE)
_RELATIVE_RE = re.compile(r"\s*G91\b", re.IGNORECASE)
STATUS_RE = re.compile(r"<([^|>]+)(?:\|([^>]*))?>")

# GRBL/FluidNC serial RX ring-buffer size in bytes; the char-counting streaming
# protocol keeps the sum of unacked line bytes (including trailing newline)
# under this ceiling at all times.
RX_BUFFER = 128


class _Board:
    """Process-wide owner of the board's telnet connection.

    The ESP32 runs out of sockets fast, and a second connection opened while a print
    streams panicked the board twice on 2026-11-27. Every FluidNCTransport in the process
    goes through this one object: short commands take `lock` one at a time, and while a
    print streams nothing opens a socket -- status is read off the stream's own connection
    and realtime bytes (feed hold, reset) are written into it.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.stream_conn: socket.socket | None = None
        self.card_print = False  # a card print is followed: the board is taken even while the link is down
        self.stream_http_online = False
        self.last_status = ""
        self.last_probe: tuple[float, str, FluidNCProbeResult] | None = None  # (monotonic, host, result)
        # The stream's last bytes each way, kept so a lost ok can be dumped with its context.
        self.trace: deque[tuple[float, str, str]] = deque(maxlen=400)
        # $CD is ~200 lines: one panic read it 6 times in 7 s, a dump file each time.
        self.identity: tuple[float, str, str | None] | None = None  # (monotonic, host, board)

    @property
    def taken(self) -> bool:
        return self.stream_conn is not None or self.card_print

    def record(self, direction: str, text: str) -> None:
        self.trace.append((time.time(), direction, text))

    def dump_trace(self, reason: str, folder: Path) -> Path | None:
        """Write the stream's recent traffic to `folder`; evidence for a lost ok."""
        try:
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"lost_ok_{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}.txt"
            rows = [
                f"{time.strftime('%H:%M:%S', time.gmtime(t))}.{int(t * 1000) % 1000:03d} {d} {text!r}"
                for t, d, text in list(self.trace)  # a copy: the GUI thread appends while we write
            ]
            path.write_text(reason + "\n\n" + "\n".join(rows) + "\n", encoding="utf-8")
            return path
        except Exception:  # noqa: BLE001 -- evidence must never cost the print it documents
            return None

    def note(self, text: str) -> None:
        for match in STATUS_RE.finditer(text):
            self.last_status = match.group(0)


BOARD = _Board()
PROBE_REUSE_SECONDS = 1.0
BUSY_STREAMING = "FluidNC is streaming a print; this waits until the print stops"


_CLAIM: list[object] = []  # keeps the claimed lock file open for the life of the process


def claim_board(program: str, lock_path: Path | None = None) -> None:
    """Make this process the only one on this computer that talks to the board.

    BOARD serializes everything inside one process, but a second GUI or a script is a
    second process with its own sockets: two GUIs polling at once is the likeliest cause
    of the 2026-11-27 resets. The OS drops the lock when the process exits, crash included.
    """
    import fcntl  # noqa: PLC0415 -- POSIX only; the operator station is a Mac

    path = lock_path or Path(__file__).resolve().parents[3] / "runtime" / "board.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+", encoding="utf-8")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.seek(0)
        holder = handle.read().strip() or "another program"
        handle.close()
        raise SystemExit(f"{program}: the plotter is already in use by {holder}. Stop it first.") from None
    handle.seek(0)
    handle.truncate()
    handle.write(f"{program} (pid {os.getpid()})")
    handle.flush()
    _CLAIM.append(handle)


class _BoardBusy(OSError):
    pass


@contextmanager
def _board_turn(timeout_seconds: float) -> Iterator[None]:
    """One short exchange with the board at a time, never during a stream."""
    if BOARD.taken:
        raise _BoardBusy(BUSY_STREAMING)
    BOARD.last_probe = None  # a command may change the state a cached probe describes
    if not BOARD.lock.acquire(timeout=timeout_seconds):
        raise _BoardBusy("FluidNC is busy with another command")
    try:
        if BOARD.taken:
            raise _BoardBusy(BUSY_STREAMING)
        yield
    finally:
        BOARD.lock.release()


class PrintStopRequested(RuntimeError):
    """Raised by send() when its should_stop callback asked for a graceful stop.

    Raised only after the stream stopped feeding, the outstanding lines were
    acked, and the controller reported Idle -- the machine is stationary and
    NOT in Alarm when this reaches the caller. The caller owns the pen-up.
    """


def settings_for_fluidnc_host(settings: PlotterSettings, host: str) -> PlotterSettings:
    return replace(
        settings,
        fluidnc_http_url=f"http://{host}",
        fluidnc_telnet_host=host,
        fluidnc_host=host,
    )


def discover_fluidnc(
    settings: PlotterSettings,
    *,
    hosts: list[str] | None = None,
    timeout_seconds: float = 0.45,
    max_workers: int = 64,
) -> FluidNCProbeResult:
    if BOARD.taken:
        return FluidNCProbeResult(
            telnet_port=settings.fluidnc_telnet_port, message=BUSY_STREAMING, last_error=BUSY_STREAMING
        )
    candidates = hosts or _current_subnet_hosts()
    if not candidates:
        return FluidNCProbeResult(
            telnet_port=settings.fluidnc_telnet_port,
            message="FluidNC auto-discovery failed: no local IPv4 subnet found",
            last_error="no local IPv4 subnet found",
        )

    def try_host(host: str) -> FluidNCProbeResult | None:
        resolved_settings = settings_for_fluidnc_host(settings, host)
        try:
            with socket.create_connection((host, settings.fluidnc_telnet_port), timeout=timeout_seconds):
                pass
        except OSError:
            return None
        probe = FluidNCTransport(resolved_settings).probe(timeout_seconds=max(timeout_seconds, 0.75))
        return probe if probe.online else None

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {executor.submit(try_host, host): host for host in candidates}
        for future in as_completed(futures):
            try:
                probe = future.result()
            except Exception:  # noqa: BLE001
                continue
            if probe and probe.online:
                for pending in futures:
                    pending.cancel()
                return probe

    return FluidNCProbeResult(
        telnet_port=settings.fluidnc_telnet_port,
        message=f"FluidNC auto-discovery found no controller on port {settings.fluidnc_telnet_port}",
        last_error="no FluidNC controller found",
    )


def _current_subnet_hosts() -> list[str]:
    local_ip = _local_ipv4()
    if not local_ip:
        return []
    network = ip_network(f"{local_ip}/24", strict=False)
    return [str(host) for host in network.hosts() if str(host) != local_ip]


def _local_ipv4() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return str(sock.getsockname()[0])
    except OSError:
        return ""


def prune_spool(spool_root: Path, retention_days: int) -> int:
    """Delete spool files older than the retention window. Returns the count removed.

    Pruning must never block a print: any failure here is swallowed and reported as 0.
    """
    if retention_days <= 0 or not spool_root.is_dir():
        return 0
    cutoff = time.time() - (retention_days * 86_400)
    removed = 0
    for path in spool_root.rglob("*"):
        if not path.is_file():
            continue
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


@contextmanager
def _keep_awake() -> Iterator[None]:
    """Hold off idle sleep while G-code streams.

    The sender waits for an ok per line, so a Mac that idle-sleeps stops the plot mid-sheet:
    on 2026-09-17 a 5 h sheet died at 43% with "Timed out waiting for ok". `-w` ties the
    assertion to this process, so a crash cannot leave the Mac unable to sleep. Closing the
    lid still sleeps a laptop on battery; nothing here can prevent that.
    """
    caffeinate = shutil.which("caffeinate")  # macOS only; elsewhere this is a no-op
    process = subprocess.Popen([caffeinate, "-i", "-w", str(os.getpid())]) if caffeinate else None
    try:
        yield
    finally:
        if process is not None:
            process.terminate()


class FluidNCTransport:
    def __init__(self, settings: PlotterSettings) -> None:
        self.settings = settings
        ensure_dir(settings.spool_root)

    @property
    def host(self) -> str:
        return self.settings.fluidnc_telnet_host

    @property
    def port(self) -> int:
        return self.settings.fluidnc_telnet_port

    def probe(self, *, timeout_seconds: float | None = None) -> FluidNCProbeResult:
        """One health snapshot: an HTTP GET plus a fresh telnet connect, status and $G.

        Do NOT call this in a tight loop. Every probe costs the ESP32 a new socket, and
        polling faster than about once a second exhausts its pool: http_online starts
        reading False while the board is perfectly healthy, which looks exactly like the
        "HTTP flicker after a Z move" that cost a session of Z-servo diagnosis on
        2026-08-19. Watching motion is what _wait_for_idle is for -- it reuses one
        connection and sends "?" over telnet, never touching HTTP.
        """
        timeout = timeout_seconds or self.settings.fluidnc_connect_timeout_seconds
        result = FluidNCProbeResult(
            http_url=self.settings.fluidnc_http_url,
            telnet_host=self.host,
            telnet_port=self.port,
        )
        if (stream := BOARD.stream_conn) is not None:
            return self._probe_from_stream(result, stream)
        if BOARD.card_print:
            result.message = result.last_error = "Not connected to the plotter while it draws from its card"
            return result
        # A page load fires several probes within a second; each is a new socket on an ESP32
        # whose pool runs dry below ~1 s per probe. Bursts share one answer.
        cached = BOARD.last_probe
        if cached is not None and cached[1] == self.host and time.monotonic() - cached[0] < PROBE_REUSE_SECONDS:
            return replace(cached[2])

        result.http_online = self._check_http(timeout)
        try:
            with _board_turn(timeout + self.settings.fluidnc_ack_timeout_seconds), self._connect(timeout) as conn:
                result.telnet_online = True
                self._drain(conn, timeout_seconds=0.3)
                status_response = self._query_status(conn, timeout_seconds=timeout)
                modal = self._send_regular_command_on_connection(conn, "$G", timeout_seconds=timeout)
        except OSError as exc:
            result.last_error = str(exc)
            result.message = self._probe_message(result)
            return result

        controller = parse_status_response(status_response)
        controller.modal_state = "\n".join(modal.response_lines)
        result.controller = controller
        result.last_response = "\n".join(line for line in [status_response, *modal.response_lines] if line)
        result.last_error = "" if modal.ok else modal.message
        result.ok = result.telnet_online and controller.state != FluidNCState.UNKNOWN
        result.message = self._probe_message(result)
        BOARD.last_probe = (time.monotonic(), self.host, result)
        return result

    def _probe_from_stream(self, result: FluidNCProbeResult, stream: socket.socket) -> FluidNCProbeResult:
        """Status during a print, from the stream's own connection: no new socket."""
        with suppress(OSError):
            stream.sendall(b"?")
            BOARD.record("tx", "? (poll)")  # realtime: the board picks it out between line bytes
        result.http_online = BOARD.stream_http_online
        result.telnet_online = True
        controller = parse_status_response(BOARD.last_status) if BOARD.last_status else FluidNCControllerState()
        if controller.state == FluidNCState.UNKNOWN:
            controller.state = FluidNCState.RUN
        result.controller = controller
        result.last_response = BOARD.last_status
        result.ok = True
        result.message = self._probe_message(result)
        return result

    def send_command(
        self, command: str, *, wait_for_ok: bool = True, timeout_seconds: float | None = None
    ) -> FluidNCCommandResult:
        timeout = timeout_seconds or self.settings.fluidnc_ack_timeout_seconds
        try:
            with self._turn(timeout) as conn:
                self._drain(conn, timeout_seconds=0.2)
                if wait_for_ok:
                    return self._send_regular_command_on_connection(conn, command, timeout_seconds=timeout)
                conn.sendall((command + "\n").encode("utf-8"))
                return FluidNCCommandResult(ok=True, command=command, response_lines=[])
        except OSError as exc:
            return FluidNCCommandResult(ok=False, command=command, error=str(exc))

    def send_commands(self, commands: list[str], *, timeout_seconds: float | None = None) -> FluidNCCommandResult:
        timeout = timeout_seconds or self.settings.fluidnc_ack_timeout_seconds
        response_lines: list[str] = []
        command_label = " ; ".join(commands)
        try:
            with self._turn(timeout * len(commands)) as conn:
                self._drain(conn, timeout_seconds=0.2)
                for command in commands:
                    result = self._send_regular_command_on_connection(conn, command, timeout_seconds=timeout)
                    response_lines.extend(result.response_lines)
                    if not result.ok:
                        return FluidNCCommandResult(
                            ok=False,
                            command=command_label,
                            response_lines=response_lines,
                            error=f"{command}: {result.message}",
                        )
                return FluidNCCommandResult(ok=True, command=command_label, response_lines=response_lines)
        except OSError as exc:
            return FluidNCCommandResult(ok=False, command=command_label, response_lines=response_lines, error=str(exc))

    def read_board_identity(self) -> str | None:
        """Board name from the controller's *running* config, via ``$CD``.

        After a panic FluidNC silently boots its built-in "Default (Test Drive)" config --
        no motor pins, no limits, wrong steps_per_mm -- while ``$Config/Filename`` keeps
        reporting the intended file. The filename therefore cannot detect the fallback;
        the board name can (it reads ``None`` instead of the real board).

        Returns None when the controller cannot be queried, so callers can distinguish
        "wrong config" from "could not ask".
        """
        # Deliberately not gated on result.ok: $CD dumps ~200 lines and frequently does not
        # deliver its terminating "ok" inside the ack window, so ok=False is normal here even
        # when the dump arrived intact. Verified against the real board -- gating on ok made
        # this return None on a perfectly healthy controller.
        host = self.settings.fluidnc_telnet_host
        cached = BOARD.identity
        if cached is not None and cached[1] == host and time.monotonic() - cached[0] < IDENTITY_TTL_SECONDS:
            return cached[2]
        board = self._read_board_identity_now()
        BOARD.identity = (time.monotonic(), host, board)
        return board

    def _read_board_identity_now(self) -> str | None:
        result = self.send_command("$CD", wait_for_ok=True)
        for line in result.response_lines:
            stripped = line.strip()
            if stripped.startswith("board:"):
                board = stripped.removeprefix("board:").strip()
                if "TinyBee" not in board:
                    # 2026-12-09 17:13 read "None" from a board that had just moved normally, and
                    # the $Bye that followed cost the homing. Keep the dump that said so.
                    folder = self.settings.spool_root.parent / "logs" / "fluidnc_resets"
                    with suppress(OSError):
                        folder.mkdir(parents=True, exist_ok=True)
                        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
                        (folder / f"cd_dump_{stamp}.txt").write_text("\n".join(result.response_lines) + "\n")
                return board
        return None

    def send_realtime(self, byte_command: str | bytes) -> FluidNCCommandResult:
        payload = byte_command.encode("latin1") if isinstance(byte_command, str) else byte_command
        if (stream := BOARD.stream_conn) is not None:
            # Feed hold and reset must reach the board mid-print: into the stream's socket.
            try:
                stream.sendall(payload)
                return FluidNCCommandResult(ok=True, command=repr(payload), response_lines=["sent on stream"])
            except OSError as exc:
                return FluidNCCommandResult(ok=False, command=repr(payload), error=str(exc))
        try:
            if BOARD.card_print:
                # The link is down but the plotter is drawing: an emergency stop tries a socket of its own.
                with self._connect(self.settings.fluidnc_connect_timeout_seconds) as conn:
                    conn.sendall(payload)
                return FluidNCCommandResult(ok=True, command=repr(payload), response_lines=["sent"])
            with self._turn(self.settings.fluidnc_ack_timeout_seconds) as conn:
                conn.sendall(payload)
                return FluidNCCommandResult(ok=True, command=repr(payload), response_lines=["sent"])
        except OSError as exc:
            return FluidNCCommandResult(ok=False, command=repr(payload), error=str(exc))

    def home(self, axis: str | None = None) -> FluidNCCommandResult:
        command = "$H" if not axis else f"$H={axis.upper()}"
        return self.send_command(
            command, wait_for_ok=True, timeout_seconds=max(self.settings.fluidnc_ack_timeout_seconds, 60.0)
        )

    def unlock_alarm(self) -> FluidNCCommandResult:
        return self.send_command("$X", wait_for_ok=True)

    def jog(self, axis: str, distance_mm: float, feed_mm_min: float) -> FluidNCCommandResult:
        axis_name = axis.upper()
        if axis_name not in {"X", "Y", "Z"}:
            return FluidNCCommandResult(ok=False, command="", error=f"Unsupported jog axis: {axis}")
        command = f"$J=G91 G21 {axis_name}{distance_mm:.3f} F{feed_mm_min:.0f}"
        return self.send_command(command, wait_for_ok=True)

    def pen_up(self) -> FluidNCCommandResult:
        return self.send_command(self.settings.pen_up_command, wait_for_ok=True)

    def pen_down(self) -> FluidNCCommandResult:
        return self.send_command(self.settings.pen_down_command, wait_for_ok=True)

    def feed_hold(self) -> FluidNCCommandResult:
        return self.send_realtime("!")

    def cycle_start(self) -> FluidNCCommandResult:
        return self.send_realtime("~")

    def soft_reset(self) -> FluidNCCommandResult:
        return self.send_realtime(b"\x18")

    def restart_board(self, *, reboot_wait_seconds: float = 30.0) -> FluidNCCommandResult:
        """Reboot the ESP32 with $Bye and wait for it to come back online.

        FluidNC skips config.yaml for exactly one boot after a panic ("Skipping
        configuration file due to panic" -> the built-in "Default (Test Drive)"
        config, error:152 on every $ command). A clean software restart loads the
        real config again, so a remote $Bye recovers what otherwise needs a walk
        to the power switch. Measured on the real board 2026-08-19: telnet drops
        ~6s after $Bye and is back by ~9s.

        The reboot loses the position reference: callers must require homing.
        """
        BOARD.identity = None  # the board about to boot may be running a different config
        result = self.send_command("$Bye", wait_for_ok=False)
        if not result.ok:
            return result
        time.sleep(2.0)  # let the board actually go down before polling
        deadline = time.monotonic() + reboot_wait_seconds
        while time.monotonic() < deadline:
            probe = self.probe(timeout_seconds=2.0)
            if probe.online:
                return FluidNCCommandResult(ok=True, command="$Bye", response_lines=[probe.message])
        return FluidNCCommandResult(
            ok=False,
            command="$Bye",
            error=f"controller did not come back within {reboot_wait_seconds:.0f}s after $Bye",
        )

    def send(
        self,
        *,
        gcode: str,
        sheet_id: str,
        dry_run: bool | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
        rewrite: Callable[[str], str] | None = None,
    ) -> Path:
        """Stream `gcode`. `rewrite` sees each line as it is about to be sent, not when the file
        was built: it is how a setting changed during a print reaches the lines still to go."""
        prune_spool(self.settings.spool_root, self.settings.spool_retention_days)
        gcode_path = self.settings.spool_root / f"{sheet_id}.gcode"
        gcode_path.write_text(gcode, encoding="utf-8")
        all_lines = gcode.splitlines()
        commands = [line.strip() for line in all_lines if _should_send_line(line)]

        effective_dry_run = self.settings.dry_run if dry_run is None else dry_run
        if effective_dry_run:
            if progress_callback:
                progress_callback(len(all_lines), len(all_lines))
            return gcode_path

        probe = self.probe(timeout_seconds=self.settings.fluidnc_connect_timeout_seconds)
        if not probe.online:
            raise RuntimeError(f"FluidNC is not ready: {probe.message}")
        if not probe.controller.is_idle:
            raise RuntimeError(f"FluidNC is not idle: {probe.controller.state.value}")

        with _keep_awake(), self._own_stream(probe.http_online) as conn:
            self._drain(conn, timeout_seconds=0.2)
            total = len(commands)
            stopped_early = False
            if self.settings.fluidnc_streaming == "char_count":
                if commands:
                    stopped_early = self._stream_char_counting(
                        conn,
                        commands,
                        sheet_id=sheet_id,
                        progress_callback=progress_callback,
                        should_stop=should_stop,
                        rewrite=rewrite,
                    )
            else:
                # Absolute coordinates make a G0/G1/G4 safe to send twice; a relative move is not.
                absolute = not any(_RELATIVE_RE.match(line) for line in commands)
                for index, line in enumerate(commands, start=1):
                    if should_stop is not None and should_stop():
                        stopped_early = True
                        break
                    if rewrite is not None:
                        line = rewrite(line)
                    result = self._stream_line(
                        conn,
                        line,
                        timeout_seconds=self.settings.fluidnc_ack_timeout_seconds,
                        resendable=absolute and bool(_RESENDABLE_RE.match(line)),
                        where=f"{sheet_id} line {index}",
                    )
                    if not result.ok:
                        raise RuntimeError(f"FluidNC rejected line {index}: {line} :: {result.message}")
                    if progress_callback:
                        progress_callback(index, total)
            if commands:
                self._wait_until_idle(conn, sheet_id=sheet_id)
            if stopped_early:
                # Machine is stationary and Idle; the caller lifts the pen.
                raise PrintStopRequested(f"print stopped by operator mid-stream during {sheet_id}")
        return gcode_path

    def _stream_char_counting(
        self,
        conn: socket.socket,
        lines: list[str],
        *,
        sheet_id: str,
        progress_callback: Callable[[int, int], None] | None,
        should_stop: Callable[[], bool] | None = None,
        rewrite: Callable[[str], str] | None = None,
    ) -> bool:
        """GRBL character-counting protocol: keep a sliding window of unacked
        lines whose combined byte size (line + newline) never exceeds
        RX_BUFFER, instead of waiting for "ok" after every single line.

        Returns True when should_stop asked for a graceful stop: no further
        lines were fed, and every line already in the controller's buffer has
        been acked (a handful of small moves at most, given RX_BUFFER).
        """
        total = len(lines)
        timeout = self.settings.fluidnc_ack_timeout_seconds
        outstanding_bytes: list[int] = []
        next_to_send = 0
        acked = 0
        buffer = ""
        stopping = False

        def pending_bytes() -> int:
            return sum(outstanding_bytes)

        def fill_window() -> None:
            nonlocal next_to_send
            while next_to_send < total:
                line = lines[next_to_send] if rewrite is None else rewrite(lines[next_to_send])
                frame_bytes = len(line) + 1
                if outstanding_bytes and pending_bytes() + frame_bytes > RX_BUFFER:
                    break  # not sent: it is rewritten afresh when the window has room
                lines[next_to_send] = line  # an error message then quotes the line really sent
                conn.sendall((line + "\n").encode("utf-8"))
                outstanding_bytes.append(frame_bytes)
                next_to_send += 1

        fill_window()
        while acked < total:
            if not stopping and should_stop is not None and should_stop():
                stopping = True
            if stopping and not outstanding_bytes:
                return True
            deadline = time.monotonic() + timeout
            response_line: str | None = None
            while time.monotonic() < deadline:
                if "\n" in buffer:
                    raw_line, buffer = buffer.split("\n", 1)
                    candidate = raw_line.strip()
                    if not candidate:
                        continue
                    response_line = candidate
                    break
                chunk = self._recv_text(conn, timeout_seconds=max(0.1, min(0.5, deadline - time.monotonic())))
                if chunk:
                    buffer += chunk.replace("\r", "\n")

            if response_line is None:
                failing_index = acked + 1
                failing_line = lines[failing_index - 1]
                raise RuntimeError(
                    f"FluidNC rejected line {failing_index}: {failing_line} :: "
                    f"Timed out waiting for ok after {failing_line}"
                )

            lower = response_line.lower()
            if lower == "ok":
                outstanding_bytes.pop(0)
                acked += 1
                if progress_callback:
                    progress_callback(acked, total)
                if not stopping:
                    fill_window()
            elif is_failure_response(response_line):
                failing_index = acked + 1
                failing_line = lines[failing_index - 1]
                raise RuntimeError(f"FluidNC rejected line {failing_index}: {failing_line} :: {response_line}")
            # else: ignore unrelated chatter (e.g. status pushes) and keep waiting
        return False

    def _wait_until_idle(self, conn: socket.socket, *, sheet_id: str) -> None:
        timeout = self.settings.fluidnc_idle_timeout_seconds
        deadline = time.monotonic() + timeout
        last_state = "unknown"
        last_status = ""
        while time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            try:
                status_response = self._query_status(
                    conn,
                    timeout_seconds=max(0.1, min(0.5, remaining)),
                )
            except TimeoutError:
                time.sleep(min(0.2, max(0.0, remaining)))
                continue
            except OSError as exc:
                raise RuntimeError(
                    f"FluidNC connection closed while waiting for motion to complete after streaming {sheet_id}: {exc}"
                ) from exc

            controller = parse_status_response(status_response)
            last_state = controller.state.value
            last_status = controller.raw_status
            if controller.is_idle:
                return
            if controller.is_alarm:
                raise RuntimeError(
                    f"FluidNC entered {controller.state.value} while waiting for motion to complete after streaming {sheet_id}: {last_status}"
                )
            if controller.is_hold:
                # The same rule as mid-stream (_stream_line): EMERGENCY STOP is a feed hold; wait for
                # RESUME, however long. Failing here made the outcome of a stop depend on whether it
                # landed in the last buffered moves: the board kept moves it would still draw on
                # resume, under a 'failed' print that never said printed (audit 2026-12-10 F-004).
                deadline = time.monotonic() + timeout
            time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))

        raise RuntimeError(
            f"Timed out waiting for motion to complete after streaming {sheet_id}; FluidNC last state {last_state}"
        )

    def _check_http(self, timeout_seconds: float) -> bool:
        if not self.settings.fluidnc_http_url:
            return False
        try:
            response = httpx.get(self.settings.fluidnc_http_url, timeout=timeout_seconds, follow_redirects=True)
            return response.status_code < 500
        except Exception:  # noqa: BLE001
            return False

    @contextmanager
    def _turn(self, work_seconds: float) -> Iterator[socket.socket]:
        connect = self.settings.fluidnc_connect_timeout_seconds
        with _board_turn(connect + work_seconds), self._connect(connect) as conn:
            yield conn

    @contextmanager
    def _own_stream(self, http_online: bool) -> Iterator[socket.socket]:
        connect = self.settings.fluidnc_connect_timeout_seconds
        if not BOARD.lock.acquire(timeout=connect + self.settings.fluidnc_ack_timeout_seconds):
            raise RuntimeError("FluidNC is busy with another command; print not started")
        try:
            with self._connect(connect) as conn:
                BOARD.stream_conn, BOARD.stream_http_online, BOARD.last_status = conn, http_online, ""
                try:
                    yield conn
                finally:
                    BOARD.stream_conn, BOARD.last_probe = None, None
        finally:
            BOARD.lock.release()

    def _connect(self, timeout_seconds: float) -> socket.socket:
        conn = socket.create_connection((self.host, self.port), timeout=timeout_seconds)
        conn.settimeout(timeout_seconds)
        return conn

    def _query_status(self, conn: socket.socket, *, timeout_seconds: float) -> str:
        conn.sendall(b"?")
        deadline = time.monotonic() + timeout_seconds
        buffer = ""
        while time.monotonic() < deadline:
            buffer += self._recv_text(conn, timeout_seconds=max(0.1, min(0.5, deadline - time.monotonic())))
            match = STATUS_RE.search(buffer)
            if match:
                return match.group(0)
        raise TimeoutError("Timed out waiting for FluidNC status response")

    def _stream_line(
        self, conn: socket.socket, line: str, *, timeout_seconds: float, resendable: bool, where: str
    ) -> FluidNCCommandResult:
        """Send one print line and wait for its ok, surviving an ok the board never delivers.

        Since May, 13 prints died on "Timed out waiting for ok" with the board Idle at the
        position the unacknowledged line commands: it ran the line, the reply was lost. So
        after LOST_OK_PROBE_SECONDS of silence this asks for status on the same socket:
        - Run/Jog/Home: the board is working (a full planner holds back the ok); keep waiting.
        - Hold: the operator paused (E-STOP is a feed hold); wait for RESUME, however long.
        - Alarm: the line will never be acknowledged; fail now with the real reason.
        - Idle with the line still unacknowledged: the ok (or the line) was lost. Send it
          again -- with absolute coordinates a repeated G0/G1/G4 lands where it already is.
          Idle again after the resend: the board has the line either way; carry on.
        Only silence with no status at all for `timeout_seconds` still fails the print.
        """
        conn.sendall((line.rstrip() + "\n").encode("utf-8"))
        BOARD.record("tx", line)
        lines: list[str] = []
        pending = ""
        resent = False
        sent_at = last_heard = next_probe = time.monotonic()
        next_probe += LOST_OK_PROBE_SECONDS
        while time.monotonic() - last_heard < timeout_seconds:
            now = time.monotonic()
            if now >= next_probe:
                conn.sendall(b"?")
                BOARD.record("tx", "?")
                next_probe = now + LOST_OK_PROBE_SECONDS
            chunk = self._recv_text(conn, timeout_seconds=0.5)
            if not chunk:
                continue
            *complete, pending = (pending + chunk).replace("\r", "\n").split("\n")
            for index, raw_line in enumerate(complete):
                text = raw_line.strip()
                if not text:
                    continue
                if not text.startswith("<"):
                    lines.append(text)
                    if text.lower() == "ok":
                        if resent:
                            self._swallow_late_ok(conn, "\n".join([*complete[index + 1 :], pending]))
                        return FluidNCCommandResult(ok=True, command=line, response_lines=lines)
                    if is_failure_response(text):
                        return FluidNCCommandResult(ok=False, command=line, response_lines=lines, error=text)
                    continue
                state = parse_status_response(text).state
                if state in (FluidNCState.RUN, FluidNCState.JOG, FluidNCState.HOME, FluidNCState.HOLD):
                    last_heard = time.monotonic()
                elif state == FluidNCState.ALARM:
                    append_log("plotter", f"FluidNC in Alarm at {where}: {text}", level="error")
                    return FluidNCCommandResult(
                        ok=False, command=line, response_lines=[*lines, text], error=f"FluidNC in Alarm at {where}"
                    )
                elif state == FluidNCState.IDLE and time.monotonic() - sent_at >= LOST_OK_PROBE_SECONDS:
                    if resent or not resendable:
                        if resent:
                            append_log(
                                "plotter", f"FluidNC ok lost twice at {where}; board idle, continuing", level="warning"
                            )
                            return FluidNCCommandResult(ok=True, command=line, response_lines=[*lines, "ok (assumed)"])
                        continue  # not safe to repeat: let the timeout decide, as before
                    dump = BOARD.dump_trace(f"ok lost at {where}: {line}", self._trace_folder())
                    append_log(
                        "plotter",
                        f"FluidNC ok lost at {where}; board idle, resending: {line}; traffic saved to {dump}",
                        level="warning",
                    )
                    conn.sendall((line.rstrip() + "\n").encode("utf-8"))
                    BOARD.record("tx", f"{line} (resend)")
                    resent, sent_at, last_heard = True, time.monotonic(), time.monotonic()
        dump = BOARD.dump_trace(f"no reply at {where}: {line}", self._trace_folder())
        append_log("plotter", f"FluidNC silent at {where}; traffic saved to {dump}", level="error")
        return FluidNCCommandResult(
            ok=False, command=line, response_lines=lines, error=f"Timed out waiting for ok after {line}"
        )

    def _swallow_late_ok(self, conn: socket.socket, pending: str) -> None:
        """After a resend the board may answer twice: the late ok of the first send, then
        the resend's. Taken as the next line's ok, the second one put the stream a line
        ahead, so progress and the pause point were off by one. Nothing else is in flight
        yet, so any ok in this short window belongs to this line.
        """
        deadline = time.monotonic() + LATE_OK_WINDOW_SECONDS
        while time.monotonic() < deadline:
            *complete, pending = pending.replace("\r", "\n").split("\n")
            if any(text.strip().lower() == "ok" for text in complete):
                BOARD.record("rx", "ok (late, swallowed)")
                return
            pending += self._recv_text(conn, timeout_seconds=0.2)

    def _trace_folder(self) -> Path:
        return self.settings.spool_root.parent / "logs" / "fluidnc_lost_ok"

    def _send_regular_command_on_connection(
        self, conn: socket.socket, command: str, *, timeout_seconds: float
    ) -> FluidNCCommandResult:
        conn.sendall((command.rstrip() + "\n").encode("utf-8"))
        lines: list[str] = []
        # A recv can end mid-line ("...>\r\no" then "k\r\n"), and once status reports flow
        # during a print it does: splitting each chunk on its own lost an "ok", the stream
        # waited out its timeout and the print failed (2026-12-09, line 2207). Only complete
        # lines are judged; the tail waits for the next chunk.
        pending = ""
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            chunk = self._recv_text(conn, timeout_seconds=max(0.1, min(0.5, deadline - time.monotonic())))
            if not chunk:
                continue
            *complete, pending = (pending + chunk).replace("\r", "\n").split("\n")
            for raw_line in complete:
                line = raw_line.strip()
                if not line:
                    continue
                lines.append(line)
                lower = line.lower()
                if lower == "ok":
                    return FluidNCCommandResult(ok=True, command=command, response_lines=lines)
                if is_failure_response(line):
                    return FluidNCCommandResult(ok=False, command=command, response_lines=lines, error=line)
        return FluidNCCommandResult(
            ok=False, command=command, response_lines=lines, error=f"Timed out waiting for ok after {command}"
        )

    def _drain(self, conn: socket.socket, *, timeout_seconds: float) -> str:
        previous_timeout = conn.gettimeout()
        conn.settimeout(timeout_seconds)
        chunks: list[str] = []
        try:
            while True:
                text = self._recv_text(conn, timeout_seconds=timeout_seconds)
                if not text:
                    break
                chunks.append(text)
        except OSError:
            pass
        finally:
            conn.settimeout(previous_timeout)
        return "".join(chunks)

    def _recv_text(self, conn: socket.socket, *, timeout_seconds: float) -> str:
        previous_timeout = conn.gettimeout()
        conn.settimeout(timeout_seconds)
        try:
            try:
                data = conn.recv(4096)
                if not data:
                    raise ConnectionAbortedError("Connection closed by FluidNC")
                text = data.decode("utf-8", "replace")
                if conn is BOARD.stream_conn:
                    BOARD.note(text)
                    BOARD.record("rx", text)
                return text
            except TimeoutError:
                return ""
        finally:
            conn.settimeout(previous_timeout)

    def _probe_message(self, probe: FluidNCProbeResult) -> str:
        if probe.ok:
            return (
                f"FluidNC online: HTTP {'online' if probe.http_online else 'offline'}, "
                f"Telnet online, state {probe.controller.state.value}, "
                f"MPos {_format_position(probe.controller.machine_position)}"
            )
        if not probe.telnet_online:
            return (
                f"FluidNC Telnet offline: {probe.telnet_host}:{probe.telnet_port}; "
                f"HTTP {'online' if probe.http_online else 'offline'}"
                + (f" ({probe.last_error})" if probe.last_error else "")
            )
        return f"FluidNC Telnet online but status probe failed: {probe.last_error or probe.last_response or 'unknown response'}"


def is_failure_response(line: str) -> bool:
    """Whether a FluidNC reply line means the command was refused.

    `[MSG:ERR: ...]` matters as much as `error:N`. FluidNC answers a command it will not
    run while in Alarm with `[MSG:ERR: Reset to continue]` and *then* sends `ok`, so
    matching only `error`/`alarm` let the trailing `ok` be read as success: the pen-up was
    logged as done while the pen was still on the paper
    (logs/oracle_supervisor.log:736, four occurrences).

    Accepted false positive: `$SS` reports `[MSG:ERR: Showing startup log from previous
    panic]` informationally. No code path sends `$SS`.
    """
    lower = line.strip().lower()
    return lower.startswith("error") or "alarm" in lower or "[msg:err" in lower


def parse_status_response(response: str) -> FluidNCControllerState:
    match = STATUS_RE.search(response.strip())
    if not match:
        return FluidNCControllerState(raw_status=response.strip())

    raw_state = match.group(1).strip()
    fields = (match.group(2) or "").split("|")
    state = _parse_state(raw_state)
    machine_position: tuple[float, float, float] | None = None
    work_offset: tuple[float, float, float] | None = None
    feed_rate: float | None = None
    spindle_speed: float | None = None
    overrides: tuple[int, int, int] | None = None
    pins = ""
    job_percent: float | None = None
    job_path: str | None = None

    for field in fields:
        if field.startswith("MPos:"):
            values = _parse_float_tuple(field.removeprefix("MPos:"), 3)
            if values is not None:
                machine_position = values[0], values[1], values[2]
        elif field.startswith("WCO:"):
            values = _parse_float_tuple(field.removeprefix("WCO:"), 3)
            if values is not None:
                work_offset = values[0], values[1], values[2]
        elif field.startswith("FS:"):
            values = _parse_float_tuple(field.removeprefix("FS:"), 2)
            if values is not None:
                feed_rate, spindle_speed = values
        elif field.startswith("Ov:"):
            values = _parse_int_tuple(field.removeprefix("Ov:"), 3)
            if values is not None:
                overrides = values[0], values[1], values[2]
        elif field.startswith("Pn:"):
            pins = field.removeprefix("Pn:")
        elif field.startswith("SD:"):  # a file running from the card: SD:12.34,/sd/name.gcode
            percent, separator, path = field.removeprefix("SD:").partition(",")
            values = _parse_float_tuple(percent, 1)
            if separator and values is not None:
                job_percent, job_path = values[0], path

    return FluidNCControllerState(
        state=state,
        machine_position=machine_position,
        work_offset=work_offset,
        feed_rate=feed_rate,
        spindle_speed=spindle_speed,
        overrides=overrides,
        pins=pins,
        job_percent=job_percent,
        job_path=job_path,
        raw_status=match.group(0),
    )


def _g54_offset(reply: str) -> tuple[float, float, float] | None:
    """The G54 work offset from a `$#` reply, or None if the reply has none."""
    match = re.search(r"\[G54:(-?[\d.]+),(-?[\d.]+),(-?[\d.]+)\]", reply)
    return (float(match[1]), float(match[2]), float(match[3])) if match else None


def _parse_state(value: str) -> FluidNCState:
    for state in FluidNCState:
        if value.startswith(state.value):
            return state
    return FluidNCState.UNKNOWN


def _parse_float_tuple(value: str, expected: int) -> tuple[float, ...] | None:
    parts = value.split(",")
    if len(parts) < expected:
        return None
    try:
        return tuple(float(part) for part in parts[:expected])
    except ValueError:
        return None


def _parse_int_tuple(value: str, expected: int) -> tuple[int, ...] | None:
    parts = value.split(",")
    if len(parts) < expected:
        return None
    try:
        return tuple(int(float(part)) for part in parts[:expected])
    except ValueError:
        return None


def _format_position(position: tuple[float, float, float] | None) -> str:
    if position is None:
        return "-"
    return ",".join(f"{axis:.3f}" for axis in position)


def _should_send_line(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped and not stripped.startswith(";"))
