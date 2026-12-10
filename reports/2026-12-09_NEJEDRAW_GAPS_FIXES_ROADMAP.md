# NejeDraw: gaps, fixes and roadmap (2026-12-09)

This report covers neje-draw only: the drawing GUI on port 8788, `plotter_core` (machine, transport, gcode) and `nejedraw_common`. The Oracle exhibition code is out of scope.

Sources:
- Today's session: five board panics, one lost-ok stall, and a 2 h 26 min resumed print that finished cleanly.
- A whole-repo audit by four parallel reviewers. Findings marked **(checked)** were re-read in the code.
- Public docs of LightBurn, Rayforge, xTool, vpype and FluidNC. Links at the end.

Load assumed: one operator, one plotter (FluidNC v4.1.1 on a TinyBee, telnet over WiFi), prints of 2+ hours that sometimes run unattended.

---

## Part 1: Known problems, how to fix them, and why

Ordered by what they cost: a ruined print first, then annoyance. Each has a fix sized to the problem and a reason taken from evidence.

### A. Costs a print or the paper

| # | Problem | Where | Fix (how) | Why this fix |
|---|---|---|---|---|
| A1 | **The page goes stale after any "Connection lost" (checked).** Every per-tab timer is cancelled on the first socket drop, even when the page reconnects. That kills status refresh, position, progress and the stream tick. | `ui.py:303` `client.on_disconnect(... timer.cancel())` | Use `client.on_delete` instead. | NiceGUI 3.x docs for `on_disconnect`: *"Updated in version 3.0.0: The handler is also called when a client reconnects."* `on_delete` fires only after the reconnect timeout runs out. One word. This is very likely the "stale tab clicks do nothing" problem saved in memory. |
| A2 | **The pen stays down after a failed print (checked).** STOP lifts the pen. An exception, such as a WiFi timeout, does not. | `machine.py:477-498` | Add `if resumable: self.pen_up_fluidnc()` after saving the ERROR state, wrapped in its own try. | The board finishes its buffered moves and then sits idle with Z down. Unattended, the ink soaks through and can ruin the nib. The STOP path already does this; the error path is just inconsistent. |
| A3 | **A frame trace erases the resume point (checked).** "frame home" is sent through `print_gcode_file` without `should_stop`, so it counts as resumable. When it finishes, it unlinks `paused_print.json`. | `context.py:658`, `machine.py:400` | Pass `should_stop=lambda: self._frame_stop`, or add an explicit `resumable=False` argument. | Pause, then trace the frame: the resume point is gone. Being explicit beats inferring "resumable" from a missing callback. |
| A4 | **Double PRINT, or PRINT in two tabs, starts two jobs.** | `ui.py:581`, `context.py:481` | Add a non-blocking `threading.Lock` in `MachineService`, held from preflight to the end of the stream. A second press is refused with a message. Disable the button while it is held. | Preflight passes twice because streaming only starts after G-code is built. A short job gets drawn twice. For a long job, the second press fails and writes ERROR/FAILED over the live print. |
| A5 | **The settings file is written in place (checked).** | `settings_io.py:90` (`write_text`), load at `:35` | Write to `path.with_suffix(".tmp")`, then `os.replace()`. `daemon.py:974` already does this. On load, fall back to the last good copy or the defaults, and log it. | A crash mid-write leaves truncated JSON. `json.loads` raises at startup and the GUI won't start. `os.replace` is atomic on POSIX. |
| A6 | **A SQLite error kills the print.** `record_progress` commits on every ok, with no try. | `machine.py:415-438` | Wrap it in try/except. Write at most once a second, always keeping the last acked line in memory. | "database is locked" or a full disk is unrelated to the plotter, yet it closes the socket mid-print. Progress is a nice-to-have; the stream is not. |
| A7 | **Lost-ok recovery treats Hold and Alarm as silence.** | `transport.py:737-747` | `Hold` keeps waiting like `Run`. `Alarm` fails immediately with the alarm code. Count oks after a resend: if the original ok arrives late, swallow one extra. | An E-STOP feed hold longer than 10 s fails the stream with a misleading "no reply". An alarm is misdiagnosed. A late ok makes the stream one line ahead, so the progress and pause point are off by one. GRBL status words are `Idle/Run/Hold/Jog/Alarm/Door/Check/Home/Sleep`. |
| A8 | **Saving the lost-ok trace can crash the recovery (checked).** The deque is iterated while the GUI thread appends to it. | `transport.py:63-67` | Loop over `list(self.trace)` and catch `Exception`. | A `RuntimeError: deque mutated during iteration` would fail the print at exactly the moment the resend was saving it. |
| A9 | **Resume skips the travel check.** | `machine.py:574-598` | Call `_travel_block(resumed_gcode)` before `_stream_gcode`. Refuse to resume when the work offset can't be read. | If work zero is moved during a pause, the result is a soft-limit Alarm mid-print instead of a refusal up front. |
| A10 | **A STOP pressed before streaming starts is thrown away.** | `machine.py:401` | Clear `_STOP_PRINT` at the start of each print entry point, before SVG generation. | Building the SVG takes seconds. A STOP pressed in that window is cleared, and the print starts anyway. |

