"""Shared components for the operator GUI.

Every helper here emits a **semantic class name** (`oracle-card`, `oracle-helper`) that
PAGE_STYLE styles once from tokens.py. Workspaces compose components; they do not style.
That is what the ratchets in tests/test_gui_design_system.py enforce -- before this file
grew, 226 `.classes()` literals and 77 hex values were spread across the view code, with
23 near-identical copies of the same card block.

Components exist here because a count justified them, not because they seemed tidy:
card 28, section title 30, dense-outlined controls 34, action rows 25.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import re
import tempfile
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from nicegui import background_tasks, run, ui

from nejedraw_common.pathops import order_strokes
from plotter_core.gcode.direct_svg import anchor_offset
from plotter_core.gcode.svg_gcode import svg_to_polylines_mm

from ..imaging.modes import Polylines, polylines_to_svg, travel_length_mm, travel_preview_svg
from .support import estimate_svg_seconds

# --- actions --------------------------------------------------------------------
# Three intents, three styles. The prior audit raised DS-BTN-1 (5 differently styled
# primary actions) and DS-COL-1 (gold meaning both STOP and HOME ALL).


def primary_action_button(label: str, on_click: Callable[..., Any]) -> Any:
    """The one action that advances the task on this card."""
    return (
        ui.button(label, on_click=on_click, color=None)
        .props("dense unelevated")
        .classes("oracle-btn oracle-btn-primary")
    )


def safe_action_button(label: str, on_click: Callable[..., Any]) -> Any:
    """Reversible: generate, refresh, preview."""
    return ui.button(label, on_click=on_click, color=None).props("dense flat").classes("oracle-btn oracle-btn-safe")


def danger_action_button(label: str, on_click: Callable[..., Any]) -> Any:
    """Stops something, loses something, or moves the machine unexpectedly."""
    return (
        ui.button(label, on_click=on_click, color=None)
        .props("dense unelevated")
        .classes("oracle-btn oracle-btn-danger")
    )


def stop_button(label: str, on_click: Callable[..., Any]) -> Any:
    """Halts the current print, or opens the confirm for something that aborts, overwrites or
    deletes: danger-outlined -- loud, but subordinate to the e-stop. The danger *fill* is the
    emergency stop's and a destructive Confirm's only (audit 2026-12-10 F-016).

    The audit's one sev-4 (F-001): the two most consequential controls were the only raw
    Quasar buttons in the app, STOP PRINT white-on-gold at 1.7:1. Both now carry the
    danger hue the operator has already learned, at two distinct weights.
    """
    return ui.button(label, on_click=on_click, color=None).props("dense flat").classes("oracle-btn oracle-btn-stop")


def estop_button(label: str, on_click: Callable[..., Any]) -> Any:
    """THE emergency stop. One per app: filled danger, heaviest button on screen."""
    return (
        ui.button(label, on_click=on_click, color=None).props("dense unelevated").classes("oracle-btn oracle-btn-estop")
    )


def nudge_button(label: str, on_click: Callable[..., Any]) -> Any:
    """Slider fine-trim (- / +): quiet, sized by its narrow grid track."""
    return (
        ui.button(label, on_click=on_click, color=None)
        .props("dense flat")
        .classes("oracle-btn oracle-btn-nudge w-full")
    )


# --- structure ------------------------------------------------------------------


@contextmanager
def card(title: str | None = None, helper: str | None = None, *, compact: bool = False) -> Any:
    """The workspace building block: a panel with an optional title and helper line.

    Replaces 23 hand-written copies of card + bold label + helper_text. `compact=True`
    is the workspace card (tight padding, full width); the default is the dialog card.
    """
    classes = "oracle-card compact-card w-full" if compact else "oracle-card"
    with ui.card().classes(classes) as element:
        if title:
            section_title(title)
        if helper:
            helper_text(helper)
        yield element


def section_title(text: str) -> Any:
    return ui.label(text).classes("oracle-card-title")


def helper_text(text: str) -> Any:
    """Explanatory line under a title. Was 31 helper calls plus 13 hand-inlined copies."""
    return ui.label(text).classes("oracle-helper")


def micro_label(text: str) -> Any:
    """Tiny uppercase column/group label. The third helper-text treatment the audit found
    (10px bold uppercase in a near-token rust), made one component in the real token."""
    return ui.label(text).classes("oracle-micro-label")


@contextmanager
def toolbar(full_width: bool = False) -> Any:
    """A row of actions or controls. Covers the `items-center gap-2` row, 25 of them."""
    classes = "oracle-toolbar" + (" oracle-toolbar-wide" if full_width else "")
    with ui.row().classes(classes) as element:
        yield element


@contextmanager
def button_pad() -> Any:
    """The rail's 3-column button grid: the jog pad and the work-zero anchor pad share one rule."""
    with ui.grid(columns=3).classes("jog-pad") as element:
        yield element


