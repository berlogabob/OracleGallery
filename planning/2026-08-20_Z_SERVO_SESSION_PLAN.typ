// Sources: planning/2026-08-20_Z_SERVO_SESSION_PLAN.md
// Typst docs retrieved from v0.15.1:
// docs/content/guides/page-setup.typ
// docs/content/changelog/0.12.0.typ
// docs/content/tutorial/3-advanced.typ

#let ink = rgb("#18212b")
#let muted = rgb("#5f6b76")
#let border = rgb("#cbd3da")
#let panel = rgb("#f5f7f8")
#let blue = rgb("#245c78")
#let blue-soft = rgb("#eaf2f6")
#let amber = rgb("#9a641b")
#let amber-soft = rgb("#fff5df")
#let red = rgb("#9a3f3f")
#let red-soft = rgb("#fff0ee")

#set page(
  paper: "a4",
  margin: (top: 14mm, bottom: 13mm, left: 13mm, right: 13mm),
  header: context align(right)[
    #text(font: "Avenir Next", size: 6.8pt, fill: muted, tracking: 0.08em)[
      NEJEDRAW / Z-SERVO SETUP
    ]
  ],
  footer: context align(center)[
    #text(font: "Avenir Next", size: 6.8pt, fill: muted)[
      #counter(page).display("1")
    ]
  ],
)
#set text(font: "Avenir Next", size: 8.8pt, fill: ink)
#set par(leading: 0.44em, spacing: 0.5em)
#set list(indent: 10pt, body-indent: 4pt, spacing: 2pt)
#set heading(numbering: none)

#let mono(value) = text(font: "Menlo", size: 7.4pt, fill: ink, raw(value))

#let card(title, body, tone: "normal", meta: none) = {
  let palette = if tone == "warning" {
    (red-soft, red)
  } else if tone == "attention" {
    (amber-soft, amber)
  } else if tone == "primary" {
    (blue-soft, blue)
  } else {
    (panel, border)
  }
  block(
    width: 100%,
    breakable: false,
    fill: palette.at(0),
    stroke: 0.65pt + palette.at(1),
    radius: 3pt,
    inset: (x: 8pt, y: 6.5pt),
    above: 0pt,
    below: 7pt,
  )[
    #grid(
      columns: (1fr, auto),
      gutter: 6pt,
      align: (left, top),
      text(font: "Avenir Next", size: 9.8pt, weight: "semibold", fill: ink, title),
      if meta == none { [] } else {
        text(font: "Avenir Next", size: 6.8pt, weight: "medium", fill: muted, upper(meta))
      },
    )
    #v(3.5pt)
    #body
  ]
}

#let task(action, pass) = block(breakable: false, below: 3.8pt)[
  #grid(
    columns: (10pt, 1fr),
    gutter: 4.5pt,
    align: (top, top),
    box(width: 8pt, height: 8pt, stroke: 0.7pt + blue, radius: 1pt),
    [
      #text(size: 8.2pt, weight: "medium")[#action]
      #linebreak()
      #text(size: 7.4pt, fill: muted)[#strong[Pass:] #pass]
    ],
  )
]

#let rule(content) = block(breakable: false, below: 3pt)[
  #grid(
    columns: (5pt, 1fr),
    gutter: 4pt,
    align: (top, top),
    circle(radius: 2pt, fill: blue),
    text(size: 8pt, content),
  )
]

#let page-title(label, title, note) = block(below: 8pt)[
  #text(font: "Avenir Next", size: 6.8pt, weight: "semibold", tracking: 0.12em, fill: blue)[#upper(label)]
  #v(2pt)
  #text(font: "Avenir Next", size: 17pt, weight: "semibold", fill: ink)[#title]
  #v(2pt)
  #text(size: 7.5pt, fill: muted)[#note]
  #v(4pt)
  #line(length: 100%, stroke: 0.8pt + border)
]

#let columns(left, right, reverse: false) = {
  let cells = if reverse { (right, left) } else { (left, right) }
  grid(
    columns: (1fr, 1fr),
    gutter: 10pt,
    align: (top, top),
    cells.at(0),
    cells.at(1),
  )
}

#page-title(
  "Engineering work plan · 20 August 2026",
  "Finish the Z-servo setup",
  [Agent: A1 → A2 before hardware · operator + agent: B1 → B2 → B3],
)

