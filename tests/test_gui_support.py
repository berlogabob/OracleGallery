from __future__ import annotations

import asyncio
import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from nicegui.elements.upload_files import SmallFileUpload

from neje_oracle.blocks.gui.preview import PREVIEW_PX_PER_MM, build_preview_svg, build_realtime_preview_svg
from neje_oracle.blocks.gui.settings_io import (
    load_gui_settings,
    save_gui_settings,
)
from neje_oracle.blocks.gui.support import (
    _field_or_default,
    draw_chip_text,
    plain_modal_state,
    read_plotter_status,
    read_upload_content_bytes,
    read_upload_event_payload,
)
from nejedraw_common.config import PlotterSettings
from nejedraw_common.gui_settings import GUI_DEFAULTS, GuiSettings, sync_z_from_pulses
from nejedraw_common.models import RuntimeStatus, SystemMode
from nejedraw_common.symbols import load_symbol_scales, save_symbol_scales
from oracle.firebase.queue_status import read_queue_status
from oracle.plotter.dry_run import generate_dry_run_sheet
from plotter_core.gcode.direct_svg import create_direct_svg_print_job_from_gui
from plotter_core.gcode.layout import layout_capacity

SIMPLE_SYMBOL = (
    "<svg width='800' height='800' xmlns='http://www.w3.org/2000/svg'>"
    "<g fill='none' stroke='black'>"
    "<polyline points='100,100 700,100 700,700 100,700'/>"
    "</g>"
    "</svg>"
)


def _symbol_root(tmp_path: Path) -> Path:
    root = tmp_path / "symbols"
    root.mkdir()
    for index in range(2):
        (root / f"symbol_{index}.svg").write_text(SIMPLE_SYMBOL, encoding="utf-8")
    return root


def test_field_or_default_uses_gui_defaults_for_cleared_fields() -> None:
    expected_defaults = {
        "cell_diameter_mm": 80.0,
        "sheet_width_mm": 250.0,
        "sheet_height_mm": 440.0,
        "randomness": 35.0,
    }

    for key, expected in expected_defaults.items():
        assert _field_or_default({key: SimpleNamespace(value=None)}, key) == GUI_DEFAULTS[key] == expected
    assert GuiSettings().dry_run is False


def test_field_or_default_keeps_a_typed_zero() -> None:
    """Origin 0/0 is the paper corner, not 'cleared': it must not snap back to 25."""
    assert _field_or_default({"direct_svg_origin_x_mm": SimpleNamespace(value=0)}, "direct_svg_origin_x_mm") == 0.0
    assert _field_or_default({"direct_svg_origin_x_mm": SimpleNamespace(value="")}, "direct_svg_origin_x_mm") == 25.0


def test_gui_settings_load_save_handles_missing_file(tmp_path: Path) -> None:
    settings_path = tmp_path / "runtime" / "gui_settings.json"
    settings = load_gui_settings(settings_path)
    assert settings.sheet_width_mm == GUI_DEFAULTS["sheet_width_mm"]
    assert settings.system_mode == GUI_DEFAULTS["system_mode"]
    assert settings.gap_mm == 0
    assert settings.streaming_mode == "row"
    assert not hasattr(settings, "mark_diameter_mm")
    assert not hasattr(settings, "sheet_capacity")
    settings.layout_mode = "grid"
    save_gui_settings(settings, settings_path)

    reloaded = load_gui_settings(settings_path)

    assert reloaded.layout_mode == "grid"


def test_the_pen_load_position_round_trips_and_drives_its_millimetres(tmp_path: Path) -> None:
    # The five positions are captured live on hardware; a field that silently resets on
    # reload means re-doing the servo tuning session. Microseconds are what is stored --
    # the Z axis is a servo and its millimetres are fiction -- and z_fix_mm is derived.
    settings_path = tmp_path / "runtime" / "gui_settings.json"
    settings = load_gui_settings(settings_path)
    assert settings.z_load_us == GUI_DEFAULTS["z_load_us"] == 2388
    assert settings.z_fix_mm == -24.0  # 2388us at 12us per Z unit below 2100
    settings.z_load_us = 2352
    save_gui_settings(settings, settings_path)

    reloaded = load_gui_settings(settings_path)
    assert reloaded.z_load_us == 2352
    assert reloaded.z_fix_mm == -21.0


def test_a_z_pulse_outside_the_servos_range_is_repaired(tmp_path: Path) -> None:
    """Seen in the field: z_top_soft_us = 7, which derives a pen-up height of Z+174 mm.

    The board refuses a move that far off the axis, and before the repair a sheet's estimate
    read 1499 minutes of pen lifts because every stroke was travelling 174 mm twice.
    """
    settings_path = tmp_path / "runtime" / "gui_settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(json.dumps({"z_top_soft_us": 7, "z_bottom_soft_us": 2400}), encoding="utf-8")

    settings = load_gui_settings(settings_path)

    assert settings.z_top_soft_us == GUI_DEFAULTS["z_top_soft_us"]
    assert settings.z_up_mm == 0.0
    assert settings.z_bottom_soft_us == 2400, "a value inside the range is left alone"


def test_a_derived_z_target_stays_inside_the_axis(tmp_path: Path) -> None:
    """Even a pulse just inside the leash must not derive a Z past the travel."""
    settings = GuiSettings(z_top_soft_us=400)

    sync_z_from_pulses(settings)

    assert -25.0 <= settings.z_up_mm <= 0.0


def test_a_settings_file_from_before_the_pulse_positions_keeps_its_z(tmp_path: Path) -> None:
    """The migration's job: the first launch after this change must not move the pen."""
    settings_path = tmp_path / "runtime" / "gui_settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(json.dumps({"z_up_mm": 0.0, "z_down_mm": -25.0, "z_fix_mm": -24.0}), encoding="utf-8")

    settings = load_gui_settings(settings_path)

    assert (settings.z_up_mm, settings.z_down_mm, settings.z_fix_mm) == (0.0, -25.0, -24.0)
    assert (settings.z_top_soft_us, settings.z_bottom_soft_us, settings.z_load_us) == (2100, 2400, 2388)


def test_gui_settings_preserves_saved_cell_streaming(tmp_path: Path) -> None:
    settings_path = tmp_path / "runtime" / "gui_settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text('{"streaming_mode": "cell"}', encoding="utf-8")

    settings = load_gui_settings(settings_path)

    assert settings.streaming_mode == "cell"


