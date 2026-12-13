# Screens — sandbox GUI (neje-gui at HEAD beb29e8, headless Chrome 1280x800, fake FluidNC board on loopback)

| Screen | How reached | Files |
|---|---|---|
| cold_start | page as first rendered after load (fresh install, fake board Idle) | screens/cold_start.png + hierarchy/cold_start.json |
| setup | top bar tab SETUP | screens/setup.png + hierarchy/setup.json, screens/setup__scroll1.png + hierarchy/setup__scroll1.json |
| setup_machine | SETUP -> segment MACHINE | screens/setup_machine.png + hierarchy/setup_machine.json |
| setup_pen | SETUP -> segment PEN | screens/setup_pen.png + hierarchy/setup_pen.json, screens/setup_pen__scroll1.png + hierarchy/setup_pen__scroll1.json |
| setup_sheet | SETUP -> segment SHEET | screens/setup_sheet.png + hierarchy/setup_sheet.json |
| setup_verify | SETUP -> segment VERIFY | screens/setup_verify.png + hierarchy/setup_verify.json, screens/setup_verify__scroll1.png + hierarchy/setup_verify__scroll1.json |
| setup_history | SETUP -> segment HISTORY | screens/setup_history.png + hierarchy/setup_history.json |
| setup_advanced | SETUP -> segment ADVANCED | screens/setup_advanced.png + hierarchy/setup_advanced.json, screens/setup_advanced__scroll1.png + hierarchy/setup_advanced__scroll1.json |
| create | top bar tab CREATE | screens/create.png + hierarchy/create.json |
| create_sketch | CREATE -> segment SKETCH | screens/create_sketch.png + hierarchy/create_sketch.json |
| create_texture | CREATE -> segment TEXTURE | screens/create_texture.png + hierarchy/create_texture.json |
| create_image | CREATE -> segment IMAGE | screens/create_image.png + hierarchy/create_image.json, screens/create_image__scroll1.png + hierarchy/create_image__scroll1.json |
| create_text | CREATE -> segment TEXT | screens/create_text.png + hierarchy/create_text.json |
| create_sheet | CREATE -> segment SHEET | screens/create_sheet.png + hierarchy/create_sheet.json |
| create_grid | CREATE -> segment GRID | screens/create_grid.png + hierarchy/create_grid.json, screens/create_grid__scroll1.png + hierarchy/create_grid__scroll1.json |
| create_motif | CREATE -> segment MOTIF | screens/create_motif.png + hierarchy/create_motif.json, screens/create_motif__scroll1.png + hierarchy/create_motif__scroll1.json |
| print | top bar tab PRINT | screens/print.png + hierarchy/print.json, screens/print__scroll1.png + hierarchy/print__scroll1.json |
| loading_350ms | page reload, 0.35 s after navigation (loading state) | screens/loading_350ms.png + hierarchy/loading_350ms.json |
| loading_1200ms | page reload, 1.2 s after navigation (loading state) | screens/loading_1200ms.png + hierarchy/loading_1200ms.json |
| print_legend_dialog | PRINT -> tap LEGEND | screens/print_legend_dialog.png + hierarchy/print_legend_dialog.json |
| create_text_font_menu | CREATE -> TEXT -> open Font dropdown | screens/create_text_font_menu.png + hierarchy/create_text_font_menu.json |
| setup_pen_profile_menu | SETUP -> PEN -> open Fitted pen dropdown | screens/setup_pen_profile_menu.png + hierarchy/setup_pen_profile_menu.json |
| tooltip_emergency_stop | hover EMERGENCY STOP in the top bar (tooltip) | screens/tooltip_emergency_stop.png + hierarchy/tooltip_emergency_stop.json |
| tooltip_change_pen | hover CHANGE PEN in the top bar (tooltip) | screens/tooltip_change_pen.png + hierarchy/tooltip_change_pen.json |
| keyboard_focus_tab4 | SETUP -> MACHINE, Tab pressed 4 times (focus visibility) | screens/keyboard_focus_tab4.png + hierarchy/keyboard_focus_tab4.json |
| setup_advanced_diagnostics | SETUP -> ADVANCED -> expand Diagnostics | screens/setup_advanced_diagnostics.png + hierarchy/setup_advanced_diagnostics.json |
| setup_advanced_diagnostics_full | SETUP -> ADVANCED with Diagnostics expanded (scrolled frames) | screens/setup_advanced_diagnostics_full.png + hierarchy/setup_advanced_diagnostics_full.json, screens/setup_advanced_diagnostics_full__scroll1.png + hierarchy/setup_advanced_diagnostics_full__scroll1.json, screens/setup_advanced_diagnostics_full__scroll2.png + hierarchy/setup_advanced_diagnostics_full__scroll2.json |
| create_text_print_blocked_firebase | CREATE -> TEXT -> PRINT TEXT on a fresh install (Require Firebase ON, Firebase not configured) | screens/create_text_print_blocked_firebase.png + hierarchy/create_text_print_blocked_firebase.json |
| print_start_system_no_firebase | PRINT -> START SYSTEM with Require Firebase ON and Firebase not configured | screens/print_start_system_no_firebase.png + hierarchy/print_start_system_no_firebase.json |
| topbar_require_firebase_off | top bar -> Require Firebase switch OFF | screens/topbar_require_firebase_off.png + hierarchy/topbar_require_firebase_off.json |
| create_text_print_blocked_zero | CREATE -> TEXT -> PRINT TEXT with work zero unset | screens/create_text_print_blocked_zero.png + hierarchy/create_text_print_blocked_zero.json |
| create_text_trace_frame_blocked | CREATE -> TEXT -> TRACE FRAME with work zero unset | screens/create_text_trace_frame_blocked.png + hierarchy/create_text_trace_frame_blocked.json |
| create_text_invalid_height | CREATE -> TEXT -> Cap height mm = -5 (bad input) | screens/create_text_invalid_height.png + hierarchy/create_text_invalid_height.json |
| create_text_nonnumeric_height | CREATE -> TEXT -> Cap height mm = abc (bad input) | screens/create_text_nonnumeric_height.png + hierarchy/create_text_nonnumeric_height.json |
| create_text_empty | CREATE -> TEXT -> Text cleared, REFRESH PREVIEW (empty input) | screens/create_text_empty.png + hierarchy/create_text_empty.json |
| create_text_edited | CREATE -> TEXT -> long text entered, REFRESH PREVIEW | screens/create_text_edited.png + hierarchy/create_text_edited.json |
| create_image_print_no_image | CREATE -> IMAGE -> PRINT IMAGE with no image loaded | screens/create_image_print_no_image.png + hierarchy/create_image_print_no_image.json |
| create_grid_print_no_image | CREATE -> GRID -> PRINT GRID with no image loaded | screens/create_grid_print_no_image.png + hierarchy/create_grid_print_no_image.json |
| create_motif_save_no_picture | CREATE -> MOTIF -> SAVE TO BANK with no picture | screens/create_motif_save_no_picture.png + hierarchy/create_motif_save_no_picture.json |
| create_motif_delete_dialog | CREATE -> MOTIF -> DELETE (destructive confirmation; cancelled) | screens/create_motif_delete_dialog.png + hierarchy/create_motif_delete_dialog.json |
| create_sheet_print_empty | CREATE -> SHEET -> PRINT SHEET with no folder | screens/create_sheet_print_empty.png + hierarchy/create_sheet_print_empty.json |
| create_texture_print | CREATE -> TEXTURE -> REFRESH PREVIEW | screens/create_texture_print.png + hierarchy/create_texture_print.json |
| setup_verify_svg_print_no_file | SETUP -> VERIFY -> START SVG PRINT with no SVG | screens/setup_verify_svg_print_no_file.png + hierarchy/setup_verify_svg_print_no_file.json |
| setup_verify_generate_gcode | SETUP -> VERIFY -> GENERATE G-CODE | screens/setup_verify_generate_gcode.png + hierarchy/setup_verify_generate_gcode.json |
| pen_save_profile_empty_name | SETUP -> PEN -> SAVE AS PROFILE with empty name | screens/pen_save_profile_empty_name.png + hierarchy/pen_save_profile_empty_name.json |
| create_image_loaded_uploading | CREATE -> IMAGE -> upload a PNG (1.2 s after choosing the file) | screens/create_image_loaded_uploading.png + hierarchy/create_image_loaded_uploading.json |
| create_image_loaded | CREATE -> IMAGE -> upload a PNG (10 s later) | screens/create_image_loaded.png + hierarchy/create_image_loaded.json, screens/create_image_loaded__scroll1.png + hierarchy/create_image_loaded__scroll1.json |
| setup_verify_svg_loaded_uploading | SETUP -> VERIFY -> upload an SVG (1.2 s after choosing the file) | screens/setup_verify_svg_loaded_uploading.png + hierarchy/setup_verify_svg_loaded_uploading.json |
| setup_verify_svg_loaded | SETUP -> VERIFY -> upload an SVG (10 s later) | screens/setup_verify_svg_loaded.png + hierarchy/setup_verify_svg_loaded.json, screens/setup_verify_svg_loaded__scroll1.png + hierarchy/setup_verify_svg_loaded__scroll1.json |
| setup_pen_draw_feed_changed | SETUP -> PEN -> Draw mm/min = 1234 | screens/setup_pen_draw_feed_changed.png + hierarchy/setup_pen_draw_feed_changed.json |
| setup_pen_after_reload | page reloaded, SETUP -> PEN (does Draw mm/min = 1234 persist?) | screens/setup_pen_after_reload.png + hierarchy/setup_pen_after_reload.json |
| narrow_1024_setup | viewport 1024x768, tab SETUP | screens/narrow_1024_setup.png + hierarchy/narrow_1024_setup.json |
| narrow_1024_create | viewport 1024x768, tab CREATE | screens/narrow_1024_create.png + hierarchy/narrow_1024_create.json |
| narrow_1024_print | viewport 1024x768, tab PRINT | screens/narrow_1024_print.png + hierarchy/narrow_1024_print.json |
| narrow_768_setup | viewport 768x1024, tab SETUP | screens/narrow_768_setup.png + hierarchy/narrow_768_setup.json |
| narrow_768_create | viewport 768x1024, tab CREATE | screens/narrow_768_create.png + hierarchy/narrow_768_create.json |
| narrow_768_print | viewport 768x1024, tab PRINT | screens/narrow_768_print.png + hierarchy/narrow_768_print.json |
| sketch_page | the page embedded in CREATE -> SKETCH, opened directly (/generative/index.html) | screens/sketch_page.png + hierarchy/sketch_page.json |
| rail_jog_xplus | machine rail -> X+ (jog 1 mm) | screens/rail_jog_xplus.png + hierarchy/rail_jog_xplus.json |
| rail_home_all | machine rail -> HOME ALL | screens/rail_home_all.png + hierarchy/rail_home_all.json |
| rail_pen_down | machine rail -> PEN DOWN | screens/rail_pen_down.png + hierarchy/rail_pen_down.json |
| rail_set_work_zero_dialog | machine rail -> SET WORK ZERO (confirmation) | screens/rail_set_work_zero_dialog.png + hierarchy/rail_set_work_zero_dialog.json |
| rail_work_zero_set | SET WORK ZERO -> CONFIRM | screens/rail_work_zero_set.png + hierarchy/rail_work_zero_set.json |
| create_text_ready | CREATE -> TEXT with work zero set (ready to print) | screens/create_text_ready.png + hierarchy/create_text_ready.json, screens/create_text_ready__scroll1.png + hierarchy/create_text_ready__scroll1.json |
| printing_start_1s | CREATE -> TEXT -> PRINT TEXT, 1 s in | screens/printing_start_1s.png + hierarchy/printing_start_1s.json |
| printing_running_5s | same print, ~5 s in | screens/printing_running_5s.png + hierarchy/printing_running_5s.json |
| print_tab_while_printing | top bar PRINT tab while the text print runs | screens/print_tab_while_printing.png + hierarchy/print_tab_while_printing.json |
| setup_machine_after_print | SETUP -> MACHINE just after the first text print finished | screens/setup_machine_after_print.png + hierarchy/setup_machine_after_print.json |
| machine_connect_after_print | SETUP -> MACHINE -> CONNECT just after the first text print finished | screens/machine_connect_after_print.png + hierarchy/machine_connect_after_print.json |
| idle_change_pen_dialog | top bar -> CHANGE PEN with no print running (the first print had already finished) | screens/idle_change_pen_dialog.png + hierarchy/idle_change_pen_dialog.json |
| idle_change_pen_8s | same CHANGE PEN dialog 8 s later | screens/idle_change_pen_8s.png + hierarchy/idle_change_pen_8s.json |
| idle_change_pen_done | CHANGE PEN dialog -> DONE with no print running | screens/idle_change_pen_done.png + hierarchy/idle_change_pen_done.json |
| idle_stop_print_1s | top bar -> STOP PRINT with no print running (1.5 s) | screens/idle_stop_print_1s.png + hierarchy/idle_stop_print_1s.json |
| idle_stop_print_8s | 8 s after STOP PRINT with no print running | screens/idle_stop_print_8s.png + hierarchy/idle_stop_print_8s.json |
| create_text_after_print | CREATE -> TEXT after a finished print | screens/create_text_after_print.png + hierarchy/create_text_after_print.json, screens/create_text_after_print__scroll1.png + hierarchy/create_text_after_print__scroll1.json |
| setup_history_after_print | SETUP -> HISTORY -> REFRESH after a print | screens/setup_history_after_print.png + hierarchy/setup_history_after_print.json, screens/setup_history_after_print__scroll1.png + hierarchy/setup_history_after_print__scroll1.json |
| print_after_text_print | PRINT after zero set and one print | screens/print_after_text_print.png + hierarchy/print_after_text_print.json, screens/print_after_text_print__scroll1.png + hierarchy/print_after_text_print__scroll1.json |
| print2_running | second text print, 5 s in | screens/print2_running.png + hierarchy/print2_running.json |
| estop_during_print_1s | top bar -> EMERGENCY STOP during the print (1.5 s) | screens/estop_during_print_1s.png + hierarchy/estop_during_print_1s.json |
| estop_state_6s | 6 s after EMERGENCY STOP | screens/estop_state_6s.png + hierarchy/estop_state_6s.json |
| estop_then_setup_machine | SETUP -> MACHINE after EMERGENCY STOP (recovery path) | screens/estop_then_setup_machine.png + hierarchy/estop_then_setup_machine.json, screens/estop_then_setup_machine__scroll1.png + hierarchy/estop_then_setup_machine__scroll1.json |
| estop_resume_dialog | SETUP -> MACHINE -> RESUME (confirmation) | screens/estop_resume_dialog.png + hierarchy/estop_resume_dialog.json |
| estop_after_resume | RESUME -> CONFIRM | screens/estop_after_resume.png + hierarchy/estop_after_resume.json |
| estop_recovered_final | ~25 s after RESUME | screens/estop_recovered_final.png + hierarchy/estop_recovered_final.json |
| machine_read_from_board | SETUP -> MACHINE -> tap READ FROM BOARD | screens/machine_read_from_board.png + hierarchy/machine_read_from_board.json |
| machine_write_to_board_dialog | SETUP -> MACHINE -> tap WRITE TO BOARD | screens/machine_write_to_board_dialog.png + hierarchy/machine_write_to_board_dialog.json |
| machine_restart_board_dialog | SETUP -> MACHINE -> tap RESTART BOARD | screens/machine_restart_board_dialog.png + hierarchy/machine_restart_board_dialog.json |
| machine_scan_lan | SETUP -> MACHINE -> tap SCAN LAN | screens/machine_scan_lan.png + hierarchy/machine_scan_lan.json |
| machine_connect | SETUP -> MACHINE -> tap CONNECT | screens/machine_connect.png + hierarchy/machine_connect.json |
| machine_reset_abort_dialog | SETUP -> MACHINE -> tap RESET / ABORT | screens/machine_reset_abort_dialog.png + hierarchy/machine_reset_abort_dialog.json |
| machine_after_reset_abort | RESET / ABORT -> CONFIRM (board in Alarm) | screens/machine_after_reset_abort.png + hierarchy/machine_after_reset_abort.json |
| alarm_setup_machine | SETUP -> MACHINE with the board in Alarm | screens/alarm_setup_machine.png + hierarchy/alarm_setup_machine.json, screens/alarm_setup_machine__scroll1.png + hierarchy/alarm_setup_machine__scroll1.json |
| alarm_print_text | CREATE -> TEXT -> PRINT TEXT with the board in Alarm | screens/alarm_print_text.png + hierarchy/alarm_print_text.json |
| alarm_unlock_dialog | SETUP -> MACHINE -> UNLOCK (confirmation) | screens/alarm_unlock_dialog.png + hierarchy/alarm_unlock_dialog.json |
| alarm_after_unlock | UNLOCK -> CONFIRM | screens/alarm_after_unlock.png + hierarchy/alarm_after_unlock.json |
| print_new_run | PRINT -> tap NEW RUN | screens/print_new_run.png + hierarchy/print_new_run.json |
| print_stop_system | PRINT -> tap STOP SYSTEM | screens/print_stop_system.png + hierarchy/print_stop_system.json |
| create_text_too_wide | CREATE -> TEXT -> one 62-character line at 10 mm cap height, REFRESH PREVIEW (drawing wider than the sheet) | screens/create_text_too_wide.png + hierarchy/create_text_too_wide.json |
| create_text_too_wide_print | CREATE -> TEXT -> PRINT TEXT while the text is wider than the sheet | screens/create_text_too_wide_print.png + hierarchy/create_text_too_wide_print.json |
| create_text_long_ready | CREATE -> TEXT, 12 lines of text, work zero set, Require Firebase off | screens/create_text_long_ready.png + hierarchy/create_text_long_ready.json |
| printing_create_text_6s | PRINT TEXT (long text), 6 s in | screens/printing_create_text_6s.png + hierarchy/printing_create_text_6s.json |
| printing_setup_machine | SETUP -> MACHINE while the print runs | screens/printing_setup_machine.png + hierarchy/printing_setup_machine.json |
| printing_connect_attempt | SETUP -> MACHINE -> CONNECT while the print runs | screens/printing_connect_attempt.png + hierarchy/printing_connect_attempt.json |
| printing_jog_attempt | machine rail -> X+ jog while the print runs | screens/printing_jog_attempt.png + hierarchy/printing_jog_attempt.json |
| printing_print_tab | PRINT tab while the text print runs | screens/printing_print_tab.png + hierarchy/printing_print_tab.json |
| printing_print_again | PRINT TEXT pressed again while printing | screens/printing_print_again.png + hierarchy/printing_print_again.json |
| printing_change_pen_after_refused_print_2s | top bar -> CHANGE PEN during the print, after PRINT TEXT had been pressed a second time and refused (2 s) | screens/printing_change_pen_after_refused_print_2s.png + hierarchy/printing_change_pen_after_refused_print_2s.json |
| printing_change_pen_after_refused_print_9s | same, 9 s after CHANGE PEN: the print is still running, no pen-change dialog | screens/printing_change_pen_after_refused_print_9s.png + hierarchy/printing_change_pen_after_refused_print_9s.json |
| printing_change_pen_after_refused_print_done_tap | same, tapping DONE (no dialog exists) | screens/printing_change_pen_after_refused_print_done_tap.png + hierarchy/printing_change_pen_after_refused_print_done_tap.json |
| printing_stop_print_1s | top bar -> STOP PRINT during the print (1.5 s) | screens/printing_stop_print_1s.png + hierarchy/printing_stop_print_1s.json |
| printing_stop_print_10s | 10 s after STOP PRINT | screens/printing_stop_print_10s.png + hierarchy/printing_stop_print_10s.json |
| stopped_create_text | CREATE -> TEXT after STOP PRINT (what next?) | screens/stopped_create_text.png + hierarchy/stopped_create_text.json, screens/stopped_create_text__scroll1.png + hierarchy/stopped_create_text__scroll1.json |
| stopped_setup_machine | SETUP -> MACHINE after STOP PRINT | screens/stopped_setup_machine.png + hierarchy/stopped_setup_machine.json, screens/stopped_setup_machine__scroll1.png + hierarchy/stopped_setup_machine__scroll1.json |
| stopped_print_again | PRINT TEXT after STOP PRINT | screens/stopped_print_again.png + hierarchy/stopped_print_again.json |
| stopped_print_again_final | 45 s later | screens/stopped_print_again_final.png + hierarchy/stopped_print_again_final.json |
| setup_history_after_stop | SETUP -> HISTORY after a stopped and a repeated print | screens/setup_history_after_stop.png + hierarchy/setup_history_after_stop.json, screens/setup_history_after_stop__scroll1.png + hierarchy/setup_history_after_stop__scroll1.json |
| penchange_printing_7s | third print (12 lines), 7 s in; nothing else pressed | screens/penchange_printing_7s.png + hierarchy/penchange_printing_7s.json |
| penchange_2s | top bar -> CHANGE PEN during the print (2 s) | screens/penchange_2s.png + hierarchy/penchange_2s.json |
| penchange_9s | 9 s after CHANGE PEN | screens/penchange_9s.png + hierarchy/penchange_9s.json |
| penchange_done_4s | CHANGE PEN dialog -> DONE (4 s) | screens/penchange_done_4s.png + hierarchy/penchange_done_4s.json |
| penchange_resumed_10s | 10 s after DONE | screens/penchange_resumed_10s.png + hierarchy/penchange_resumed_10s.json |
| print_finished | the print ran to the end | screens/print_finished.png + hierarchy/print_finished.json |
| create_text_after_finished_print | CREATE -> TEXT after a completed print | screens/create_text_after_finished_print.png + hierarchy/create_text_after_finished_print.json, screens/create_text_after_finished_print__scroll1.png + hierarchy/create_text_after_finished_print__scroll1.json |
| print_after_finished_print | PRINT tab after a completed print | screens/print_after_finished_print.png + hierarchy/print_after_finished_print.json, screens/print_after_finished_print__scroll1.png + hierarchy/print_after_finished_print__scroll1.json |
| offline_cold_start | no board reachable: page as first rendered | screens/offline_cold_start.png + hierarchy/offline_cold_start.json, screens/offline_cold_start__scroll1.png + hierarchy/offline_cold_start__scroll1.json |
| offline_setup_machine | offline: SETUP -> MACHINE | screens/offline_setup_machine.png + hierarchy/offline_setup_machine.json, screens/offline_setup_machine__scroll1.png + hierarchy/offline_setup_machine__scroll1.json |
| offline_create_text | offline: CREATE -> TEXT | screens/offline_create_text.png + hierarchy/offline_create_text.json, screens/offline_create_text__scroll1.png + hierarchy/offline_create_text__scroll1.json |
| offline_print | offline: PRINT | screens/offline_print.png + hierarchy/offline_print.json, screens/offline_print__scroll1.png + hierarchy/offline_print__scroll1.json |
| offline_connect_1s | offline: SETUP -> MACHINE -> CONNECT (1 s) | screens/offline_connect_1s.png + hierarchy/offline_connect_1s.json |
| offline_connect_7s | offline: CONNECT, 7 s later | screens/offline_connect_7s.png + hierarchy/offline_connect_7s.json |
| offline_scan_lan_1s | offline: SETUP -> MACHINE -> SCAN LAN (1 s) | screens/offline_scan_lan_1s.png + hierarchy/offline_scan_lan_1s.json |
| offline_scan_lan_7s | offline: SCAN LAN, 7 s later | screens/offline_scan_lan_7s.png + hierarchy/offline_scan_lan_7s.json |
| offline_read_from_board_1s | offline: SETUP -> MACHINE -> READ FROM BOARD (1 s) | screens/offline_read_from_board_1s.png + hierarchy/offline_read_from_board_1s.json |
| offline_read_from_board_7s | offline: READ FROM BOARD, 7 s later | screens/offline_read_from_board_7s.png + hierarchy/offline_read_from_board_7s.json |
| offline_jog | offline: machine rail -> X+ | screens/offline_jog.png + hierarchy/offline_jog.json |
| offline_set_work_zero | offline: SET WORK ZERO -> CONFIRM | screens/offline_set_work_zero.png + hierarchy/offline_set_work_zero.json |
| offline_print_text | offline: CREATE -> TEXT -> PRINT TEXT on a fresh install | screens/offline_print_text.png + hierarchy/offline_print_text.json |
| offline_estop | offline: EMERGENCY STOP | screens/offline_estop.png + hierarchy/offline_estop.json |
| draw_cold_start | neje-draw (DRAW variant, fake board): page as first rendered | screens/draw_cold_start.png + hierarchy/draw_cold_start.json, screens/draw_cold_start__scroll1.png + hierarchy/draw_cold_start__scroll1.json |
| draw_setup_machine | draw: SETUP -> MACHINE | screens/draw_setup_machine.png + hierarchy/draw_setup_machine.json, screens/draw_setup_machine__scroll1.png + hierarchy/draw_setup_machine__scroll1.json |
| draw_create_text | draw: CREATE -> TEXT | screens/draw_create_text.png + hierarchy/draw_create_text.json, screens/draw_create_text__scroll1.png + hierarchy/draw_create_text__scroll1.json |
| draw_setup_pen | draw: SETUP -> PEN | screens/draw_setup_pen.png + hierarchy/draw_setup_pen.json, screens/draw_setup_pen__scroll1.png + hierarchy/draw_setup_pen__scroll1.json |
| draw_create_image | draw: CREATE -> IMAGE | screens/draw_create_image.png + hierarchy/draw_create_image.json, screens/draw_create_image__scroll1.png + hierarchy/draw_create_image__scroll1.json |
| draw_print_text | draw: CREATE -> TEXT -> PRINT TEXT on a fresh install | screens/draw_print_text.png + hierarchy/draw_print_text.json |

## NOT COVERED
- Real hardware: every machine state here comes from a fake board (Idle/Run/Hold/Alarm emulated).
- Firebase queue and exhibition run (Firebase disabled in the sandbox); Mac mini uploader; thermal printer.
- Emergency stop -> PRINT FAILED dialog -> RESUME FROM LINE n (three attempts invalid: disk full, stray process, zero not set).
- CREATE -> SKETCH/TEXTURE/GRID/SHEET prints; camera/registration (not built yet).
