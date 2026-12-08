# 2026-08-20: Finish the Z servo setup

## Goal

Finish the horn setup, add the pen-fix position, and save a safe servo range.

The work is complete when all acceptance checks pass.

## Known state

The 2026-08-19 session stopped during repair. See `reports/2026-08-19_HARDWARE_SESSION.md`, section `RESUME POINT`.

The horn is in the wrong position. The linkage crossed the dead position during the last session.

The dead position is the point where the linkage can cross over and lock.

### Mechanical rules

- The servo arm pushes the pen holder up.
- The bottom position puts the arm at 90° to the servo body.
- At the bottom, the pen-holder shelf rests on the arm.
- Shelf-to-arm contact is a hard mechanical floor. The holder cannot move lower.
- The top position is Z home.
- Re-seat the horn so the top is about 15° from the dead position.
- The arm must never reach 0°. The 0° position can lock the linkage.

### Z geometry

Let `L` be the arm length. Measure from the shaft to the pen-holder contact point.

Let `θ` be the angle from the dead position.

Pen height is approximately `L·cos(θ)`.

Top-to-bottom travel is `L·(cos 15° - cos 90°)`, or about `0.966·L`.

FluidNC maps pulse to Z linearly in angle. Millimetres between the endpoints are only approximate.

The approximation is acceptable. The operator captures each working position in the GUI.

### New pen-fix position

The pen-fix position is about 1 mm above the bottom position.

Pen-fix clamps the pen against a calibration plate on any canvas holder.

The real canvas or tissue must not touch the pen during pen-fix setup.

The GUI must tune and save pen-fix like pen-up and pen-down.

### Later work

A gearbox rebuild may improve precision. Height compensation may help with warped or curved surfaces.

The gearbox rebuild and height compensation are outside this session.

## Part A: Software preparation

Actor: agent. Finish Part A before the hardware session.

### A1. Add the `z_fix_mm` setting

Follow the existing `z_up_mm` and `z_down_mm` pattern.

- [ ] Add `z_fix_mm` to the settings dataclass near line 41 in `src/neje_oracle/shared/gui_settings.py`.
  Done when the field sits beside `z_down_mm` and `z_up_mm`.
- [ ] Add `z_fix_mm` to the field list near line 101.
  Done when save and load include the field.
- [ ] Set the default near line 158 to `-24.0`.
  Done when the default is bottom plus 1 mm.
- [ ] Add the `PlotterRuntimeConfig` field near line 233.
  Done when the runtime config exposes `z_fix_mm`.
- [ ] Add the runtime mapping near line 344.
  Done when GUI settings pass `z_fix_mm` into the runtime config.
- [ ] Pull `z_fix_mm` near line 211 in `src/neje_oracle/blocks/gui/settings_io.py`.
  Done when settings input handles all three Z positions together.
- [ ] Add a number input near lines 181-196 in `src/neje_oracle/blocks/gui/workspaces/calibration.py`.
  Done when the input appears beside pen-up and pen-down.
- [ ] Add `SET AS PEN-FIX` near line 527 in the jog-capture panel.
  Done when the button calls `ctx.capture_z("z_fix_mm")`.
- [ ] Add a `GO TO FIX` jog button in the same panel.
  Done when the operator can move directly to the saved pen-fix position.
- [ ] Leave `context.py` unchanged.
  Done when the existing generic `capture_z` at line 1003 handles the new key.
- [ ] Add one assert-style save/load check beside the other Z-field checks.
  Done when `z_fix_mm` round-trips without changing its value.

### A2. Add the arm geometry helper

Use `scripts/z_servo_tune.py`. Do not create a second tuning script.

- [ ] Add `arm_height_mm(L_mm, theta_deg)` using `L·cos(θ)`.
  Done when 90° returns approximately zero and 15° returns approximately `0.966·L`.
- [ ] Add the top-to-bottom travel calculation.
  Done when the calculation reports `L·(cos 15° - cos 90°)`.
- [ ] Calculate pen height for a supplied `L_mm` and `theta_deg`.
  Done when any test angle returns its design-time Z estimate.
- [ ] Print the geometry values with the existing `p` and `q` actions.
  Done when measured `L` produces endpoint sanity values during tuning.
- [ ] Keep trigonometry out of runtime Z mapping.
  Done when runtime still maps pulse to Z linearly.
- [ ] Add the exact comment below at the design-time calculation:
  `# ponytail: linear pulse↔Z, trig only at design time; revisit if gearbox rework needs real mm linearity`
  Done when the exact comment appears beside the calculation.
- [ ] Run `graphify update .` after the code changes.
  Done when Graphify exits successfully.

## Part B: Hardware session

Actors: operator and agent.

### B1. Reconnect, about 5 minutes

- [ ] Run `uv run python scripts/z_servo_tune.py`.
  Done when the tool connects to FluidNC.
- [ ] Let `z_servo_tune.py` try the pinned host before scanning the network.
  Done when `z_servo_tune.py` reports a connected host.
- [ ] If the IP changed, update `NEJE_PLOTTER_FLUIDNC_TELNET_HOST` in `.env`.
  Done when the next run uses the new IP.
- [ ] Confirm a reboot restores the YAML pulses `500/1750`.
  Done when the tool reports those pulse values.
- [ ] If boot reports `error:152`, send `$Bye` first.
  Done when the board accepts commands again.
