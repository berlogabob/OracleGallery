"""Generative workspace: p5.js sketch capture and direct plotter print."""

from __future__ import annotations

import contextlib
import re
import time
from xml.parsers import expat

from nicegui import app, ui
from starlette.requests import Request
from starlette.responses import JSONResponse

from nejedraw_common.gui_settings import GUI_DEFAULTS
from plotter_core.text import shx

from ....blocks.imaging.modes import polylines_to_svg
from ....blocks.patterns import bank
from .. import ui as oracle
from ..context import GuiContext
from ..settings_io import load_gui_settings
from ..ui import card, client_timer, helper_text

STREAM: dict = {"enabled": False, "busy": False, "next_at": 0.0}
_ROUTES_REGISTERED = False


def should_send_frame(stream: dict) -> bool:
    """Whether the stream tick should pull a frame and plot it.

    It used to also require bytes in a shared capture buffer. That buffer is gone: the
    browser no longer pushes SVG at us, so there is nothing to check but our own state.
    """
    # next_at is process-wide like STREAM itself: two open tabs share one interval, not two.
    return bool(stream["enabled"]) and not bool(stream["busy"]) and time.monotonic() >= stream.get("next_at", 0.0)


async def _handle_text_fonts(request: Request) -> JSONResponse:
    """List the SHX fonts that actually load, for the sketch's font picker."""
    return JSONResponse({"fonts": shx.list_fonts()})


async def _handle_text_paths(request: Request) -> JSONResponse:
    """Render text to mm polylines so the sketch can draw it as a layer."""
    params = request.query_params
    text = params.get("text", "")
    font = params.get("font", "")
    if not font:
        fonts = shx.list_fonts()
        if not fonts:
            return JSONResponse({"ok": False, "error": "No usable SHX fonts installed"}, status_code=500)
        font = fonts[0]
    try:
        cap_height = float(params.get("h", "10"))
        polylines = shx.text_polylines(text, font=font, cap_height_mm=cap_height)
        width_mm, height_mm = shx.text_extents(text, font=font, cap_height_mm=cap_height)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse(
        {
            "ok": True,
            "polylines": [[[round(x, 3), round(y, 3)] for x, y in line] for line in polylines],
            "width_mm": round(width_mm, 3),
            "height_mm": round(height_mm, 3),
        }
    )


def sketch_canvas_mm(settings) -> tuple[float, float]:
    """Drawable extent for the sketch, in mm.

    The direct-SVG path offsets the whole drawing by the origin
    (plotter_core/gcode/direct_svg.py), so a canvas the full width of the sheet would
    run off the bed by exactly that origin. Subtract it here rather than let
    generate_absolute_svg_gcode clamp the overhang away.
    """
    width = float(settings.sheet_width_mm) - float(settings.direct_svg_origin_x_mm)
    height = float(settings.sheet_height_mm) - float(settings.direct_svg_origin_y_mm)
    return max(10.0, width), max(10.0, height)


def _handle_pattern_bank(request: Request) -> JSONResponse:
    """Serve the SVG motif bank plus the canvas extent the sketch should use.

    Sync on purpose: load_bank() parses every SVG in the folder, and Starlette runs a
    plain `def` handler in a threadpool. As `async def` that parsing would block the
    event loop for every connected client.
    """
    width_mm, height_mm = sketch_canvas_mm(load_gui_settings())
    motifs = bank.load_bank()
    return JSONResponse(
        {
            "ok": True,
            "canvas": {"width_mm": round(width_mm, 3), "height_mm": round(height_mm, 3)},
            "motifs": {
                name: [[[round(x, 4), round(y, 4)] for x, y in line] for line in polylines]
                for name, polylines in motifs.items()
            },
        }
    )


def register_routes() -> None:
    """Register the generative SVG API endpoint."""
    global _ROUTES_REGISTERED

    if _ROUTES_REGISTERED:
        return

    app.add_api_route("/api/text/fonts", _handle_text_fonts, methods=["GET"])
    app.add_api_route("/api/text/paths", _handle_text_paths, methods=["GET"])
    app.add_api_route("/api/patterns/bank", _handle_pattern_bank, methods=["GET"])
    _ROUTES_REGISTERED = True


