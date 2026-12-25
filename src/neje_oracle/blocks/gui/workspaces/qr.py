"""QR workspace: type a link or text, get a scannable code drawn in single-pen strokes.

Every knob lives on ctx.settings directly, like GRID, and is saved the moment it changes.
The geometry is blocks/imaging/qr.py; this file is the knobs, the double-exposure picture
(shared with IMAGE, like GRID), and the render handed to the shared print strip.
"""

from __future__ import annotations

import io
from collections.abc import Callable
from typing import Any

from nicegui import ui
from PIL import Image, ImageOps

from ...imaging.modes import Polylines, image_to_polylines
from ...imaging.qr import DEFAULT_CORE, qr_grid, qr_polylines
from .. import ui as oracle
from ..context import GuiContext
from ..support import read_upload_event_payload
from ..ui import helper_text, number_control, select, switch, text_input
from .image import STATE

ERROR_LABELS = {"L": "L (7%)", "M": "M (15%)", "Q": "Q (25%)", "H": "H (30%)"}
STYLE_LABELS = {
    "fill": "Solid squares",
    "dots": "Round dots",
    "bars": "Rounded bars",
    "connected": "Circuit (connected)",
    "squares": "Square rings",
    "diagonal": "Herringbone lines",
}
FRAME_LABELS = {"none": "No frame", "lines": "Double line", "ticks": "Ruler ticks"}
BORDER_OPTIONS = {0: "none", 1: "1 module", 2: "2 modules", 4: "4 modules (spec)"}
# IMAGE modes that read as a picture behind a code: continuous lines, not dots (a dot
# field fights the module grid and reads as noise).
EXPOSURE_MODES = ("flow", "hatch", "crosshatch", "spiral", "wave", "squiggle", "contour", "edges", "trace")
# The double-exposure picture is sampled at this pitch, floored at two nibs.
EXPOSURE_CELL_MM = 1.0

_overlay_cache: dict[tuple[Any, ...], Polylines] = {}


def _square(data: bytes) -> bytes:
    """Centre-crop to a square, so a portrait is not squashed into the code."""
    with Image.open(io.BytesIO(data)) as opened:
        image = ImageOps.exif_transpose(opened).convert("L")
    side = min(image.size)
    left, top = (image.width - side) // 2, (image.height - side) // 2
    buffer = io.BytesIO()
    image.crop((left, top, left + side, top + side)).save(buffer, format="PNG")
    return buffer.getvalue()


def _overlay(settings: Any, side_mm: float) -> Polylines:
    data = STATE["bytes"]
    if not data:
        raise ValueError("Double exposure needs a picture: upload one here or on IMAGE.")
    pen = float(settings.pen_width_mm)
    mode = str(settings.qr_exposure_mode)
    key = (hash(data), mode, round(side_mm, 3), pen)
    if key not in _overlay_cache:
        _overlay_cache.clear()  # one picture at a time; a new key means the old one is stale
        _overlay_cache[key] = image_to_polylines(
            _square(data),
            mode=mode,
            width_mm=side_mm,
            height_mm=side_mm,
            cell_mm=max(EXPOSURE_CELL_MM, 2 * pen),
            min_stroke_mm=pen * 0.5,
        )
    return _overlay_cache[key]


def render(settings: Any) -> oracle.Render:
    text = str(settings.qr_text or "")
    border = int(settings.qr_border)
    size_mm = float(settings.qr_size_mm)
    overlay = None
    if settings.qr_exposure:
        grid = qr_grid(text, error_correction=str(settings.qr_error_correction), border=border)
        overlay = _overlay(settings, size_mm * grid.n / (grid.n - 2 * grid.border))
    polylines, side_mm = qr_polylines(
        text,
        size_mm=size_mm,
        pen_width_mm=float(settings.pen_width_mm),
        style=str(settings.qr_style),
        error_correction=str(settings.qr_error_correction),
        border=border,
        frame=str(settings.qr_frame),
        overlay=overlay,
        core=float(settings.qr_core),
    )
    name = "qr_exposure" if overlay is not None else f"qr_{settings.qr_style}"
    return oracle.Render(polylines=polylines, width_mm=side_mm, height_mm=side_mm, name=name)


def build_section(ctx: GuiContext, *, preview_slot: Any = None) -> oracle.Section:
    settings = ctx.settings
    card_handle: dict[str, oracle.RenderCard] = {}
    hooks: dict[str, Callable[[], None]] = {}

    def refresh() -> None:
        handle = card_handle.get("handle")
        if handle is not None:
            handle.refresh()

    def set_setting(key: str, value: Any) -> None:
        if getattr(settings, key) != value:
            setattr(settings, key, value)
            ctx.save_settings()
            refresh()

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
            FRAME_LABELS,
            value=str(settings.qr_frame),
            label="Frame",
            on_change=lambda e: set_setting("qr_frame", str(e.value)),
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
            "Every style keeps the three corner squares solid, inks the centre of each dark square "
            "and leaves the centre of each light one bare: that is all a phone reads. "
            "Higher error correction survives smudges but needs a bigger code."
        )
        ui.separator()
        switch(
            "Double exposure (picture through the code)",
            value=bool(settings.qr_exposure),
            on_change=lambda e: set_setting("qr_exposure", bool(e.value)),
        )
        select(
            {mode: mode for mode in EXPOSURE_MODES},
            value=str(settings.qr_exposure_mode),
            label="Picture drawn as",
            on_change=lambda e: set_setting("qr_exposure_mode", str(e.value)),
        )
        number_control(
            ctx.fields,
            "qr_core",
            label="Core size",
            value=float(settings.qr_core),
            default=DEFAULT_CORE,
            min_value=0.3,
            max_value=0.9,
            step=0.05,
            tooltip="How much of each square stays pure code. Smaller shows more picture and scans less reliably.",
            on_change=lambda: set_setting("qr_core", float(ctx.fields["qr_core"].value or DEFAULT_CORE)),
        )
        picture_label = helper_text("")

        def show_picture() -> None:
            picture_label.set_text(
                f"Picture: {STATE['name']}" if STATE["bytes"] else "Picture: none (shared with IMAGE)"
            )

        async def handle_upload(event: Any) -> None:
            try:
                name, data = await read_upload_event_payload(event)
            except Exception as exc:  # noqa: BLE001
                ui.notify(f"Image upload failed: {exc}", color="negative")
                return
            if not data:
                ui.notify("Image upload failed: file is empty", color="negative")
                return
            STATE["name"], STATE["bytes"] = name, data
            show_picture()
            refresh()

        oracle.file_upload("Drop a picture for double exposure", handle_upload)
        show_picture()
        hooks["show_picture"] = show_picture

    handle = oracle.render_card(
        ctx,
        title="QR code",
        helper="Dark squares are inked inset half a nib, so squares stay apart on paper.",
        controls=controls,
        render=lambda: render(settings),
        travel_default=False,
        preview_slot=preview_slot,
        actions=False,
    )
    card_handle["handle"] = handle
    handle.refresh()

    def on_show() -> None:
        # IMAGE may have loaded a different picture while this pane was hidden.
        hooks["show_picture"]()
        if settings.qr_exposure:
            refresh()

    return oracle.Section(refresh=handle.refresh, print=handle.print, print_label="PRINT QR", on_show=on_show)
