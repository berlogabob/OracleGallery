# Split plan: drawing tool out of Digital Oracle

Date: 2026-11-27. Status: draft for review.

## Decision

Split the repo into a drawing tool and the Oracle exhibition app. Do not rewrite. Stay on Python. Keep NiceGUI for now. No Rust.

The problems that cost time this year are not caused by the language or the UI framework:

- several things open FluidNC connections at once;
- each browser tab builds its own `SupervisorService`, so tabs keep separate copies of in-memory state;
- the machine code is mixed in with exhibition code: Firebase queue, symbols, sessions.

Each of these is fixed by drawing a boundary in the existing code. A rewrite would throw away 870 tests and six months of hardware calibration and still have to solve the same three problems.

## Target shape

Three packages in one repo first. Separate repos only if a second user of the drawing tool appears.

| Package | Owns | From today's code |
|---|---|---|
| `plotter_core` (machine service) | The ONLY FluidNC connection, the streaming loop, stop/pause/resume, homing, work zero, the travel and soft-limit checks, pen Z, runtime state | `blocks/fluidnc`, the machine half of `app/supervisor.py`, `blocks/gcode` (svg→gcode, estimate, pen_cal), `shared/config` (plotter settings) |
| `drawtool` (drawing app) | Image/text/texture/generative → SVG, preview, print strip, frame trace, CHANGE PEN, machine rail and setup screens | `blocks/imaging`, `blocks/text`, `blocks/patterns`, `blocks/gui` minus the Oracle screens, `shared/gui_settings` |
| `oracle` (exhibition) | Firebase queue, sessions, symbols, sheet layout, Mac mini uploader, thermal printer, ORACLE screen | `blocks/firebase`, `blocks/symbols`, `blocks/macmini`, `blocks/thermal_printer`, `blocks/plotter/daemon.py`, sheet half of the supervisor |

Dependencies point one way: `oracle → plotter_core ← drawtool`. Neither app imports the other. Today `gui/context.py`, `gui/preview.py`, `gcode/svg_gcode.py` and `gcode/dry_run.py` import Firebase or symbols code. Those are the lines to cut.

## The machine service (the part that fixes the crashes and stuck states)

- One long-lived process (or one process-wide singleton to start with) holds the single Telnet connection to the board.
- Status polling, jogs, pen moves and prints all go through one queue in that process. Nothing else opens a socket to the board.
- While a print streams, a status read is answered from the stream's own `?` reports, never from a second connection. This removes the class of problem behind the mid-stream panics (see memory note `fluidnc-one-connection-while-streaming`).
- State lives once per process: printing, paused-at-line, alarm, work offset, progress. Every tab and every app reads that same state. Today's `_STOP_PRINT` event and `spool/paused_print.json` are the first two pieces of this.
- API: plain Python calls first (`print(gcode)`, `stop()`, `pause()`, `resume()`, `home()`, `jog()`, `status()`). Add a small local HTTP API only when a second process needs it (the Oracle daemon, or a phone remote).

## Steps, in order

Each step is one PR, keeps the suite green, and leaves the machine usable.

1. **[done 9ec4ccd] Singleton supervisor.** Build one `SupervisorService` per process and hand it to every `GuiContext`, instead of one per tab. Smallest change with the biggest effect on stuck or ghost state.
2. **[done] Connection owner.** Move every board socket behind one lock and queue in `fluidnc/transport.py`. Status reads during a stream come from the stream. Add a test that a probe during a stream opens no socket.
3. **[done] Carve `plotter_core`.** Move fluidnc, gcode and the machine methods of the supervisor into `src/plotter_core/`. Leave re-export shims in the old paths for one release, so the tests and scripts keep working.
   Done as: `plotter_core.fluidnc`, `plotter_core.gcode`, and `plotter_core.machine.MachineService`, which `SupervisorService` now extends. The old `neje_oracle.blocks.fluidnc`/`gcode` paths are aliases to the same modules. Still pointing back into `neje_oracle`: `shared` (config, models, stores, logging) everywhere; `gcode/dry_run` and `gcode/svg_gcode` → `blocks.symbols` (step 4); `gcode/pen_cal` → `blocks.text.shx`.
4. **[done] Cut the Oracle imports out of the drawing path.** `svg_gcode`/`dry_run` take symbols as an argument instead of importing them. `gui/preview.py` and `gui/context.py` stop calling Firebase directly; the ORACLE screen gets its data through an `oracle` adapter.
5. **[done] Two entry points.** Keep `neje-gui` (Oracle, all screens). Add `neje-draw` (drawing tool only: CREATE, PRINT, SETUP). They share `plotter_core` and the GUI components.
   Done as: the symbol-SVG metadata reader and the SHX text engine moved into `plotter_core`; the dry-run sheet moved to the Oracle side (`blocks/plotter/dry_run.py`). `GuiContext(oracle=False)` reads no Firebase queue and forces test mode. `neje-draw` (port 8788) shows CREATE and SETUP without the sheet queue, the Firebase switch, the Next action card or the Mac mini/thermal diagnostics. `tests/test_split_boundaries.py` keeps `plotter_core` free of app imports. Run one of `neje-gui`/`neje-draw` at a time: the board-connection owner is per process.
6. **[done] Move the Oracle packages** under `src/oracle/`. Delete the shims. Update `graphify`, the launchers and RUNBOOK.
   Done as: `src/oracle/{firebase,symbols,macmini,thermal_printer,plotter}`; the old `neje_oracle.blocks.fluidnc|gcode|text` aliases are gone; entry-point names are unchanged, so the launchers need no edit. Follow-up (same day): `neje_oracle.shared` became the neutral `nejedraw_common`, so `plotter_core` imports no app package. The GUI and `app` load `oracle` lazily, and a subprocess test builds the `neje-draw` page with no `oracle` module loaded. Remaining: `nejedraw_common` still holds a few Oracle-only types (Firebase settings, symbol helpers). They are harmless there, but would have to move out if the drawing tool ever ships alone.

Steps 1–2 are worth doing even if the split stops there.

## What stays as it is

- Python, uv, NiceGUI, the house UI components and the grid rule.
- FluidNC on the TinyBee, the yaml, the Z-servo calibration.
- The test suite. It moves with the code; nothing is rewritten.

## Not in this plan

- A new UI framework. Revisit only if NiceGUI blocks something concrete (multi-user, mobile).
- Rust or a compiled sender. The stream runs at the board's speed, not the laptop's.
- The board crashes. They need the USB serial log first; that is a separate item.

## Open questions for review

- Does the drawing tool need to run without the Oracle repo, for another person or machine? If yes, step 6 becomes a separate repo.
- Should the machine service run as its own background process, so a GUI restart no longer cuts a running print? That is the strongest argument for the HTTP API in the section above.