### B. Board stability (today's main pain)

| # | Problem | Fix (how) | Why |
|---|---|---|---|
| B1 | **WiFi/telnet is the only link.** 13 prints since May died on "Timed out waiting for ok". | Add a USB serial transport (`/dev/cu.usbserial-*`, 115200) behind the same `send()` interface. Use it whenever the cable is plugged in, and keep telnet as the fallback. | All three production tools treat USB as the primary link. FluidNC's wiki says the serial port gets messages before WiFi is up, and that the ESP32 cannot drop the USB link. Forum users report WiFi being "too spotty", and the lost-ok recovery is only a patch. |
| B2 | **Panics into the fallback config.** 5 today, correlated with extra connections. | (done) Idle polling is off. Next: block jog and print while the board reports `board: None`, and show a red banner with a RESTART BOARD button. | Today the operator has to notice error:152 and recover by hand. The GUI already detects the fallback; it just doesn't act on it. |
| B3 | **Acceleration falls back to 135 after a reboot** (GUI says 150). | Write it to `config.yaml` on the board (`$Config/Filename` and `$CD`, edit, upload) instead of a runtime `$` setting. Or compare it on connect and warn. | A runtime setting lasts only until reboot, so every panic silently changes the motion. |
| B4 | **One panic writes 6 `$CD` dump files.** | Dump once per boot, keyed on the board's uptime or a reset count. | That is noise on disk, and it opens extra connections to a board that is already fragile. |
| B5 | **The streaming tick (GENERATIVE) re-checks the board every 3 s per tab.** | Use one app-level tick, gated by `stream_interval_seconds`, that turns streaming off on the first refusal. | It is the same pattern as the idle poll that panicked the board: a new probe and subnet scan when offline, plus a sticky notice each time. |

### C. GUI freezes and multi-tab state

| # | Problem | Fix (how) | Why |
|---|---|---|---|
| C1 | **IMAGE and MOTIF still render inside the GUI process.** `build_motif_svg`, crop/filter, `image_to_polylines`, and the SVG and travel previews run on the event loop or in `io_bound` threads. | Route them through `cpu_pool()` / `run.cpu_bound` like GRID. Compute the footprint bbox in the worker too. | Today we measured a 19.7 s server stall from GIL starvation. GRID went to 0.56 s after moving to processes. While a render runs, STOP and E-STOP clicks wait in line. |
| C2 | **Each tab has its own `GuiSettings`, and image state is shared process-wide.** | One `GuiSettings` per process, like `shared_supervisor`. `STATE`/`SHEET_STATE`/`MOTIF_STATE` move to per-context dicts. | An old tab saves stale Z pulses over freshly tuned ones, so the pen goes to the wrong depth. Tab A can print tab B's picture. |
| C3 | **Frame trace STOP is per tab.** | In `_stream_gcode`, stop on `_STOP_PRINT.is_set() or caller_stop()`. | STOP from a remote viewer doesn't stop a looping trace. |

### D. Validation and hygiene

