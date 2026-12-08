# 2026-08-20 — finish the Z-servo setup (horn re-seat, trig geometry, pen-fix position)

## Context

The 2026-08-19 session paused mid-repair (`reports/2026-08-19_HARDWARE_SESSION.md`, RESUME POINT). The horn is bolted wrong and the linkage crossed top-dead-center mid-session. New requirements from the operator:

- **Mechanics**: servo arm pushes the pen holder up. Arm at **90° to the servo body = bottom** (the pen holder's shelf rests on the arm — hard mechanical floor, can't go below). **Top = home**, set by re-seating the horn, and must sit at **~15° from the dead position** (never 0° — over-center lockup, the exact failure from last session).
- **Z travel is trigonometric**: pen height ≈ `L·cos(θ)` (θ from the dead position, L = arm length). Travel top→bottom = `L·(cos 15° − cos 90°) ≈ 0.966·L`. FluidNC maps pulse→Z linearly in angle, so mm are only approximate between endpoints — fine, because all working positions are captured empirically in the GUI.
- **New pen-fixation position**: ~1 mm above bottom, used to clamp the pen against a calibration plate on any canvas holder without touching the real canvas/tissue. Must be GUI-tunable exactly like pen-up/pen-down.
- Future (out of scope, note only): gearbox rebuild for precision + height compensation for warped/curved surfaces.

## Part A — software prep (agent, do before the hardware session)

### A1. `z_fix_mm` setting — mirror the existing z_up/z_down pattern
- `src/neje_oracle/shared/gui_settings.py`: add `z_fix_mm` next to `z_down_mm`/`z_up_mm` (dataclass field L41, field list L101, defaults L158 → default `-24.0` = bottom + 1, runtime-config mapping L344, and the `PlotterRuntimeConfig` counterpart at L233).
- `src/neje_oracle/blocks/gui/settings_io.py` (~L211): pull `z_fix_mm` alongside the other two.
- `src/neje_oracle/blocks/gui/workspaces/calibration.py`: number input next to z_up/z_down (~L181–196), and in the jog-capture panel (~L527) add **SET AS PEN-FIX** using the existing generic `ctx.capture_z("z_fix_mm")` (context.py L1003 — no change needed there) plus a **GO TO FIX** jog button so the operator can drive to it for clamping.
- One assert-style check that `z_fix_mm` round-trips through settings save/load, in the same place the other z fields are tested.

### A2. Arm geometry helper (tiny)
- One function `arm_height_mm(L_mm, theta_deg)` = `L·cos(θ)` + travel calc, in `scripts/z_servo_tune.py` (printed on `p`/`q`) or a 20-line `scripts/z_arm_geometry.py` with a `__main__` assert. Purpose: given measured arm length, print expected travel and the Z value for any angle — sanity numbers for endpoint tuning and the future gearbox rework. No runtime trig mapping — positions are captured empirically. `# ponytail: linear pulse↔Z, trig only at design time; revisit if gearbox rework needs real mm linearity`.
- Run `graphify update .` after code changes.

## Part B — hardware session (operator + agent)

### B1. Reconnect (5 min)
- `uv run python scripts/z_servo_tune.py` — tries pinned host, then scans; update `NEJE_PLOTTER_FLUIDNC_TELNET_HOST` in `.env` if the IP moved. Reboot restores yaml pulses (500/1750). If error:152 boot → `$Bye` / RESTART BOARD.

### B2. Re-seat the horn: top = home at ~15° from dead center
- Command **Z0 (top, `t`)** so the shaft holds the max-pulse angle.
- Unscrew the horn, re-seat so the arm sits **~15° off the dead position** with the pen at top. Verify by hand the arm can never reach dead center at either end.
- Measure arm length L (shaft → pen-holder contact); run the geometry helper to get expected travel.

### B3. Direction + endpoints (15 min)
- `b` (Z-25) must move pen **down** until the shelf lands on the arm at ~90°. If direction is inverted: swap min/max_pulse_us — do not re-seat again.
- Tune with `[` `]` `;` `'`: top = 15°-margin position (no grinding), bottom = shelf just seated at 90° (servo not straining against the hard stop — back off until buzz-free).
- Watch for the crash signature (HTTP flicker after Z moves); on panic grab `$SS` via raw socket, recover with `$Bye`.

### B4. Persist (the step never reached last time)
- `q` prints final pulses → edit `echodraw/hardware/configs/config.yaml` L122–123 + the calibration comment; `curl -T echodraw/hardware/configs/config.yaml http://<ip>/flash/TinyBee-06.yaml` (expect 201).
- **Verify across a reboot**: pulses match, no grind on boot or `$H=Z`. Commit yaml + report update.

### B5. Capture the three positions in the GUI
- Restart `neje-gui`, **fresh browser tab** (stale tab = dead clicks).
- Jog and capture: **SET AS PEN-UP** (top/home), **SET AS PEN-DOWN**, then jog ~1 mm above bottom and **SET AS PEN-FIX**. Save settings. (Old −7/−2 are stale twice over.)
- Test GO TO FIX with the calibration plate on one canvas holder: pen clamps against the plate, canvas untouched.

### B6. Acceptance
- 10× pen up/down cycles from the GUI: no grinding, no crash, no HTTP flicker. `$H=Z` lands at top.
- If lift stays marginal → weaken the pen spring (report's hardware to-do).
- If crashes persist → FluidNC v4.0.3 rc_servo/LEDC suspicion, separate task.

## If time permits
- One live STOP PRINT mid-draw confirmation of `75869e7`.

## Files touched
- `src/neje_oracle/shared/gui_settings.py`, `src/neje_oracle/blocks/gui/settings_io.py`, `src/neje_oracle/blocks/gui/workspaces/calibration.py` — `z_fix_mm` (Part A1)
- `scripts/z_servo_tune.py` or new `scripts/z_arm_geometry.py` — trig helper (A2)
- `echodraw/hardware/configs/config.yaml` — final pulse range (B4)
- `reports/2026-08-19_HARDWARE_SESSION.md` — close the resume point; note the future gearbox/warp-compensation idea
- `.env` — re-pin board IP if changed

## Verification
- `z_fix_mm` round-trips through settings save/load; GUI shows and captures it like the other two.
- Pulse values survive a board reboot; direction Z0 = up.
- Geometry helper's predicted travel roughly matches the tuned endpoints.
- Pen-fix clamp test on the calibration plate leaves the canvas untouched; 10-cycle run clean.
