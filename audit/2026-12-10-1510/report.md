# UX/UI Audit — NejeDraw `neje-draw` (web, headless Chrome 1280x800) — 2026-12-10

## Executive Summary

Release verdict: **READY WITH FIXES**.

37 findings: 0 severity 4, 5 severity 3, 21 severity 2, 11 severity 1. Task success rate 4/6 (67%) of the Maestro flows. The main journey works: fresh install, set work zero, print text, including being refused first and recovering. The weak part is everything after a print has started. The three most important issues: (1) the state chip does not show the machine's state — 'OPERATOR PAUSED' after every finished print, '✕ PRINTING' in the offline style during one, still 'PRINTING' after an emergency stop; (2) pressing a print button during a print disables CHANGE PEN for the rest of that print; (3) below 1200 px wide the top bar with EMERGENCY STOP scrolls off the screen, and at 768 px the button is cut off.

All machine behaviour here comes from a fake board. Two results depend on its timing and need one check on the plotter before unattended use: recovery after an emergency stop (F-004) and resume after a pen change (F-006).

## Background & Objectives

App: `neje-draw` (`service.main_draw`, `build_page(oracle=False)`: SETUP and CREATE, no Oracle queue), commit beb29e8, branch trace-frame-and-zero-origin. Triggered by `/app-audit`. A first pass that targeted the Oracle `neje-gui` was set aside in `audit/2026-12-10-0527-oracle-partial/` and is not part of this report.

## Methodology

- **Sandbox.** An exported copy of HEAD on port 8799 with scratch data, Firebase off, LAN discovery stubbed, and a fake FluidNC board on loopback (Idle / Run / Hold / Alarm). The real board and the live GUI were never contacted.
- **Crawl.** 129 screens, 139 screenshots, each with a DOM hierarchy (bounds, text, font size, colours, computed contrast): every section at rest, menus, dialogs, tooltips, bad input, empty states, uploads, reload persistence, 1024 and 768 px widths, a print from start to finish, second print press, pen change, STOP PRINT, emergency stop, alarm and unlock, and the same actions with no board. See `screens.md`.
- **Flows.** 6 Maestro flows in `.maestro/` (CLI, headless web, ~1024x625), one fresh sandbox each. Maestro's MCP browser was unusable in this session; the crawl used Chrome DevTools directly.
- **Measurements.** `measure.py` at desktop scale plus exact DOM numbers (`measurements.json`). Where the screenshot contrast estimate and the computed style disagree, the computed style wins.
- **Review.** Five agents, one per reference file: Nielsen's 10 heuristics, UX laws, visual design / WCAG, design-system consistency against `tokens.py` / `styles.py`, flows and the five system states. 78 raw findings were merged into 37; each agent opened about 12-15 screenshots and used the hierarchies for the rest. Severity-3 findings were re-checked against the source, the DOM data or the plotter's own log; the `checked_by` field in `findings.json` says which.
- **Not covered.** Real hardware. Printing from SKETCH, TEXTURE, IMAGE, GRID, SHEET (only TEXT was printed), LOOP, pen calibration prints. The inside of the SKETCH page beyond its first view. The Oracle variant. Camera / registration (not built).

## Metrics

The previous run (2026-08-16) audited the Oracle operator GUI with 12 screens and 4 navigation flows, so the previous column is context, not a like-for-like baseline.

| Metric | Value | Previous | Δ |
|---|---|---|---|
| Task success rate | 4/6 (67%) | 4/4 (100%) | different suite |
| Avg user actions per flow | 9.3 | 5.8 | different suite |
| Time on task (automation) | navigate_workspaces 47 s, first_launch_to_first_print 58 s, blocked_print_then_recover 76 s, change_sheet_width_and_reload 46 s, emergency_stop_then_resume 241 s, delete_motif_asks_first 40 s | n/a | — |
| Findings sev 4 / 3 / 2 / 1 | 0 / 5 / 21 / 11 | 0 / 3 / 11 / 11 | +0 / +2 / +10 / +0 |
| Screens audited | 129 | 12 | first run with print, stop and offline states |
| Defect density | 0.29 per screen (0.04 sev 3) | 2.08 | not comparable |
| Errors met in flows and crawl | 2 failed flows; 1 broken state (CHANGE PEN dead after a second print press); 2 fake-board-only refusals | 0 | — |
| WCAG contrast failures (computed) | 2 classes: cyan toast 1.91:1 on 44 screens, tooltips 4.41:1 on 3 | 1 (toast DISMISS) | that one fixed |

HEART (proxies; the app has no usage analytics):

