"""Image workspace: raster image -> single-pen line art -> plotter."""

from __future__ import annotations

import asyncio
import math
from functools import lru_cache
from pathlib import Path
from typing import Any

from nicegui import background_tasks, run, ui

from nejedraw_common.gui_settings import GuiSettings

from ....blocks.imaging.art import ascii as art_ascii
from ....blocks.imaging.art import barcode as art_barcode
from ....blocks.imaging.art import bricks as art_bricks
from ....blocks.imaging.art import circlepack as art_circlepack
from ....blocks.imaging.art import circuit as art_circuit
from ....blocks.imaging.art import dotdot as art_dotdot
from ....blocks.imaging.art import edges as art_edges
from ....blocks.imaging.art import engraving as art_engraving
from ....blocks.imaging.art import guilloche as art_guilloche
from ....blocks.imaging.art import hilbert as art_hilbert
from ....blocks.imaging.art import lowpoly as art_lowpoly
from ....blocks.imaging.art import matrix as art_matrix
from ....blocks.imaging.art import maze as art_maze
from ....blocks.imaging.art import moire as art_moire
from ....blocks.imaging.art import quadtree as art_quadtree
from ....blocks.imaging.art import ridgeline as art_ridgeline
from ....blocks.imaging.art import rings as art_rings
from ....blocks.imaging.art import ripple as art_ripple
from ....blocks.imaging.art import scales as art_scales
from ....blocks.imaging.art import scribble as art_scribble
from ....blocks.imaging.art import shatter as art_shatter
from ....blocks.imaging.art import stitch as art_stitch
from ....blocks.imaging.art import stringart as art_stringart
from ....blocks.imaging.art import sunburst as art_sunburst
from ....blocks.imaging.art import truchet as art_truchet
from ....blocks.imaging.art import tsp as art_tsp
from ....blocks.imaging.art import voronoi as art_voronoi
from ....blocks.imaging.art import weave as art_weave
from ....blocks.imaging.art import wordart as art_wordart
from ....blocks.imaging.modes import (
    AI_LINE_ART_TRACE,
    MODES,
    PEN_WIDTH_MM_DEFAULT,
    image_to_polylines,
    polylines_to_svg,
    travel_preview_svg,
)
from ....blocks.imaging.sheet import (
    SHAPES,
    fit_box,
    frame_grid_capacity,
    image_aspect,
    images_to_sheet_polylines,
    photo_filter,
)
from ....blocks.patterns import bank
from ....blocks.patterns.ingest import DEFAULT_MODE as DEFAULT_MOTIF_MODE
from ....blocks.patterns.ingest import CropBox, crop_image, image_to_motif_polylines, motif_svg
from .. import ui as oracle
from ..context import GuiContext
from ..support import off_gil, read_upload_event_payload
from ..ui import card, helper_text, micro_label, primary_action_button, safe_action_button

# These dicts are still the workspace's working state, but the tune-once knobs are no longer
# only here: operators asked for sticky values, so they are mirrored to GuiSettings (see
# _PERSISTED_* below). What stays purely in-module is per-picture — bytes, names, the crop box,
# the folder and the sheet index — because carrying those across a restart is a bug, not a
# preference.
STATE: dict[str, Any] = {
    "name": "",
    "bytes": b"",
    "svg": "",
    "mode": "trace",
    "quality": "fine",
    "lift_budget": 1024,
    "source": "scan",
    "width_mm": 150.0,
    "height_mm": 150.0,
    "cell_mm": 0.10,
    "gamma": 1.0,
    "invert": False,
    "autocontrast": True,
    # none | line | photo -- see ENHANCE_HELP. GRID has passed these two for a release;
    # IMAGE passed neither, and plotted the whole sheet of the picture GRID fixed per cell.
    "enhance": "none",
    "show_travel": True,
    # Percent of the source, per-picture and deliberately not sticky. Shared with MOTIF:
    # the crop is a property of the picture on screen, not of the job that consumes it.
    "crop_left": 0.0,
    "crop_top": 0.0,
    "crop_width": 100.0,
    "crop_height": 100.0,
    "detail": 1.0,
    "wave_orientation": "horizontal",
    "wave_connect": False,
    "flow_dash_mm": 0.0,
}

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif")

# Cell size is in frame terms, not pixels: set it to the wooden frame's aperture. gap_mm 0
# butts the cells so one cut serves two prints; gap_mm > 0 leaves a cutting alley.
SHEET_STATE: dict[str, Any] = {
    "folder": "",
    "cell_w": 40.0,
    "cell_h": 60.0,
    "gap": 5.0,
    "padding": 2.0,
    "shape": "rect",
    "sheet_index": 0,
    "svg": "",
}

# What is left of MOTIF once it stopped being a second copy of IMAGE. It used to carry its
# own picture, crop, gamma, invert and autocontrast beside IMAGE's identical set; it now
# traces whatever STATE holds. What stays is what the 100 mm unit box makes a different
# question from a 150 mm tone plot: IMAGE's "trace" at its 0.10 mm pitch is 223k segments
# on a motif and finds no outline at all at a motif pitch, and a speck and a corner are
# not the same size at both scales.
MOTIF_STATE: dict[str, Any] = {
    "svg": "",
    "mode": DEFAULT_MOTIF_MODE,
    "cell_mm": 0.8,
    "despeckle_mm": 1.5,
    "simplify_mm": 0.4,
    "motif_name": "",
}

# in-module key -> GuiSettings field. Only the sticky ones appear here; anything missing is
# per-picture and is meant to reset. The same names are registered into ctx.fields below, which
# is what makes GuiContext.pull_settings_from_fields read them back.
_PERSISTED_IMAGE_KEYS = {
    "mode": "image_mode",
    "quality": "image_quality",
    "lift_budget": "lift_budget",
    "source": "image_source",
    "width_mm": "image_width_mm",
    "height_mm": "image_height_mm",
    "cell_mm": "image_cell_mm",
    "detail": "image_detail",
    "gamma": "image_gamma",
    "invert": "image_invert",
    "autocontrast": "image_autocontrast",
    "enhance": "image_enhance",
    "show_travel": "image_show_travel",
    "wave_orientation": "wave_orientation",
    "wave_connect": "wave_connect",
    "flow_dash_mm": "flow_dash_mm",
}
_PERSISTED_SHEET_KEYS = {
    "cell_w": "sheet_cell_width_mm",
    "cell_h": "sheet_cell_height_mm",
    "gap": "sheet_gap_mm",
    "padding": "sheet_padding_mm",
    "shape": "sheet_shape",
}
_PERSISTED_MOTIF_KEYS = {
    "mode": "motif_mode",
    "cell_mm": "motif_cell_mm",
    "despeckle_mm": "motif_despeckle_mm",
    "simplify_mm": "motif_simplify_mm",
}


# The last uploaded picture, on disk: STATE lives in memory, so every GUI restart (and the
# switch between neje-gui and neje-draw) dropped it and left the preview blank.
LAST_IMAGE_DIR = Path(__file__).resolve().parents[5] / "runtime" / "last_image"


def _save_last_image(name: str, data: bytes) -> None:
    try:
        LAST_IMAGE_DIR.mkdir(parents=True, exist_ok=True)
        for old in LAST_IMAGE_DIR.iterdir():
            old.unlink()
        (LAST_IMAGE_DIR / Path(name).name).write_bytes(data)
    except OSError:
        pass  # a lost restore is an inconvenience, not a reason to fail the upload


def _restore_last_image() -> None:
    if STATE["bytes"] or not LAST_IMAGE_DIR.is_dir():
        return
    for path in LAST_IMAGE_DIR.iterdir():
        try:
            STATE["bytes"] = path.read_bytes()
        except OSError:
            return
        STATE["name"] = path.name
        return