| # | Problem | Fix | Why |
|---|---|---|---|
| D1 | Feeds and sizes accept 0, negatives and NaN, which produces `G1 F0`/`Fnan`. | Clamp them to positive finite values in `load_gui_settings`, the same way `_repair_z_pulses` does. | The board rejects the line mid-job. |
| D2 | Board travel has no upper bound (connection.py:85 has only `min=1`). | Cap it at the physical bed size (constant) in `write_controller_settings`. | Typing 3000 instead of 300 is adopted as the canvas, and travel checks then pass drawings past the bed. |
| D3 | Resume doesn't restore the pen on M3/M5 machines. | Replay the last pen command after the XY travel. | Rest of the stroke is drawn in the air. Servo default, so low priority. |
| D4 | mypy: 5 errors (`connection.py:85` and one more file). | Fix the types. | The type checker is only useful if it's green. |
| D5 | `operator_events.jsonl` and the supervisor log grow forever, and the jsonl is tracked in git. | Rotate at 5 MB and untrack the jsonl. | Disk use and log-view refresh time keep growing. |
| D6 | Dead or duplicate code: `capture_z` (no callers), `$#` parsing twice in `machine.py`, `_sendable_line` duplicating `transport._should_send_line`. | Mark and hide per the disposition rule, then delete. | Fixes land in one copy only. |
| D7 | Untested: "ok lost twice", late ok, Hold during stream, pen-up after failure, `client_timer` reconnect, two tabs. | One test each, using the existing `_ScriptedBoard`. | These are the riskiest branches, and none of them are tested. |

**Status (2026-12-10, committed on `trace-frame-and-zero-origin`, 924 tests):**
- **Fixed, with tests:** A1–A10, B3, B4, B5, C1–C3 and D1–D7, plus Tier 1 #1–#3, Tier 2 #7, and the first half of Tier 2 #6. B2 is closed without code (see below).
- **Open:** B1 (USB, needs the cable), the Tier 3 #9 GUI (waiting on the flow below), and the second half of Tier 2 #6 (automatic unattended resume, which needs your decision).
- **Needs you at the machine:** measure the rails against 255 × 440 mm, and watch the header X/Y/Z during the next real print.
- **D5:** the supervisor log and `operator_events.jsonl` now rotate at 5 MB into a `.1` file. The jsonl is untracked and in `.gitignore` (`6b6c722`).
- **Tier 2 #6 (resume after a disconnect), first half:** a failed print that saved a resume point now opens a "PRINT FAILED, RESUME FROM LINE N" dialog. That replaces CHANGE PEN, park and DONE. Resume still runs the full preflight. Fully automatic resume when unattended is not built: it moves the machine with nobody watching, so it needs your decision.
- **B3 and Tier 2 #8 (acceleration part):** WRITE TO BOARD already saves acceleration into the board's config file. The missing piece was noticing a mismatch. On connect, the GUI now takes on the acceleration the board actually runs, uses it for estimates, and says so. A full `$CD` comparison against the backup is not built.
- **Tier 1 #3 (presets), with a bug found and fixed:** pen profiles already held pen width, feeds and dwell. Their Z was stored as millimetres, which every save re-derives from the servo pulses, so switching pens silently kept the old depth. Every saved profile carried `z_down_mm: -25`, the servo's end stop; had it ever worked, a pen switch would have driven the pen into that stop. Profiles now store the drawing depth and pen-load pulses (`z_bottom_soft_us`, `z_load_us`). A depth past the bottom stop is refused. Old millimetre values are dropped on load, and your tuned depth is untouched until you save a profile again. Paper size and anchor in presets are not built.
- **Tier 2 #7 (job history) is done:** SETUP › HISTORY lists recent prints newest first, with their outcome and failure reason, and marks resumed prints. REPRINT is offered whenever the drawing is still in the spool. It was checked on the real GUI against today's data.
- **D3:** resume on an M3/M5 pen lifts with M5, travels, then repeats the pen command that was in force.
- **C2:** one `GuiSettings` per process (`shared_gui_settings()`). A pull writes only the fields whose widgets this tab changed, so a stale tab can't overwrite another tab's tuning. The image `STATE` stays process-wide on purpose: with one operator, every tab shows the same picture.
- **C1 checked on the real GUI:** IMAGE tsp at max quality with an 80% crop rendered with a worst server stall of 0.024 s and no "Connection lost". The fix is one `support.off_gil()` helper for the trace, sheet, crop, photo filter, motif and estimate.
- **Tier 1 #1 (path ordering) is done:** `pathops.order_strokes` does nearest-first ordering with flipping, and joins strokes whose ends are within 0.1 mm. It runs on every direct-SVG print and on the preview. On 041235.png at 150 mm, pen-up travel fell from 4.29 to 1.31 m (hatch), 6.32 to 1.84 m (stipple) and 12.48 to 3.80 m (contour); rings was already ordered (5.12 to 4.97 m). 100k strokes take 0.76 s.
- **Tier 1 #2 is mostly covered:** the preview already showed travel lines and a travel figure; they now match the print's order.
- **A7 is done:** after a resend, a second ok arriving within 1 s is swallowed, because nothing else is in flight at that point. Before this, the late ok was taken as the next line's ok. The test fails without the fix.
- **D6 (disposition):** DELETE `capture_z` (grep: no caller in src, tests or strings; `capture_z_us` replaced it). MERGE the two `$#` G54 parsers into `machine._g54_offset`. MARK `estimate._sendable_line` / `transport._should_send_line`: identical two-liners, but merging would make `gcode` import the transport layer, so both stay, each pointing at the other.
- **B2, closed without code:** in the fallback config the board refuses every move with error:152. `_enrich_fluidnc_error` turns that into "press RESTART BOARD", the button is in SETUP › MACHINE, and the system check self-heals before a print. A proactive banner would need idle polling, which is what panicked the board.
- **D7:** ok lost twice, late ok, Hold, Alarm, pen-up after a failure and two tabs are now tested. `client_timer` across a reconnect is checked live only.
- **Verified 2026-12-10:** full suite 921 passed. neje-draw was restarted with all fixes live, and HISTORY and PEN render on the real GUI with no errors in the log.
- **D2 is done:** the config backup from 2026-12-09 shows the board running X 255 mm and Y 440 mm with soft limits on. Writing a travel more than 10% over the last value the board reported is now refused, so 3000 typed for 300 never becomes the canvas; a real enlargement goes in steps. To confirm: measure the rails once against 255 × 440.
- **Tier 3 #9, maths:** `nejedraw_common/registration.py` holds `register_two_points`, a similarity transform as one complex multiply plus an offset. It reports scale and rotation so a mis-jogged mark is visible, and refuses marks less than 10 mm apart. 3 tests. **Proposed flow, to agree before building the GUI:** SETUP › SHEET › "Register to marks". Jog to the first mark and press SET A, jog to the second and press SET B. The drawing's A and B default to its left-bottom and right-bottom corners. The panel shows the rotation in degrees and the scale in %, and refuses if the scale is off by more than 2%. The print path then applies the transform after `anchor_offset`, and the transform clears when the sheet changes.

