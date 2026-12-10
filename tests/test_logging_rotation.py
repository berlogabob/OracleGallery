from __future__ import annotations

from pathlib import Path

from nejedraw_common.logging import rotate_if_large


def test_a_log_past_its_budget_keeps_one_previous_file(tmp_path: Path) -> None:
    """oracle_supervisor.log grew to 3.6 MB and every log refresh read all of it."""
    log = tmp_path / "oracle_supervisor.log"
    log.write_text("x" * 20, encoding="utf-8")
    rotate_if_large(log, max_bytes=100)
    assert log.exists()

    log.write_text("y" * 200, encoding="utf-8")
    rotate_if_large(log, max_bytes=100)
    assert not log.exists()
    assert (tmp_path / "oracle_supervisor.log.1").read_text(encoding="utf-8") == "y" * 200

    rotate_if_large(tmp_path / "missing.log", max_bytes=100)  # no file yet: nothing to do