def seed_state_from_settings(settings: GuiSettings) -> None:
    """Restore what the operator last chose, so a process restart is not a reset.

    The module dicts survive a browser reload but not a restart, and they are shared by
    every browser session; GuiSettings is the thing that is actually written to disk.
    """
    for state, mapping in (
        (STATE, _PERSISTED_IMAGE_KEYS),
        (SHEET_STATE, _PERSISTED_SHEET_KEYS),
        (MOTIF_STATE, _PERSISTED_MOTIF_KEYS),
    ):
        for key, field_name in mapping.items():
            state[key] = getattr(settings, field_name)
    _restore_last_image()


MODE_HELP = {
    "trace": "Follows the drawing's own lines, filling bold strokes to weight. For ink drawings and line art.",
    "halftone": "Dots grow with darkness. Shortest plot, reads best from a distance.",
    "hatch": "Parallel lines drawn only where the image is dark. Detail = line spacing in mm.",
    "dither": "Floyd-Steinberg dots. Highest fidelity, longest plot.",
    "contour": "Threshold-band outlines. Detail = number of bands.",
    "crosshatch": "Layered hatching at four angles. Graphic and even; good for flat tone.",
    "flow": "Hatching that follows the form, so shading wraps around shapes. Dash mm breaks the flow into dashes. Best for photographs.",
    "spiral": "One spiral out from the centre, wobbling harder where the image is dark. Cell mm is the gap between loops. Fewest pen lifts of any mode.",
    "wave": 'Rows that ripple wider and faster with darkness. Choose horizontal/vertical and One line to connect rows. "One line" draws straight connector lines across light areas.',
    "stipple": "Density-weighted dots, chained into rows to cut pen lifts. Grainy, organic tone.",
    "squiggle": "One continuous meandering line, packing tighter where the image is dark. Wandering, few pen lifts.",
}

# imaging/art/ modes carry their own operator help and their own quality mapping, so adding
# one is a module plus a line here, not another branch in _mode_params.
ART_MODES = {
    module.__name__.rsplit(".", 1)[-1]: module
    for module in (
        art_tsp,
        art_ridgeline,
        art_edges,
        art_hilbert,
        art_ascii,
        art_truchet,
        art_rings,
        art_lowpoly,
        art_matrix,
        art_engraving,
        art_wordart,
        art_circuit,
        art_maze,
        art_weave,
        art_moire,
        art_voronoi,
        art_dotdot,
        art_scribble,
        art_shatter,
        art_ripple,
        art_sunburst,
        art_scales,
        art_bricks,
        art_stitch,
        art_guilloche,
        art_barcode,
        art_quadtree,
        art_circlepack,
        art_stringart,
    )
}
MODE_HELP.update({name: module.HELP for name, module in ART_MODES.items()})

# The three answers to "the plot came out as mud". Worded as what the picture IS, because
# the operator knows that and does not know what normalize does to a coverage field.
ENHANCE_HELP = {
    "none": "The picture as it is. Gamma and autocontrast are yours to set.",
    "line": "For drawings and scans: stretches the drawn coverage so thin line art reaches full black.",
    "photo": "For photographs: crops flat bars, flattens the lighting so faces keep features, autocontrast off.",
}


# The quality fader, slowest last. Every row below is indexed by the same position, so a
# preset is one number that moves resolution, spacing and the segment budget together.
QUALITY_PRESETS = ("draft", "fast", "balanced", "fine", "max")

# cell_mm means something different per mode, so one shared table cannot serve all of them.
# For trace it is the resolution the drawing is followed at, and it wants to sit at or below
# the source's own pixel size — 0.2 mm resamples a 1024 px source down to 750 and blurs thin
# strokes away before thinning runs, which cost 19% of the drawing.
# Stops at 0.10, not finer. Walking the skeleton is a Python loop and its cost roughly
# doubles per step: on the densest real folder, 0.146 takes 1.3 s, 0.10 takes 8.6 s and
# 0.07 takes 43 s — for +0.01 F over 0.10. A 43 s frozen preview is not worth that.
_TRACE_CELL_MM = (0.30, 0.20, 0.146, 0.12, 0.10)
# For halftone it is dot pitch: 10 000 dots on a 150 mm frame blows the segment cap before
# the first vertex is placed, so it stays far coarser than the line modes.
_HALFTONE_CELL_MM = (4.0, 3.5, 3.0, 2.5, 2.0)
_TONE_CELL_MM = (1.5, 1.0, 0.7, 0.5, 0.4)
_SPACING_MM = (2.5, 2.0, 1.6, 1.2, 1.0)
# One grid cell, at every preset. Expressed in cells this tracks resolution for free, and
# it stops the top presets emitting vertices finer than the machine can act on: at cell 0.10
# a 0.8-cell tolerance is 0.08 mm, against a 0.3 mm pen and a 1.0 mm G-code sample step.
_SIMPLIFY_PX = (1.0, 1.0, 1.0, 1.0, 1.0)
# Photo work is impossible at the shipped 40k: a shaded render needs 49k segments for dither
# and 125k for halftone. The budget has to move with the fader or the top presets dead-end.
# From measurement, ~25% over the worst real image at each preset. The top presets are
# genuinely large: `max` can reach ~500k segments, which is a multi-MB G-code file, and at
# ok_wait streaming that upload becomes the slow part rather than the drawing.
_MAX_SEGMENTS = (40_000, 60_000, 90_000, 240_000, 640_000)
# Same story for the skeleton guard: the measured worst real image needs 195 000 px at the
# top preset, so a flat 150 000 made `fine` unselectable. Roughly 2x headroom over measured
# worst, which still refuses noise (a 1500-grid noise field skeletonises to ~950 000).
_MAX_SKELETON_PX = (60_000, 90_000, 130_000, 260_000, 420_000)

# What the drawing came from. Only trace reads it, and the overrides themselves live with
# trace() in the imaging layer — see AI_LINE_ART_TRACE for what they cost and buy.
SOURCE_PROFILES = ("scan", "ai line art")

# Measured medians over one sample from each of the nine boats/collections folders at
# 150 mm and the shipped feeds — not guesses. Advisory only: the cost line under the preview
# is computed from the actual geometry and corrects this for the image in hand.
# Fidelity at the same points, scored against the source at 1 px:
#   draft 0.895 | fast 0.921 | balanced 0.937 | fine 0.947 | max 0.960
_TYPICAL_MINUTES = (22, 31, 45, 61, 87)

# Taste constants, deliberately not on the fader — they are about how the drawing should
# look, not how long it may take, so moving the quality slider must not change them.
# Below this darkness the paper is left alone. At the shipped 0.05 nothing was ever white,
# which is most of why the tone modes read as an even grey field rather than a photograph.
WHITE_POINT = 0.18
# Free on tone content: identical tone correlation, 622 -> 287 strokes, 40 -> 28 min. Kept
# near 1.2 mm because past ~2 mm it starts bridging the gaps that encode tone and adds ink.
CROSSHATCH_STITCH_MM = 1.2
# Every dither dot is otherwise its own pen lift: a photo came to 77 129 strokes, ~41 hours.
# Chaining them into rows trades some tonal precision (0.992 -> 0.908) for ~6x the speed.
DITHER_CHAIN_GAP_MM = 1.6


def quality_index(quality: str) -> int:
    return QUALITY_PRESETS.index(quality) if quality in QUALITY_PRESETS else QUALITY_PRESETS.index("balanced")


# What the pen can actually resolve, measured on paper with a 0.5 mm fineliner: a 0.5 mm line
# pair merged into one line, 1.0 mm barely separated, 2.0 mm was clean. Both floors below come
# from that single measurement.
#   - a dot lattice finer than two pen widths fills in instead of reading as tone. At the
#     shipped balanced cell of 0.7 mm, dither's dot_mm defaults to 0.42 mm — smaller than the
#     pen itself — and the dark end printed as solid bands.
#   - sampling a drawing finer than half a pen width traces detail that cannot print. Merging
#     it in the raster, before _thin runs, turns two sub-pen strokes into one clean skeleton
#     line; leaving it produced congested mud at the biplane's engine.
_DOT_PITCH_MODES = frozenset({"dither", "halftone"})
# Modes that need to know the pen to be correct: trace sizes its weight passes off it, and
# halftone fills its dots rather than ringing them once they are wider than the nib.
_PEN_AWARE_MODES = frozenset({"trace", "halftone"})