#columns(
  [
    #card("Completion gate", tone: "primary", meta: "Outcome")[
      Finish the horn setup, add the pen-fix position, and save a safe servo range. Work is complete only after every acceptance check passes.
    ]

    #card("Known state", tone: "attention", meta: "Resume point")[
      The 2026-08-19 session stopped during repair. Resume from #mono("reports/2026-08-19_HARDWARE_SESSION.md") → #mono("RESUME POINT").

      The horn is in the wrong position. The linkage crossed the dead position and can lock if it crosses again.
    ]

    #card("Mechanical rules", tone: "warning", meta: "Do not violate")[
      #rule([The servo arm pushes the pen holder up.])
      #rule([Bottom: arm at 90° to the servo body.])
      #rule([At bottom, the pen-holder shelf rests on the arm. This contact is the hard mechanical floor.])
      #rule([Top is Z home. Re-seat the horn so top stays about 15° from dead position.])
      #rule([Never let the arm reach 0°. The linkage can cross over and lock.])
    ]

    #card("Geometry and operating model", meta: "Design-time only")[
      Measure arm length $L$ from shaft to pen-holder contact. Let $theta$ be angle from dead position.

      #align(center)[
        #text(size: 9pt, weight: "semibold")[$h approx L dot cos(theta)$]
        #linebreak()
        #text(size: 8pt)[$Delta h = L dot (cos 15 degree - cos 90 degree) approx 0.966 L$]
      ]

      FluidNC maps pulse to Z linearly in angle. Millimetres between endpoints are approximate. Capture working positions empirically in the GUI.
    ]

    #card("Pen-fix boundary", tone: "attention", meta: "Calibration")[
      Pen-fix is about 1 mm above bottom. It clamps the pen against a calibration plate on any canvas holder. The real canvas or tissue must remain clear.
    ]

    #card("B1 · Reconnect", meta: "≈ 5 minutes")[
      #task([Run #mono("uv run python scripts/z_servo_tune.py").], [The tool connects to FluidNC.])
      #task([Let the tool try the pinned host before scanning.], [It reports a connected host.])
      #task([If the IP changed, update #mono("NEJE_PLOTTER_FLUIDNC_TELNET_HOST") in #mono(".env").], [The next run uses the new IP.])
      #task([Confirm reboot restores YAML pulses #mono("500/1750").], [The tool reports both values.])
      #task([If boot reports #mono("error:152"), send #mono("$Bye").], [The board accepts commands again.])
      #task([If recovery fails, use #mono("RESTART BOARD").], [The board accepts commands again.])
    ]

    #card("B2 · Re-seat the horn", tone: "warning", meta: "Top ≈ 15° from dead")[
      #task([Press #mono("t") to command Z0 at top.], [The shaft holds the maximum-pulse angle.])
      #task([Unscrew the horn while the shaft holds that angle.], [The horn is free from the shaft.])
      #task([Re-seat the horn with the pen at top.], [The arm is about 15° from dead position.])
      #task([Check both ends by hand.], [The arm cannot reach dead position at either end.])
      #task([Measure $L$ from shaft to contact point.], [The value is recorded in millimetres.])
      #task([Run the geometry helper with measured $L$.], [It prints the expected travel.])
    ]
  ],
  [
    #card("A1 · Add z_fix_mm", meta: "Agent · before hardware")[
      #task([Add #mono("z_fix_mm") to the settings dataclass near line 41 in #mono("src/neje_oracle/shared/gui_settings.py").], [The field sits beside #mono("z_down_mm") and #mono("z_up_mm").])
      #task([Add #mono("z_fix_mm") to the field list near line 101.], [Save and load include the field.])
      #task([Set the default near line 158 to #mono("-24.0").], [The default means bottom plus about 1 mm.])
      #task([Add the #mono("PlotterRuntimeConfig") field near line 233.], [The runtime config exposes #mono("z_fix_mm").])
      #task([Add the runtime mapping near line 344.], [GUI settings pass #mono("z_fix_mm") into the runtime config.])
      #task([Pull #mono("z_fix_mm") near line 211 in #mono("src/neje_oracle/blocks/gui/settings_io.py").], [Settings input handles all three Z positions together.])
      #task([Add the number input near lines 181–196 in #mono("src/neje_oracle/blocks/gui/workspaces/calibration.py").], [It appears beside pen-up and pen-down.])
      #task([Add #mono("SET AS PEN-FIX") near line 527 in the jog-capture panel.], [The button calls #mono("ctx.capture_z(\"z_fix_mm\")").])
      #task([Add #mono("GO TO FIX") in the same panel.], [The operator can move directly to the saved pen-fix position.])
      #task([Leave #mono("context.py") unchanged.], [Existing generic #mono("capture_z") at line 1003 handles the new key.])
      #task([Add one assert-style save/load check beside the other Z-field checks.], [#mono("z_fix_mm") round-trips without changing value.])
    ]

    #card("A2 · Extend z_servo_tune.py", meta: "No second script")[
      #task([Add #mono("arm_height_mm(L_mm, theta_deg)") using $L dot cos(theta)$.], [90° returns about zero; 15° returns about $0.966 L$.])
      #task([Add the top-to-bottom travel calculation.], [It reports $L dot (cos 15 degree - cos 90 degree)$.])
      #task([Calculate pen height for supplied #mono("L_mm") and #mono("theta_deg").], [Any test angle returns its design-time Z estimate.])
      #task([Print geometry values with the existing #mono("p") and #mono("q") actions.], [Measured $L$ gives endpoint sanity values during tuning.])
      #task([Keep trigonometry out of runtime Z mapping.], [Runtime still maps pulse to Z linearly.])
      #task([Add the exact #mono("ponytail:") comment beside the calculation.], [#mono("# ponytail: linear pulse↔Z, trig only at design time; revisit if gearbox rework needs real mm linearity") appears unchanged.])
      #task([Run #mono("graphify update .").], [Graphify exits successfully.])
    ]

    #card("Deferred work", meta: "Out of scope")[
      A gearbox rebuild may improve precision. Height compensation may help with warped or curved surfaces. Neither is part of this session.
    ]

    #card("Files to update", meta: "Session record")[
      #rule([#mono("src/neje_oracle/shared/gui_settings.py") — add #mono("z_fix_mm").])
      #rule([#mono("src/neje_oracle/blocks/gui/settings_io.py") — load #mono("z_fix_mm").])
      #rule([#mono("src/neje_oracle/blocks/gui/workspaces/calibration.py") — edit, capture, and jog to pen-fix.])
      #rule([#mono("scripts/z_servo_tune.py") — add design-time geometry output.])
      #rule([#mono("echodraw/hardware/configs/config.yaml") — save final pulse range.])
      #rule([#mono("reports/2026-08-19_HARDWARE_SESSION.md") — close resume point and record later ideas.])
      #rule([#mono(".env") — update pinned board IP only if it changed.])
    ]

    #card("References", meta: "Source of truth")[
      #rule([Working plan: #mono("planning/2026-08-20_Z_SERVO_SESSION_PLAN.md")])
      #rule([Resume record: #mono("reports/2026-08-19_HARDWARE_SESSION.md")])
      #rule([Controller config: #mono("echodraw/hardware/configs/config.yaml")])
    ]
  ],
  reverse: true,
)

