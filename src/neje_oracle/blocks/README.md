# Package layout

Four packages under `src/`, after the drawing-tool split
(`planning/2026-11-27_DRAWING_TOOL_SPLIT_PLAN.md`):

| Package | Owns |
|---|---|
| `nejedraw_common` | Settings, models, stores, logging, small helpers. Imports no other package. |
| `plotter_core` | The machine: `fluidnc` (the one board connection), `gcode`, `text`, `machine.MachineService`. Imports only `nejedraw_common`. |
| `oracle` | The exhibition: `firebase`, `symbols`, `plotter` (sheet daemon, dry-run sheet), `macmini`, `thermal_printer`. |
| `neje_oracle` | The GUI (`blocks/gui`), the image and pattern generators (`blocks/imaging`, `blocks/patterns`) and `app` (the supervisor and the system checks). |

## Dependency rules

- `nejedraw_common` imports nothing from the other three.
- `plotter_core` imports only `nejedraw_common`.
- `neje_oracle.blocks.imaging` and `blocks.patterns` never import `oracle`.
- The GUI and `app` load `oracle` lazily, only in Oracle mode: `neje-draw` runs without it.
- `tests/test_split_boundaries.py` enforces these rules.

`public_gallery/` remains the Flutter source app. `docs/` remains the committed
GitHub Pages build output and should only change when the Flutter app or its web
contract changes.