| Dimension | Proxy | Value |
|---|---|---|
| Happiness | severity-weighted findings (4/3/2/1 weights) | 68 |
| Engagement | actions in the core loop (print the current text again) | 1 press; 8 actions from a fresh install |
| Adoption | first launch to first print | passes, 58 s automated; work zero is discovered by refusal |
| Retention | state kept across reload / recovery | settings kept after reload (crawl); stopped print resumable only through CHANGE PEN |
| Task success | flow suite | 4/6 (67%) |

## Key Findings

### Severity 3 — major

**F-001 · sev 3 · H1 · screen: top bar state chip (all screens)** — The chip does not show the machine's state. After a finished print it reads 'OPERATOR PAUSED' and stays so (print_finished_toast: toast 'Uploaded SVG printed' next to a paused chip; same on idle_stop_print, penchange_final, estop_final). The text is the Oracle print-queue status (support.py:112, state.status.value), a queue neje-draw has no control for. During a print it reads '✕ PRINTING' in the grey offline style, because _STATE_MARKS (context.py:1075) has no entry for 'printing' and falls through to the offline glyph. After EMERGENCY STOP it kept '✕ PRINTING' for the 25 s observed while the board reported Hold (estop_1s, estop_machine_resume_done). Evidence: `screens/print_finished_toast.png`. Measurement: crawl_log.json chip field: 'OPERATOR PAUSED' on every capture after the first print; '✕ PRINTING' on all printing_* and estop_* captures. Recommendation: In neje-draw derive the chip from the board state plus 'a print is streaming': IDLE / PRINTING (▶, run style) / HOLD / ALARM / OFFLINE. Add 'print' to _STATE_MARKS. Keep OPERATOR PAUSED for a print that can be resumed, and say the line.

**F-002 · sev 3 · H5 · screen: CREATE print buttons + CHANGE PEN during a print** — Pressing PRINT TEXT while a print runs is refused ('A print is already running; stop it first'), but the refused call clears the GUI's print-running flag in its finally block (context.py:535-540) while the first print is still streaming. CHANGE PEN then takes the not-printing branch (context.py:1581) and only shows 'FluidNC is streaming a print; this waits until the print stops' -- no park, no dialog, for the rest of that print. Without the second press the same button parks and opens the dialog (penchange_dialog). Print buttons stay enabled during a print, so the press is easy to make; the Maestro flow made it by accident. Evidence: `screens/printing_change_pen_after_refused_9s.png`. Measurement: printing_running_5s hierarchy: PRINT TEXT enabled=true during the print; A/B across two crawl phases. Recommendation: Clear the flag only in the call that started the stream, or ask the supervisor whether a stream is active. Disable the print buttons while a print runs.

**F-003 · sev 3 · VD-RESP-1 · screen: all screens below 1200 px wide (narrow_1024_*, narrow_768_*)** — Below the 1200 px breakpoint (styles.py:163) the page scrolls as a whole and the top bar scrolls away with it: with the workspace in view there is no EMERGENCY STOP, STOP PRINT or state chip on screen (narrow_1024_create_bottom, flow_estop_resume_not_finished). The machine rail takes the full width and the whole first screen, so the workspace starts below the fold. At 768 px EMERGENCY STOP is cut off at the right edge ('EMERGEN / STOP') and STOP PRINT / CHANGE PEN wrap to two lines. Maestro's 1024 px window needed a scroll before every tap. Evidence: `screens/narrow_768_create.png`. Measurement: page content 1121 px vs 768 px visible at 1024x768; EMERGENCY STOP absent from narrow_1024_create_bottom hierarchy. Recommendation: Pin the top bar (position: sticky) at every width and stop its buttons wrapping or shrinking. Below 1200 px collapse the rail behind a button, workspace first.

**F-004 · sev 3 · ST-ERROR · screen: EMERGENCY STOP during a print and the way back** — After EMERGENCY STOP nothing on screen settles into a stopped state, and the way back differs from run to run. Crawl: toast 'Emergency stop/feed hold sent', chip still '✕ PRINTING', no PRINT FAILED dialog in 25 s; SETUP > MACHINE > RESUME then let the print finish. Maestro run: the PRINT FAILED dialog did appear; after NOT NOW, SETUP > MACHINE > RESUME > CONFIRM the print never finished in 120 s and the board sat Idle (flow_estop_resume_not_finished). The button's tooltip sends the operator to SETUP > MACHINE either way. Once the failure dialog has been dismissed, the only way to continue from the stopped line is CHANGE PEN > DONE. The red toast also covers the progress line. Evidence: `screens/estop_1s.png`. Measurement: flows-results.json: emergency_stop_then_resume failed (241 s); that run pressed PRINT TEXT and EMERGENCY STOP twice. Fake board: which outcome a real board gives is not established. Recommendation: One stopped state after an emergency stop: chip HOLD, a banner 'Stopped at line N' with RESUME and CANCEL PRINT on the screen the operator is on. Make the tooltip name that banner. Check both outcomes once on the plotter.

