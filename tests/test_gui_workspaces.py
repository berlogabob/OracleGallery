"""Headless regression coverage for the NiceGUI operator workspaces.

Each workspace exposes `build(ctx: GuiContext) -> None`, called from
`blocks/gui/service.py` inside a `ui.tab_panel`. NiceGUI elements attach to an
implicit default page context even without a running server (verified: plain
`with ui.column(): ui.label(...)` works with no `ui.run()`), so `build(ctx)` can be
exercised directly under a `ui.column()` wrapper without starting a real server or
event loop.

`GuiContext()` is constructed for real (not mocked) so a workspace referencing a
renamed/removed `ctx` attribute or shared helper fails loudly here, exactly like it
would in the running app. The one exception is `load_gui_settings`, which is
monkeypatched to return fresh `GuiSettings()` defaults instead of reading the
developer's real `runtime/gui_settings.json` (that file lives outside the
`conftest.py` sandbox and its contents are not test-controlled). Every other root
`GuiContext()` touches -- the runtime store, spool, uploader session roots -- is
already sandboxed by `conftest.py`. `assets/symbols` is deliberately real per that
same sandbox: it is a read-only bundled asset root.
"""

from __future__ import annotations

import asyncio
import inspect
import io
import math
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import Any

import pytest
from nicegui import ui
from PIL import Image, ImageDraw

from neje_oracle.blocks.gui import screens
from neje_oracle.blocks.gui.context import GuiContext
from neje_oracle.blocks.gui.support import estimate_svg_seconds
from neje_oracle.blocks.gui.workspaces import calibration, connection, generative, work
from neje_oracle.blocks.gui.workspaces import image as image_workspace
from neje_oracle.blocks.gui.workspaces import tests as tests_workspace
from neje_oracle.blocks.gui.workspaces import texture as texture_workspace
from neje_oracle.blocks.imaging.modes import MODES, image_to_polylines, polylines_to_svg
from nejedraw_common.config import PlotterSettings
from nejedraw_common.gui_settings import GuiSettings
from nejedraw_common.models import SystemMode
from nejedraw_common.origin_markers import ALL_ORIGINS
from nejedraw_common.pen_profiles import PEN_PROFILE_FIELDS, apply_pen_profile


def _new_ctx(monkeypatch: pytest.MonkeyPatch) -> GuiContext:
    monkeypatch.setattr("neje_oracle.blocks.gui.context.load_gui_settings", lambda *a, **k: GuiSettings())
    return GuiContext()


