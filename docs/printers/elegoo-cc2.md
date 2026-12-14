# Elegoo Centauri Carbon 2 (Experimental)

ODIN reads print progress, layers, temperatures, faults and Canvas slots, and can show the printer’s camera. A platform administrator can turn on pause, resume and stop for an individual printer. This adapter was built from Elegoo’s published LAN protocol and community captures. It has not been verified on a real printer.

## Connect your printer

1. On the touchscreen, open **Settings → LAN Only → Enable LAN Only**. Switching to LAN Only disconnects Elegoo’s cloud sessions, including the Matrix app. Turning LAN Only off disconnects local clients.
2. Note the printer’s IP address and its serial number (SN on the printer label). If you set an access code, read it on the **LAN Only** screen.
3. In ODIN, choose **Add Printer → Elegoo Centauri Carbon 2 (Experimental)**. Enter the address and serial number. Leave the access code blank if the printer has no code.
4. Choose **Test Connection**. ODIN registers with the printer and shows the model and firmware it reports. If the printer has no free connection slot, close ElegooSlicer, the printer’s web page or another monitoring tool and try again. The number of available slots varies.
5. Save the printer. ODIN checks its list of configured printers every ten seconds.

When the camera is enabled and its address is blank, ODIN uses the local stream at `http://<printer-ip>:8080/?action=stream`. The printer may allow just one viewer. Close other camera viewers if the picture does not appear.

## Control a print

To use ODIN’s controls, a platform administrator must enable **Allow pause, resume and stop (Experimental)** on that printer. Pause applies to a running print. Stop applies to a running, paused or resuming print. Resume applies to a paused print.

Resume can take about two minutes while the printer heats and homes. ODIN sends the request once and waits up to 135 seconds for the printer to report resuming or printing. A timeout leaves the outcome unknown. Check the touchscreen before requesting another action.

## Send a job (Experimental)

Built from Elegoo's published protocol; not yet verified on a real printer. Stay with the printer for the first jobs. Files ODIN sends stay on the printer's storage.

Sending is off by default, even if controls are on. A platform administrator can enable **Allow job sending (Experimental)** under **Experimental features** for this printer. This setting is independent of pause, resume and stop.

Assign a single-tool `.gcode` file to this printer. In **Jobs**, choose **Dispatch (Experimental)** and confirm that the bed is clear. Use tool 0. If a Canvas is attached, load the filament on the printer first. ODIN uses the active tray. Check the plate and stay with the printer. ODIN uses plate setting A and requests a printer check before each print.

If ODIN cannot confirm the start, check the printer, then resolve the attempt under **Dispatch recovery** before sending again. ODIN does not resend the start command.

Automatic dispatch, multi-colour mapping, speed changes, timelapse and file deletion are unavailable for this model.

## Share diagnostics

Sign in as an administrator, open `/api/v1/system/diagnostics` on your ODIN server in the same browser, and save the JSON response. The `elegoo_cc2` section contains the last known state, firmware, status measurements and most recent refusal. Review the bundle and attach it to a printer support report with what you saw on the touchscreen. Keep the printer’s serial number and access code private.