**F-005 · sev 3 · H9 · screen: EMERGENCY STOP and other machine actions while offline** — With the board unreachable, EMERGENCY STOP answers with the toast '[Errno 61] Connection refused' and nothing else: it does not say the stop was not delivered or what to do. Jog and SET WORK ZERO give 'Jog X 1mm F1000: [Errno 61] Connection refused'; PRINT gives 'Resolve system check before PRINT SVG: fluidnc: FluidNC Telnet offline: 127.0.0.1:23; HTTP offline ([Errno 61] Connection refused)'. Evidence: `screens/offline_estop.png`. Measurement: crawl_log.json notify on offline_estop, offline_jog, offline_set_work_zero, offline_print_text. Recommendation: Emergency stop offline: 'Stop NOT sent -- the plotter is unreachable. Cut its power if it is moving.' Other actions: 'Plotter not reachable; nothing was sent', detail behind a disclosure.

### Severity 2 — minor

**F-006 · sev 2 · H9 · screen: CHANGE PEN > DONE (resume after a pen change or a stop)** — On the fake board, DONE answered 'Resolve system check before RESUME: fluidnc: ... state Run ...; controller must be Idle for real print' and the print did not resume (penchange_done_4s, stopped_done_4s, three attempts). The code sends the pen-up move and checks for Idle straight after, with no wait in between (context.py:1609-1612, machine.py:650). On the plotter this has not been seen: logs/oracle_supervisor.log has two prints finished 'from line' on 2026-12-09 and no such refusal, so the fake board's timing is the likely cause. What is certain is the message: controller wording, no retry button, and the dialog's promise 'The print resumes from line N' already gone. Evidence: `screens/penchange_done_4s.png`. Measurement: crawl_log.json: completion message seen False on penchange_final and stopped_resume_final. Recommendation: Wait for Idle (bounded) between pen-up and the resume check. On refusal keep the dialog open with 'The plotter is still moving -- press DONE again'.

**F-007 · sev 2 · IXD-FEED · screen: STOP PRINT / CHANGE PEN with nothing printing** — STOP PRINT with no print says 'Stop requested; draining the last moves, then pen up' and turns the chip to OPERATOR PAUSED. CHANGE PEN with no print parks the head and opens a dialog saying 'No paused print to resume'. Both buttons are always enabled. The STOP PRINT tooltip says 'Pauses the current print'. Evidence: `screens/idle_stop_print.png`. Measurement: crawl_log.json notify/chip on idle_stop_print, idle_change_pen_dialog. Recommendation: Disable both when nothing is printing or paused, or answer 'Nothing is printing' and change no state. Make label and tooltip agree (PAUSE PRINT or STOP PRINT).

**F-008 · sev 2 · ST-ERROR · screen: CREATE > TEXT, text wider than the sheet** — The preview goes blank and the reason is a grey 12 px helper line, 'SVG extends to 641.6mm which exceeds the 255.0mm width limit'. PRINT TEXT stays enabled and answers 'Nothing to print yet.', which contradicts the text on screen. Evidence: `screens/create_text_too_wide.png`. Measurement: helper line 12 px, rgb(92,97,103): styled as help, not as an error. Recommendation: Error-styled message by the field: 'Text is 642 mm wide, the sheet is 255 mm. Lower the cap height or add line breaks.' Same sentence on PRINT TEXT.

**F-009 · sev 2 · H5 · screen: CREATE > TEXT > Cap height mm** — Typing -5 or 'abc' silently turns the value into 1. No message; the preview shrinks to about 22 px wide and PRINT TEXT stays enabled. Evidence: `screens/create_text_invalid_height.png`. Measurement: preview svg about 22x8 px in a 685x665 px frame. Recommendation: Mark the field invalid with its range and keep the last valid value and preview.

**F-010 · sev 2 · ST-ERROR · screen: PRINT TEXT / TRACE FRAME before work zero; rail readiness line** — A refused print first shows the progress toast 'Printing SVG...' and then the refusal, so both are on screen at once. The refusal names another command than the button pressed ('Set work zero before PRINT SVG' for PRINT TEXT, '... PRINT SHEET' for TRACE FRAME) and does not point at SET WORK ZERO. Before that, the rail only says 'Not ready', with no reason, while the print buttons look ready. Evidence: `screens/create_text_print_blocked_zero.png`. Measurement: crawl_log.json notify on create_text_print_blocked_zero, create_text_trace_frame_blocked. Recommendation: Run the checks before the progress toast. One message: 'Set work zero first (left rail)', named after the pressed button. Rail line: 'Not ready: set work zero'.