**Next:** B1 (USB) is the largest structural fix left, and the one that removes the cause of the lost oks and panics instead of surviving them.

---

## Part 2: Comparison with production tools

| Feature | LightBurn | Rayforge (OSS, Python) | xTool Creative Space / Studio | NejeDraw today |
|---|---|---|---|---|
| Camera overlay | Lens wizard, then alignment. Automatic AprilTag alignment since 2.1. A head-mounted camera stitches its overlay while jogging. | USB camera alignment, fisheye correction, background tracing | Dual camera (16 MP overview plus close-range, about 0.2 mm) | **None.** Hidden sheet X/Y fields are reserved for it |
| Automatic material detection | No | No | Material outline detection. Fails when the material touches the edge, is transparent, or covers the calibration targets | No |
| Job origin | "Start from" plus 9-point job origin | Not checked | Placed on the camera view | Work zero plus 9-point anchor. **Parity** |
| Framing | Frame button | Not checked | Yes | Frame trace with loop. **Parity** |
| Preview and time | Simulated time; their docs call it approximate | Simulation | Yes | Planner-replay estimate. **Strength** |
| Path ordering | Cut Planner (order, direction, nearest) | Not checked | Not checked | Only inside some modes. **Gap** |
| Presets | Material Library | Material settings | AI material recognition from a photo, plus thickness | Materials (thickness) plus pen profiles. **Partial** |
| Repeat and nesting | Array | Not checked | Batch Fill and Smart Nesting onto detected objects | GRID. **Partial** |
| Register to marks already on the paper | Print & Cut | No | By camera | **No** |
| Generated art | No | AI SVG from text | AI image tools | 25+ art modes. **Strength** |
| Recovery | Not checked | Not checked | Not checked | Resume from line, lost-ok recovery. **Strength** |
| Link | USB first | USB first | USB or WiFi | Telnet over WiFi only. **Weakest** |