@contextmanager
def workspace() -> Any:
    """The scrolling column every workspace opens with -- 7 copy-pasted wrappers."""
    with ui.column().classes("oracle-workspace") as element:
        yield element


def mini_metric(label: str, *, extra_classes: str = "", style: str = "") -> Any:
    """div.mini-metric > label.label(label) > label.value("-"); returns the value handle."""
    classes = f"mini-metric {extra_classes}".strip()
    with ui.element("div").classes(classes) as element:
        if style:
            element.style(style)
        ui.label(label).classes("label")
        return ui.label("-").classes("value")


def embedded_page(src: str, *, element_id: str = "") -> Any:
    """An iframe onto one of the pages under the /generative static mount.

    Always fills its pane: the fixed-height form (900px, then min(px, 62vh)) put an editor
    with its own scrollbar inside a scrolling page -- the measured shape of the old CREATE
    screen. An editor is a canvas; the pane it sits in decides its size.
    """
    props = f'src="{src}"' + (f' id="{element_id}"' if element_id else "")
    return ui.element("iframe").props(props).classes("oracle-embed oracle-embed-fill")


def metric_line(text: str = "-") -> Any:
    """A one-line cost/extent readout under a preview. Returns the handle to set_text on."""
    return ui.label(text).classes("oracle-metric-line")


def preview_pane() -> Any:
    """The SVG preview box every render path drops its output into."""
    return ui.html().classes("preview-frame")


def preview_message(text: str) -> str:
    """What an empty preview says instead of nothing: the reason, or the next step.

    A blank grey pane with the reason in a 12px line of another card read as 'broken'
    (audit 2026-12-10 F-008, F-035).
    """
    return f'<div class="preview-message">{html.escape(text)}</div>'


_TOO_BIG = re.compile(r"SVG extends to ([\d.]+)mm which exceeds the ([\d.]+)mm (width|height) limit")


def plain_render_error(message: str, advice: str = "Make it smaller.") -> str:
    """The G-code builder's size refusal in the operator's terms, with what to change."""
    match = _TOO_BIG.search(message)
    if match is None:
        return message
    size, limit, side = match.groups()
    return (
        f"The drawing is {float(size):.0f} mm {'wide' if side == 'width' else 'tall'}; "
        f"the sheet is {float(limit):.0f} mm. {advice}"
    )


def section_switch(options: dict[str, str], *, value: str) -> Any:
    """The second-level tabs of a screen, styled as the top bar's tabs: one tab look, two levels.

    They were a filled blue segmented control under underlined text tabs (audit 2026-12-10 F-030).
    """
    return ui.toggle(options, value=value).props("dense no-caps flat toggle-color=primary").classes("section-switch")


def warning_banner(text: str) -> Any:
    return ui.label(text).classes("warning-banner")


@contextmanager
def action_banner() -> Any:
    """A warning banner that carries its own way out: the state, then the buttons that resolve it."""
    with ui.row().classes("warning-banner action-banner") as element:
        yield element