def test_connection_workspace_builds_and_populates_fluidnc_and_jog_controls(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _new_ctx(monkeypatch)

    with ui.column():
        connection.build(ctx)

    # Jog no longer belongs to this tab -- it is in the machine rail, reachable from every
    # workspace. See test_machine_rail_owns_the_controls_that_bring_the_machine_up.
    assert {"jog_step", "jog_feed"}.isdisjoint(ctx.fields.keys())
    assert {"webui", "telnet", "state", "mpos", "pins", "modal", "message", "target"} <= ctx.fluidnc_labels.keys()


def test_calibration_workspace_builds_and_populates_layout_and_scale_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _new_ctx(monkeypatch)

    with ui.column():
        calibration.build_sections(ctx)

    expected_fields = {
        "layout_mode",
        "cell_diameter_mm",
        "gap_mm",
        "sheet_width_mm",
        "sheet_height_mm",
        "sheet_margin_mm",
        "marker_diameter_mm",
        "include_rings",
        "include_markers",
        "organic_enabled",
        "organic_cell_size_mm",
        "organic_seed",
        "organic_rotation_ramp",
        "organic_scale_ramp",
        "sample_step_mm",
        "sample_density_exponent",
        "sample_min_step_mm",
        "sample_max_step_mm",
        "streaming_mode",
        "randomness",
        "randomness_fine",
        "global_scale",
        "travel_rate",
        "draw_rate",
        "xy_acceleration_mm_s2",
        # z_up_mm / z_down_mm / z_fix_mm are derived now (sync_z_from_pulses) and have no
        # widget of their own; the five microsecond fields below are what is actually tuned.
        "z_top_mech_us",
        "z_top_soft_us",
        "z_load_us",
        "z_bottom_soft_us",
        "z_bottom_mech_us",
        "z_feed_mm_min",
        "z_step",
    }
    assert expected_fields <= ctx.fields.keys()
    # The removed millimetre fields must have no widget of their own any more -- editing
    # them would do nothing, since sync_z_from_pulses overwrites them on every save.
    assert {"z_up_mm", "z_down_mm", "z_fix_mm"}.isdisjoint(ctx.fields.keys())

    # One scale slider per bundled base symbol, one origin checkbox pair per origin --
    # asserted by count (not hardcoded names) since the bundled symbol set can grow.
    scale_keys = [key for key in ctx.fields if key.startswith("scale:")]
    show_origin_keys = [key for key in ctx.fields if key.startswith("show_origin:")]
    print_origin_keys = [key for key in ctx.fields if key.startswith("print_origin:")]
    assert len(scale_keys) == len(ctx.symbols)
    assert len(show_origin_keys) == len(ALL_ORIGINS)
    assert len(print_origin_keys) == len(ALL_ORIGINS)

    assert {"effective", "points", "load", "limits"} <= ctx.gcode_labels.keys()
    assert ctx.capacity_label is not None


def test_tests_workspace_builds_and_populates_direct_svg_origin_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _new_ctx(monkeypatch)

    with ui.column():
        tests_workspace.build(ctx)

    assert {"direct_svg_origin_x_mm", "direct_svg_origin_y_mm"} <= ctx.fields.keys()
    assert ctx.uploaded_svg_label is not None


def test_work_workspace_builds_and_populates_thermal_queue_and_log_controls(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _new_ctx(monkeypatch)

    with ui.column():
        work.build_diagnostics(ctx)

    assert {"thermal_printer_url", "thermal_session_dir", "log_filter"} <= ctx.fields.keys()
    assert "message" in ctx.thermal_printer_labels
    assert ctx.logs_view is not None
    # Queue detail and the system-check line moved to the PRINT screen with the run half.


def test_print_screen_owns_the_run_readouts_and_no_start_twin(monkeypatch: pytest.MonkeyPatch) -> None:
    """PRINT carries the sheet, the run controls and the queue detail -- and no START PRINT.

    The old Exhibition card duplicated the rail's start button; the canvas and its readouts
    absorbed the Exhibition, System run, System check and Queue cards. Starting a run has
    exactly one home: the rail's next-action button.
    """
    ctx = _new_ctx(monkeypatch)

    with ui.column():
        screens.build_print(ctx)

    assert {"sheet", "cells", "message"} <= ctx.plotter_labels.keys()
    assert ctx.progress is not None
    assert ctx.preview is not None, "the sheet preview lives on PRINT now, not in a global column"
    assert {"state", "pending", "active", "failed", "message"} <= ctx.queue_labels.keys()
    assert ctx.system_check_label is not None

    rendered = {
        str(text)
        for element in ui.context.slot.parent.descendants()
        for text in (getattr(element, "text", None), element._props.get("label"))
        if text
    }
    assert not any("START PRINT" in t for t in rendered), "starting a run has exactly one home: the rail"


def test_generative_workspace_builds_sketch_and_line_text_cards_without_raising(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = _new_ctx(monkeypatch)

    with ui.column():
        generative.build_sketch_canvas()
        generative.build_sketch_controls(ctx)
        generative.build_text(ctx)

    # Building without raising is the regression signal (catches a renamed ctx attribute,
    # e.g. print_generative_svg, or a shx.list_fonts() break).
    #
    # This used to assert ctx.fields == {}, pinning the defect it was meant to guard: the
    # stream controls reached no persistence layer at all, so after a reload the switch
    # rendered ON from a module global while the fresh iframe had never been told to
    # stream. They register now, and pull_settings_from_fields persists them.
    assert {"stream_enabled", "stream_interval_seconds"} <= ctx.fields.keys()

    # Driven through the widgets' own handlers, which is the path a reload has to survive.
    # These controls save via ctx.save_settings() rather than pull_settings_from_fields(),
    # because that indexes the calibration fields and this tab can be built on its own.
    ctx.fields["stream_interval_seconds"].value = 42
    assert ctx.settings.stream_interval_seconds == 42

    # The switch alone must NOT arm the stream: streaming draws real ink unattended, so
    # flicking it opens the arm gate (estimate + explicit ARM STREAM) instead of persisting.
    ctx.fields["stream_enabled"].value = True
    assert ctx.settings.stream_enabled is False
    # Dialogs teleport to the page container, outside the column subtree -- search the
    # client's element registry instead of the tree.
    rendered = {
        str(text)
        for element in ui.context.client.elements.values()
        for text in (getattr(element, "text", None), element._props.get("label"))
        if text
    }
    assert "ARM STREAM" in rendered


def test_texture_workspace_builds_and_renders_a_shipped_preset(monkeypatch: pytest.MonkeyPatch) -> None:
    """build() calls refresh() once, so this exercises the whole evaluate -> render -> cost path,
    not just the widget tree. Reaching the end without raising is the regression signal."""
    ctx = _new_ctx(monkeypatch)

    with ui.column():
        texture_workspace.build_canvas()
        texture_workspace.build_controls(ctx)

    assert ctx.fields == {}
    # Pick a shipped preset the way the operator would, and confirm real geometry comes back.
    texture_workspace.STATE["graph"] = "clouds"
    texture_workspace.STATE["width_mm"] = 60.0
    texture_workspace.STATE["height_mm"] = 60.0
    texture_workspace.STATE["cell_mm"] = 1.0
    with ui.column():
        texture_workspace.build_canvas()
        texture_workspace.build_controls(ctx)
    assert texture_workspace.STATE["svg"].startswith("<svg")
    texture_workspace.STATE["graph"] = ""


def test_image_workspace_generates_real_preview_svg_for_uploaded_image(monkeypatch: pytest.MonkeyPatch) -> None:
    """build() unconditionally calls the module's refresh_preview() once at the end;
    pre-seeding the image bytes before build() makes that call exercise the actual
    image -> polylines -> svg pipeline, not just the empty-state branch.

    The conversion knobs are set on ctx.settings rather than on STATE, because build() now
    seeds STATE from settings first -- which is the restore-after-restart path, exercised here
    as a side effect: what lands in the preview is what the operator last chose.
    """
    buffer = io.BytesIO()
    Image.new("RGB", (40, 40), color=(120, 120, 120)).save(buffer, format="PNG")
    ctx = _new_ctx(monkeypatch)
    ctx.settings.image_mode = "halftone"
    ctx.settings.image_width_mm = 40.0
    ctx.settings.image_height_mm = 40.0
    ctx.settings.image_cell_mm = 5.0

    previous = dict(image_workspace.STATE)
    try:
        # Only the per-picture keys, which are exactly the ones build() must NOT overwrite.
        image_workspace.STATE.update({"name": "swatch.png", "bytes": buffer.getvalue()})
        with ui.column():
            image_workspace.build_sections(ctx)

        assert "<svg" in image_workspace.STATE["svg"]
        assert image_workspace.STATE["mode"] == "halftone", "sticky knobs must restore from settings"
    finally:
        # Module-level state shared with every other test in this file: leaving 40 mm of
        # halftone behind would silently change what the round-trip test renders.
        image_workspace.STATE.clear()
        image_workspace.STATE.update(previous)


def test_a_wide_picture_keeps_its_shape_on_the_image_tab(monkeypatch: pytest.MonkeyPatch) -> None:
    """The W x H numbers are a box the picture fits in, not a box it is stretched to.

    Both default to 150, so before the fit every landscape photo was plotted squeezed into
    a square -- silently, because the distortion happens in load_tone before any mode runs.
    """
    image = Image.new("L", (400, 200), 255)
    ImageDraw.Draw(image).rectangle((0, 0, 399, 199), outline=0, width=10)
    ctx = _new_ctx(monkeypatch)
    ctx.settings.image_mode = "trace"
    ctx.settings.image_width_mm = 150.0
    ctx.settings.image_height_mm = 150.0
    ctx.settings.image_cell_mm = 1.0

    previous = dict(image_workspace.STATE)
    try:
        image_workspace.STATE.update({"name": "wide.png", "bytes": _to_png(image)})
        with ui.column():
            image_workspace.build_sections(ctx)
        svg = image_workspace.STATE["svg"]
        assert 'width="150' in svg and 'height="75' in svg, svg[:200]
    finally:
        image_workspace.STATE.clear()
        image_workspace.STATE.update(previous)


def test_motif_card_traces_the_image_tabs_picture(monkeypatch: pytest.MonkeyPatch) -> None:
    """Same trick as the preview test above: build() calls the card's refresh() once at the
    end, so seeding STATE runs the real crop -> trace -> unit-box -> svg pipeline rather
    than the empty-state branch. Seeding STATE and not MOTIF_STATE is the point: MOTIF has
    no picture of its own any more.
    """
    image = Image.new("L", (200, 200), 255)
    ImageDraw.Draw(image).ellipse((60, 60, 140, 140), fill=0)
    previous = dict(image_workspace.STATE)
    try:
        image_workspace.STATE.update({"name": "glyph.png", "bytes": _to_png(image)})
        ctx = _new_ctx(monkeypatch)
        with ui.column():
            image_workspace.build_sections(ctx)
        assert "<svg" in image_workspace.MOTIF_STATE["svg"]
    finally:
        image_workspace.STATE.clear()
        image_workspace.STATE.update(previous)


def test_motif_card_reports_a_bad_crop_instead_of_raising(monkeypatch: pytest.MonkeyPatch) -> None:
    """A crop landing on blank paper is a normal operator outcome, not a crash."""
    previous = dict(image_workspace.STATE)
    try:
        image_workspace.STATE.update({"name": "blank.png", "bytes": _to_png(Image.new("L", (200, 200), 255))})
        ctx = _new_ctx(monkeypatch)
        with ui.column():
            image_workspace.build_sections(ctx)
        assert image_workspace.MOTIF_STATE["svg"] == ""
    finally:
        image_workspace.STATE.clear()
        image_workspace.STATE.update(previous)


def test_photo_enhance_crops_the_bars_and_turns_autocontrast_off() -> None:
    """GRID's pairing, now reachable from IMAGE: bars cropped, lighting flattened,
    autocontrast off because it lifts JPEG noise into ink on a photograph.

    The bars are the visible half of it -- a 200x120 picture inside 200x200 of black is
    what a phone screenshot of a photo looks like, and every tone mode filled those bars
    with ink before the filter existed. The crop lands on the disc's own 61 rows, not on
    the 120 of the band: a flat edge row is a bar whatever colour it is, which is what
    makes the filter survive white-bar and transparent-bar versions of the same photo.
    """
    image = Image.new("L", (200, 200), 0)
    ImageDraw.Draw(image).rectangle((0, 40, 199, 159), fill=255)
    ImageDraw.Draw(image).ellipse((60, 70, 140, 130), fill=40)
    previous = dict(image_workspace.STATE)
    try:
        image_workspace.STATE.update({"name": "photo.png", "bytes": _to_png(image), "enhance": "none"})
        assert image_workspace.prepared_bytes() == image_workspace.STATE["bytes"]
        assert image_workspace.enhance_kwargs() == {"autocontrast": True, "normalize": False}

        image_workspace.STATE["enhance"] = "line"
        assert image_workspace.enhance_kwargs() == {"autocontrast": True, "normalize": True}

        image_workspace.STATE["enhance"] = "photo"
        assert image_workspace.enhance_kwargs() == {"autocontrast": False, "normalize": True}
        with Image.open(io.BytesIO(image_workspace.prepared_bytes())) as filtered:
            assert filtered.height == 61, "every flat edge row goes; the disc's rows stay"
    finally:
        image_workspace.STATE.clear()
        image_workspace.STATE.update(previous)


def test_crop_reaches_both_the_image_render_and_the_motif(monkeypatch: pytest.MonkeyPatch) -> None:
    """The crop is the picture's, not the job's: one box, both consumers.

    The disc sits in the left half only, so the crop decides whether there is anything to
    trace at all: the left half is a motif, the right half is blank paper and takes the
    "no motif found" branch.
    """
    image = Image.new("L", (200, 200), 255)
    ImageDraw.Draw(image).ellipse((20, 60, 80, 140), fill=0)
    previous = dict(image_workspace.STATE)
    try:
        image_workspace.STATE.update({"name": "half.png", "bytes": _to_png(image)})
        # The black half: both sides find ink.
        image_workspace.STATE.update(crop_left=0.0, crop_width=50.0)
        ctx = _new_ctx(monkeypatch)
        with ui.column():
            image_workspace.build_sections(ctx)
        assert "<svg" in image_workspace.MOTIF_STATE["svg"]
        assert len(image_workspace.cropped_bytes()) != len(image_workspace.STATE["bytes"])

        # The white half: nothing to trace, reported rather than raised.
        image_workspace.STATE.update(crop_left=50.0, crop_width=50.0)
        with ui.column():
            image_workspace.build_sections(ctx)
        assert image_workspace.MOTIF_STATE["svg"] == ""
    finally:
        image_workspace.STATE.clear()
        image_workspace.STATE.update(previous)


def test_every_gui_control_survives_a_settings_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every control bound to a GuiSettings field must actually persist.

    `pull_settings_from_fields` is a hand-written field-by-field copy, so a control missing
    from it is silently inert: the operator moves it, the value is read back from the
    widget on the next refresh, and nothing is ever written. `pen_width_mm` sat on
    GuiSettings for months with a value and no working control for exactly this reason.

    Rather than trusting a fixed list, this discovers the controls by building every
    workspace and intersecting ctx.fields with the GuiSettings field names -- so a control
    added later is covered without anyone remembering to extend the test.
    """
    ctx = _new_ctx(monkeypatch)
    with ui.column():
        # The whole page: pull_settings_from_fields reads controls from several tabs at
        # once (the direct-SVG origin lives on TESTS, the feeds on CALIBRATION).
        #
        # IMAGE is in the list because it was not: its twenty-odd knobs lived in module
        # dicts, reached no persistence layer, and this test never built the workspace, so
        # the whole class of bug was invisible to the one test written to catch it.
        for build in (
            connection.build,
            calibration.build_sections,
            tests_workspace.build,
            work.build_diagnostics,
            image_workspace.build_sections,
        ):
            build(ctx)

    # Probe per declared type: an int field is pulled through int(), so a fractional
    # probe would truncate and read as "did not survive" when it persisted correctly.
    numeric = {field.name: field.type for field in dataclass_fields(GuiSettings()) if field.type in ("float", "int")}
    bound = sorted(key for key in ctx.fields if key in numeric)
    assert set(PEN_PROFILE_FIELDS) <= set(bound), "a pen profile field has no control"
    assert len(bound) >= 25, f"only {len(bound)} controls discovered; did a workspace fail to build?"

    # The five Z pulse fields validate against EACH OTHER (ZPositions.problems(), via
    # ctx.commit_z_position, which fires on every value assignment, not only real UI edits
    # -- see test_the_five_pulse_fields_survive_a_settings_round_trip below). The single
    # shared probe here would invert them and get refused, which is a fact about their
    # ordering constraint, not a missing-control bug -- so they get their own test instead.
    z_pulse_fields = {"z_top_mech_us", "z_top_soft_us", "z_load_us", "z_bottom_soft_us", "z_bottom_mech_us"}
    bound = [key for key in bound if key not in z_pulse_fields]

    # Values no default equals, so "survived" cannot be confused with "never written".
    probes = {key: (7 if numeric[key] == "int" else 3.25) for key in bound}
    # Under 10 mm/s2 the save repairs acceleration as garbage (_repair_xy_acceleration).
    probes["xy_acceleration_mm_s2"] = 125.0
    for key, value in probes.items():
        ctx.fields[key].value = value
    ctx.pull_settings_from_fields()

    inert = [key for key, value in probes.items() if getattr(ctx.settings, key) != value]
    assert not inert, f"controls exist but never persist (add them to pull_settings_from_fields): {inert}"


def test_the_five_pulse_fields_survive_a_settings_round_trip(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same guard as the test above, adapted for the one family of controls it excludes.

    The five Z pulse fields validate as an ordered set (ZPositions.problems(), via
    ctx.commit_z_position), so a single shared probe value is not usable here -- each field
    gets its own, still distinct from the shipped default, and still a valid ordered set
    both before and after every individual field lands, since commit_z_position fires on
    each assignment as it happens, exactly like a real edit.
    """
    ctx = _new_ctx(monkeypatch)
    with ui.column():
        # The whole page, like the test above: commit_z_position persists through
        # persist_and_refresh, which pulls controls from several tabs at once.
        for build in (
            connection.build,
            calibration.build_sections,
            tests_workspace.build,
            work.build_diagnostics,
            image_workspace.build_sections,
        ):
            build(ctx)

    probes = {
        "z_top_mech_us": 500,
        "z_top_soft_us": 510,
        "z_load_us": 800,
        "z_bottom_soft_us": 900,
        "z_bottom_mech_us": 950,
    }
    for key, value in probes.items():
        ctx.fields[key].value = value
    ctx.pull_settings_from_fields()

    inert = [key for key, value in probes.items() if getattr(ctx.settings, key) != value]
    assert not inert, f"pulse controls exist but never persist: {inert}"


def test_applying_a_profile_leaves_machine_settings_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _new_ctx(monkeypatch)
    ctx.settings.sheet_width_mm = 210.0
    apply_pen_profile(ctx.settings, "gel")
    assert ctx.settings.sheet_width_mm == 210.0
    assert ctx.settings.pen_profile == "gel"


def test_travel_toggle_changes_only_the_view() -> None:
    """Hiding travel lines must change the picture on screen and nothing else.

    The switch selects between two serializers, and one of them emits red <line> elements
    that svg_gcode would gladly draw. If the toggle ever reached the print path, turning it
    on would make the pen trace every pen-up move.
    """
    polylines = [[(0.0, 0.0), (10.0, 0.0)], [(30.0, 30.0), (40.0, 30.0)]]
    try:
        image_workspace.STATE["show_travel"] = True
        with_travel = image_workspace.preview_svg(polylines, width_mm=50, height_mm=50)
        image_workspace.STATE["show_travel"] = False
        without = image_workspace.preview_svg(polylines, width_mm=50, height_mm=50)
    finally:
        image_workspace.STATE["show_travel"] = True

    assert "<line" in with_travel
    assert "<line" not in without
    # Travel hidden, the preview IS the printed geometry — same serializer, same output.
    assert without == polylines_to_svg(polylines, width_mm=50, height_mm=50)
    assert with_travel.count("<polyline") == without.count("<polyline")


def test_mode_params_are_accepted_by_every_mode() -> None:
    """Every key the GUI emits must be a real keyword of the mode it is aimed at.

    The old version of this test hardcoded four modes and so proved nothing about the two
    added since; a bad key only surfaces as a TypeError once an operator picks that mode.
    """
    for name, function in MODES.items():
        accepted = set(inspect.signature(function).parameters)
        for quality in image_workspace.QUALITY_PRESETS:
            produced = image_workspace._mode_params(name, 1.0, quality)
            assert set(produced) <= accepted, f"{name}/{quality} passes {set(produced) - accepted}"


def test_every_quality_preset_converts_without_dead_ending() -> None:
    """A preset the operator can select must never hand them a blank preview.

    This is the shipped-defaults bug in general form: halftone at cell 1.5 used to raise on
    every real image, and the first cut of the fader put `fine` past the skeleton cap. Both
    budgets rise with the preset precisely so the slow end stays reachable.

    The fixture has to be busy and full-size — an earlier version used a 256 px swatch on an
    80 mm frame, which is far too small to reach either cap and so proved nothing.
    """
    data = _dense_line_art_png()

    for name in MODES:
        for quality in image_workspace.QUALITY_PRESETS:
            image_to_polylines(
                data,
                mode=name,
                width_mm=150.0,
                height_mm=150.0,
                cell_mm=image_workspace.quality_cell_mm(name, quality),
                max_segments=image_workspace.quality_max_segments(quality),
                **image_workspace._mode_params(name, 1.0, quality),
            )


def test_quality_fader_buys_detail_monotonically() -> None:
    """Pushing the fader up must actually add strokes, or the label is lying about the cost."""
    strokes = []
    for quality in image_workspace.QUALITY_PRESETS:
        polylines = image_to_polylines(
            _line_art_png(),
            mode="trace",
            width_mm=100.0,
            height_mm=100.0,
            # A hair-thin pen, so this measures the fader and only the fader. quality_cell_mm
            # now floors trace's grid at half the pen width, and with a real nib that floor
            # binds hard enough to flatten the top presets into each other — which is correct
            # behaviour, and is asserted separately by test_pen_width_floors_the_fader.
            cell_mm=image_workspace.quality_cell_mm("trace", quality, 0.05),
            max_segments=image_workspace.quality_max_segments(quality),
            **image_workspace._mode_params("trace", 1.0, quality),
        )
        strokes.append(sum(len(p) - 1 for p in polylines))
    # Deliberately not asserting step-by-step monotonicity on segment count, because that
    # is not monotonic and should not be: a coarser grid blurs neighbouring strokes into
    # one thicker stroke, which then earns more weight passes. Measured, draft can emit
    # more segments than fast while resolving strictly less.
    #
    # Fidelity is the property that really is ordered, and it is verified against the real
    # folders by the sweep recorded next to _TYPICAL_MINUTES (draft 0.881 -> max 0.947).
    # What this test can cheaply guarantee is that the fader's range is worth having.
    assert strokes[-1] > strokes[0] * 2, f"max barely differs from draft: {strokes}"
    assert strokes[-1] == max(strokes), f"max was not the most detailed preset: {strokes}"


def test_pen_width_floors_the_fader() -> None:
    """A preset may not ask for detail the pen cannot draw.

    Measured on paper with a 0.5 mm fineliner: a 0.5 mm line pair merged into one line. So
    tracing at the shipped 0.10 mm grid resolves strokes three deep inside one nib width, and
    the biplane's engine printed as mud. The floor merges that detail in the raster instead,
    before thinning runs, which is both truthful and faster.
    """
    for quality in image_workspace.QUALITY_PRESETS:
        assert image_workspace.quality_cell_mm("trace", quality, 0.5) >= 0.25
        # Dot pitch goes the other way: a lattice finer than two nib widths fills in solid.
        # dither at balanced shipped 0.7 mm with a 0.42 mm dot, and printed as solid bands.
        assert image_workspace.quality_cell_mm("dither", quality, 0.5) >= 1.0
        assert image_workspace.quality_cell_mm("halftone", quality, 0.5) >= 1.0
    # A fine nib must not be penalised by a floor meant for a fat one.
    assert image_workspace.quality_cell_mm("trace", "max", 0.05) == 0.10
    assert image_workspace.quality_cell_mm("dither", "max", 0.05) == 0.40


def _trapezoid_seconds(length_mm: float, feed_mm_min: float, accel_mm_s2: float) -> float:
    """Time for an isolated move that starts and ends at rest -- the textbook case gcode.estimate replays."""
    vmax = feed_mm_min / 60.0
    ramp_mm = vmax * vmax / (2 * accel_mm_s2)
    if 2 * ramp_mm <= length_mm:
        return 2 * vmax / accel_mm_s2 + (length_mm - 2 * ramp_mm) / vmax
    peak = math.sqrt(accel_mm_s2 * length_mm)  # triangle profile: never reaches vmax
    return 2 * peak / accel_mm_s2


def test_plot_estimate_replays_the_actual_gcode() -> None:
    """The estimate must come from simulating print gcode, not draw_mm / draw_rate arithmetic.

    Length/feed division under-reported a 76 min print as 20 min: at real acceleration a
    move is bounded by ramp-up and corner speed, not by F. A single 100 mm draw plus the
    print path's mandatory return-to-home leg are both isolated G0/G1 moves under the same
    xy_acceleration_mm_s2, so each is the classic accelerate/(cruise)/decelerate trapezoid.
    """
    settings = GuiSettings(xy_acceleration_mm_s2=100.0, direct_svg_origin_x_mm=0.0, direct_svg_origin_y_mm=0.0)
    plotter_settings = PlotterSettings(use_z_servo=True)
    svg_bytes = (
        b"<svg xmlns='http://www.w3.org/2000/svg' width='100mm' height='10mm' viewBox='0 0 100 10'>"
        b"<path d='M 0,0 L 100,0' stroke='black' fill='none'/>"
        b"</svg>"
    )

    xy_seconds, pen_seconds = estimate_svg_seconds(settings, plotter_settings, svg_bytes)

    # The draw starts exactly at the machine's home position (origin 0,0, path start 0,0),
    # so the print path's leading travel move is zero-length and drops out; only the draw
    # itself and the unconditional "G0 X0 Y0" return-home leg (at the board's rapid rate)
    # remain to account for.
    draw_feed = min(settings.draw_rate, 8000.0)
    expected_xy_seconds = _trapezoid_seconds(100.0, draw_feed, 100.0) + _trapezoid_seconds(100.0, 8000.0, 100.0)
    assert xy_seconds == pytest.approx(expected_xy_seconds, rel=0.05)
    # The pen-down/pen-up Z round trip this line costs is separate from XY time entirely.
    assert pen_seconds > 0


def test_tab_switch_does_not_change_system_mode_while_printing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Navigation must never mutate machine state.

    Regression: workspace_changed() flipped the system mode on every tab switch, and
    set_system_mode() writes print_enabled=False -- so merely looking at another tab
    silently aborted the sheet mid-print.
    """
    ctx = _new_ctx(monkeypatch)
    changed: list[object] = []
    monkeypatch.setattr(ctx, "set_system_mode", lambda *a, **k: changed.append(a))

    ctx.workspace_changed("create")

    assert changed == []
    assert ctx.active_workspace["value"] == "create"


def test_tab_switch_never_sets_system_mode_even_when_idle(monkeypatch: pytest.MonkeyPatch) -> None:
    """The idle case was the other half of the same bug.

    Guarding only the mid-print case left navigation still rewriting Firebase and
    test-tool policy whenever the operator opened a tab to look at it -- persisted, and
    with notify=False, so nothing said so. The run profile is chosen explicitly now.
    """
    ctx = _new_ctx(monkeypatch)
    changed: list[object] = []
    monkeypatch.setattr(ctx, "set_system_mode", lambda *a, **k: changed.append(a))

    for workspace in ("print", "create", "setup"):
        ctx.workspace_changed(workspace)

    assert changed == [], "navigation must not touch the run profile"
    assert ctx.active_workspace["value"] == "setup"


def test_tuning_preview_draws_filler_cells_not_a_sheet_of_user_cells(monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty queue means the next sheet is all filler, and filler gets a second ring.

    The tuning preview asked for user_count=capacity, idle_count=0, so it drew one ring per
    cell and a user-corner origin dot on every one, while the pen put two rings on the
    paper. Nothing on screen said the content was notional.
    """
    ctx = _new_ctx(monkeypatch)
    monkeypatch.setattr("neje_oracle.blocks.gui.context.read_queue_status", lambda **k: {"pendingUserAfterBaseline": 0})
    with ui.column():
        ctx.preview = ui.html()

    ctx.update_preview()

    assert 'data-ring="inner"' in ctx.preview.content, "an empty queue should preview as filler cells"


def test_tuning_preview_shows_queued_user_cells_when_the_queue_has_work(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _new_ctx(monkeypatch)
    monkeypatch.setattr("neje_oracle.blocks.gui.context.read_queue_status", lambda **k: {"pendingUserAfterBaseline": 2})
    with ui.column():
        ctx.preview = ui.html()

    ctx.update_preview()

    outer = ctx.preview.content.count('data-ring="outer"')
    inner = ctx.preview.content.count('data-ring="inner"')
    # Two claimed user cells carry a single ring each; every remaining cell is filler.
    assert outer - inner == 2, f"expected 2 single-ring user cells, got outer={outer} inner={inner}"


def test_machine_rail_owns_the_controls_that_bring_the_machine_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """Homing, jogging and zeroing are reachable without changing tabs.

    They used to be spread across four: home on CONNECTION/CALIBRATION, set work zero on
    WORK, test print on TESTS, start print on EXHIBITION -- travelled 1 -> 1/2 -> 4 -> 3 -> 5.
    """
    from neje_oracle.blocks.gui.workspaces import motion

    ctx = _new_ctx(monkeypatch)

    with ui.column():
        motion.render_machine_rail(ctx)

    assert {"jog_step", "jog_feed"} <= ctx.fields.keys()
    assert ctx.next_action_button is not None
    assert "message" in ctx.ready_labels
    assert ctx.blockers_label is not None

    rendered = {
        str(text)
        for element in ui.context.slot.parent.descendants()
        for text in (getattr(element, "text", None), element._props.get("label"))
        if text
    }
    for control in ("HOME ALL", "HOME X", "HOME Y", "PEN UP", "PEN DOWN", "SET WORK ZERO"):
        assert any(control in text for text in rendered), f"{control} must be reachable from every tab"


def test_next_action_button_tracks_the_readiness_state_machine(monkeypatch: pytest.MonkeyPatch) -> None:
    """The state machine already existed; it was rendered as text next to no button.

    context.refresh_status() computes both the blockers and the one action that advances
    the job, and the operator then had to go and find the matching control in the tabs.
    """
    from neje_oracle.blocks.gui.workspaces import motion

    ctx = _new_ctx(monkeypatch)
    with ui.column():
        motion.render_machine_rail(ctx)

    class _Readiness:
        work_zero_set = False
        message = ""

    monkeypatch.setattr(ctx.supervisor.runtime_store, "load_plotter_readiness", lambda: _Readiness())
    monkeypatch.setattr("neje_oracle.blocks.gui.context.read_plotter_status", lambda: {"status": "idle"})
    monkeypatch.setattr("neje_oracle.blocks.gui.context.read_queue_status", lambda **k: {"online": True})

    ctx.refresh_status()
    assert ctx.next_action_key == "work_zero"
    # No twin button: the rail already has SET WORK ZERO at the end of the jog flow, so the
    # next-action slot points at it instead of duplicating it.
    assert ctx.next_action_button.visible is False
    assert "SET WORK ZERO" in ctx.next_action_hint.text

    _Readiness.work_zero_set = True
    ctx.refresh_status()
    assert ctx.next_action_key == "start_print"
    assert ctx.next_action_button.visible is True
    assert ctx.next_action_button.text == "START PRINT"


def test_run_profile_switch_sets_the_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """One switch, one difference: OFF drops the Firebase requirement, ON restores it."""
    ctx = _new_ctx(monkeypatch)
    changed: list[object] = []
    monkeypatch.setattr(ctx, "set_system_mode", lambda mode, **k: changed.append(mode))

    ctx.run_profile_changed(False)
    assert changed == [SystemMode.TEST]

    # Switching to the mode already in force is not a state change.
    ctx.settings.system_mode = SystemMode.TEST.value
    ctx.run_profile_changed(False)
    assert changed == [SystemMode.TEST]

    ctx.run_profile_changed(True)
    assert changed == [SystemMode.TEST, SystemMode.EXHIBITION]


def _line_art_png(size: int = 600) -> bytes:
    """Strokes of mixed weight — what the fader has to resolve more of as it rises."""
    image = Image.new("L", (size, size), 255)
    draw = ImageDraw.Draw(image)
    draw.rectangle([80, 100, 520, 380], outline=0, width=6)
    draw.ellipse([160, 150, 440, 330], outline=0, width=2)
    for x in range(100, 500, 14):
        draw.line([x, 400, x + 30, 470], fill=0, width=1)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _dense_line_art_png(size: int = 1024) -> bytes:
    """A busy full-size drawing: outlines, dense hatching, fine detail.

    Sized and populated to reach the segment and skeleton caps at the top presets, which is
    the only way this fixture can prove a preset is selectable.
    """
    image = Image.new("L", (size, size), 255)
    draw = ImageDraw.Draw(image)
    draw.rectangle([60, 80, 960, 700], outline=0, width=8)
    draw.ellipse([180, 160, 840, 620], outline=0, width=3)
    for x in range(80, 950, 9):
        draw.line([x, 90, x + 40, 690], fill=0, width=1)
    for y in range(720, 1000, 7):
        draw.line([70, y, 950, y + 12], fill=0, width=1)
    return _to_png(image)


def _to_png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def test_lift_budget_is_a_persisted_image_setting() -> None:
    from neje_oracle.blocks.gui.workspaces import image as image_workspace
    from nejedraw_common import gui_settings

    assert gui_settings.GUI_DEFAULTS["lift_budget"] == 1024
    assert image_workspace._PERSISTED_IMAGE_KEYS.get("lift_budget") == "lift_budget"
    assert "lift_budget" in gui_settings.GuiSettings.__dataclass_fields__


def test_wave_and_dash_knobs_are_persisted_image_settings() -> None:
    from neje_oracle.blocks.gui.workspaces import image as image_workspace
    from nejedraw_common import gui_settings

    expected = {
        "wave_orientation": ("wave_orientation", "horizontal"),
        "wave_connect": ("wave_connect", False),
        "flow_dash_mm": ("flow_dash_mm", 0.0),
    }
    for state_key, (settings_field, default) in expected.items():
        assert state_key in image_workspace.STATE, state_key
        assert image_workspace._PERSISTED_IMAGE_KEYS.get(state_key) == settings_field
        assert gui_settings.GUI_DEFAULTS[settings_field] == default
        assert settings_field in gui_settings.GuiSettings.__dataclass_fields__


# --- Z tune card ---------------------------------------------------------------


def test_z_tune_card_builds_with_step_jog_and_capture_controls(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = _new_ctx(monkeypatch)

    with ui.column():
        calibration.build_sections(ctx)

    assert "z_step" in ctx.fields
    assert ctx.machine_z_label is not None
    # The five named positions, in microseconds, live on the same screen as the jog/capture
    # controls that set them.
    assert {
        "z_top_mech_us",
        "z_top_soft_us",
        "z_load_us",
        "z_bottom_soft_us",
        "z_bottom_mech_us",
    } <= ctx.fields.keys()
    rendered = {
        str(text)
        for element in ui.context.slot.parent.descendants()
        for text in (getattr(element, "text", None), element._props.get("label"))
        if text
    }
    # Every position row carries the same pair, so the table reads down a column; the Z tune
    # card keeps its own named captures for the jog-and-capture loop.
    assert "GO TO" in rendered and "SET" in rendered
    for control in (
        "Z+",
        "Z−",
        "SET AS BOTTOM SOFT",
        "SET AS TOP SOFT",
        "SET AS PEN LOAD",
        "GO TO LOAD",
    ):
        assert any(control in text for text in rendered), control


def test_the_z_cards_never_show_the_machines_own_millimetres(monkeypatch: pytest.MonkeyPatch) -> None:
    """Two units are real on this axis: the servo's microseconds and a measured millimetre.

    The machine's Z mm are an interpolation across a made-up 25-unit travel, so a row
    reading "-16.7 mm" invites the operator to check it against a rule and find it wrong.
    """
    ctx = _new_ctx(monkeypatch)

    with ui.column():
        calibration.build_sections(ctx)

    labels = [
        str(element._props.get("label"))
        for element in ui.context.slot.parent.descendants()
        if element._props.get("label")
    ]
    assert "Machine Z" not in labels
    assert "Z" not in labels, "the per-row machine-Z column is gone"

    ctx.update_fluidnc_labels({"machine_position": [0.0, 0.0, -25.0]})
    # -25 mm is the bottom of the travel, which is the bottom pulse -- reported as a pulse.
    assert ctx.machine_z_label.text == str(ctx.settings.z_bottom_mech_us)
    # And no real millimetre until this servo has been measured with a rule.
    assert ctx.machine_real_mm_label.text == "-"

    ctx.settings.z_real_span_mm = 6.8
    ctx.settings.z_real_span_us = 300
    ctx.update_fluidnc_labels({"machine_position": [0.0, 0.0, -25.0]})
    assert ctx.machine_real_mm_label.text == "+6.80"


def test_z_tune_card_explains_itself_without_a_z_servo(monkeypatch: pytest.MonkeyPatch) -> None:
    from dataclasses import replace

    ctx = _new_ctx(monkeypatch)
    monkeypatch.setattr(ctx.supervisor, "plotter_settings", replace(ctx.supervisor.plotter_settings, use_z_servo=False))

    with ui.column():
        calibration.build_sections(ctx)

    assert "z_step" not in ctx.fields
    assert ctx.machine_z_label is None
    # The positions card hides itself the same way, for the same reason: there is no
    # servo position to tune when Z is a binary solenoid.
    assert "z_top_soft_us" not in ctx.fields


def test_jog_z_sends_the_selected_step_and_refuses_the_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from nejedraw_common.gui_settings import z_pulse_range
    from nejedraw_common.z_positions import z_for_pulse

    ctx = _new_ctx(monkeypatch)
    with ui.column():
        calibration.build_sections(ctx)

    notices: list[str] = []
    monkeypatch.setattr("neje_oracle.blocks.gui.context.ui.notify", lambda msg, **kw: notices.append(str(msg)))
    sent: list[tuple[str, float, float]] = []

    async def fake_action(label, action, **kwargs):
        action()

    monkeypatch.setattr(ctx, "fluidnc_action", fake_action)
    monkeypatch.setattr(ctx.supervisor, "jog_fluidnc", lambda axis, dist, feed: sent.append((axis, dist, feed)))

    # Unknown Z refuses without sending (check_fluidnc is stubbed to learn nothing).
    async def fake_check(**kwargs):
        return None

    monkeypatch.setattr(ctx, "check_fluidnc", fake_check)
    asyncio.run(ctx.jog_z_down())
    assert sent == [] and any("unknown" in n.lower() for n in notices)

    # Known Z jogs by the selected step, downward. The step is in SERVO MICROSECONDS now,
    # like the positions it tunes -- 10 us is one rung of the tuner's own ladder, and on the
    # shipped 2100-2400 range it works out to 0.83 of the machine's (made-up) millimetres.
    ctx._machine_z = -10.0
    ctx.fields["z_step"].value = 10
    asyncio.run(ctx.jog_z_down())
    pulses = z_pulse_range(ctx.settings)
    expected_mm = abs(z_for_pulse(0, pulses) - z_for_pulse(10, pulses))
    axis, distance, feed = sent[0]
    assert axis == "Z" and feed == ctx.settings.z_feed_mm_min
    assert distance == pytest.approx(-expected_mm, abs=0.001), (distance, expected_mm)

    # A jog that would pass the -25 floor (the servo's travel) is refused, and the
    # ceiling holds at 0.
    ctx._machine_z = -24.5
    asyncio.run(ctx.jog_z_down())
    ctx._machine_z = -0.5
    asyncio.run(ctx.jog_z_up())
    assert len(sent) == 1
    assert sum("refused" in n for n in notices) == 2


def test_capture_z_us_lands_in_the_pulse_field_converted_and_survives_the_pull(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    from nejedraw_common.gui_settings import z_pulse_range
    from nejedraw_common.z_positions import pulse_for_z

    ctx = _new_ctx(monkeypatch)
    with ui.column():
        # The whole page, like the round-trip test: persist_and_refresh pulls controls
        # from several tabs at once, and the widget's own on_change fires the real thing.
        for build in (
            connection.build,
            calibration.build_sections,
            tests_workspace.build,
            work.build_diagnostics,
            image_workspace.build_sections,
        ):
            build(ctx)

    monkeypatch.setattr("neje_oracle.blocks.gui.context.ui.notify", lambda *a, **kw: None)
    # -24.5, not the shipped default's -25: it must land strictly between the shipped pen
    # load (Z-24) and bottom mechanical (Z-25) or ZPositions.problems() refuses it, and the
    # point of this test is the conversion, not the refusal path (covered separately).
    ctx._machine_z = -24.5

    asyncio.run(ctx.capture_z_us("z_bottom_soft_us"))

    expected_pulse = pulse_for_z(-24.5, z_pulse_range(ctx.settings))
    assert ctx.fields["z_bottom_soft_us"].value == expected_pulse
    assert ctx.settings.z_bottom_soft_us == expected_pulse
    # z_down_mm is derived from the pulse just captured (sync_z_from_pulses, run inside
    # save_gui_settings), not written directly -- the whole point of moving to pulses.
    assert ctx.settings.z_down_mm == -24.5


def test_an_out_of_order_pulse_set_is_refused_and_the_old_value_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    """Setting bottom soft below bottom mechanical must not commit -- it would stall the
    servo against its own stop, which is the exact failure this feature exists to prevent."""
    notices: list[str] = []
    ctx = _new_ctx(monkeypatch)
    with ui.column():
        # The whole page: commit_z_position persists through persist_and_refresh, which
        # (like the round-trip test) pulls controls from several tabs at once.
        for build in (
            connection.build,
            calibration.build_sections,
            tests_workspace.build,
            work.build_diagnostics,
            image_workspace.build_sections,
        ):
            build(ctx)
    monkeypatch.setattr("neje_oracle.blocks.gui.context.ui.notify", lambda msg, **kw: notices.append(str(msg)))

    old_value = ctx.settings.z_bottom_soft_us
    bad_value = ctx.settings.z_bottom_mech_us + 50
    # Z fields commit on blur/Enter, not per keystroke: typing alone must not commit.
    ctx.fields["z_bottom_soft_us"].value = bad_value
    assert notices == []
    ctx.commit_z_position("z_bottom_soft_us")

    assert any("mechanical" in n for n in notices)
    # Refused, not clamped: the widget is put back to the last value that DID commit,
    # and settings never saw the bad number at all.
    assert ctx.fields["z_bottom_soft_us"].value == old_value
    assert ctx.settings.z_bottom_soft_us == old_value


def test_grid_section_renders_all_modes_from_the_shared_picture(monkeypatch: pytest.MonkeyPatch) -> None:
    from neje_oracle.blocks.gui import ui as oracle
    from neje_oracle.blocks.gui.workspaces import grid as grid_workspace

    buffer = io.BytesIO()
    image = Image.new("L", (80, 40), 255)
    ImageDraw.Draw(image).ellipse((20, 5, 60, 35), fill=0)
    image.save(buffer, format="PNG")
    ctx = _new_ctx(monkeypatch)
    grid_workspace.set_all_modes(ctx.settings)
    ctx.settings.grid_quality = "draft"
    ctx.settings.grid_width_mm = 120.0  # the GRID pane's own size, not SETUP's Field W/H
    handles: list[oracle.RenderCard] = []
    real_render_card = oracle.render_card
    monkeypatch.setattr(oracle, "render_card", lambda *a, **k: handles.append(real_render_card(*a, **k)) or handles[-1])
    tiles: list[tuple[str, str]] = []
    real_tile = oracle.picture_tile
    monkeypatch.setattr(
        oracle,
        "picture_tile",
        lambda caption, svg, *a, **k: tiles.append((caption, svg)) or real_tile(caption, svg, *a, **k),
    )

    previous = dict(image_workspace.STATE)
    try:
        image_workspace.STATE.update({"name": "swatch.png", "bytes": buffer.getvalue()})
        with ui.column():
            lazy = grid_workspace.build_section(ctx)
        # Tiles stay empty until the pane is opened: computing them at page build froze the GUI.
        assert tiles and not any(svg for _, svg in tiles)
        tiles.clear()
        handles.clear()
        with ui.column():
            section = grid_workspace.build_section(ctx, eager=True)
        assert lazy.on_show is not None
        section.refresh()
        assert "<svg" in handles[0].svg
        assert 'width="120mm"' in handles[0].svg
        assert ctx.drawing_mm is not None and max(ctx.drawing_mm) <= 120.0  # the rail map's footprint
        # The editor shows every cell of the grid, and each chosen cell carries its real render.
        cells = ctx.settings.grid_size**2
        assert cells >= len(MODES) > (ctx.settings.grid_size - 1) ** 2
        assert len(tiles) == cells
        assert [caption for caption, _ in tiles[: len(MODES)]] == list(MODES)
        assert all("<svg" in svg for _, svg in tiles[: len(MODES)])
        assert [caption for caption, _ in tiles[len(MODES) :]] == ["empty"] * (cells - len(MODES))
        assert handles[0].name == f"swatch_grid{ctx.settings.grid_size}x{ctx.settings.grid_size}"
        assert grid_workspace.active_modes(ctx.settings)[: len(MODES)] == list(MODES)
    finally:
        image_workspace.STATE.clear()
        image_workspace.STATE.update(previous)


def test_grid_cell_modes_keep_their_position_across_size_changes() -> None:
    from neje_oracle.blocks.gui.workspaces import grid as grid_workspace

    settings = GuiSettings()
    grid_workspace.set_all_modes(settings)
    n = settings.grid_size
    names = list(MODES)
    settings.grid_size = 2
    assert grid_workspace.active_modes(settings) == [names[0], names[1], names[n], names[n + 1]]


_FRAME_SVG = (
    b"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100' width='100mm' height='100mm'>"
    b"<path d='M10,10 L60,10 L60,60 Z' stroke='black' fill='none'/></svg>"
)


def _fake_laps(monkeypatch: pytest.MonkeyPatch, ctx: GuiContext, on_lap: Any) -> list[int]:
    import asyncio  # noqa: F401, PLC0415

    from nejedraw_common.models import ComponentState, ComponentStatus  # noqa: PLC0415

    laps: list[int] = []
    homes: list[int] = []
    ctx.frame_homes = homes  # type: ignore[attr-defined]

    def lap(path: Any, *_a: Any, preflight: bool = True, should_stop: Any = None, **_k: Any) -> ComponentState:
        if path.name == "frame_home.gcode":
            homes.append(1)
            return ComponentState(component="print", status=ComponentStatus.STOPPED, message="home")
        assert preflight == (not laps), "only the first lap runs the print preflight"
        assert should_stop is not None and not should_stop(), "a lap must be stoppable mid-way"
        assert ("G0 X0 Y0" in path.read_text()) != ctx.frame_loop, "a looping lap must not go home"
        laps.append(1)
        on_lap(len(laps))
        return ComponentState(component="print", status=ComponentStatus.STOPPED, message="lap")

    async def direct(func: Any, *args: Any, **kwargs: Any) -> Any:
        return func(*args, **kwargs)

    monkeypatch.setattr(ctx.supervisor, "print_gcode_file", lap)
    monkeypatch.setattr(ctx, "_blocking", direct)
    monkeypatch.setattr(ctx, "refresh_status", lambda: None)
    monkeypatch.setattr("neje_oracle.blocks.gui.context.ui.notify", lambda *a, **kw: None)
    return laps


def test_a_looping_frame_circles_until_stop_is_pressed(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio  # noqa: PLC0415

    ctx = _new_ctx(monkeypatch)
    ctx.frame_loop = True

    def stop_on_third(n: int) -> None:
        if n == 3:
            ctx._frame_stop = True  # what stop_print sets

    laps = _fake_laps(monkeypatch, ctx, stop_on_third)
    assert asyncio.run(ctx._trace_frame(_FRAME_SVG)) is True
    assert len(laps) == 3
    assert ctx.frame_homes == [1], "home once, after the last lap"  # type: ignore[attr-defined]
    assert ctx._frame_task is None


def test_without_loop_the_frame_flies_once(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio  # noqa: PLC0415

    ctx = _new_ctx(monkeypatch)
    laps = _fake_laps(monkeypatch, ctx, lambda n: None)
    asyncio.run(ctx._trace_frame(_FRAME_SVG))
    assert len(laps) == 1
    assert ctx.frame_homes == []  # type: ignore[attr-defined]  # the single trace homes by itself


def test_stop_mid_single_trace_still_comes_home(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio  # noqa: PLC0415

    ctx = _new_ctx(monkeypatch)

    def press_stop(n: int) -> None:
        ctx._frame_stop = True  # STOP TRACE pressed during the only lap

    laps = _fake_laps(monkeypatch, ctx, press_stop)
    asyncio.run(ctx._trace_frame(_FRAME_SVG))
    assert len(laps) == 1
    assert ctx.frame_homes == [1]  # type: ignore[attr-defined]


def test_image_size_fields_keep_the_pictures_proportions(monkeypatch: pytest.MonkeyPatch) -> None:
    """W x H used to be a box the picture silently fit inside: 200 x 200 drew 133 x 200 for a
    portrait photo and the operator could not see why. Now the fields read the real size."""
    buffer = io.BytesIO()
    Image.new("RGB", (40, 60), color=(120, 120, 120)).save(buffer, format="PNG")  # 2:3 portrait
    ctx = _new_ctx(monkeypatch)
    ctx.settings.image_mode = "halftone"
    ctx.settings.image_width_mm = 40.0
    ctx.settings.image_height_mm = 40.0
    ctx.settings.image_cell_mm = 5.0

    previous = dict(image_workspace.STATE)
    try:
        image_workspace.STATE.update({"name": "portrait.png", "bytes": buffer.getvalue()})
        with ui.column():
            image_workspace.build_sections(ctx)
        # 40 x 40 box, 2:3 picture: the fields open at what is drawn
        assert ctx.fields["image_width_mm"].value == pytest.approx(26.7)
        assert ctx.fields["image_height_mm"].value == pytest.approx(40.0)
        ctx.fields["image_width_mm"].set_value(20.0)
        assert ctx.fields["image_height_mm"].value == pytest.approx(30.0)
        ctx.fields["image_height_mm"].set_value(60.0)
        assert ctx.fields["image_width_mm"].value == pytest.approx(40.0)
        assert (ctx.settings.image_width_mm, ctx.settings.image_height_mm) == pytest.approx((40.0, 60.0))
        # the size line follows the fields: a swallowed refresh once left it on the old size
        assert ctx.live_labels["image_size"].text.startswith("Drawing: 40 x 60 mm")
    finally:
        image_workspace.STATE.clear()
        image_workspace.STATE.update(previous)


# The size change also schedules the real refresh; asyncio.run ends before it runs, which is fine here.
@pytest.mark.filterwarnings("ignore:coroutine .*_refresh_preview. was never awaited:RuntimeWarning")
def test_print_right_after_a_size_change_prints_the_new_size(monkeypatch: pytest.MonkeyPatch) -> None:
    """In the running app a size change only starts the render after the picture's aspect is
    measured off the loop. PRINT pressed in that gap sent the previous drawing: the fields
    said 60 mm wide and the plotter drew 150."""
    buffer = io.BytesIO()
    Image.new("RGB", (60, 40), color=(90, 90, 90)).save(buffer, format="PNG")  # 3:2 landscape
    ctx = _new_ctx(monkeypatch)
    ctx.settings.image_mode = "halftone"
    ctx.settings.image_width_mm = 150.0
    ctx.settings.image_height_mm = 100.0
    ctx.settings.image_cell_mm = 5.0
    sent: list[bytes] = []

    async def capture(svg_bytes: bytes, name: str) -> bool:
        sent.append(svg_bytes)
        return True

    ctx.print_svg_payload = capture  # type: ignore[method-assign]
    previous = dict(image_workspace.STATE)
    try:
        image_workspace.STATE.update({"name": "landscape.png", "bytes": buffer.getvalue()})
        with ui.column():
            sections = image_workspace.build_sections(ctx)
        assert 'width="150mm"' in image_workspace.STATE["svg"]

        async def type_then_print() -> None:
            ctx.fields["image_width_mm"].set_value(60.0)
            await sections["image"].print()

        asyncio.run(type_then_print())
        assert len(sent) == 1
        assert b'width="60mm" height="40mm"' in sent[0], sent[0][:160]
    finally:
        image_workspace.STATE.clear()
        image_workspace.STATE.update(previous)


def test_spiral_cell_mm_sets_loop_spacing() -> None:
    """At MAX the preset pitch was floored at 1.0 mm, so Cell mm and Detail changed nothing."""
    assert image_workspace._mode_params("spiral", 1.0, "max", cell_mm=1.6)["pitch_mm"] == 1.6
    assert image_workspace._mode_params("spiral", 1.0, "max", cell_mm=0.8)["pitch_mm"] == 0.8
    assert image_workspace._mode_params("spiral", 1.0, "max")["pitch_mm"] == 1.0
    assert image_workspace.quality_cell_mm("spiral", "max") == 1.0


def test_last_upload_survives_a_restart(tmp_path, monkeypatch) -> None:
    """The picture lived only in memory, so every GUI restart left the preview blank."""
    monkeypatch.setattr(image_workspace, "LAST_IMAGE_DIR", tmp_path / "last_image")
    image_workspace._save_last_image("first.png", b"one")
    image_workspace._save_last_image("portrait.jpg", b"two")
    monkeypatch.setitem(image_workspace.STATE, "bytes", b"")
    monkeypatch.setitem(image_workspace.STATE, "name", "")
    image_workspace._restore_last_image()
    assert image_workspace.STATE["bytes"] == b"two"
    assert image_workspace.STATE["name"] == "portrait.jpg"


def test_a_stale_tab_does_not_overwrite_another_tabs_change(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tab B open since the morning saved its old Z pulses over the ones tab A had just tuned."""
    tab_a, tab_b = _new_ctx(monkeypatch), GuiContext()
    for ctx in (tab_a, tab_b):
        with ui.column():
            connection.build(ctx)
            calibration.build_sections(ctx)
            tests_workspace.build(ctx)
            work.build_diagnostics(ctx)
    assert tab_a.settings is tab_b.settings

    tab_a.fields["draw_rate"].value = 2345.0
    tab_a.pull_settings_from_fields()
    tab_b.fields["travel_rate"].value = 4321.0  # B edits something else; its draw_rate widget is stale
    tab_b.pull_settings_from_fields()

    assert (tab_b.settings.draw_rate, tab_b.settings.travel_rate) == (2345.0, 4321.0)


def test_a_failed_print_with_a_resume_point_offers_resume(monkeypatch: pytest.MonkeyPatch) -> None:
    """Recovering from a dropped link meant CHANGE PEN -> park -> DONE, or a script."""
    import asyncio  # noqa: PLC0415

    from nejedraw_common.models import ComponentState, ComponentStatus  # noqa: PLC0415

    ctx = _new_ctx(monkeypatch)
    failed = ComponentState(component="print", status=ComponentStatus.ERROR, message="Timed out waiting for ok")

    async def blocking(func, *args, **kwargs):  # type: ignore[no-untyped-def]
        return func(*args, **kwargs)

    offered: list = []
    monkeypatch.setattr(ctx, "_blocking", blocking)
    monkeypatch.setattr(ctx.supervisor, "paused_print", lambda: {"sent": 2186, "done": 2186})
    monkeypatch.setattr(ctx, "_failed_print_dialog", lambda reason, paused: offered.append((reason, paused["done"])))
    monkeypatch.setattr(ctx, "notify_refusal", lambda *a, **k: offered.append("plain refusal"))
    monkeypatch.setattr(ctx, "refresh_status", lambda: None)
    monkeypatch.setattr(ctx, "refresh_logs", lambda: None)

    with ui.column():
        assert asyncio.run(ctx._run_print(lambda: failed)) is False

    assert offered == [("Timed out waiting for ok", 2186)]


def test_estimates_follow_the_acceleration_the_board_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    """The board read 135 after a reboot while the GUI kept estimating with 150."""
    ctx = _new_ctx(monkeypatch)
    ctx.settings.xy_acceleration_mm_s2 = 150.0
    monkeypatch.setattr(ctx, "_save_settings", lambda: None)

    ctx._adopt_board_acceleration({"x_accel": 135.0, "y_accel": 140.0, "x_travel": 255.0, "y_travel": 440.0})
    assert ctx.settings.xy_acceleration_mm_s2 == 135.0

    ctx._adopt_board_acceleration({"x_travel": 255.0})  # unreadable acceleration: keep what we have
    assert ctx.settings.xy_acceleration_mm_s2 == 135.0


def test_print_history_names_each_job_and_finds_its_drawing(tmp_path: Path) -> None:
    """A failed print's reason sat in plotter.sqlite3, readable only with sqlite3."""
    from neje_oracle.blocks.gui.workspaces.history import print_history  # noqa: PLC0415
    from nejedraw_common.models import PlotStatus  # noqa: PLC0415
    from nejedraw_common.store import PlotterStore  # noqa: PLC0415

    (tmp_path / "uploaded_svg").mkdir()
    (tmp_path / "uploaded_svg" / "testsvg_20261209_161359_041235_rings.svg").write_text("<svg/>", encoding="utf-8")
    store = PlotterStore(tmp_path / "plotter.sqlite3")
    store.record_job_status("testsvg_20261209_161359", PlotStatus.FAILED, "testsvg_20261209_161359", "Timed out")
    store.record_job_status(
        "testsvg_20261209_161359__from2186", PlotStatus.PRINTED, "testsvg_20261209_161359__from2186"
    )
    store.record_job_status("testsvg_20260101_000000", PlotStatus.PRINTED, "testsvg_20260101_000000")
    store.record_job_status("frame_trace", PlotStatus.PRINTED, "frame_trace")

    rows = print_history(tmp_path / "plotter.sqlite3", tmp_path)

    assert [row.name for row in rows] == [
        "testsvg_20260101_000000",
        "041235_rings (resumed from line 2186)",
        "041235_rings",
    ]
    assert rows[2].error == "Timed out" and rows[2].svg is not None
    assert rows[0].svg is None  # pruned from the spool: no REPRINT


def test_a_refused_second_print_leaves_the_running_print_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit 2026-12-10 F-002: PRINT pressed during a print cleared the flag CHANGE PEN reads."""
    import asyncio  # noqa: PLC0415

    from nejedraw_common.models import ComponentState, ComponentStatus  # noqa: PLC0415

    ctx = _new_ctx(monkeypatch)
    refused = ComponentState(component="print", status=ComponentStatus.WARNING, message="A print is already running")

    async def blocking(func, *args, **kwargs):  # type: ignore[no-untyped-def]
        return func(*args, **kwargs)

    opened: list[str] = []

    async def pen_change_dialog() -> None:
        opened.append("pen change")

    monkeypatch.setattr(ctx, "_blocking", blocking)
    monkeypatch.setattr(ctx, "_pen_change_dialog", pen_change_dialog)
    monkeypatch.setattr(ctx.supervisor, "paused_print", lambda: {"sent": 90})
    monkeypatch.setattr(ctx, "notify_refusal", lambda *a, **k: None)
    monkeypatch.setattr(ctx, "refresh_status", lambda: None)
    monkeypatch.setattr(ctx, "refresh_logs", lambda: None)

    ctx._print_running = True  # the first print is still streaming
    ctx._pen_change_after_stop = True  # and CHANGE PEN is waiting for it to stop
    with ui.column():
        assert asyncio.run(ctx._run_print(lambda: refused)) is False

    assert ctx._print_running is True
    assert ctx._pen_change_after_stop is True and opened == []  # the refused press must not open the dialog early

    ctx._print_running = False  # a print of its own still clears the flag when it ends
    with ui.column():
        asyncio.run(ctx._run_print(lambda: refused))
    assert ctx._print_running is False


def test_the_print_banner_names_the_stop_and_the_way_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit 2026-12-10 F-004/F-018: a stopped print showed nothing but the chip."""
    ctx = _new_ctx(monkeypatch)
    with ui.column():
        ctx.print_banner = ui.row()
        ctx.print_banner_label = ui.label("")
        ctx.print_banner_resume = ui.label("")
        ctx.print_banner_cancel = ui.label("")
    paused = {"sent": 540, "done": 560, "total": 1196, "whole": 1196, "label": "TEXT"}
    monkeypatch.setattr(ctx.supervisor, "paused_print", lambda: paused)

    ctx._refresh_print_banner(printing=False)  # stopped with a resume point
    assert ctx.print_banner.visible and ctx.print_banner_cancel.visible
    assert ctx.print_banner_label.text == "Print paused at line 560 of 1196: TEXT"
    assert ctx.print_banner_resume.text == "RESUME FROM LINE 560"

    ctx._controller_state = "Hold:0"
    ctx._refresh_print_banner(printing=True)  # emergency stop mid-print: the stream waits for cycle start
    assert ctx.print_banner.visible and not ctx.print_banner_cancel.visible
    assert ctx.print_banner_resume.text == "RESUME" and "EMERGENCY STOP" in ctx.print_banner_label.text

    ctx._controller_state = "Run"
    ctx._refresh_print_banner(printing=True)  # an ordinary print: no banner
    assert not ctx.print_banner.visible


def test_controls_are_disabled_while_a_print_streams(monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit 2026-12-10 F-017: jog and PRINT stayed enabled during a print and were refused by toast."""
    ctx = _new_ctx(monkeypatch)
    with ui.column():
        jog = ctx.lock_while_printing(ui.button("X+"))
        print_button = ctx.lock_while_printing(ui.button("PRINT"), during_trace=False)
    monkeypatch.setattr("neje_oracle.blocks.gui.context.read_plotter_status", lambda: {"status": "printing"})
    ctx.refresh_status()
    assert not jog.enabled and not print_button.enabled

    ctx._frame_task = object()  # a frame trace: the strip stays live, the same button stops it
    ctx.refresh_status()
    assert not jog.enabled and print_button.enabled

    ctx._frame_task = None
    monkeypatch.setattr("neje_oracle.blocks.gui.context.read_plotter_status", lambda: {"status": "idle"})
    ctx.refresh_status()
    assert jog.enabled and print_button.enabled


def test_write_to_board_offers_only_what_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit 2026-12-10 F-019: the confirm read 'Set {} on the controller' and still offered the write."""
    ctx = _new_ctx(monkeypatch)
    asked: list[str] = []
    monkeypatch.setattr(ctx, "confirm_action", lambda title, message, action, **_: asked.append(message))
    with ui.column():
        ctx.controller_fields = {"x_accel": ui.number(value=150), "y_accel": ui.number(value=150)}

        ctx.write_controller_settings()  # nothing read from the board yet
        assert asked == []

        ctx._board_values = {"x_accel": 150.0, "y_accel": 150.0}
        ctx.write_controller_settings()  # the fields match the board
        assert asked == []

        ctx.controller_fields["x_accel"].value = 200
        ctx.write_controller_settings()
    assert len(asked) == 1 and "x accel 150 \u2192 200" in asked[0] and "y accel" not in asked[0]


def test_number_fields_read_a_comma_as_a_decimal_point() -> None:
    """Audit 2026-12-10 F-025: fields showed '0,3' on a comma locale beside readouts printed with dots."""
    from types import SimpleNamespace

    from neje_oracle.blocks.gui import ui as oracle

    with ui.column():
        field = oracle.number_field("Pen width mm", value=0.3, min=0.05, max=3, step=0.05)
    assert field._props["type"] == "text"  # the browser no longer draws it in the OS number format
    read = lambda text: field._event_args_to_value(SimpleNamespace(args=text))  # noqa: E731
    assert read("0,45") == read("0.45") == 0.45
    assert read("") is None
    assert read("abc") == 0.3  # not a number: the last value stays
    field._step_by(1)
    assert field.value == 0.35
    field.value = 9
    field.sanitize()
    assert field.value == 3  # min/max still clamp


def test_the_chip_says_connecting_until_the_board_has_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    """Audit 2026-12-10 F-027: on a cold start the chip read IDLE before anything had been asked."""
    monkeypatch.setattr("neje_oracle.blocks.gui.context.load_gui_settings", lambda *a, **k: GuiSettings())
    monkeypatch.setattr("neje_oracle.blocks.gui.context.read_plotter_status", lambda: {"status": "idle"})
    ctx = GuiContext(oracle=False)
    with ui.column():
        ctx.live_labels["fluidnc"] = ui.label("")
    ctx.refresh_status()
    assert "CONNECTING" in ctx.live_labels["fluidnc"].text

    ctx._probed = True
    ctx.update_fluidnc_labels({"controller_state": "Idle"})
    ctx.refresh_status()
    assert "IDLE" in ctx.live_labels["fluidnc"].text


def test_text_card_remembers_the_notice_wraps_it_and_refuses_letters_the_font_lacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lab notice: typed once, kept over a reload, wrapped to the paper, and never printed with
    ezdxf's empty boxes where the font has no letter."""
    ctx = _new_ctx(monkeypatch)
    ctx.settings.text_content = "Atenção: não desligar a impressora durante a noite, por favor."
    ctx.settings.text_font = "zzBVFNTL"  # ASCII only
    ctx.settings.text_max_width_mm = 120.0

    with ui.column() as root:
        section = generative.build_text(ctx)
    assert section is not None
    section.refresh()
    assert not section.ready(), "BVFNTL has no c-cedilla: nothing to print, not boxes"

    font = next(e for e in root.descendants() if isinstance(e, ui.select) and e.props.get("label") == "Font")
    font.value = "zzsimplex"
    assert ctx.settings.text_font == "zzsimplex"
    assert section.ready()
    assert ctx.drawing_mm is not None and ctx.drawing_mm[0] <= 120.0, "one typed line, wrapped inside the max width"

    textarea = next(e for e in root.descendants() if isinstance(e, ui.textarea))
    textarea.value = "Novo aviso"
    assert ctx.settings.text_content == "Novo aviso"


def test_pen_up_buttons_move_the_lift_of_the_drawing_being_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Finding the lowest lift that clears the paper used to cost a whole drawing per try."""
    ctx = _new_ctx(monkeypatch)
    with ui.column():
        for build in (
            connection.build,
            calibration.build_sections,
            tests_workspace.build,
            work.build_diagnostics,
            image_workspace.build_sections,
        ):
            build(ctx)
    buttons = ctx._drawing_only
    assert len(buttons) == 2

    ctx.apply_print_locks()
    assert not any(button.enabled for button in buttons), "no drawing streaming: nothing for them to act on"

    ctx.supervisor.pen_up_mm = ctx.settings.z_up_mm  # what _stream_gcode sets while a drawing streams
    ctx.apply_print_locks()
    assert all(button.enabled for button in buttons)

    top, lift = int(ctx.settings.z_top_soft_us), ctx.settings.z_up_mm
    ctx.fields["z_step"].value = 10
    ctx.nudge_pen_up(-1)
    assert ctx.settings.z_top_soft_us == top + 10, "pulses rise as the pen goes down"
    assert ctx.supervisor.pen_up_mm == ctx.settings.z_up_mm < lift, "the stream reads the new height at its next lift"
    assert ctx.fields["z_top_soft_us"].value == top + 10

    ctx.nudge_pen_up(1)
    assert ctx.settings.z_top_soft_us == top and ctx.supervisor.pen_up_mm == lift

    # Down to the pen-load height is where a lift stops being one: refused, nothing moves.
    ctx.fields["z_step"].value = 50
    while int(ctx.settings.z_top_soft_us) + 50 < int(ctx.settings.z_load_us):
        ctx.nudge_pen_up(-1)
    lowest, lowest_lift = int(ctx.settings.z_top_soft_us), ctx.supervisor.pen_up_mm
    ctx.nudge_pen_up(-1)
    assert ctx.settings.z_top_soft_us == lowest and ctx.supervisor.pen_up_mm == lowest_lift
    assert ctx.fields["z_top_soft_us"].value == lowest, "the field goes back to the height in force"


def test_fields_that_redraw_as_they_are_typed_wait_for_the_typing_to_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-10: each key of "210" re-rendered the grid, the browser stalled past the socket's
    ping timeout and the page reloaded before the width was finished."""
    from neje_oracle.blocks.gui.workspaces import grid as grid_workspace  # noqa: PLC0415

    ctx = _new_ctx(monkeypatch)
    with ui.column():
        for build in (calibration.build_sections, image_workspace.build_sections, grid_workspace.build_section):
            build(ctx)

    for key in ("grid_width_mm", "grid_time_budget_min", "image_width_mm", "image_height_mm"):
        assert ctx.fields[key].props.get("debounce") == "600", key
    # A field committed on blur reads its value when Enter is pressed: a pause there would hand
    # the Enter the value from before the typing.
    assert "debounce" not in ctx.fields["z_top_soft_us"].props


def test_grid_width_is_saved_when_it_changes_and_its_default_fits_a4(monkeypatch: pytest.MonkeyPatch) -> None:
    """2026-12-13 handoff: GRID's width lived only in memory until some other control saved,
    and its 240 mm default did not fit A4 at the operator's work zero (X105, top centre)."""
    import json  # noqa: PLC0415

    from neje_oracle.blocks.gui.support import default_gui_settings_path  # noqa: PLC0415
    from neje_oracle.blocks.gui.workspaces import grid as grid_workspace  # noqa: PLC0415

    assert GuiSettings().grid_width_mm <= 210.0
    ctx = _new_ctx(monkeypatch)
    with ui.column():
        grid_workspace.build_section(ctx)

    ctx.fields["grid_width_mm"].value = 150.0
    saved = json.loads(default_gui_settings_path().read_text(encoding="utf-8"))
    assert ctx.settings.grid_width_mm == 150.0
    assert saved["grid_width_mm"] == 150.0


def test_qr_section_renders_the_settings_text_and_rerenders_on_change(monkeypatch: pytest.MonkeyPatch) -> None:
    from neje_oracle.blocks.gui import ui as oracle
    from neje_oracle.blocks.gui.workspaces import qr as qr_workspace

    ctx = _new_ctx(monkeypatch)
    handles: list[oracle.RenderCard] = []
    real_render_card = oracle.render_card
    monkeypatch.setattr(oracle, "render_card", lambda *a, **k: handles.append(real_render_card(*a, **k)) or handles[-1])
    with ui.column():
        section = qr_workspace.build_section(ctx)
    assert section.print_label == "PRINT QR"
    first = handles[0].svg
    assert "<svg" in first and handles[0].name == "qr_fill"

    ctx.settings.qr_text = "hello"
    section.refresh()
    assert "<svg" in handles[0].svg and handles[0].svg != first

    ctx.settings.qr_text = ""
    section.refresh()
    assert handles[0].svg == ""


def test_qr_double_exposure_draws_the_shared_picture_through_the_code(monkeypatch: pytest.MonkeyPatch) -> None:
    from neje_oracle.blocks.gui import ui as oracle
    from neje_oracle.blocks.gui.workspaces import qr as qr_workspace

    buffer = io.BytesIO()
    picture = Image.new("L", (120, 80), 230)
    ImageDraw.Draw(picture).ellipse((30, 10, 90, 70), fill=40)
    picture.save(buffer, format="PNG")
    ctx = _new_ctx(monkeypatch)
    ctx.settings.qr_size_mm = 60.0
    ctx.settings.qr_exposure = True
    handles: list[oracle.RenderCard] = []
    real_render_card = oracle.render_card
    monkeypatch.setattr(oracle, "render_card", lambda *a, **k: handles.append(real_render_card(*a, **k)) or handles[-1])
    previous = dict(image_workspace.STATE)
    try:
        image_workspace.STATE.update({"name": "", "bytes": b""})
        with ui.column():
            section = qr_workspace.build_section(ctx)
        assert handles[0].svg == ""  # no picture yet: refused, not a plain code

        image_workspace.STATE.update({"name": "face.png", "bytes": buffer.getvalue()})
        section.refresh()
        assert "<svg" in handles[0].svg and handles[0].name == "qr_exposure"
    finally:
        image_workspace.STATE.clear()
        image_workspace.STATE.update(previous)