**F-011 · sev 2 · H2 · screen: messages and SETUP > MACHINE panel** — Developer wording reaches the operator: 'Uploaded SVG printed: TEXT ZZBVFNTL' for a text print, 'jog blocked while plotter is printing', 'Resolve system check before ...: fluidnc: ...'. SETUP > MACHINE shows 'MACHINE MODE [GC:G0 G54 G17 G21 G90 G94 M5 M...' (truncated G-code state), a 'BROWSER UI offline' tile while the chip says IDLE, a status line cut off with an ellipsis, and UNLOCK / RESUME enabled when there is no alarm or hold. Evidence: `screens/setup_machine.png`. Recommendation: Name prints by what the operator made ('Text printed'). Replace the modal-state string with a plain state; wrap the status line; enable UNLOCK / RESUME only in Alarm / Hold.

**F-012 · sev 2 · H2 · screen: CREATE/TEXT — Font selector** — The font menu lists file identifiers: zzBVFNTL, zzBVFONT, zzCDM_NC ... The operator cannot tell fonts apart without trying each. Evidence: `screens/create_text_font_menu.png`. Recommendation: Readable names, or each entry drawn in its own font.

**F-013 · sev 2 · H1 · screen: CREATE/TEXT — preview render and Text field** — The preview is drawn at its natural size in the top-left corner of the canvas (about 227x98 px in a 685x665 px frame), with the left stroke of the first letters cut off and no sheet outline, so neither size nor position on the sheet can be judged. The Text field shows one line of a two-line value at rest ('NEJE' while the value is NEJE / ORACLE), and when focused its label is printed over the first line (create_text_invalid_height). Evidence: `screens/create_text.png`. Measurement: preview svg bounds [239,81][466,179]; styles.py:149 sets width/height auto on the preview svg. Recommendation: Fit the preview to the canvas and draw the sheet rectangle. Let the Text field show all its lines.

**F-014 · sev 2 · DS-COL-1 · screen: progress toasts (44 screens)** — Progress toasts ('Printing SVG...', 'Checking FluidNC...', 'Sending jog X...') use Quasar's default cyan with white text: 1.91:1 against a 4.5:1 minimum. The colour is not in tokens.py. Evidence: `screens/printing_running_5s.png`. Measurement: measurements.json dom.wcag_contrast_failures: rgb(255,255,255) on rgb(49,204,236), 14 px, ratio 1.91, on 44 screens. Recommendation: Route ui.notify(color='info') through one helper with a token colour (ACCENT or neutral dark, white text).

**F-015 · sev 2 · DS-FDBK-1 · screen: toast placement (bottom centre; offline toast at top)** — Bottom-centre toasts cover the print progress line and ETA (estop_1s, printing_running_5s). The offline toast at the top overlaps STOP PRINT (toast DISMISS at x 861-950, button at x 879-976) and part of the offline banner. Refusal toasts stay until OK is pressed and follow the operator across screens. Evidence: `screens/estop_1s.png`. Measurement: offline_cold_start hierarchy bounds: DISMISS [861,22][950,54], STOP PRINT [879,3][976,36]. Recommendation: Give toasts a corner that holds no controls or progress. Close a refusal toast when the operator leaves the screen it belongs to.

**F-016 · sev 2 · DS-BTN-1 · screen: red buttons (rail, dialogs, SETUP > MACHINE, pen change)** — Red is the colour of EMERGENCY STOP and also of SET WORK ZERO (red outline, always on screen), the CONFIRM in its dialog, WRITE TO BOARD, RESTART BOARD, RESET / ABORT and DONE in the pen-change dialog (the normal way forward). DELETE is solid red on SETUP > PEN and a grey ghost button in CREATE > MOTIF. Evidence: `screens/setup_machine.png`. Recommendation: Solid red for EMERGENCY STOP and real destructive confirms only; one DELETE variant; DONE as a primary button.

**F-017 · sev 2 · NAV-1 · screen: machine rail, CREATE and SETUP > MACHINE during a print** — While a print runs no control is disabled: jog, HOME, PEN, SET WORK ZERO, CONNECT and the print buttons all look and are enabled. Each is refused only after the press, by a toast ('jog blocked while plotter is printing'). CONNECT during a print still probes the board ('Checking FluidNC... state Run'). Evidence: `screens/printing_jog_attempt.png`. Measurement: printing_running_5s hierarchy: X+, SET WORK ZERO, TRACE FRAME, PRINT TEXT all enabled=true. Recommendation: Disable what cannot run during a print, with the reason in a tooltip. Skip the probe when a stream is active.

