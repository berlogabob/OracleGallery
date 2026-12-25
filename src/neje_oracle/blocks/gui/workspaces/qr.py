"""QR workspace: type a link or text, get a scannable code drawn in single-pen strokes.

Every knob lives on ctx.settings directly, like GRID. The geometry is blocks/imaging/qr.py;
this file is only the knobs and the render handed to the shared print strip.
"""

from __future__ import annotations

from typing import Any

from ...imaging.qr import qr_polylines
from .. import ui as oracle
from ..context import GuiContext
from ..ui import helper_text, number_control, select, text_input

ERROR_LABELS = {"L": "L (7%)", "M": "M (15%)", "Q": "Q (25%)", "H": "H (30%)"}
STYLE_LABELS = {"fill": "Solid squares", "dots": "Round dots"}
BORDER_OPTIONS = {0: "none", 1: "1 module", 2: "2 modules", 4: "4 modules (spec)"}


def render(settings: Any) -> oracle.Render:
    polylines, side_mm = qr_polylines(
        str(settings.qr_text or ""),
        size_mm=float(settings.qr_size_mm),
        pen_width_mm=float(settings.pen_width_mm),
        style=str(settings.qr_style),
        error_correction=str(settings.qr_error_correction),
        border=int(settings.qr_border),
    )
    return oracle.Render(polylines=polylines, width_mm=side_mm, height_mm=side_mm, name="qr")


def build_section(ctx: GuiContext, *, preview_slot: Any = None) -> oracle.Section:
    settings = ctx.settings
    card_handle: dict[str, oracle.RenderCard] = {}

    def set_setting(key: str, value: Any) -> None:
        if getattr(settings, key) != value:
            setattr(settings, key, value)
            ctx.save_settings()
            handle = card_handle.get("handle")
            if handle is not None:
                handle.refresh()

    def controls() -> None:
        text_input(
            "Link or text",
            value=str(settings.qr_text),
            on_change=lambda e: set_setting("qr_text", str(e.value or "")),
        )
        number_control(
            ctx.fields,
            "qr_size_mm",
            label="Size mm",
            value=float(settings.qr_size_mm),
            default=40.0,
            min_value=5,
            step=5,
            tooltip="Edge to edge of the code itself; the quiet zone is extra blank paper around it.",
            on_change=lambda: set_setting("qr_size_mm", float(ctx.fields["qr_size_mm"].value or 40.0)),
        )
        select(
            STYLE_LABELS,
            value=str(settings.qr_style),
            label="Style",
            on_change=lambda e: set_setting("qr_style", str(e.value)),
        )
        select(
            ERROR_LABELS,
            value=str(settings.qr_error_correction),
            label="Error correction",
            on_change=lambda e: set_setting("qr_error_correction", str(e.value)),
        )
        select(
            BORDER_OPTIONS,
            value=int(settings.qr_border),
            label="Quiet zone",
            on_change=lambda e: set_setting("qr_border", int(e.value)),
        )
        helper_text(
            "Higher error correction survives smudges but needs more modules, so it needs a bigger code. "
            "Round dots keep the three corner squares solid so phones can still find the code."
        )

    handle = oracle.render_card(
        ctx,
        title="QR code",
        helper="Each dark square is hatched solid with the current pen, inset half a nib so modules stay apart.",
        controls=controls,
        render=lambda: render(settings),
        travel_default=False,
        preview_slot=preview_slot,
        actions=False,
    )
    card_handle["handle"] = handle
    handle.refresh()
    return oracle.Section(refresh=handle.refresh, print=handle.print, print_label="PRINT QR")