def log_viewer(lines: list[str]) -> Any:
    return ui.textarea(value="\n".join(lines)).props("readonly outlined autogrow").classes("w-full text-xs log-viewer")


# --- inputs ---------------------------------------------------------------------
# `dense outlined` appeared 34 times by hand. One place now decides how a field looks.

_FIELD_PROPS = "dense outlined"


def select(options: Any, *, value: Any = None, label: str = "", on_change: Callable[..., Any] | None = None) -> Any:
    control = ui.select(options, value=value, label=label).props(_FIELD_PROPS).classes("oracle-field")
    if on_change is not None:
        control.on_value_change(on_change)
    return control


def text_input(label: str, *, value: str = "", on_change: Callable[..., Any] | None = None) -> Any:
    control = ui.input(label, value=value).props(_FIELD_PROPS).classes("oracle-field")
    if on_change is not None:
        control.on_value_change(on_change)
    return control


def switch(label: str, *, value: bool = False, on_change: Callable[..., Any] | None = None) -> Any:
    control = ui.switch(label, value=value)
    if on_change is not None:
        control.on_value_change(on_change)
    return control


class _DecimalNumber(ui.number):
    """ui.number drawn as text: a dot on every machine, and a typed comma is read as one.

    A native number input is drawn in the operator's OS number format, so a comma locale showed
    'Pen width mm 0,3' beside readouts the app prints as 0.3 -- and the page language does not
    change that in Chromium (audit 2026-12-10 F-025). Arrow Up/Down still step.
    shortcut: no spinner arrows and no wheel stepping, add them here if they are missed.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._props["type"] = "text"
        self._props["inputmode"] = "decimal"
        self.on("keydown.up.prevent", lambda: self._step_by(1))
        self.on("keydown.down.prevent", lambda: self._step_by(-1))

    def _step_by(self, direction: int) -> None:
        step = float(self._props.get("step") or 1)
        self.value = round(float(self.value or 0) + direction * step, 6)
        self.sanitize()

    def _event_args_to_value(self, e: Any) -> float | None:
        text = str(e.args or "").replace(",", ".").strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:  # '-' or 'abc' on the way to a number: keep the last one, blur redraws it
            return self.value


def number_field(*args: Any, **kwargs: Any) -> Any:
    """A numeric field. Same arguments as ui.number; see _DecimalNumber for why it is not one."""
    return _DecimalNumber(*args, **kwargs)


# A field that re-renders a drawing as it is typed waits for the typing to pause. Each key of
# "210" used to render "2", "21" and "210": megabytes of SVG three times over, the browser
# stalled past the socket's ping timeout and the page reloaded before the number was finished
# (2026-12-10). Leaving the field or Enter still sends the value at once.
TYPING_PAUSE = "debounce=600"


def number_control(
    fields: dict[str, Any],
    key: str,
    *,
    label: str,
    value: float | None,  # None: blank until something real fills it
    default: float,
    min_value: float,
    max_value: float | None = None,
    step: float = 1.0,
    width_class: str = "oracle-field",
    tooltip: str = "",
    on_change: Callable[[], Any],
    commit_on_blur: bool = False,
) -> Any:
    control = (
        number_field(label, value=value, min=min_value, max=max_value, step=step)
        .props(_FIELD_PROPS)
        .classes(width_class)
    )
    if commit_on_blur:
        # For validated fields: per-keystroke commits see "2" on the way to "2450" and
        # refuse it, so the operator can never finish typing.
        control.on("blur", lambda _: on_change())
        control.on("keydown.enter", lambda _: on_change())
    else:
        control.props(TYPING_PAUSE).on_value_change(on_change)
    control.on("dblclick", lambda _: _reset_control(control, default, on_change))
    if tooltip:
        control.tooltip(tooltip)
    fields[key] = control
    return control


@contextmanager
def tile_grid(columns: int) -> Any:
    """An N-column grid of square tiles that fills the free space of its container and never overflows."""
    with ui.element("div").classes("grid-fit"), ui.element("div").classes("grid-editor") as grid:
        grid.style(f"--grid-n: {columns}")
        yield grid


def picture_tile(
    caption: str,
    svg: str,
    options: dict[str, str],
    on_pick: Callable[[str], Any],
    *,
    empty: bool = False,
    failed: str = "",
) -> Any:
    """A thumbnail with a caption; clicking it opens a menu of `options` (value -> label)."""
    classes = "grid-tile" + (" grid-tile-empty" if empty else "") + (" grid-tile-failed" if failed else "")
    with ui.element("div").classes(classes) as tile:
        ui.html(svg).classes("grid-tile-art")
        ui.label(caption).classes("grid-tile-caption")
        if failed:
            tile.tooltip(failed)
        with ui.menu():
            for value, label in options.items():
                ui.menu_item(label, on_click=lambda _, value=value: on_pick(value))
    return tile


IMAGE_ACCEPT = ".png,.jpg,.jpeg,.bmp,.webp,.gif"


def file_upload(label: str, on_upload: Callable[..., Any], *, accept: str = IMAGE_ACCEPT, props: str = "") -> Any:
    """Single-file auto-upload picker. Four hand copies (image, motif, grid, SVG test) became this.

    Unlabelled, a QUploader renders as a black "0.0B / 0.00%" strip and reads as a progress
    bar, not a file picker, which is why every caller passes a label.
    """
    return (
        ui.upload(label=label, on_upload=on_upload)
        .props(f"accept={accept} max-files=1 auto-upload flat bordered {props}".strip())
        .classes("oracle-upload w-full")
    )


# --- lifecycle ------------------------------------------------------------------


def client_timer(interval: float, callback: Callable[[], Any], *, once: bool = False) -> Any:
    """A ui.timer that stops when its client disconnects.

    A bare per-client ui.timer keeps firing after its slot is torn down: one browser
    session left 24 "The parent slot of Timer(...) has been deleted" errors in the log.
    Binding to the client's deletion makes that structurally impossible instead of
    relying on every caller remembering. Not disconnect: since NiceGUI 3.0 that also
    fires on a reconnect, which killed every timer of a tab after one "Connection lost".
    """
    timer = ui.timer(interval, callback, once=once)
    # No client context (headless tests, auto-index page) means the timer is bound to the
    # app rather than a client, so there is no slot for it to outlive.
    with contextlib.suppress(Exception):
        # Swallow the argument nicegui hands lifecycle handlers: Timer.cancel() takes
        # none, so passing it directly raised on every disconnect and the timer was never
        # actually cancelled. This helper had no callers until now, so nothing caught it.
        ui.context.client.on_delete(lambda *_: timer.cancel())
    return timer


# --- render + print --------------------------------------------------------------
# Three workspaces each carried their own copy of: render -> polylines_to_svg -> travel
# preview -> travel_length_mm -> estimate_svg_seconds -> format a cost string. Same fifty lines, three
# slightly different cost sentences, and one of them reached into a sibling workspace to
# borrow the estimator. It lives here because ui.py is a design-system STYLE_OWNER: every
# .classes() and ui.card() absorbed from a workspace is deleted from the ratchet counts rather
# than moved around behind them.


@dataclass
class Section:
    """One CREATE source or SETUP section: the single return contract for builders.

    Five hand-rolled shapes used to come back from the section builders (a dict of
    containers, a tuple with a closure, a bare coroutine, a RenderCard-or-None) and
    screens.py destructured each by hand. A screen needs exactly this much: something
    to place (`root`), what the shared print strip can do there (`refresh`/`print` +
    label), and what must happen when the pane becomes visible (`on_show`).
    """

    root: Any = None
    refresh: Callable[[], Any] | None = None
    print: Callable[[], Any] | None = None  # async
    print_label: str = ""
    ready: Callable[[], bool] | None = None  # False while there is nothing to print: the strip disables PRINT
    on_show: Callable[[], None] | None = None


@dataclass(frozen=True)
class Render:
    """What a source hands the print pipeline. The only currency it accepts."""

    polylines: Polylines
    width_mm: float
    height_mm: float
    name: str


class RenderCard:
    """Handle onto a rendered card: the printable SVG, a refresh, and the print itself."""

    def __init__(self) -> None:
        self.svg = ""
        # The preview element is exposed so a test can prove the screen-only travel overlay
        # never leaks into `svg`. That leak would put pen-up hairlines on the paper.
        self.preview: Any = None
        # And the travel switch, so a workspace can persist the operator's choice. Without
        # this the helper could restore the setting but never observe a change to it.
        self.travel: Any = None
        # Name of the last successful render, so print does not re-run render() just for it.
        self.name = ""
        # Why there is nothing to print ('Type some text first.'), or "" when there is.
        self.error = ""
        self._refresh: Callable[[], None] = lambda: None
        self._print: Callable[[], Any] = lambda: None
        self._drop_in_flight: Callable[[], None] = lambda: None

    def refresh(self) -> None:
        self._refresh()

    def ready(self) -> bool:
        return not self.error

    def invalidate(self) -> None:
        """Knobs changed: clear the printable bytes, and discard a render still running on
        the old knobs -- landing late, it would quietly re-arm PRINT with stale geometry."""
        self._drop_in_flight()
        self.svg = ""
        if self.preview is not None:
            self.preview.content = ""
            self.preview.update()

    async def print(self) -> Any:
        return await self._print()


def cost_line(polylines: Polylines, *, draw_mm: float, travel_mm: float, minutes: tuple[float, float]) -> str:
    """The operator's time estimate, worded once.

    The pen-lift term is only mentioned when it is big enough to matter -- on a servo pen it
    routinely dominates, and a 488-stroke halftone that reads as "1.7 min" is how a plot gets
    started that will still be running an hour later.
    """
    xy_minutes, pen_minutes = minutes
    segments = sum(max(0, len(polyline) - 1) for polyline in polylines)
    pen_note = f" + {pen_minutes:.0f} min pen lifts" if pen_minutes >= 0.5 else ""
    return (
        f"{len(polylines)} strokes, {segments} segments, "
        f"{draw_mm / 1000:.1f} m drawn + {travel_mm / 1000:.1f} m travel, "
        f"~{xy_minutes + pen_minutes:.0f} min at current feeds "
        f"({xy_minutes:.0f} min moving{pen_note})"
    )


def render_card(
    ctx: Any,
    *,
    title: str,
    render: Callable[[], Render],
    helper: str = "",
    controls: Callable[[], None] | None = None,
    button_label: str = "PRINT",
    travel_default: bool = True,
    cost_suffix: Callable[[Render], str] | None = None,
    on_render: Callable[[str], None] | None = None,
    preview_slot: Any = None,
    actions: bool = True,
    too_big_advice: str = "Make it smaller.",
) -> RenderCard:
    """A source, its knobs, an honest preview, a time estimate, and one print button.

    `render` raises ValueError to say something the operator should read -- a cap breached, no
    image chosen -- and it lands in the cost line rather than as a traceback. Every existing
    copy already treated a cap breach as a normal outcome; this keeps that.

    `on_render` receives the printable bytes (and "" on failure) so a caller can mirror them
    into state it already exposes, rather than every caller being rewritten to hold a handle.

    With travel lines off the preview *is* the bytes that will be sent, which is the property
    that makes it a proof rather than an illustration. travel_preview_svg draws pen-up moves
    as real <line> elements, and svg_gcode would gladly draw every one of them.

    `preview_slot` moves the preview out of the card and into that container -- the CREATE
    screen's canvas column -- so a source's knobs and its picture can live in different grid
    tracks while staying one refresh.
    """
    handle = RenderCard()

    if preview_slot is not None:
        with preview_slot:
            preview = preview_pane().classes("preview-fill")

    with card(title, helper or None):
        if controls is not None:
            controls()
        travel = switch("Travel lines", value=travel_default)
        cost = metric_line()
        if preview_slot is None:
            preview = preview_pane()

        # A render is seconds of CPU: 3.5 s for a 200 mm trace at max quality, plus the G-code
        # replay for the estimate. Run on the event loop it froze the page past NiceGUI's
        # reconnect timeout, and the operator saw "disconnected" -- once per keystroke in a
        # size field. So the work runs in a thread, and edits that land while one is running
        # collapse into a single re-run with the latest values.
        pending = {"busy": False, "dirty": False}

        def show_footprint(polylines: Any) -> None:
            # shortcut: the last render of any pane wins; panes render on edit, so that is the one on screen.
            points = [point for line in polylines or [] for point in line]
            ctx.drawing_mm = (
                (
                    max(x for x, _ in points) - min(x for x, _ in points),
                    max(y for _, y in points) - min(y for _, y in points),
                )
                if points
                else None
            )
            if hasattr(ctx, "refresh_canvas_map"):
                ctx.refresh_canvas_map()

        def relock() -> None:
            if hasattr(ctx, "apply_print_locks"):  # the strip's PRINT follows whether there is a drawing
                ctx.apply_print_locks()

        def compute() -> tuple[Render, str, str, str] | Exception:
            """Everything slow, nothing that touches the page. Safe to run off the loop."""
            try:
                result = render()
                # Near the order the print draws in (svg_gcode orders again from work zero), so the
                # travel lines and the travel figure show the real pen-up path.
                result = replace(result, polylines=order_strokes(result.polylines))
                svg = polylines_to_svg(
                    result.polylines,
                    width_mm=result.width_mm,
                    height_mm=result.height_mm,
                    pen_width_mm=ctx.settings.pen_width_mm,
                )
                shown = (
                    travel_preview_svg(
                        result.polylines,
                        width_mm=result.width_mm,
                        height_mm=result.height_mm,
                        start=anchor_offset(ctx.settings, result.polylines),
                    )
                    if travel.value
                    else svg
                )
                draw_mm, travel_mm = travel_length_mm(result.polylines)
                # Replays the print path's own G-code, so this is the time the print will
                # actually take -- not length/feed arithmetic that ignores acceleration.
                xy_seconds, pen_seconds = estimate_svg_seconds(
                    ctx.settings, ctx.supervisor.plotter_settings, svg.encode("utf-8")
                )
            except (ValueError, OSError) as exc:
                return exc
            text = cost_line(
                result.polylines, draw_mm=draw_mm, travel_mm=travel_mm, minutes=(xy_seconds / 60, pen_seconds / 60)
            )
            return result, svg, shown, text + (cost_suffix(result) if cost_suffix else "")

        def apply(outcome: tuple[Render, str, str, str] | Exception) -> None:
            show_footprint(None if isinstance(outcome, Exception) else outcome[0].polylines)
            if isinstance(outcome, Exception):
                handle.svg = ""
                handle.error = plain_render_error(str(outcome), too_big_advice)
                if on_render is not None:
                    on_render("")
                preview.content = preview_message(handle.error)
                preview.update()
                cost.set_text(handle.error if preview_slot is not None else "")
                relock()
                return
            result, svg, shown, text = outcome
            handle.name = result.name
            handle.svg = svg
            handle.error = ""
            relock()
            # Lets a workspace keep mirroring the printable bytes into its own state, which
            # is what existing callers and their tests already read.
            if on_render is not None:
                on_render(svg)
            preview.content = shown
            preview.update()
            cost.set_text(text)

        async def refresh_in_background() -> None:
            pending["busy"] = True
            try:
                while True:
                    pending["dirty"] = False
                    outcome = await run.io_bound(compute)
                    if outcome is None:  # app is shutting down; nothing to show
                        return
                    if not pending["dirty"]:  # stale results are dropped, not flashed
                        apply(outcome)
                        return
            finally:
                pending["busy"] = False

        def refresh() -> None:
            try:
                asyncio.get_running_loop()
            except RuntimeError:  # no event loop: tests and scripts get the result inline
                apply(compute())
                return
            if pending["busy"]:
                pending["dirty"] = True
                return
            # A long render left the old cost line up, so it read as "preview does nothing".
            cost.set_text("Rendering preview...")
            if not handle.svg:  # nothing on screen to keep: say so where the picture will be (audit 2026-12-10 F-027)
                preview.content = preview_message("Rendering preview...")
                preview.update()
            background_tasks.create(refresh_in_background(), name="render_card.refresh")

        async def do_print() -> Any:
            # A refresh still running means handle.svg belongs to the previous knob values;
            # printing it would put the old size on paper. Wait for the current values instead.
            if pending["busy"] or not handle.svg:
                outcome = await run.io_bound(compute)
                if outcome is not None:
                    apply(outcome)
            if not handle.svg:
                # The reason on screen, not 'Nothing to print yet.' beside it (audit 2026-12-10 F-008).
                ui.notify(handle.error or "Nothing to print yet.", color="warning")
                return False
            return await ctx.print_svg_payload(handle.svg.encode("utf-8"), f"{handle.name}.svg")

        travel.on_value_change(lambda _: refresh())
        # The travel overlay starts at the anchor point, so an anchor change redraws it (motion.select_anchor).
        if isinstance(cards := getattr(ctx, "render_cards", None), list):
            cards.append(handle)
        # actions=False is the CREATE screen: one shared print strip dispatches on the
        # active source through the handle, so the card carries no buttons of its own.
        if actions:
            with toolbar():
                safe_action_button("REFRESH PREVIEW", refresh)
                primary_action_button(button_label, do_print)

    handle.preview = preview
    handle.travel = travel
    handle._refresh = refresh
    handle._drop_in_flight = lambda: pending.update(dirty=pending["busy"])
    handle._print = do_print
    return handle


def svg_cost_line(ctx: Any, svg_bytes: bytes) -> str:
    """What a finished SVG costs to plot, worded like every render card's estimate.

    For sources that hand over SVG rather than polylines -- the streamed sketch frame --
    so their operators get the same honest number before ink flows.
    """
    with tempfile.NamedTemporaryFile(suffix=".svg", delete=False) as handle:
        handle.write(svg_bytes)
        path = Path(handle.name)
    try:
        polylines = svg_to_polylines_mm(path, ctx.settings.sample_step_mm)
    finally:
        path.unlink(missing_ok=True)
    draw_mm, travel_mm = travel_length_mm(polylines)
    try:
        xy_seconds, pen_seconds = estimate_svg_seconds(ctx.settings, ctx.supervisor.plotter_settings, svg_bytes)
    except ValueError as exc:
        return f"One frame: {exc}"
    minutes = (xy_seconds / 60, pen_seconds / 60)
    return "One frame: " + cost_line(polylines, draw_mm=draw_mm, travel_mm=travel_mm, minutes=minutes)


def notify_if_connected(message: str, **kwargs: Any) -> None:
    """ui.notify that gives up quietly once its client has gone.

    An async handler started from a page-load timer routinely outlives the browser tab --
    a probe that takes seconds, a tab closed mid-check. Notifying a torn-down slot raises,
    and the traceback reads exactly like a real fault in the log an unattended run is
    judged by. The message has nobody to reach at that point; the log entry is pure noise.
    """
    with contextlib.suppress(Exception):
        ui.notify(message, **kwargs)


def _reset_control(control: Any, default: float, on_change: Callable[[], Any]) -> None:
    control.value = default
    control.update()
    on_change()
