"""SETUP > HISTORY: what ran, how it ended, and the drawing to print again.

Every direct print already wrote a plot_jobs row and kept its SVG in the spool; the only
way to see either was sqlite3 and ls. A failed 2-hour print's reason sat in a table nobody
could open from the GUI.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from nicegui import ui

from nejedraw_common.store import PlotterStore

from ..context import GuiContext
from ..ui import card, helper_text, micro_label, safe_action_button, toolbar


@dataclass(frozen=True)
class HistoryRow:
    when: str
    name: str
    status: str
    error: str
    svg: Path | None  # None: the drawing is no longer in the spool, so it cannot be reprinted


def print_history(db_path: Path, spool_root: Path, limit: int = 20) -> list[HistoryRow]:
    rows = []
    for job in PlotterStore(db_path).recent_jobs(limit):
        base, _, from_line = str(job["sheet_id"]).partition("__from")
        if base.startswith("frame_"):
            continue  # frame trace laps are positioning moves, not prints
        svg = next(iter(sorted((spool_root / "uploaded_svg").glob(f"{base}_*.svg"))), None)
        name = svg.stem.removeprefix(f"{base}_") if svg else base
        if from_line:
            name += f" (resumed from line {from_line})"
        try:
            when = datetime.fromisoformat(str(job["updated_at"])).astimezone().strftime("%d.%m %H:%M")
        except ValueError:
            when = str(job["updated_at"])
        rows.append(HistoryRow(when, name, str(job["status"]), str(job["error"]), svg))
    return rows


def build(ctx: GuiContext) -> ui.card:
    settings = ctx.supervisor.plotter_settings
    with card(
        "Recent prints", "Newest first. REPRINT prints the same drawing with today's settings.", compact=True
    ) as root:
        box = ui.column()

        def repaint() -> None:
            box.clear()
            rows = print_history(settings.db_path, settings.spool_root)
            with box:
                if not rows:
                    helper_text("No prints yet. Every print started from CREATE or VERIFY is listed here.")
                for row in rows:
                    with toolbar(full_width=True):
                        helper_text(row.when)
                        micro_label(row.status)
                        helper_text(row.name)
                        if row.svg is not None:
                            safe_action_button("REPRINT", lambda svg=row.svg, name=row.name: reprint(svg, name))
                    if row.error:
                        helper_text(row.error)

        async def reprint(svg: Path, name: str) -> None:
            await ctx.print_svg_payload(svg.read_bytes(), f"{name}.svg")
            repaint()

        safe_action_button("REFRESH", repaint)
    repaint()
    return root
