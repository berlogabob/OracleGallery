"""Print from the microSD card in the plotter: the board runs the file, this computer watches.

FluidNCTransport.send feeds a drawing line by line, so a sleeping Mac or a WiFi gap stops it.
Here the whole file goes to the card first and `$SD/Run` starts it; from then on losing the
connection only means not seeing the drawing until the connection is back.

Written against the FluidNC 4.1.1 source and tests/fluidnc_board.py, not yet a real board.
"""

from __future__ import annotations

import re
import threading
import time
from bisect import bisect_right
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from itertools import accumulate
from pathlib import Path

import httpx

from nejedraw_common.logging import append_log
from nejedraw_common.models import FluidNCControllerState

from .transport import (
    BOARD,
    FluidNCTransport,
    PrintStopRequested,
    _g54_offset,
    _keep_awake,
    _should_send_line,
    is_failure_response,
    parse_status_response,
    prune_spool,
)

# One fixed name: the card never fills up, and no drawing's name is left on it.
BOARD_FILE = "nejedraw.gcode"
# The board reads ahead of the pen: 16 planned moves, the one being planned and the one waiting.
READ_AHEAD_LINES = 20
POLL_SECONDS = 1.0
SILENCE_SECONDS = 10.0
START_SECONDS = 10.0
HOLD_SECONDS = 30.0
RETRY_SECONDS = (2.0, 5.0, 10.0, 30.0)  # each try costs the board a socket, so they thin out

COPYING = "Copying to the plotter. Keep this Mac awake."
DRAWING = "Drawing from its own card. This Mac can sleep."
LOST = "No connection, still drawing. Reconnecting."
STOP_WAITS = "STOP not delivered. To stop now, cut its power."


# Set when the program is closing: stop watching and leave the plotter drawing.
LEAVING = threading.Event()


class LeftDrawing(RuntimeError):
    """The program is closing while the plotter draws from its card; it can be followed again later."""


class _Link:
    """The one connection to the board during a card print, replaced when it drops."""

    def __init__(self, transport: FluidNCTransport) -> None:
        self.transport = transport
        self.said: deque[str] = deque(maxlen=50)  # what the board said besides status reports
        self._pending = ""

    @property
    def up(self) -> bool:
        return BOARD.stream_conn is not None

    def connect(self) -> None:
        conn = self.transport._connect(self.transport.settings.fluidnc_connect_timeout_seconds)
        BOARD.stream_conn, BOARD.stream_http_online, BOARD.last_status = conn, True, ""
        self._pending = ""
        self.transport._drain(conn, timeout_seconds=0.2)

    def drop(self) -> None:
        conn, BOARD.stream_conn = BOARD.stream_conn, None
        if conn is not None:
            with suppress(OSError):
                conn.close()

    def send(self, data: bytes) -> None:
        if (conn := BOARD.stream_conn) is None:
            raise ConnectionAbortedError("not connected to the plotter")
        conn.sendall(data)

    def command(self, command: str, *, timeout_seconds: float) -> list[str]:
        if (conn := BOARD.stream_conn) is None:
            raise ConnectionAbortedError("not connected to the plotter")
        result = self.transport._send_regular_command_on_connection(conn, command, timeout_seconds=timeout_seconds)
        if not result.ok and result.message.startswith("Timed out"):
            raise TimeoutError(result.message)  # a dead connection, not an answer
        return result.response_lines

    def status(self) -> FluidNCControllerState:
        """One status report. Silence is a dead connection: a sleeping Mac's socket never says so."""
        self.send(b"?")
        deadline = time.monotonic() + SILENCE_SECONDS
        while time.monotonic() < deadline:
            if (conn := BOARD.stream_conn) is None:
                break
            text = self._pending + self.transport._recv_text(conn, timeout_seconds=0.5)
            *complete, self._pending = text.replace("\r", "\n").split("\n")
            state = None
            for line in filter(None, map(str.strip, complete)):
                if line.startswith("<"):
                    state = parse_status_response(line)
                else:
                    self.said.append(line)
            if state is not None:
                return state
        raise TimeoutError("the plotter did not answer a status request")

    def complaint(self) -> str:
        return next((line for line in reversed(self.said) if is_failure_response(line)), "")


