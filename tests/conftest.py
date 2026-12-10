"""Sandbox every machine-writable root before neje_oracle is imported.

`PlotterSettings`/`UploaderSettings`/`OracleSupervisorSettings` read their defaults
via `os.getenv` in dataclass field defaults, which are evaluated once when the class
body executes — i.e. at import time. Setting these here (pytest imports conftest before
any test module, and this file imports nothing from neje_oracle) is what makes the
redirect stick.

Without it the suite writes real G-code into the repo's own `spool/`: a plain
`generate_dry_run_sheet()` with no explicit `spool_root` falls back to
`PlotterSettings().spool_root`. Test runs then leave operational artefacts behind and
mix with genuine print history.

Read-only asset roots (`NEJE_PLOTTER_PLACEHOLDER_ROOT`, tinybee config) are deliberately
NOT redirected — tests need the real bundled symbols.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

_SANDBOX = Path(tempfile.mkdtemp(prefix="neje-tests-"))

# Assignment, not setdefault: .env is loaded with setdefault later, so whatever we set
# here wins, and a developer's real .env cannot redirect tests back onto live data.
os.environ["NEJE_PLOTTER_SPOOL_ROOT"] = str(_SANDBOX / "spool")
os.environ["NEJE_PLOTTER_DB_PATH"] = str(_SANDBOX / "runtime" / "plotter.sqlite3")
os.environ["NEJE_UPLOADER_SESSION_ROOT"] = str(_SANDBOX / "sessions_raw")
os.environ["NEJE_UPLOADER_PUBLIC_ROOT"] = str(_SANDBOX / "sessions_public")
os.environ["NEJE_UPLOADER_DB_PATH"] = str(_SANDBOX / "runtime" / "uploader.sqlite3")
os.environ["NEJE_ORACLE_RUNTIME_DB_PATH"] = str(_SANDBOX / "runtime" / "oracle_runtime.sqlite3")
os.environ["NEJE_ORACLE_LOGS_ROOT"] = str(_SANDBOX / "logs")
# save_gui_settings() writes this file. Unsandboxed, any test that persists settings
# overwrites the operator's live machine calibration (sheet size, feeds, Z heights).
os.environ["NEJE_GUI_SETTINGS_PATH"] = str(_SANDBOX / "runtime" / "gui_settings.json")
# .env points at the real board. A test that probes without a fake transport must get
# "connection refused" here, not a socket into a print in progress.
os.environ["NEJE_PLOTTER_FLUIDNC_TELNET_HOST"] = "127.0.0.1"
os.environ["NEJE_PLOTTER_FLUIDNC_HOST"] = "127.0.0.1"
os.environ["NEJE_PLOTTER_FLUIDNC_HTTP_URL"] = ""


def pytest_report_header() -> str:
    return f"neje sandbox roots: {_SANDBOX}"


@pytest.fixture(autouse=True)
def _fresh_board_probe_cache() -> None:
    """The transport reuses a probe for a second process-wide; tests must not see each other's."""
    from plotter_core.fluidnc.transport import BOARD  # noqa: PLC0415

    BOARD.last_probe = None
    BOARD.identity = None
    from neje_oracle.blocks.gui.context import _SHARED_SETTINGS  # noqa: PLC0415

    _SHARED_SETTINGS.clear()  # one GuiSettings per process; each test is its own process


@pytest.fixture(autouse=True)
def _no_operator_last_image(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The GUI restores the operator's last upload from runtime/; tests must not read or write it."""
    from neje_oracle.blocks.gui.workspaces import image  # noqa: PLC0415

    monkeypatch.setattr(image, "LAST_IMAGE_DIR", tmp_path / "last_image")
