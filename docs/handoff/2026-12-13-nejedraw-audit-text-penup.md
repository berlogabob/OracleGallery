# Handoff 2026-12-13: audit fixed, text mode and live pen-up pushed; plotter checks open

State: branch `trace-frame-and-zero-origin`, pushed, not merged to main, no pull request.
Commits of this session: 0098069 (audit fixes), 18d45b0 (audit record), d3e317b (text mode),
d483250 (live pen-up, travel refusal), ece0cd8 (typing pause), 1a91e88 (reset log, partial audit).
neje-draw is LEFT RUNNING for the operator: PID 42104, started 2026-12-10 22:55 UTC, :8788, running
the code of ece0cd8. No print is running; the last one (photo as ASCII, 160 x 120 mm) finished
2026-12-11 04:19 UTC. Restart with `uv run --no-sync neje-draw`, after reading the runtime status.
Tests: 957 passed on 2026-12-10 after the pen-up merge. The full suite was NOT re-run after the
travel-refusal and typing-pause changes: targeted tests and `ruff check` only.

## Open, in order
1. Run the full suite (`uv run --no-sync pytest`) with the operator's agreement and no print running.
2. At the plotter, all checked on the fake board only:
   - pen-up tuning: SETUP > PEN, Z tune card, PEN-UP LOWER one step at a time during a drawing;
     stop when the pen drags;
   - text mode on paper: cap height 10 mm measures 10 mm, the block matches "Text block W x H";
   - emergency stop then RESUME; STOP PRINT then RESUME FROM LINE; CHANGE PEN resume.
3. Drawing size against work zero is checked only when PRINT is pressed, after the G-code is
   built. GRID's default width (240) does not fit the operator's setup (A4, top-centre anchor,
   work zero X105: 210 mm at most). Not asked for yet: show the fit while the width is typed, or
   size the defaults from the sheet width.
4. GRID width is not written to `runtime/gui_settings.json` when changed (older than this session).
5. One preview refresh still holds the browser for about 4 s (IMAGE ascii at max is 3.2 MB of
   SVG). Crop and cell-size fields have the longer socket timeout but no typing pause.
6. Unexplained, not investigated:
   - 2026-12-10 23:38:36 UTC `fluidnc:home all` logged task_fail while "go to work zero" ran
     inside it; the board reported `Homed:Z` and the print started normally a minute later;
   - 2026-12-10 21:40 UTC `.../upload/141 not found` on an image upload, probably the page drop
     fixed in ece0cd8.
7. System check warnings on every print: GUI Acceleration 150 against the board's 135 (time
   estimates are off); cached `tinybee.json` rc_servo range is stale, re-export the snapshot.
8. Worktree `.claude/worktrees/live-pen-up` (branch `live-pen-up`, at 18d45b0) holds uncommitted
   copies of the pen-up edits, superseded by d483250. Remove it once the user agrees.
9. The sandbox that the `.maestro/` flows need on :8799 (fake board, seeded settings) is not in
   git. A copy is in `runtime/sandbox_tools/` (ignored): `start_seeded.sh`, `start_gui.sh`,
   `audit_gui.py`, `verify.py`, `crawl.py`. Decide whether it belongs under `scripts/`.
10. Carried over from `2026-12-10-nejedraw-pre-camera.md`, unchanged: registration GUI (user to
    agree the flow), automatic resume after a failed print (user decision), B1 USB transport,
    measure the rails against 255 x 440 mm, pen profile "go" feeds differ from the saved ones.

## Decisions this session
- The audit and its fixes target neje-draw. The crawl of the old neje-gui is kept as evidence
  only (`audit/2026-12-10-0527-oracle-partial`, no report).
- Pen-up is tuned by rewriting lines as they are sent, not by regenerating the file: only the
  file's most common bare `G0 Z` line, and only to a height above the drawing height and at or
  below Z0. The buttons move Top soft through the Z row's own commit path.
- The typing pause (`ui.TYPING_PAUSE`) goes only on fields that re-render on every key. Fields
  that commit on blur do not get it: Enter would read a stale value.
- `reconnect_timeout` is 30 s, which makes the socket's ping timeout 12 s.
- In text mode only SIMPLEX, TXT and MONOTXT are trusted above ASCII; the other 35 fonts refuse
  accents and Cyrillic until someone reads them by eye.

## Gotchas (only new ones)
- The repository is public. The reset log and the audit files were scanned for keys, emails and
  home paths before the push; do the same for any log, screenshot or transcript.
- NiceGUI's ping timeout is `max(reconnect_timeout * 0.4, 2)`: the default 3 s gives 2 s, and
  one long browser stall then reloads the page and loses what was typed.
- In a worktree `uv run --no-sync` makes a stray empty `.venv`; call the main tree's
  `.venv/bin/python` with `PYTHONPATH=src` there.
- `ruff format --check` fails on 8 files (lines over the formatter's width); only `ruff check`
  is clean, and the pre-commit hooks are not installed in `.git/hooks`.
- `logs/oracle_supervisor.log` has multi-line entries; filter with `grep -a '<TAB>plotter<TAB>'`.