@contextmanager
def _hold_board(transport: FluidNCTransport) -> Iterator[_Link]:
    """Keep the board for the whole print, connected or not.

    While the link is down nothing else may try the board either: the screen polls the position
    every 1.5 s, and each of those probes would be a new socket on a board busy drawing.
    """
    settings = transport.settings
    if not BOARD.lock.acquire(timeout=settings.fluidnc_connect_timeout_seconds + settings.fluidnc_ack_timeout_seconds):
        raise RuntimeError("FluidNC is busy with another command; print not started")
    BOARD.card_print = True
    link = _Link(transport)
    try:
        yield link
    finally:
        link.drop()
        BOARD.card_print, BOARD.last_probe = False, None
        BOARD.lock.release()


def print_from_board(
    transport: FluidNCTransport,
    *,
    gcode: str,
    sheet_id: str,
    progress_callback: Callable[[int, int], None],
    should_stop: Callable[[], bool],
    notice: Callable[[str], None],
    on_start: Callable[[], None],
    attach: bool = False,
) -> Path:
    """Copy `gcode` to the card, start it and follow it to its end. Same outcomes as send().

    `on_start` runs just before the board is told to draw: from there the drawing survives this
    program. `attach` follows a drawing that an earlier run of the program started.
    Progress is what the board has read, rounded down; a stop reports the line to resume from.
    """
    gcode_path = transport.settings.spool_root / f"{sheet_id}.gcode"
    # Only the lines the board runs: a comment longer than its 255 characters would end the job.
    commands = [line.strip() for line in gcode.splitlines() if _should_send_line(line)]
    if not commands:
        raise RuntimeError("Nothing to draw: the G-code has no commands")
    body = ("\n".join(commands) + "\n").encode("utf-8")
    ends = list(accumulate(len(command.encode("utf-8")) + 1 for command in commands))

    if not attach:
        prune_spool(transport.settings.spool_root, transport.settings.spool_retention_days)
        gcode_path.write_text(gcode, encoding="utf-8")

    with _hold_board(transport) as link:
        if not attach:
            notice(COPYING)
            with _keep_awake():
                _copy_to_card(transport, body)
                if should_stop():
                    raise PrintStopRequested(f"print stopped before it started: {sheet_id}")
                link.connect()
                _check_copy(link, len(body))
                if not (state := link.status()).is_idle:
                    raise RuntimeError(f"FluidNC is not idle: {state.state.value}")
                on_start()
                # Never sent twice. Its "ok" comes when the whole file has run, not now.
                link.send(f"$SD/Run=/{BOARD_FILE}\n".encode())
        _follow(link, commands, ends, progress_callback, should_stop, notice, started=attach)
    return gcode_path


def _copy_to_card(transport: FluidNCTransport, body: bytes) -> None:
    settings = transport.settings
    url = (settings.fluidnc_http_url or f"http://{settings.fluidnc_telnet_host}").rstrip("/")
    try:
        response = httpx.post(
            f"{url}/upload",
            # The board compares the size only when it is in the address, as <file name>S.
            params={f"{BOARD_FILE}S": len(body), "dontlist": "yes"},
            files={"myfile[]": (BOARD_FILE, body, "application/octet-stream")},
            timeout=30.0,
        )
        answer = response.json().get("status", "") if response.is_success else f"HTTP {response.status_code}"
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        raise RuntimeError(f"The drawing was not copied to the plotter's card, nothing started: {exc}") from exc
    if str(answer).lower() != "ok":
        raise RuntimeError(f"The plotter's card refused the drawing, nothing started: {answer}")


def _check_copy(link: _Link, size: int) -> None:
    """Half a file would run and stop somewhere arbitrary, so the card's own listing has the last word."""
    listing = "\n".join(link.command("$SD/List", timeout_seconds=60.0))
    found = re.search(rf"\[FILE: /?{re.escape(BOARD_FILE)}\|SIZE:(\d+)", listing, re.IGNORECASE)
    if found is None or int(found[1]) != size:
        on_card = "no such file" if found is None else f"{found[1]} bytes"
        raise RuntimeError(f"The copy on the plotter's card is wrong, nothing started: {on_card}, expected {size}")