**F-018 · sev 2 · IXD-PRED · screen: after STOP PRINT; CHANGE PEN dialog** — After STOP PRINT the only sign of a resumable print is the chip; CREATE shows no 'paused at line 560 of 1196' and no resume or cancel. Resuming lives inside CHANGE PEN: its dialog says 'The print resumes from line 560' and DONE restarts the print, a side effect of a pen-swap dialog. Evidence: `screens/stopped_change_pen_dialog.png`. Measurement: crawl_log.json dialog text on stopped_change_pen_dialog; no banner on stopped_create_text. Recommendation: A banner on the workspace after a stop: 'Paused at line 560 of 1196 -- RESUME / CANCEL PRINT'. Keep CHANGE PEN for the pen.

**F-019 · sev 2 · H5 · screen: SETUP > MACHINE > WRITE TO BOARD with nothing changed** — The confirmation reads 'Set {} on the controller and save its config file...': an empty Python dict as the list of changes, and a config write is still offered. Evidence: `screens/machine_write_to_board_dialog.png`. Measurement: crawl_log.json dialog text on machine_write_to_board_dialog; context.py:1382. Recommendation: With no changes, say so and do not offer the write. Otherwise list them as 'X accel 500 -> 800'.

**F-020 · sev 2 · ST-ERROR · screen: SETUP > MACHINE > CONNECT / READ FROM BOARD while offline** — CONNECT and READ FROM BOARD show 'Checking FluidNC...' and then nothing new: 7 s later no result toast, no retry, the same truncated status line as before. READ FROM BOARD leaves its four fields empty without a word. (SCAN LAN behaved the same, but the audit sandbox stubs LAN discovery, so that part is not evidence.) Evidence: `screens/offline_connect_7s.png`. Measurement: crawl_log.json notify empty on offline_connect_7s, offline_read_from_board_7s. Recommendation: End every attempt with a result line: 'No plotter at <address> (timed out)' and a RETRY.

**F-021 · sev 2 · H5 · screen: print buttons with nothing to print (CREATE > IMAGE / GRID / SHEET, SETUP > VERIFY, PEN profile)** — Print and save buttons are enabled with nothing behind them and answer by toast after the press: 'Nothing to print yet.', 'Choose an SVG file first', 'Name the profile before saving'. Evidence: `screens/create_grid_print_no_image.png`. Recommendation: Disable until there is something to print, with the reason beside the button.

**F-022 · sev 2 · LAW-FITTS-1 · screen: all screens (top bar, rail, tabs)** — Most controls are 31-36 px high: EMERGENCY STOP 148x31 (the shortest button in the top bar), STOP PRINT 97x33, jog keys 62x34, section tabs 32 px. Fine for a mouse (nothing clickable is under 24 px); small for a touch screen. Evidence: `screens/cold_start.png`. Measurement: measurements.json: median 37 of 43 controls per screen are 24-43 px high; 0 buttons under 24 px. Recommendation: EMERGENCY STOP and STOP PRINT at 44 px or more. Raise the rest if the GUI is used on a tablet.

**F-023 · sev 2 · LAW-MILLER-1 · screen: machine rail (every screen)** — The rail is one group of 26 controls and holds two jog pads under each other (X-/Y-/0 and an arrow pad with an unlabelled centre key). At 1280x800 its content is 932 px in a 760 px panel, so the work-zero status line and the sheet map are partly below the fold. Evidence: `screens/cold_start.png`. Measurement: measurements.json oversized_groups: 26 items (limit 9); scroll_panels content_h 932 vs visible_h 760. Recommendation: Group as Jog / Home / Pen / Zero with visible separation, label or remove the '0' and centre keys, and make the rail fit 800 px.

**F-024 · sev 2 · DS-A11Y-1 · screen: tooltips on EMERGENCY STOP, STOP PRINT, CHANGE PEN** — The tooltips that explain the safety buttons are 10 px light text on Quasar's default grey: 4.41:1 at a size that needs 4.5:1. Evidence: `screens/tooltip_emergency_stop.png`. Measurement: measurements.json dom.wcag_contrast_failures: rgb(250,250,250) on rgb(117,117,117), 10 px, 4.41, 3 screens. Recommendation: Style q-tooltip from tokens: 12 px, dark ground.