async def current_sketch_svg() -> bytes:
    """Read the frame the sketch has on screen, via the contract it exposes.

    The sketch used to POST its SVG into a process-global slot that the node editor also
    wrote to, so a texture could be plotted by the sketch's timer. Pulling on demand means
    there is one producer and no slot to confuse.
    """
    try:
        svg = await ui.run_javascript(
            "document.getElementById('generative-frame')?.contentWindow?.currentSvg?.() ?? ''",
            timeout=5.0,
        )
    except Exception as exc:  # noqa: BLE001 - no client, no iframe yet, or the call timed out
        raise ValueError("Could not read the sketch. Open the generative screen and let it draw.") from exc
    if not svg:
        raise ValueError("The sketch has not drawn a frame yet.")
    return str(svg).encode("utf-8")


def stamp_lift_budget(svg_bytes: bytes, budget: int) -> bytes:
    """Add a non-default pen-lift budget to the root SVG tag."""
    if budget >= 1024:
        return svg_bytes

    root_start = None
    parser = expat.ParserCreate()

    def find_root(_name: str, _attributes: dict[str, str]) -> None:
        nonlocal root_start
        root_start = parser.CurrentByteIndex
        raise StopIteration

    parser.StartElementHandler = find_root
    try:
        parser.Parse(svg_bytes, True)
    except StopIteration:
        pass
    except expat.ExpatError:
        return svg_bytes

    if root_start is None:
        return svg_bytes
    root_name = re.compile(rb"<(?:[A-Za-z][\w.-]*:)?svg(?=[\s/>])").match(svg_bytes, root_start)
    if root_name is None:
        return svg_bytes

    attribute = f'data-neje-lift-budget="{budget}"'.encode()
    existing_attribute = re.compile(
        rb"(?:\s+[^\s=/>]+\s*=\s*(?:\"[^\"]*\"|'[^']*'))*?"
        rb"(?P<space>\s+)data-neje-lift-budget\s*=\s*(?:\"[^\"]*\"|'[^']*')"
    ).match(svg_bytes, root_name.end())
    if existing_attribute:
        start = existing_attribute.start("space")
        return svg_bytes[:start] + existing_attribute.group("space") + attribute + svg_bytes[existing_attribute.end() :]

    return svg_bytes[: root_name.end()] + b" " + attribute + svg_bytes[root_name.end() :]


def build_sketch_canvas() -> None:
    """The p5 editor itself. No card: on the CREATE screen the editor is the canvas."""
    oracle.embedded_page("/generative/index.html", element_id="generative-frame")


