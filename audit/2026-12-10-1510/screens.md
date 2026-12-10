# Screens — neje-draw (`build_page(oracle=False)`) at HEAD beb29e8

Sandbox: exported copy of HEAD on :8799, scratch data, Firebase off, fake FluidNC board on loopback (Idle/Run/Hold/Alarm emulated; ~40 ms per line). Headless Chrome 1280x800 unless the name says `narrow_`. `__scrollN` files are the same screen with its main panel scrolled down.

| Screen | How reached | Files |
|---|---|---|
| cold_start | neje-draw as first rendered after load (fresh install, board Idle) | screens/cold_start.png |
| setup | top bar tab SETUP | screens/setup.png, screens/setup__scroll1.png |
| setup_machine | SETUP -> section MACHINE | screens/setup_machine.png |
| setup_pen | SETUP -> section PEN | screens/setup_pen.png, screens/setup_pen__scroll1.png |
| setup_sheet | SETUP -> section SHEET | screens/setup_sheet.png |
| setup_verify | SETUP -> section VERIFY | screens/setup_verify.png, screens/setup_verify__scroll1.png |
| setup_history | SETUP -> section HISTORY | screens/setup_history.png |
| setup_advanced | SETUP -> section ADVANCED | screens/setup_advanced.png, screens/setup_advanced__scroll1.png |
| create | top bar tab CREATE | screens/create.png |
| create_sketch | CREATE -> section SKETCH | screens/create_sketch.png |
| create_texture | CREATE -> section TEXTURE | screens/create_texture.png |
| create_image | CREATE -> section IMAGE | screens/create_image.png, screens/create_image__scroll1.png |
| create_text | CREATE -> section TEXT | screens/create_text.png |
| create_sheet | CREATE -> section SHEET | screens/create_sheet.png |
| create_grid | CREATE -> section GRID | screens/create_grid.png, screens/create_grid__scroll1.png |
| create_motif | CREATE -> section MOTIF | screens/create_motif.png, screens/create_motif__scroll1.png |
| loading_350ms | page reload, 0.35 s after navigation (loading state) | screens/loading_350ms.png |
| loading_1200ms | page reload, 1.2 s after navigation (loading state) | screens/loading_1200ms.png |
| create_text_font_menu | CREATE -> TEXT -> open Font dropdown | screens/create_text_font_menu.png |
| setup_pen_profile_menu | SETUP -> PEN -> open Fitted pen dropdown | screens/setup_pen_profile_menu.png |
| tooltip_emergency_stop | hover EMERGENCY STOP in the top bar (tooltip) | screens/tooltip_emergency_stop.png |
| tooltip_change_pen | hover CHANGE PEN in the top bar (tooltip) | screens/tooltip_change_pen.png |
| tooltip_stop_print | hover STOP PRINT in the top bar (tooltip) | screens/tooltip_stop_print.png |
| keyboard_focus_tab4 | SETUP -> MACHINE, Tab pressed 4 times (focus visibility) | screens/keyboard_focus_tab4.png |
| setup_advanced_diagnostics | SETUP -> ADVANCED -> expand Diagnostics | screens/setup_advanced_diagnostics.png |
| create_text_print_blocked_zero | CREATE -> TEXT -> PRINT TEXT on a fresh install (work zero unset) | screens/create_text_print_blocked_zero.png |
| create_text_trace_frame_blocked | CREATE -> TEXT -> TRACE FRAME with work zero unset | screens/create_text_trace_frame_blocked.png |
| create_text_invalid_height | CREATE -> TEXT -> Cap height mm = -5 (bad input) | screens/create_text_invalid_height.png |
| create_text_nonnumeric_height | CREATE -> TEXT -> Cap height mm = abc (bad input) | screens/create_text_nonnumeric_height.png |
| create_text_empty | CREATE -> TEXT -> Text cleared, REFRESH PREVIEW (empty input) | screens/create_text_empty.png |
| create_text_too_wide | CREATE -> TEXT -> one 62-character line at 10 mm cap height (wider than the sheet) | screens/create_text_too_wide.png |
| create_text_too_wide_print | CREATE -> TEXT -> PRINT TEXT while the text is wider than the sheet | screens/create_text_too_wide_print.png |
| create_image_print_no_image | CREATE -> IMAGE -> PRINT IMAGE with no image loaded | screens/create_image_print_no_image.png |
| create_grid_print_no_image | CREATE -> GRID -> PRINT GRID with no image loaded | screens/create_grid_print_no_image.png |
| create_motif_save_no_picture | CREATE -> MOTIF -> SAVE TO BANK with no picture | screens/create_motif_save_no_picture.png |
| create_motif_delete_dialog | CREATE -> MOTIF -> DELETE (destructive confirmation; cancelled) | screens/create_motif_delete_dialog.png |
| create_sheet_print_empty | CREATE -> SHEET -> PRINT SHEET with no folder | screens/create_sheet_print_empty.png |
| create_texture_refresh | CREATE -> TEXTURE -> REFRESH PREVIEW | screens/create_texture_refresh.png |
| setup_verify_svg_print_no_file | SETUP -> VERIFY -> START SVG PRINT with no SVG | screens/setup_verify_svg_print_no_file.png |
| pen_save_profile_empty_name | SETUP -> PEN -> SAVE AS PROFILE with empty name | screens/pen_save_profile_empty_name.png |
| create_image_loaded_uploading | CREATE -> IMAGE -> upload a PNG (1.2 s after choosing the file) | screens/create_image_loaded_uploading.png |
| create_image_loaded | CREATE -> IMAGE -> upload a PNG (10 s later) | screens/create_image_loaded.png, screens/create_image_loaded__scroll1.png |
| setup_verify_svg_loaded_uploading | SETUP -> VERIFY -> upload an SVG (1.2 s after choosing the file) | screens/setup_verify_svg_loaded_uploading.png |
| setup_verify_svg_loaded | SETUP -> VERIFY -> upload an SVG (10 s later) | screens/setup_verify_svg_loaded.png, screens/setup_verify_svg_loaded__scroll1.png |
| setup_pen_draw_feed_changed | SETUP -> PEN -> Draw mm/min = 1234 | screens/setup_pen_draw_feed_changed.png |
| setup_pen_after_reload | page reloaded, SETUP -> PEN (does Draw mm/min = 1234 persist?) | screens/setup_pen_after_reload.png |
| narrow_1024_setup | viewport 1024x768, tab SETUP | screens/narrow_1024_setup.png |
| narrow_1024_setup_bottom | viewport 1024x768, tab SETUP, page scrolled to the bottom | screens/narrow_1024_setup_bottom.png |
| narrow_1024_create | viewport 1024x768, tab CREATE | screens/narrow_1024_create.png |
| narrow_1024_create_bottom | viewport 1024x768, tab CREATE, page scrolled to the bottom | screens/narrow_1024_create_bottom.png |
| narrow_768_setup | viewport 768x1024, tab SETUP | screens/narrow_768_setup.png |
| narrow_768_setup_bottom | viewport 768x1024, tab SETUP, page scrolled to the bottom | screens/narrow_768_setup_bottom.png |
| narrow_768_create | viewport 768x1024, tab CREATE | screens/narrow_768_create.png |
| narrow_768_create_bottom | viewport 768x1024, tab CREATE, page scrolled to the bottom | screens/narrow_768_create_bottom.png |
| sketch_page | the page embedded in CREATE -> SKETCH, opened directly (/generative/index.html) | screens/sketch_page.png |
| rail_jog_xplus | machine rail -> X+ (jog 1 mm) | screens/rail_jog_xplus.png |
| rail_home_all_dialog | machine rail -> HOME ALL (confirmation; cancelled) | screens/rail_home_all_dialog.png |
| rail_pen_down | machine rail -> PEN DOWN | screens/rail_pen_down.png |
| rail_set_work_zero_dialog | machine rail -> SET WORK ZERO (confirmation) | screens/rail_set_work_zero_dialog.png |
| rail_work_zero_set | SET WORK ZERO -> CONFIRM | screens/rail_work_zero_set.png |
| create_text_ready | CREATE -> TEXT with work zero set (ready to print) | screens/create_text_ready.png |
| printing_start_1s | CREATE -> TEXT -> PRINT TEXT (default text), 1 s in | screens/printing_start_1s.png |
| printing_running_5s | same print, ~5 s in | screens/printing_running_5s.png |
| print_finished_toast | first print finished (completion message seen: True) | screens/print_finished_toast.png |
| create_text_after_print | CREATE -> TEXT after a finished print | screens/create_text_after_print.png |
| idle_change_pen_dialog | top bar -> CHANGE PEN with no print running | screens/idle_change_pen_dialog.png |
| idle_change_pen_done | CHANGE PEN dialog -> DONE with no print running | screens/idle_change_pen_done.png |
| idle_stop_print | top bar -> STOP PRINT with no print running | screens/idle_stop_print.png |
| setup_history_after_print | SETUP -> HISTORY -> REFRESH after one print | screens/setup_history_after_print.png |
| create_text_long_ready | CREATE -> TEXT, 12 lines at 8 mm, work zero set | screens/create_text_long_ready.png |
| printing_create_text_5s | PRINT TEXT (12 lines), 5 s in | screens/printing_create_text_5s.png |
| printing_setup_machine | SETUP -> MACHINE while the print runs | screens/printing_setup_machine.png |
| printing_connect_attempt | SETUP -> MACHINE -> CONNECT while the print runs | screens/printing_connect_attempt.png |
| printing_jog_attempt | machine rail -> X+ jog while the print runs | screens/printing_jog_attempt.png |
| printing_print_again_refused | PRINT TEXT pressed a second time while printing | screens/printing_print_again_refused.png |
| printing_change_pen_after_refused_2s | CHANGE PEN during the print, after the refused second PRINT TEXT (2 s) | screens/printing_change_pen_after_refused_2s.png |
| printing_change_pen_after_refused_9s | same, 9 s after CHANGE PEN | screens/printing_change_pen_after_refused_9s.png |
| printing_stop_print_1s | top bar -> STOP PRINT during the print (1.5 s) | screens/printing_stop_print_1s.png |
| printing_stop_print_10s | 10 s after STOP PRINT | screens/printing_stop_print_10s.png |
| stopped_create_text | CREATE -> TEXT after STOP PRINT (what next?) | screens/stopped_create_text.png |
| stopped_setup_machine | SETUP -> MACHINE after STOP PRINT | screens/stopped_setup_machine.png |
| stopped_change_pen_dialog | after STOP PRINT -> CHANGE PEN (offers to resume?) | screens/stopped_change_pen_dialog.png |
| stopped_done_4s | CHANGE PEN -> DONE after a stopped print (4 s) | screens/stopped_done_4s.png |
| stopped_resume_final | end of the resume attempt (completion message seen: False) | screens/stopped_resume_final.png |
| penchange_printing_7s | print (12 lines), 7 s in; nothing else pressed | screens/penchange_printing_7s.png |
| penchange_2s | top bar -> CHANGE PEN during the print (2 s) | screens/penchange_2s.png |
| penchange_dialog | pen-change dialog (appeared: True) | screens/penchange_dialog.png |
| penchange_done_4s | CHANGE PEN dialog -> DONE (4 s) | screens/penchange_done_4s.png |
| penchange_resumed_10s | 10 s after DONE | screens/penchange_resumed_10s.png |
| penchange_final | end of the print after a pen change (completion message seen: False) | screens/penchange_final.png |
| create_text_after_penchange_print | CREATE -> TEXT at the end of the pen-change journey | screens/create_text_after_penchange_print.png |
| setup_history_after_penchange | SETUP -> HISTORY after the pen-change journey | screens/setup_history_after_penchange.png |
| estop_printing_5s | print (12 lines), 5 s in | screens/estop_printing_5s.png |
| estop_1s | top bar -> EMERGENCY STOP during the print (1.5 s) | screens/estop_1s.png |
| estop_print_failed_dialog | after EMERGENCY STOP (PRINT FAILED dialog appeared: False) | screens/estop_print_failed_dialog.png |
| estop_resume_from_line_3s | PRINT FAILED -> RESUME FROM LINE n (3 s) (BUTTON NOT FOUND) | screens/estop_resume_from_line_3s.png |
| estop_resume_from_line_12s | 12 s after RESUME FROM LINE n | screens/estop_resume_from_line_12s.png |
| estop_setup_machine | SETUP -> MACHINE after EMERGENCY STOP | screens/estop_setup_machine.png |
| estop_machine_resume_dialog | SETUP -> MACHINE -> RESUME (confirmation) | screens/estop_machine_resume_dialog.png |
| estop_machine_resume_done | RESUME -> CONFIRM (4 s) | screens/estop_machine_resume_done.png |
| estop_change_pen_dialog | after recovery -> CHANGE PEN (offers to resume the print?) | screens/estop_change_pen_dialog.png |
| estop_done_4s | CHANGE PEN -> DONE (4 s) | screens/estop_done_4s.png |
| estop_final | end of the emergency-stop journey (completion message seen: False) | screens/estop_final.png |
| estop_final_create_text | CREATE -> TEXT at the end of the emergency-stop journey | screens/estop_final_create_text.png |
| machine_read_from_board | SETUP -> MACHINE -> tap READ FROM BOARD | screens/machine_read_from_board.png |
| machine_write_to_board_dialog | SETUP -> MACHINE -> tap WRITE TO BOARD | screens/machine_write_to_board_dialog.png |
| machine_restart_board_dialog | SETUP -> MACHINE -> tap RESTART BOARD | screens/machine_restart_board_dialog.png |
| machine_scan_lan | SETUP -> MACHINE -> tap SCAN LAN | screens/machine_scan_lan.png |
| machine_connect | SETUP -> MACHINE -> tap CONNECT | screens/machine_connect.png |
| machine_reset_abort_dialog | SETUP -> MACHINE -> tap RESET / ABORT | screens/machine_reset_abort_dialog.png |
| machine_after_reset_abort | RESET / ABORT -> CONFIRM (board in Alarm) | screens/machine_after_reset_abort.png |
| alarm_setup_machine | SETUP -> MACHINE with the board in Alarm | screens/alarm_setup_machine.png |
| alarm_print_text | CREATE -> TEXT -> PRINT TEXT with the board in Alarm | screens/alarm_print_text.png |
| alarm_unlock_dialog | SETUP -> MACHINE -> UNLOCK (confirmation) | screens/alarm_unlock_dialog.png |
| alarm_after_unlock | UNLOCK -> CONFIRM | screens/alarm_after_unlock.png |
| alarm_cleared_setup_machine | SETUP -> MACHINE after UNLOCK | screens/alarm_cleared_setup_machine.png |
| offline_cold_start | no board reachable: page as first rendered | screens/offline_cold_start.png |
| offline_setup_machine | offline: SETUP -> MACHINE | screens/offline_setup_machine.png |
| offline_connect_1s | offline: SETUP -> MACHINE -> CONNECT (1 s) | screens/offline_connect_1s.png |
| offline_connect_7s | offline: CONNECT, 7 s later | screens/offline_connect_7s.png |
| offline_scan_lan_1s | offline: SETUP -> MACHINE -> SCAN LAN (1 s) | screens/offline_scan_lan_1s.png |
| offline_scan_lan_7s | offline: SCAN LAN, 7 s later | screens/offline_scan_lan_7s.png |
| offline_read_from_board_1s | offline: SETUP -> MACHINE -> READ FROM BOARD (1 s) | screens/offline_read_from_board_1s.png |
| offline_read_from_board_7s | offline: READ FROM BOARD, 7 s later | screens/offline_read_from_board_7s.png |
| offline_jog | offline: machine rail -> X+ | screens/offline_jog.png |
| offline_set_work_zero | offline: SET WORK ZERO -> CONFIRM | screens/offline_set_work_zero.png |
| offline_create_text | offline: CREATE -> TEXT | screens/offline_create_text.png |
| offline_print_text | offline: CREATE -> TEXT -> PRINT TEXT | screens/offline_print_text.png |
| offline_estop | offline: EMERGENCY STOP | screens/offline_estop.png |
| flow_estop_resume_not_finished | Maestro failure screenshot at the end of emergency_stop_then_resume (run 1); no hierarchy | screens/flow_estop_resume_not_finished.png |