def quality_cell_mm(mode: str, quality: str, pen_width_mm: float = PEN_WIDTH_MM_DEFAULT) -> float:
    step = quality_index(quality)
    if mode == "trace":
        return max(_TRACE_CELL_MM[step], pen_width_mm / 2.0)
    if mode == "halftone":
        return max(_HALFTONE_CELL_MM[step], pen_width_mm * 2.0)
    if mode == "spiral":
        return max(1.0, _SPACING_MM[step])
    if mode in _DOT_PITCH_MODES:
        return max(_TONE_CELL_MM[step], pen_width_mm * 2.0)
    return _TONE_CELL_MM[step]


def quality_max_segments(quality: str) -> int:
    return _MAX_SEGMENTS[quality_index(quality)]


def preview_svg(polylines: list[list[tuple[float, float]]], *, width_mm: float, height_mm: float) -> str:
    """What the operator sees. With travel lines off this is the printed geometry exactly,
    so the preview doubles as a proof of what lands on paper."""
    render = travel_preview_svg if STATE["show_travel"] else polylines_to_svg
    return render(polylines, width_mm=width_mm, height_mm=height_mm)


def _tone_cell_mm() -> float:
    """The tone grid's cell. For spiral, Cell mm is the loop spacing, so the image is still
    sampled at 0.5 mm or finer along each loop."""
    cell = float(STATE["cell_mm"])
    return min(cell, 0.5) if STATE["mode"] == "spiral" else cell


def _mode_params(
    mode: str, detail: float, quality: str = "balanced", source: str = "scan", cell_mm: float | None = None
) -> dict[str, Any]:
    """Mode keywords for a quality preset. `detail` is the operator's fine adjustment on top.

    `cell_mm` is the operator's Cell mm field. Only spiral reads it, as the loop spacing.

    `source` is what the picture came from; only trace reads it, and only to swap in the
    _AI_LINE_ART_TRACE overrides.
    """
    step = quality_index(quality)
    scale = max(0.2, detail)
    if (art := ART_MODES.get(mode)) is not None:
        return dict(art.quality_params(_SPACING_MM[step] / scale))
    if mode == "hatch":
        return {
            "line_spacing_mm": max(0.2, _SPACING_MM[step] / scale),
            "angle_deg": 45.0,
            "min_darkness": WHITE_POINT,
        }
    if mode == "crosshatch":
        return {
            "line_spacing_mm": max(0.3, _SPACING_MM[step] / scale),
            "min_darkness": WHITE_POINT,
            "stitch_mm": CROSSHATCH_STITCH_MM,
        }
    if mode == "flow":
        # Two spacings, not one: tone comes from how far apart the streamlines sit, so the
        # fader has to move the dark end and the light end together.
        return {
            "min_spacing_mm": max(0.3, _SPACING_MM[step] * 0.5 / scale),
            "max_spacing_mm": max(0.6, _SPACING_MM[step] * 2.2 / scale),
            "white_point": WHITE_POINT,
        }
    if mode == "spiral":
        # Cell mm is the loop spacing the operator sets directly. The preset-and-detail pitch
        # was floored at 1.0, so at MAX neither field changed the drawing.
        pitch = cell_mm if cell_mm else max(1.0, _SPACING_MM[step] / scale)
        return {
            "pitch_mm": max(0.3, pitch),
            "min_darkness": WHITE_POINT,
        }
    if mode == "wave":
        # Amplitude is capped inside the mode to 45% of the row pitch so neighbouring rows
        # cannot cross; asking for more than that here would silently do nothing.
        return {
            "row_pitch_mm": max(1.0, _SPACING_MM[step] * 1.25 / scale),
            "min_darkness": WHITE_POINT,
        }
    if mode == "stipple":
        # Both floored at 1.0: the measured pen-and-paper spacing where two lines still
        # read as two, not one. Below that this mode would just be a slower, chained dither.
        return {
            "row_pitch_mm": max(1.0, _SPACING_MM[step] / scale),
            "min_spacing_mm": max(1.0, _SPACING_MM[step] / scale),
            "min_darkness": WHITE_POINT,
        }
    if mode == "squiggle":
        return {
            "min_row_pitch_mm": max(1.0, _SPACING_MM[step] / scale),
            "min_darkness": WHITE_POINT,
        }
    if mode == "dither":
        return {"chain_gap_mm": DITHER_CHAIN_GAP_MM}
    if mode == "halftone":
        # halftone's own min_ink_mm is a size floor, not a tone floor, and expressed in tone it
        # weakens as the dot pitch grows -- 1% darkness at the shipped 3 mm pitch, so the whole
        # sheet got dots. The white point is what actually leaves paper as paper.
        return {"min_darkness": WHITE_POINT}
    if mode == "contour":
        # Two, not four. Every band traces the same edge on near-binary art, so the extra two
        # only stack ink on top of ink: measured on a line drawing, 4 bands laid 1649 mm of ink
        # against 883 mm at 2 and 504 mm at 1, and the hull printed as a solid mass. Detail
        # still scales up from here for a photograph, which is the subject that earns bands.
        return {"bands": max(2, int(round(2 * scale)))}
    if mode == "trace":
        # Only simplification is a per-image choice of the fader. Stitching stays at its
        # swept value — more of it is free. Despeckling and weight passes are not knobs
        # either, but they DO depend on where the picture came from, so the source profile
        # overrides them; see _AI_LINE_ART_TRACE for what that costs and buys.
        return {
            "simplify_px": _SIMPLIFY_PX[step] / scale,
            "max_skeleton_px": _MAX_SKELETON_PX[step],
            **(AI_LINE_ART_TRACE if source == "ai line art" else {}),
            # shade_spacing_mm is deliberately NOT set here. Hatching the uninked mid-tones
            # looked worthwhile until weight passes existed; measured against all nine
            # folders afterwards it is negative or neutral on every one (worst: boats02,
            # F 0.949 -> 0.883), because filling bold strokes already covers what the
            # shading was aimed at. trace() still accepts it for flat-colour sources.
        }
    return {}