def build_sketch_controls(ctx: GuiContext) -> oracle.Section:
    """Print and stream controls for the sketch. Talk to the iframe by id, not by handle.

    Returns the print coroutine so the CREATE screen's shared print strip can dispatch to
    it; the card itself carries no print button there.
    """
    with card("Send to plotter", compact=True):
        origin_label = helper_text("Origin X/Y: — / — mm (set on SETUP)")

        def update_origin_label() -> None:
            origin_x = ctx.fields.get("direct_svg_origin_x_mm")
            origin_y = ctx.fields.get("direct_svg_origin_y_mm")
            if origin_x is not None and origin_y is not None:
                origin_label.set_text(f"Origin X/Y: {origin_x.value} / {origin_y.value} mm (set on SETUP)")

        client_timer(1.0, update_origin_label)

        async def print_sketch(quiet: bool = False) -> bool | None:
            """True printed, False refused or failed, None when there was no frame to print."""
            # "Capture" is gone as a concept: there is nothing to capture into. The button
            # reads the frame that is on screen right now, which is what an operator
            # pressing PRINT expects it to mean.
            try:
                svg_bytes = await current_sketch_svg()
            except ValueError as exc:
                if not quiet:
                    ui.notify(str(exc), color="warning")
                return None
            svg_bytes = stamp_lift_budget(svg_bytes, int(getattr(ctx.settings, "lift_budget", 1024)))
            return await ctx.print_svg_payload(svg_bytes, f"generative_{time.strftime('%Y%m%d_%H%M%S')}.svg")

        def push_stream_state() -> None:
            seconds = max(5, float(stream_interval.value or GUI_DEFAULTS["stream_interval_seconds"]))
            # Telling a browser that is not attached is a no-op, not a failure: this
            # runs from a once-timer at load and from headless tests with no client.
            with contextlib.suppress(Exception):
                ui.run_javascript(
                    f"""const frame = document.getElementById('generative-frame');
                        frame?.contentWindow?.postMessage({{type: 'stream', enabled: {str(STREAM["enabled"]).lower()}, seconds: {seconds}}}, '*');"""
                )

        def _apply_stream(enabled: bool) -> None:
            STREAM["enabled"] = enabled
            ctx.settings.stream_enabled = enabled
            ctx.save_settings()
            push_stream_state()

        # The arm gate: streaming prints real ink unattended, every interval, forever.
        # Arming shows what one frame costs and waits for an explicit ARM -- flicking a
        # switch is how an hour-per-frame stream gets started by accident.
        with ui.dialog().props("persistent") as arm_dialog, card():
            oracle.section_title("Arm streaming?")
            helper_text("Every interval, the frame on screen is printed with real ink, unattended.")
            arm_estimate = ui.label("-").classes("text-xs font-bold")

            def arm_stream() -> None:
                _apply_stream(True)
                arm_dialog.close()
                ui.notify("Streaming armed", color="warning")

            def cancel_arm() -> None:
                arm_dialog.close()
                ctx.fields["stream_enabled"].set_value(False)

            with ui.row().classes("items-center gap-2"):
                oracle.safe_action_button("CANCEL", cancel_arm)
                oracle.danger_action_button("ARM STREAM", arm_stream)

        async def stream_toggled(event) -> None:
            if not bool(event.value):
                if STREAM["enabled"]:
                    _apply_stream(False)
                    ui.notify("Stream stopped", color="info")
                return
            if STREAM["enabled"]:
                return  # already armed (e.g. the switch restored from settings)
            try:
                svg_bytes = await current_sketch_svg()
                arm_estimate.set_text(oracle.svg_cost_line(ctx, svg_bytes))
            except ValueError as exc:
                arm_estimate.set_text(f"Could not estimate the current frame: {exc}")
            arm_dialog.open()

        def interval_changed(_: object) -> None:
            ctx.settings.stream_interval_seconds = max(
                5.0, float(stream_interval.value or GUI_DEFAULTS["stream_interval_seconds"])
            )
            ctx.save_settings()
            push_stream_state()

        # The switch renders from the persisted setting, so it has to start there too --
        # STREAM is a module global that outlives the page but not the process.
        STREAM["enabled"] = bool(ctx.settings.stream_enabled)
        with ui.row().classes("items-center gap-2"):
            ctx.fields["stream_enabled"] = ui.switch(
                "Stream to plotter (auto-print each captured frame)",
                value=STREAM["enabled"],
                on_change=stream_toggled,
            )
            stream_interval = (
                oracle.number_field(
                    "Interval s",
                    value=ctx.settings.stream_interval_seconds,
                    min=5,
                    step=1,
                    on_change=interval_changed,
                )
                .props("dense outlined")
                .classes("w-28")
            )
            ctx.fields["stream_interval_seconds"] = stream_interval

        # Tell the freshly-built iframe what the switch already says. Without this the
        # switch came back ON after a reload while nothing streamed: push_stream_state()
        # only ever ran from the change handlers, so the new iframe was never told, and
        # toggling off-then-on was the only way to start it.
        client_timer(2.0, push_stream_state, once=True)

        async def _stream_tick() -> None:
            if not should_send_frame(STREAM):
                return
            STREAM["busy"] = True
            try:
                # quiet=True matters here: with no browser attached the pull raises, and
                # this runs every 3 seconds forever on an unattended machine. A toast per
                # tick would bury the log the run is judged by.
                printed = await print_sketch(quiet=True)  # blocks (io_bound) while plotting
            finally:
                STREAM["busy"] = False
                STREAM["next_at"] = time.monotonic() + max(5.0, float(ctx.settings.stream_interval_seconds))
            if printed is False:
                # A refusal (offline, Alarm, no work zero) repeats every tick, each one a
                # preflight against the board -- the probing pattern that panicked it.
                _apply_stream(False)
                with contextlib.suppress(Exception):
                    ctx.fields["stream_enabled"].set_value(False)

        # ponytail: line-by-line ok-wait transport (~1 line/RTT) is the throughput ceiling; set NEJE_FLUIDNC_STREAMING=char_count for char-counting GRBL streaming if frames lag

        client_timer(3.0, _stream_tick)

        return oracle.Section(print=print_sketch, print_label="PRINT SKETCH")