Every screenshot has a hierarchy with the same name under `hierarchy/` (bounds, text, font size, colours, computed contrast).

## NOT COVERED
- Real hardware: all machine states come from the fake board; timing-dependent results are marked in the evidence.
- The Oracle variant (`neje-gui`: PRINT tab, Firebase queue, exhibition run) -- out of scope by the owner's decision.
- Printing from SKETCH, TEXTURE, IMAGE, GRID, SHEET (only TEXT was printed); LOOP and stream-to-plotter; pen calibration prints.
- Content inside the SKETCH iframe beyond its first view; camera/registration (not built).

## Groups
- **Layout at rest (every workspace section, 1280x800)** (17): cold_start, setup, setup_machine, setup_pen, setup_sheet, setup_verify, setup_history, setup_advanced, create, create_sketch, create_texture, create_image, create_text, create_sheet, create_grid, create_motif, sketch_page
- **Loading** (2): loading_350ms, loading_1200ms
- **Overlays: menus, tooltips, focus, expansion** (7): create_text_font_menu, setup_pen_profile_menu, tooltip_emergency_stop, tooltip_change_pen, tooltip_stop_print, keyboard_focus_tab4, setup_advanced_diagnostics
- **Errors and validation (nothing loaded, bad input, missing prerequisites)** (15): create_text_print_blocked_zero, create_text_trace_frame_blocked, create_text_invalid_height, create_text_nonnumeric_height, create_text_empty, create_text_too_wide, create_text_too_wide_print, create_image_print_no_image, create_grid_print_no_image, create_motif_save_no_picture, create_motif_delete_dialog, create_sheet_print_empty, create_texture_refresh, setup_verify_svg_print_no_file, pen_save_profile_empty_name
- **Uploads and settings persistence** (6): create_image_loaded_uploading, create_image_loaded, setup_verify_svg_loaded_uploading, setup_verify_svg_loaded, setup_pen_draw_feed_changed, setup_pen_after_reload
- **Narrow viewports (1024x768, 768x1024)** (8): narrow_1024_setup, narrow_1024_setup_bottom, narrow_1024_create, narrow_1024_create_bottom, narrow_768_setup, narrow_768_setup_bottom, narrow_768_create, narrow_768_create_bottom
- **Machine rail, work zero, first print, actions with nothing printing** (14): rail_jog_xplus, rail_home_all_dialog, rail_pen_down, rail_set_work_zero_dialog, rail_work_zero_set, create_text_ready, printing_start_1s, printing_running_5s, print_finished_toast, create_text_after_print, idle_change_pen_dialog, idle_change_pen_done, idle_stop_print, setup_history_after_print
- **During a print: lockouts, second print press, CHANGE PEN after that, STOP PRINT, resume** (15): create_text_long_ready, printing_create_text_5s, printing_setup_machine, printing_connect_attempt, printing_jog_attempt, printing_print_again_refused, printing_change_pen_after_refused_2s, printing_change_pen_after_refused_9s, printing_stop_print_1s, printing_stop_print_10s, stopped_create_text, stopped_setup_machine, stopped_change_pen_dialog, stopped_done_4s, stopped_resume_final
- **Pen change during a print (nothing else pressed)** (8): penchange_printing_7s, penchange_2s, penchange_dialog, penchange_done_4s, penchange_resumed_10s, penchange_final, create_text_after_penchange_print, setup_history_after_penchange
- **Emergency stop and recovery; machine dialogs; alarm** (24): estop_printing_5s, estop_1s, estop_print_failed_dialog, estop_resume_from_line_3s, estop_resume_from_line_12s, estop_setup_machine, estop_machine_resume_dialog, estop_machine_resume_done, estop_change_pen_dialog, estop_done_4s, estop_final, estop_final_create_text, machine_read_from_board, machine_write_to_board_dialog, machine_restart_board_dialog, machine_scan_lan, machine_connect, machine_reset_abort_dialog, machine_after_reset_abort, alarm_setup_machine, alarm_print_text, alarm_unlock_dialog, alarm_after_unlock, alarm_cleared_setup_machine
- **Offline (no board reachable)** (13): offline_cold_start, offline_setup_machine, offline_connect_1s, offline_connect_7s, offline_scan_lan_1s, offline_scan_lan_7s, offline_read_from_board_1s, offline_read_from_board_7s, offline_jog, offline_set_work_zero, offline_create_text, offline_print_text, offline_estop