#pagebreak()
#page-title("Close-out · page 2", "Save and accept the calibrated state", [Execution order: B3 → B4 → B5 → B6 · then conditional and optional checks])

#columns(
  [
    #card("B3 · Set direction and endpoints", meta: "≈ 15 minutes")[
      #task([Press #mono("b") to command #mono("Z-25").], [The pen moves down; shelf approaches arm near 90°.])
      #task([If the pen moves up, swap #mono("min_pulse_us") and #mono("max_pulse_us").], [#mono("b") moves down. Do not re-seat the horn again.])
      #task([Tune endpoints with #mono("[") #mono("]") #mono(";") and #mono("'").], [Both endpoint checks below pass.])
      #task([Check the top endpoint.], [The arm keeps a 15° margin and nothing grinds.])
      #task([Check the bottom endpoint.], [The shelf just rests on the arm at 90°.])
      #task([Listen at the bottom endpoint.], [The servo is buzz-free and does not push against the hard floor.])
      #task([If the servo buzzes, back away from the hard floor.], [The buzz stops.])
      #task([Watch HTTP after each Z move.], [There is no HTTP flicker.])
      #task([If HTTP flickers, capture #mono("$SS") through a raw socket.], [The panic state is recorded.])
      #task([Recover from panic with #mono("$Bye").], [FluidNC accepts commands again.])
    ]

    #card("Stop conditions", tone: "warning", meta: "Protect hardware")[
      Stop movement immediately if the linkage approaches 0°, the servo grinds, or the shelf is driven below its hard floor.
    ]

    #card("B4 · Save the pulse range", meta: "Controller YAML")[
      #task([Press #mono("q") and record both final pulse values.], [Both values are written down.])
      #task([Update lines 122–123 in #mono("echodraw/hardware/configs/config.yaml").], [The file contains the final pulse range.])
      #task([Update the calibration comment in the same file.], [It explains the measured setup.])
      #task([Upload with #mono("curl -T echodraw/hardware/configs/config.yaml http://<ip>/flash/TinyBee-06.yaml").], [The server returns HTTP 201.])
      #task([Reboot the board.], [FluidNC starts normally.])
      #task([Read pulse values after reboot.], [They match the saved values.])
      #task([Check boot and #mono("$H=Z").], [Neither action causes grinding.])
      #task([Commit the YAML change and update the hardware report.], [Both changes are recorded in Git.])
    ]

    #card("Saved controller gate", tone: "primary", meta: "Do not skip")[
      The previous session stopped before this step. Do not continue with temporary pulse values after tuning.
    ]

    #card("Measurements and evidence", meta: "Fill during work")[
      #grid(
        columns: (1fr, 1fr),
        gutter: 6pt,
        row-gutter: 3pt,
        [Arm length $L$: #mono("________")],
        [Estimated travel: #mono("________")],
        [Measured travel: #mono("________")],
        [Final minimum pulse: #mono("________")],
        [Final maximum pulse: #mono("________")],
        [Pen-up Z: #mono("________")],
        [Pen-down Z: #mono("________")],
        [Pen-fix Z: #mono("________")],
        [10-cycle result: #mono("________")],
      )
    ]
  ],
  [
    #card("B5 · Save three GUI positions", meta: "Fresh GUI session")[
      #task([Restart #mono("neje-gui").], [The new GUI process is ready.])
      #task([Open a fresh browser tab.], [The new tab responds to clicks. Old tabs can stop responding.])
      #task([Jog to top; press #mono("SET AS PEN-UP").], [The GUI stores the top/home value.])
      #task([Jog to drawing position; press #mono("SET AS PEN-DOWN").], [The GUI stores the drawing value.])
      #task([Jog to about 1 mm above bottom; press #mono("SET AS PEN-FIX").], [The GUI stores the pen-fix value.])
      #task([Save settings and reload.], [All three values persist.])
    ]

    #card("Stale values", tone: "warning", meta: "Reject")[
      Do not reuse the old #mono("-7/-2") values. Capture all three positions again after the mechanical repair.
    ]

    #card("Pen-fix clamp check", tone: "attention", meta: "Canvas stays clear")[
      #task([Put the calibration plate on one canvas holder.], [The plate covers the clamp point; real canvas stays clear.])
      #task([Press #mono("GO TO FIX").], [The pen clamps against the plate without touching the canvas.])
    ]

    #card("B6 · Acceptance checks", tone: "primary", meta: "Required")[
      #task([Run 10 pen-up/down cycles from the GUI.], [All 10 finish without grinding, crashes, or HTTP flicker.])
      #task([Run #mono("$H=Z").], [Z stops at top.])
      #task([Press #mono("t") to command Z0.], [The pen moves up to top.])
      #task([Compare measured travel with the geometry estimate.], [Values are close enough for endpoint tuning.])
      #task([Test the pen-fix clamp again.], [The plate is clamped and the canvas remains untouched.])
    ]

    #card("Conditional follow-up", meta: "Only if needed")[
      #task([If lift remains weak, weaken the pen spring.], [The servo lifts the pen without strain. The hardware report already lists this fix.])
      #task([If crashes continue, open a separate FluidNC task.], [The task records the v4.0.3 #mono("rc_servo") and LEDC suspicion.])
    ]

    #card("Optional live check", meta: "Only if time remains")[
      #task([Test #mono("STOP PRINT") once during a live draw.], [Commit #mono("75869e7") stops the draw before the current row finishes.])
    ]

    #card("Final completion gate", tone: "warning", meta: "Sign off")[
      #rule([Top/home keeps about 15° from dead position.])
      #rule([Bottom is near 90° and buzz-free.])
      #rule([Saved pulses survive reboot.])
      #rule([Pen-up, pen-down, and pen-fix survive reload.])
      #rule([Ten GUI cycles and the pen-fix clamp test pass.])
    ]
  ],
)
