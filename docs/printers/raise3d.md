# Raise3D (Experimental, monitoring only)

ODIN can show printer status, bed and first nozzle temperatures, and print progress over the local RaiseTouch Remote Access API. It cannot send jobs, pause, resume or stop prints. The scheduler never assigns work to this printer. Use the printer itself for controls.

This integration is based on two open-source clients, [hass-raise3d](https://github.com/alryaz/hass-raise3d) and [walldisplay](https://github.com/pihrt-com/walldisplay). We have tested simulated replies only. We have not tested a real printer or checked the API documentation served by a printer. Model and firmware compatibility are unconfirmed.

## Connect your printer

1. On the printer, open **Settings > More Settings > Developer** and turn on **Remote Access API**. Set the API access password as prompted. Menu names can vary by firmware.
2. In ODIN, open **Printers > Add Printer** and select **Raise3D (Remote Access API) — Experimental**.
3. Enter the printer’s local address and **Access password**. ODIN uses port 10800 unless you enter a different port after the address.
4. Select **Test Connection**. ODIN signs in and shows the model, machine name and firmware version the printer reports. Save the printer. To test again, enter the password again and allow at least 30 seconds between sign-ins.

Use a trusted local network. The printer uses plain HTTP and a login signature made with SHA-1 and MD5. Anyone who can see traffic on the same network segment can read the session token in the request address. ODIN encrypts the saved password and keeps the session token in memory only.

The monitor waits for the first active Raise3D printer. With the license fleet lock off, restart the ODIN container after adding another Raise3D, changing connection details or deactivating a printer. With the lock on, ODIN picks up changes automatically.

## What you’ll see

ODIN checks the printer every 10 seconds using only HTTP GET. If three polls in a row fail, it shows Offline until the printer answers again.

- Unknown means the printer and job readings disagree or there is too little information. A busy printer without a running or paused job also appears as Unknown.
- Progress is blank for values from 0 through 1 because the API’s scale is unconfirmed. Values above 1 through 100 are treated as percentages. Time estimates assume the printer reports seconds.
- ODIN records completion only when the printer reports the tracked job as completed. A stopped job is recorded as cancelled.

## Camera

ODIN does not discover the camera or fetch its credentials. If you have a compatible camera stream, edit the printer, enter its stream address in **Camera URL**, and save. Use the camera’s own connection details. Keep addresses containing passwords out of support reports.

## Report a problem

Run the printer test in **Troubleshooting** and download the report. Send it to support with the printer model, firmware version and what the printer and ODIN each showed. If possible, include the API documentation page from `http://<printer address>:10800`. Review everything first and remove passwords, session details and private addresses.
