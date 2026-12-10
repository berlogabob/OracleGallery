# Handoff 2026-12-10: pre-camera phase done, 924 tests green

State: branch `trace-frame-and-zero-origin`, commits 6b6c722..6d885b8 (not merged to main).
neje-draw stopped at session end (2026-12-10 ~05:20, plotter paused); start with `uv run neje-draw` on :8788.
Status table: `reports/2026-12-09_NEJEDRAW_GAPS_FIXES_ROADMAP.md` (Part 1 status block).

## Open, in order
1. Registration GUI (Tier 3 #9): user to agree the flow in the report (SET A / SET B,
   scale refused beyond 2 %), then build it in SETUP > SHEET using
   `nejedraw_common/registration.py`, applied after `anchor_offset` in direct_svg.
2. Tier 2 #6 second half: automatic unattended resume after a failed print -- user decision.
3. B1 USB serial transport: needs the cable on the TinyBee; largest remaining fix.
4. At the machine: measure rails vs 255 x 440 mm; watch header X/Y/Z move during next print.
5. Pen profile "go": live feeds (draw 1000 / travel 4000 / Z 1500) differ from saved; user
   to SAVE AS PROFILE or re-apply.
6. Board evidence (`logs/fluidnc_resets/*`, `logs/fluidnc_backup/*`) was committed by the session-end script in ce5bc04.

## Decisions this session
- Pen profiles store depth as pulses (`z_bottom_soft_us`, `z_load_us`); old mm Z keys are
  dropped on load (they were the -25 placeholder and never survived a save).
- Board travel writes refused when > 10 % above the last value the board reported (D2).
- B2 closed without code: error:152 already names RESTART BOARD; no idle polling banner.
- REPRINT in HISTORY is the third print entry point (metric raised to 3).

## Gotchas (only new ones)
- The bed size was read from `logs/fluidnc_backup/running_20261209T112305Z.yaml`, not the
  live board, to keep one connection.
- New `.classes()` calls trip the design-system ratchet test; use ui.py components.
