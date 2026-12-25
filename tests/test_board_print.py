"""Printing from the plotter's card, against a simulated board. Nothing here has met the real one."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fluidnc_board import FakeBoard

from neje_oracle.app.supervisor import SupervisorService
from nejedraw_common.config import OracleSupervisorSettings, PlotterSettings
from nejedraw_common.gui_settings import GuiSettings
from nejedraw_common.models import ComponentState, ComponentStatus, PlotterRuntimeState, RuntimeStatus
from nejedraw_common.store import PlotterStore
from plotter_core.fluidnc import board_print
from plotter_core.fluidnc.transport import BOARD, FluidNCTransport, parse_status_response
from plotter_core.machine import _STOP_PRINT

LINES = ["G21", "G90", "G0 Z0"] + [f"G1 X{i / 10:.1f} Y{i / 20:.2f} F1800" for i in range(1, 397)] + ["G0 X0 Y0"]
GCODE = "; a drawing " + "x" * 300 + "\n" + "\n".join(LINES) + "\n"


@pytest.fixture(autouse=True)
def _quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(board_print, "POLL_SECONDS", 0.02)
    monkeypatch.setattr(board_print, "RETRY_SECONDS", (0.05,))
    monkeypatch.setattr(board_print, "SILENCE_SECONDS", 1.0)
    board_print.LEAVING.clear()
    _STOP_PRINT.clear()  # normally the print button's own work; these tests start one level below it


@pytest.fixture
def board() -> Iterator[FakeBoard]:
    fake = FakeBoard()
    yield fake
    fake.close()


def _service(tmp_path: Path, board: FakeBoard) -> SupervisorService:
    return SupervisorService(
        settings=OracleSupervisorSettings(runtime_db_path=tmp_path / "oracle.sqlite3", logs_root=tmp_path / "logs"),
        plotter_settings=PlotterSettings(
            spool_root=tmp_path / "spool",
            db_path=tmp_path / "plotter.sqlite3",
            fluidnc_http_url=board.http_url,
            fluidnc_telnet_host="127.0.0.1",
            fluidnc_telnet_port=board.port,
        ),
    )


def _gui() -> GuiSettings:
    settings = GuiSettings()
    settings.print_from_card = True
    return settings


def _print(service: SupervisorService, done: dict[str, ComponentState] | None = None) -> ComponentState:
    state = service._stream_gcode(GCODE, sheet_id="job", label="JOB", gui_settings=_gui())
    if done is not None:
        done["state"] = state
    return state


def _in_background(service: SupervisorService) -> tuple[threading.Thread, dict[str, ComponentState]]:
    done: dict[str, ComponentState] = {}
    thread = threading.Thread(target=_print, args=(service, done), daemon=True)
    thread.start()
    return thread, done


def _until(ready: Callable[[], bool], what: str) -> None:
    deadline = time.monotonic() + 10
    while not ready():
        assert time.monotonic() < deadline, f"never happened: {what}"
        time.sleep(0.01)


def _shown(service: SupervisorService) -> PlotterRuntimeState:
    return PlotterStore(service.plotter_settings.db_path).load_runtime_state()


def test_status_names_the_file_running_from_the_card() -> None:
    state = parse_status_response("<Run|MPos:1.000,2.000,0.000|FS:0,0|SD:12.34,/sd/nejedraw.gcode>")
    assert (state.job_percent, state.job_path) == (12.34, "/sd/nejedraw.gcode")
    assert parse_status_response("<Idle|MPos:0.000,0.000,0.000|FS:0,0>").job_path is None


def test_a_drawing_is_copied_started_and_followed_to_its_end(tmp_path: Path, board: FakeBoard) -> None:
    service = _service(tmp_path, board)
    state = _print(service)

    assert state.message == "Drawing printed: JOB", state.message
    assert board.drawn == LINES  # the long comment stayed here: the board refuses lines over 255 characters
    assert board.commands.count("$SD/Run=/nejedraw.gcode") == 1
    assert board.connections == 1 and board.wrong_answers == 0
    assert not service.card_print_path.exists() and service.paused_print() is None
    assert not BOARD.taken


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ({"card": "No SD card"}, "No SD card"),
        ({"lose_bytes": 40}, "expected"),
    ],
)
def test_a_bad_copy_never_starts_a_drawing(tmp_path: Path, board: FakeBoard, fault: dict, reason: str) -> None:
    for name, value in fault.items():
        setattr(board, name, value)
    service = _service(tmp_path, board)
    state = _print(service)

    assert state.status == ComponentStatus.ERROR
    assert reason in state.message and "nothing started" in state.message
    assert board.drawn == [] and not any("Run" in command for command in board.commands)
    assert service.paused_print() is None and not service.card_print_path.exists()


def test_a_lost_connection_is_not_a_failed_print(tmp_path: Path, board: FakeBoard) -> None:
    """The reason for all this: the Mac slept, the plotter did not."""
    service = _service(tmp_path, board)
    thread, done = _in_background(service)
    _until(lambda: len(board.drawn) > 40, "drawing")
    board.wifi_off()
    _until(lambda: _shown(service).note == board_print.LOST, "the screen says the link is down")
    before = board.connections
    assert not service.probe_fluidnc(scan=False).online  # what the position readout asks every 1.5 s
    assert not service.probe_fluidnc().online  # nor may it scan the network for another board
    board.wifi_on()
    _until(lambda: _shown(service).note == board_print.DRAWING, "the screen follows again")
    assert board.connections == before + 1
    thread.join(20)

    assert done["state"].message == "Drawing printed: JOB"
    assert board.drawn == LINES


def test_stop_loses_no_line_and_the_rest_resumes_from_the_card(tmp_path: Path, board: FakeBoard) -> None:
    service = _service(tmp_path, board)
    thread, done = _in_background(service)
    _until(lambda: len(board.drawn) > 100, "drawing")
    service.stop_print()
    thread.join(20)

    assert "paused at line" in done["state"].message, done["state"].message
    assert board.state == "Idle", "a stop must not cost the homing"
    assert board.motors_on
    assert board.direct[-1].startswith("G0 Z"), "the pen is lifted after the stop"
    drawn = len(board.drawn)
    sent = int(str(service.paused_print()["sent"]))  # type: ignore[index]
    assert drawn - 45 <= sent <= drawn

    board.drawn.clear()
    service._print_preflight = lambda *_a, **_k: None  # type: ignore[method-assign]
    service._travel_block = lambda *_a, **_k: None  # type: ignore[method-assign]
    assert service.resume_paused_print(_gui()).message.startswith("Drawing printed")
    assert board.drawn[-(len(LINES) - sent) :] == LINES[sent:]


def test_emergency_stop_holds_and_resume_continues(tmp_path: Path, board: FakeBoard) -> None:
    service = _service(tmp_path, board)
    thread, done = _in_background(service)
    _until(lambda: len(board.drawn) > 40, "drawing")
    service.emergency_stop_fluidnc()
    _until(lambda: board.state == "Hold:0", "hold")
    _until(lambda: service.probe_fluidnc().controller.is_hold, "the app sees the hold")
    service.resume_fluidnc()
    thread.join(20)

    assert done["state"].message == "Drawing printed: JOB" and board.drawn == LINES


def test_emergency_stop_reaches_the_plotter_while_the_link_is_down(
    tmp_path: Path, board: FakeBoard, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(board_print, "RETRY_SECONDS", (1.0,))
    service = _service(tmp_path, board)
    thread, _ = _in_background(service)
    _until(lambda: len(board.drawn) > 40, "drawing")
    board.drop_connections()
    _until(lambda: BOARD.stream_conn is None, "link down")
    service.emergency_stop_fluidnc()
    _until(lambda: board.state == "Hold:0", "hold")
    service.stop_print()
    thread.join(20)
    assert board.state == "Idle"


def test_a_restarted_program_picks_the_drawing_up_again(tmp_path: Path, board: FakeBoard) -> None:
    service = _service(tmp_path, board)
    thread, _ = _in_background(service)
    _until(lambda: _shown(service).gcode_lines_sent > 40, "progress")
    board_print.LEAVING.set()  # the program closes
    thread.join(5)
    assert not thread.is_alive() and board.state == "Run"
    board_print.LEAVING.clear()

    again = _service(tmp_path, board)
    assert again.card_print_waiting() and again.is_printing()
    state = again.follow_card_print(_gui())

    assert state.message == "Drawing printed: JOB"
    assert board.drawn == LINES and board.commands.count("$SD/Run=/nejedraw.gcode") == 1
    assert not again.card_print_waiting() and not again.is_printing()


def test_a_power_cut_while_nobody_watched_leaves_a_resume_point(tmp_path: Path, board: FakeBoard) -> None:
    service = _service(tmp_path, board)
    thread, _ = _in_background(service)
    _until(lambda: _shown(service).gcode_lines_sent > 100, "progress")
    board_print.LEAVING.set()
    thread.join(5)
    board_print.LEAVING.clear()
    seen = _shown(service).gcode_lines_sent
    board.power_cycle()

    state = _service(tmp_path, board).follow_card_print(_gui())
    assert state.status == ComponentStatus.ERROR and "Alarm" in state.message
    assert service.paused_print()["sent"] == seen - 20  # type: ignore[index]


def test_a_drawing_stopped_from_another_device_is_not_reported_as_printed(tmp_path: Path, board: FakeBoard) -> None:
    service = _service(tmp_path, board)
    thread, done = _in_background(service)
    _until(lambda: len(board.drawn) > 100 and _shown(service).gcode_lines_sent > 40, "drawing")
    with board._lock:
        board._abort("Idle")
    thread.join(20)
    assert done["state"].status == ComponentStatus.ERROR and "not where the drawing ends" in done["state"].message
    assert service.paused_print() is not None


def test_an_error_in_the_file_is_named(tmp_path: Path, board: FakeBoard) -> None:
    board.fail_at = 150
    state = _print(_service(tmp_path, board))
    assert state.status == ComponentStatus.ERROR and "Invalid gcode" in state.message


def test_another_file_on_the_card_is_left_alone(tmp_path: Path, board: FakeBoard) -> None:
    service = _service(tmp_path, board)
    service.plotter_settings.spool_root.mkdir(parents=True, exist_ok=True)
    (service.plotter_settings.spool_root / "job.gcode").write_text(GCODE)
    service.card_print_path.write_text(
        json.dumps({"sheet_id": "job", "label": "JOB", "kind": "Drawing", "done_before": 0, "whole_total": None,
                    "started_at": "2026-12-25T10:00:00+00:00"})
    )  # fmt: skip
    board.files["other.gcode"] = GCODE.encode()
    board.run_file("other.gcode")

    state = service.follow_card_print(_gui())
    assert "another file" in state.message
    assert board.state == "Run" and not service.card_print_path.exists()


def test_the_default_still_streams(tmp_path: Path, board: FakeBoard) -> None:
    service = _service(tmp_path, board)
    state = service._stream_gcode("G0 X1 Y1\nG0 X0 Y0\n", sheet_id="s", label="S", gui_settings=GuiSettings())
    assert state.message == "Drawing printed: S"
    assert board.files == {} and board.direct[:2] == ["G0 X1 Y1", "G0 X0 Y0"]
    assert _shown(service).status == RuntimeStatus.OPERATOR_PAUSED


def test_the_transport_reports_an_unreachable_board_before_anything_starts(tmp_path: Path) -> None:
    settings = PlotterSettings(spool_root=tmp_path, fluidnc_http_url="http://127.0.0.1:9", fluidnc_telnet_port=9)
    with pytest.raises(RuntimeError, match="nothing started"):
        board_print.print_from_board(
            FluidNCTransport(settings),
            gcode=GCODE,
            sheet_id="job",
            progress_callback=lambda *_: None,
            should_stop=lambda: False,
            notice=lambda _text: None,
            on_start=lambda: pytest.fail("must not be recorded as started"),
        )
    assert not BOARD.taken
