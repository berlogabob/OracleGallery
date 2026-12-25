# Print from the plotter's card: checks on the real plotter

Code: `src/plotter_core/fluidnc/board_print.py`, switch on SETUP > MACHINE (off by default).
Everything so far ran against `tests/fluidnc_board.py`, a simulation written from the FluidNC
4.1.1 source. Do these in order, with paper that may be wasted. Stop at the first failure and
keep `logs/` and `spool/`.

1. **Card.** SETUP > MACHINE, switch on, print a small text. It must copy, draw and say "printed".
   "No SD card": the card must be FAT32; this firmware cannot read exFAT.
2. **Big file.** Print a drawing of about 3 MB three times (stop it after a minute). Each copy must
   finish, and the board must not restart. FluidNC issue 1931 reports crashes with files of about 1 MB.
3. **Stop.** Press STOP PRINT in the middle of a long line. The plotter must end Idle, not Alarm, with
   the pen lifted. Then RESUME: no gap in the drawing, at most a few moves drawn twice.
4. **Pen change.** CHANGE PEN during a print, then DONE: it parks, and continues in the right place.
5. **Lid closed.** Start a 15 minute drawing, close the lid for 5 minutes, open it. The plotter must
   not pause, and the screen must catch up by itself.
6. **App closed.** Quit the app during a drawing and start it again. It must show the same drawing.
7. **WiFi off** on the Mac for 2 minutes during a drawing, and EMERGENCY STOP + RESUME once.
8. **Long run.** One drawing of 2 hours or more with the Mac asleep.

All passed: set `print_from_card` to `True` in `gui_settings.py` and drop "Not yet tried on the
real plotter" from the switch's text.