def test_gui_settings_migrates_old_run_mode_to_system_mode(tmp_path: Path) -> None:
    settings_path = tmp_path / "runtime" / "gui_settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text('{"run_mode": "exhibition", "dry_run": false}', encoding="utf-8")

    settings = load_gui_settings(settings_path)

    assert settings.system_mode == SystemMode.EXHIBITION.value
    assert settings.run_mode == "exhibition"
    assert settings.dry_run is False


def test_gui_settings_normalizes_legacy_exhibition_modes(tmp_path: Path) -> None:
    for legacy_mode in ("exhibition_dry", "exhibition_real"):
        settings_path = tmp_path / f"{legacy_mode}.json"
        settings_path.write_text(f'{{"system_mode": "{legacy_mode}"}}', encoding="utf-8")

        settings = load_gui_settings(settings_path)

        assert settings.system_mode == SystemMode.EXHIBITION.value
        assert settings.run_mode == "exhibition"
        assert settings.dry_run is False


def test_symbol_scales_load_save(tmp_path: Path) -> None:
    root = _symbol_root(tmp_path)
    scale_path = tmp_path / "symbol_scales.json"
    save_symbol_scales({"symbol_0.svg": 0.75, "symbol_1.svg": 1.2}, scale_path, root)

    scales = load_symbol_scales(scale_path, root)

    assert scales == {"symbol_0.svg": 0.75, "symbol_1.svg": 1.2}
    assert json.loads(scale_path.read_text(encoding="utf-8"))["symbol_1.svg"] == 1.2


def test_preview_svg_builds_hex_and_grid() -> None:
    settings = GuiSettings(sheet_width_mm=300, sheet_height_mm=220, cell_diameter_mm=80)

    hex_preview = build_preview_svg(settings)
    settings.layout_mode = "grid"
    grid_preview = build_preview_svg(settings)

    assert "<svg" in hex_preview
    assert "<svg" in grid_preview
    assert hex_preview.count("<circle") >= 4
    assert grid_preview.count("<circle") >= 4


def test_preview_svg_keeps_large_sheet_intrinsic_size_for_scrolling() -> None:
    settings = GuiSettings(sheet_width_mm=1200, sheet_height_mm=800, cell_diameter_mm=80)

    preview = build_preview_svg(settings)

    assert 'viewBox="0 0 2400.00 1600.00"' in preview
    assert 'width="2400" height="1600"' in preview


def test_preview_symbol_scale_is_not_applied_to_image_viewport_twice(tmp_path: Path) -> None:
    root = _symbol_root(tmp_path)
    scale_path = tmp_path / "symbol_scales.json"
    save_symbol_scales({"symbol_0.svg": 2.0, "symbol_1.svg": 2.0}, scale_path, root)
    settings = GuiSettings(sheet_width_mm=90, sheet_height_mm=90, cell_diameter_mm=80)

    preview = build_preview_svg(settings, symbol_root=root, scale_path=scale_path)

    assert 'width="191.11" height="191.11"' in preview
    assert 'width="275.20" height="275.20"' not in preview


def test_gap_changes_layout_capacity() -> None:
    tight = GuiSettings(sheet_width_mm=250, sheet_height_mm=440, cell_diameter_mm=80, gap_mm=0)
    loose = GuiSettings(sheet_width_mm=250, sheet_height_mm=440, cell_diameter_mm=80, gap_mm=20)

    assert layout_capacity(loose) < layout_capacity(tight)


def test_preview_svg_shows_mark_size_and_embedded_symbols(tmp_path: Path) -> None:
    root = _symbol_root(tmp_path)
    scale_path = tmp_path / "symbol_scales.json"
    save_symbol_scales({"symbol_0.svg": 1.0, "symbol_1.svg": 1.0}, scale_path, root)
    settings = GuiSettings(sheet_width_mm=300, sheet_height_mm=220, cell_diameter_mm=80)

    preview = build_preview_svg(settings, symbol_root=root, scale_path=scale_path)

    assert "data:image/svg+xml;base64" in preview
    assert preview.count("<image") == layout_capacity(settings)


def test_preview_svg_can_randomize_symbol_distribution(tmp_path: Path) -> None:
    root = tmp_path / "symbols"
    root.mkdir()
    for index in range(3):
        (root / f"symbol_{index}.svg").write_text(
            f"<svg width='800' height='800' xmlns='http://www.w3.org/2000/svg'><path d='M{100 + index},100 L700,700'/></svg>",
            encoding="utf-8",
        )
    scale_path = tmp_path / "symbol_scales.json"
    save_symbol_scales({f"symbol_{index}.svg": 1.0 for index in range(3)}, scale_path, root)
    settings = GuiSettings(sheet_width_mm=300, sheet_height_mm=220, cell_diameter_mm=80)

    ordered = build_preview_svg(
        settings, user_count=layout_capacity(settings), idle_count=0, symbol_root=root, scale_path=scale_path
    )
    randomized = build_preview_svg(
        settings,
        user_count=layout_capacity(settings),
        idle_count=0,
        randomize_symbols=True,
        symbol_root=root,
        scale_path=scale_path,
    )

    assert randomized.count("<image") == layout_capacity(settings)
    assert randomized != ordered


def test_preview_svg_shows_organic_rotation_and_scale(tmp_path: Path) -> None:
    root = _symbol_root(tmp_path)
    scale_path = tmp_path / "symbol_scales.json"
    save_symbol_scales({"symbol_0.svg": 1.0, "symbol_1.svg": 1.0}, scale_path, root)
    settings = GuiSettings(
        sheet_width_mm=300,
        sheet_height_mm=220,
        cell_diameter_mm=80,
        organic_enabled=True,
        organic_cell_size_mm=18,
        organic_rotation_ramp=1,
        organic_scale_ramp=1,
        organic_seed=42,
    )

    preview = build_preview_svg(settings, symbol_root=root, scale_path=scale_path)

    assert preview.count("<image") == layout_capacity(settings)
    assert 'transform="rotate(' in preview
    assert 'data-placement-scale="' in preview