**F-025 · sev 2 · DS-FORM-1 · screen: numeric fields and uploader (SETUP > PEN, CREATE > GRID / IMAGE)** — Decimals mix comma and dot ('Pen width mm 0,3', 'Cell mm 0,8' beside dotted readouts). The file uploader is the unstyled Quasar default, a solid blue block that reads as a primary button. LOOP is a checkbox next to switches for the same kind of setting. Evidence: `screens/setup_pen.png`. Recommendation: One decimal separator, parsed both ways. A house drop zone. Switches for settings.

**F-026 · sev 2 · VD-GES-2 · screen: CREATE > MOTIF pattern bank** — Thumbnails sit above the name chips without a frame per motif, so it is unclear which drawing, name and DELETE belong together; several thumbnails show a single stroke. Evidence: `screens/create_motif.png`. Recommendation: One bordered card per motif: fitted thumbnail, name, DELETE.

### Severity 1 — cosmetic

**F-027 · sev 1 · ST-LOAD · screen: CREATE > IMAGE upload, SETUP > VERIFY upload, cold start** — No busy indicator in the preview while an upload is converted; on cold start the position reads 'X - Y -' with only a passing 'Checking FluidNC...' toast. Evidence: `screens/create_image_loaded_uploading.png`. Recommendation: Spinner in the preview while converting; 'CONNECTING' in the chip during the first check.

**F-028 · sev 1 · VD-TYPE-1 · screen: all screens (field labels, procedure text)** — Floating field labels and captions are 10 px (209 occurrences); multi-line procedure text is 12 px. Evidence: `screens/setup_pen.png`. Measurement: measurements.json _app_wide.distinct_font_sizes_px: 14 (5541), 12 (1038), 13 (288), 10 (209). Recommendation: 12 px floor for labels, 14 px for instructions.

**F-029 · sev 1 · DS-BTN-1 · screen: machine rail buttons** — HOME X / HOME ALL / HOME Y / PEN UP / PEN DOWN wrap to two lines and render 58 px high beside 34 px jog keys; six button heights app-wide. Evidence: `screens/cold_start.png`. Measurement: measurements.json _app_wide.distinct_button_heights_px: 34, 32, 58, 33, 31, 29. Recommendation: One-line labels (wider rail or shorter text); two button heights.

**F-030 · sev 1 · DS-NAV-1 · screen: top bar and section tabs** — Two tab styles for the same control (underlined accent text above, filled blue block below), and the product name DRAW is set like a tab. Evidence: `screens/create_motif.png`. Recommendation: One tab component; DRAW in a non-interactive style.

**F-031 · sev 1 · DS-BRAND-1 · screen: CREATE > SKETCH (embedded page)** — The embedded sketch page keeps the cream ground and its own text colours and button style inside the neutral grey GUI. Evidence: `screens/sketch_page.png`. Measurement: measurements.json _app_wide.distinct_text_colors: rgb(143,79,43) and rgb(111,98,89), sketch_page only. Recommendation: Share the GUI tokens with the embedded page, or record it as a deliberate exception.

**F-032 · sev 1 · VD-HIER-2 · screen: top bar and rail edges; control radii** — Left edges miss each other by 3 px (10/13, 143/146, 235/238); radii of 3 px and 4 px appear beside the 6 px token. Evidence: `screens/cold_start.png`. Measurement: measurements.json alignment_near_misses; _app_wide.distinct_control_radii. Recommendation: One inset for the top bar; map stray radii to the token.

**F-033 · sev 1 · DS-A11Y-1 · screen: machine rail, first arrow key** — The first arrow key of the jog pad carries a focus ring from page load on every screen, so it looks selected. Evidence: `screens/keyboard_focus_tab4.png`. Recommendation: No autofocus on a jog key; one focus-visible ring.

**F-034 · sev 1 · IXD-TOL · screen: top bar: STOP PRINT beside CHANGE PEN** — STOP PRINT acts on one press, 8 px from CHANGE PEN. The stop is recoverable (resume from the stopped line), so the cost of a slip is a pause. Evidence: `screens/idle_stop_print.png`. Measurement: STOP PRINT 97x33 at x 879-976, CHANGE PEN at x 984-1090. Recommendation: More distance between the two.

**F-035 · sev 1 · ST-EMPTY · screen: empty previews (CREATE > IMAGE / GRID / SHEET / TEXT), SETUP > HISTORY** — With nothing loaded the preview is a blank grey area; the hint, where there is one, is a 12 px line in the settings card. HISTORY says 'No prints yet.' and nothing else. Evidence: `screens/create_text_empty.png`. Recommendation: A centred hint with the next step inside the empty preview.

