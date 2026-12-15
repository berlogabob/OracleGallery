"""Grid workspace: one picture, N x N cells, a mode per cell.

The mode comparison sheet used to be a throwaway script per session. The picture is the one
IMAGE holds (image.STATE), so uploading on either pane serves both. Every knob lives on
ctx.settings directly: there is no module state dict, and nothing here goes through
ctx.fields.

The canvas is the layout: an N x N editor filling the free space, whose tiles are each cell's
real render (the exact polylines the sheet prints, cached per cell). Clicking a tile picks its
mode. The 340 px panel holds only the grid-wide knobs; a 9x9 of dropdowns in
that track overflowed at 4x4.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any

from nicegui import background_tasks, ui

from nejedraw_common.gui_settings import GUI_DEFAULTS

from ....blocks.imaging.modes import MODES, Polylines, polylines_to_svg
from ....blocks.imaging.sheet import (
    GRID_LABEL_MM,
    GRID_SIZES,
    grid_cells,
    grid_to_polylines,
    image_aspect,
    photo_filter,
    solve_cell,
)
from ...imaging.exposure import DEFAULT_TARGET_INK_PER_MM2
from .. import ui as oracle
from ..context import GuiContext
from ..support import cpu_pool, read_upload_event_payload, sheet_minutes
from ..ui import card, helper_text, number_control, safe_action_button, select, switch, toolbar
from .image import _PEN_AWARE_MODES, QUALITY_PRESETS, STATE, _mode_params, quality_cell_mm, quality_max_segments

TABLE = 9  # grid_cell_modes is a flat TABLE x TABLE table, row * TABLE + col
MODE_OPTIONS = {"": "empty", **{mode: mode for mode in MODES}}


def _modes_table(settings: Any) -> list[str]:
    table = list(settings.grid_cell_modes)[: TABLE * TABLE]
    return table + [""] * (TABLE * TABLE - len(table))


def active_modes(settings: Any) -> list[str]:
    """The modes of the current n x n grid, row-major."""
    n = int(settings.grid_size)
    table = _modes_table(settings)
    return [table[row * TABLE + col] for row in range(n) for col in range(n)]


def set_all_modes(settings: Any) -> None:
    """Every mode once, in the smallest square that holds them (11 modes -> 4x4)."""
    names = list(MODES)
    n = next(size for size in GRID_SIZES if size * size >= len(names))
    table = [""] * (TABLE * TABLE)
    for index, name in enumerate(names):
        table[(index // n) * TABLE + index % n] = name
    settings.grid_size = n
    settings.grid_cell_modes = table


def set_cell_mode(settings: Any, row: int, col: int, mode: str) -> None:
    table = _modes_table(settings)
    table[row * TABLE + col] = mode
    settings.grid_cell_modes = table


# Their mark pitch comes from the tone raster, not from quality_params.
_RASTER_PITCH_MODES = frozenset({"halftone", "dither"})
# A raster finer than this is spent on detail no pen can lay down.
_MIN_TONE_CELL_MM = 0.15
# How far the solve may push a mode past its shipped spacing. Beyond this the modes with an
# absolute floor (ascii 1.2 mm characters, bricks, stitch) are already pinned anyway.
_DETAIL_BOUNDS = (1.0, 12.0)
# The floor the time budget may drive the ink target down to. Under this a cell reads as a
# few marks on paper, and a grid of those answers no question.
_MIN_TARGET_INK_PER_MM2 = 0.3


def build_section(ctx: GuiContext, *, preview_slot: Any = None, eager: bool = False) -> oracle.Section:
    settings = ctx.settings
    root = ui.column().classes("w-full gap-2")
    failures_box: dict[str, Any] = {}
    # Cell renders keyed by what changes them; a new picture (or filter flip) clears it.
    # ponytail: unbounded between pictures -- quality x sizes x modes is a few hundred entries.
    cache: dict[tuple[Any, ...], Polylines | str] = {}
    source: dict[str, Any] = {"key": None, "data": b"", "aspect": 1.0}
    # Lowered by the time budget below, and part of the cache key so a changed target
    # re-renders rather than serving the previous exposure.
    aim: dict[str, float] = {"target": DEFAULT_TARGET_INK_PER_MM2}
    # Tiles are computed in worker processes once the pane is opened; at page build they froze
    # every page load for a minute or more (2026-12-09). `eager` (tests) computes inline.
    opened = {"yes": eager}
    inflight: set[tuple[Any, ...]] = set()

    def picture() -> tuple[bytes, float]:
        key = (hash(STATE["bytes"]), bool(settings.grid_photo_filter))
        if source["key"] != key:
            data = photo_filter(STATE["bytes"]) if settings.grid_photo_filter else STATE["bytes"]
            source.update(key=key, data=data, aspect=image_aspect(data))
            cache.clear()
        return source["data"], source["aspect"]

    def params_for(mode: str, detail: float) -> dict[str, Any]:
        # The same set IMAGE's render_conversion builds, minus its per-mode extras (wave
        # orientation, flow dashes, lift budget), which stay at the mode defaults here.
        quality, pen = str(settings.grid_quality), float(settings.pen_width_mm)
        return {
            # halftone and dither space their marks on the tone raster itself, so for those
            # two the raster IS the feature size and has to follow the solve. For every other
            # mode a finer raster changes what the mode sees rather than how big it draws --
            # measured, it made hatch and crosshatch WORSE (0.63 -> 0.34 ink per mm2), since
            # their dither ladders are built from the raster pitch.
            "cell_mm": max(_MIN_TONE_CELL_MM, quality_cell_mm(mode, quality, pen) / detail)
            if mode in _RASTER_PITCH_MODES
            else quality_cell_mm(mode, quality, pen),
            "max_segments": quality_max_segments(quality),
            # pen * 2 deletes anything smaller than two nib widths, which is every dot a
            # halftone or dither lays: measured, dither drew literally nothing on a grid cell.
            "min_stroke_mm": pen * 0.5,
            "autocontrast": not settings.grid_photo_filter,
            # Line art averages into a faint field -- one drawing measured mean 0.10 with a
            # MAXIMUM of 0.65 -- so the legacy modes' 0.18 white point discards most of it and
            # they draw nothing. Stretching the field is what makes their gates mean something.
            "normalize": True,
            **({"pen_width_mm": pen} if mode in _PEN_AWARE_MODES else {}),
            **_mode_params(mode, detail, quality),
        }

    def cell_key(mode: str, side_mm: float) -> tuple[Any, ...]:
        return (
            mode,
            round(side_mm, 3),
            str(settings.grid_quality),
            float(settings.pen_width_mm),
            bool(settings.grid_match_ink),
            round(aim["target"], 3),
        )

    def solve_args(mode: str, side_mm: float) -> tuple[tuple[Any, ...], dict[str, Any]]:
        """solve_cell's arguments, all plain data, so they cross into a worker process.

        With Match ink on, the detail fader is SOLVED per cell rather than left at 1.0: every
        mode's quality_params is tuned against a ~150 mm sheet, and a grid cell is a few
        centimetres, so the shipped spacings put geometry bigger than the subject's features
        into the picture. See imaging/exposure.py for the measurements.
        """
        data, aspect = picture()
        return (data, mode, side_mm, params_for(mode, 1.0)), {
            "aspect": aspect,
            "match_ink": bool(settings.grid_match_ink),
            "target_ink_per_mm2": aim["target"],
            "detail_bounds": _DETAIL_BOUNDS,
            "raster_pitch": mode in _RASTER_PITCH_MODES,
            "min_cell_mm": _MIN_TONE_CELL_MM,
        }

    def submit(mode: str, side_mm: float) -> Future[Polylines | str]:
        args, kwargs = solve_args(mode, side_mm)
        return cpu_pool().submit(solve_cell, *args, **kwargs)

    def art(mode: str, side_mm: float) -> Polylines:
        """The cell through the cache. A refusal is cached too, and re-raised as ValueError.

        Called from render_card's thread: waiting on the worker releases the GIL.
        """
        key = cell_key(mode, side_mm)
        if key not in cache:
            if eager:
                args, kwargs = solve_args(mode, side_mm)
                cache[key] = solve_cell(*args, **kwargs)
            else:
                cache[key] = submit(mode, side_mm).result()
        hit = cache[key]
        if isinstance(hit, str):
            raise ValueError(hit)
        return hit

    async def fill_tiles() -> None:
        """Compute the tiles the editor is missing, all at once in the pool, then redraw it once."""
        if not (STATE["bytes"] and opened["yes"]):
            return
        side = cells_now()[0][2]
        todo = {
            cell_key(mode, side): mode
            for mode in dict.fromkeys(active_modes(settings))
            if mode and cell_key(mode, side) not in cache and cell_key(mode, side) not in inflight
        }
        if not todo:
            return
        inflight.update(todo)
        try:
            results = await asyncio.gather(
                *(asyncio.wrap_future(submit(mode, side)) for mode in todo.values()), return_exceptions=True
            )
        finally:
            inflight.difference_update(todo)
        for key, result in zip(todo, results, strict=True):
            cache[key] = f"render failed: {result}" if isinstance(result, BaseException) else result
        editor.refresh()

    def sheet_mm() -> tuple[float, float]:
        side = max(10.0, float(settings.grid_width_mm))
        return side, side

    def cells_now() -> list[tuple[float, float, float]]:
        width_mm, height_mm = sheet_mm()
        label_mm = GRID_LABEL_MM if settings.grid_labels else 0.0
        return grid_cells(int(settings.grid_size), width_mm=width_mm, height_mm=height_mm, label_mm=label_mm)

    def update() -> None:
        editor.refresh()
        if not eager:
            try:
                asyncio.get_running_loop()
            except RuntimeError:  # no loop (scripts): tiles stay as placeholders
                pass
            else:
                background_tasks.create(fill_tiles(), name="grid.fill_tiles")
        handle.refresh()

    def picker(row: int, col: int) -> Callable[[str], None]:
        def pick(mode: str) -> None:
            set_cell_mode(settings, row, col, mode)
            update()

        return pick

    @ui.refreshable
    def editor() -> None:
        n = int(settings.grid_size)
        side = cells_now()[0][2]
        table = _modes_table(settings)
        with oracle.tile_grid(n):
            for row in range(n):
                for col in range(n):
                    mode = table[row * TABLE + col]
                    svg, failed, label = "", "", mode or "empty"
                    if mode and STATE["bytes"] and opened["yes"]:
                        key = cell_key(mode, side)
                        if eager and key not in cache:
                            args, kwargs = solve_args(mode, side)
                            cache[key] = solve_cell(*args, **kwargs)
                        hit = cache.get(key)
                        if hit is None:
                            label = f"{mode}: rendering..."
                        elif isinstance(hit, str):
                            failed, label = hit, f"{mode}: failed"
                        else:
                            svg = polylines_to_svg(
                                hit, width_mm=side, height_mm=side, pen_width_mm=settings.pen_width_mm
                            )
                    oracle.picture_tile(
                        label,
                        svg,
                        MODE_OPTIONS,
                        picker(row, col),
                        empty=not mode,
                        failed=failed,
                    )

    host = preview_slot if preview_slot is not None else root
    with host:
        helper_text("Click a cell to choose its mode. Each cell shows exactly what it will print.")
        editor()
        # The tiles are the preview; the whole-sheet render still has to exist because it is
        # what PRINT sends, so render_card draws it into a container nobody sees.
        sheet_slot = ui.element("div")
        sheet_slot.set_visibility(False)

    with root, card("Mode grid", compact=True):
        helper_text("One picture in every cell, each cell drawn in its own mode. Shares the picture with IMAGE.")
        selected_label = helper_text("")

        def show_selected() -> None:
            selected_label.set_text(f"Selected: {STATE['name']}" if STATE["bytes"] else "No image selected")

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
            show_selected()
            update()

        oracle.file_upload("Drop a PNG/JPG here, or click + to choose", handle_upload)
        show_selected()

    def controls() -> None:
        def set_setting(key: str, value: Any) -> None:
            if getattr(settings, key) != value:
                setattr(settings, key, value)
                # Saved at once: these controls live only on settings, so before this a GRID
                # change survived a restart only if some other control happened to save.
                ctx.save_settings()
                update()

        size_select = select(
            {size: f"{size} x {size}" for size in GRID_SIZES},
            value=int(settings.grid_size),
            label="Grid",
            on_change=lambda e: set_setting("grid_size", int(e.value)),
        )
        select(
            list(QUALITY_PRESETS),
            value=str(settings.grid_quality),
            label="Quality",
            on_change=lambda e: set_setting("grid_quality", str(e.value)),
        )
        switch(
            "Photo filter (crop bars + local contrast)",
            value=bool(settings.grid_photo_filter),
            on_change=lambda e: set_setting("grid_photo_filter", bool(e.value)),
        )
        switch(
            "Match ink (solve each cell's detail)",
            value=bool(settings.grid_match_ink),
            on_change=lambda e: set_setting("grid_match_ink", bool(e.value)),
        )
        number_control(
            ctx.fields,
            "grid_width_mm",
            label="Width mm",
            value=float(settings.grid_width_mm),
            default=GUI_DEFAULTS["grid_width_mm"],
            min_value=10,
            step=10,
            width_class="w-36",
            tooltip="The grid is a square this wide. Its footprint on the canvas shows under the jog pad.",
            on_change=lambda: set_setting(
                "grid_width_mm", float(ctx.fields["grid_width_mm"].value or GUI_DEFAULTS["grid_width_mm"])
            ),
        )
        number_control(
            ctx.fields,
            "grid_time_budget_min",
            label="Time budget min",
            value=float(settings.grid_time_budget_min),
            default=180.0,
            min_value=0,
            step=15,
            width_class="w-36",
            tooltip="Match ink stops short of its target if the sheet would take longer than this. 0 removes the ceiling.",
            on_change=lambda: set_setting(
                "grid_time_budget_min", float(ctx.fields["grid_time_budget_min"].value or 0.0)
            ),
        )
        switch(
            "Cell outlines and labels",
            value=bool(settings.grid_labels),
            on_change=lambda e: set_setting("grid_labels", bool(e.value)),
        )

        def all_modes() -> None:
            set_all_modes(settings)
            size_select.set_value(int(settings.grid_size))
            update()

        def clear() -> None:
            settings.grid_cell_modes = []
            update()

        with toolbar():
            safe_action_button("ALL MODES", all_modes)
            safe_action_button("CLEAR", clear)
        failures_box["label"] = helper_text("")

    def render() -> oracle.Render:
        failures_box["label"].set_text("")
        if not STATE["bytes"]:
            raise ValueError("Upload an image to see the grid.")
        modes = active_modes(settings)
        if not any(modes):
            raise ValueError("Click a cell to choose its mode, or press ALL MODES.")
        data, _aspect = picture()
        width_mm, height_mm = sheet_mm()
        n = int(settings.grid_size)

        def build() -> tuple[Polylines, list[str]]:
            return grid_to_polylines(
                data,
                modes,
                n=n,
                width_mm=width_mm,
                height_mm=height_mm,
                params_for=lambda mode: params_for(mode, 1.0),
                labels=bool(settings.grid_labels),
                art_for=art,
            )

        aim["target"] = DEFAULT_TARGET_INK_PER_MM2
        polylines, failures = build()
        budget = float(settings.grid_time_budget_min)
        if settings.grid_match_ink and budget > 0:
            # Coverage is bought with minutes, so the target gives way to the clock. One
            # correction pass: the estimator is accurate to about 1%, so scaling the target by
            # how far over budget the sheet ran lands close enough, and a second pass would
            # cost another full re-render to chase a few percent.
            minutes = sheet_minutes(ctx.settings, ctx.supervisor.plotter_settings, polylines, width_mm, height_mm)
            if minutes > budget:
                aim["target"] = max(_MIN_TARGET_INK_PER_MM2, aim["target"] * budget / minutes)
                cache.clear()
                polylines, failures = build()
                failures.append(f"ink held back to fit {budget:.0f} min (was ~{minutes:.0f} min)")
        failures_box["label"].set_text("; ".join(failures))
        stem = str(STATE["name"] or "image").rsplit(".", 1)[0]
        return oracle.Render(polylines=polylines, width_mm=width_mm, height_mm=height_mm, name=f"{stem}_grid{n}x{n}")

    with root:
        handle = oracle.render_card(
            ctx,
            title="Sheet",
            controls=controls,
            render=render,
            travel_default=False,
            preview_slot=sheet_slot,
            actions=False,
        )

    def on_show() -> None:
        # IMAGE may have loaded a different picture while this pane was hidden.
        opened["yes"] = True
        show_selected()
        update()

    return oracle.Section(
        root=root,
        refresh=handle.refresh,
        print=handle.print,
        print_label="PRINT GRID",
        on_show=on_show,
        ready=handle.ready,
    )