Pen-plotter tools also matter here: these are laser tools, and pen plotting has its own standard pipeline. vpype (`linemerge → linesort → reloop → linesimplify`) is the reference:
- **linemerge** joins strokes whose ends touch.
- **linesort** orders strokes and flips them to minimize pen-up travel.
- **reloop** randomizes where closed loops start, so the pen-down blob doesn't line up.
- **linesimplify** drops points the pen can't show.

---

## Part 3: New features list

The order is by value over cost. Each one gets the existing code it builds on, and the reason.

### Tier 1: cheap, used on every print

1. **Global path optimization (merge, sort, flip, reloop)** for every drawing before G-code generation.
   - **How:** Do a greedy nearest-endpoint sort with flipping over the polylines, using a numpy KD-tree-free grid bucket so it stays fast for 100k strokes. Run linemerge first with a 0.1 mm tolerance. Skip `CONTINUOUS_MODES` (already ordered). Write the vpype algorithm ourselves rather than adding vpype, which pulls in shapely, click and more.
   - **Why:** LightBurn's Cut Planner and vpype's linesort exist for this. Pen-up travel is pure waste, and the planner ETA shows the gain at once.
2. **Pen-up travel in the preview** (dashed), with a "travel X m / draw Y m" figure.
   - **How:** `travel_preview_svg` already exists; add the totals.
   - **Why:** vpype's `--pen-up` and LightBurn's preview both show this. It makes item 1's gain visible.
3. **Material/pen presets that set everything:** pen, draw and travel feed, Z down pulse, paper size and anchor in one named preset.
   - **How:** Extend `materials.py` and `pen_profiles.py` into one preset record.
   - **Why:** This is what LightBurn's Material Library does. Today a paper change means 4–5 separate edits.
4. **Block jog and print while the board is in its fallback config** (B2), with a RESTART BOARD button on the banner.

### Tier 2: reliability that production tools take for granted

5. **USB serial transport** with WiFi as the fallback (B1).
6. **Auto-resume after a disconnect.** When a print fails on a connection error and the board comes back Idle with the same work offset, offer "Resume from line N" in one click, or automatically when unattended mode is on.
   - **How:** The pause point (`acked - 20`) and `resume_paused_print` already exist.
7. **Job history.** Each print gets a row with file, mode, settings, start and end, outcome, lines and the lost-ok count, so you can reprint with the same settings in one click.
   - **How:** `plot_jobs` rows already exist; this adds a view and a "reprint" button.
8. **Board config guard.** On connect, compare the board's `$CD` against the saved backup (`logs/fluidnc_backup/`) and show the differences. This catches the acceleration falling back to 135 (B3).

### Tier 3: two-point registration, the first brick of the camera work

9. **Register to marks.** Jog to two marks already on the paper and press "this is A", "this is B". The drawing is rotated, scaled and moved onto them.
   - **How:** A similarity transform from two point pairs (4 numbers), applied in `anchor_offset` / direct_svg as a rotation plus offset.
   - **Why:** It needs no camera. It does what LightBurn's Print & Cut does, it lets you continue on a pre-printed or re-mounted sheet, and the same transform code is what the camera feeds later.

### Tier 4: camera (OpenCV, no ML yet)

A pen plotter is easier than a laser. The paper is flat and at a fixed height, so a single planar homography from pixels to machine mm is exact. LightBurn users struggle with alignment drifting with material height; we don't have that variable.

10. **Fixed overhead USB camera plus lens calibration**, using a ChArUco board and `cv2.calibrateCamera`. This is the same step as LightBurn's lens wizard and Rayforge's fisheye calibration.
11. **Self-alignment by drawing markers.** The plotter draws four ArUco/AprilTag markers at known machine coordinates. `cv2.aruco.detectMarkers` finds them, then `cv2.findHomography` (RANSAC). This is what LightBurn 2.1's auto-alignment does, but the pen draws its own targets, so there's nothing to print or place.
12. **Camera background in the canvas map.** The warped camera picture goes behind the canvas map, with the drawing footprint on top, so you place art on what you see.
    - **How:** `canvas_map_svg` already draws the canvas, zero and footprint; add an `<image>` layer.