**F-036 · sev 1 · FLOW-2 · screen: first launch to first print** — The first print works (8 actions), but the operator learns about work zero by being refused; the confirmation does not say to put the pen on the sheet corner first. Evidence: `screens/rail_set_work_zero_dialog.png`. Measurement: flows-results.json: first_launch_to_first_print passed, 58 s, 8 actions; blocked_print_then_recover passed, 11 actions. Recommendation: Say the physical step in the dialog; see the readiness line in the finding on refused prints.

**F-037 · sev 1 · IXD-VIS · screen: machine rail status line** — The rail's status text is clipped at the rail edge instead of wrapping: 'Emergency stop sent; readiness cleare', 'Set work zero failed: [Errno 61] Connec'. Evidence: `screens/estop_1s.png`. Measurement: text bounds [13,443][239,461] in a rail about 222 px wide. Recommendation: Wrap the line.

### Open questions (not scored)

- **Sheet width did not visibly apply in the Maestro run.** Typing 200 into SETUP > SHEET > Field W mm and pressing Enter left the rail at '255 x 440 mm' (`flows-results.json`, change_sheet_width_and_reload). Not established whether Maestro's typing never committed the field or the rail label does not follow the field. Another setting (Draw mm/min) was kept across a reload in the crawl.
- **Which emergency-stop outcome the plotter gives** (F-004), and whether the resume refusal after a pen change can happen on it (F-006).

### Agent findings not carried over

- Low contrast on rail buttons, tabs and help text (1.5-3.8:1), reported by three agents from measure.py's screenshot estimates: the computed styles give no failure there. The only real contrast failures are the cyan toast and the tooltips.
- 'Success toast is white on pale green and unreadable': computed 6.51:1 (white on rgb(30,107,60)); the screenshot caught it mid-fade.
- 'The TEXT preview is stale': the value has two lines and the field shows one. Kept as a field/preview finding.
- 'Nothing to print yet. 2' as a text defect: the 2 is Quasar's repeat counter.
- 'Settings do not persist': Draw mm/min = 1234 was kept after a reload in the crawl (setup_pen_after_reload). The failed Maestro flow is listed under open questions.
- 'The print never resumes after a pen change' as severity 4: seen on the fake board only; the plotter's own log shows two resumed prints on 2026-12-09. Kept at severity 2.

## Recommendations

1. Fix the print-running flag (F-002): small change in `context.py:_run_print`, confirmed in code. Disable print buttons during a print in the same change (F-017).
2. Rebuild the state chip for neje-draw from the board state plus 'a print is streaming' (F-001); add the missing 'printing' mark.
3. On the plotter, once: emergency stop mid-print then both recovery paths, and CHANGE PEN > DONE mid-print (F-004, F-006). Then give a stop one state and one banner with RESUME / CANCEL PRINT (F-004, F-018).
4. Make the top bar sticky and non-wrapping at every width (F-003). This also unblocks Maestro, whose web window is 1024 px wide.
5. Rewrite the offline and refusal messages (F-005, F-010, F-011) and stop showing the progress toast before the checks pass.
6. Batch the design-system debt: one notify helper with token colours and a toast corner clear of controls (F-014, F-015, F-024); red reserved for the emergency stop (F-016); rail button heights and labels (F-022, F-023, F-029).
7. Validation in CREATE > TEXT: cap height range, too-wide text as an error, fitted preview with the sheet outline (F-008, F-009, F-013).
8. Flow suite: `flow_settings_persist` and `flow_emergency_stop_recovery` are tagged `unstable`. Both need a proof-of-action that Maestro can see; a sticky top bar and disabled print buttons would give it.
9. Tooling risk found on the way: the sandbox in `scripts/measure_gui.py` does not redirect the board address or Firebase, so it reads the real ones from `.env`, and a failed probe scans the subnet and adopts any FluidNC it finds. The audit used its own launcher for that reason.
10. Instrumentation: the app writes `operator_events.jsonl`. Adding print_started / print_finished / print_stopped / resume_refused with a reason would turn F-004 and F-006 into counts from real prints.

## Trend vs previous run

Previous: `audit/2026-08-16-1200` (Oracle operator GUI, 25 findings). Matched by hand on the shared rail, SETUP and CREATE screens: open 12, not re-checked 7, not applicable 3, fixed 1, improved 1, worse 1. New this run: 23 findings, nearly all from states the earlier runs never reached (printing, stopping, pen change, offline actions, narrow widths). Regressions of earlier fixes were not assessed: the previous file lists open findings only.

