# Oracle Gallery

Local exhibition system for TouchDesigner session folders, Firebase publication, a read-only Flutter Web receipt gallery, and FluidNC plotter output.

## Architecture

- Oracle Mac mini: runs TouchDesigner and the lightweight uploader agent only.
- MacBook operator station: runs `neje-gui`, the main supervisor for plotter control, system checks, logs, layout, scale, and test generation. For drawing without the exhibition, run `neje-draw` (port 8788) instead — one GUI at a time.
- Firebase: stores public session documents, public SVG/TXT/QR assets, and real user print jobs.
- Flutter Web: static GitHub Pages app at `https://berlogabob.github.io/OracleGallery/`, read-only against Firestore.
- Plotter/FluidNC: controlled locally from `neje-gui`; output is blocked until system checks pass, work zero is set, and FluidNC is Idle.

## EchoDraw

EchoDraw (by Andrey Dyakov) and Neje Oracle are now one project. EchoDraw contributed the NEJE→FluidNC hardware documentation and the real-time generative vision. Curated content lives in `echodraw/` (see `echodraw/README.md`); photo archives and vendored libraries remain in the [original repo](https://github.com/berlogabob/echodraw-project).

Machine geometry source of truth: [echodraw/hardware/GEOMETRY.md](echodraw/hardware/GEOMETRY.md).

- **Module 1 — Hardware/FluidNC plotter:** superseded by the working plotter stack here; hardware docs, FluidNC config, pen-holder designs and BOM are in `echodraw/hardware/` and `echodraw/bom/`.
- **Module 2 — Generative core** (p5.js pattern generator): live, embedded as the `SKETCH` mode of the operator GUI's `CREATE` screen. Webcam/ML-driven generation is still a roadmap item. See "Pattern generator, line text, and image-to-line-art" below.
- **Module 3 — Flutter wrapper:** covered by the existing `public_gallery/` Flutter app.

## Pattern generator, line text, and image-to-line-art

The generative/drawing features live on the operator GUI's `CREATE` screen as modes of one canvas — `SKETCH · TEXTURE · IMAGE · TEXT · SHEET · GRID · QR · MOTIF` — all printing through a single strip (one `REFRESH PREVIEW`, one `PRINT`, one time estimate):

- **Pattern generator (`SKETCH` mode)** — an embedded p5.js sketch (`echodraw/generative-core/web/sketch.js`) with a 15-generator library (`circles`, `waves`, `gridwalk`, `flowfield`, `mondrian`, `tribal`, `circuit`, `motiftile`, `isolines`, `text`, `weave`, `bank`, `ribbon`, `bloom`, `vine`), each a seeded `(rng, params) -> shapes[]` function. Up to 5 layers can be stacked, each with its own generator, density, scale, mix, and optional mask. The canvas size is not fixed: it is the operator's sheet minus the direct-SVG origin, fetched at startup. The sketch runs in an iframe (`/generative/index.html`) filling the canvas; the strip's `PRINT SKETCH` reads the frame on screen and sends it to the plotter. A `Stream to plotter` switch can auto-print each new frame on an interval — arming it opens a gate that estimates the current frame's plot time and requires an explicit `ARM STREAM`, because streaming draws real ink unattended.
- **Import motif from picture (`MOTIF` mode)** — upload a photo, crop to one motif with four percentage inputs, watch it trace live, and save it into the pattern bank. `src/neje_oracle/blocks/patterns/ingest.py` crops (PIL), traces through the existing imaging modes, despeckles, simplifies (Douglas-Peucker) and normalizes to a unit box; `bank.save_motif()` sanitizes the name, avoids collisions, and refuses to keep a file that will not load back. Defaults are `contour` at **1 band** — more bands trace an inner and an outer loop per stroke, so the motif comes back double-lined. Turn **autocontrast off** for fabric photos: on, it stretches weave texture into ink. `USE IN SKETCH` saves the motif and jumps to `SKETCH` with the bank already refreshed.
- **Pattern bank** — `assets/patterns/` is a folder of single-stroke SVG motifs. Drop one in and it joins the bank on the next sketch reload; no code change, no restart. Motifs are normalized to a unit box (`src/neje_oracle/blocks/patterns/bank.py`) and served with the canvas size by `GET /api/patterns/bank`. They merge into the sketch's motif registry, so `tribal` and `motiftile` pick them up too. The per-layer **mix** slider is the predictability dial: at 0 the `bank` generator tiles bank motifs round-robin and the field is identical for every seed; at 100 every cell is a randomly rotated procedural motif; in between it is a seeded per-cell coin flip on a shared grid.
- **Line text (`TEXT` mode)** — single-stroke SHX engraving fonts (`src/plotter_core/text/shx.py`, font files in `assets/fonts/shx/*.SHX`) rendered as one pen pass per letter, no fill. Pick a font, cap height, max width and alignment, type multi-line text, see a live preview with a stroke/time estimate and the size of the text block, then `PRINT TEXT` on the strip sends it through the direct-SVG print path. The text and its settings are kept across reloads. Lines longer than the max width wrap at a space. A character the font cannot draw is swapped for a look-alike (curly quotes, long dashes) or refused by name with the fonts that can draw it; accents and Cyrillic draw in `SIMPLEX`, `TXT` and `MONOTXT`, the first three in the font menu.
- **QR code (`QR` mode)** — type a link or any text and it is generated as a scannable QR code drawn in single-pen strokes (`src/neje_oracle/blocks/imaging/qr.py`). Each horizontal run of dark modules is one zigzag stroke hatched under the pen width and inset half a nib, so modules stay apart on paper. Knobs: size (code edge to edge), style, frame, error correction L/M/Q/H, and quiet zone. Styles: `Solid squares`, `Round dots`, `Rounded bars`, `Circuit (connected)`, `Square rings`, `Herringbone lines`; frames: none, double line, ruler ticks (outside the quiet zone). Every style keeps the finder and alignment squares solid, inks the centre of each dark module and leaves the centre of each light one bare, which is all a scanner samples; `tests/test_qr.py` decodes every style and frame with zxing. **Double exposure** draws IMAGE's picture (or one dropped here) through the code in a line-art mode (`flow`, `hatch`, `spiral`…): the picture is clipped out of the function patterns and out of a `Core size` square at each light module's centre, and dark modules shrink to the same core, so the picture shows everywhere the scanner does not look. Core 0.6 is the tested default; smaller shows more picture and scans less reliably. A code too small for the pen is refused with the smallest size that works. `PRINT QR` on the strip sends it.
- **Image → line art (`IMAGE` mode)** — upload a raster image (`src/neje_oracle/blocks/imaging/modes.py`) and convert it to single-pen polylines in one of nineteen modes: `trace` (follows the drawing's own strokes and fills bold ones to weight — for line art), `flow` (streamlines that wrap around form; best for photographs; `Dash mm` breaks streamlines into directional dashes), `crosshatch` (four layered angles), `hatch` (parallel lines only where dark; `Detail` = line spacing mm), `halftone` (dot size by darkness, shortest plot), `dither` (Floyd-Steinberg, highest fidelity/longest plot), `contour` (threshold-band outlines; `Detail` = band count), `spiral` (one wobbling spiral from the centre — fewest pen lifts of any mode; `Cell mm` is the gap between loops, and `Pen lifts` at 0 draws it as one unbroken line), `wave` (rows rippling wider and faster with darkness; `Orientation` flips rows horizontal/vertical and `One line` joins them into a single stroke), `stipple` (density-weighted dots, chained within rows so pen lifts don't dominate), `squiggle` (one continuous meandering line, rows packing tighter where the image is dark), or one of the eight in `src/neje_oracle/blocks/imaging/art/`: `tsp` (stipple points joined into one travelling-salesman line), `ridgeline` (rows pushed up by darkness with hidden lines removed — the Unknown Pleasures look), `edges` (pencil-sketch outlines where brightness changes; best on photos), `hilbert` (one blocky space-filling curve, finer where dark), `ascii` (single-stroke characters chosen by measured ink), `truchet` (quarter-arc maze tiles, more arcs where dark), `rings` (halftone of hollow concentric circles), or `lowpoly` (jittered triangle facets, each hatched to its tone). `Cell mm` sets sampling resolution, `Gamma`/`Invert` adjust tone mapping. A `Pen lifts` slider caps how many pen lifts a plot may spend (slider at max = no limit): nearby strokes beyond the budget are joined with short connector lines, trading fidelity for plot time. Grid pitch is floored by the pen width, since a lattice finer than the nib fills in solid and detail finer than half a nib cannot print. The preview shows stroke/segment counts and an estimated plot time before `PRINT IMAGE` sends it to the plotter.

## Session Contract

TouchDesigner writes one folder per visitor:

```text
sessions_raw/<session_id>/
  <session_id>_plotter.svg
  <session_id>_receipt.txt
  READY
```

Current reference package shape:

```text
assets/sessions/20260505_155503/
```

Use `20260505_155503` as the latest known-good local example when validating copied Mac mini output. Older local session folders are temporary data: delete them only after the same `session_id` exists in Firestore and `sessions/<session_id>/artwork.svg` exists in Firebase Storage.

Generated fake user sessions use the same public-safe package shape, plus `metadata.json` with `origin=test_macbook`. Local filler material can also be generated as session-like folders with `origin=filler_macbook`; filler packages are local only and intentionally have `uploadToFirebase=false`.

Ignored by the public pipeline:

```text
*_visitor.png
*.wav
transcripts
raw audio
```

The uploader publishes only:

```text
sessions/<session_id>/artwork.svg
sessions/<session_id>/artwork_raw.svg
sessions/<session_id>/receipt.txt
sessions/<session_id>/qr.png
sessions/<session_id>/manifest.json
```

QR deep link:

```text
https://berlogabob.github.io/OracleGallery/#/session/<session_id>
```

Firestore distinguishes the route and image:

- `sessionUrl`: receipt page deep link.
- `qrUrl`: backward-compatible receipt page deep link.
- `qrImageUrl`: Firebase Storage URL for `qr.png`.
- `assetUrls.qr`: same QR PNG Storage URL.

Origin fields used by the operator GUI and debug views:

- `origin=real_macmini`: real TouchDesigner visitor session from the Mac mini.
- `origin=test_macbook`: generated test session from the MacBook GUI.
- `origin=test_macmini`: generated test session from a Mac mini test mode, if enabled later.
- `origin=filler_macbook`: local filler/base symbol used to fill empty cells.
- `tags`: searchable/filterable labels such as `real`, `test`, `generated`, `macmini`, `macbook`, `filler`.

## Quick Start

Install dependencies from the repo root:

```bash
uv sync --extra dev
cd public_gallery && flutter pub get
```

Start the main operator GUI:

```bash
uv run neje-gui
```

Double-click launcher:

```text
start_oracle_gui.command
```

Mac mini launcher:

```text
assets/sessions/START_ORACLE_UPLOADER.command
```

The Mac mini launcher should be the only operator action on the TouchDesigner computer. It starts the uploader agent; generation and plotter control stay in the MacBook GUI.

## Firebase

Project:

```text
oraclegallery
```

Required environment values for Python services:

```bash
NEJE_FIREBASE_PROJECT_ID=oraclegallery
NEJE_FIREBASE_STORAGE_BUCKET=oraclegallery.firebasestorage.app
NEJE_FIREBASE_CREDENTIALS=/absolute/path/to/serviceAccountKey.json
NEJE_GALLERY_BASE_URL=https://berlogabob.github.io/OracleGallery
```

Flutter uses the web config in `public_gallery/lib/firebase_config.dart`. The public app does not use Firebase Auth, does not use Firebase Storage SDK, and never writes to Firebase.

## Main Commands

Run all Python checks:

```bash
uv run python -m py_compile src/neje_oracle/*.py
uv run pytest
```

Run Flutter checks:

```bash
cd public_gallery
flutter analyze
flutter build web --base-href /OracleGallery/
```

Build GitHub Pages output into root `docs/`:

```bash
./scripts/build_gallery_docs.sh
```

Deploy is manual by pushing `main`; GitHub Pages serves from `main` branch `/docs`.

## Project Folder Map

- `src/neje_oracle/`: Python uploader, GUI supervisor, plotter daemon, FluidNC transport, SVG/G-code logic.
- `public_gallery/`: Flutter source for the read-only public gallery.
- `docs/`: built Flutter Web output served by GitHub Pages.
- `planning/`: running debt/audit tracker (`GRAPH_DEBT_TRACKER.md`); see "Documentation map" below.
- `assets/symbols/`: canonical 8 base SVG symbols and scale config.
- `assets/sessions/`: Mac mini uploader launcher plus optional ignored local session examples. `20260505_155503` is the current reference package shape.
- `firebase/`: Firestore/Storage rules and indexes.
- `archive/`: old briefs, screenshots, and conversation exports.
- `runtime/`, `spool/`, `sessions_public/`, logs, caches, audio, and zip files are local generated data and are ignored.
- `assets/generated_filler_sessions/`: optional local filler packages with session-folder shape; ignored.

## Entry Points & Launchers

**Active entry points** (see `[project.scripts]` in `pyproject.toml`):
- `neje-gui` → MacBook operator GUI (Oracle exhibition: sheet queue, Firebase, everything)
- `neje-draw` → the drawing tool alone, port 8788: CREATE and SETUP, no queue or Firebase. Run one of the two GUIs at a time; each owns the board connection.
- `neje-uploader-agent` → Mac mini uploader
- `neje-generate-sessions` → Generate test sessions
- `neje-thermal-autoprint` → Thermal printer control
- `neje-normalize-firebase-sessions` → Firebase normalization

**Code layout** (drawing-tool split, `planning/2026-11-27_DRAWING_TOOL_SPLIT_PLAN.md`): `src/plotter_core` is the machine (FluidNC, G-code, text, `MachineService`); `src/oracle` is the exhibition (Firebase, symbols, sheet daemon, Mac mini, thermal printer); `src/neje_oracle` holds the shared settings and the GUI. `plotter_core` imports neither app (`tests/test_split_boundaries.py`).

**Removed in Phase 1:**
- ~~`neje-uploader`~~ → Use `neje-uploader-agent` instead
- ~~`neje-plotter`~~ → Runs embedded in GUI, not standalone

## Operating Modes

One switch in the top bar: **Require Firebase**. It replaces the old `TEST`/`EXHIBITION`
profile pair, which differed only in whether a run requires the Firebase queue — both drew
real ink.

- **On** (exhibition): real uploader/session queue; a run will not start without Firebase.
- **Off** (local-only): fake sessions and direct uploaded SVG prints, no queue required.
- Either way, real G-code reaches FluidNC only after system checks pass, work zero is set, and FluidNC is Idle. `GENERATE G-CODE` (`SETUP` → `VERIFY`) remains the non-printing diagnostic path.

Drawing stops automatically after each sheet. Replace material, then start the next sheet from the machine rail's next-action button. `EMERGENCY STOP` sends FluidNC feed hold `!` and disables print, but it is not a replacement for a physical emergency stop.
The GUI motion-speed controls write XY feed rates as G-code `F` values in mm/min. Acceleration is controlled by the saved FluidNC controller settings, not by inline print G-code.

## Documentation map

Day-to-day start/operate docs:
- `README.md` — this file: what the system is, architecture, quick start, entry points.
- `RUNBOOK.md` — operator/developer checklist: setup, launchers, GUI walkthrough, Firebase setup and deploy, smoke tests, troubleshooting.
- `MACOS_LAUNCHERS.md` — packaging/distributing the Mac mini uploader as a double-click `.app`/ZIP over WhatsApp.
- `assets/sessions/README_MACMINI_UPLOADER.md` — what ships inside the Mac mini uploader pack itself.
- `FIREBASE_SETUP.md` — folded into `RUNBOOK.md` §9 (Firebase Setup and Deploy).

Subsystem/module docs:
- `src/neje_oracle/blocks/README.md` — modular-monolith block architecture and import/dependency rules.
- `public_gallery/README.md` — Flutter Web public gallery: responsibilities, build, routes.
- `echodraw/README.md` — what's curated from the original EchoDraw project and where it lives.
- `echodraw/hardware/README.md` / `echodraw/hardware/GEOMETRY.md` — NEJE hardware spec; GEOMETRY.md is the single source of truth for machine dimensions.
- `echodraw/generative-core/README.md` — link to the author's p5.js pattern-sketch collection (more generator examples beyond the ones wired into the GUI).
- `echodraw/docs/explanatory-note.md` — original EchoDraw project explanatory note (background/vision, Jan 2026).
- `ESP32-BTN_Printer/README.md` — ESP32 button + thermal printer firmware: wiring, protocols, discovery, receipt JSON contract.
- `ESP32-BTN_Printer/TouchDesigner/README.md` — the TouchDesigner button-bridge project file and local test flow.

Evidence and reports (hardware acceptance / test records — historical by design, not living docs):
- `reports/THERMAL_PRINTER_ACCEPTANCE.md` — thermal receipt printer acceptance record with measured/verified results.
- `reports/MACMINI_UPLOADER_REPORT.md` — Mac mini uploader packaging test report and pass/fail procedure.
- `reports/PROJECT_REPORT.md` — draft scaffold for the course final report (subject mapping, placeholders for photos/evidence).
- `audit/2026-08-05-1008/report.md` + `screens.md` — UX/UI audit of the operator GUI (baseline findings and screen inventory).
- `planning/GRAPH_DEBT_TRACKER.md` — running log of graphify-driven codebase-debt and declutter work, round by round.

Reference/archive (not operational docs):
- `archive/README.md` — index of historical briefing material, not part of the runnable system.
- `assets/README.md` — index of narrative/design-system/wireframe source documents.
- `assets/WebsiteWireframe/Oracle_website_wireframe/uploads/oracle_wireframe_brief.md` — content/structure brief for the public website wireframes.
- `CLAUDE.md` — Claude Code / graphify tooling instructions for this repo (not user-facing).

If a doc above looks stale when you read it, prefer verifying against the code (`pyproject.toml`, the actual source file) over trusting the doc — and fix or remove it rather than letting it linger.
