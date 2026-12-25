"""Connection workspace: FluidNC connectivity, recovery, and manual motion.

One column, one builder. All handlers live on `ctx` (shared with Calibration).
"""

from __future__ import annotations

from typing import Any

from nicegui import ui

from ..context import GuiContext
from ..ui import (
    card,
    client_timer,
    helper_text,
    mini_metric,
    number_control,
    primary_action_button,
    safe_action_button,
    stop_button,
    toolbar,
)
from ..ui import (
    switch as toggle_switch,
)


def build(ctx: GuiContext) -> None:
    with ui.column().classes("w-full gap-2"):
        # FluidNC connection
        with card("FluidNC Connection", compact=True):
            helper_text("Connect and recover the controller. Jog and homing are in the left rail.")
            with ui.row().classes("gap-2"):
                ctx.lock_while_printing(
                    primary_action_button("CONNECT", lambda: ctx.check_fluidnc(scan=False, pressed=True))
                )
                ctx.lock_while_printing(safe_action_button("SCAN LAN", ctx.scan_fluidnc))
            with ui.grid(columns=4).classes("w-full gap-1"):
                for key, label in (
                    ("webui", "Browser UI"),
                    ("telnet", "Control channel"),
                    ("pins", "Limit switches"),
                    ("modal", "Machine mode"),
                ):
                    ctx.fluidnc_labels[key] = mini_metric(label)
            # The status bar owns the machine state chip and position readout; these keys
            # survive invisibly for context.update_fluidnc_labels and the workspace test.
            for key in ("state", "mpos"):
                stub = ui.label("")
                stub.set_visibility(False)
                ctx.fluidnc_labels[key] = stub
            message = helper_text("Not connected")  # wraps: one clipped line hid the reason (audit 2026-12-10 F-011)
            ctx.fluidnc_labels["message"] = message
            # The address detail rode along as its own cryptic line ("- · :23" before any
            # connection). It is diagnostic, not operational: a tooltip on the message.
            target = ui.label("")
            target.set_visibility(False)
            ctx.fluidnc_labels["target"] = target
            message.tooltip("Hover shows the message; the target address lives in the logs and SCAN LAN output.")

            ui.separator()
            # Recovery belongs beside the connection it recovers, as a row -- it was a
            # whole card for three buttons. The checklist card is gone with it: three lines
            # of static prose, of which the one operational fact is now the helper above.
            # RESET / ABORT is pushed to the far edge: the audit measured it 7-8px from
            # RESUME (F-003), one mouse-slip from aborting instead of resuming.
            with ui.row().classes("w-full gap-2 items-center"):
                helper_text("Recovery (alarm or hold only):")
                # Each is live only in the state it clears (and while the state is unknown).
                ctx.recovery_buttons[("alarm",)] = safe_action_button("UNLOCK", ctx.unlock_alarm)
                ctx.recovery_buttons[("hold", "door")] = safe_action_button("RESUME", ctx.resume_after_hold)
                ui.element("div").classes("status-spacer")
                # Outlined, not filled: the red fill is the emergency stop's and a destructive confirm's.
                stop_button("RESTART BOARD", ctx.restart_board)
                stop_button("RESET / ABORT", ctx.soft_reset)

        def set_print_from_card(event: Any) -> None:
            ctx.settings.print_from_card = bool(event.value)
            ctx.save_settings()

        with card("Printing", compact=True):
            ctx.fields["print_from_card"] = toggle_switch(
                "PRINT FROM THE PLOTTER'S CARD",
                value=ctx.settings.print_from_card,
                on_change=set_print_from_card,
            )
            helper_text(
                "ON: the whole drawing is copied to the microSD card in the plotter and drawn from there, so this Mac "
                "can sleep. Pen-up height cannot be tuned while it draws. OFF: this Mac sends it line by line and must "
                "stay awake. Not yet tried on the real plotter."
            )

        with card("Controller settings", compact=True):
            helper_text(
                "Saved in the board's own config file. Acceleration drives every move; max travel is the "
                "canvas (0,0 = homing corner, top-left). Read them, change, WRITE TO BOARD."
            )
            with toolbar():
                for name, label in (
                    ("x_accel", "X accel mm/s²"),
                    ("y_accel", "Y accel mm/s²"),
                    ("x_travel", "X max travel mm"),
                    ("y_travel", "Y max travel mm"),
                ):
                    number_control(
                        ctx.controller_fields,
                        name,
                        label=label,
                        value=None,
                        default=0,
                        min_value=1,
                        on_change=lambda: None,
                    )
            with toolbar():
                ctx.lock_while_printing(
                    safe_action_button("READ FROM BOARD", lambda: ctx.load_controller_settings(pressed=True))
                )
                ctx.lock_while_printing(stop_button("WRITE TO BOARD", ctx.write_controller_settings))

        # Defer the initial async probe until the page event loop is running.
        client_timer(0.1, lambda: ctx.check_fluidnc(scan=False), once=True)
        client_timer(3.0, ctx.load_controller_settings, once=True)
