# FluidNC firmware update: v4.0.3 → v4.1.1 over WiFi

Date: 2026-11-27. Status: done 17:05 UTC. v4.1.1 booted first try; config, G54, WiFi kept; heap 116 → 128 KB; homed OK. Backups in logs/fluidnc_backup/pre_v411_20261127T170336Z/. Stepping now logs "I2S" (was I2S_STATIC) with the same yaml. Pen Z, frame trace and a print are still to test.

## Why

The TinyBee reset four times on 2026-11-27. After the last reset, `$SS` reported "previous panic", so it was a firmware crash and not a power dip (`logs/fluidnc_resets/reset_20261127T165432Z.txt`). The board runs v4.0.3. Every crash came while several network clients were busy, or while a stream was running.

v4.1.0 (2026-09-12) and v4.1.1 (2026-09-25) fix bugs of exactly that kind:

- the telnet TX stall detector dropping healthy clients;
- orphaned WebUI WebSocket channels;
- an exception in the WebSocket connect handler;
- an exception in a support task killing the controller;
- a WebClient being freed while a command was still queued;
- channel-lifetime bugs in the job path;
- task-watchdog reboots during long waits;
- "a too-high stepping rate should not take the network down";
- a WebUI memory leak.

The release notes state no config-breaking changes. The partition table did not change between the two tags (the compare touches no partition file), so an OTA app update fits.

Do not use v4.0.4: the release is marked "BAD - DO NOT USE".

The update may not stop the panics. Only the USB serial backtrace can name the crash, and that is still deferred. The update is cheap and fixes the known candidates, so do it first. Then watch the reset log.

## What gets flashed

From the release `fluidnc-v4.1.1-posix.zip` (16 MB), take `wifi/firmware.bin`. This is the app image that `install-wifi.sh` writes at 0x10000. Do not use the loose `esp32-wifi-firmware.elf` assets (63 MB). Those are debug symbols for decoding a backtrace, not a flash image. Keep the matching `.elf` anyway, because it decodes any future panic.

Downloading the zip needs your OK: `fluidnc-v4.1.1-posix.zip`, from github.com/bdring/FluidNC/releases, 15.9 MB.

## What survives

The OTA writes only the inactive app partition. It does not touch these:

- the local filesystem: `config.yaml` (TinyBee-06), the WebUI files;
- NVS: WiFi STA settings (TechClub), the hostname, and the G54 offset.

If the upload fails partway, the board keeps booting the old v4.0.3 image. The ESP32 switches the boot partition only after a complete, verified image.

## Steps

1. **Backups (already partly done).** `logs/fluidnc_backup/` already holds TinyBee-06_20261127.yaml, TinyBee-06_accel135.yaml and config_20261127.yaml. Then save fresh copies of these to `logs/fluidnc_backup/pre_v411_<UTC>/`:
   - `$CD` (the live config);
   - `$#` (G54 is 105, 113, 0);
   - `$SS`;
   - `[ESP420]`;
   - `$I`.
2. **Free the board.** Stop `neje-gui`, so the board has no other client. Lift the pen; no stream, no Alarm work.
3. **Upload.** POST `firmware.bin` to `http://192.168.1.201/updatefw`, which is the same endpoint the WebUI FluidNC tab uses. Use a single curl with a long timeout. Expect the board to reboot on its own after "Update done". Wait 60 s.
4. **Check that it is back.**
   - `[ESP420]` reports v4.1.1.
   - `$SS` shows a clean boot with no config errors.
   - `$CD` diffs clean against the backup. Allowed differences: new keys with default values, and reordering.
   - `$#` still has G54 at 105, 113, 0.
   - Free heap is at least 110 KB.
5. **Machine test.**
   - HOME ALL.
   - Pen Z: run the up/down range from the Z servo calibration, and confirm there is no buzz at the bottom.
   - TRACE FRAME of an A4 drawing.
   - A short print with the GUI open, polling and CHANGE PEN once.
6. **Record the result.** Add the outcome to the memory note `fluidnc-one-connection-while-streaming` and to `assets/tinybee.json` notes if a setting moved. From then on, any reset is logged by `_save_reset_evidence`, so we can judge whether the panics stopped.

## Rollback

| Situation | Action |
|---|---|
| Upload fails or stalls (one forum report, at 99%) | Nothing changed. The board still runs v4.0.3; reboot with `$Bye` and retry once. |
| v4.1.1 boots, but config errors or behaviour changes | Fix the config key from the `$SS` message. Or flash `wifi/firmware.bin` from the v4.0.3 posix zip the same way. |
| v4.1.1 boot-loops or never joins WiFi | USB is needed: `sh install-wifi.sh` from either zip. The config survives, but plan for USB access before you start. |

The last row is the real risk: low, but not zero. Run the update only when a USB cable could be connected the same day, even though the plan itself does not need USB.

## Not in this plan

- The USB serial logger and backtrace decode. That is the next step if a v4.1.1 board still panics.
- Updating the WebUI filesystem image (`install-fs.sh`). The WebUI v3 files already on the board keep working, and the GUI does not use them.