def build_sections(
    ctx: GuiContext,
    preview_slots: dict[str, Any] | None = None,
    *,
    actions: bool = True,
    on_use_in_sketch: Any = None,
) -> dict[str, oracle.Section]:
    """The three image sources as Sections the CREATE screen can place as panes.

    `preview_slots` maps a section name to a container its render preview should land in --
    the canvas column of that mode -- so knobs and picture live in different grid tracks.
    Each Section carries its container (`root`) and what the print strip can do there.
    """
    slots = preview_slots or {}
    sections: dict[str, Any] = {}
    # Before a single widget is created: every control below reads its initial value from
    # these dicts, so the restore has to land first or the page renders last session's
    # defaults and then writes them back.
    seed_state_from_settings(ctx.settings)

    # The conversion card is built partway down this function, but the upload handler and
    # every knob above it already call refresh_preview(). Keeping the name and handing it a
    # handle once the card exists means none of those call sites has to know the difference.
    card_handle: dict[str, Any] = {}
    # The real drawing size line under W x H; render_conversion writes it, the controls own it.
    size_note: dict[str, Any] = {}

    def picture_aspect() -> float | None:
        if not STATE["bytes"]:
            return None
        try:
            return image_aspect(prepared_bytes())
        except (OSError, ValueError):
            return None

    def show_real_size(art_w: float, art_h: float) -> None:
        """Snap W x H to what is drawn (a new picture or crop changes its shape) and say so."""
        for key, real in (("width_mm", round(art_w, 1)), ("height_mm", round(art_h, 1))):
            if abs(real - float(STATE[key])) > 0.15:
                STATE[key] = real
                setattr(ctx.settings, _PERSISTED_IMAGE_KEYS[key], real)
                if (control := ctx.fields.get(f"image_{key}")) is not None:
                    control.set_value(real)
        if (label := size_note.get("label")) is not None:
            label.set_text(f"Drawing: {art_w:.0f} x {art_h:.0f} mm -- proportions locked to the picture")

    def refresh_preview() -> None:
        if not _loop_running():
            size_then_render(picture_aspect())  # headless build and tests
            return
        # The new size is already in STATE, but the render only starts once the aspect is
        # measured, off the loop. PRINT pressed in that gap found the previous drawing still
        # armed and not busy, and sent it: the fields read 60 mm and the paper got 150.
        # Dropping it here makes PRINT render the current knobs itself.
        if (handle := card_handle.get("handle")) is not None:
            STATE["svg"] = ""
            handle.invalidate()
        background_tasks.create(_refresh_preview())

    async def _refresh_preview() -> None:
        # The aspect needs the cropped, filtered picture: seconds on a phone photo, so it is
        # measured off the loop (and cached for the render that follows).
        size_then_render(await run.io_bound(picture_aspect))

    def size_then_render(aspect: float | None) -> None:
        # Before the render starts: the fields and the size line must read what
        # render_conversion's fit_box will draw.
        if aspect is not None:
            show_real_size(*fit_box(aspect, float(STATE["width_mm"]), float(STATE["height_mm"])))
        handle = card_handle.get("handle")
        if handle is not None:
            handle.refresh()

    # Same shape for the frame sheet: sheet_controls() builds the knobs and the capacity
    # label, render_sheet() builds the geometry, and render_card wires them together. The
    # capacity label and the card handle live here because refresh_sheet_capacity (below,
    # called by every knob) needs both before/after the card exists.
    sheet_info: Any = None
    sheet_card_handle: dict[str, Any] = {}

    sections["image"] = ui.column().classes("w-full gap-2")
    with sections["image"]:
        with card("Image to line art", compact=True):
            helper_text(
                "A single pen cannot print grey. Each mode turns tone into geometry the plotter can actually draw."
            )
            selected_label = ui.label(f"Selected: {STATE['name']}" if STATE["bytes"] else "No image selected").classes(
                "path-label text-xs"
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
                STATE["name"] = name
                STATE["bytes"] = data
                _save_last_image(name, data)
                # A crop is a region of one picture; carrying it onto the next one frames
                # a detail nobody chose.
                STATE.update(crop_left=0.0, crop_top=0.0, crop_width=100.0, crop_height=100.0)
                MOTIF_STATE["svg"] = ""
                selected_label.set_text(f"Selected: {name}")
                refresh_preview()

            # Unlabelled, a QUploader renders as a black "0.0B / 0.00%" strip and reads as a
            # progress bar, not a file picker — operators could not find the feature.
            oracle.file_upload("Drop a PNG/JPG here, or click + to choose", handle_upload)

        def conversion_controls() -> None:
            mode_help = helper_text(MODE_HELP[STATE["mode"]])
            built_controls: dict[str, Any] = {}

            def set_field(key: str, value: Any) -> None:
                STATE[key] = value
                if settings_field := _PERSISTED_IMAGE_KEYS.get(key):
                    setattr(ctx.settings, settings_field, value)
                if key in ("mode", "quality"):
                    mode_help.set_text(MODE_HELP.get(str(STATE["mode"]), ""))
                    STATE["cell_mm"] = quality_cell_mm(
                        str(STATE["mode"]), str(STATE["quality"]), ctx.settings.pen_width_mm
                    )
                    if (cell_field := built_controls.get("cell")) is not None:
                        cell_field.set_value(STATE["cell_mm"])
                    if (quality_label := built_controls.get("quality_label")) is not None:
                        quality_label.set_text(_quality_text())
                if key == "mode":
                    for mode in ("wave", "flow"):
                        if (controls := built_controls.get(mode)) is not None:
                            controls.set_visibility(value == mode)
                refresh_preview()

            def set_size(key: str, raw: Any) -> None:
                """Width and height stay in the picture's proportions, like a locked chain link:
                typing one sets the other, so the fields always read the size that gets drawn."""
                new = {key: float(raw or 150.0)}
                if aspect := picture_aspect():
                    other_key = "height_mm" if key == "width_mm" else "width_mm"
                    value = new[key]
                    new[other_key] = round(value / aspect if key == "width_mm" else value * aspect, 1)
                # 0.15 mm absorbs the rounding echo when the other field's set_value fires back.
                changed = {k: v for k, v in new.items() if abs(v - float(STATE[k])) > 0.15}
                if not changed:
                    return
                # Both values land before any set_value: the echo it fires then finds nothing to
                # do. Applying them one at a time let the echo swallow the refresh, which left
                # the preview, the size line and the travel check on the old size.
                for k, v in changed.items():
                    STATE[k] = v
                    setattr(ctx.settings, _PERSISTED_IMAGE_KEYS[k], v)
                for k, v in changed.items():
                    if k != key:
                        ctx.fields[f"image_{k}"].set_value(v)
                refresh_preview()

            def _quality_text() -> str:
                step = quality_index(str(STATE["quality"]))
                return (
                    f"Quality: {QUALITY_PRESETS[step].upper()} — about {_TYPICAL_MINUTES[step]} min "
                    f"for a 150 mm drawing. Slower presets trace finer and allow more segments."
                )

            with ui.row().classes("gap-2 w-full items-center"):
                # Registered under their GuiSettings names so pull_settings_from_fields sees
                # them; without that a control is silently inert however well it renders.
                ctx.fields["image_mode"] = (
                    ui.select(
                        sorted(MODES),
                        value=STATE["mode"],
                        label="Mode",
                        on_change=lambda e: set_field("mode", e.value),
                    )
                    .props("dense outlined")
                    .classes("w-36")
                )
                ctx.fields["image_source"] = (
                    ui.select(
                        list(SOURCE_PROFILES),
                        value=STATE["source"],
                        label="Source",
                        on_change=lambda e: set_field("source", e.value),
                    )
                    .props("dense outlined")
                    .classes("w-32")
                    .tooltip(
                        "Trace only. 'ai line art' drops the weight passes and despeckles, which "
                        "plots a diffusion render ~6x faster at one nib width throughout."
                    )
                )
                ctx.fields["image_width_mm"] = (
                    oracle.number_field(
                        "Width mm",
                        value=STATE["width_mm"],
                        min=5,
                        step=5,
                        on_change=lambda e: set_size("width_mm", e.value),
                    )
                    .props(f"dense outlined {oracle.TYPING_PAUSE}")
                    .classes("w-28")
                )
                ctx.fields["image_height_mm"] = (
                    oracle.number_field(
                        "Height mm",
                        value=STATE["height_mm"],
                        min=5,
                        step=5,
                        on_change=lambda e: set_size("height_mm", e.value),
                    )
                    .props(f"dense outlined {oracle.TYPING_PAUSE}")
                    .classes("w-28")
                )

            size_note["label"] = ctx.live_labels["image_size"] = helper_text("")
            # Percent boxes rather than a drag rectangle: nothing in the tree is an
            # interactive image widget, and the preview already shows what was cut.
            # Deliberately not registered into ctx.fields -- a crop belongs to one picture.
            with oracle.toolbar(full_width=True):
                for crop_key, crop_label in (
                    ("crop_left", "Crop L %"),
                    ("crop_top", "Crop T %"),
                    ("crop_width", "Crop W %"),
                    ("crop_height", "Crop H %"),
                ):
                    oracle.number_field(
                        crop_label,
                        value=STATE[crop_key],
                        min=0,
                        max=100,
                        step=1,
                        on_change=lambda e, k=crop_key: set_field(k, float(e.value or 0.0)),
                    ).props(f"dense outlined {oracle.TYPING_PAUSE}").classes("w-28").tooltip(
                        "Applied before the trace, on IMAGE and on the motif alike."
                    )

            quality_label = helper_text("")
            built_controls["quality_label"] = quality_label
            quality_fader = ui.slider(
                min=0,
                max=len(QUALITY_PRESETS) - 1,
                step=1,
                value=quality_index(str(STATE["quality"])),
            ).props("label-always markers snap")

            # The value bubbles are computed here, not in a Vue :label-value expression:
            # QSlider does not expose `value` to that binding, so the audit found the raw
            # unevaluated code rendered to the operator as the label (F-008).
            def _set_quality(e: Any) -> None:
                set_field("quality", QUALITY_PRESETS[int(e.value)])
                quality_fader.props(f'label-value="{QUALITY_PRESETS[int(e.value)]}"')

            quality_fader.props(f'label-value="{STATE["quality"]}"')
            quality_fader.on_value_change(_set_quality)

            oracle.section_title("Pen lifts")

            def _lift_label(value: int) -> str:
                return "off" if value >= 1024 else "one line" if value == 0 else str(value)

            def _set_lift(e: Any) -> None:
                set_field("lift_budget", int(e.value))
                ctx.fields["lift_budget"].props(f'label-value="{_lift_label(int(e.value))}"')

            ctx.fields["lift_budget"] = ui.slider(
                min=0,
                max=1024,
                step=1,
                value=int(STATE["lift_budget"]),
                on_change=_set_lift,
            ).props(f'label-always markers snap label-value="{_lift_label(int(STATE["lift_budget"]))}"')
            for fader in quality_fader, ctx.fields["lift_budget"]:
                fader.classes("w-full tight-slider")
            helper_text(
                "At max, the slider has no lift limit; lower values join strokes into fewer pen-down runs "
                "with visible connector lines. At 0, spiral draws one unbroken line, plain through white."
            )

            with ui.row().classes("gap-2 w-full items-center"):
                cell_field = (
                    oracle.number_field(
                        "Cell mm",
                        value=STATE["cell_mm"],
                        min=0.2,
                        step=0.1,
                        on_change=lambda e: set_field(
                            "cell_mm",
                            float(
                                e.value
                                or quality_cell_mm(str(STATE["mode"]), str(STATE["quality"]), ctx.settings.pen_width_mm)
                            ),
                        ),
                    )
                    .props(f"dense outlined {oracle.TYPING_PAUSE}")
                    .classes("w-28")
                    .tooltip(
                        "Trace: the resolution the drawing is followed at. Tone modes: sampling pitch, "
                        "where smaller means more detail and a much longer plot. Switching mode resets it."
                    )
                )
                ctx.fields["image_cell_mm"] = cell_field
                built_controls["cell"] = cell_field
                ctx.fields["image_detail"] = (
                    oracle.number_field(
                        "Detail",
                        value=STATE["detail"],
                        min=0.2,
                        step=0.2,
                        on_change=lambda e: set_field("detail", float(e.value or 1.0)),
                    )
                    .props(f"dense outlined {oracle.TYPING_PAUSE}")
                    .classes("w-28")
                    .tooltip("Hatch: line spacing mm. Contour: band count. Ignored by halftone/dither.")
                )
                ctx.fields["image_gamma"] = (
                    oracle.number_field(
                        "Gamma",
                        value=STATE["gamma"],
                        min=0.2,
                        max=4.0,
                        step=0.1,
                        on_change=lambda e: set_field("gamma", float(e.value or 1.0)),
                    )
                    .props(f"dense outlined {oracle.TYPING_PAUSE}")
                    .classes("w-24")
                    .tooltip("Above 1 lightens midtones, below 1 darkens them.")
                )
                ctx.fields["image_invert"] = ui.switch(
                    "Invert",
                    value=STATE["invert"],
                    on_change=lambda e: set_field("invert", bool(e.value)),
                )
                ctx.fields["image_autocontrast"] = ui.switch(
                    "Autocontrast",
                    value=STATE["autocontrast"],
                    on_change=lambda e: set_field("autocontrast", bool(e.value)),
                ).tooltip("Off for fabric photos: on, it stretches weave texture into ink.")

            enhance_help = helper_text(ENHANCE_HELP[str(STATE["enhance"])])

            def _set_enhance(event: Any) -> None:
                choice = str(event.value)
                # The switch is set rather than hidden or ignored: "photo" needs autocontrast
                # off, and an override the operator cannot see is how a knob starts lying.
                if choice == "photo" and bool(STATE["autocontrast"]):
                    ctx.fields["image_autocontrast"].set_value(False)
                set_field("enhance", choice)
                enhance_help.set_text(ENHANCE_HELP[choice])

            ctx.fields["image_enhance"] = oracle.select(
                list(ENHANCE_HELP),
                value=STATE["enhance"],
                label="Enhance",
                on_change=_set_enhance,
            )

            with oracle.toolbar(full_width=True) as wave_controls:
                ctx.fields["wave_orientation"] = oracle.select(
                    ["horizontal", "vertical"],
                    value=STATE["wave_orientation"],
                    label="Orientation",
                    on_change=lambda e: set_field("wave_orientation", str(e.value)),
                )
                ctx.fields["wave_connect"] = oracle.switch(
                    "One line",
                    value=bool(STATE["wave_connect"]),
                    on_change=lambda e: set_field("wave_connect", bool(e.value)),
                )
            built_controls["wave"] = wave_controls
            wave_controls.set_visibility(STATE["mode"] == "wave")

            with oracle.toolbar(full_width=True) as flow_controls:
                oracle.number_control(
                    ctx.fields,
                    "flow_dash_mm",
                    label="Dash mm",
                    value=float(STATE["flow_dash_mm"]),
                    default=0.0,
                    min_value=0.0,
                    step=0.5,
                    tooltip="0 draws continuous flow lines; above 0 alternates dashes and gaps.",
                    on_change=lambda: set_field("flow_dash_mm", float(ctx.fields["flow_dash_mm"].value or 0.0)),
                ).props("max=10")
            built_controls["flow"] = flow_controls
            flow_controls.set_visibility(STATE["mode"] == "flow")

            quality_label.set_text(_quality_text())

        def render_conversion() -> oracle.Render:
            if not STATE["bytes"]:
                raise ValueError("Upload an image to see the preview.")
            # Typed dict[str, Any], not inferred: a bare {"pen_width_mm": float} splat narrows to
            # dict[str, float], which mypy then reads as able to collide with image_to_polylines'
            # levels: int | None and autocontrast: bool.
            pen_param: dict[str, Any] = (
                {"pen_width_mm": ctx.settings.pen_width_mm} if STATE["mode"] in _PEN_AWARE_MODES else {}
            )
            wave_param: dict[str, Any] = (
                {
                    "orientation": str(STATE["wave_orientation"]),
                    "connect_rows": bool(STATE["wave_connect"]),
                }
                if STATE["mode"] == "wave"
                else {}
            )
            flow_param: dict[str, Any] = {"dash_mm": float(STATE["flow_dash_mm"])} if STATE["mode"] == "flow" else {}
            # The W x H boxes are what the picture must FIT IN, not what it is stretched to.
            # load_tone resamples to the box without ever reading the source's pixel
            # dimensions, so passing both straight through drew every non-square photo
            # squeezed -- and no mode downstream could tell, let alone undo it.
            #
            # The crop is applied first and the aspect measured after it: cropping to a
            # detail changes the shape of what is being fitted, and measuring the uncropped
            # file would fit a box the picture no longer has.
            source = prepared_bytes()
            art_w, art_h = fit_box(image_aspect(source), float(STATE["width_mm"]), float(STATE["height_mm"]))
            polylines = off_gil(
                image_to_polylines,
                source,
                mode=str(STATE["mode"]),
                width_mm=art_w,
                height_mm=art_h,
                cell_mm=_tone_cell_mm(),
                gamma=float(STATE["gamma"]),
                invert=bool(STATE["invert"]),
                max_segments=quality_max_segments(str(STATE["quality"])),
                lift_budget=int(STATE["lift_budget"]),
                min_stroke_mm=ctx.settings.pen_width_mm * 2.0,
                **enhance_kwargs(),
                **pen_param,
                **wave_param,
                **flow_param,
                **_mode_params(
                    str(STATE["mode"]),
                    float(STATE["detail"]),
                    str(STATE["quality"]),
                    str(STATE["source"]),
                    float(STATE["cell_mm"]),
                ),
            )
            stem = str(STATE["name"] or "image").rsplit(".", 1)[0]
            return oracle.Render(
                polylines=polylines,
                width_mm=art_w,
                height_mm=art_h,
                name=f"{stem}_{STATE['mode']}",
            )

        conversion = oracle.render_card(
            ctx,
            title="Conversion",
            controls=conversion_controls,
            render=render_conversion,
            button_label="PRINT IMAGE",
            travel_default=bool(STATE["show_travel"]),
            # tests/test_gui_workspaces.py reads the printable bytes back off STATE, and so does
            # anything else that already knows this module by its state dict.
            on_render=lambda svg: STATE.__setitem__("svg", svg),
            preview_slot=slots.get("image"),
            actions=actions,
        )
        card_handle["handle"] = conversion
        if (aspect := picture_aspect()) is not None:  # a restored picture opens at its real size
            show_real_size(*fit_box(aspect, float(STATE["width_mm"]), float(STATE["height_mm"])))
        # render_card owns the "Travel lines" switch, so register the one it built rather than
        # a second switch of our own. Without this the setting could be restored on load but
        # never recorded when the operator changed it.
        ctx.fields["image_show_travel"] = conversion.travel

    sections["sheet"] = ui.column().classes("w-full gap-2")
    with sections["sheet"]:

        def set_sheet(key: str, value: Any) -> None:
            SHEET_STATE[key] = value
            refresh_sheet_capacity()

        def sheet_controls() -> None:
            nonlocal sheet_info

            ui.input(
                "Image folder",
                value=SHEET_STATE["folder"],
                placeholder="/Users/you/Documents/ComfyUI/output/boats01",
                on_change=lambda e: set_sheet("folder", str(e.value or "")),
            ).props("dense outlined clearable").classes("w-full")

            with ui.row().classes("gap-2 w-full items-center"):
                ctx.fields["sheet_cell_width_mm"] = (
                    oracle.number_field(
                        "Cell width mm",
                        value=SHEET_STATE["cell_w"],
                        min=5,
                        step=5,
                        on_change=lambda e: set_sheet("cell_w", float(e.value or 40.0)),
                    )
                    .props("dense outlined")
                    .classes("w-32")
                )
                ctx.fields["sheet_cell_height_mm"] = (
                    oracle.number_field(
                        "Cell height mm",
                        value=SHEET_STATE["cell_h"],
                        min=5,
                        step=5,
                        on_change=lambda e: set_sheet("cell_h", float(e.value or 60.0)),
                    )
                    .props("dense outlined")
                    .classes("w-32")
                )
                ctx.fields["sheet_gap_mm"] = (
                    oracle.number_field(
                        "Gap mm",
                        value=SHEET_STATE["gap"],
                        min=0,
                        step=1,
                        on_change=lambda e: set_sheet("gap", float(e.value or 0.0)),
                    )
                    .props("dense outlined")
                    .classes("w-24")
                    .tooltip("0 = cells butt together. Above 0 = alley to cut in.")
                )
                ctx.fields["sheet_padding_mm"] = (
                    oracle.number_field(
                        "Padding mm",
                        value=SHEET_STATE["padding"],
                        min=0,
                        step=0.5,
                        on_change=lambda e: set_sheet("padding", float(e.value or 0.0)),
                    )
                    .props("dense outlined")
                    .classes("w-28")
                    .tooltip("Blank border between the cut line and the art.")
                )

            with ui.row().classes("gap-2 w-full items-center"):
                ctx.fields["sheet_shape"] = (
                    ui.select(
                        list(SHAPES),
                        value=SHEET_STATE["shape"],
                        label="Cut line",
                        on_change=lambda e: set_sheet("shape", str(e.value)),
                    )
                    .props("dense outlined")
                    .classes("w-32")
                )
                oracle.number_field(
                    "Sheet #",
                    value=SHEET_STATE["sheet_index"],
                    min=0,
                    step=1,
                    on_change=lambda e: set_sheet("sheet_index", int(e.value or 0)),
                ).props("dense outlined").classes("w-24").tooltip("0 = first sheet of the folder, 1 = next, ...")

            sheet_info = helper_text("Choose an image folder above to fill the sheet preview.")

        def render_sheet() -> oracle.Render:
            capacity = _sheet_capacity()
            files = _sheet_files()
            if capacity <= 0 or not files:
                raise ValueError("Set a folder and a cell size that fits the sheet first")
            start = int(SHEET_STATE["sheet_index"]) * capacity
            batch = files[start : start + capacity]
            if not batch:
                raise ValueError(f"Sheet {SHEET_STATE['sheet_index']} is past the end of the folder")
            polylines, _placed = off_gil(
                images_to_sheet_polylines,
                [path.read_bytes() for path in batch],
                sheet_width_mm=ctx.settings.sheet_width_mm,
                sheet_height_mm=ctx.settings.sheet_height_mm,
                margin_mm=ctx.settings.sheet_margin_mm,
                cell_width_mm=float(SHEET_STATE["cell_w"]),
                cell_height_mm=float(SHEET_STATE["cell_h"]),
                gap_mm=float(SHEET_STATE["gap"]),
                padding_mm=float(SHEET_STATE["padding"]),
                shape=str(SHEET_STATE["shape"]),
                mode=str(STATE["mode"]),
                cell_mm=_tone_cell_mm(),
                **({"pen_width_mm": ctx.settings.pen_width_mm} if STATE["mode"] in _PEN_AWARE_MODES else {}),
                gamma=float(STATE["gamma"]),
                invert=bool(STATE["invert"]),
                max_segments=quality_max_segments(str(STATE["quality"])),
                min_stroke_mm=ctx.settings.pen_width_mm * 2.0,
                **_mode_params(
                    str(STATE["mode"]),
                    float(STATE["detail"]),
                    str(STATE["quality"]),
                    str(STATE["source"]),
                    float(STATE["cell_mm"]),
                ),
            )
            stem = Path(SHEET_STATE["folder"]).name or "sheet"
            return oracle.Render(
                polylines=polylines,
                width_mm=ctx.settings.sheet_width_mm,
                height_mm=ctx.settings.sheet_height_mm,
                name=f"{stem}_sheet{int(SHEET_STATE['sheet_index'])}",
            )

        sheet_card_handle["handle"] = oracle.render_card(
            ctx,
            title="Frame sheet",
            helper=(
                "Fill one sheet from a folder, using the mode and tone settings above. "
                "Set the cell to your wooden frame's aperture; gap 0 butts the cells so one cut serves two prints."
            ),
            controls=sheet_controls,
            render=render_sheet,
            button_label="PRINT SHEET",
            # tests/test_gui_workspaces.py and anything else that knows this module by its
            # state dicts read the printable sheet back off SHEET_STATE.
            on_render=lambda svg: SHEET_STATE.__setitem__("svg", svg),
            preview_slot=slots.get("sheet"),
            actions=actions,
        )

    sections["motif"] = ui.column().classes("w-full gap-2")
    with sections["motif"]:
        bank_repaint = _build_bank_card(ctx)
        motif_refresh = _build_motif_card(
            ctx,
            preview_slot=slots.get("motif"),
            on_use_in_sketch=on_use_in_sketch,
            on_saved=bank_repaint,
        )

    def _sheet_files() -> list[Path]:
        folder = Path(SHEET_STATE["folder"]).expanduser()
        if not SHEET_STATE["folder"] or not folder.is_dir():
            return []
        return sorted(p for p in folder.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)

    def _sheet_capacity() -> int:
        return frame_grid_capacity(
            sheet_width_mm=ctx.settings.sheet_width_mm,
            sheet_height_mm=ctx.settings.sheet_height_mm,
            margin_mm=ctx.settings.sheet_margin_mm,
            cell_width_mm=float(SHEET_STATE["cell_w"]),
            cell_height_mm=float(SHEET_STATE["cell_h"]),
            gap_mm=float(SHEET_STATE["gap"]),
        )

    def refresh_sheet_capacity() -> None:
        # A knob change invalidates the built sheet, exactly as the old BUILD SHEET flow
        # did: PRINT SHEET must re-render with the current knobs, never send the geometry
        # of the previous ones.
        SHEET_STATE["svg"] = ""
        handle = sheet_card_handle.get("handle")
        if handle is not None:
            handle.invalidate()
        if sheet_info is None:
            return
        capacity = _sheet_capacity()
        sheet = ctx.settings
        if capacity <= 0:
            sheet_info.set_text(
                f"No cell fits: {SHEET_STATE['cell_w']:g}x{SHEET_STATE['cell_h']:g} mm on a "
                f"{sheet.sheet_width_mm:g}x{sheet.sheet_height_mm:g} mm sheet with a {sheet.sheet_margin_mm:g} mm margin."
            )
            return
        files = _sheet_files()
        if not files:
            sheet_info.set_text(f"{capacity} per sheet. Point 'Image folder' at a folder of images.")
            return
        total_sheets = math.ceil(len(files) / capacity)
        index = min(int(SHEET_STATE["sheet_index"]), total_sheets - 1)
        sheet_info.set_text(
            f"{len(files)} images, {capacity} per sheet -> {total_sheets} sheets. "
            f"Showing sheet {index + 1} of {total_sheets}."
        )

    refresh_preview()
    refresh_sheet_capacity()
    image_handle = card_handle["handle"]
    sheet_handle = sheet_card_handle["handle"]
    return {
        "image": oracle.Section(
            root=sections["image"],
            refresh=image_handle.refresh,
            print=image_handle.print,
            print_label="PRINT IMAGE",
            ready=image_handle.ready,
        ),
        "sheet": oracle.Section(
            root=sections["sheet"],
            refresh=sheet_handle.refresh,
            print=sheet_handle.print,
            print_label="PRINT SHEET",
            ready=sheet_handle.ready,
        ),
        # Motif saves to the bank instead of printing, so the strip only offers refresh.
        "motif": oracle.Section(root=sections["motif"], refresh=motif_refresh),
    }


def image_crop() -> CropBox:
    """The crop box both IMAGE and MOTIF draw through. Kept as one function because two
    copies of it were how the same picture came out framed two different ways."""
    return CropBox(
        left=float(STATE["crop_left"]),
        top=float(STATE["crop_top"]),
        width=float(STATE["crop_width"]),
        height=float(STATE["crop_height"]),
    )


def cropped_bytes() -> bytes:
    """STATE's picture as the modes should see it. Returns the original untouched at a full
    crop, so an untouched picture never pays a decode/re-encode round trip."""
    crop = image_crop()
    if (crop.left, crop.top, crop.width, crop.height) == (0.0, 0.0, 100.0, 100.0):
        return bytes(STATE["bytes"])
    return _cropped(bytes(STATE["bytes"]), crop.left, crop.top, crop.width, crop.height)


@lru_cache(maxsize=2)
def _cropped(data: bytes, left: float, top: float, width: float, height: float) -> bytes:
    # A decode and re-encode of a phone photo; every knob re-renders through it.
    return off_gil(crop_image, data, CropBox(left=left, top=top, width=width, height=height))


# A 25px Gaussian over a phone photo is the slowest thing on the preview path, and every
# knob below it -- mode, cell, gamma, quality -- re-renders through it.
# ponytail: two entries is the picture on screen and the one before it; raise it if the
# operator starts flipping between more.
@lru_cache(maxsize=2)
def _filtered(data: bytes) -> bytes:
    return off_gil(photo_filter, data)


def prepared_bytes() -> bytes:
    """The cropped picture, with the enhancement the operator chose already applied.

    One seam for both consumers and for the aspect measurement: photo_filter crops the
    letterbox bars off, which changes the shape being fitted, so measuring before it would
    fit a box the picture no longer has.
    """
    source = cropped_bytes()
    if str(STATE["enhance"]) != "photo" or not source:
        return source
    try:
        return _filtered(source)
    except (OSError, ValueError):
        # An unreadable picture is the converter's error to report, with its message.
        return source


def enhance_kwargs() -> dict[str, Any]:
    """What the chosen enhancement means to image_to_polylines.

    `normalize` stretches the coverage field the averaging produced, which line art does
    not fill; autocontrast stretches the IMAGE, which lifts weave and JPEG noise into ink
    and is why the photo path turns it off. GRID has hardcoded this pairing since it was
    learned on a group photo (blocks/gui/workspaces/grid.py).
    """
    enhance = str(STATE["enhance"])
    if enhance == "photo":
        return {"autocontrast": False, "normalize": True}
    if enhance == "line":
        return {"autocontrast": bool(STATE["autocontrast"]), "normalize": True}
    return {"autocontrast": bool(STATE["autocontrast"]), "normalize": False}


def _loop_running() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _traced_motif() -> tuple[str, int, int] | Exception:
    try:
        return build_motif_svg()
    except Exception as exc:  # noqa: BLE001
        # Deliberately broad. Segment and skeleton caps raise ValueError and trip routinely
        # when the crop is too wide -- a normal outcome to report. But
        # PIL.DecompressionBombError subclasses neither ValueError nor OSError, so a narrow
        # catch lets an oversized upload escape every handler and leaves a stale preview.
        return exc


def build_motif_svg() -> tuple[str, int, int]:
    """Trace the CREATE picture into a motif SVG. Returns (svg, strokes, points).

    The picture, the crop, the enhancement and the tone knobs come from STATE: a motif is
    the same picture, so a second set of the same knobs only bought two ways to be wrong.
    The crop is already inside prepared_bytes(), which is why no crop is passed here. Mode
    and cell stay MOTIF's, because they are answers about the 100 mm unit box.
    """
    polylines = off_gil(
        image_to_motif_polylines,
        prepared_bytes(),
        mode=str(MOTIF_STATE["mode"]),
        cell_mm=float(MOTIF_STATE["cell_mm"]),
        gamma=float(STATE["gamma"]),
        invert=bool(STATE["invert"]),
        despeckle_mm=float(MOTIF_STATE["despeckle_mm"]),
        simplify_mm=float(MOTIF_STATE["simplify_mm"]),
        **enhance_kwargs(),
    )
    return motif_svg(polylines), len(polylines), sum(len(p) for p in polylines)


def _build_bank_card(ctx: GuiContext) -> Any:
    """The pattern bank, shown. Returns a refresh closure so a save can repaint it.

    The bank existed for a release with no way to look at it: six motifs on disk, reachable
    only by changing a layer's generator to `bank` inside the sketch iframe, where an empty
    bank and a loaded one draw the same thing (sketch.js falls back to procedural motifs
    without a word). The sibling texture bank has had a picker since the day it landed.
    """
    with card("Pattern bank", compact=True):
        helper_text("What the sketch's `bank` generator tiles, in the order it walks them.")
        grid = ui.column().classes("w-full gap-2")

    def repaint() -> None:
        grid.clear()
        motifs = bank.load_bank()
        broken = bank.unreadable_motifs()
        with grid:
            count = f"{len(motifs)} motif{'s' if len(motifs) != 1 else ''}"
            micro_label(f"{count}, {len(broken)} unreadable: {', '.join(broken)}" if broken else count)
            if not motifs:
                helper_text("Empty. Trace one below, or drop an SVG into assets/patterns/.")
                return
            with ui.row().classes("w-full gap-2 flex-wrap"):
                for name, polylines in motifs.items():
                    # One bordered card per motif: drawing, name and DELETE read as one thing
                    # (audit 2026-12-10 F-026: unframed, with thumbnails cropped to a single stroke).
                    with ui.column().classes("motif-card"):
                        # motif_svg is what SAVE TO BANK writes, so the tile is the motif
                        # itself rather than a second rendering that could disagree.
                        ui.html(motif_svg(polylines)).classes("motif-thumb")
                        name_input = (
                            ui.input(value=name)
                            .props("dense outlined")
                            .classes("w-24")
                            .tooltip("Rename: press Enter. Names arrive from photo filenames.")
                        )

                        def rename(_: Any = None, name: str = name, field: Any = name_input) -> None:
                            try:
                                bank.rename_motif(name, str(field.value or ""))
                            except (ValueError, OSError) as exc:
                                ui.notify(f"Rename failed: {exc}", color="negative")
                            _reload_sketch_bank()
                            repaint()

                        name_input.on("keydown.enter", rename)
                        oracle.stop_button(
                            "DELETE",
                            lambda name=name: ctx.confirm_action(
                                "DELETE MOTIF",
                                f"Moves '{name}' out of the bank into assets/patterns/.removed/, "
                                "where it can be dragged back.",
                                lambda name=name: _delete_motif(name, repaint),
                            ),
                        )

    repaint()
    return repaint


def _delete_motif(name: str, repaint: Any) -> None:
    try:
        bank.delete_motif(name)
    except (ValueError, OSError) as exc:
        ui.notify(f"Delete failed: {exc}", color="negative")
        return
    _reload_sketch_bank()
    repaint()


def _reload_sketch_bank() -> None:
    """Nudge the sketch iframe to re-fetch. It reads the bank once in setup(), so without
    this a motif saved, renamed or removed stays as it was until the iframe reloads."""
    ui.run_javascript("document.getElementById('generative-frame')?.contentWindow?.postMessage({type: 'bank'}, '*');")


def _build_motif_card(
    ctx: GuiContext, preview_slot: Any = None, on_use_in_sketch: Any = None, on_saved: Any = None
) -> Any:
    """The CREATE picture, traced small and saved into the pattern bank.

    MOTIF used to be a second copy of IMAGE: its own uploader, crop, mode, cell, gamma,
    invert and autocontrast, beside IMAGE's identical set, for the same picture. It now
    reads STATE and owns only what the bank needs -- despeckle, simplify, and the name the
    file is saved under. `ctx` is taken for those two sticky knobs; `preview_slot` puts the
    traced motif on the CREATE canvas; `on_use_in_sketch` is the screen's mode switch, so
    the motif->bank->sketch loop closes on screen. Returns the refresh closure for the
    screen's shared strip.
    """
    preview: Any = None
    if preview_slot is not None:
        with preview_slot:
            preview = ui.html().classes("preview-frame preview-fill w-full")
    with card("Save a motif to the bank", compact=True):
        helper_text(
            "Crop the picture on IMAGE down to ONE motif, then save it here. "
            "The picture, the crop, gamma, invert and autocontrast are IMAGE's; "
            "mode and cell are set for a 100 mm motif, where contour at 1 band is one outline."
        )
        status_label = helper_text("-")
        if preview is None:
            preview = ui.html().classes("preview-frame w-full")

        motif_run = {"generation": 0}

        def refresh() -> None:
            # Cleared up front, never only inside the handler: whatever goes wrong
            # below, SAVE TO BANK must not be left holding the previous motif and
            # write it under the new name.
            MOTIF_STATE["svg"] = ""
            if not STATE["bytes"]:
                preview.content = oracle.preview_message(
                    "Upload a picture on IMAGE, crop it to one motif, then trace it here."
                )
                preview.update()
                status_label.set_text("Upload a picture on IMAGE to begin")
                return
            motif_run["generation"] += 1
            if not _loop_running():
                show(_traced_motif())  # headless build and tests: no loop to wait on
                return
            status_label.set_text("Tracing...")
            background_tasks.create(trace_in_background(motif_run["generation"]))

        async def trace_in_background(generation: int) -> None:
            # A thread that waits on a worker process: tracing on the loop froze the page.
            outcome = await run.io_bound(_traced_motif)
            if generation == motif_run["generation"] and outcome is not None:  # stale results dropped
                show(outcome)

        def show(outcome: tuple[str, int, int] | Exception) -> None:
            if isinstance(outcome, Exception):
                preview.content = oracle.preview_message(str(outcome))
                preview.update()
                status_label.set_text(str(outcome))
                return
            svg, strokes, points = outcome
            MOTIF_STATE["svg"] = svg
            preview.content = svg
            preview.update()
            status_label.set_text(f"{strokes} strokes, {points} points")

        def set_motif(key: str, value: Any) -> None:
            MOTIF_STATE[key] = value
            refresh()

        # The knobs that are about the 100 mm motif rather than about the picture. IMAGE's
        # pitch and mode do not survive the change of scale: "trace" at 0.10 mm generates
        # 223k segments here, and at a motif pitch it finds no outline at all.
        with oracle.toolbar(full_width=True):
            ctx.fields["motif_mode"] = (
                ui.select(
                    sorted(MODES),
                    value=MOTIF_STATE["mode"],
                    label="Mode",
                    on_change=lambda e: set_motif("mode", str(e.value)),
                )
                .props("dense outlined")
                .classes("w-40")
                .tooltip("Contour at 1 band gives a single outline; more bands double every stroke.")
            )
            ctx.fields["motif_cell_mm"] = (
                oracle.number_field(
                    "Cell mm",
                    value=MOTIF_STATE["cell_mm"],
                    min=0.1,
                    step=0.1,
                    on_change=lambda e: set_motif("cell_mm", float(e.value or 0.8)),
                )
                .props(f"dense outlined {oracle.TYPING_PAUSE}")
                .classes("w-28")
                .tooltip("Sampling pitch on the 100 mm motif. Smaller = more detail and more points.")
            )

        with oracle.toolbar(full_width=True):
            ctx.fields["motif_despeckle_mm"] = (
                oracle.number_field(
                    "Despeckle mm",
                    value=MOTIF_STATE["despeckle_mm"],
                    min=0,
                    step=0.5,
                    on_change=lambda e: set_motif("despeckle_mm", float(e.value or 0.0)),
                )
                .props(f"dense outlined {oracle.TYPING_PAUSE}")
                .classes("w-32")
                .tooltip("Drops strokes whose bounding box is smaller than this.")
            )
            ctx.fields["motif_simplify_mm"] = (
                oracle.number_field(
                    "Simplify mm",
                    value=MOTIF_STATE["simplify_mm"],
                    min=0,
                    step=0.1,
                    on_change=lambda e: set_motif("simplify_mm", float(e.value or 0.0)),
                )
                .props(f"dense outlined {oracle.TYPING_PAUSE}")
                .classes("w-32")
                .tooltip("Douglas-Peucker tolerance on a 100 mm motif.")
            )

        with oracle.toolbar(full_width=True):
            ui.input(
                "Motif name",
                value=MOTIF_STATE["motif_name"],
                on_change=lambda e: MOTIF_STATE.update(motif_name=str(e.value or "")),
            ).props("dense outlined").classes("w-56")

            def save_motif() -> bool:
                if not MOTIF_STATE["svg"]:
                    refresh()
                if not MOTIF_STATE["svg"]:
                    ui.notify("Nothing to save — check the preview first", color="warning")
                    return False
                # The picture's filename, when nothing was typed: the operator names the
                # motif in the bank card if IMG_2938 is not what it should be called.
                fallback = Path(str(STATE["name"] or "motif")).stem or "motif"
                try:
                    target = bank.save_motif(str(MOTIF_STATE["motif_name"] or fallback), str(MOTIF_STATE["svg"]))
                except (ValueError, OSError) as exc:
                    ui.notify(f"Save failed: {exc}", color="negative")
                    return False
                _reload_sketch_bank()
                if on_saved is not None:
                    on_saved()
                ui.notify(f"Saved {target.name} to the pattern bank", color="positive")
                return True

            def use_in_sketch() -> None:
                # Save, then jump to the sketch whose bank just gained the motif. The loop
                # motif -> bank -> sketch used to close entirely off-stage.
                if save_motif() and on_use_in_sketch is not None:
                    on_use_in_sketch()

            primary_action_button("SAVE TO BANK", lambda: save_motif())
            if on_use_in_sketch is not None:
                safe_action_button("USE IN SKETCH", use_in_sketch)
            if preview_slot is None:
                # On the CREATE screen the shared strip owns REFRESH; standalone builds
                # (tests) keep their own button.
                safe_action_button("REFRESH", lambda: refresh())

        refresh()
        return refresh