def test_preview_rings_toggle_changes_sheet_preview() -> None:
    settings = GuiSettings(sheet_width_mm=300, sheet_height_mm=220, cell_diameter_mm=80, include_rings=True)

    with_rings = build_preview_svg(settings)
    settings.include_rings = False
    without_rings = build_preview_svg(settings)

    assert 'data-ring="outer"' in with_rings
    assert 'data-ring="inner"' in with_rings
    assert 'data-ring="outer"' not in without_rings
    assert 'data-ring="inner"' not in without_rings


def test_preview_origin_markers_toggle_and_filter() -> None:
    settings = GuiSettings(sheet_width_mm=300, sheet_height_mm=220, cell_diameter_mm=80, include_markers=True)

    with_markers = build_preview_svg(settings)
    settings.include_markers = False
    without_markers = build_preview_svg(settings)
    settings.include_markers = True
    settings.show_origins = ["test_macbook"]
    user_only = build_preview_svg(settings)

    assert 'data-origin-marker="test_macbook"' in with_markers
    assert 'data-origin-marker="filler_macbook"' in with_markers
    assert "data-origin-marker" not in without_markers
    assert 'data-origin-marker="test_macbook"' in user_only
    assert 'data-origin-marker="filler_macbook"' not in user_only


def test_realtime_preview_shows_drawn_current_and_next_from_manifest(tmp_path: Path) -> None:
    root = _symbol_root(tmp_path)
    manifest = tmp_path / "spool" / "sheet.json"
    manifest.parent.mkdir()
    manifest.write_text(
        json.dumps(
            {
                "items": [
                    {
                        "session_id": "done",
                        "source_kind": "user",
                        "origin": "real_macmini",
                        "svg_path": str(root / "symbol_0.svg"),
                        "sheet_index": 0,
                    },
                    {
                        "session_id": "drawing",
                        "source_kind": "user",
                        "origin": "real_macmini",
                        "svg_path": str(root / "symbol_1.svg"),
                        "sheet_index": 1,
                    },
                    {
                        "session_id": "next",
                        "source_kind": "placeholder",
                        "origin": "filler_macbook",
                        "svg_path": str(root / "symbol_0.svg"),
                        "sheet_index": 2,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    settings = GuiSettings(sheet_width_mm=300, sheet_height_mm=220, cell_diameter_mm=80)
    status = {
        "latest_manifest": str(manifest),
        "status": RuntimeStatus.PRINTING.value,
        "cells_completed": 1,
        "current_cell_in_row": 2,
    }

    preview = build_realtime_preview_svg(settings, status, {"pendingAfterBaseline": 0})

    assert 'data-preview-state="drawn"' in preview
    assert 'data-preview-state="drawing"' in preview
    assert 'data-preview-state="next"' in preview
    assert preview.count("data:image/svg+xml;base64") == 3


def test_realtime_preview_renders_only_manifest_geometry(tmp_path: Path) -> None:
    root = _symbol_root(tmp_path)
    manifest = tmp_path / "spool" / "sheet.json"
    manifest.parent.mkdir()
    manifest.write_text(
        json.dumps(
            {
                "items": [
                    {
                        "session_id": "done",
                        "source_kind": "user",
                        "origin": "real_macmini",
                        "svg_path": str(root / "symbol_0.svg"),
                        "sheet_index": 0,
                        "center_x_mm": 37.0,
                        "center_y_mm": 37.0,
                        "cell_diameter_mm": 42.0,
                    },
                    {
                        "session_id": "drawing",
                        "source_kind": "user",
                        "origin": "real_macmini",
                        "svg_path": str(root / "symbol_1.svg"),
                        "sheet_index": 1,
                        "center_x_mm": 82.0,
                        "center_y_mm": 37.0,
                        "cell_diameter_mm": 42.0,
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    settings = GuiSettings(
        sheet_width_mm=200,
        sheet_height_mm=200,
        cell_diameter_mm=42,
        organic_enabled=True,
        organic_cell_size_mm=18.0,
        organic_seed=1011,
    )
    status = {
        "latest_manifest": str(manifest),
        "status": RuntimeStatus.PRINTING.value,
        "cells_completed": 1,
        "current_cell_in_row": 2,
    }

    preview = build_realtime_preview_svg(settings, status, {"pendingAfterBaseline": 0})

    # Cells never materialized in the manifest must not be invented from the
    # current-settings layout: mixing frozen manifest geometry with a freshly
    # generated organic layout draws incoherent overlapping circles.
    assert 'data-preview-state="empty"' not in preview
    assert f'cx="{37.0 * PREVIEW_PX_PER_MM:.2f}" cy="{37.0 * PREVIEW_PX_PER_MM:.2f}"' in preview
    assert 'data-preview-state="drawn"' in preview
    assert 'data-preview-state="drawing"' in preview


def test_realtime_preview_frame_contains_oversized_manifest_geometry(tmp_path: Path) -> None:
    root = _symbol_root(tmp_path)
    manifest = tmp_path / "spool" / "sheet.json"
    manifest.parent.mkdir()
    manifest.write_text(
        json.dumps(
            {
                "items": [
                    {
                        "session_id": "done",
                        "source_kind": "user",
                        "origin": "real_macmini",
                        "svg_path": str(root / "symbol_0.svg"),
                        "sheet_index": 0,
                        # Laid out for a bigger sheet than the current settings.
                        "center_x_mm": 205.0,
                        "center_y_mm": 400.0,
                        "cell_diameter_mm": 80.0,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    settings = GuiSettings(sheet_width_mm=200, sheet_height_mm=200, cell_diameter_mm=42)
    status = {
        "latest_manifest": str(manifest),
        "status": RuntimeStatus.PRINTING.value,
        "cells_completed": 0,
        "current_cell_in_row": 1,
    }

    preview = build_realtime_preview_svg(settings, status, {"pendingAfterBaseline": 0})

    import re

    vb = re.search(r'viewBox="0 0 ([\d.]+) ([\d.]+)"', preview)
    width, height = float(vb.group(1)), float(vb.group(2))
    assert width >= (205.0 + 40.0) * PREVIEW_PX_PER_MM
    assert height >= (400.0 + 40.0) * PREVIEW_PX_PER_MM


def test_live_preview_freezes_the_manifest_geometry(tmp_path: Path) -> None:
    """A sheet mid-print keeps its own layout: moving Cell diameter 60->80 during a run must
    not invent 80 mm ghost cells over the 60 mm circles the machine is actually drawing."""
    root = _symbol_root(tmp_path)
    manifest = tmp_path / "spool" / "sheet.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(
        json.dumps(
            {
                "layout_mode": "grid",
                "cell_diameter_mm": 60.0,
                "gap_mm": 5.0,
                "organic_enabled": False,
                "items": [
                    {
                        "session_id": "done",
                        "source_kind": "user",
                        "origin": "real_macmini",
                        "svg_path": str(root / "symbol_0.svg"),
                        "sheet_index": 0,
                        # No frozen coordinates: the fallback placement must come from the
                        # manifest's 60 mm grid, not the sliders' current 80 mm one.
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    settings = GuiSettings(sheet_width_mm=300, sheet_height_mm=220, cell_diameter_mm=80.0, layout_mode="grid")
    status = {
        "latest_manifest": str(manifest),
        "status": RuntimeStatus.PRINTING.value,
        "cells_completed": 0,
        "current_cell_in_row": 1,
    }

    preview = build_realtime_preview_svg(settings, status, {"pendingAfterBaseline": 0})

    # The drawing cell renders at the manifest's 60 mm diameter (r = 30 mm * scale)...
    assert f'r="{30.0 * PREVIEW_PX_PER_MM:.2f}"' in preview
    # ...and no cell renders at the current sliders' 80 mm.
    assert f'r="{40.0 * PREVIEW_PX_PER_MM:.2f}"' not in preview


def test_realtime_preview_uses_queue_before_filler_for_unmaterialized_next(tmp_path: Path) -> None:
    root = _symbol_root(tmp_path)
    manifest = tmp_path / "spool" / "sheet.json"
    manifest.parent.mkdir()
    manifest.write_text(
        json.dumps(
            {
                "items": [
                    {
                        "session_id": "drawing",
                        "source_kind": "user",
                        "origin": "real_macmini",
                        "svg_path": str(root / "symbol_0.svg"),
                        "sheet_index": 0,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    settings = GuiSettings(sheet_width_mm=300, sheet_height_mm=220, cell_diameter_mm=80)
    status = {
        "latest_manifest": str(manifest),
        "status": RuntimeStatus.PRINTING.value,
        "cells_completed": 0,
        "current_cell_in_row": 1,
    }

    queued_preview = build_realtime_preview_svg(settings, status, {"pendingAfterBaseline": 1})
    filler_queue_preview = build_realtime_preview_svg(
        settings,
        status,
        {"pendingAfterBaseline": 1, "pendingUserAfterBaseline": 0, "pendingFillerAfterBaseline": 1},
    )
    filler_preview = build_realtime_preview_svg(settings, status, {"pendingAfterBaseline": 0})

    assert 'data-preview-state="next"' in queued_preview
    assert 'data-origin-marker="real_macmini"' in queued_preview
    assert 'data-origin-marker="filler_macbook"' in filler_queue_preview
    assert 'data-origin-marker="filler_macbook"' in filler_preview


def test_symbol_preview_draws_the_stored_geometry_untouched(tmp_path: Path) -> None:
    """The preview must not invent strokes the pen will not make.

    This used to assert the opposite -- that the Randomness slider visibly roughed up the
    preview. It did, by 80x-amplified jitter that nothing downstream reproduced: the
    plotter draws the stored SVG, and whatever jitter reaches paper is baked in earlier by
    session_generator from its own defaults. So the slider only ever changed the picture on
    screen. The preview now renders the symbol exactly as stored, which is what prints.
    """
    from neje_oracle.blocks.gui.preview import build_symbol_preview_svg

    root = _symbol_root(tmp_path)
    preview = build_symbol_preview_svg(
        root / "symbol_0.svg",
        marker_kind="user",
        scale=1.0,
        include_rings=False,
    )

    assert "100,100 700,100 700,700 100,700" in preview, "stored geometry must survive to the preview"


def test_effective_randomness_combines_coarse_and_fine() -> None:
    from nejedraw_common.gui_settings import effective_randomness

    assert effective_randomness(GuiSettings(randomness=20, randomness_fine=2.5)) == 12.5
    assert effective_randomness(GuiSettings(randomness=98, randomness_fine=10)) == 59
    assert effective_randomness(GuiSettings(randomness=2, randomness_fine=-10)) == 0


def test_random_sliders_reach_the_plotter_config_and_are_neutral_at_defaults() -> None:
    """The sliders persisted for months and fed nothing. Now they scale the layout jitter --
    and an operator who never touches them gets exactly the shipped geometry (scale 1.0)."""
    from nejedraw_common.gui_settings import gui_settings_to_plotter_config

    assert gui_settings_to_plotter_config(GuiSettings()).layout_jitter_scale == 1.0
    louder = gui_settings_to_plotter_config(GuiSettings(randomness=70.0))
    assert louder.layout_jitter_scale == 2.0
    silent = gui_settings_to_plotter_config(GuiSettings(randomness=0.0, randomness_fine=0.0))
    assert silent.layout_jitter_scale == 0.0


def test_layout_jitter_scale_moves_the_placements() -> None:
    from plotter_core.gcode.layout import apply_organic_layout_modifier, build_grid_layout

    # Diameter 80: the collision cap (0.42 * diameter = 33.6) sits above the 18 mm base
    # jitter, so the slider has room to act -- with small cells the cap wins and the slider
    # deliberately saturates rather than letting neighbours collide.
    base = build_grid_layout(6, sheet_width_mm=400, sheet_height_mm=300, margin_mm=10, diameter_mm=80, gap_mm=5)
    kwargs: dict = {
        "sheet_width_mm": 400.0,
        "sheet_height_mm": 300.0,
        "margin_mm": 10.0,
        "cell_size_mm": 18.0,
        "rotation_ramp": 0.0,
        "scale_ramp": 0.0,
        "seed": 7,
    }
    shipped = apply_organic_layout_modifier(base, jitter_scale=1.0, **kwargs)
    louder = apply_organic_layout_modifier(base, jitter_scale=2.0, **kwargs)
    frozen = apply_organic_layout_modifier(base, jitter_scale=0.0, **kwargs)
    # scale 0 pins every centre to the un-jittered grid; scale 2 scatters harder than 1.
    assert all(
        f.center_x_mm == b.center_x_mm and f.center_y_mm == b.center_y_mm for f, b in zip(frozen, base, strict=True)
    )
    assert any(s.center_x_mm != c.center_x_mm for s, c in zip(shipped, louder, strict=True))


def test_direct_svg_print_job_writes_svg_and_gcode(tmp_path: Path) -> None:
    settings = GuiSettings(
        sheet_width_mm=800,
        sheet_height_mm=800,
        cell_diameter_mm=80,
        include_rings=True,
        include_markers=True,
    )
    job = create_direct_svg_print_job_from_gui(
        settings,
        svg_bytes=SIMPLE_SYMBOL.encode("utf-8"),
        original_name="label-test.svg",
        output_root=tmp_path / "uploaded_svg",
        # The fixture symbol spans 625mm; the bound is the canvas, so give it room.
        plotter_settings=PlotterSettings(machine_x_travel_mm=800.0, machine_y_travel_mm=800.0),
    )

    assert job.sheet_id.startswith("testsvg_")
    assert job.label == "LABEL TEST"
    assert job.svg_path.name.endswith("_label-test.svg")
    assert job.svg_path.read_text(encoding="utf-8") == SIMPLE_SYMBOL
    assert "direct SVG LABEL TEST" in job.gcode
    assert "absolute SVG coordinates" in job.gcode
    assert "; cell-start" not in job.gcode
    assert "G0 Z" in job.gcode
    assert "G0 X0 Y0" in job.gcode
    assert not (tmp_path / "uploaded_svg" / "READY").exists()
    assert not list((tmp_path / "uploaded_svg").glob("metadata.json"))


def test_direct_svg_bounds_are_the_canvas_not_the_paper(tmp_path: Path) -> None:
    """2026-12-09: a 150mm drawing was refused over a stale 300x300 paper size. The only
    bound is the canvas -- the machine's travel -- whatever the paper fields say."""
    from dataclasses import replace  # noqa: PLC0415

    def svg(size: int) -> bytes:
        return (
            f"<svg xmlns='http://www.w3.org/2000/svg' width='{size}mm' height='{size}mm' viewBox='0 0 {size} {size}'>"
            f"<path d='M0,0 H{size} V{size} H0 Z' stroke='black' fill='none'/></svg>"
        ).encode()

    canvas = replace(PlotterSettings(), machine_x_travel_mm=255.0, machine_y_travel_mm=440.0)
    tiny_paper = GuiSettings(
        sheet_width_mm=50, sheet_height_mm=50, direct_svg_origin_x_mm=25, direct_svg_origin_y_mm=25
    )
    create_direct_svg_print_job_from_gui(
        tiny_paper, svg_bytes=svg(150), original_name="fits.svg", output_root=tmp_path / "a", plotter_settings=canvas
    )
    with pytest.raises(ValueError, match="width limit"):
        create_direct_svg_print_job_from_gui(
            tiny_paper,
            svg_bytes=svg(240),
            original_name="wide.svg",
            output_root=tmp_path / "b",
            plotter_settings=canvas,
        )
    top_right = replace(tiny_paper, work_zero_anchor="top_right")
    create_direct_svg_print_job_from_gui(
        top_right, svg_bytes=svg(150), original_name="tr.svg", output_root=tmp_path / "c", plotter_settings=canvas
    )
    with pytest.raises(ValueError, match="canvas"):
        create_direct_svg_print_job_from_gui(
            top_right, svg_bytes=svg(300), original_name="big.svg", output_root=tmp_path / "d", plotter_settings=canvas
        )


def test_direct_svg_print_offsets_reference_origin_for_negative_artwork(tmp_path: Path) -> None:
    svg = (
        "<svg xmlns='http://www.w3.org/2000/svg' width='160mm' height='200mm' viewBox='0 0 160 200'>"
        "<path d='M -6,-26 H 154 V 174 H -6 Z' stroke='black' fill='none'/>"
        "</svg>"
    )

    job = create_direct_svg_print_job_from_gui(
        GuiSettings(direct_svg_origin_x_mm=25, direct_svg_origin_y_mm=25),
        svg_bytes=svg.encode("utf-8"),
        original_name="negative-frame.svg",
        output_root=tmp_path / "uploaded_svg",
    )
    points = [
        tuple(float(axis[1:]) for axis in line.split()[1:3])
        for line in job.gcode.splitlines()
        if line.startswith(("G0 X", "G1 X"))
    ]

    drawn = points[:-1]  # the trailing home move
    # Work zero stands for the strokes' top-left corner (work_zero_anchor), not the SVG page's.
    assert min(x for x, _ in drawn) == pytest.approx(25.0, abs=0.01)
    assert min(y for _, y in drawn) == pytest.approx(25.0, abs=0.01)


def test_upload_content_reader_rewinds_file_like_object() -> None:
    content = BytesIO(SIMPLE_SYMBOL.encode("utf-8"))
    content.read()

    assert read_upload_content_bytes(content) == SIMPLE_SYMBOL.encode("utf-8")


def test_upload_event_reader_supports_nicegui_file_payload() -> None:
    event = SimpleNamespace(file=SmallFileUpload("test_draw.svg", "image/svg+xml", SIMPLE_SYMBOL.encode("utf-8")))

    name, data = asyncio.run(read_upload_event_payload(event))

    assert name == "test_draw.svg"
    assert data == SIMPLE_SYMBOL.encode("utf-8")


def test_upload_event_reader_supports_legacy_content_payload() -> None:
    event = SimpleNamespace(name="legacy.svg", content=BytesIO(SIMPLE_SYMBOL.encode("utf-8")))

    name, data = asyncio.run(read_upload_event_payload(event))

    assert name == "legacy.svg"
    assert data == SIMPLE_SYMBOL.encode("utf-8")


def test_direct_svg_print_job_rejects_empty_file(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="empty"):
        create_direct_svg_print_job_from_gui(
            GuiSettings(),
            svg_bytes=b"",
            original_name="empty.svg",
            output_root=tmp_path / "uploaded_svg",
        )


def test_direct_svg_print_job_rejects_non_svg_xml(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="root element"):
        create_direct_svg_print_job_from_gui(
            GuiSettings(),
            svg_bytes=b"<html></html>",
            original_name="not-svg.svg",
            output_root=tmp_path / "uploaded_svg",
        )


def test_dry_run_sheet_and_status_helpers(tmp_path: Path) -> None:
    root = _symbol_root(tmp_path)
    settings = GuiSettings(sheet_width_mm=300, sheet_height_mm=220, cell_diameter_mm=80)

    output = generate_dry_run_sheet(settings, spool_root=tmp_path / "spool", symbol_root=root)

    assert output["gcode"].exists()
    assert output["manifest"].exists()


def test_read_status_does_not_create_runtime_db(tmp_path: Path) -> None:
    db_path = tmp_path / "runtime" / "plotter.sqlite3"

    status = read_plotter_status(db_path=db_path, spool_root=tmp_path / "spool")

    assert status["status"] == "daemon_not_started"
    assert status["gcode_progress_percent"] == 0.0
    assert not db_path.exists()


def test_read_queue_status_fetches_on_cold_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    payload = {"online": True, "total": 3}
    remote = SimpleNamespace(get_plot_job_counts=lambda *, run_started_at: payload)
    store = SimpleNamespace(load_run_started_at=lambda: None)
    from oracle.firebase import queue_status

    monkeypatch.setattr(queue_status, "_QUEUE_STATUS_CACHE", None)
    monkeypatch.setattr(queue_status, "firebase_enabled", lambda: True)
    monkeypatch.setattr(queue_status, "FirebaseSettings", lambda: SimpleNamespace(enabled=True))
    monkeypatch.setattr(
        queue_status, "OracleSupervisorSettings", lambda: SimpleNamespace(runtime_db_path=Path("unused"))
    )
    monkeypatch.setattr(queue_status, "OracleRuntimeStore", lambda _: store)
    monkeypatch.setattr(queue_status, "FirebaseRemoteRepository", lambda _: remote)

    result = read_queue_status()

    assert result == {"online": True, "total": 3, "runStartedAt": ""}


def test_compute_effective_sample_step_defaults_to_sample_step_at_ref_diameter():
    from plotter_core.gcode.sampling import compute_effective_sample_step as fn

    result = fn(
        sample_step_mm=1.0,
        cell_diameter_mm=80.0,
        sample_reference_cell_mm=80.0,
        sample_density_exponent=1.0,
        sample_min_step_mm=0.25,
        sample_max_step_mm=3.0,
    )
    assert result == 1.0


def test_compute_effective_sample_step_bigger_cell_denser_gcode():
    from plotter_core.gcode.sampling import compute_effective_sample_step as fn

    ref_result = fn(
        sample_step_mm=1.0,
        cell_diameter_mm=80.0,
        sample_reference_cell_mm=80.0,
        sample_density_exponent=1.0,
        sample_min_step_mm=0.25,
        sample_max_step_mm=3.0,
    )
    big_result = fn(
        sample_step_mm=1.0,
        cell_diameter_mm=160.0,
        sample_reference_cell_mm=80.0,
        sample_density_exponent=1.0,
        sample_min_step_mm=0.25,
        sample_max_step_mm=3.0,
    )
    assert big_result < ref_result  # 160 mm cell → denser (smaller spacing)
    assert abs(big_result - 0.5) < 1e-9  # exactly half


def test_compute_effective_sample_step_clamps_to_min():
    from plotter_core.gcode.sampling import compute_effective_sample_step as fn

    result = fn(
        sample_step_mm=0.1,
        cell_diameter_mm=200.0,
        sample_reference_cell_mm=80.0,
        sample_density_exponent=1.0,
        sample_min_step_mm=0.25,
        sample_max_step_mm=3.0,
    )
    assert result == 0.25  # 0.1 * (80/200) = 0.04, clamped to 0.25


def test_compute_effective_sample_step_clamps_to_max():
    from plotter_core.gcode.sampling import compute_effective_sample_step as fn

    result = fn(
        sample_step_mm=5.0,
        cell_diameter_mm=20.0,
        sample_reference_cell_mm=80.0,
        sample_density_exponent=1.0,
        sample_min_step_mm=0.25,
        sample_max_step_mm=3.0,
    )
    assert result == 3.0  # 5 * (80/20) = 20, clamped to 3.0


def test_gui_optimisation_settings_persist_and_load(tmp_path: Path):
    from neje_oracle.blocks.gui.settings_io import load_gui_settings, save_gui_settings
    from nejedraw_common.gui_settings import GuiSettings

    settings_path = tmp_path / "gui_settings.json"
    settings = GuiSettings(
        cell_diameter_mm=160.0,
        organic_enabled=True,
        organic_cell_size_mm=21.0,
        organic_rotation_ramp=0.75,
        organic_scale_ramp=0.5,
        organic_seed=77,
        sample_step_mm=0.5,
        sample_reference_cell_mm=80.0,
        sample_density_exponent=1.5,
        sample_min_step_mm=0.1,
        sample_max_step_mm=5.0,
        xy_acceleration_mm_s2=1.0,
        streaming_mode="row",
    )
    save_gui_settings(settings, settings_path)
    loaded = load_gui_settings(settings_path)
    assert loaded.sample_step_mm == 0.5
    assert loaded.organic_enabled is True
    assert loaded.organic_cell_size_mm == 21.0
    assert loaded.organic_rotation_ramp == 0.75
    assert loaded.organic_scale_ramp == 0.5
    assert loaded.organic_seed == 77
    assert loaded.sample_reference_cell_mm == 80.0
    assert loaded.sample_density_exponent == 1.5
    assert loaded.sample_min_step_mm == 0.1
    assert loaded.sample_max_step_mm == 5.0
    assert loaded.xy_acceleration_mm_s2 == 100.0
    assert loaded.streaming_mode == "row"


def test_gui_optimisation_settings_preserve_zero_xy_acceleration(tmp_path: Path):
    settings_path = tmp_path / "gui_settings.json"
    settings = GuiSettings(xy_acceleration_mm_s2=0.0)

    save_gui_settings(settings, settings_path)
    loaded = load_gui_settings(settings_path)

    assert loaded.xy_acceleration_mm_s2 == 0.0


def test_gui_settings_to_plotter_config_carries_optimisation(tmp_path: Path):
    from nejedraw_common.gui_settings import GuiSettings, gui_settings_to_plotter_config
    from nejedraw_common.models import PlotterRuntimeConfig

    settings = GuiSettings(
        cell_diameter_mm=160.0,
        organic_enabled=True,
        organic_cell_size_mm=21.0,
        organic_rotation_ramp=0.75,
        organic_scale_ramp=0.5,
        organic_seed=77,
        sample_step_mm=0.5,
        sample_reference_cell_mm=80.0,
        sample_density_exponent=1.5,
        sample_min_step_mm=0.1,
        sample_max_step_mm=5.0,
        xy_acceleration_mm_s2=1.0,
        streaming_mode="cell",
    )
    config = gui_settings_to_plotter_config(settings)
    assert isinstance(config, PlotterRuntimeConfig)
    assert config.organic_enabled is True
    assert config.organic_cell_size_mm == 21.0
    assert config.organic_rotation_ramp == 0.75
    assert config.organic_scale_ramp == 0.5
    assert config.organic_seed == 77
    assert config.sample_step_mm == 0.5
    assert config.sample_reference_cell_mm == 80.0
    assert config.sample_density_exponent == 1.5
    assert config.sample_min_step_mm == 0.1
    assert config.sample_max_step_mm == 5.0
    assert config.xy_acceleration_mm_s2 == 100.0
    assert config.streaming_mode == "cell"


def test_dry_run_manifest_includes_optimisation_settings(tmp_path: Path):
    from nejedraw_common.gui_settings import GuiSettings
    from oracle.plotter.dry_run import generate_dry_run_sheet

    symbol_root = tmp_path / "symbols"
    symbol_root.mkdir()
    (symbol_root / "s.svg").write_text(
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'>"
        "<path d='M10,10 L90,10 L90,90 Z' stroke='black' fill='none'/></svg>",
        encoding="utf-8",
    )
    settings = GuiSettings(
        sheet_width_mm=120.0,
        sheet_height_mm=120.0,
        cell_diameter_mm=40.0,
        organic_enabled=True,
        organic_cell_size_mm=6.0,
        organic_rotation_ramp=1.0,
        organic_scale_ramp=0.5,
        organic_seed=55,
        sample_step_mm=2.0,
        sample_density_exponent=2.0,
        xy_acceleration_mm_s2=1.0,
    )
    spool_root = tmp_path / "spool"
    result = generate_dry_run_sheet(settings, spool_root=spool_root, symbol_root=symbol_root)
    manifest_path = result["manifest"]
    payload = json.loads(manifest_path.read_text())
    assert "sample_step_mm" in payload
    assert payload["sample_step_mm"] == 2.0
    assert "sample_reference_cell_mm" in payload
    assert "sample_density_exponent" in payload
    assert "sample_min_step_mm" in payload
    assert "sample_max_step_mm" in payload
    assert "effective_sample_step_mm" in payload
    assert payload["streaming_mode"] == settings.streaming_mode
    assert payload["xy_acceleration_mm_s2"] == 100.0
    assert payload["organic_enabled"] is True
    assert payload["organic_cell_size_mm"] == 6.0
    assert payload["organic_rotation_ramp"] == 1.0
    assert payload["organic_scale_ramp"] == 0.5
    assert payload["organic_seed"] == 55
    assert payload["items"][0]["rotation_deg"] != 0
    assert payload["items"][0]["symbol_scale"] != 1.0
    # 40mm cell < 80mm ref: effective = 2 * (80/40)^2 = 8.0, clamped to max 3.0
    assert payload["effective_sample_step_mm"] > 2.0  # smaller cell → lighter = more spacing


def test_batch_generation_controls_are_not_operator_facing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Batch generation is a developer tool; it must not surface in the operator tabs.

    This used to slice service.py's *source* on the literals "with ui.tab_panel(work_tab)"
    and "(exhibition_tab)", so any restructuring of the page shell raised IndexError
    instead of failing cleanly -- and it only ever saw text that happened to sit between
    two markers. Building the workspaces and reading the rendered elements checks the
    thing that actually matters and survives the shell being rewritten.
    """
    from nicegui import ui

    from neje_oracle.blocks.gui import screens
    from neje_oracle.blocks.gui.context import GuiContext
    from neje_oracle.blocks.gui.workspaces import work
    from nejedraw_common.gui_settings import GuiSettings

    monkeypatch.setattr("neje_oracle.blocks.gui.context.load_gui_settings", lambda *a, **k: GuiSettings())
    ctx = GuiContext()

    column = ui.column()
    with column:
        work.build_diagnostics(ctx)
        screens.build_print(ctx)

    rendered = {
        str(text)
        for element in column.descendants()
        for text in (getattr(element, "text", None), element._props.get("label"))
        if text
    }
    for forbidden in ("Generate next filler", "START GENERATOR"):
        offenders = [text for text in rendered if forbidden in text]
        assert not offenders, f"{forbidden!r} is operator-facing on PRINT/diagnostics: {offenders}"


def test_blocking_helper_returns_result_and_does_not_recurse() -> None:
    """Guards the _blocking wrapper: it must call run.io_bound, not itself."""
    import asyncio
    from unittest.mock import patch

    from neje_oracle.blocks.gui.context import GuiContext

    ctx = GuiContext.__new__(GuiContext)  # no __init__: avoids touching runtime state

    async def fake_io_bound(func, *args, **kwargs):
        return func(*args, **kwargs)

    with patch("neje_oracle.blocks.gui.context.run.io_bound", fake_io_bound):
        assert asyncio.run(ctx._blocking(lambda x: x * 2, 21)) == 42


def test_blocking_helper_raises_when_task_was_cancelled() -> None:
    """run.io_bound yields None on cancellation; that must not become AttributeError."""
    import asyncio
    from unittest.mock import patch

    from neje_oracle.blocks.gui.context import GuiContext

    ctx = GuiContext.__new__(GuiContext)

    async def cancelled_io_bound(func, *args, **kwargs):
        return None

    def print_uploaded_svg() -> str:
        return "unreachable"

    with (
        patch("neje_oracle.blocks.gui.context.run.io_bound", cancelled_io_bound),
        pytest.raises(RuntimeError, match="print_uploaded_svg was cancelled"),
    ):
        asyncio.run(ctx._blocking(print_uploaded_svg))


def test_format_progress_shows_percent_elapsed_left_and_done_time() -> None:
    from datetime import UTC, datetime, timedelta  # noqa: PLC0415

    from neje_oracle.blocks.gui.support import format_progress  # noqa: PLC0415

    now = datetime(2026, 11, 27, 13, 0, tzinfo=UTC)
    status = {
        "status": RuntimeStatus.PRINTING.value,
        "gcode_progress_percent": 62.4,
        "print_started_at": (now - timedelta(hours=1, minutes=12)).isoformat(),
        "eta_seconds": 45 * 60,
    }
    done = (now + timedelta(minutes=45)).astimezone().strftime("%H:%M")
    assert format_progress(status, now) == f"62% · 1h12m elapsed · ~45 min left · done ~{done}"


def test_format_progress_under_an_hour_and_without_an_eta() -> None:
    from datetime import UTC, datetime, timedelta  # noqa: PLC0415

    from neje_oracle.blocks.gui.support import format_progress  # noqa: PLC0415

    now = datetime(2026, 11, 27, 13, 0, tzinfo=UTC)
    status = {
        "status": RuntimeStatus.PRINTING.value,
        "gcode_progress_percent": 5.0,
        "print_started_at": (now - timedelta(minutes=7)).isoformat(),
        "eta_seconds": None,
    }
    assert format_progress(status, now) == "5% · 7m elapsed"


def test_format_progress_is_empty_when_not_printing() -> None:
    from datetime import UTC, datetime  # noqa: PLC0415

    from neje_oracle.blocks.gui.support import format_progress  # noqa: PLC0415

    idle = {"status": "idle", "gcode_progress_percent": 100.0, "print_started_at": "", "eta_seconds": 10}
    assert format_progress(idle, datetime.now(tz=UTC)) == ""


def test_every_tab_gets_the_same_supervisor(monkeypatch: pytest.MonkeyPatch) -> None:
    """A print, its stop flag and the plotter daemon must be visible from every browser tab."""
    from neje_oracle.blocks.gui import context  # noqa: PLC0415

    class Fake:
        pass

    monkeypatch.setattr(context, "SupervisorService", Fake)
    assert context.shared_supervisor() is context.shared_supervisor()
    assert isinstance(context.shared_supervisor(), Fake)


def test_canvas_map_draws_the_drawing_where_its_anchor_puts_it() -> None:
    from neje_oracle.blocks.gui.support import canvas_map_svg

    # 150 mm square, top-right anchor at X235: runs X85..235, inside the 255 canvas.
    inside = canvas_map_svg((255, 440), (235, 0), None, drawing=(150, 150), anchor=(1.0, 0.0), width_px=255)
    assert 'x="85.0" y="0.0" width="150.0"' in inside and "--accent" in inside and "--danger" not in inside
    # Same drawing, top-left anchor at X120: runs to X270, off the canvas.
    outside = canvas_map_svg((255, 440), (120, 0), None, drawing=(150, 150), anchor=(0.0, 0.0), width_px=255)
    assert "--danger" in outside
    assert "stroke-dasharray" not in canvas_map_svg((255, 440), None, None, drawing=(150, 150))


def test_solve_cell_hands_a_refusal_back_as_text(monkeypatch: pytest.MonkeyPatch) -> None:
    from neje_oracle.blocks.imaging import sheet

    def refuse(*_a: object, **_k: object) -> None:
        raise ValueError("spacing too fine")

    monkeypatch.setattr(sheet, "cell_art", refuse)
    kwargs = {
        "aspect": 1.0,
        "target_ink_per_mm2": 1.0,
        "detail_bounds": (1.0, 2.0),
        "raster_pitch": False,
        "min_cell_mm": 0.1,
    }
    assert sheet.solve_cell(b"", "hatch", 20.0, {}, match_ink=False, **kwargs) == "spacing too fine"


def test_a_truncated_settings_file_starts_on_defaults_and_is_kept(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    """A crash mid-write left half a JSON file, and the GUI would not start."""
    from neje_oracle.blocks.gui.settings_io import load_gui_settings, save_gui_settings  # noqa: PLC0415

    monkeypatch.setattr("neje_oracle.blocks.gui.settings_io.append_log", lambda *a, **k: None)
    path = tmp_path / "gui_settings.json"
    path.write_text('{"draw_rate": 12', encoding="utf-8")

    assert load_gui_settings(path).draw_rate == GuiSettings().draw_rate
    assert (tmp_path / "gui_settings.corrupt.json").exists()

    save_gui_settings(GuiSettings(), path)
    assert json.loads(path.read_text(encoding="utf-8"))["draw_rate"] == GuiSettings().draw_rate
    assert not path.with_suffix(".tmp").exists()


def test_a_feed_of_zero_or_nan_is_put_back_to_its_default(tmp_path: Path) -> None:
    """G1 F0 / Fnan is refused by the board mid-job."""
    from neje_oracle.blocks.gui.settings_io import load_gui_settings  # noqa: PLC0415

    path = tmp_path / "gui_settings.json"
    path.write_text('{"draw_rate": 0, "travel_rate": NaN, "z_feed_mm_min": -5}', encoding="utf-8")
    settings = load_gui_settings(path)
    defaults = GuiSettings()
    assert (settings.draw_rate, settings.travel_rate, settings.z_feed_mm_min) == (
        defaults.draw_rate,
        defaults.travel_rate,
        defaults.z_feed_mm_min,
    )


@pytest.mark.parametrize(
    ("run_status", "board", "paused", "chip"),
    [
        ("operator paused", "Idle", None, "idle"),  # a finished print: the queue's word, not the machine's
        ("operator paused", "Run", None, "idle"),  # the last probe of the stream is stale once it ends
        ("operator paused", "Idle", {"sent": 540, "done": 560}, "paused at line 560"),
        ("operator paused", "", {"sent": 90}, "paused at line 90"),
        ("printing", "Run", None, "printing"),
        ("printing", "Hold:0", None, "hold"),  # after an emergency stop the stream still says printing
        ("idle", "Alarm", None, "alarm"),
        ("error", "Idle", None, "error"),
        ("idle", "", None, "idle"),
    ],
)
def test_draw_chip_names_the_machine_not_the_queue(run_status: str, board: str, paused: dict | None, chip: str) -> None:
    """Audit 2026-12-10 F-001: neje-draw read OPERATOR PAUSED after every finished print."""
    assert draw_chip_text(run_status, board, paused) == chip


def test_machine_mode_tile_is_plain_words() -> None:
    """Audit 2026-12-10 F-011: the tile showed '[GC:G0 G54 G17 G21 G90 G94 M5 M...' cut off."""
    assert plain_modal_state("[GC:G0 G54 G17 G21 G90 G94 M5 M9 T0 F0 S0]\nok") == "mm, absolute moves"
    assert plain_modal_state("[GC:G0 G20 G91]") == "inch, relative moves"
    assert plain_modal_state("") == "-"