| Previous finding | Sev then | Status now | Note |
|---|---|---|---|
| H5 · SETUP/VERIFY, CREATE/IMAGE, CREATE/MOTIF | 3 | open | print buttons enabled with nothing to print; now severity 2 |
| H1 · All views (top-anchored offline toast) | 3 | open | offline toast still overlaps STOP PRINT and the banner; now severity 2 (DS-FDBK-1) |
| DS-A11Y-1 · All views (offline toast DISMISS action) | 3 | fixed | no contrast failure measured on the offline toast |
| H1 · Left rail Manual motion (all views) + top-bar  | 2 | open | 'Not ready' still gives no reason (ST-ERROR, refused prints) |
| LAW-HICK-1 · PRINT + SETUP/MACHINE (stop family) | 2 | not applicable | START / STOP SYSTEM are Oracle-only |
| LAW-FITTS-2 · All views (persistent top bar) | 2 | open | red still shared by routine actions (DS-BTN-1) |
| H9 · All views (offline toast) + SETUP/MACHINE | 2 | open | raw '[Errno 61]' text; now severity 3 for the offline emergency stop |
| H4 · SETUP/PEN, SETUP/ADVANCED, SETUP/SHEET, CREATE | 2 | open | comma decimals (DS-FORM-1) |
| H6 · CREATE/SHEET — Image folder input | 2 | not re-checked |  |
| H1 · CREATE/TEXT — preview render | 2 | open | preview still pinned top-left |
| H2 · CREATE/TEXT — Font selector | 2 | open | font file names |
| VD-COL-2 · Left rail (all views) | 2 | not re-checked |  |
| VD-TYPE-1 · SETUP/PEN, SETUP/VERIFY, CREATE/MOTIF | 2 | open | 12 px procedure text; now severity 1 |
| DS-BTN-1 · Left rail SET WORK ZERO (all views) | 2 | improved | red outline instead of a filled red button; still red |
| ST-EMPTY · CREATE/SHEET — preview status | 1 | open | blank previews |
| H2 · CREATE/IMAGE — Quality slider | 1 | not re-checked |  |
| H2 · SETUP/SHEET + SETUP/VERIFY numeric fields | 1 | not re-checked |  |
| FLOW-2 · CREATE tabs | 1 | not re-checked |  |
| LAW-MILLER-1 · CREATE/MOTIF | 1 | open | now recorded for the rail (26 controls) |
| IXD-VIS · All views (top-bar state chip) | 1 | worse | severity 1 -> 3: first run that printed, and the chip misreports every print state |
| IXD-TOL · All views (persistent top bar) | 1 | not applicable | 'Require Firebase' is Oracle-only |
| H2 · PRINT — Queue card | 1 | not applicable | queue card is Oracle-only |
| VD-GES-1 · SETUP/ADVANCED — Filters/markers rows | 1 | not re-checked |  |
| VD-HIER-2 · Left rail + CREATE/MOTIF + SETUP/PEN | 1 | open | 3 px near-misses |
| DS-COL-1 · CREATE/TEXTURE — editor toolbar | 1 | not re-checked |  |

## Appendix

- **Screen inventory:** `screens.md` (129 screens: name, how reached, files; grouped by purpose). Screenshots in `screens/`, hierarchies of the same name in `hierarchy/`. `screens/flow_estop_resume_not_finished.png` is a Maestro failure screenshot and has no hierarchy.
- **Flow results** (`flows-results.json`):

| Flow | Passed | Duration | User actions | YAML |
|---|---|---|---|---|
| navigate_workspaces | yes | 47 s | 5 | `.maestro/audit_crawl.yaml` |
| first_launch_to_first_print | yes | 58 s | 8 | `.maestro/flow_first_print.yaml` |
| blocked_print_then_recover | yes | 76 s | 11 | `.maestro/flow_blocked_print_recovery.yaml` |
| change_sheet_width_and_reload | NO | 46 s | 7 | `.maestro/flow_settings_persist.yaml` |
| emergency_stop_then_resume | NO | 241 s | 20 | `.maestro/flow_emergency_stop_recovery.yaml` |
| delete_motif_asks_first | yes | 40 s | 5 | `.maestro/flow_delete_confirmation.yaml` |

- **measurements.json summary** (1280x800 screens): font sizes px 14 (5541), 12 (1038), 13 (288), 10 (209), 24 (1), 12.6 (1); button heights px 34 (2070), 32 (1037), 58 (600), 33 (360), 31 (121), 29 (1); control radii 6px (3389), 0px (1692), 3px 0px 0px 3px (119), 0px 3px 3px 0px (119), 3px (13), 4px (10), 999px (1). Median 43 controls per screen, 37 of them 24-43 px high, none of the buttons under 24 px. Computed contrast failures: 2 classes (see Metrics).
- **Raw agent output** was merged into `findings.json`; the six claims not carried over are listed there under `dropped_agent_findings`.
