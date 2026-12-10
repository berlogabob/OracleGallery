"""The persistent machine rail: what the operator can always reach.

Jog, homing, pen and work zero do not belong to a workspace. Bringing the machine up is
one continuous job -- connect, home, set zero, mark, run -- and it used to be spread across
four tabs. These controls live in a rail visible from every screen (LightBurn's docked
laser window, Mainsail's locked status panel, FluidNC's own ESP3D-WebUI all do the same;
ISA-101 states the rule: displays organised by task, "not on P&IDs").

One home per action. SET WORK ZERO lives at the end of the jog flow -- it is literally the
last step of jogging to the paper origin -- and START PRINT lives on the next-action button.
The rail used to render SET WORK ZERO twice (its own card plus the next-action button
whenever zero was unset), which meant the single most consequential rail control appeared
as a pair of identical buttons two cards apart.
"""

from __future__ import annotations

from typing import Any

from nicegui import ui

from nejedraw_common.gui_settings import WORK_ZERO_ANCHORS

from ..context import GuiContext
from ..ui import (
    button_pad,
    card,
    helper_text,
    primary_action_button,
    safe_action_button,
    stop_button,
)


def render_machine_rail(ctx: GuiContext) -> None:
    """Machine control that never changes with navigation."""
    with ui.column().classes("machine-rail"):
        if ctx.oracle:  # START PRINT here is the Oracle sheet queue; the drawing tool prints from CREATE
            _next_action(ctx)
        _jog_and_zero(ctx)


def _next_action(ctx: GuiContext) -> None:
    """The readiness state machine as a control.

    The button renders only when the next action's home is *this button* -- starting a
    print. When the next step is setting work zero, the hint points at the SET WORK ZERO
    control below instead of growing an identical twin of it; two buttons for one
    irreversible machine action is how the wrong one gets pressed.
    """

    async def run() -> None:
        if ctx.next_action_key == "start_print":
            await ctx.start_print()

    with card("Next action", compact=True):
        ctx.next_action_button = primary_action_button("—", run).classes("w-full")
        ctx.next_action_hint = helper_text("—")
        ctx.blockers_label = ui.label("blockers: —").classes("oracle-helper")


def _jog_and_zero(ctx: GuiContext) -> None:
    with card("Manual motion", compact=True):
        ctx.ready_labels["motion_hint"] = helper_text("—")
        with ui.row().classes("gap-2 items-end"):
            ctx.fields["jog_step"] = (
                ui.select(
                    {1.0: "1", 5.0: "5", 10.0: "10", 25.0: "25", 50.0: "50", 100.0: "100"},
                    value=1.0,
                    label="Step mm",
                )
                .props("dense outlined")
                .classes("w-24")
            )
            ctx.fields["jog_feed"] = (
                ui.number("Feed mm/min", value=1000, min=1, step=100).props("dense outlined").classes("w-24")
            )
        # A real cross. The middle cell used to hold Y-, which put the two Y buttons on the
        # same row as X- and X+ and left the pad reading as four scattered buttons.
        # Laid out as the operator sees the bed: machine 0,0 is the top-left homing corner and
        # Y+ moves the pen toward them, so Y- sits on top and Y+ at the bottom.
        with button_pad():
            ui.label("")
            safe_action_button("Y-", ctx.jog_y_negative)
            ui.label("")
            safe_action_button("X-", ctx.jog_x_negative)
            safe_action_button("0", ctx.go_to_work_zero).tooltip(
                "Go to work zero: pen up, then move to the chosen anchor point of the drawing."
            )
            safe_action_button("X+", ctx.jog_x_positive)
            ui.label("")
            safe_action_button("Y+", ctx.jog_y_positive)
            ui.label("")
        # Same 3-column pad as the jog cross, so every rail button shares one column rule.
        # Homing is routine setup, not a caution action (audit F-022/F-026); the pen pair were
        # once bare text with no button chrome (audit F-007, F-023).
        with button_pad():
            safe_action_button("HOME X", lambda: ctx.home_axis("X"))
            safe_action_button("HOME ALL", ctx.home_xy)
            safe_action_button("HOME Y", lambda: ctx.home_axis("Y"))
            safe_action_button("PEN UP", ctx.pen_up)
            ui.label("")
            safe_action_button("PEN DOWN", ctx.pen_down)
        anchor_buttons: dict[str, Any] = {}

        def select_anchor(anchor: str) -> None:
            ctx.settings.work_zero_anchor = anchor
            ctx._save_settings()
            for button in anchor_buttons.values():
                button.props(remove="color outline").props("flat")
            anchor_buttons[anchor].props(remove="flat").props("color=primary outline")
            ctx.refresh_canvas_map()

        with button_pad():
            for anchor, symbol in zip(WORK_ZERO_ANCHORS, "↖↑↗←•→↙↓↘", strict=True):
                button = safe_action_button(symbol, lambda anchor=anchor: select_anchor(anchor))
                button.tooltip(anchor.replace("_", " ").title())
                anchor_buttons[anchor] = button
                if ctx.settings.work_zero_anchor == anchor:
                    button.props(remove="flat").props("color=primary outline")
        # Zeroing concludes the jog flow: fix paper, jog to the upper-left origin, lower Z
        # to pen contact, then confirm. It moves the machine's idea of where the sheet is,
        # hence the danger treatment.
        # Danger-outline, not a fourth danger fill: the re-audit found four identical
        # red fills on one screen diluting the stop family (F-114). Consequential, not a stop.
        stop_button("SET WORK ZERO", ctx.set_work_zero).classes("w-full").tooltip(
            "Fix paper, jog to the chosen drawing anchor point, lower Z and set pen contact, then confirm."
        )
        ctx.ready_labels["message"] = ui.label("-").classes("oracle-helper path-label")
        # On every tab: where the current drawing lands on the canvas, before PRINT refuses it.
        ctx.canvas_map = ui.html("")
        ctx.refresh_canvas_map()