def _follow(
    link: _Link,
    commands: list[str],
    ends: list[int],
    progress: Callable[[int, int], None],
    should_stop: Callable[[], bool],
    notice: Callable[[str], None],
    *,
    started: bool,
) -> None:
    """Watch the drawing until the board is Idle at its end. A lost connection is never an outcome."""
    total = len(commands)
    lines = failures = 0
    start_by = time.monotonic() + START_SECONDS

    def stopped() -> PrintStopRequested:
        # Behind the pen, never ahead of it: a few moves are drawn twice and none is missing.
        if lines:
            progress(max(0, lines - READ_AHEAD_LINES), total)
        return PrintStopRequested("print stopped by operator while drawing from the card")

    while True:
        if LEAVING.is_set():
            raise LeftDrawing("the plotter keeps drawing from its card")
        try:
            if not link.up:
                link.connect()
            state = link.status()
            if failures or lines == 0:
                notice(DRAWING)
            failures = 0
            if state.job_path is not None and state.job_percent is not None:
                if state.job_path.rsplit("/", 1)[-1].lower() != BOARD_FILE:
                    raise RuntimeError(f"The plotter is drawing another file from its card: {state.job_path}")
                started = True
                # Shown with 2 decimals: take the least it can mean.
                lines = bisect_right(ends, (state.job_percent - 0.005) / 100.0 * ends[-1])
                progress(lines, total)
            if state.is_alarm:
                raise RuntimeError(f"FluidNC in Alarm: {link.complaint() or state.raw_status}")
            if state.job_path is None:
                if state.is_idle and (started or "ok" in link.said):
                    if _at_the_end(link, commands, state):
                        progress(total, total)
                        return
                    if should_stop():
                        raise stopped()
                    raise RuntimeError("The plotter is idle, but not where the drawing ends: something else stopped it")
                if state.is_idle and (link.complaint() or time.monotonic() > start_by):
                    raise RuntimeError(f"The plotter did not start the drawing: {link.complaint() or 'no answer'}")
                started = started or not state.is_idle
            if should_stop():
                _halt(link)
                raise stopped()
            LEAVING.wait(POLL_SECONDS)
        except OSError as exc:
            if link.up:
                append_log("plotter", f"Connection lost during a card print: {exc}", level="warning")
            link.drop()
            notice(STOP_WAITS if should_stop() else LOST)
            LEAVING.wait(RETRY_SECONDS[min(failures, len(RETRY_SECONDS) - 1)])
            failures += 1


def _halt(link: _Link) -> None:
    """Hold, wait for the machine to stand still, then drop the job: a reset while it still
    moves is an Alarm and costs the homing; from a completed hold it goes to Idle."""
    link.send(b"!")
    deadline = time.monotonic() + HOLD_SECONDS
    while not (state := link.status()).raw_status.startswith("<Hold:0"):
        if state.is_alarm or time.monotonic() > deadline:
            raise RuntimeError(f"The plotter did not come to a stop: {link.complaint() or state.raw_status}")
        time.sleep(0.1)
    link.send(b"\x18")
    deadline = time.monotonic() + HOLD_SECONDS
    while not (state := link.status()).is_idle:
        if state.is_alarm or time.monotonic() > deadline:
            raise RuntimeError(f"The plotter did not go idle after the stop: {link.complaint() or state.raw_status}")
        time.sleep(0.1)
    # The reset switches the motors off, and off by command they stayed off at the next move.
    link.command("$ME", timeout_seconds=5.0)


def _at_the_end(link: _Link, commands: list[str], state: FluidNCControllerState) -> bool:
    """Idle with no job is a finished drawing only where the drawing ends: a stop from another
    device leaves the same report. Unknown positions count as finished, as when streaming."""
    end: dict[str, float] = {}
    for command in reversed(commands):
        if re.match(r"G0*[01]\b", command):
            for axis, value in re.findall(r"([XY])(-?\d+(?:\.\d*)?)", command):
                end.setdefault(axis, float(value))
        if len(end) == 2:
            break
    offset = _g54_offset("\n".join(link.command("$#", timeout_seconds=5.0)))
    if offset is None or state.machine_position is None or len(end) < 2:
        return True
    return all(abs(state.machine_position[index] - offset[index] - end[axis]) < 0.1 for index, axis in enumerate("XY"))
