"""The drawing-tool split (planning/2026-11-27_DRAWING_TOOL_SPLIT_PLAN.md): plotter_core is the
shared machine half and must not reach into either app."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
CORE = SRC / "plotter_core"


def _imports(path: Path) -> list[str]:
    names = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.append(node.module)
        elif isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
    return names


def test_plotter_core_imports_nothing_from_the_apps() -> None:
    offenders = [
        f"{path.relative_to(CORE)}: {name}"
        for path in CORE.rglob("*.py")
        for name in _imports(path)
        if (name.startswith("neje_oracle") and not name.startswith("neje_oracle.shared")) or name.startswith("oracle")
    ]
    assert offenders == []


def test_image_and_pattern_generation_never_import_the_exhibition() -> None:
    drawing = [SRC / "neje_oracle" / "blocks" / "imaging", SRC / "neje_oracle" / "blocks" / "patterns"]
    offenders = [
        f"{path.relative_to(SRC)}: {name}"
        for root in drawing
        for path in root.rglob("*.py")
        for name in _imports(path)
        if name.startswith("oracle")
    ]
    assert offenders == []


def test_the_drawing_tool_never_reads_the_firebase_queue(monkeypatch: pytest.MonkeyPatch) -> None:
    from neje_oracle.blocks.gui import context  # noqa: PLC0415
    from neje_oracle.shared.gui_settings import GuiSettings  # noqa: PLC0415

    monkeypatch.setattr(context, "load_gui_settings", lambda *a, **k: GuiSettings())

    def no_queue(**_kwargs):  # type: ignore[no-untyped-def]
        raise AssertionError("neje-draw read the Firebase queue")

    monkeypatch.setattr(context, "read_queue_status", no_queue)
    ctx = context.GuiContext(oracle=False)

    assert ctx._queue() == {}
    assert ctx.settings.system_mode == "test"
    assert ctx.active_workspace["value"] != "print"