- [ ] If `$Bye` does not recover the board, use `RESTART BOARD`.
  Done when the board accepts commands again.

### B2. Re-seat the horn

The top position is home. The top must stay about 15° from the dead position.

- [ ] Press `t` to command Z0 at the top position.
  Done when the shaft holds the maximum-pulse angle.
- [ ] Unscrew the horn while the shaft holds the maximum-pulse angle.
  Done when the horn is free from the shaft.
- [ ] Re-seat the horn with the pen at the top.
  Done when the arm is about 15° from the dead position.
- [ ] Check both ends by hand.
  Done when the arm cannot reach the dead position at either end.
- [ ] Measure arm length `L` from shaft to pen-holder contact.
  Done when the value is recorded in millimetres.
- [ ] Run the geometry helper with measured `L`.
  Done when the helper prints the expected travel.

### B3. Set direction and endpoints, about 15 minutes

- [ ] Press `b` to command Z-25.
  Done when the pen moves down and the shelf approaches the arm at about 90°.
- [ ] If the pen moves up, swap `min_pulse_us` and `max_pulse_us`.
  Done when `b` moves the pen down. Do not re-seat the horn again.
- [ ] Tune the endpoints with `[`, `]`, `;`, and `'`.
  Done when both endpoint checks below pass.
- [ ] Check the top endpoint.
  Done when the arm keeps a 15° margin and nothing grinds.
- [ ] Check the bottom endpoint.
  Done when the shelf just rests on the arm at 90°.
- [ ] Listen at the bottom endpoint.
  Done when the servo is buzz-free and does not push against the hard floor.
- [ ] If the servo buzzes, back away from the hard floor.
  Done when the buzz stops.
- [ ] Watch HTTP after each Z move.
  Done when there is no HTTP flicker.
- [ ] If HTTP flickers, capture `$SS` through a raw socket.
  Done when the panic state is recorded.
- [ ] Recover from a panic with `$Bye`.
  Done when FluidNC accepts commands again.

### B4. Save the pulse range

The previous session stopped before saving the pulse range.

- [ ] Press `q` and record the final pulse values.
  Done when both values are written down.
- [ ] Update lines 122-123 in `echodraw/hardware/configs/config.yaml`.
  Done when the file contains the final pulse range.
- [ ] Update the calibration comment in the same file.
  Done when the comment explains the measured setup.
- [ ] Upload the file with `curl -T echodraw/hardware/configs/config.yaml http://<ip>/flash/TinyBee-06.yaml`.
  Done when the server returns HTTP 201.
- [ ] Reboot the board.
  Done when FluidNC starts normally.
- [ ] Read the pulse values after reboot.
  Done when the rebooted values match the saved values.
- [ ] Check boot and `$H=Z`.
  Done when neither action causes grinding.
- [ ] Commit the YAML change and update the hardware report.
  Done when both changes are recorded in Git.

### B5. Save the three GUI positions

- [ ] Restart `neje-gui`.
  Done when the new GUI process is ready.
- [ ] Open a fresh browser tab.
  Done when the new tab responds to clicks. Old tabs can stop responding.
- [ ] Jog to the top and press `SET AS PEN-UP`.
  Done when the GUI stores the top or home value.
- [ ] Jog to the drawing position and press `SET AS PEN-DOWN`.
  Done when the GUI stores the pen-down value.
- [ ] Jog to about 1 mm above bottom and press `SET AS PEN-FIX`.
  Done when the GUI stores the pen-fix value.
- [ ] Save the settings.
  Done when a reload preserves all three values.

The old `-7/-2` values are stale. Do not reuse these values.

- [ ] Put the calibration plate on one canvas holder.
  Done when the plate covers the clamp point and the real canvas stays clear.
- [ ] Press `GO TO FIX`.
  Done when the pen clamps against the plate without touching the canvas.

### B6. Acceptance checks

- [ ] Run 10 pen-up and pen-down cycles from the GUI.
  Done when all 10 cycles finish without grinding, crashes, or HTTP flicker.
- [ ] Run `$H=Z`.
  Done when Z stops at the top position.
- [ ] Press `t` to command Z0.
  Done when the pen moves up to the top position.
- [ ] Compare measured travel with the geometry estimate.
  Done when the values are close enough for endpoint tuning.
- [ ] Test the pen-fix clamp again.
  Done when the plate is clamped and the canvas remains untouched.

- [ ] If lift remains weak, weaken the pen spring.
  Done when the servo lifts the pen without strain. The hardware report already lists this fix.
- [ ] If crashes continue, open a separate FluidNC task.
  Done when the task records the v4.0.3 `rc_servo` and LEDC suspicion.

## Optional check

- [ ] If time remains, test `STOP PRINT` once during a live draw.
  Done when commit `75869e7` stops the draw before the current row finishes.

## Files changed during the session

- `src/neje_oracle/shared/gui_settings.py`: add `z_fix_mm`.
- `src/neje_oracle/blocks/gui/settings_io.py`: load `z_fix_mm`.
- `src/neje_oracle/blocks/gui/workspaces/calibration.py`: edit and capture `z_fix_mm`.
- `scripts/z_servo_tune.py`: add design-time arm geometry output.
- `echodraw/hardware/configs/config.yaml`: save the final pulse range.
- `reports/2026-08-19_HARDWARE_SESSION.md`: close the resume point and record future ideas.
- `.env`: update the pinned board IP only if the IP changed.
