# Handoff 2026-12-15: GUI critique against the 2026-12-10 audit

Checked the 37 findings of `audit/2026-12-10-1510` (all marked fixed) and the Dec 13 handoff's
open list against the running neje-draw (offline, 1280x800 and 900x700, headless Chromium).

## Fixed here
- Start ring of the travel preview was cut in half at the frame's edge: the preview's viewBox now
  reaches 1.5 mm past the frame (`modes.travel_preview_svg`).
- The ring and the first pen-up line sat on the frame's top-left for every anchor; they now start
  at the anchor point (`direct_svg.anchor_offset`), and changing the anchor redraws the CREATE
  previews that show travel and have a drawing.
- Rail Feed field showed '100(' of 1000: the unit moved from the suffix into the label and the
  field takes the rest of the row.
- Page load showed 'Looking for the plotter...' under a red 'Plotter offline' toast that repeated
  the offline banner over the rail. The load-time check is quiet; CONNECT, SCAN LAN and later
  checks still end in a toast (F-020 kept).
- Uploader showed Quasar's '0.0B / 0.00%' counter; hidden.
- Crop, Cell, Detail, Gamma (IMAGE) and Cell, Despeckle, Simplify (MOTIF) re-rendered on every
  key; they now take the typing pause (Dec 13 handoff item 5).
- `print_outcome` telemetry event: finished / failed (with resume line) / refused, with the reason
  (audit recommendation 10), so F-004 and F-006 can be counted from real prints.
- `scripts/measure_gui.py` sandbox no longer reads the board address or Firebase from `.env`
  (audit recommendation 9).
- 'mm/s^2' -> 'mm/s²' on SETUP > MACHINE.

## Still open (not GUI code, or needs the plotter / a decision)
- On the plotter: emergency stop then both recovery paths (F-004), CHANGE PEN > DONE (F-006).
- F-013 remainder: no sheet rectangle in the CREATE preview; placement stays in the rail's map,
  which already turns red when the drawing leaves the canvas.
- F-032: two 6 px near-misses in the top bar, left on purpose.
- Maestro flows `flow_settings_persist` and `flow_emergency_stop_recovery` not re-run (no Maestro here).
- 4 s browser hold on IMAGE ascii at max quality (3.2 MB SVG): not addressed.