13. **Paper detection.** The largest four-sided contour sets the canvas size and anchor automatically, filling the hidden sheet X/Y fields. Lessons from xTool's support notes: warn when the paper touches the frame edge or covers a marker, and allow manual override.

### Tier 5: ML tracking

14. **Registration check after a pause.** Before resuming, photograph the paper, match it against the last photo or the drawing (feature matching or ECC alignment), and refuse or correct if the sheet moved. This makes the existing resume self-checking.
15. **Continue on an existing drawing.** Detect strokes already on the paper and offset or fill around them (a semantic or edge mask, then subtract it from the canvas).
16. **Progress by vision.** Compare the camera view to the expected plotted-so-far to detect a dry pen or a skipped stroke. A small model, or simply ink-density differences per region.

**Skipped on purpose:** laser-only features (power ramps, overscan, kerf and air assist), a full vector editor (the art modes plus SVG import cover it), and AI text-to-SVG.

---

## Sources

- NiceGUI `Client.on_disconnect` docstring (installed 3.15.0): fires on reconnect since 3.0.0.
- LightBurn:
  - [camera alignment 2.1](https://docs.lightburnsoftware.com/2.1/Reference/Cameras/Alignment/)
  - [head-mounted camera](https://docs.lightburnsoftware.com/2.1/Reference/Cameras/HeadMountedCamera/)
  - [coordinates and origin](https://docs.lightburnsoftware.com/2.1/Reference/CoordinatesOrigin/)
  - [framing](https://docs.lightburnsoftware.com/2.0/GetStarted/FramingBeginner/)
  - [optimization settings](https://docs.lightburnsoftware.com/2.0/Reference/OptimizationSettings/)
  - [job optimization](https://docs.lightburnsoftware.com/2.1/Collections/JobOptimization/)
  - [forum: alignment drifts with material height](https://forum.lightburnsoftware.com/t/camera-alignment-always-off-1-5-mm-sideways-or-1-2-cm-away-alignment-at-different-material-heights/193276.md)
- [Thunder Laser: LightBurn time estimates](https://www.thunderlaserusa.com/knowledge/improving-job-time-estimates-in-lightburn-s-preview)
- Rayforge: [PyPI](https://pypi.org/project/rayforge/), [SourceForge](https://sourceforge.net/mirror/rayforge/), [LinuxLinks](https://www.linuxlinks.com/rayforge-laser-cutters-engravers-tool/)
- xTool:
  - [P3 Auto Mode FAQs](https://support.xtool.com/article/2747)
  - [AI Material Recognition](https://support.xtool.com/article/3835)
  - [Batch Fill](https://support.xtool.com/article/2542)
  - [P2 introduction](https://xtool.zendesk.com/hc/en-us/articles/14189477580055-P2-Product-Introduction)
  - [All3DP on the P3](https://all3dp.com/4/xtool-unveils-p3-an-ai-powered-larger-faster-laser-tool-for-pro-creators/)
- vpype: [CLI reference](https://vpype.readthedocs.io/en/latest/reference.html), [cookbook](https://vpype.readthedocs.io/en/latest/cookbook.html), [PyPI](https://pypi.org/project/vpype/)
- FluidNC:
  - [Serial port usage](https://github-wiki-see.page/m/Longus/FluidNC/wiki/Serial-Port-Usage)
  - [V1E forum: web interface unreliability](https://forum.v1e.com/t/the-unreliability-of-the-web-interface-on-the-fluidic-controller/44662)
  - [V1E forum: best USB software](https://forum.v1e.com/t/best-direct-usb-connect-software-for-lr4/53928)
- OpenCV: [ArUco detection tutorial](https://docs.opencv.org/3.4.3/d5/dae/tutorial_aruco_detection.html)

**Not checked:**
- Rayforge's own docs; the sources were mirrors and listings.
- LightBurn's exact Print & Cut steps.
- Audit findings without the (checked) mark come from reviewers and were not re-read.
- No USB cable test on this TinyBee.