CAP_HEIGHT_MM = (1.0, 200.0)
TEXT_WIDTH_MM = (20.0, 2000.0)


def _within(limits: tuple[float, float], value: object) -> bool:
    try:
        return limits[0] <= float(value) <= limits[1]  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False


def _font_name(font: str) -> str:
    """The font as the menu names it: the SHX files carry no readable name of their own."""
    return font.removeprefix("zz").strip("_").replace("_", " ").upper()


def _font_options(fonts: list[str]) -> dict[str, str]:
    """Each font as its name without the file prefix, beside a sample drawn in the font itself.

    The menu listed file names (zzBVFNTL, zzCDM_NC, ...): the fonts could only be told apart by
    trying each (audit 2026-12-10 F-012). The SHX files carry no readable name of their own.
    """
    options: dict[str, str] = {}
    for font in fonts:
        width_mm, height_mm = shx.text_extents("Abc 123", font=font, cap_height_mm=4.0)
        sample = polylines_to_svg(
            shx.text_polylines("Abc 123", font=font, cap_height_mm=4.0),
            width_mm=width_mm,
            height_mm=height_mm,
            pen_width_mm=0.3,
        )
        options[font] = f'<span class="font-option"><span>{_font_name(font)}</span>{sample}</span>'
    return options


def build_text(ctx: GuiContext, preview_slot: object = None, *, actions: bool = True) -> oracle.Section | None:
    """Single-stroke SHX text: preview, then print through the direct-SVG path."""
    fonts = shx.list_fonts()
    if not fonts:
        with oracle.card("Line text"):
            helper_text("No usable SHX fonts found in assets/fonts/shx.")
        return None
    # The fonts that draw accents and Cyrillic lead the menu: they are the ones a refusal below
    # sends the operator to, and they were 31st, 37th and 38th of 38.
    fonts.sort(key=lambda font: bool(shx.fit_text("\u00e9\u0436", font)[1]))

    # render_card builds the knobs itself, but every knob's handler already calls refresh().
    # Handing the name a handle once the card exists keeps those call sites unaware of it.
    card_handle: dict[str, oracle.RenderCard] = {}

    def refresh() -> None:
        handle = card_handle.get("handle")
        if handle is not None:
            handle.refresh()

    settings = ctx.settings
    font_select: ui.select
    align_select: ui.select
    text_input: ui.textarea
    # The last valid sizes: what the preview and the print use while a field holds a half-typed number.
    last = {"cap": float(settings.text_cap_height_mm), "width": float(settings.text_max_width_mm)}

    def keep(name: str, value: object) -> None:
        setattr(settings, name, value)
        refresh()

    def keep_and_save(name: str, value: object) -> None:
        keep(name, value)
        ctx.save_settings()

    def text_controls() -> None:
        nonlocal font_select, align_select, text_input
        font_select = (
            ui.select(
                _font_options(fonts),
                value=settings.text_font if settings.text_font in fonts else fonts[0],
                label="Font",
                on_change=lambda event: keep_and_save("text_font", str(event.value)),
            )
            .props("dense outlined options-html")
            .classes("w-full")
        )

        def size_changed(key: str, name: str, limits: tuple[float, float], value: object) -> None:
            if _within(limits, value):
                last[key] = float(value)  # type: ignore[arg-type]
                keep(name, last[key])

        with oracle.toolbar(full_width=True):
            # No min=: nicegui clamps to it on blur, so -5 silently became 1 and the preview shrank to a
            # speck. Out of range now marks the field and the last valid size stays (audit 2026-12-10 F-009).
            sizes = [
                oracle.number_field(
                    label,
                    value=last[key],
                    step=step,
                    validation={
                        f"{limits[0]:g} to {limits[1]:g} mm": lambda value, limits=limits: _within(limits, value)
                    },
                    on_change=lambda event, key=key, name=name, limits=limits: size_changed(
                        key, name, limits, event.value
                    ),
                )
                .props("dense outlined")
                .classes("w-32")
                .tooltip(tip)
                for label, key, name, limits, step, tip in (
                    ("Cap height mm", "cap", "text_cap_height_mm", CAP_HEIGHT_MM, 1, "The height of a capital letter."),
                    (
                        "Max width mm",
                        "width",
                        "text_max_width_mm",
                        TEXT_WIDTH_MM,
                        10,
                        "Longer lines wrap at a space to stay inside this width: the paper's width less its margins.",
                    ),
                )
            ]
            align_select = oracle.select(
                {"left": "Left", "center": "Centre", "right": "Right"},
                value=settings.text_align if settings.text_align in ("left", "center", "right") else "left",
                label="Align",
                on_change=lambda event: keep_and_save("text_align", str(event.value)),
            )
        # rows, not autogrow: Quasar measures autogrow while this pane is still hidden, so the field
        # came up one line high with its label over the text (audit 2026-12-10 F-013).
        text_input = (
            ui.textarea(
                "Text",
                value=settings.text_content,
                on_change=lambda event: keep("text_content", str(event.value or "")),
            )
            .props("dense outlined rows=6")
            .classes("w-full")
        )
        # Typed text and sizes go to disk when the field is left, not on every key.
        for control in (text_input, *sizes):
            control.on("blur", lambda _: ctx.save_settings())

    def render_text() -> oracle.Render:
        typed = str(text_input.value or "")
        font = str(font_select.value)
        text, missing = shx.fit_text(typed, font)
        if missing:
            able = [_font_name(other) for other in fonts if not shx.fit_text(typed, other)[1]]
            more = f" and {len(missing) - 8} more" if len(missing) > 8 else ""
            raise ValueError(
                f"{_font_name(font)} cannot draw {' '.join(missing[:8])}{more}. "
                + (f"Fonts that can draw this text: {', '.join(able)}." if able else "No font here can draw it.")
            )
        if not text.strip():
            raise ValueError("Type some text first.")
        cap_height_mm, max_width_mm = last["cap"], last["width"]
        text = shx.wrap_text(text, font=font, cap_height_mm=cap_height_mm, max_width_mm=max_width_mm)
        width_mm, height_mm = shx.text_extents(text, font=font, cap_height_mm=cap_height_mm)
        if width_mm > max_width_mm + 0.5:
            # Only a single word can still be too wide after wrapping: name it.
            word = max(
                text.split("\n"), key=lambda line: shx.text_extents(line, font=font, cap_height_mm=cap_height_mm)[0]
            )
            raise ValueError(
                f"'{word.strip()}' is {width_mm:.0f} mm wide at this size; the max width is {max_width_mm:.0f} mm. "
                "Lower the cap height or raise the max width."
            )
        polylines = shx.text_polylines(text, font=font, cap_height_mm=cap_height_mm, align=str(align_select.value))
        return oracle.Render(polylines=polylines, width_mm=width_mm, height_mm=height_mm, name=f"text_{font}")

    card_handle["handle"] = oracle.render_card(
        ctx,
        title="Line text",
        helper="Single-stroke engraving fonts. One pen pass per letter, no outlines to fill.",
        controls=text_controls,
        render=render_text,
        button_label="PRINT TEXT",
        preview_slot=preview_slot,
        actions=actions,
        too_big_advice="Lower the cap height or the max width.",
        # The one number a notice needs before it is printed: does the block fit the paper.
        cost_suffix=lambda result: f". Text block {result.width_mm:.0f} x {result.height_mm:.0f} mm",
    )
    refresh()
    handle = card_handle["handle"]
    return oracle.Section(refresh=handle.refresh, print=handle.print, print_label="PRINT TEXT", ready=handle.ready)
