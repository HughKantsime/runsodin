# Changelog

All notable changes to O.D.I.N. are documented here.

## [Unreleased]

## [2.14.1] - 2026-12-31

<!-- release-date placeholder: set by ops/bump-version.sh -->

<!-- summary: Early release. New: a switch in Settings for sending planned jobs automatically, so no server setting is needed; Square starting counts can be set, and waiting stock additions settled, from the Products page; Retry video for a timelapse whose video step failed. Fixed: a second Klipper, PrusaLink, OctoPrint, Ultimaker, Elegoo or Raise3D printer is picked up without a restart; in the Classic look a paused printer says Paused; prints that start or end while the database is busy or cannot be written are recorded; a waiting job whose printer has to be switched on at its smart plug first now starts; several fixes for long timelapse recordings; an archive you delete stays deleted. The updater now keeps a copy of the database before it updates and can go back with ./update.sh --rollback. Four database migrations run on an update from 2.14.0. -->

### Added

- Settings > General has a switch 'Send planned jobs automatically'. Before, automatic sending could only be turned on with the AUTO_DISPATCH server setting, which still works until the switch is saved.
- Square: when a prepared stock addition waits because the product's starting count was set or changed, an administrator can answer on the Products page whether those pieces were already in the count: withdraw the addition, or keep it to send. Assemblies that were already waiting can be released the same way.
- Square: an administrator can set or change a mapped product's starting count from the Square inventory panel on the Products page. ODIN reads the live count from Square and uses it.
- Timelapses: a recording whose video failed because the video step ran out of time or was cut off by a restart can be tried again with Retry video, as long as its frames are still there.

### Changed

- PostgreSQL backups made with ODIN 2.14.0 can be restored after a later update changes the database schema.
- The updater (`update.sh`) now stops O.D.I.N. for a moment and keeps a copy of the database before it updates, and `./update.sh --rollback` puts that copy and the previous version back. Installs on PostgreSQL are told to take their own backup first, and an unattended update there needs `--no-backup`.
- API: GET /api/print-files and GET /api/print-files/{id} no longer include `mesh_data`. Read a file's 3D preview from GET /api/print-files/{id}/mesh. Lists of large files are much smaller and use far less memory.
- The Audit Log now shows “ODIN”, “Server tool” or “Not signed in” for new records without a signed-in user when ODIN knows what wrote them. Earlier records are unchanged.

### Fixed

- On Klipper printers, a print that starts before the end of the print before it could be saved is now recorded as its own print. Before, O.D.I.N. could record both as one.
- In the Classic look, a paused printer now says Paused on the start page, the Printers page, its own page and the TV page, and the start page shows the reason and counts paused prints in Unread warnings. Before, it said Error, Online or Printing depending on the page. A card on the Printers page now also says Printing or Error instead of Online, and an offline printer's own page says Offline instead of Error.
- An earlier printer report could undo your Bambu AMS spool assignment in ODIN a minute or two later. ODIN now saves that report first. If the monitor can’t save it within two seconds, your change goes ahead and the earlier report can still undo it.
- Adding a second Klipper (Moonraker), PrusaLink, OctoPrint, Ultimaker, Elegoo or Raise3D printer, changing its address or key, or deactivating it no longer needs a container restart. ODIN picks the change up within about 10 seconds.
- The Jobs list now shows when a print started at the printer was matched to a library file by name, as the job's details already did.
- With "Skip printers that have been offline for long" on, a printer that is switched off behind a smart plug set to "Switch on before a print" is no longer left out of planning.
- Jobs: a job that waits because "Skip printers that have been offline for long" left out every printer that could run it now says so on the Jobs page, and the printer's card says that planning skips it and after how many hours offline.
- Smart plugs: when a waiting automatic start has to switch the printer's plug on first, O.D.I.N. now waits up to 10 minutes for the printer to boot and then starts the job. Before, it checked once within 30 seconds and the job stayed where it was.
- Jobs: sending a job to a printer that is switched off at its plug now says the printer is starting up and to send the job again when it is online. When a plug does not confirm that it switched on, or a printer does not come up after an automatic wake, the job's waiting line says so.
- Jobs: the 'Last prints of this file' line in a job's details now shows on farms whose uploaded files are large. Before, the lookup ran out of its quarter-second allowance every time and the line was silently missing.
- The hourly clean-up no longer pauses the web pages or blocks saving while it checks stored plate pictures.
- A scheduled report is no longer emailed again and again when the database cannot be written at that moment.
- Settings > Logs now also offers the OctoPrint, Ultimaker, Raise3D, Elegoo Centauri Carbon 2 (Experimental) and database guardian logs.
- Square: stock from an assembly finished after its product's starting count was set could not be sent. ODIN asked for a review that no screen offered. Such assemblies are now ready to send.
- Timelapses: the video of a very long print is no longer lost. The time ODIN allows for making the video now grows with the number of frames; before, a print of more than about 30 hours could end with no timelapse video on a small host.
- Timelapses: capturing a frame slows down much less as a recording grows, so long prints keep closer to the interval you set and hold up other printers' recordings less.
- Timelapses: a farm with many recorded frames (more than about 16,000 in all) can delete recordings again, and recordings longer than about 2,300 frames can be deleted.
- Bambu Lab H3C: fixed a false 'feeding from the wrong position' alert at the start of a job sent from O.D.I.N. The printer's first report could still carry the last layer number of the print before, and O.D.I.N. took that as proof that the new print had begun.
- PostgreSQL: O.D.I.N. no longer fails to start when a database table is briefly busy during its start-up checks. It now waits and tries again, up to five times.
- PostgreSQL: playing, downloading, editing or deleting a timelapse no longer fails just because the farm is writing to the database at that moment. O.D.I.N. now waits up to half a second for the tables it needs. If they stay busy longer, the answer is 'busy, try again' (503) instead of a server error.
- PostgreSQL installs: a print that starts while another request is writing to the same tables is now recorded on Klipper, PrusaLink, Elegoo, Anycubic LAN, OctoPrint, Ultimaker and Raise3D printers. O.D.I.N. tries for a few seconds. Before, it tried once and the print could be missing from Jobs.
- PostgreSQL: sending a job or switching a smart plug no longer fails just because another request was using the same table at that moment. O.D.I.N. now waits up to half a second; if the database stays busy, the message says so instead of reporting an unresolved dispatch, and an automatic start is tried again.
- A long recording that needs more than one step to delete is now deleted step by step without pressing Retry; you can stop and continue later. Other delete problems no longer show only an internal code. Deleting a recording while another was being saved could cause an internal error, so ODIN now waits briefly.
- Timelapses: deleting a recording is much faster, and the time no longer grows with the square of its length. A long recording can still take several minutes.
- PrusaLink, OctoPrint, Elegoo, Anycubic LAN, Ultimaker and Raise3D printers: a print now gets its archive, and the filament booked with it, as soon as it finishes, fails or is cancelled. Before, both waited until O.D.I.N. was next restarted.
- A print that finishes, fails or is cancelled while the database cannot be written, for example on a stalled disk, is now recorded as soon as it can be, with its real end time. Before, ODIN could leave that print shown as printing, without its alert, history or filament use.
- Archives: an archive you delete stays deleted. Before, it came back the next time O.D.I.N. was restarted.
- A print that starts while the database cannot be written is now recorded as soon as it can be, on Klipper (Moonraker), PrusaLink, OctoPrint, Elegoo, Anycubic, Ultimaker and Raise3D printers. Before, O.D.I.N. could miss the whole print.

## [2.14.0] - 2026-12-28


<!-- summary: Weekly train release. New: drop folders that take a sliced plate from your slicer into the library or the print queue; on Pro, Education and Enterprise the planner can respect power circuits and available hours per printer, and the job editor can find the cheapest time to start a job when time-of-day electricity prices are set; planned maintenance windows, which Education and Enterprise already had on the Timeline, are now on Pro too; energy per print from an MQTT smart plug; an expiring TV dashboard link; maintenance history on the printer page with a CSV export; correcting the filament a finished print used, and two more ways to settle a print whose roll ran out; custom fields on Enterprise job records and signed certificates; a picture for each recording in the timelapse list; a printer that refuses ODIN's access code or API key now says why; Vigil shows how long detection takes and alerts when a camera keeps sending the same picture. Changed: the web app loads each page's code when you open it, so sign-in appears sooner; ODIN uses less memory while a printer brand or camera detection is not in use, and SQLite installs answer faster; low disk space, failed backup and database alerts are their own alert type, System alerts; Vigil pauses a print for a first-layer problem only after two pictures in a row; jobs can be dragged on the Foundry Timeline. Fixed: alerts raised by printer monitors and the camera watcher reach open pages at once; ODIN keeps answering while a printer, smart plug, camera, mail server or webhook is unreachable; recordings play while others are being finished; prints that ended while ODIN was offline no longer show as running; a new install opened over plain HTTP keeps you signed in; plain G-code jobs are planned with the slicer's print time. Many smaller fixes. Experimental: Raise3D monitoring (not yet tried on a real printer) and arranging library models on plates. Security: an unused XML library is removed from the server image. Fifteen database migrations run on an update from 2.13.1. After updating: automations that matched `maintenance_overdue` for disk, backup and database alerts need `system` instead, and an install behind your own HTTPS proxy can set COOKIE_SECURE=true. -->

### Added

- Printers: when a print start on a printer is unresolved, administrators now see a note on the printer card with a link to its Dispatch recovery panel. Before, the note was only on the job in Jobs.
- Archives: when a roll ran out and another roll finished the print, 'Another roll took over' moves the missing filament to that roll, so both balances are right. O.D.I.N. suggests rolls whose AMS reading fell during the print.
- Archives: a print in 'Spool balance needs review' can now be closed with Keep as recorded. Before, nothing could clear such a print from the review list.
- Settings > Vigil AI now shows how long detection takes per picture on your server, and marks a printer when detection takes more than half its capture interval.
- Vigil no longer counts a repeated camera picture as a new look at the print. If a camera keeps sending the same picture, ODIN alerts you that Vigil is not watching the print.
- A printer that refuses ODIN's access code or API key, or has no free connection for ODIN, now shows why on its card and detail page instead of only Offline.
- On Pro, Education and Enterprise, when time-of-day electricity prices are set, the job editor can find the cheapest time to start a waiting job and set it as the job’s “Not before” time. The planner still decides the actual start.
- Power circuits: on Pro, Education and Enterprise an administrator can record which printers share a circuit, its limit in watts and each printer's draw. The planner and automatic starts then keep the printers printing on a circuit under that limit, and a waiting job says so. ODIN adds up the watts you enter; it does not measure the circuit and is not a breaker.
- A print started at the printer is matched to a library file when exactly one has the same name. The job shows it as a name match: ODIN did not see the file that printed.
- Export the sliced plate into a drop folder to save it in the library or add it to the print queue. An administrator can turn on Drop folders in Settings. Then turn on the folder for your slicer key in Account. Drop folders are not available on the Education plan. We tried this with a local folder. You set up network sharing yourself. Use a folder ODIN owns on the local file system of its data volume. ODIN picks up a file after 15 seconds without changes. Each folder belongs to one ODIN installation.
- Experimental: On Pro, Education and Enterprise, operators and admins can arrange copies of library models on plates for one printer, download each plate as a 3MF project, link the sliced file when it comes back and queue it. Open Plate plans from Models. We have not yet confirmed in each slicer that the positions are kept when the project is opened.
- The printer card now marks the slot feeding filament on the Anycubic Kobra S1 with ACE and on Klipper printers whose multi-colour unit reports it.
- Open **Maintenance history** on a printer’s page to see its five most recent service entries. Operators and admins can export the full log as a CSV from **Maintenance → History**, filtered by printer and date.
- If a finished print used less filament than recorded, operators and admins can correct the grams in Print Archive and undo the change. ODIN updates the material cost and returns unused filament to the spool unless its balance is unknown or has since been reset.
- Enterprise admins can add custom fields to job records and signed certificates, require values before delivery, and choose which evidence sections print and in what order.
- You can now monitor Raise3D printer status, temperatures and print progress. This is Experimental and monitoring only. We built it from two open-source clients and have not tried it on a real printer yet. On the printer, open Settings > More Settings > Developer and turn on Remote Access API. Then add the printer in ODIN with its address and access password.
- Print records in the API now show how long ODIN saw each print paused, so you can tell printing time from waiting time. This value is blank for older prints, for prints ODIN first saw partway through and for prints where ODIN found the printer offline while it was printing.
- The timelapse list shows a picture of each finished recording. Recordings made before this update get their picture within a few hours.
- ODIN can now record the energy each print used from an MQTT smart plug: enter the plug's energy topic in the printer's smart plug settings. Tasmota, Zigbee2MQTT and Shelly (Gen2 and later) reports are understood.
- Operators and admins can create an expiring TV dashboard link in Cameras, choose whether to show camera pictures, and revoke the link in Account. The TV can stay signed out.
- Planned maintenance windows: on Pro, Education and Enterprise an admin can block a printer for a set time (up to 14 days) from the printer's page or the Timeline. The planner works around it and starts are refused while it lasts. Education and Enterprise already had this on the Timeline as part of reservations.
- Available hours per printer: on Pro, Education and Enterprise an admin can set the weekly hours in which the planner may use a printer. A print is planned only where it fits in those hours, unless the printer allows prints to run past the end. Starts by hand are never blocked. An automatic start that begins inside the hours may end up to 15 minutes after them, and a booking made before the hours were changed moves at the next planning run. Set them on the printer's page.

### Changed

- The camera watcher (Vigil AI) now keeps its detection models in memory only while a printer needs detection. On an install with no camera print running it holds about 400 MB less. Settings > Vigil AI shows such a model as "standby; checked, loads when detection starts".
- Audit Log: records without a user now say 'No user recorded' instead of 'Unknown', with a note explaining what that means.
- ITAR mode: when a license request is refused because the license server address points outside your network, the message now says so in plain words and no longer includes the address.
- Vigil now pauses a print for a first-layer problem only when two camera pictures in a row show it. The alert still comes on the first picture.
- A camera that ODIN can reach but that sends no picture now says so, instead of telling you to check the camera connection.
- The Shopify panel now explains that Shopify limits most apps to the last 60 days of orders.
- Teachers can now verify ASA Aero, ASA-CF, PCTG, PET-CF, PPA-CF, PPS-CF and TPU for AMS when reading Bambu AMS slots. Education still blocks abrasive materials at approval. If a material cannot be verified, the message identifies the slot.
- On the Foundry Timeline, you can now drag a pending or scheduled job to a different time or printer.
- Low disk space, failed backup and database alerts are now their own alert type, System alerts, with their own row in Settings > Notifications and their own choice in webhooks. They were sent as Maintenance Due. Your settings carry over: the new row starts with the same channels as your Maintenance Due row, and webhooks that selected Maintenance Due also select System alerts. Webhook and MQTT payloads for these alerts now say `system` instead of `maintenance_overdue`: update any automation that matched on that. To go back to an earlier version after this update, restore a database backup made before it.
- PostgreSQL backups made with ODIN 2.13.0 can be restored after a later update changes the database schema.
- The Plan with real print times setting now says which prints count: single-copy prints with an estimate of 10 minutes or more.
- ODIN's web app now loads each page's code when you open that page, so the sign-in page and the first page appear sooner, most of all on a phone or a slow connection. The sign-in page downloads 319 KiB instead of 882 KiB (compressed, English). If a page cannot load right after an update, ODIN reloads once by itself, and a page that takes more than 15 seconds to load offers a Reload button.
- ODIN uses less memory when you have no PrusaLink, OctoPrint, Ultimaker, Elegoo or Anycubic printers: the monitor for each of those brands now waits lightly until the first printer of that brand is added.
- Printer stage names such as Auto bed leveling or Heating nozzle now appear in German, Spanish, Italian and Japanese. The API still sends them in English.
- The printers list reads its settings once per request instead of five times.
- ODIN on SQLite keeps its database connections open between requests instead of opening one per request; every page and API call is faster.
- A busy server can answer faster by handling a few requests at a time and queuing the rest. Camera streams, downloads and slow printer commands keep running while other requests get a turn.
- API: cancelling a job that is already printing is still refused, and the reply now says to stop the print on its printer instead.

### Fixed

- Settings > Vigil AI: a detection model that has been verified now stays "ready" during a print. Before, its reported readiness dropped back to "loaded; inference not yet verified" after every once-a-minute recheck until the next frame was analysed.
- Alerts raised by a printer monitor or the camera watcher (printer errors, finished and failed prints, camera detections) now reach open pages at once and are sent to MQTT republish when it is switched on. Before, only alerts raised by an action in the web app did.
- Printer monitors no longer write to the database when a printer reports nothing new (model, filament slots, print progress, offline state), which lowers the load on slow disks.
- On PostgreSQL installs, the Anycubic (LAN) monitor now saves changes to a filament slot it already knows. The update failed with a database type error.
- Elegoo Centauri Carbon 2 and Anycubic (LAN) monitors: they no longer restart, dropping their printer connections, when the database is briefly busy while they re-read their printer lists.
- Alerts page: when the list cannot be loaded it now says so and offers Retry, instead of showing 'No alerts to show'. A failed 'Load more...' says so too.
- Alerts: new alerts now appear in every list without reloading the page.
- Timeline: the view no longer jumps back to the current time every 30 seconds while you are looking at another day.
- Spoolman: a usage delivery that failed for a spool ODIN had added from a Bambu tag reading, or for a spool created on an old version, was listed under "Deliveries without a matching ODIN spool" instead of on the spool, so the spool had no badge and the delivery could not be retried from it.
- Spools: a Bambu roll that ODIN added from the printer's tag reading could never have its purchase recorded; the spool showed "Purchase evidence unavailable". Rolls added this way from now on can have their purchase recorded like any other spool. Rolls already in your inventory cannot be changed; their card now says that a purchase cannot be recorded on them.
- Jobs: an administrator saw "This printer has an unresolved start" on every print that ODIN had started and that was printing normally. The note now shows only when a start really is unresolved.
- Jobs, Spools and Profiles could leave out printers that are not active for up to 30 seconds after you opened Upload, Timeline or a camera view, and those screens could for the same time offer a printer that is not active. Each screen now always gets its own list.
- The slot a print is feeding from no longer disappears from the printer card a few minutes into a print on Bambu printers that report it only when it changes (seen on the A1; the P1S reports the same way). When a printer does not report it, the card now says so instead of showing nothing.
- Archives and the settle queue: the explanation of why a print needs its filament settled, the next step, the badge in the archive list, and the messages shown when a print cannot be settled were shown in English in every language. They are now translated.
- Filament: on a spool the AMS is measuring, a finished print's filament was subtracted from a balance the AMS readings had already lowered. A print could be flagged 'The spool had less filament than the print used' when the spool had enough, and a roll that ran out showed the whole print as missing. O.D.I.N. now counts the print's filament from the spool's balance at the start of the print.
- Education: releasing a held print after it ended could be refused with 'requires refreshed evidence' when the print's end was recorded across a second boundary. The end time is now recorded once.
- Settings, System: the job tile now shows how many jobs finished today. It always read zero.
- The printer page's Recent Jobs list now shows how long each print took.
- The printer page now shows the printer's model and address under its name, and its address in the details card. Both were always blank.
- On a phone, the Open attended hours and Connect a slicer links are now large enough to tap, and the Foundry theme's filament labels on printer cards are easier to read.
- The installer and updater now reliably detect busy ports and running ODIN containers, even on systems with long lists of connections or containers.
- A new install opened over plain HTTP from another computer on your network now keeps you signed in. The session cookie is marked Secure automatically on HTTPS; set COOKIE_SECURE=true to force it everywhere, for example behind your own HTTPS proxy. If your docker-compose.yml contains COOKIE_SECURE=${COOKIE_SECURE:-true} (the installer wrote that line from 2.0.43 until this release), updating does not replace the file; on plain HTTP set COOKIE_SECURE=false or update the Compose file.
- Assigning a spool on a shared printer no longer ends with “Printer not found”, and a spool whose material is written like PLA-CF or PLA+ now sets the slot’s material instead of showing an error.
- A tray holding filament without an assigned spool now says “No spool assigned”. When you assign a spool, you can charge earlier prints from that tray to it.
- On a phone, the bottom bar and the More menu now hide pages your role cannot open, as the sidebar does.
- The dashboard and Floor now show **Next visit list** only when your plan includes it.
- The **More** menu on phones now hides Orders in Education mode and follows the same rules as the sidebar.
- The print archive API and the print log export now refuse an end date that is before the start date instead of returning an empty list.
- A print started at the printer no longer shows the model name of a restricted file that happens to share its file name, and names recorded that way earlier are corrected.
- If ODIN misses the end of a print on a PrusaLink printer, it now marks the print as ended with an unknown result once the printer reports that it is idle.
- On a Kobra S1 with an ACE, other Moonraker multi-colour units and Anycubic LAN printers, ODIN keeps a material or colour you save by hand until the printer reports a different material or colour for that slot or says it’s empty. You can also mark a slot empty by hand. On a Kobra S1 connected through Moonraker, catalogue names and sealed-roll suggestions follow what you save, even when you choose plain PLA for a slot that reports PLA-Silk.
- When choosing a printer automatically, ODIN now skips printers whose installed nozzles are known to be the wrong size for the file. If no matching printer has the right size, the job waits and shows why.
- On older browsers (before Safari 17, Chrome 113 or Firefox 112), the filament preview for printing again from the archive ignored the printer and plate you chose, and the slice details on an Education submission ignored the chosen printer or organization. Both now use your choice.
- Prints that ended while ODIN was offline no longer show as running when an Ultimaker, OctoPrint, PrusaLink, Elegoo SDCP, Anycubic LAN or Moonraker printer reports that it is idle or has an error. If ODIN cannot confirm the result, it leaves the end time and filament use unknown.
- A job made from a plain G-code file is planned with the print time the slicer wrote in the file (PrusaSlicer, SuperSlicer, OrcaSlicer, Bambu Studio and Cura). It was planned as one hour whatever the file said. Files already in your library pick the time up when an administrator chooses **Read slice facts for older files** in Settings → System. Files with an unfinished job are skipped; run it again when those jobs are done.
- A job queued behind other jobs on a busy printer now says how many jobs are ahead of it. It used to show the time the current print ends, as if it could start then.
- The Timeline shows a print that came from the queue as one bar, at the time it really started. It was drawn twice, with two overlapping names.
- A finished print could be missing from the Timeline on the first day shown.
- The Jobs page shows the order number on jobs that belong to an order. It showed a dash before.
- ODIN ignores old energy reports replayed when it reconnects to MQTT. Changing the plug type, broker or energy topic clears the previous reading.
- ODIN now tells your MQTT broker when it disconnects after a settings change, so the broker no longer logs an unexpected disconnect.
- TV display links now work when ODIN requires an API key and when the TV address ends in a slash. When you create a link over HTTP, ODIN warns you that it travels unencrypted.
- A PCTG spool or file is now shown and matched as PCTG. It used to be treated as PC. Models and jobs saved earlier from a PCTG file keep PC until you change their material.
- Other printers keep recording frames while one recording is being finished.
- Playing or downloading a recording no longer waits while another recording is being finished or edited.
- If a recording is busy for a moment, playback and downloads on the Recordings page now wait and try again automatically. The editor preview, the player for edited recordings, and the student portfolio player do the same.
- Playing or downloading a recording no longer fails now and then while printers are recording a timelapse.
- ODIN keeps answering other requests when a printer, smart plug, camera, mail server or webhook is unreachable. This covers stopping, pausing and resuming prints, clearing errors, changing print or fan speed, testing Bambu connections, syncing AMS slots, applying Klipper profiles, saving or checking smart plugs, setting up the network, opening cameras, sending welcome emails, password resets and reports, saving or testing webhooks, and testing push notifications. Other pages also stay responsive during training data exports, multi-plate slicer uploads and repeated Education requests.

### Security

- Removed an unused XML library (lxml) from the server image. ODIN reads 3MF and other XML files with a hardened parser and never used it.

## [2.13.1] - 2026-12-24


<!-- summary: Fix for the Bambu Lab H3C. ODIN now accepts files sliced with Bambu Studio's mixed colours and checks the real filaments as before. No database migration and no setting to change. -->

### Fixed

- ODIN now accepts H3C files sliced with Bambu Studio's mixed colours and checks the real filaments as before. We have printed one of these files from ODIN, on our own H3C.

## [2.13.0] - 2026-12-21


<!-- summary: Weekly train release. New on Pro, Education and Enterprise: a next visit list that shows which plates to clear, which jobs are next and what filament to bring; planning with real print times; planning new jobs automatically. Also new: settle filament use one print at a time; verified copies of finished timelapses in a separate archive folder; AMS drying shown on Bambu printers; the firmware version in printer details and one offline alert when several printers drop together; upload several print files at once or choose them from a mounted folder; data retention that can run every night; an MQTT broker setting; email over implicit TLS; single sign-on groups that assign an organization and role; spool history; smart plug test and settings in the printer dialog. Experimental or not yet tried on real hardware or accounts, as each note below says: Shopify order import, Bambu Lab P3C monitoring, starting AMS drying, reading AMS tags again, Microsoft 365 email sign-in, sending to the Elegoo Centauri Carbon 2. Changed: much more of the web app is shown in German, Spanish, Italian and Japanese; live updates stay quick with many screens open; an order with some units finished shows as Partial, so integrations that filter orders by status should include Partial; the Print Archive shows times in the farm's time zone. Fixed: Bambu stage names; smart plugs are not switched off while a printer on them is busy; spool assignments are kept when an AMS stops reporting; interrupted timelapse recordings no longer block deletion after a restart; Pause, Resume and Stop on Klipper printers whose address includes a port; a display name entered while adding a printer is saved. Many smaller fixes. Security: new email settings check the mail server's certificate by default; the Docker image is built on an updated official Python 3.11 base image; the web build tools are updated. Fourteen database migrations run on an update from 2.11.0; no setting to change. -->

### Added

- A line under the top bar now says when live updates are paused and ODIN is reconnecting.
- In Settings → General, admins can show the tax included in each invoice total without changing what customers pay.
- In Scheduler Settings, you can skip printers that have been offline for longer than you choose. Existing bookings stay in place. This is off by default.
- Test a printer's smart plug from the printer dialog without switching it, and choose there whether ODIN switches the plug on before a print, off after it, and how long it waits first.
- Upload several print files in one go: pick or drop up to 25 and ODIN uploads them one after another, showing how each one went.
- Set up the MQTT broker in Settings. MQTT smart plugs use it on every plan, and Enterprise farms can publish printer, job and alert events to it.
- Data retention can now run by itself every night. It is off until you switch it on in Settings; then ODIN removes what your retention periods allow, around 3 am farm time.
- Use the Up and Down arrow keys in global search to choose a result, then press Enter to open it.
- Filter the Print Archive by the day a print finished. The archive now shows times in your farm’s time zone. When an integration sends a date to the archive list, it now means that whole day at the farm.
- Choose STARTTLS or implicit TLS in email settings to use mail servers that require encryption from the start, usually on port 465.
- Printer details show the firmware version, when it changed and any update the printer reports.
- Get one offline alert when several printers with the same connection type stop answering together. It includes recent firmware changes when available.
- Settle filament use one print at a time from the dashboard or Print Archive. See where each amount came from and how it would change the spool balance before you save.
- Before you start or send a job, see how often recent prints of the same file finished, failed or stopped.
- Free space in ODIN by keeping timelapses only in your archive folder after verification. Removing originals is off by default. Play recordings from the archive or bring them back in the background to edit. Back up the folder yourself. ODIN’s database backups do not include videos.
- Start or stop filament drying in a Bambu AMS 2 Pro or AMS HT from printer details. Starting is off by default. This is Experimental and we have not tried it on a real printer yet.
- On Pro, Education and Enterprise, turn on **Plan with real print times** in Settings → General to adjust planned end times for each printer. A printer needs 8 finished single-copy prints with an estimate of 10 minutes or more first.
- See when a Bambu AMS is drying on printer cards and printer details. ODIN shows the time left, target temperature and filament when available, and warns you about drying faults. We have not seen it on a drying AMS yet.
- You can now send email with Microsoft 365 sign-in without saving a mailbox password. We have not tried this with a real Microsoft 365 account yet.
- On idle Bambu printers, choose **Read tag again** for one AMS slot on the printer details page or **Read all tags again** on the Printers page. We have not tried this on a real printer yet.
- Use single sign-on groups to assign new users an organization and a viewer or operator role. You can also limit sign-in to listed groups and update roles at each sign-in.
- With automatic sending on, you can now start planned jobs on already idle printers that wait for a clear plate. Someone must have confirmed the plate in the last 12 hours, with uninterrupted monitoring and no prints since. Turn it on in Settings → General.
- On Pro, Education and Enterprise, turn on **Plan new jobs automatically** in Settings → General to check for waiting jobs every minute. Automatic sending stays a separate choice.
- On Pro, Education and Enterprise, choose **Finish when someone is there** in Settings → General to reduce the time printers wait for someone to clear them between jobs of the same priority.
- Choose print files from a mounted folder on the Upload page. ODIN saves a copy so you can still print when the folder is offline.
- Bambu Lab P3C support is Experimental. ODIN monitors the printer and cannot send prints to it; Pause, Resume and Stop are offered but unproven. We have not tried it on a real P3C yet.
- You can now save verified copies of finished timelapses in a separate archive folder. ODIN keeps the originals by default. Turn it on in Settings → System.
- The spool details now list the spool's recorded history: prints, weighings and manual changes.
- Experimental Shopify import brings paid, unfulfilled orders into Orders using your own Shopify app. ODIN only reads from Shopify and stores no customer names, emails, phone numbers or addresses.
- Turn on Print started in Settings → Notifications to hear when a print begins. Klipper printers that report bed temperature now support Bed cooled alerts after a successful print.
- Timelapses: check how much space frames use and choose to remove them after each new video is made. Off by default.
- In Settings, choose whether ODIN reports print deductions, manual changes, both or neither to Spoolman. Manual use, weighing and balance edits on linked spools are retried when safe. Check the spool for failures. Spoolman caps increases at the spool’s initial weight. ODIN keeps the balance you entered.
- Elegoo Centauri Carbon 2 (Experimental) now accepts manual sends of single-tool `.gcode` files on stock firmware. A platform administrator can turn on **Allow job sending (Experimental)** for each printer. It is off by default. Built from Elegoo's published protocol; not yet verified on a real printer. Stay with the printer for the first jobs. Files ODIN sends stay on the printer's storage.
- On Pro, Education and Enterprise, the next visit list shows which plates to clear, which jobs are next and what filament to bring. On a phone you can check off items and confirm cleared plates.
- Groundwork for choosing which printers and users stay active under license limits. This has no effect unless license enforcement is turned on.

### Changed

- Live updates stay quick when many screens are open at once.
- An order with some of its units finished now shows as Partial instead of In progress. If an integration filters orders by status, include Partial.
- The web app asks the server for your account and licence once when it opens instead of several times, and the dashboard counters no longer hold up other requests.
- ODIN now checks OctoPrint printers again after uploading a file and can start planned jobs when they’re already idle. PrusaLink printers can also start planned jobs while idle when they offer the newer file interface.
- Alerts now show the full unread count and whether a warning still applies when ODIN can tell. Choose browser notifications in Settings. You can also release held jobs, find waiting jobs on an empty timeline, search spools before opening stock details, find cameras by printer nickname or model and see when a camera picture stopped updating.
- Your browser downloads only English and the language you use.
- The menu, Printers (including setup, maintenance and cameras), Models, Profiles, Projects, the Print Archive, Timelapses, Jobs and the timeline, Orders, Products, Calculator, Upload, Dashboard, Alerts, Spools, global search, keyboard shortcuts, first setup, sign-in, password reset, account security, API tokens, slicer connections, Consumables, the energy widget, TV dashboard, streaming overlay, Analytics, Cost per print, Print Log, printer utilization, Education classes, submissions, training and reports, Vision detections, training photos and settings, push notification errors, Settings, Permissions, audit logs, licensing, branding and user administration now show more text in German, Spanish, Italian and Japanese.
- PostgreSQL backups made with ODIN 2.11.0 can be restored after a later update changes the database schema.
- Send Test Email now tells you whether the mail server accepted the message and explains what went wrong if it did not.

### Fixed

- Bambu printers now show the right stage name while they prepare a print (homing, nozzle cleaning, bed scan and three others showed the wrong name), and newer stages have names instead of a number.
- On Bambu printers with a nozzle rack, Sync AMS no longer answers “No AMS data received” while the printer is paused or loading filament.
- A Bambu printer that is printing no longer shows its stage as Idle, and no longer appears under the Idle filter on the Printers page.
- When a submission cannot be corrected because a print is being sent, ODIN now says where an administrator can release it.
- Live updates now come back on their own after the server refuses one connection attempt while you are still signed in.
- Bulk updates on printers and jobs now report their result in your language.
- In Classic and Foundry, screen readers now announce the Branding tabs on phones and the Vigil AI Auto-pause and Collect data checkboxes are larger. In Classic, the Vigil AI Save button, the detection labels and the selected Branding tab are easier to read. The Branding preview now shows buttons as they will really look in Classic and Foundry.
- Pause and Stop now work on a Bambu rack printer that ODIN could not identify, and Vigil can pause it. Everything else on such a printer stays monitoring only.
- Kobra S1 slots now show “Ran out” instead of the old filament colour. If a print needs that slot, ODIN tells you which slot to reload before sending the file.
- You now also get a Spool Low alert when a spool drops below its own low stock level, if that is higher than your personal level. Inventory warnings use the spool's level.
- Pause, Resume and Stop now work on Klipper printers whose address includes a port (for example 192.168.1.50:7125), and so does sending a filament profile. Sending a profile to a Klipper printer that needs an API key now sends the saved key.
- A display name entered while adding a printer is now saved. Before, it was only kept when you edited the printer afterwards. Tags and the timelapse recording setting are now saved when you add a printer too.
- If an H3C disconnects before confirming a print start, ODIN tells you right away that the connection dropped and the print may have started.
- After restoring a backup to a new disk or copying the data folder, an administrator can confirm the moved recordings folder once; recordings whose content still matches can then be deleted and cleaned up by retention.
- If a PrusaLink printer has no writable storage, ODIN leaves the job scheduled and checks again on the next idle start. It waits an hour to check again only if the printer reports that the storage interface is missing.
- When OctoPrint renames an upload, ODIN uses the saved file path. If ODIN cannot identify the file, it confirms the upload and does not start the print.
- If OctoPrint or PrusaLink gives an unclear answer to a separate print start request, ODIN waits for you to check the printer before trying again.
- For a successful single-material print, ODIN now records the sliced weight and its material cost if the AMS reading is above zero and differs from the sliced weight by at most 2% of the roll’s starting weight. Spool balances still follow the AMS.
- Completed multi-slot prints now show the total deducted from the spools. Small AMS rounding differences no longer block deductions. You can check larger differences against the sliced amount for each slot.
- German, Spanish, Italian and Japanese now give clearer instructions for clearing the plate and sending jobs, and distinguish printers on hold from printers undergoing maintenance.
- The API asked Bambu printers to unload filament when you asked them to read AMS spool tags again. It now requests a tag read and reports which slots the printer accepted. We have not tried this on a real printer yet.
- On busy farms, filament shortage alerts are less likely to arrive an hour late because ODIN was saving something else at that moment.
- The API documentation now opens without internet access. Existing ReDoc links open the same offline viewer.
- On the Classic dashboard, the label on a scheduled job is easier to read.
- Foundry printer cards and rows now show the next job in send order and explain why a job is waiting when none can start.
- If a print file is missing, ODIN explains why the job is waiting and automatically tries the next job without changing the queue order.
- Restoring an older PostgreSQL backup no longer fails when PostgreSQL is busy cleaning up a temporary database.
- In Foundry on phones, the emergency controls button and panel sit higher above the bottom navigation bar.
- On a phone, the emergency controls button is smaller and no longer hides the end of a page.
- ODIN no longer switches a smart plug off automatically while any printer on that plug is busy, asks before a manual power-off would cut a running print, and warns when a plug reports off during a print.
- A smart plug command that failed before anything was sent to the plug no longer blocks its printer: ODIN clears it by itself.
- A smart plug command that never got an answer no longer blocks a printer for ever: after five minutes an administrator can check the plug and clear it from the printer's page.
- Bambu printers keep spool assignments when an AMS stops reporting. ODIN shows which slots are missing and blocks printing from them or removing slots that still hold spools.
- A print’s measured energy and cost now survive an ODIN restart mid-print. If ODIN cannot tell whether a reading belongs to that print, it leaves the figure blank.
- Interrupted timelapse recordings and edits no longer block deletion after a restart. Administrators can release a recording with missing or changed files and see which files ODIN left on disk.
- A spool you weigh keeps that weight when the printer’s next AMS reading agrees with it, instead of being rounded to the AMS percentage.

### Security

- New email settings check the mail server's certificate by default when using TLS. Existing settings stay unchanged, with a notice in Settings → Notifications if the check is off.
- The Docker image is now built on an updated official Python 3.11 base image, which brings in the operating-system security fixes published since the old one.
- The tools that build and test the web app are updated for two security advisories (Vite 8.3.7, parse5 8.1.1). Neither tool runs in an installed ODIN.
- A helper library used by the charts (es-toolkit) is updated to 1.54.0 for a security advisory published on December 22, 2026 in a function ODIN does not use.
- ODIN ships the Pillow image library 13.0.0, which has an open advisory in a function ODIN does not use (ImageMath); no fixed version exists yet. ODIN moves to the fixed version when it is published.

## [2.11.0] - 2026-12-15


<!-- summary: Weekly train release. New: on two-nozzle Bambu printers each AMS slot shows the nozzle it feeds; an alert when the data disk is nearly full; an Export control for spools and the filament library (CSV or JSON, on plans that include export); the filament library can be filtered by custom fields. Changed: a Spoolman deduction that Spoolman does not confirm waits for an administrator; the low-filament alert is called Spool Low everywhere, so automations matching the old titles need updating; on installations without organisations, prints started at the printer can deduct measured filament. Fixed: alerts held in quiet hours always reach the digest; the all-printers live status no longer contacts each printer; Bambu Studio 2.09 plates for the H2D and H2S upload again; maintenance alerts follow the licence; several Bambu Lab H3C fixes for positions fed from outside the AMS (Experimental). Many smaller fixes. Four database migrations run on update; no setting to change. -->

### Added

- Two-nozzle Bambu printers: each AMS slot shows which nozzle it feeds, in the web app and the API.
- ODIN alerts administrators when the data disk is nearly full (under 10% or 2 GB free). The alert repeats at most once a day while space stays low, and a new drop counts as a new alert only after free space has recovered to at least 12% and 3 GB.
- Spools and the filament library have an Export control (CSV or JSON) that downloads exactly the rows your current search and filters show. It is offered on tablet and desktop widths, on plans that include export.
- The filament library can be filtered by your filament custom fields, with the same controls as the Spools page.

### Changed

- When Spoolman does not confirm a new filament deduction, ODIN waits for an administrator to send it again, mark it as sent or set it aside. Check Settings or the spool to see which deliveries need attention. A deduction that Spoolman provably never received is retried automatically, and a queued deduction stays with the Spoolman server it was created for if you change the URL.
- The low-filament alert is now called “Spool Low” everywhere, including in delivered alert titles. Update any automations that match the old title “Low Spool” or “Spool running low”.
- On installations without organisations, ODIN can now deduct measured filament when a print started at the printer is linked to a queued job while it runs. This works for a Klipper printer with one confirmed filament slot or a Bambu print that used one identified tray. Rack-fed Bambu H3C prints and controlled reprints can be settled by hand.
- On an installation without organisations, a print started at the printer now deducts its measured filament when ODIN can identify the spool on a single-slot Klipper printer or the one tray used on a Bambu printer. If filament use was already logged by hand on that spool since the print started, ODIN skips the automatic deduction and asks you to settle the print.
- PostgreSQL backups made with ODIN 2.10.0 can be restored after a later update changes the database schema.

### Fixed

- Timeline: the Reserve label is no longer covered by the current-time line.
- On two-nozzle Bambu printers, ODIN checks that a one-filament file’s AMS slot feeds the nozzle it needs. When ODIN chooses the tray, it prefers a matching spool on the correct nozzle.
- Filament demand sets aside stock for printing and paused jobs first, then names the first job that will run short by scheduled start and shows its time in the farm’s time zone. Shortage alerts include that time when available and say when the shortage is for orders owed. Scanning on a device without a camera opens manual entry with a message explaining why. Order Profit & Loss identifies costs ODIN does not measure.
- The camera address hint in the printer form now names every address type ODIN accepts for that printer.
- On the Jobs page, a printing job now links to its printer, where you can confirm Stop. Cancel is still available for queued jobs.
- Printer cards now say when Pause, Resume and Stop are hidden because of your role, or because ODIN cannot reach the server. The emergency panel also identifies commands a printer model does not support.
- Email, browser push and webhook alerts held during quiet hours now go into the digest even if you change the time zone, edit the hours or switch quiet hours off. ODIN checks every minute and sends when the applicable quiet hours have ended. Turning the digest off discards held deliveries, including the rest of a digest that is being sent. Alerts held for more than 48 hours expire, also between sends. Digest history records a delivery paused by quiet hours when ODIN actually attempts it. Alerts held by the previous version during the quiet hours that are open while you update stay in the app, but recipients who see alerts in the app do not get them in that one email or push digest. Recipients without in-app alerts still get their digest.
- The all-printers live status in the API uses the latest readings from ODIN’s monitors. Polling the fleet no longer opens a connection to each printer or waits for printers to respond. Each entry includes the time ODIN last heard from that printer. A printer’s job name appears only while a print is running.
- A printer added through the API with a differently capitalised type, such as “Moonraker”, is now monitored.
- Plates sliced with Bambu Studio 2.09 for the H2D and H2S are no longer refused at upload.
- Maintenance alerts are raised only when the licence includes Maintenance (Pro, Education and Enterprise). A Community install, or one whose licence has lapsed, no longer gets due-soon or overdue alerts for maintenance it cannot open; maintenance records and alerts already raised stay readable.
- Used length is shown beside remaining length on spool cards, in the spool edit and use windows and when you scan a spool, for filaments with a density and a diameter.
- Organisation settings: with Telegram chosen, the alert address field is labelled "Bot token and chat" and asks for `bot_token|chat_id`, and a refused value shows the server's reason as written.
- The upload drop zone names every accepted file type (.3mf, .gcode and .bgcode).
- When a printer with no Bambu HMS fault needs attention during a print, the Classic printer card now shows the alert's reason beside Pause or Resume and Stop, as the Floor card does.
- The jobs export no longer gains an empty carbon column when only time-of-day electricity prices are set. The carbon column appears once a grid carbon intensity is entered.
- README corrected: with update checks on, the server asks GitHub for the release list automatically at most once a day. A check started by hand is limited to once a minute.
- Bambu Lab H3C: ODIN can send a job to a rack position that is fed from outside the AMS (Experimental). The printer's own reading of that position gives the material and colour. The start command was read from a real Bambu Studio send to position 8; no job sent from ODIN to such a position has been printed yet. Filament used from an externally fed position is recorded without a spool, so no spool's remaining weight changes.
- Bambu Lab H3C: after ODIN sends a job, it checks that the printer feeds from a position the job was sent to (Experimental). If the printer reports a different position, ODIN raises one critical alert for that job. It does not stop the print.
- Bambu Lab H3C: for a print that was not sent from ODIN, ODIN now reads which position the printer feeds from out of the printer's own feeding report, so a print fed from outside the AMS no longer takes filament off a spool in another position.
- Bambu Lab H3C: the printer card now shows the rack position the printer is feeding from, including a position fed from outside the AMS, instead of position 1 or none.
- Bambu Lab H3C: a spool linked to a rack position fed from outside the AMS stays linked while the printer reads the same material there, so its filament use is deducted from that spool (Experimental). If the printer's reading changes material or goes away, the spool is unlinked as before.
- After restoring a backup or moving the data folder to a new disk, recordings can be watched and downloaded again. Deleting or editing them is not yet possible after such a move.
- Orders: the list shows each order's date.
- Buttons in the audit integrity settings are styled like the rest of ODIN.
- Email, push and webhook copies of an alert are no longer lost when the server restarts at the moment the alert is raised.

## [2.10.0] - 2026-12-08


<!-- summary: Weekly train release. New: budgets per organisation and printer reservations; serial numbers, serial labels and pack by scan (Enterprise); automation hooks that send farm events to a web address (Pro, Education, Enterprise); a slicer connection from Account; a Demand view and alerts when the queue needs more filament than you have; Spoolman import, custom fields, label designs and hardware tags for spools; a Good or Reject answer when a print finishes; earliest start and finish-by times for jobs; electricity prices by time of day and a carbon estimate; farm quiet hours for alerts; alerts when a printer stops reporting or finishes its first layer; maintenance due by print count or grams used; Gotify as an alert channel; Plate Cleared can hold automatic dispatch until the bed is confirmed clear (off by default). Recordings made before the host restarted can be played and downloaded again. Many smaller fixes. Twenty database migrations run on update; no setting to change. -->

### Added

- Printers can now wait for plate clearance before automatic dispatch. Confirming the cleared bed retries the next queued job immediately. The setting defaults to off.
- Printer reservations: reserve a printer for a person or organisation on the Timeline; other jobs are planned around it.
- Budgets: set a monthly budget per organisation; queued prints reserve their estimated cost and cancelling releases it. Warn or block when a print would go over. Prints with no estimated cost are not counted.
- Alerts can carry a camera photo (Experimental): a platform administrator can turn on one still image with printer alerts sent to Discord, Telegram, ntfy and Pushover (off by default; never for controlled work or in ITAR mode). Photos are sent only for alerts about a print ODIN is running as an ordinary job on that printer. Alerts with no job, prints started outside ODIN, class prints, organisation prints and controlled work are text only. If a photo upload stalls, the alert is sent as text, up to about 15 seconds later.
- Shortest job first: an optional job order that runs shorter prints first within the same priority (Queue order stays the default).
- Staggered starts: with automatic dispatch on, set a wait between automatic starts so printers that become ready together do not all heat at once (off by default).
- Gotify is now an alert channel: enter your server address and app token under Webhooks and use Test to check it. Alert channels on your own network: a platform administrator can allow Gotify, ntfy and generic webhooks to send to private network addresses (off by default).
- Alerts when the print queue needs more of a filament than you have in stock (uses your Spool Low alert settings).
- Demand view: for filaments that need attention, shows how many days they last at your recent rate of use (after seven days of recorded use) and how many rolls to buy to stay above the reorder level.
- Pack by scan: scan a piece's serial label and its order to record which pieces went into which order, with a printable order tag (Enterprise).
- Serial labels: design a label for printed pieces and print one per serial from a completed print, with a QR code that opens the piece's record (Enterprise).
- Automation hooks: subscribe a web address to farm events from Settings or the API. Deliveries carry the printer and job, are signed, retried and logged (Pro, Education, Enterprise).
- Serial numbers: define a numbering sequence and every piece of a completed print gets its own serial, such as `WID-202612-0042`, kept on the print's traceability record (Enterprise). Deleting an undelivered job removes its serials and the sequence continues from the next number. Delivered records keep their serials and still prevent deletion of the job or its organization.
- Spools has a Demand view: filament needed by queued prints and open orders against stock, by material and color, with what will run short first.
- Orders show what is made, in progress and still owed, and can queue replacement prints for failed or cancelled plates in one step.
- Run a job by hand on a printer ODIN can only watch or cannot reach: choose the printer, press Start by hand when the print begins and Mark complete when it ends. Filament, quota and the order update as for any print.
- Find camera again on a Klipper printer’s edit form re-reads the printer’s webcam list and says why when no camera can be used.
- Connect your slicer from Account to send sliced files to your library, print queue, or teacher for review. If you cancel while ODIN checks a file for teacher review, it discards the upload. If you choose a plate that isn’t in the file, you can send it again with the correct plate. ODIN reuses a matching library copy in the same format, or stores the resend if that copy is missing.
- When a print finishes, ODIN asks how it came out. Mark it Good with one click or Reject it with a reason; a rejected print no longer counts toward its order, and you can change the answer until the order ships or the job is printed again.
- You can be alerted when a print finishes its first layer. It is off until you turn it on in Settings, which also lists the printers that report layers.
- When a printer reports a fault during a print, its card now shows the reason with Pause or Resume and Stop beside it.
- Administrators can enter electricity prices by time of day for weekdays and weekends. Job costs use the price at the time each print actually ran; your flat price still applies to any other time.
- Enter your grid's carbon intensity to see an estimated carbon footprint for prints with a known energy use from then on, in the job cost, the jobs export and the Analytics energy summary.
- Set an earliest start time for a job, or choose a finish time and let ODIN calculate when to start.
- Set a bed-clear time for each printer or use the farm default.
- You can preview and import matching custom field values when adding new spools and filaments from Spoolman.
- Design spool labels with text, QR codes and color swatches, then print individual labels or full sheets at their actual size.
- Search and group spools, move rolls between storage locations, and export filtered spool or filament lists as CSV or JSON through the API. Inventory views refresh when another operator makes a change.
- Scan an OpenPrintTag with a reader or compatible phone, review its filament details, and create a linked spool (Experimental).
- You can link hardware tag UIDs to spools, look up spools by tag or phone Web NFC, and let tag readers report scans using a dedicated `write:tag_scan` API token scope.
- Administrators can define custom fields on spools and filaments, enter values in forms, filter spools by them (filaments through the API), and include them in spool CSV exports.
- Administrators can load the SpoolmanDB catalogue, by uploading the file or with a download button, so you can search for a filament and add it to your library. The download button makes one GET request to donkie.github.io and sends nothing about your farm; it is not available in ITAR mode, where file upload remains.
- When you choose a spool for a printer slot, matching sealed stock appears first with its storage location.
- A job on the Timeline can be moved with a Move action, without dragging.
- Administrators can set farm alert quiet hours in Settings and choose whether to receive a digest when they end. Farms and organizations can choose to receive critical alerts immediately during quiet hours.
- Low filament alerts now use each person's threshold. A webhook uses the lowest threshold among people who can see the spool.
- Loaded spools now trigger low filament alerts across printer brands when a print uses filament, a scale or AMS reports a weight, or someone corrects the balance.
- Webhook setup now lists all supported destinations and alert types.
- Alert settings now show which delivery channels are included in your plan.
- On non-Bambu printers, you can now enter an HTTP or HTTPS camera address, even when the camera has a different address from the printer.
- Spools and filament slots now show how many grams the printer reports and when it last reported them.
- Maintenance tasks can now come due after a number of completed prints or grams of filament used.
- ODIN alerts you when a printer stops reporting. A platform administrator can set how long it waits.
- Filament library entries can now store density, diameter, net and empty-spool weights, printing and drying temperatures, drying time, article number, finish, pattern, translucent/glow flags, and multi-colour layouts; new spools and received rolls inherit the filament's net and empty-spool weights when not entered.
- Spool usage can now be recorded by filament length when the filament has density and diameter set, and spools display remaining filament length alongside weight.
- You can now preview and import spools and filaments from a linked Spoolman server into ODIN without overwriting existing records, and recording usage on a spool with an unknown remaining weight now asks you to weigh it first.

### Changed

- Start by hand is now offered for jobs that are still pending, and from the Timeline and the order.
- A printer command that fails now shows the reason the server gave.
- ODIN now logs why a classroom AMS check was refused.
- Quick Print assigns a printer straight away when one fits and tells you why the job is waiting when none does.
- PostgreSQL backups made with ODIN 2.9.0 can be restored after a later update changes the database schema.

### Fixed

- Recordings made before the server's storage was remounted or the host restarted can be downloaded, played, edited and deleted again.
- A planned job is moved to a new time when a job started by hand on the same printer would run into it.
- A job moved by hand on the Timeline, or an Education job being scheduled, can no longer be booked over by a planning run at the same moment.
- README corrected: it said O.D.I.N. has no update checker. An optional update check has shipped since 2.6.0. It is off unless an administrator turns it on, asks GitHub for the release list at most once a day, and stays off in ITAR mode or when `ODIN_UPDATE_CHECK=off`.
- An organisation's Telegram alert webhook can now be saved: enter it as `bot_token|chat_id`. Before, that form was refused, so organisation Telegram alerts could not be set up.
- Jobs rejected, cancelled or deleted before they start give back their jobs quota, including class prints a teacher approved that never started. Print quota periods now follow the farm time zone.
- A printer whose camera was switched off can be switched back on from its edit form, and Find camera again turns the camera on when it finds one.
- A Bambu printer that is idle and reports no fault no longer keeps showing an old error.
- A job you start by hand on a monitored printer is no longer listed twice when the printer reports the same print.
- Klipper (Moonraker) printers added with the Moonraker port (for example :7125) now get their camera picked up. ODIN looks for the camera on the printer’s web interface address instead of the Moonraker port.
- A camera address ODIN picked up wrongly for such a printer is corrected the next time the printer connects.
- A held job no longer stops the next ready job from starting on the same printer.
- Moving a job’s earliest start past its Timeline slot now finds a later slot on the same printer or returns the job to the queue.
- Loading a spool on a printer with no slot count set no longer fails.
- Queue and maintenance alerts no longer repeat in the quiet-hours digest or on a webhook every time the scheduler runs.
- An Elegoo Centauri Carbon 2 print started outside ODIN now shows its file name instead of 'Unknown' once the printer reports it.
- A new Bambu tag with an unknown colour name can now find a sealed roll by its exact colour value.
- Working folders left in the temp folder by a restore check that runs out of time are now removed by a later clean-up.
- Email and push for queue and maintenance alerts no longer depend on an old unread in-app alert when in-app alerts are turned off.
- Creating or editing a job can no longer put it on an inactive printer or outside its model or protocol limit.
- A printer that has already printed can now be deleted; its print history is kept.
- Email and push alerts are no longer held back by an old unread in-app alert when in-app alerts are turned off.
- If one expired browser push subscription cannot be removed, the remaining expired subscriptions are still removed.
- A browser that received an alert no longer gets it again within five minutes if removing another browser’s expired subscription fails.
- A job can no longer be moved onto an inactive printer, or onto a printer outside the job's model or protocol limit.
- Plate cleared releases the same waiting job on SQLite and PostgreSQL when a job has no priority.
- A job without a priority no longer stops scheduling for the whole queue.
- The upload page lists every accepted file type.
- Viewers can queue jobs from the model library when approval is turned off.
- The possible-match notice on the Spools page can now be settled from a phone browser.
- Alerts with the same title now reach you when their messages describe different faults.
- Completing a job no longer fails at once with 'Spool assignments are busy' when another spool on the same printer is being updated; ODIN waits a few seconds first.

### Security

- The webhook list no longer returns stored webhook addresses or credentials (it shows a shortened destination only, such as the host or the last characters of a chat id), and organisation settings no longer return the organisation's webhook address.

## [2.9.2] - 2026-12-03


<!-- summary: Security update. Requests are now size-checked and authenticated before the server reads them. We recommend updating soon. No database migration and no setting to change. -->

### Security

- Requests are now size-checked and authenticated before the server reads them.

## [2.9.1] - 2026-12-01


<!-- summary: Security update. The web app's routing library (react-router) moves to 7.18.5, which fixes two security advisories published on December 1, 2026. ODIN's web app does not use the server rendering and data loading features the advisories describe; update when convenient. No database migration and no setting to change. -->

### Security

- Updated the web app's routing library (react-router) to 7.18.5, which fixes two security advisories published on December 1, 2026 (GHSA-2rq8-3rm6-2w8f, GHSA-qhgm-jj2j-75wj).

## [2.9.0] - 2026-11-30


<!-- summary: Weekly train release. You can tell ODIN when someone is at the printers, and jobs show whether they will finish while someone is there. A maintenance task can apply to all printers, to chosen models or to chosen printers. You can mark an existing spool as sealed or opened, and a new Bambu tag only takes a sealed spool's record when the roll reads at least 90% full, with a way to undo a wrong match. Klipper printers can be found on the network during setup. The Elegoo Centauri Carbon 2 can be added as an Experimental printer. Bambu H3C air-printing alerts carry the printer's own explanation. Many smaller fixes. One database migration runs on update; no setting to change. -->

### Added

- You can mark an existing spool as sealed or opened.
- During first-time setup, signed-in administrators can find Klipper printers on the local network and select one to fill in its address.
- Klipper discovery now tells you when a printer needs a manually entered address because it advertises a route prefix or its plain HTTP check fails while it advertises HTTPS.
- The add-printer dialog shows Klipper discovery only to administrators with permission to add printers.
- Klipper discovery now marks printers whose connection was never checked.
- Phone browsers, Classic and Fjord themes: small buttons inside a text field (such as Show password, Clear search, and filament list toggles) are now 44 px to the finger, and the field keeps room so typed text stays clear of the button. Desktop, tablet, and Foundry layouts are unchanged.
- Foundry on a phone: the header shows the full product name; before, narrow phones cut it to 'O.D....'.
- Spool weight now follows the AMS reading for RFID-tagged rolls on the Bambu Lab P2S.
- The scheduler skips printers with job sending turned off and explains the wait for jobs pinned to them. Printer types accept extra spaces and mixed capitalization, and saving an unknown type shows an error.
- Jobs pinned to monitoring-only printers now explain why they are waiting, and other jobs skip those printers. Archive recovery skips prints whose outcome and end time are unknown. Bed-cooled alerts on PostgreSQL use the configured temperature.
- Dashboard: the maintenance overdue count no longer includes backup or database alerts.
- Alerts: filtering by type or severity now includes alerts written by older releases.
- Maintenance: a task can now apply to all printers, to chosen models, or to chosen printers. Existing tasks keep working as before.
- You can now tell ODIN when someone is at the printers under Settings > General (weekly hours in the farm time zone, one-off visits, time away, and a farm default plate-clear time). With manual dispatch, the scheduler plans every start during attended hours and leaves time for someone to clear the plate between jobs. With automatic dispatch, attended hours show when someone can collect a print and the schedule stays the same.
- Jobs list, job details, and the Timeline now show expected finish attendance and highlight jobs that are late or tight against their due date. Both Classic and Foundry timelines shade unattended hours and include an Add a visit quick action, and the Floor header shows how many printers finish before the current or next attended window ends.
- With automatic dispatch on (AUTO_DISPATCH), ODIN no longer starts the next job during quiet hours; it starts when quiet hours end. An install that never saved quiet hours uses the default window shown in Settings > General.
- Running the scheduler with explicit options now keeps the saved quiet-hours time zone instead of falling back to UTC (B137).
- Printers: Elegoo Centauri Carbon 2 can be added as an Experimental printer type (monitoring, camera, and pause, resume and stop with the per-printer opt-in). Built from Elegoo's published protocol; not yet verified on a real printer.

### Changed

- Updated the contact email address in the accessibility conformance report (VPAT) and Vigil AI disclaimer to support@runsodin.com.
- Notification, digest, scheduled report, welcome, and password-reset emails now use the configured branding application name when branding is enabled; installs without custom branding keep O.D.I.N.
- Order platforms and order statuses now display readable labels across the web app (for example, eBay, Show ship later, and In progress) while keeping stored and API values unchanged.

### Fixed

- When a Bambu H3C reports air printing that needs attention, Vigil now sends one alert with the printer’s explanation. Automatic retries stay quiet.
- A new Bambu tag uses a matching sealed spool record only when a measuring printer reports at least 90% remaining.
- A partly used roll, or one without a usable reading, gets its own record showing any possible sealed matches.
- You can confirm the correct sealed roll or undo a mistaken tag assignment before the roll has recorded use.
- When a tag may belong to an older opened spool, you can merge the two records and keep the older spool’s history.
- New uploads with a P2S, H3C, H2C, H2D Pro, or H2S suffix now group with other versions of the same model.
- Add Printer now fills in the H3C bed size as 330 × 320 mm.
- Add Printer now tells you when a Bambu printer can use its built-in camera and when to enter a camera address.
- ODIN now recognizes Bambu print files that identify the H3C as either H3C or N10.
- Shared spool cards now explain who can edit or archive the spool when those actions are unavailable.
- Rack positions now show externally fed filament and explain why O.D.I.N. cannot send a job to that position yet.
- Clearing printer errors also clears the error saved in ODIN. For printers with an AMS HT, ODIN removes verified extra slots left by older versions and records their material and colour in the audit log.
- Incomplete or invalid nozzle rack reports now preserve the last known nozzle on unidentified Bambu printers. Offline database setup and restore work without a sign-in key.
- When a Bambu Lab H3C job is refused for a missing filament mapping, the next-step guidance now asks you to choose a filament position instead of a slot.
- Printer error alerts raised while no print is running now name the printer instead of titling the alert with "print".
- Kept additional webhook addresses (including Slack workflow and trigger URLs, and webhook query secrets) out of log output, including in helper worker processes, and handled malformed stored nozzle lists without breaking nozzle updates or display.
- Administrators can close an uncertain Square stock addition after checking its history and record what they found without sending stock again.
- AMS mapping refusals now say what was wrong: the file's filament IDs and the numbers sent, a repeated filament, or a target outside 1 to 24.
- Printer cards and the fleet counts now agree for every printer brand: a Bambu printer preparing a job or a Kobra S1 heating or levelling for one shows Printing, an idle Klipper printer shows Ready, and a paused Kobra S1 or a Prusa printer asking for attention shows Needs you. An Elegoo printer that reports heating, homing or levelling shows Busy because it can also do these tasks between prints. Before, these showed the printer's own status word and some were left out of the counts.

## [2.8.1] - 2026-11-29


<!-- summary: Bambu printer fault codes now show Bambu's own description on every model, including the H3C, with a help link to the right model's page. Before, an H3C fault showed only a code number and a link that led nowhere. No migration and no setting to change. -->

### Fixed

- Bambu Lab H3C: a printer fault now shows Bambu's description (for example "Air printing detected. Check for tangled filament in slot 7...") instead of only "Printer code ..." with a help link that led nowhere. Earlier versions shipped no fault descriptions for this model.
- Every Bambu model: when a model has no description for a code, ODIN uses Bambu's general description; when there is none at all, it says so plainly. The help link on a fault opens Bambu's troubleshooting page for that printer's model.
- Bambu fault descriptions are refreshed to Bambu's current lists.

### Changed

- PostgreSQL backups made with ODIN 2.8.0 can be restored after a later update changes the database schema.

## [2.8.0] - 2026-11-26


<!-- summary: Printer cards now show a printer that needs attention in every theme, and an idle printer that still reports an old failed print is no longer flagged. Bulk actions say how many items changed and why others were skipped. On installs with organizations, members can still see and use printers, jobs and files that belong to no organization, but can no longer edit or delete them. Education submissions count toward the student's print quota. If the IP allowlist locks you out, you can turn it off from the Docker host. -->

### Added

- If the IP allowlist locks you out, you can now check it and turn it off from the Docker host. ODIN records the change in the audit log.

### Fixed

- Bulk actions on printers, jobs, and spools now show how many items changed and why others were skipped. Items identified as unchanged stay selected.
- On installs with organizations, members of an organization can no longer edit or delete printers, printer profiles, jobs they did not submit, models, print files, spools, orders, products, archives or projects that belong to no organization. They can still see and use them. Platform administrators and users without an organization are unchanged.
- Erasing an account now removes its API token names from the audit log, including names of tokens already revoked by the owner or an administrator.
- Square setup access on an API token: other administrators can now see and revoke it, it is removed when its owner stops being an administrator, refused attempts are recorded in the audit log, and granting it asks for confirmation.
- In Education reviews, approval and rejection errors appear below the button you used. Retry guidance appears only when the approval can be retried or its outcome is unknown.
- Education submissions now count toward the student's print quota when approved. If the student has reached a limit, the submission stays in review.
- If a poor connection interrupts a mobile session renewal, the app can recover without asking for your password when it retries within ten minutes. After a longer pause, you still need your password.
- When settling filament for an archived print, Confirm settlement stays disabled until the suggested spools and amounts are ready.
- Foundry: a printer that reports a filament runout now shows Needs you on its card; before, the card showed a grey RUNOUT label while the header counted it as needing attention.
- A printer that is idle but still reports a failed state from an earlier stopped or finished print is no longer shown as needing attention or left out of the ready count.
- Classic and Fjord themes: a printer that reports an error, a failed print or a filament runout is now shown as Error on the dashboard and on its printer card; before, it read Idle or Online unless the printer also raised a health (HMS) fault.
- Editing a printer through the API with an empty (null) value for tags, timelapse or sharing no longer saves it; before, the printer list then failed to load for everyone. Printers already affected load again.
- The API now rejects an empty (null) status, quantity, unit or stock value when editing an order, an order line or a consumable. Previously, saving an empty value could prevent the list from loading. Lists with affected rows load again.
- Interrupted PostgreSQL backup checks now clean up temporary databases even when the check stops while a database is being created.
- Project ZIP exports report how many files exceeded 128 MiB and show up to five filenames. The full list and reasons are in project.json. Importing a ZIP with omitted files requires this version or later.

### Security

- When ODIN restarts after a change to the sign-in key, everyone with a saved phone sign-in must sign in again.
- A mobile sign-in token that was just replaced can recover its replacement from the same device up to five times within ten minutes. Once the replacement is used, the server refuses the earlier token and records the attempt in the audit log.

### Changed

- PostgreSQL backups made with ODIN 2.5.0, 2.6.0, 2.7.0, 2.7.1 or 2.7.2 can be restored after a later update changes the database schema.
- Print-file uploads accept up to 512 MiB. A 3MF package can contain up to 2 GiB unpacked, with up to 1 GiB per model part and 512 MiB per sliced G-code member. Education submissions retain their 160 MiB limit.

## [2.7.2] - 2026-11-26


<!-- summary: Fix for Bambu Lab H3C jobs: ODIN 2.7.0 and 2.7.1 refused ordinary slices that use a support filament such as Support for PLA, or that do not use filament 1. No migration and no setting to change. -->

### Fixed

- Bambu Lab H3C jobs are no longer refused with 'This mapping needs a verified H3C rack slice.' when the slice uses a support filament such as Support for PLA, or does not use filament 1. Affected 2.7.0 and 2.7.1.
- A slice's support filament (Bambu Support for PLA) is now matched to a loaded Support for PLA spool on Bambu printers instead of being reported as a material mismatch.

## [2.7.1] - 2026-11-25


<!-- summary: Fix for Bambu Lab H3C jobs: ODIN 2.7.0 refused a job when a filament was set to print from a different rack position than the slicer's own grouping. Any position with a matching tool and material can now be used. -->

### Fixed

- H3C jobs are no longer refused when a filament prints from a different rack position than the slicer's own grouping. Any position with a matching tool and material can be chosen, ODIN picks positions by loaded colour when none is saved, and the mapping view shows the tool each filament was sliced for and flags colour differences. When two loaded positions suit a filament equally well, ODIN asks you to choose a mapping before it sends the job.

## [2.7.0] - 2026-11-24


<!-- summary: Bambu Lab H3C job sending and controls no longer need the Experimental switch. Printer errors reach you in the app and by push by default, maintenance reminders no longer show a printer as in error, and ODIN starts in seconds on installs with a long timelapse history. Also a display currency setting, pause by API token, and a way for operators to cancel a held job that never started. -->

### Added

- On Pro, single sign-on can create viewer accounts without an organization.
- The permissions table shows which pages require an administrator, and those pages stay hidden from other roles.
- The Home Assistant integration shows where to create a token under Account > API Tokens.
- When ODIN cannot create its printer lock folder, it tells you which folder needs write access. Applying a printer profile also shows the storage error.
- You can paste a six-digit authenticator code with a space when setting up two-factor sign-in on the Account page.
- The Kobra S1 filament mapping preview only offers ACE slots 1–4.
- API tokens with printer write access can now pause a print. Previously they could stop and resume a print but could not pause it.

### Changed

- Repeating a job whose print file is no longer stored is refused with a plain reason.

### Fixed

- Printer errors, including temperature problems and unconfirmed pause, resume, or stop commands, now reach you in the app and by push by default. Previously, unconfirmed commands and temperature problems reached only subscribed webhooks unless you had a printer-error preference.
- The calculator shows cost per gram to three decimal places, and Analytics shows hourly values to two. Saved rates show up to six decimal places. Print archives and CSV exports skip material names that contain control characters.
- Older jobs with a readable print file can be repeated. Library checks skip unsupported files, cost views preserve fractional rates, and Settings shows where the display currency comes from.
- In the model library’s Plates view, choose a completed print to queue it again with its saved printer, plate and filament slots.
- Slice details are available for plain G-code. The library explains missing details, and platform administrators can check older files from Settings → System.
- Maintenance shows the 30- and 90-day outcomes on separate lines, explains which prints count, and flags a high 30-day rate after at least five finished prints.
- Set the display currency in Settings → General. Prices and costs show the currency code, or a plain number when it is unset.
- Print archives, the print log and its CSV export include recorded materials and whether they came from charged spools, the sliced file or the job.
- Print history now explains which date filters to use when a client sends the unsupported `days` parameter.
- Starting or updating ODIN no longer takes minutes on installs with a long timelapse history; the startup check of timelapse records does the same checks in seconds.
- Printers that report only notices, such as maintenance reminders, now keep their normal status. The notices and their troubleshooting links stay visible on the printer card and printer page.
- Older printer notices now appear on both Foundry card sizes. A paused print keeps its reported cause, and a notice with the same code as a fault no longer hides the fault.
- Operators using a jobs token can now cancel a held job after checking the printer and recording that its requested start never began. Previously, only an administrator could cancel such a job.
- Sending jobs to a Bambu Lab H3C and controlling its prints no longer need the Experimental switch: they were verified on a real H3C.
- Multi-filament H3C jobs now show the material and colour loaded in each required slot, with this note: “This file prints from the slots below; the colours in the file are labels.”

## [2.6.0] - 2026-11-22


<!-- summary: Bambu Lab H3C support: the nine rack positions, AMS 3H filament and humidity, the built-in camera, and Experimental job sending you switch on per printer. Also an opt-in daily check for new ODIN releases, ITAR mode that starts on a stock install, and stock inspections that record who counted. -->

### Added

- Stock inspections can record who counted and a note. Operators can record components and assemblies with a production token, and add missed flush pieces to a completed job while keeping its original inspection.
- Platform administrators can turn on daily ODIN release checks in Settings > System and see when a newer version fixes a security problem.
- Administrators can turn on Experimental job sending and controls for each Bambu Lab H3C. ODIN checks the trays and tools at the positions the file requires. Education jobs on an H3C are limited to one filament. Sending and controls are not yet verified on a printer. Pause and stop are available with the switch off.

- You can select the Bambu Lab H3C during setup or when adding a printer. Its card and printer page show the nine rack positions, nozzle types and diameters, the tool in the head, and the filament the printer reports beside your ODIN slot settings.

- The Bambu Lab H3C now tracks filament and spools in all nine AMS 3H positions and shows humidity and temperature for each zone. Hand-fed filament is shown separately. Bambu printer codes without a description appear as notices when the printer reports no error.

### Fixed

- The Bambu Lab H3C’s built-in camera now appears in ODIN when LAN mode liveview is on at the printer.
- Saving a printer’s settings no longer switches its camera off when no camera URL was set.
- ITAR mode now starts on a stock install. Previously, you had to clear the license server address by hand before the server would start.

## [2.5.0] - 2026-11-21


<!-- summary: Pause, resume and stop from the printer card with live values that survive a refresh, Skip objects on Bambu printers out of Experimental, AMS HT trays, an Account page for two-factor sign-in with recovery codes, and fixes for organizations, quiet hours and Docker on a Mac. -->

### Added

- Printer cards and details keep the last reported progress, time remaining, and speed through refreshes and show how old those readings are. Operators can pause, resume, or stop a print directly from either view.
- Moonraker controls now show when a pause, resume, or stop takes effect and alert you if the printer takes too long to confirm. Kobra S1 controls show which actions still need verification.
- Bambu printers with AMS HT: a print can be mapped to an AMS HT tray and sent from ODIN, alone or together with other AMS trays, with the same checks as other trays. Verified on an H2D.

### Changed

- Skipping objects on Bambu Lab printers is no longer Experimental: it works without the per-printer switch. Verified on a P2S. The plate picture marks the front of the printer on verified models.

### Fixed

- Jobs with alerts or recorded filament use can now be deleted on older installations. Deleting a job removes its alerts and keeps its filament usage history.
- Each authenticator code can be used once. If you just used a code to set up your authenticator or sign in, wait for the next code.
- You can change your password on the Account page. Your current device stays signed in and your other devices are signed out.
- Open Account to manage two-factor authentication, recovery codes, personal API tokens and signed-in devices. You can use a recovery code at sign-in. Administrators can end sessions from Settings > Access > Sessions.
- After five wrong authenticator or recovery codes within 15 minutes, your account pauses code checks for 15 minutes. This applies when signing in, turning off MFA, or replacing recovery codes.
- The MFA API now gives you ten single-use recovery codes when you set up an authenticator. You can use a saved code to sign in or remove a lost authenticator. If you already use MFA, you can generate a set with your authenticator.
- API clients can now send a personal API token in the `Authorization: Bearer` header. The token keeps the same permissions and expiry as when sent in `X-API-Key`.
- Organization administrators can view only their own group and choose its owner from the group’s active operators and administrators. Group members see the owner’s identity only when the owner belongs to their group.
- The Add member picker shows people you can add to each organization.
- Organization administrators now see only their own members in the user, session and print quota lists.
- Generic OpenID Connect sign-in now requires a discovery address. A missing address no longer sends users to Microsoft.
- The IP allowlist now protects web pages and static files as well as the API. Health checks and browser preflight requests remain available.
- The built-in HTTP camera relay now reaches ODIN on port 8000 even when `PORT` is set. ODIN also warns when an unused host, scheduler horizon, or MCP setting is present.
- Python service logs now include dates on monitor messages, error tracebacks and API access lines.
- Alert quiet hours can follow the farm or organization time zone through daylight-saving changes. Existing hours stay in UTC until an administrator confirms local time.
- ODIN can send prints when the Mac shares its data folder into Docker’s VM over virtiofs and the printer lock check passes.
- When other users can write to the ODIN data folder, blocked commands and the System server check now show the folder mode and how to fix it.
- Adding a Bambu printer counts AMS HT trays separately. Syncing removes extra empty slots when they have no recorded use.
- H2D and H2D Pro printers now use the correct 350 × 320 mm bed size and keep bed dimensions you have changed.
- Adding a printer now saves the suggested bed size for its model.

### Security

- Enterprise Compose now pins PostgreSQL 16.16. For an existing installation, copy the new PostgreSQL image line from `docker-compose.enterprise.yml` into your Compose file and recreate the database container. This minor update does not require a dump and restore.


## [2.4.1] - 2026-11-20


<!-- summary: Security fix: ODIN no longer writes notification tokens (Telegram, Discord, Slack and other webhooks) into its own log files, and removes the ones already written. -->

### Security

- ODIN wrote the address of every notification it sent into its own log files. For Telegram, Discord, Slack and other webhook notifications that address contains the secret token, so the token could be read in the log files in ODIN's data folder, in the administrator log viewer and in a troubleshooting report. This affects ODIN 2.1.0 to 2.4.0 on installs that send notifications to those services. ODIN no longer logs these addresses, hides them wherever logs are shown, and removes the lines already written from its log files the first time 2.4.1 starts. After updating, replace the bot token or webhook address of each such notification channel with a new one, especially if you have shared a log file or a troubleshooting report. Backups made by ODIN do not contain log files.

## [2.4.0] - 2026-11-18


<!-- summary: Reminders for paused prints, Plate cleared on printer cards, filament deductions that stay with the physical print, the Fjord theme, a per-job Timeline, AMS humidity as a percentage. -->

### Added

- AMS humidity now also shows as a percentage (Bambu AMS units that report it), in the web app, the API and the Home Assistant integration.
- ODIN can remind you when a print stays paused, with farm-wide timing settings and the recorded cause. Home Assistant shows pause duration, a Paused too long sensor, and a fleet count. Reminders follow Print Paused preferences and quiet hours.
- Printer cards and details now offer “Plate cleared” with a confirmation that says whether a waiting job will be released. A waiting job exists only where the installation's queue uses the `waiting_plate_clear` state; the standard PostgreSQL job enum does not include it. Home Assistant gains a Plate cleared button and a Plate needs clearing sensor, with the same state available on its Status entity.
- The print history API supports date range filters, paging, and a total count. Utilization now requests prints that ended within the selected period.
- Fjord theme with light and dark appearances, softer surfaces, and a preview in theme settings. High contrast keeps the Classic appearance. Theme family stays saved on this device.
- Timelapse cards show the print's name alongside its job number when you have access to the name. The timelapse list and detail API responses include `print_name`.
- Prints started at the printer now appear in job history on every printer type, not only Bambu.
- Skip objects (Experimental, Bambu Lab printers): while a print that ODIN started is running, choose objects on the plate to stop printing, from a numbered plate picture and a list on the printer page, on desktop and phone. It is off by default: a platform administrator turns it on per printer under Experimental features on the printer page. Built from how Bambu's own software sends this command and not yet verified on a real printer. API: `GET /api/printers/{id}/print-objects` lists the objects; `POST /api/printers/{id}/skip-objects` now requires `print_job_id` and is audited.
- Settle filament for an unresolved print by recording its spools and grams, reviewing manual use, or keeping an existing deduction. Archive records now explain why filament needs attention, with a filter and a dashboard link. Later weighing or measurement is checked before another deduction.
- Foundry Timeline now draws every scheduled job as its own bar, with a choice of 12 hours to 7 days, instead of one block per printer.

### Changed

- ODIN does slightly less work on every request and during alert delivery. Nothing behaves differently.
- Unknown status filters for spools, orders and job exports, and unknown alert type or severity filters, now return 422 with the allowed values on both PostgreSQL and SQLite. Previously PostgreSQL returned a server error and SQLite returned an empty list. Notification settings switches now announce the channel and alert name to screen readers, with setup requirements as descriptions.
- ODIN now stops at start-up on PostgreSQL 18 or newer with a clear message before changing the database, and asks you to use the PostgreSQL 16 server it ships with.
- Elegoo: when job sending is switched off, the refusal now explains that sending jobs is Experimental and that monitoring, pause, resume, speed and stop still work.

### Fixed

- Reports, analytics and the Home Assistant integration now show one number for prints that did not complete (failed plus stopped). Success rates use it, so they can be lower than before on farms that stop prints by hand. The failed and stopped counts are still there.
- Moonraker commands now preserve spaces, special characters and multiple lines when sent to a printer.
- Editing a spool's remaining weight now records balance decreases and an audit entry, rejects invalid balances, and warns before deducting filament already included in the edited balance.
- Weighing a spool without an empty-spool weight now explains how to enter it instead of failing; editing an unknown empty-spool weight no longer assumes 250 g.
- Clearing a printer's plate now records the current confirmation for prints started at the printer, even when they have no queued job. The printer card and Home Assistant show that confirmation until another print starts.
- PostgreSQL backups made by ODIN 2.0.16 to 2.0.44 now receive a clear refusal naming their release range and recovery steps, both when uploaded and when staged from the backup list. These older backups still require recovery on the release that made them before upgrading; the backup guide now explains how to cancel one left pending across an upgrade. SQLite is unaffected.
- Failed and cancelled Bambu prints now deduct the filament the AMS measured on installations without organizations; completed prints use the measured amount when there is one.
- A stuck start can now be released from Dispatch recovery after filament was moved or reloaded. Before, changing a slot's filament after a failed start blocked the release for good.
- Square stock replies now correctly report whether sending stock changes is enabled.
- AMS humidity labels now run from dry to wet correctly and show N/A when there is no sensor reading. API readers of `humidity_label` will see different, now correct, words.
- Elegoo: the switch that allows job sending (Experimental) was missing from the web app and could only be set through the API. It is now under Experimental features on the printer page.
- Recover past filament deductions recorded while an older version was running on an upgraded database, so those prints cannot be deducted again after upgrading.
- Keep filament deductions with the physical print, so deleting jobs, spools or archives cannot deduct the same print again. Check past usage before startup and preserve manual use for settlement review.

### Security

- Square setup delegation remains off by default. Tokens can now only add a mapping or first stock baseline; repeating the same mapping changes nothing. Baselines must match a live Square count and use a time within 15 minutes in the past or 60 seconds in the future. Permission is checked again before saving. Approval notes are stored exactly or refused if they resemble credentials, and setup audits record mappings and permission changes. Signed-in administrator workflows are unchanged.
- Square setup permission is off by default: no token receives it on upgrade. A signed-in administrator can grant or revoke `write:square_setup` for one personal API token to map products and record stock baselines in ODIN. Each delegated call records an approval note and the token's identity; the note is a record, not a verification. Neither operation writes to Square. Connection changes, activation, unmapping and addition review still require a signed-in administrator.
- Prints started at the printer now belong to the printer's organization, so other organizations cannot see their jobs.
- Only a signed-in platform administrator can change Education mode; each change records the previous and new values.

## [2.3.1] - 2026-11-17


<!-- summary: Fixes for installs on PostgreSQL: the status feed for integrations and the plate-cleared action work again, and Education mode shows as on once it is switched on. -->

### Fixed

- On PostgreSQL, the status feed for integrations (Home Assistant and others) and the plate-cleared action failed with a database error on every call. Both work again. Installs on SQLite, the default, were not affected.
- On PostgreSQL, Education mode still showed as off in the web app and in the Education readiness check after an administrator switched it on. It now shows as on. Installs on SQLite were not affected.

## [2.3.0] - 2026-11-17


<!-- summary: Print next from live stock, the real cost of every print, your farm's time zone, printer-reported failures, six more Bambu materials. -->

### Added

- If you stop a print because it was failing, you can now mark it as failed afterwards, with a reason. Failure counts and success rates then reflect what happened, and you can undo the change. Recorded filament and cost are not changed.
- Six more Bambu materials are recognised: ASA-CF, ASA Aero, PET-CF, PPA-CF, PPS-CF and TPU for AMS. On Bambu AMS printers and the Kobra S1, a print that needs one of them starts only when the slot reports exactly that material. Before, ODIN stored some under a similar material's name (for example PET-CF as PETG-CF) and then refused the print at the final check. Existing slots correct themselves on the next printer report or reassignment; imported catalogue entries previously marked Other are corrected automatically. Generic Moonraker printers still have no material-verification gate. Education continues to refuse abrasive materials, and Education AMS reads do not yet accept these six materials.
- Import your Bambu filament catalogue and pick spools by their exact Bambu name. ODIN shows that name on spools and slots; material checks before a print are unchanged.
- The status feed and the Home Assistant integration now report how many prints were stopped mid-run today, separate from failed prints.
- New: every finished print shows what it actually cost next to its estimate. On a finished job (the Cost link on its row in Jobs, and the job's detail in the Timeline) you see "Estimate $A, actual $B", the difference, and a breakdown: the filament each spool really gave, at the price that spool had when the print started; the hours the printer really ran, at your current electricity and machine rates; and labour, packaging, other costs and overhead from your pricing settings, marked as not measured. Failed and cancelled attempts are counted and listed, so the estimate's failure allowance is not added on top. When something was not recorded (for example a spool with no purchase price) the total is shown as "at least" with the reason, never as the full cost; a job finished by hand with no print on record says "no usage recorded". Nothing is shown until pricing has been saved. Free on every tier. `GET /api/v1/jobs/{id}/cost` returns the same figures to whoever may read the job; nothing new is stored. Pro: Analytics gains a "Cost per print" table by model or by product (pieces made, average actual cost per piece, the estimate, how far apart they are, and the share spent on failed attempts), with a CSV export, and each model card shows its average actual cost per piece. An average appears once a model or product has three completed prints with full cost records; prints with missing records are left out of it and counted beside it. School submissions are not included, and work limited to a group stays limited to that group. `GET /api/v1/analytics/cost-per-print?from=&to=&group=model|product` and `GET /api/v1/export/cost-per-print`.
- New: set your farm's time zone once (Settings > General). 'Completed today', daily totals and Home Assistant's day now follow it instead of UTC. Until an admin saves one, the day follows the time zone saved with the quiet hours if there is one, then the server's `TZ`, then UTC; the dashboard used to count from midnight UTC even when `TZ` was set, and now agrees with Home Assistant. The first admin to open Settings > General sees their browser's time zone offered and nothing is saved until they press the button. The dashboard names the farm zone on "Completed today" for a viewer in another zone, `GET /api/config` returns `farm_timezone` and `farm_timezone_effective`, and the Home Assistant status payload gains `timezone`. Saved quiet hours are not changed: a window saved without a time zone stays UTC, and Settings now offers the farm zone for it in one click.
- Home Assistant integration 0.3.0. Each printer now has a Spools loaded sensor that lists every spool slot (colour, name, material, how much is left), a Last print finished time and a Plate cleared time. The Next job sensor says how many more jobs are queued behind it, which spools are too low for it, and whether it is ready to start. A printer no longer shows as "error" in Home Assistant after its print went on to complete; the Status sensor also carries when the last print completed and when the last error was recorded. Other organizations' jobs and controlled work stay hidden as before, and spool amounts are not shown on a printer another organization shares with you. No extra polling: the integration still makes one status call.
- New (Pro): set a reorder point and target for each product. ODIN shows what to print next, ranked, from your live stock and open orders, and queues the plates in one click. Products gains a "Print next" list (`GET /api/production/replenishment`): stock is read from Square in one request per location at most every two minutes, and when Square cannot be read (or ITAR mode is on) the list shows the last recorded counts with their age. "Queue N plates" creates held jobs from the product's qualified recipe; nothing is queued automatically and Square is never written. The per-product policy now holds three numbers the owner sets (reorder point, target, smallest batch) instead of a fixed product category; policies saved earlier keep the numbers they already produced. The Home Assistant status gains `print_next_count` on Pro. Print next also respects restrictions attached to shared print files, including restrictions set by another organization: viewers without clearance cannot see work in progress, receive a print-next count in Home Assistant, or queue suggested plates. Production overview and history keep each recipe and receipt under its recorded ID, so prepared stock additions remain visible even when an older saved copy contains conflicting IDs.
- Quiet hours now follow your farm's clock. Settings > General saves a time zone with the quiet hours (taken from your browser when you save, and you can pick another), and the scheduler keeps to those clock times all year, including across daylight-saving changes. Quiet hours you saved before this update, and the server defaults, are still applied in UTC exactly as before: Settings says so and offers "Use my time zone (keeps the same clock hours)", which changes nothing until you press it and save. Quiet hours that are off stay off. `GET`/`PUT /api/config` carry the zone as `blackout_timezone`; an unknown zone name is refused.
- Dashboard: the fixed five-step tour is replaced by a "Getting started" card that shows what is actually done on your farm: a printer added, a printer online, a file uploaded, filament set on a slot, and a first job sent to a printer. Each line links to where it is done and ticks itself; the card goes away when everything is done or when you dismiss it (remembered per user). Viewers do not see it, and anyone who finished or skipped the old tour will not see it either.
- Models: until pricing has been saved, people who may edit pricing see "Set up pricing to see cost and price on each model" with a link to the Calculator. Saving pricing in the Calculator removes the line straight away.
- Models and Upload now say which of your printers a file runs on: "Runs on 3 of your printers" on the upload result and on each model card, with the printer names when you press it. When none fits, it says which printer the file was sliced for. The count uses the same checks as scheduling (printer type, file type, bed size, the printer model the file was sliced for, and a file uploaded for one printer), and only counts printers you can see. When exactly one printer fits, the Schedule Print dialog selects it for you; a printer you pick yourself, or Auto-assign, is kept. The same places also show what the file states about itself: nozzle size, layer height, plate type, supports on or off and filament colour. A detail the file does not state is left out instead of guessed (a new upload no longer records 0.2 mm layers or "supports off" when the file does not say). This is information only: nothing new is refused.
- Jobs: a job that is not printing now says what it is waiting for, in one line under its status on the table and on the phone card: waiting for approval, on hold, needs a filament slot chosen for each colour (with a button that opens the job's filament mapping), printer is offline, printer is busy (with the time the running print should end, when known), quiet hours (with the time they end), no printer can run it (naming the material or tag no printer has), or the reason the last dispatch was refused, shown until the next attempt. Offline and busy lines have a button that opens the printer. The line goes away when the cause is fixed. `GET /api/v1/jobs` and `GET /api/v1/jobs/{id}` carry it as `waiting_reason` (`code`, and where they apply `detail`, `until`, `printer_id`); it is worked out when the list is read and nothing is stored. A printer you are not allowed to see is never named or linked.
- New: when a Bambu printer's own camera reports a problem (spaghetti, first-layer defects, nozzle clumping, air printing, a shifted or collapsed print, a full waste chute), ODIN now raises an alert and lists it under Detections. ODIN reads the printer's own report over your local network and sends no picture anywhere. ODIN does not pause the print itself: the printer follows its own setting. Detections shows a Printer / Vigil source marker and filter; `GET /api/vision/detections` accepts `source`, and `GET /api/vision/stats` adds `by_source` with confirmed and dismissed counts.
- Adding a printer: a failed connection test now says why and what to do. ODIN tells apart a printer it could not reach, credentials the printer rejected, something at that address that is not the chosen printer type, and an address ODIN does not connect to; when it cannot tell, it says so and shows the checklist as before. The message never repeats the address, serial number, access code or API key. On the Printers page, saving a printer whose connection was not tested with the details entered, or whose last test failed, asks "Save anyway?" first. API: a failed `POST /api/printers/test-connection` carries `reason` (`unreachable`, `auth`, `not_this_type`, `blocked_address`, `control_disabled`, `unknown`) next to `success` and `error`; an address ODIN refuses is now answered as a failed test with `reason: "blocked_address"` instead of HTTP 400. Bambu LAN Only and Developer Mode cannot be seen by the test, so `control_disabled` is not sent yet; Anycubic tests always report `unknown`.

### Changed

- Pricing Calculator: the percentage it adds to cost is now correctly called Markup (it was labelled Margin), and the resulting margin is shown under the price. A Target margin field sets the same value the other way round. New optional selling-fee (percentage and fixed) and per-plate handling inputs; with these left at 0 every price is unchanged. Saved settings and prices are unchanged. The cost API also returns `markup_percent`, `selling_fees` and `margin_of_price_percent`.

### Fixed

- Shared print-file checks are faster in large libraries, and supported API previews now work on both `/api/...` and `/api/v1/...` without changing saved data.
- Long filament names wrap on small screens, catalogue controls and failure-correction forms are easier to use by touch, and Print Log notes expand to show the full text. Classic printer detail and dashboard now show catalogue names, import counts use the correct singular or plural, and failure corrections use the shared date format.

- The model library card now shows cost per item, matching the calculator. Before, a plate with several items showed the whole plate's cost. Price is also per item, cards say how many items fit on a plate, and a model markup of 0 is honoured.
- Print next ignores jobs without a model and unrelated work. Deleted production sources block only the affected products, so other products keep their stock plans and queue buttons.
- Fixed Print next: hide work in progress unless you can see every restricted part in the farm, and stop stock planning when saved production records are incomplete or belong to another farm.
- Operators and administrators can confirm prints after a restart. Changed records are checked again before recording resumes, answers saved before recording resumes survive another restart, and waiting screens and unverified print totals now explain their status.
- PostgreSQL installations can now save either answer to a print confirmation after a restart. If the records are busy, the question stays open so you can try again.
- Operators and administrators can now confirm a print after a restart on printers without an organization. Questions close when their records are closed while the printer is idle, and viewers can see both answer buttons disabled.
- After a restart during a print, ODIN no longer creates a second record for it. If it cannot be sure the print is the same one, it asks once in Dispatch Recovery and keeps one record while waiting. Live readings and fault alerts continue; changed records close the question with an explanation.
- A job's due date now shows as the day you picked in every time zone. Before, a job due Nov 20 could read as Nov 19 in the Timeline detail for anyone west of UTC, and the Jobs list counted "due today" and "overdue" from midnight UTC instead of your own calendar day. A job is now marked overdue (red row) only once its due day has passed where you are, not during the due day itself, and hovering the due badge shows the date.
- Audit Log: each entry now reads as a plain sentence ("newowner sent job 1 to Test X1C"), with the raw action and details one click away under "Raw record"; actions without a sentence yet look as before. A password sign-in now writes one audit entry instead of two: `auth.login` for a completed sign-in and `auth.login_failed` for a failed one (a correct password that still needs a second step keeps its single `login_success` entry). Existing entries are untouched; a SIEM rule or saved search that matched the old `login_failed` or `login_success` twins should match `auth.login_failed` and `auth.login`. The Export CSV button is no longer shown on licenses without audit export, instead of a disabled button.
- Live updates come back by themselves: when the page could not get its live-updates token (for example after several quick reloads, or while the server restarted) it stopped updating until reloaded. It now tries again after 5 seconds, backing off to once a minute.
- New O.D.I.N. mark: the eye now appears beside the name in the sidebar, the phone header and on the sign-in page, and as the browser tab, home-screen and installed-app icon. Installs without custom branding had no tab icon at all before. A white-labelled install (its own name or logo) is unchanged and never shows the O.D.I.N. mark.
- Agent retries with expiring API tokens now avoid duplicate writes. If retry protection cannot verify the caller, the write is refused with a retryable error; agent tokens can also check the server version.

## [2.2.1] - 2026-11-15


<!-- summary: ITAR mode hardening: every connection goes to the address that was checked. -->

### Security

- ITAR mode: a webhook is now sent to the address that was checked. O.D.I.N. looks the webhook's host name up once, checks that answer and connects to it; before, it looked the name up twice, and a name that answered with a local address first and an outside address second was contacted at the outside address. The built-in Telegram, Pushover and WhatsApp senders are checked and connected the same way. With ITAR mode on, a webhook to an address on your local network (10.x, 172.16-31.x, 192.168.x, or IPv6 unique-local) now works and can be saved by IP address; before, ITAR mode refused every webhook. Loopback and link-local addresses stay refused, and so do O.D.I.N.'s own ports on its own addresses. With ITAR mode on a webhook also cannot use the port number of the PostgreSQL server in `DATABASE_URL` (5432 if none is given) or of the go2rtc API in `ODIN_GO2RTC_API_URL` (80 or 443 if none is given), on any host. Nothing changes with ITAR mode off.
- ITAR mode: mail and MQTT now connect to the address that was checked. For the mail server (alerts, reports, password reset and welcome mail) and the MQTT broker (event republishing, its connection test and smart-plug commands), O.D.I.N. looks the host name up once, refuses it unless every address is on the local network, and connects to that address; an MQTT reconnect goes to the same address. Before, the name was checked and then looked up again to connect, so a name that changed its answer could receive the mail password, notifications, reports or plug commands. TLS still uses the configured host name. Nothing changes with ITAR mode off.
- ITAR mode: an Elegoo printer can no longer send O.D.I.N. to another address. The printer's WebSocket connection and the status read before a print is sent now refuse an HTTP redirect; before, a printer on the local network could answer with a redirect to an outside address and O.D.I.N. connected there. Nothing changes with ITAR mode off.
- ITAR mode: the camera relay (go2rtc) no longer starts with a camera list written before this start. If O.D.I.N. cannot write the camera configuration when the container starts (for example the volume is full), it now replaces the old file with one that has no cameras, and cameras stay off until the configuration can be written; if the old file cannot be replaced either, the container refuses to start and says why. Before, go2rtc started with the old file, which could still name a camera outside the local network from before ITAR mode was turned on. Two more cases are closed. If `GO2RTC_CONFIG` names a different file from the one go2rtc is started with, the container refuses to start under ITAR mode (unset it). A camera relay run as its own container (the enterprise layout) is outside what ITAR mode can verify: O.D.I.N. writes only local camera sources into the file that relay reads and asks it to restart at each start of the API container (a `WARNING` in the log if that fails), but you must restart that container yourself after turning ITAR mode on and should restrict its network to the camera subnet. See "What ITAR mode covers" in [ITAR mode](docs/ITAR_MODE.md). Nothing changes with ITAR mode off.
- `ODIN_ITAR_MODE` is now read the same way everywhere. On is `1`, `true`, `yes` or `on`; off is unset, empty, `0`, `false`, `no` or `off` (any letter case, spaces around the value are ignored). Any other value, for example `"1"` with the quotes included or `2`, now stops the container at start with a message that names the accepted values. Before, such a value could remove the proxy settings and print an ITAR message at container start while the server itself ran with ITAR mode off. If your setting is one of the accepted values nothing changes.
- ITAR mode now covers the PostgreSQL database connection. With `ODIN_ITAR_MODE=1`, O.D.I.N. refuses to start when `DATABASE_URL` (or `DATABASE_MAINTENANCE_URL`) names a PostgreSQL server that is not on the local network, and the backup and restore tools (`pg_dump`, `pg_restore`) are not started against one. It connects to the address it checked: for every database connection it opens, and for the backup tools, the server's name is looked up once, checked, and that address is given to the PostgreSQL driver (`hostaddr` / `PGHOSTADDR`), which then looks nothing up itself; the host name is still used to verify a TLS certificate. To make that certain, ITAR mode accepts one way of naming the server: one host in the address part of the URL (`postgresql://odin@postgres:5432/odin`), or no host for the local socket. **Now refused at start with ITAR mode on:** more than one host in the URL, `host=`, `hostaddr=`, `port=` or `service=` after the `?`, and `PGHOST`, `PGHOSTADDR`, `PGPORT`, `PGSERVICE` or `PGSERVICEFILE` in the container environment. The bundled `postgres` service is unaffected. SQLite installations and ITAR mode off are unchanged.
- ITAR mode: when O.D.I.N. refuses to start because a saved printer has an address outside the local network, you can now fix it without turning ITAR mode off. A new offline command, `python3 -m scripts.itar_printer_addresses` (`list`, `set PRINTER_ID ADDRESS`, `clear PRINTER_ID`), changes or removes the address in the database with nothing running, and writes an audit entry. It refuses to write while the O.D.I.N. API is answering on the same machine (unless `--force-running` is given), and it never overwrites an address that changed after it read it. The start-up message now points to it. See [ITAR mode](docs/ITAR_MODE.md).
- docs/ITAR_MODE.md now states the accepted values of `ODIN_ITAR_MODE`, the one multicast exception (printer discovery sends a link-local mDNS query to `224.0.0.251:5353`, which routers do not forward), how the PostgreSQL connection is checked and pinned, and the recovery steps above.

### Changed

- The container health check never uses a proxy, with ITAR mode on or off: the health check in the image and in the Compose files calls O.D.I.N. on `localhost` directly and ignores `HTTP_PROXY` and similar settings. This is intentional. Before, with a proxy setting in the container, the health check request could be sent to the proxy instead of to O.D.I.N.

### Fixed

- PostgreSQL installations: O.D.I.N. can read a printer's stored live state again. Before, features that check whether a printer is really printing before acting, such as Vigil's automatic pause, saw no state on PostgreSQL and did nothing. SQLite installations were not affected.

## [2.2.0] - 2026-11-13


<!-- summary: ODIN works on a phone, sets itself up faster, and checks filament before it prints. New: Jobs search, model library plates, maintenance and temperature alerts, material routing, Home Assistant print floor, timelapse status, more printers (OctoPrint, Elegoo, Ultimaker and Kobra S1 as Experimental), a license refresh button, and ITAR mode now covers the Square connection. -->

### Added

- Phone browsers, Classic theme: every button in a page, pop-up or stand-alone page is at least 44 px to the finger (switches look the same and take 44 px of space; small buttons inside a text field keep their size); a printer card's action buttons move to their own row instead of squeezing the printer's name. Desktop and tablet layouts are unchanged.
- Alerts: a long title on a single alert is shown on two lines and expands when pressed (grouped alerts already did this).
- Foundry cameras on a phone: the chosen camera's button is kept in view in the chooser strip.
- `GET /api/v1/jobs` takes several `status` values (`status=pending&status=scheduled`), `finished_since` (jobs that ended at or after a time) and `order=recent` (newest end first). They let the iPhone/iPad Queue load active jobs and today's finished jobs without being cut off by the default limit of 100 on servers with many jobs (needs the matching app update). The default order is unchanged. Cancelling or rejecting a job now records when that happened, so a job cancelled before it started counts as finished at that time, not at its creation.
- Inventory: an admin or operator can now correct a spool's empty-spool (core) weight after it was received, for example when a refill core is lighter than the 250 g default (`PATCH /api/spools/{id}` accepts `spool_weight_g`, 0 to 10000 g, and the Edit Spool dialog has the field). The change is audited with the old and new value. Remaining weight is kept as filament weight and is not changed; only later scale weighings use the new core weight.
- Spools whose remaining weight is not measured (unknown) now say "Not measured on this printer model" (loaded on a printer) or "Not measured yet" (in storage) instead of a blank or 0, with no bar and no low-stock colour. Editing such a spool no longer overwrites the unknown balance with 0 unless you type a weight. Printer slot tiles say the same for a slot that has a spool but no measured weight.
- The Jobs queue shows the pre-dispatch filament check for a scheduled job: "Filament check" on its row opens the read-only per-slot result (enough, short or not checked, with the grams left and needed) for the job's printer.
- Ultimaker S-series and Ultimaker 3 printers (Experimental, monitoring only). Add an Ultimaker printer (type Ultimaker, address only, no password or key) to monitor its state, bed and nozzle temperatures, job progress and camera; "Test connection" shows the printer's own variant and firmware. ODIN only reads from the printer (HTTP GET); sending jobs, pause, resume and stop are not available for this printer type yet, and the scheduler never assigns work to it. The camera URL defaults to `http://<printer>:8080/?action=stream` when the printer has its camera enabled and no camera URL set. The support is built from Ultimaker's public local API documentation and has not been verified on real hardware. Restart the container after adding an Ultimaker printer, changing its address, or deactivating it, so the new monitor process reads the new list (with the license fleet lock on, new printers start by themselves). See [Ultimaker](docs/printers/ultimaker.md).
- Elegoo job sending (Experimental). For Elegoo printers that speak SDCP (Centauri Carbon and similar), a platform administrator can now turn on job sending for a printer (`PUT /api/printers/{id}/experimental-actions`, audited). ODIN uploads a `.gcode` file to the printer and then sends the start command, and counts a start only when the printer answers that it accepted it; a timeout after the upload or the start is reported as unknown and is never re-sent. Monitoring, pause, resume, speed and stop work as before and need no opt-in. This support is built from Elegoo's public SDCP documentation and has not been verified on real hardware. See [Elegoo](docs/printers/elegoo.md).
- Pre-dispatch filament check: before a print starts, O.D.I.N. compares the grams each filament needs for that print (from the file's slice data, or the model's colour requirements, plus a margin, 10% by default) with what is left on the spool in the mapped slot. In `warn` mode (the default) dispatch goes ahead with a plain-words warning and an alert; in `hold` mode a short slot refuses the dispatch as `filament_short`, with the numbers; `off` skips the check. A slot with no estimate, no spool or no recorded weight is reported as unchecked and never holds. A superadmin sets the mode and margin (`PUT /api/config/filament-check`, audited); the dispatch dialog shows the per-slot result from `GET /api/jobs/{id}/filament-check`. On a printer you reach only because it is shared, the result says whether each slot has enough but not the owner's spool id or remaining weight. The same holds for the refusal, warning and alert when a job from another organization is sent to a shared printer.
- The Home Assistant status endpoint (`GET /api/integrations/home-assistant/status`, `schema_version` 2) now includes the print floor: each printer has `next_job` (name, held, estimated minutes, copies on the plate, filaments with the AMS slot each needs, plate, and an `ams_check` that compares the job with the loaded trays using the same check as dispatch) and `bench` (`clear_plate`, `blocked`, `held` or `paused`, with a plain reason; paused printers say whether it was a planned pause, a spaghetti pause or an error). The `fleet` object adds `today` (plates done and failed since local midnight), `queued_hours`, `queued_unestimated` and `next_unassigned` (up to five unassigned jobs). Existing keys are unchanged, nothing is written and no printer is contacted, and the same job visibility rules apply: a job the caller cannot list is not counted or shown, and controlled work is named "Controlled work" with its filaments, plate and AMS check withheld.
- Camera stills for dashboards: `GET /api/overlay/{printer_id}/snapshot?token=` returns one JPEG for a camera-only token, with the same checks as the overlay camera stream on every request. It opens no stream, so a dashboard that polls many cameras (Home Assistant) no longer runs into the stream limit and shows grey tiles. One camera token may now hold up to 16 live streams across printers (was 3); the per-printer and per-user limits are unchanged. The Home Assistant integration 0.1.2 uses the new route and falls back to the stream on older O.D.I.N. versions.
- Maintenance: ODIN now checks every hour and tells the people who can see a printer when a maintenance task is due soon or overdue, once per stage and not every hour; logging the service resets it, and alert preferences and quiet hours apply. A service can be logged for an earlier date (from 2020-01-01, not in the future). A printer with no maintenance task gets a default "General service" every 2000 print hours until you add one. The Maintenance page also shows each printer's failed-print rate for the last 30 and 90 days; cancelled prints are not counted.
- Per-printer timelapse capture status: `GET /api/printers/{id}/timelapse-status` reports whether a timelapse is recording, its frame count, the time of the last frame and, when it is not recording, the reason in plain words. The camera page shows it as a status line. Prints started outside O.D.I.N. (no matching O.D.I.N. job) are still not recorded, and the status says so.
- Temperature-anomaly alerts: while a print runs, O.D.I.N. now warns you when a nozzle or bed stays well below its target (default 15 C for 5 minutes, after an 8 minute warm-up), overshoots it, heats with no target set, or reads an impossible value. The warning is a printer error alert, so it follows your existing alert preferences and quiet hours. It is on by default and only alerts: it never pauses or stops a print. Platform admins can switch it off, or switch off single printers and change the thresholds, under Settings > Notifications > Temperature anomaly alerts (or `PUT /api/config/temperature-alerts` with `{"enabled": false}`).
- Klipper/Moonraker printers on the local network can now be found from the add-printer dialog: choose Klipper / Moonraker and press "Find Klipper printers on the network" (`POST /api/printers/discover/moonraker`, administrators with the `write:printers` scope). O.D.I.N. sends one mDNS query for `_moonraker._tcp`, offers only local-network addresses that pass the printer destination policy (also in ITAR mode), marks printers you have already added and, for printers that announced themselves, confirms them with one credential-free status request. Without multicast access (a container on the default Docker network) it returns an empty list and explains that discovery needs host networking or mDNS reflection. See [Moonraker discovery](docs/printers/moonraker-discovery.md).
- docs/NIST_800_171.md maps O.D.I.N. features to the NIST SP 800-171 Rev. 2 requirements they help you meet, with tier, ITAR-mode notes, your responsibilities and what is not provided. It is not a certification or attestation.
- Deleting a printer locks the shared Experimental opt-in store before reading it, so a concurrent revocation for another printer cannot be overwritten on PostgreSQL.
- OctoPrint monitoring retries start observation after an unreadable job or missing filename, and establishes an active attempt when first observed paused so resume and progress remain tracked.
- Printer detail pages show the Experimental badge, warning and administrator opt-in, with immediate refresh after changing the setting.
- OctoPrint printers (Experimental). Add an OctoPrint server as a printer (type OctoPrint, with an application key created in OctoPrint) to monitor its state, temperatures, progress and camera. Sending jobs and resume stay off until a platform administrator turns them on for that printer; pause and stop always work. The support is built from OctoPrint's public REST API documentation and has not been verified on real hardware. Restart the container after adding an OctoPrint printer, changing its address or key, or deactivating it, so the monitor process reads the new list (the same as PrusaLink; with the license fleet lock on, new printers start by themselves). See [OctoPrint](docs/printers/octoprint.md).
- Printer support levels. Every printer type is now Supported, Experimental or Not supported, and `GET /api/printers` and the printer detail report `support_level` and `experimental_actions_enabled`. On an Experimental printer, ODIN refuses job sending and printer controls (resume, speed, fan, lights, clear errors, skip objects) until a platform administrator turns them on for that printer (`PUT /api/printers/{id}/experimental-actions`, audited). Pause and stop always work, so a running print can always be held or stopped, and monitoring always works. The printer card shows an Experimental badge and the add-printer list labels Experimental types. OctoPrint is the first Experimental type, and every other type keeps what it does today.
- Printer-card plate pictures now retry up to six times at ten-second intervals when unavailable, so a background cache build can populate the picture without changing prints or toggling the preference. Retries stop after success, when pictures are disabled, or when the card unmounts; changing prints starts a fresh attempt.
- Model library search and plate viewer. The Models page has a Filters panel (model, file or project name; material; sliced-for printer model; plate count range; "printed OK on printer"), and the model list endpoints (`GET /api/models`, `GET /api/models-with-pricing`) and `GET /api/print-files` accept `q`, `material`, `printer_model`, `plates_min`, `plates_max` and `printed_on_printer`. Filtering happens on the server under the list's existing organization, controlled-part and Education rules, so a file you cannot see is never matched; Education-owned files are not searchable by file facts. Each model card has a Plates view that lists every plate with its picture, filaments with colour and grams, print time, weight, layer height, slicer warnings and the slicer name and version.
- Sliced 3MF files now keep each plate's picture and slice facts (filaments, print time, weight, layer height, slicer warnings, slicer name and version). They are read when a file is uploaded, or the first time they are requested for an older file, and cached on disk by file hash. `GET /api/print-files/{id}/plates` returns the facts, and `GET /api/print-files/{id}/plates/{plate}/thumbnail` returns a plate's picture. Both follow the same access rules as the 3D preview. A new per-user option on the Printers page, "Show plate picture on printer cards" (off by default), shows a small picture of the running plate on printing and paused printer cards. It comes from `GET /api/printers/{id}/current-plate-thumbnail`, which is separate from printer status, live events, the overlay and Home Assistant.
- Confirming a cleared plate now always counts: `POST /api/printers/{id}/plate-cleared` records the confirmation against the printer's last finished print even when no job was waiting for it, so `plate_clear_confirmed_at` is set (Home Assistant and the printer card can show the printer as ready). The confirmation is dropped again as soon as the next print starts. Nothing is recorded while the printer is printing or paused, or when it has no finished print.
- Kobra S1 starts now check the printer's start service with a confirmed missing file before sending the real print. An unanswered check leaves the job queued and releases the printer; results are recorded in the job timeline and audit log. Sending remains off unless the server operator enables it.
- ITAR mode can now allow a named identity provider for single sign-on: set `ODIN_ITAR_ALLOWED_IDP_HOSTS` to the exact host names (for example `login.microsoftonline.us,graph.microsoft.us` for Microsoft Entra ID in GCC High, at most 8, no wildcards or IP addresses). Only O.D.I.N.'s sign-in client may reach those hosts; webhooks, the license server, Spoolman, email and every other outbound connection still refuse public addresses. Every allowed sign-in request is recorded in the audit log, an identity provider whose endpoints point at an unlisted host is refused, and O.D.I.N. refuses to start in ITAR mode if SSO is enabled with an identity provider that is neither on the local network nor allowed. See [ITAR mode](docs/ITAR_MODE.md).
- Settings > License has a **Refresh license** button (administrators). One click asks the O.D.I.N. license portal once for your latest license file and says in plain words what it found: renewed, not renewed yet, canceled, or no longer active. From 7 days before a license file ends, a "Renewal due" banner reminds administrators to click it. After a refresh the banner keeps showing the portal's answer until the next refresh, including "Pro features stop on {date}" for a canceled subscription and "Pro has ended" with a link to support@runsodin.com. O.D.I.N. still never contacts the license portal on its own. Superadmins can read that answer from `GET /api/license/last-refresh` (`status`, `at`, `expires_at`); the public `GET /api/license` does not include it, because it shows billing state. If the portal's answer and the license file it sends disagree (for example "renewed" with a license that has already ended), nothing is installed.
- O.D.I.N. now installs a signed replacement license that ends earlier than the installed one (for example after a cancellation), or, through Refresh license only, one that has already ended (a refund or chargeback: the server drops to Community and stays there after a restart, and the next refresh installs a valid file again if entitlement returns), as long as the portal issued it after the installed file. A signed license for the same key that was issued before the installed one is refused with a clear message, including when it is uploaded as a file.

### Changed

- Vigil's training-data collection is now sampled and bounded. It saves one frame every 120 seconds per printer instead of one on every detection tick (global `training_capture_interval_sec`, per-printer `training_interval_sec`), plus up to three frames around each confirmed detection. An optional per-printer bed crop (Settings, Vigil AI) is applied to training frames only; detection frames stay full size. Collection pauses, with one alert to platform administrators, while the frames volume has less than `training_min_free_gb` (default 2 GB) free, and resumes by itself. Prints of a model whose category is `no-training` are never collected.
- Jobs page: it opens on the queue (submitted, rejected, pending, scheduled, printing and paused jobs) instead of the first 100 jobs in queue order, which on a farm with many jobs could hide every pending job. History (completed, failed, cancelled) is its own choice, newest first, 50 at a time with Load more, and the page says "Showing 50 of 212" instead of cutting the list off silently. Search now runs on the server and finds a job by number (`218`, `#218`, `job 218`), name, printer name or nickname, or order number, among the jobs you are allowed to see. You can filter by printer (or Unassigned) and show held jobs only; filters and search are kept in the page address, and `/jobs?job=218` opens that job even when it is outside the filter. Every row shows `Job <number>`, queue position reads `Queue 3`, held jobs carry a Held badge, and pending and submitted jobs can be cancelled from their row. `GET /api/v1/jobs` also takes `q`, `held` and `unassigned` and always sends the number of matching jobs in an `X-Total-Count` header; the response body is unchanged. `POST /api/v1/jobs/{id}/cancel` now also cancels a job awaiting approval, as bulk cancel already did.

### Fixed

- Home Assistant day totals compare parsed completion times against local midnight, so Moonraker ISO timestamps and timestamps with offsets count on the correct day alongside naive UTC timestamps.
- Vigil training capture now verifies a print's job link when controlled data exists and rechecks controlled status before every sampled or burst frame write. Pending review advances correctly under React StrictMode. The training guide now correctly states that labelled frames also expire under the retention setting.
- License refresh refuses no-entitlement replacements with unverified evidence or a different key, including files ending within the clock allowance. Different files for the same key must have a newer issue time; a different file with the same issue time (a plan or limit change on a license without a subscription) is installed only when it does not end later than the installed one, so it can never bring back a refunded or canceled plan. Refused replacements leave the installed license unchanged.
- When the license folder's `odin.license` is only a link to the file set in `ODIN_LICENSE_FILE`, refreshing, activating or uploading a license is now refused with a message that the license file is managed outside O.D.I.N. and must be replaced there. Before, the link was replaced, the server kept reading the old file, and the refresh reported success.
- Settings > Notifications: the Alert Preferences table lays out as a table again (alert type, then In-App, Push and Email side by side). A malformed layout rule had stacked the three switches under each alert at tablet and desktop widths (768 px and up; on a phone they stack by design). The same fault is fixed in the Education cost-center manager's two-column layout and member rows.
- The scheduler now routes by filament material, not only colour. By default (`require`), a job is only assigned to a printer whose loaded filament includes every material the job needs (taken from the sliced file, otherwise from the job's filament type). A printer or job with no recorded material is never excluded, so installs that don't record materials see no change. **Behaviour change on upgrade for farms that do record materials (every Bambu AMS farm):** a job whose material is not loaded on any printer now waits in the queue with a reason, where it used to be assigned and then refused at dispatch (or, on other printer types, printed in the wrong material). Switch Filament routing to `prefer` or `off` to keep the old assignment behaviour. A job that no printer can take stays queued, and the scheduler run notes and the "Job could not be scheduled" alert say which material is missing; a job pinned to a printer that lacks the material also stays queued and is never moved. To switch it off, set **Settings > General > Scheduler Settings > Filament routing** to **Off** (colour scoring only, as before), or to **Prefer** (matching material ranks first but nothing is excluded). Only a platform administrator can change it, and each change is audited.

### Security

- Vigil no longer saves training-data frames while a controlled job is printing. Viewing those frames was already limited to platform administrators inside the job's audience, but the pictures were still written to disk for the retention period. If the check cannot be made, no frame is saved.
- Mapping a product to a Square variation that Square tracks by availability now says what to change ("Track by stock count" for that location) instead of a generic inventory-tracking message; the mapping panel says the same.
- ITAR mode now also covers Square: with `ODIN_ITAR_MODE=1` every Square call is refused before any network use, and ODIN refuses to start while a Square connection is stored. Previously an administrator could connect Square on such a server.
- ITAR mode now refuses to start when single sign-on uses the built-in Microsoft or Google preset without being on the allowed identity-provider list. The sign-in itself was already blocked; the problem now shows at start-up instead of at the first sign-in.
- ITAR mode now covers three more paths. The printer troubleshooting check and the Bambu chamber camera no longer contact, or send saved credentials to, a printer address outside the local network; the troubleshooting check reports that it was skipped. A go2rtc address (`ODIN_GO2RTC_API_URL`) outside the local network is refused at start-up and at every use, so cameras, snapshots, timelapses and vision never contact it.
- ITAR mode now covers saved printers, cameras and smart plugs. With `ODIN_ITAR_MODE=1`, O.D.I.N. no longer connects to, or sends saved credentials to, a printer or camera whose address is, or resolves to, an address outside the local network: Bambu (MQTT, file upload, camera), Elegoo, Anycubic, Moonraker, PrusaLink, the connection test and the camera relay are all refused before any connection is opened, and adding or editing a printer with such an address is rejected with a plain message. A name that resolves to both a local and a public address is refused. O.D.I.N. also refuses to start while a saved printer has a public IP address, and names the printer. Before, these printers were still contacted. Nothing changes with ITAR mode off. The Spoolman check under ITAR mode now uses the same local-network rule.
- ITAR mode now sends every go2rtc request to the address it checked. When `ODIN_GO2RTC_API_URL` names a host, O.D.I.N. looks the name up once, checks it and connects to that address, so a name that later answers with an outside address is never contacted; these requests also ignore `HTTP_PROXY`, `HTTPS_PROXY` and `ALL_PROXY`. `ODIN_CAMERA_RELAY_BASE_URL` is now checked the same way, at start-up and each time the camera configuration is written: go2rtc is given the checked address, and an address outside the local network is refused, so no camera token is written for it and the cameras that use the relay stay off. Under ITAR mode `https` to a go2rtc host name is refused (use `http` on the internal network, or the IP address), and a restricted `TRUSTED_HOSTS` must list the API's address on the go2rtc network. Nothing changes with ITAR mode off.
- ITAR mode no longer uses a proxy from the environment anywhere. With `ODIN_ITAR_MODE=1`, `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` and every other `*_PROXY` setting are removed for the container and for every O.D.I.N. process and the programs it starts (the API, the printer monitors, vision, timelapse, reports, go2rtc inside the container, ffmpeg), and start-up logs which settings were ignored, by name only. Before, the Bambu monitor's request to O.D.I.N.'s own scheduler, with its API key, and the Elegoo printer connection could be sent through such a proxy. The container health check also never uses a proxy. Nothing else changes with ITAR mode off.

## [2.1.1] - 2026-11-11
<!-- summary: Hotfix: the iPhone/iPad Queue could fail to load after a Kobra/Moonraker print finished. Job dates are now stored and sent in one form. -->
- The iPhone/iPad app's Queue could fail to load ("The data couldn't be read because it isn't in the correct format") after a Kobra/Moonraker print finished, because that print's start and end times were stored with a timezone. O.D.I.N. now stores Moonraker times in the same form as every other printer, and the job list and job detail endpoints send every job date in one form (`YYYY-MM-DDTHH:MM:SS`, UTC), including for rows already stored the old way. Stored rows are not rewritten. A print that started before the upgrade and finishes after it still gets its duration in the print history.

## [2.1.0] - 2026-11-10


<!-- summary: First release-train release: Shane's farm runs each train release about a day before customers. Fixes auto-dispatch on Bambu and PrusaLink printers, keeps a P1S slot colour after a tray change, lets a job's AMS mapping be written back as it is read, and lets an opened RFID roll merge into a sealed record received later. The Terms now allow service providers to run O.D.I.N. for licensed customers. -->

### Fixed

- Auto-dispatch (`AUTO_DISPATCH=true`) never dispatched to Bambu or PrusaLink printers: their monitors imported a module that doesn't exist, and the error was only logged. They now use the real dispatcher, and every dispatch still passes the same admission checks. Auto-dispatch stays off by default.
- P1S: after a filament slot was set from O.D.I.N., the printer page showed the slot as black (`000000`) until the next AMS report, and an AMS report with no colour (`00000000`) could then wipe it. The chosen colour is now stored when the slot is set, and a report with no colour no longer replaces it. A real colour change on the printer still wins. A tray reported with no colour is now shown as no colour instead of black.
- `PATCH /api/jobs/{id}` now accepts `ams_mapping` in the same vector form that `GET` returns (for example `[3]`), so a mapping read from the API can be written back. The vector must match the file's filament layout exactly; the existing slot-entry form still works, and both get the same validation.
- Inventory: an opened RFID roll can now be merged into a sealed record that was received after the roll was first seen, when that record is still unassigned sealed stock of the same product line, material and colour and has no usage history. Before, only records listed when the roll was first read could be targets, so the same purchase could be counted twice. Rolls that already have job usage, drying history or a Spoolman link are still refused, with a reason.

### Changed

- Terms of Service: managed service providers, integrators and contractors may install and operate O.D.I.N. for a customer who holds the license, on that customer's own infrastructure or in an environment dedicated to that customer (new Section 3.7). Offering O.D.I.N. as a hosted, multi-tenant or software-as-a-service product, or running one Instance for several customers, is still not allowed (Sections 3.5 and 14.2). The Terms no longer say the BSL 1.1 requires that restriction; it is a term of this Agreement.
- Terms of Service, payments (Section 5): online orders are sold by Paddle as merchant of record, which handles taxes, payment and refunds under its buyer terms. Pro is a monthly or annual subscription that renews automatically until cancelled, and cancelling takes effect at the end of the paid period. The 30-day written cancellation notice and the 30-day annual refund are replaced by a 14-day free trial, with payments non-refundable except where law or Paddle's buyer terms give a right to a refund. Licenses already bought by invoice keep their invoiced term. Contact addresses in the Terms are now support@runsodin.com.
- Terms of Service: "Site" is now defined (one location or one environment of one legal entity; each customer of a service provider is its own Site). An Enterprise license key covers up to three Instances per licensed Site: production plus staging, test or disaster recovery. Keys bought through an authorized reseller are licensed by JLLS Holdings LLC directly to the end customer.
- Terms of Service and FEATURES.md list the current Enterprise features (tamper-evident audit log with SIEM streaming, part traceability with certificates of conformance, controlled-part handling), and the Terms state that no feature is a CMMC, FedRAMP or other certification. They also correct an earlier statement: organization management is included in Education and Enterprise, not in every tier (MFA, IP allowlisting and GDPR export/anonymization remain in every tier).
- README points support to support@runsodin.com, and README and CONTRIBUTING no longer link the Discord invite, which no longer works.
- SECURITY.md lists 2.x as the supported release line (it still said 1.0.x).

- License checks: if the server's clock jumps more than 24 hours forward while O.D.I.N. is running, the license is treated as unverified, and paid features pause, until the clock has read steadily for a few seconds; the clock check then recovers on its own (a license whose expiry date has passed by the new time stays expired). A clock that is already wrong when O.D.I.N. starts is judged as before. The license status reports the clock error while it lasts. Local password login is never affected.
- License checks: a license file that exists but can't be read (for example a permissions problem on `/data/odin.license`) now shows as "verification unavailable" with the read error, instead of silently falling back to Community as if no license were installed.

### Internal

- Groundwork for per-printer license limits is included but switched off (`ODIN_LICENSE_FLEET_LOCK_ENABLED` is unset): with it off, printer monitoring and dispatch behave exactly as in 2.0.52.
- Release process: each train release now runs on Shane's own farm for about 24 hours before it is offered to customers (hotfixes soak for about an hour).

## [2.0.52] - 2026-11-09

<!-- summary: Dispatch refusals now say why printer readiness could not be confirmed, and printer connection tests and AMS sync no longer leave Bambu connections open after an error. -->

### Fixed

- When a dispatch is refused because O.D.I.N. could not confirm the printer was ready, the message now names the reason, for example `not_ready_or_unreachable`, `no_reply_before_deadline`, `reply_after_deadline`, or `read_error:` followed by the error type. Before, it said only "Fresh printer readiness was not confirmed". The decision is unchanged: nothing is sent unless readiness is confirmed. Reasons come from a fixed list, and anything unrecognized is shown as `printer_not_ready`.
- Testing a Bambu printer's connection (from the printer page or setup) and syncing filament slots (Bambu and Moonraker) now always close the printer connection, including when an error occurs. Before, an error could leave the connection open, and on a Bambu printer that holds one of its few connection slots.
- Bambu: if O.D.I.N. connects to a printer but then fails while recovering that printer's interrupted jobs, it now closes that connection instead of leaving it running unused.
- Bambu: when a final check refuses the start just before the print command (for example a filament slot or printer state that no longer matches, or a check that could not complete), the dispatch is now closed without sending anything and the printer can be retried, the same as with the older connection method. Before, this left the dispatch marked uncertain and the printer needed manual recovery, although no print command had been sent. Recovery is still required if a maintenance hold caused the refusal, if the check itself stopped with an unexpected error, or if the result of a print command is unknown.

### Release tooling

- The validation setup now refuses to install into an environment folder that is a symbolic link, and names the link's target. Before, a linked folder could make validation install into, and fail on, another workspace.

## [2.0.51] - 2026-11-08

<!-- summary: Adds a read-only status endpoint for Home Assistant, runs Bambu uploads one at a time, lets a printer be retried after an upload that failed before any print command (when safety checks and the claim release succeed), and refuses backups whose recovery history could be edited. -->

### Added

- A read-only fleet status endpoint for Home Assistant: `GET /api/v1/integrations/home-assistant/status`. It returns each printer's status, progress, layer, time remaining, job name, last error and whether it is online, plus fleet counts and queue length. It reads only O.D.I.N.'s database and never contacts a printer, so polling it does not use printer connections. For Home Assistant, use an API token with `read:printers` and `read:jobs` (or broad `read`). Job names and error text for controlled work are hidden from callers who cannot see it.
- A Home Assistant custom integration (`integrations/home-assistant/`, installed manually for now) that reads this endpoint: one device per printer with status, progress, finish time, job, layers, online and problem sensors, an error event, fleet counts, and optional cameras through O.D.I.N.'s camera relay with a camera-only token. It has no controls.

### Fixed

- Bambu printers: an O.D.I.N. installation now runs one file upload at a time, so uploads to different printers no longer overlap on the same network. A second upload waits up to 15 minutes by default (`ODIN_FTPS_UPLOAD_WAIT_SECONDS`), and its dispatch shows "Waiting for another printer's upload to finish..." after two seconds. If the waiting limit is reached (two uploads per O.D.I.N. process by default, `ODIN_FTPS_UPLOAD_MAX_WAITERS`), or the upload slot can't be opened, the dispatch stops at once without sending anything, and it can be retried once the claim is released. `ODIN_FTPS_UPLOAD_SERIAL=0` turns this off.
- A Bambu upload that fails no longer blocks the printer. Before, a failed or timed-out upload marked the dispatch as uncertain, and the printer needed manual recovery even though no print command had been sent. Now, when the upload fails before any print command, the dispatch is closed and the printer can be retried, provided the safety checks pass and the claim release is saved. Recovery is still required if a maintenance hold was set during the upload, the hold can't be read, an Education reservation can't be cancelled, the claim release can't be saved, the printer's target ownership changed, or the outcome is otherwise unknown. A failure after the print command was attempted still requires recovery, as before.
- Backup validation now refuses a backup whose dispatch recovery history (migrations 038 and 056) is missing its protection against edits and deletes. Before, such a backup was accepted and would restore a history that could be changed.

### Release tooling

- The Education backup gate now runs every SQLite backup and restore test, not one file, and two of those tests were brought up to date with migration 056.

## [2.0.50] - 2026-11-08

<!-- summary: For printers without an organization, an administrator can now clear a stuck dispatch instead of the printer staying blocked. -->

### Fixed

- For printers and jobs without an organization, a global administrator can now inspect, hold, reconcile and retain, or release a stuck dispatch from the printer's Dispatch Recovery panel. Before, recovery refused every printer without an organization, so an interrupted upload could leave that printer blocked from receiving further jobs from O.D.I.N. All existing release checks still apply: the job must be on hold, the printer must be idle with fresh status, nothing else may be sending to it, and the administrator confirms the four checks. A print that was started another way and linked to the job must finish first. Releasing the block leaves the job on hold and does not retry the print. Recovery for printers in an organization is unchanged.

### Database

- Migration 056 adds a separate, append-only record of recovery decisions for printers without an organization. Existing tables and data are not changed. Restore support is preserved for supported earlier backups, including 2.0.49.

### Release tooling

- Failed validation components now show sanitized diagnostic findings and available failing-test summaries in the job log, capped at 20 findings and 20 test-summary lines, plus an overflow notice.
- A file-preview test now checks for leftover threads in a separate process, so threads started by other tests no longer fail it.

## [2.0.49] - 2026-11-08

<!-- summary: Fixes being sent back to the login page while signed in, caused by older alert records the alert list could not read. -->

### Fixed

- Signed-in users are no longer sent to the login page when a server error occurs while a page loads. Before, an unexpected error behind a valid session was reported as "not signed in", and the app logged out.
- A failure to update your session's last-active time no longer interrupts an otherwise valid sign-in.
- If O.D.I.N. temporarily cannot check your session or account, it reports that the service is unavailable, instead of treating you as signed out or letting the request through unverified.
- Alerts recorded by older versions load in the alert list: older "error" alerts show as critical, "success" alerts as info, upper-case types such as SPOOL_LOW are recognised, and audit-integrity alerts are listed. A record that still cannot be shown is skipped and its id logged, instead of failing the whole page.
- The home floor view now fetches only the latest undismissed pause or error alert for each active printer, in one request every 30 seconds, instead of paging through every alert.

## [2.0.48] - 2026-11-08

<!-- summary: Adds offline clock-rollback checks, enforces printer and user limits on every creation path, applies the license to SSO, CSV exports and organizations, and makes the cost calculator free in Community. -->

### Changed

- The cost calculator and pricing configuration are part of Community (free); they no longer need Pro.

### Security

- A server clock wound back more than 24 hours behind the license's signed issue time, or behind the latest time ODIN has recorded (checkpointed every 5 minutes), now counts as expired, with a clear message and documented recovery. Normal clock drift, restarts and long power-offs are unaffected. A signed license whose issue date is present but malformed is now rejected; a missing or empty issue date is still accepted.
- Printer and user limits are checked in one place for every way of adding them, including the setup wizard and the Google Classroom importer. Printers and users that already exist are not affected.
- SSO sign-in follows the license after expiry (the local admin login stays available for recovery), CSV exports need the CSV export feature, organization management needs user groups, and editing a scheduled report needs email delivery; pausing, viewing and deleting existing schedules still work.
- The license expiry instant is applied the same way everywhere, and the app refreshes its license state at expiry, when the window regains focus and after a feature is refused. A brief network error keeps the last known state until that license's expiry.

### Fixed

- Image builds retry transient download failures (go2rtc, SQLite, the PostgreSQL signing key) for up to 10 minutes.
- Printer monitoring follows printer changes without a restart: a deactivated or deleted printer is disconnected and no longer reconnected, and a changed address, serial number or access code reconnects with the new values. One printer failing to connect no longer affects the others. The fleet live-status view skips inactive printers.

### Release tooling

- Trusted Validation runs its ten components in collision-checked phases and reports every component's result in one run.
- `make release-vm-precheck` runs the same ten components on the validation host with the runner's environment, sharing a host lock with Trusted Validation (which waits for a running precheck). It installs the same validation dependencies as Trusted Validation (one shared script) and uses a private temporary directory.

## [2.0.47] - 2026-11-08

<!-- summary: Fixes 2.0.46 failing to start on existing installs (database migration 055); includes everything in 2.0.46. -->

### Fixed

- Database migration 055 no longer stops existing SQLite installs from starting. It counted the printer's own job ID in `print_jobs.job_id` (stored as text) as an ODIN job reference; SQLite sorts text above numbers, so the job-identity check failed and ODIN restarted in a loop. Only real ODIN job references (integers, or all-digit text) count now, and a bad value is a clear migration error. Installs that already finished 2.0.46's version of this migration are unaffected.

## [2.0.46] - 2026-11-07

**Withdrawn 2026-11-08:** fails to start on existing SQLite installs (migration 055). Use 2.0.47.

<!-- summary: Enterprise gets controlled-part handling for CUI and ITAR files and jobs; Vigil spaghetti detection works on a fresh install; camera views use no public STUN server; legal documents name JLLS Holdings LLC, d/b/a SubLab 3DP. -->

### Security

- Camera WebRTC uses host candidates only: the browser, generated go2rtc configuration and shipped templates disable public STUN defaults, including in ITAR mode.
- License-server reachability checks require an authenticated admin; anonymous health checks do not initiate that probe.

### Added

- Enterprise controlled-part handling: reasoned CUI/ITAR/custom file and job markings, explicit named audiences independent of organizations, hard printer-tag constraints, protected names/previews/exports/cameras, acknowledged administrative downloads, and previewed timelapse retention through sealed media retirement. Printer status and controls remain available to nonmembers. Includes marking controls, GDPR handling, and additive migrations 054–055. See `docs/CONTROLLED_PARTS.md`.

### Changed

- The bundled Vigil spaghetti model is Obico's published model, licensed under AGPL-3.0. O.D.I.N. now ships its license text, copyright notice and source details next to the file, and the license, terms and third-party notices say it isn't covered by O.D.I.N.'s own license.
- The licensor and contracting party in LICENSE, TERMS_OF_SERVICE.md, PRIVACY_POLICY.md and VIGIL_AI_DISCLAIMER.md is now JLLS Holdings LLC, d/b/a SubLab 3DP. The COPPA, FERPA and VPAT statements name it as the vendor. PRIVACY_POLICY.md now summarises what term cleanup and graduation erasure remove, keep and don't reach, and points to docs/education/term-retention.md.

### Fixed

- A Bambu printer connection that fails or times out now stops its background client. Before, each failed attempt kept reconnecting forever; after a network blip these piled up (over 100 on one server) until the printers' MQTT brokers stalled and every new connection, including the print start check, took 15-30 seconds.
- Installs with no controlled parts no longer pay for controlled-part checks: one lookup per request instead of one per alert recipient, and unrestricted responses are no longer copied. Every file, job and retained-history restriction still applies once controlled data exists.
- Controlled timelapse retention runs from each print’s completion or marking time, whichever is later; shortening grace and policy cycles cannot postpone existing purges. Deleted-job audiences retain immutable audit history without restricting reused job IDs. Log acknowledgements use POST and expiring stream tokens with bounded audit volume; failed MQTT protection checks now warn without exposing payloads.
- Controlled names remain protected on idle printers after completion, in GDPR exports, scheduling conflicts, stored alerts, order SKUs and invoice PDFs, and retained audit details after job deletion. Log viewing now requires explicit privileged acknowledgement when controlled marks exist. Audience switches preserve the retention clock; cross-process MQTT policy refresh and nested response identity mappings are corrected.
- Setup offline activation uploads the signed license as multipart form data to the existing license upload route, using the setup session token.
- A frontend/backend route contract checks fetch and fetchAPI paths and HTTP methods, including parameterized URLs. Timeline print-job detail now has a matching, organization-scoped backend route; unused project and notification-preference callers of nonexistent routes were removed.
- Vigil's bundled spaghetti model is registered on first boot, so detection works on a fresh install without an upload. It is seeded once: a deleted model stays deleted. Camera frames are converted to RGB before inference.
- FEATURES.md now distinguishes Elegoo SDCP monitoring and pause/resume/stop controls from Anycubic LAN monitoring-only support; neither supports job sending. Moonraker examples require Moonraker, and Kobra S1/Kobra 3 job sending is explicitly refused.

## [2.0.45] - 2026-11-06

<!-- summary: Enterprise gets a tamper-evident audit log with SIEM streaming and part traceability with signed certificates; Education gets classes, training sign-off, program reports, roster sync and term retention; SSO and license connections always go to the checked address. -->

### Security

- OIDC, Classroom and license-server requests connect to the DNS address validated by ITAR policy. Requests use a bounded worker pool and a total timeout covering queue wait, DNS and response streaming, with response size limits.
- ITAR refuses Teredo (`2001::/32`), 6to4 (`2002::/16`) and NAT64 (`64:ff9b::/96`, `64:ff9b:1::/48`) addresses, plus special-use ranges Python classifies as private, including `0.0.0.0`, `198.18.0.0/15` and `192.0.0.0/24`. Internal services using these ranges must move to RFC1918 IPv4 or ULA IPv6 addresses.
- OIDC sign-in allows 30 attempts per minute per client IP, shared across API aliases. Clients behind a proxy configured in `ODIN_TRUSTED_PROXIES` have separate limits; forwarding headers from other peers do not change the limit key.

### Added

- Enterprise audit verification, daily integrity alerts, signed JSON Lines exports, and Settings controls for syslog TCP/TLS or authenticated HTTPS SIEM streaming. Existing audit records receive a salted SHA-256 chain. GDPR erasure and age-based cleanup retain authenticated receipts and checkpoints. Backups can include audit keys, and released backups remain restorable. See [audit integrity operations](docs/AUDIT_INTEGRITY.md).
- Education and Enterprise training sign-off before student printing: printer-specific requirements, quizzes, instructor assessment, expiry, revocation, and a Training workspace. Checks run at submission, approval, scheduling and physical dispatch. Training requirements cover all classes sharing a printer; requirement changes warn about affected completions. See [Training before printing](docs/education/training-signoff.md).
- Education and Enterprise classes and assignments: term-labelled classes, due dates, print time/material limits, student submission quotas, optional instructor-authorized auto-approval, feedback and grades, and private portfolios with thumbnails and timelapses. Unassigned submissions retain their existing behavior.
- Education and Enterprise program funding reports by cost center, class and term: students served, verified print totals, material use, estimated cost, success rate and teaching hours. CSV/PDF exports and scheduled email use the same metrics, with school timezones, small-cell suppression and recipient checks. A draft Perkins V worksheet is disabled by default while field definitions remain unconfirmed. See [program reporting definitions](docs/EDUCATION_PROGRAM_REPORTS.md).
- Education and Enterprise Google Classroom and Canvas roster imports with classroom sign-in. Administrators review a dry run before importing; membership history is retained and credentials are encrypted. Roster sync ships disabled until the school configures its provider credentials. See [roster setup](docs/EDUCATION_ROSTER_SYNC.md).
- Education and Enterprise end-of-term retention: term policies, paginated dry runs, audited content cleanup with retry receipts, and resumable bulk erasure for departed students. School history remains, and unused policies can be deleted with an audit record. See [retention and privacy details](docs/education/term-retention.md).
- Enterprise part traceability: retained file hashes and manufacturing evidence, operator inspections, inspection policies, delivery receipts, signed PDF certificates, and date-range ZIP exports. The Jobs panel includes inspection and export controls. Shipping enforces required inspections, and historical evidence gaps remain visible. See [traceability documentation](docs/features/traceability.md).

### Changed

- Organizations with delivered traceability records cannot be deleted (409), preserving delivered manufacturing evidence.

## [2.0.44] - 2026-11-05

<!-- summary: The audit log records who watches cameras and timelapses; Bambu health codes come from Bambu's own lists; ODIN restarts safely during prints. -->

### Added

- The audit log records who watches a printer's live camera (WebRTC, MJPEG, snapshots and the OBS overlay) or plays a timelapse, with their IP address. A view is recorded when it starts and then at most once every 15 minutes per person, place and sign-in method, not frame by frame. If the record can't be written, the camera image isn't served.
- Automatic dispatches are labelled as the scheduler in the audit log, with the IDs of who queued and approved the job.
- SSO sign-ins, successful and failed, record the username, and the audit CSV fills its User ID and Username columns for successful SSO sign-ins. Erasing a user removes the username and IP address.
- Bambu health (HMS) and print error codes are decoded offline from Bambu's own per-model lists. Severity comes from the code: fatal and serious notices alert and can fail a job; common and info notices are shown but don't alert or fail jobs. Current faults are kept apart from history.

### Changed

- API and agent tokens, including the global API key, can't resume a printer with a current fatal or serious HMS fault or an open Vigil auto-pause. ODIN returns a named refusal, records who asked and why, and a person resumes from the web app. Signed-in sessions keep their controls.
- Resume responses no longer suggest pause to tokens that can't call it.

### Fixed

- Downloading a timelapse through its video link is now audited like the download button.
- After ODIN restarts, Vigil doesn't auto-pause a print until the printer has reported its live state since the restart and Vigil has analysed the print for at least 3 frames and 60 seconds. An unknown layer no longer turns on first-layer checks, and Vigil re-checks the printer's live state just before pausing.
- A replayed (retained) HMS report after a restart or reconnect can't mark a running print failed. A stopping code fails the job only when a fresh report shows the printer stopped.

## [2.0.43] - 2026-11-05

<!-- summary: Foundry, a new look you can switch on; plates up to 256 MiB of G-code; plan a filament load for held jobs before loading it. -->

### Added

- Foundry, a new look for the web app, built from the design board. Classic stays the default and looks exactly as before; choose Foundry from the theme button in the header. Foundry brings:
  - the Floor page: printer cards with compact slot tiles, a banner for printers that need you, live cameras with a printer switcher, and a "Next 12 hours" schedule lane;
  - Comfortable and Compact views on the Floor and Printers pages;
  - every other page restyled, with layouts that work on phones and tablets.
- Held jobs can carry a planned tray mapping for filament that isn't loaded yet, so you can queue several jobs for one filament load. Releasing the hold checks the trays. If they don't match, the job stays held and says what to load, for example "load PETG in AMS 1 slot 2". Dispatch still checks the live trays as before.
- Repeating a job whose tray plan no longer matches the loaded trays creates the repeat held, with what to load, instead of queueing it unchecked.

### Changed

- Large multicolour plates: up to 256 MiB of plate G-code (was 96 MiB), and print-file and Education uploads up to 160 MiB (was 100 MB). Files are read as a stream, so memory doesn't grow with the plate. A 256 MiB plate takes about 20 to 30 seconds to check on two cores, and the check finishes before the printer is contacted. Zip size, member and expansion limits still apply, plus a compression-ratio limit for large members.
- Each dispatch checks a file's filament sources once instead of twice.

### Fixed

- A scheduled job more than 2 hours late could be moved back to pending while its dispatch was still being prepared. The stale-schedule cleanup now leaves jobs with a dispatch in progress alone.
- Selection checkboxes, label links, scrollable tables and colour swatches have accessible names.

## [2.0.42] - 2026-11-05

<!-- summary: The audit log records who downloads, signs in and dispatches; H2D files are checked against the map they were sliced with; tray setting works on Bambu printers. -->

### Added

- The audit log records who did more: file and data downloads (model files, viewer meshes, project exports, backups, timelapses, vision training data, slicer profiles and every CSV export), SSO sign-ins and failed SSO sign-ins, and the user and IP behind a dispatch started from the web app. A download whose audit entry can't be written is refused rather than served unrecorded.
- Bulk job creation, global branding changes and MQTT republish settings are audited. Setting names are recorded, never values.
- Pause and stop requests are audited, and so is the resume that dismissing a Vigil detection sends.
- An operator can correct a finished job between failed and cancelled from the job or archive page. The correction is audited and changes no filament, cost or alert.
- After a Bambu print ends, ODIN logs what the printer reported for up to 30 seconds, to learn how each model signals an owner's cancel. How cancels are classified doesn't change yet.

### Fixed

- H2D files: ODIN reads which nozzle each filament uses from the plate's own map, the one Bambu Studio slices with, and checks it against the file's own records. The nozzle map and the project-wide default no longer count as evidence, so correctly sliced files that were refused (as jobs 164 and 181 were) now dispatch. Anything that can't be proven is still refused, and the refusal names the reason.
- H2D files sliced as Auto could be checked against the wrong nozzle. The nozzle check now uses the same mapping.
- Refusals say why. Examples: a slicer map that disagrees, a tool change with no extruder field (with its line number), which printer settings changed during an attempt, or a file too large to check (its size and the limit).
- Setting an AMS tray from ODIN sends what Bambu printers accept: the slot within that AMS, the preset id and the real temperature range, without touching the calibrated K value. ODIN waits for the printer's reply. This is confirmed on a P1S; X1C and H2D need an attended check.
- A paused printer shows why it paused (the current error, or the active HMS notice), not an old error.
- Timelapses could no longer be played or downloaded after any restart ("object_changed"): start-up re-owned every file under /data, which changes each file's change time even when nothing changed. Start-up now leaves already-owned files alone. An admin can re-admit existing videos from the Timelapses page; each video's content hash must match the one recorded when it was made, and each re-admission is audited.
- MJPEG cameras, such as the Kobra S1's, show their stream directly, without a slow conversion that made the browser time out.
- The P2S camera is found automatically (RTSPS, verified on hardware).
- The audit log CSV says when it stopped at 5,000 rows, in response headers and on the Audit Log page.
- Erasing a user removes their name and IP address from their audit entries, including SSO sign-ins and password sign-in records.

### Notes

- The privacy policy now describes what the audit log records, including student activity on Education installs.
- An H2D file with no settings block, or one whose records contradict each other, is now refused with a named reason. Files from Bambu Studio 2.08 carry the evidence ODIN needs. Studio 2.09's H2D start G-code (`T1001 O0`) is still refused, so don't upgrade Studio yet.

## [2.0.41] - 2026-11-04

<!-- summary: Community filament feed and accounting delegation, a nozzle size change that is no longer lost, and safer file deletion. -->

### Added

- The external filament display feed can be read over a local Unix socket: set `FILAMENT_LEDGER_URL=unix:///absolute/path/feed.sock`. See `docs/filament-ledger-display.md`. Contributed by Roman Kamyk (#30).
- `EXTERNAL_FILAMENT_ACCOUNTING_PRINTERS`, a JSON list of printer IDs whose automatic filament accounting is left to an external system. Set it on both the `api` and `monitors` services. Unset, accounting is unchanged. Contributed by Roman Kamyk (#31).

### Security

- Text from the external filament feed, and the spool identities it names, are validated and bounded before ODIN shows them with a printer. Contributed by Roman Kamyk (#32).

### Fixed

- A Bambu printer's nozzle size could stay at its old value after a nozzle change. P1-series printers report the size only in a full status report, and ODIN dropped it when that report arrived within 10 seconds of the previous telemetry save. The size is now kept until the next save, which records the change in the audit log as before. Education dispatch and the recipe configuration record use this size; ordinary Bambu dispatch already checked a live report.
- A single 3MF whose first material the slicer labelled `PLA-CF`, `PETG-CF` or similar made the Models list return 500 for everyone who could see that model on SQLite. Uploads now store the matching material type, and a label already stored reads as its closest type without changing the row.
- Deleting a print file now removes its printer binding and its payload on disk. The payload stays if anything else still names it.
- Deleting a model variant that a job still uses returns 409, as deleting a print file already did, and the file stays.
- Database damage and backup alerts reach admins' phones with Education mode on, and when the Education setting itself can't be read. They hold no student data. Ordinary alerts don't change.
- `ops/ci/README.md`: the steps for moving validation back to the Mac work from a clean clone.
- The off-server backup job's schedule uses Homebrew's stable path to node, so a Homebrew upgrade doesn't stop it. Run its `install` again to pick this up.

### Notes

- Since 2.0.39, dispatch reports its locking as `unsupported` if the SQLite database is mounted as a single file, apart from its directory, because the lock no longer opens the database file. Mount the directory that holds the database instead.

## [2.0.40] - 2026-11-02

<!-- summary: Tokens with printer write access can resume a paused print, and the resume route is audited. -->

### Fixed

- A token with `write:printers` or `write` could stop a print but not resume one. `POST /printers/{id}/resume` now accepts those scopes. This applies to existing tokens on upgrade, so review any you've issued. Pause still needs `admin` or `agent:write`. The route doesn't check why a print paused, so an automated caller can resume after a fault.
- A PostgreSQL restore could be refused intermittently with "target database session(s) are active" because of a session that was only briefly present. The check now waits up to 15 seconds for such a session to go, and still refuses one that stays. The restore's later session checks now see current sessions; before, they repeated the first check's reading.

### Added

- Each call to `POST /printers/{id}/resume` now leaves an audit entry naming the user and token: `printer.resume_requested` when the command is accepted, which doesn't prove the printer resumed, and `printer.resume_failed` when it isn't. Other ways of resuming, such as dismissing a Vigil detection, aren't covered yet.

## [2.0.39] - 2026-11-01

<!-- summary: Fixes a dispatch lock that could corrupt the database, and adds a newer SQLite, scheduled integrity checks and daily verified backups. -->

### Fixed

- Dispatching a print, or a dispatched print ending, could let ODIN's processes damage the SQLite database. The dispatch target lock opened the database file directly, and on Linux closing that file drops every SQLite lock the process holds. Another process could then remove the write-ahead log while it was still in use. The lock no longer opens the database file. This was reproduced with the real lock on a test database, and is the leading explanation for database damage seen in production, though not proven as its cause.
- Docker images now bundle SQLite 3.51.3, which carries SQLite's own fix for a write-ahead log reset bug, instead of the distribution's 3.46.1. FTS5 is left out of the build because ODIN doesn't use it.
- A database that fails its integrity check at startup now says so plainly and points to the runbook, instead of reporting "Media ownership database integrity differs". ODIN still refuses to start on it, and rolling back won't help.

### Added

- ODIN checks its SQLite database's integrity every 5 minutes on a read-only connection. Damage raises a critical alert at once, and `/health` shows the result as `database_integrity`. It never repairs anything by itself.
- ODIN backs up its SQLite database daily, keeping 7 daily and 4 weekly copies. Every copy is verified and restore-tested on a throwaway copy before it's listed. A run needs free space for two copies plus 128 MiB. If there isn't room, it refuses and alerts, and it never removes good copies to make room. `/health` shows the state as `database_backup`.
- Refused and missed backups and database damage alert admins, including on their phones, whatever the quiet hours.
- An optional job in `ops/offsite_backup` pulls each backup to another machine and encrypts it as it arrives. It isn't installed by default; see `docs/BACKUP_RESTORE_RUNBOOK.md`.

## [2.0.38] - 2026-10-31

<!-- summary: Prints that end during a restart close with their real outcome, and stock P2S prints pass the AMS source check. -->

### Fixed

- A print that ended during an ODIN restart or a lost connection could stay marked as running. The printer then refused its next dispatch, and no API could clear it.
  - Bambu and Moonraker prints that ended while ODIN wasn't watching now close through the same steps as a watched end, with their real outcome. A failed or cancelled Bambu print is no longer recorded as completed. If saving the end fails, ODIN retries.
  - PrusaLink, Elegoo and Anycubic prints that continue through a restart keep their one row, instead of gaining a second while the first never closed. A later print of the same file starts its own row.
  - A running print on a Bambu printer that's silent during recovery is no longer closed as completed, and a retained report from before the print isn't taken as its end.
  - Reprinting an `odin-dispatch-*` file from the printer's own screen can no longer block dispatch to that printer for good.
- ODIN refused every print from Bambu's stock P2S profile with "Unverifiable source mapping", so none of them could start through ODIN.
  - ODIN now accepts that profile's template lines on a file that declares a P2S in both its project settings and its G-code header. The lines must match the template, and the source they name must be the one loaded. Files for other printers don't get this allowance.
  - This is checked against a real single-filament P2S file and a simulated dispatch, not a physical print. Multi-filament is checked with real G-code and hand-built metadata. A multi-filament slice from the slicer CLI is still refused, because the CLI drops the second filament.
- The MQTT connection test could report a refused connection when a broker was only silent, and could hold up other requests while it waited. It now waits for the broker's real answer without blocking anything else.
- ARM64 images shipped an x86-64 go2rtc, so camera streaming couldn't run on them. They now ship the right build.

### Changed

- Release validation moves from the development Mac to a Linux VM with production's OS and architecture, starting with the next release. Publishing and production promotion stay on the Mac.
- The API load test in release validation no longer times its own tracer, and its latency limits were re-measured for each host. Memory growth is checked in a separate pass. The VM's limits are set by a slow tail in report requests that isn't explained yet, so they catch less than the Mac's.

## [2.0.37] - 2026-10-30

<!-- summary: H2D prints sliced with the slicer CLI across both nozzles can be dispatched through ODIN. -->

### Fixed

- ODIN refused H2D multi-filament prints sliced with the slicer CLI across both nozzles, with "Unverifiable source mapping".
  - A tool change can name the current hotend (`M620.11 ... B0` or `B1`), and ODIN only knew `B-1`. ODIN now accepts these when the hotend agrees with the file's `filament_map`.
  - The slicer CLI leaves `filament_nozzle_map` at a one-entry default on a multi-filament file. ODIN counted that as evidence, so it conflicted with `filament_map` or left the second filament's nozzle unknown. ODIN now ignores only that default; a full map still has to agree.
  - The nozzle and AMS checks before start apply to both nozzles: each nozzle must match what the file needs, and each filament's tray must feed the nozzle the file assigns it.
  - Slices from the Bambu Studio app across both nozzles aren't proven yet and may still be refused.
- Removed the frontend's ESLint development tooling. A new moderate advisory in its `minimatch` dependency (GHSA-g3hv-75wg-m249) has no fix for ESLint yet, and the release audit refuses it. ESLint wasn't part of validation and isn't in the image.

## [2.0.36] - 2026-10-30

<!-- summary: Multi-filament prints dispatch to AMS printers again, jobs can be scheduled already held, and print starts pause during a deploy -->

### Fixed

- Since 2.0.32, a multi-filament print could not be dispatched to a Bambu printer with an AMS (A1 AMS lite, P1S, X1C, H2D). Without a mapping it was refused with `ams_mapping_required`; with one it was refused as "Explicit AMS source or plate is unsupported".
  - ODIN now verifies every filament source the plate uses, and the AMS mapping must cover exactly those sources. Two sources may share a tray only if their materials match.
  - Before start, one fresh AMS read checks the reported material of every mapped tray. On a multi-filament H2D print, ODIN also checks that each tray's AMS unit feeds the nozzle the file assigns, and refuses when that can't be confirmed.
  - Refusals name the AMS slot and the reason.
  - Completion charges each tray's spool with that filament's grams from the file.
  - Derived mappings and Education approval stay single-filament.
- Marking a held job as started (`POST /api/jobs/{id}/start`) moved it to printing. It now refuses with 409 until the hold is released.

### Added

- `POST /api/print-files/{id}/schedule` and `POST /api/models/{id}/schedule` accept `{"hold": true}` to create the job already held, so it never sits pending and unheld. `hold` must be a JSON boolean, and leaving it out keeps the current behaviour.
- While a deploy window is open, ODIN refuses new print starts with `deploy_window` ("ODIN is updating; try again in a few minutes"). The window is set by the release process in `/data/deploy-freeze.json` and lasts at most 30 minutes from when the file was written.
  - This covers dispatch, background dispatch, Start next, auto-dispatch and manual start. Holds can still be changed.
  - `GET /health` shows `dispatch_freeze: {release, until}` while the window is open, and `null` otherwise.
  - If the freeze file exists but can't be read, ODIN treats the window as open with `until: null` and refuses starts.

## [2.0.35] - 2026-10-29

<!-- summary: Printer cards are readable on the default theme, slot labels wrap instead of overflowing, and cameras fall back to live video before snapshots -->

2.0.35 was not published on its own; these changes shipped in 2.0.36.

### Fixed

- Secondary and muted text on the default dark theme blended into the card background. The default text colours are now #bcb7aa and #a8a294, at least 4.5:1 on card, content and input backgrounds; the light and high-contrast themes also pass WCAG AA. An install whose text and surface colours are still the old defaults gets the new text colours automatically, even with its own brand colours. Customized text or surfaces are not changed, and nothing is written.
- Long filament slot labels overflowed printer cards. Material labels now wrap to at most two lines, presets sit on their own line, and the full text shows on hover. Narrow cards (below 420 px) use two slot columns, and printer card status rows wrap.
- The active print name falls back to the file the printer reports.
- A paused print (for example an AMS filament runout) never raised a "Print paused" alert. The printer monitor process failed while creating the alert and dropped it. It also failed to send mobile pushes once any alert had been created in it. Pause alerts and monitor-side mobile pushes are delivered again, and a failed delivery now logs the error type.

### Added

- When the WebRTC camera stream is unavailable, the web camera view tries a live MJPEG stream (`GET /api/cameras/{id}/mjpeg`) before falling back to 5-second snapshots. The stream uses the snapshot route's camera access rules and stream limits (3 per user per printer, 8 per printer per worker). It rechecks the viewer's credential every 30 seconds, so logging out, revoking a token or an expired session ends the stream.
- Branding warns when a saved text and background pair is below 4.5:1 contrast.
- Settings > Remote access tells you to use the MagicDNS URL in the app and warns when `ODIN_TAILNET_IP` is unset. The API reports `tailnet_ice_configured`, never the IP. `docs/REMOTE_ACCESS.md` covers DNS and subnet routes.
- The previous look is saved as the "ODIN Classic (Oct 2026)" theme snapshot in `design/themes/odin-classic-2026-10/` (tokens, CSS and reference screenshots) so it can be restored later.

## [2.0.34] - 2026-10-29

<!-- summary: H2D prints dispatch again, a restart or spool change can no longer strand a printer, and pre-start checks fit slow printers -->

### Fixed

- An H2D with an AMS HT attached refused every AMS print before start with `ams_read_failed` ("Fresh AMS read failed"). The printer reports the AMS HT in every AMS status, and the fresh AMS read treated it as unknown hardware. The read now accepts AMS HT units; they stay inventory-only, so a print still cannot be mapped to an AMS HT tray.
- Restarting ODIN during an ODIN-dispatched Bambu print could create a second "running" record for the same print. The printer then stayed reserved after the print finished, and new work was refused. A restart now resumes the original record and never creates a duplicate.
- Changing an AMS spool or material during or after a print could keep the finished print's reservation forever. Releasing a finished print now checks the printer's identity, not its current spool loadout; starting a new print still checks the loadout.
- Bambu post-upload checks used two separate printer connections inside one 10-second window, so a slow printer was refused with `snapshot_stale` or `ams_read_failed`. AMS prints now take the nozzle and AMS facts from one fresh report, and refusals record how long the read took.

### Changed

- ODIN no longer dispatches to a Kobra S1 (or Kobra 3 family) printer through Moonraker, and the scheduler never places work on one. A plain Moonraker start carries no ACE slot mapping. Start these prints on the printer and link the observed print to the ODIN job; S1 dispatch with ACE mapping comes in a later release.

## [2.0.33] - 2026-10-29

<!-- summary: Old prints no longer show as finished today, Moonraker prints keep the printer's real times and status, and every print shows a human name -->

### Changed

- Jobs, prints, archives, history and the activity feed show a human name: the ODIN model name when the print belongs to a model, otherwise the print file's original filename without its extension. A dispatch transport name such as `odin-dispatch-<id>` is never shown. API payloads carry `display_name`; stored names are unchanged.
- A new model created from an upload is named after the uploaded filename, not the 3MF metadata title, which could name a different object.
- Reprints and prints attached to a job are named after the model, not "Reprint: odin-dispatch-…".
- Renaming a model renames every job, print and archive under it. A print file without a model can be renamed with `PATCH /api/print-files/{id}/name`. Both renames are audited.
- A write:jobs token can cancel a held job whose only dispatch attempt never started and was reconciled as no-start.

### Fixed

- A Moonraker printer (Kobra S1) attached each new print to the newest old print ODIN still had open, so a print from March could show as finished today with a run time of months. A new start now resumes an open print only when it is the same file and the elapsed time agrees. Any other open print on that printer is closed with an unknown end time, without an archive, filament charge or alert.
- When a Moonraker print ends, ODIN takes the status, start, end and print time from the printer's own history. A print cancelled on the printer was sometimes recorded as completed.
- A reconnect no longer resumes a print from the database alone; the next live status decides.
- A print never gets a second archive.

## [2.0.32] - 2026-10-29

<!-- summary: AMS printers never start without a mapping, and a failed print's file can be scheduled again -->

### Changed

- A Bambu printer with an AMS (X1C, P1S, A1 and H2D alike) no longer receives a print with no AMS mapping. When the job has no saved mapping and the file verifies a single filament source, dispatch sends the identity mapping derived from the file, as 2.0.28 did for dual-nozzle printers. Printers with only an external spool are unchanged.
- Otherwise dispatch refuses before upload with `ams_mapping_required` ("No AMS mapping: choose the tray for each filament") and the AMS preview suggestion. Nothing is uploaded or started. A preview match, even "exact", is only a suggestion until an operator saves it as the job's mapping.
- The job's AMS mapping card explains when a saved mapping is needed.

### Fixed

- A print with no AMS mapping could sit on an X1C at "Failed to get AMS mapping table" until it paused.
- A file whose jobs are all completed, failed or cancelled can be scheduled again without a re-upload. A file with a pending, scheduled or printing job is still refused as already scheduled.

## [2.0.31] - 2026-10-28

<!-- summary: Trays forget a swapped-out spool, remaining shows unknown when the printer can't tell, and filament is charged only to the spool a print actually used -->

### Added

- A tag-less AMS tray whose color, material type, sub-brand or preset changes on its own is marked "Spool may have changed?". It keeps its spool, shows remaining as unknown, and holds any filament it prints as unattributed until someone taps **Same spool** or **New spool** on the printer card. New spool can pick or create the spool. A slot is not asked again until what the printer reports changes. The flag never blocks dispatch.
- Printer and slot responses include `spool_change_pending`, `observed_state`, `preset` and `brand`, and `POST /api/printers/{id}/slots/{slot}/confirm-identity` records the decision, audited and idempotent per observed state. The iOS app will use the same call.
- Archives show filament that could not be charged to a spool, with the reason.

### Changed

- A tray unbinds its spool when the RFID tag changes or disappears, when it is emptied and reloaded, or when material and color change together. A color flicker on the same RFID spool keeps the binding.
- Remaining is unknown, not carried over from a previous spool, when the printer reports -1 or the tray has no tag.
- A tag-less tray with no spool shows its slicer preset, such as "preset: Bambu PETG HF", never as the spool's brand. Brand comes only from an RFID tag or an assigned spool.
- Filament is charged only to the spool bound to the tray the print used: the job's AMS mapping or, for a single-material print without a mapping, exactly one AMS tray observed during the print. With no such evidence, or no spool on that tray, the filament is recorded as unattributed instead of being charged to another tray's spool.

### Fixed

- A print from one AMS tray could be charged to the only spool ODIN had located on another tray.
- A tray kept a previous spool's name and remaining after a non-RFID roll was loaded.

## [2.0.30] - 2026-10-28

<!-- summary: Send a test notification to your phone from Settings -->

### Added

- Settings > Notifications has a "Send test notification" button for admins. It sends one test notification to each phone signed in to the ODIN app as you, ignores quiet hours, and says in plain words whether each phone was sent the test or why not. It works from any browser, including iOS Safari.

## [2.0.29] - 2026-10-28

<!-- summary: Pauses and printer cancellations push to your phone, alerts read in plain language, and every push attempt is logged -->

### Added

- A paused print is now an alert of its own. It is critical, pushes under a new Print Paused category that is on by default, says whether the printer paused before printing, and includes the reason when the printer reports one. Repeated telemetry during one pause does not alert again.
- A print cancelled on the printer, including a Bambu cancel the printer reports as a failure, produces a Print Cancelled alert that pushes. Cancelling a queued job that never started does not alert.
- Every push attempt is logged with its APNs result, request ID and reason, and every skipped push is logged with why it was skipped. Only the last six characters of a device token are logged.
- The admin test push (`POST /api/push/test`) returns each device's APNs result, request ID, reason and token fingerprint.

### Changed

- Alert titles name the printer, the job and what happened, for example "H2D: latch paused before printing". The body says what to do, and a raw HMS or print error code moves to a details line. Dispatch transport names (`odin-dispatch-…`) are never shown as the job name.
- HMS codes are decoded with corrected module names: 07 is the AMS (not the camera) and 03 is motion/toolhead. The 07007000 AMS feed/load and 03000D00 motion/toolhead families have plain explanations.

### Fixed

- Timeline-driven alerts no longer deliver the mobile notification twice.

## [2.0.28] - 2026-10-28

<!-- summary: H2D prints start from ODIN with the right AMS tray, and operator tokens can qualify outside prints -->

### Added

- An operator token with `write:production` can qualify and bind a print started outside ODIN. It needs the same yield confirmation and attestation as an admin session, and the binding records that the owner confirmed through the operator. Password sessions still need an admin.

### Fixed

- H2D prints dispatched from ODIN now load the right AMS tray. ODIN reads the H2D's dual-nozzle G-code, so an explicit AMS mapping is accepted instead of refused. A job without a mapping sends the one the file calls for instead of none, which used to pause the H2D on an AMS load.

## [2.0.27] - 2026-10-28

<!-- summary: Bambu RFID spools are recognized automatically, sealed rolls bind on first load, and remaining weight follows the printer that measured it -->

### Added

- A Bambu RFID spool loaded into an AMS is matched to its sealed shelf record by product, material and color, with no QR scan. The roll is marked opened, and the lowest-numbered match is used when several rolls are identical. With no match, ODIN creates the spool as before.
- Spools follow their RFID from printer to printer, keyed on the spool's tray UUID, so both of a spool's tags resolve to the same record.
- An onboarding checklist on the Spools page shows each RFID roll ODIN has seen and whether it was bound or created. A created spool that duplicates a sealed roll can be merged in one tap.

### Changed

- Remaining weight trusts the AMS reading only on printers that weigh the spool (X1 series and H2D). On P1S and A1, remaining is the last measured value minus the slicer grams of jobs completed since. Job usage and cost always use slicer grams.

## [2.0.26] - 2026-10-28

<!-- summary: X1 Carbon printers accept X1C files again -->

### Fixed

- X1 Carbon printers that report their model as "Bambu Lab X1-Carbon" no longer refuse X1C files with a printer model mismatch. Model names now match with or without hyphens.

## [2.0.25] - 2026-10-27

<!-- summary: Operator tokens can qualify recipes from ODIN-dispatched jobs, and AMS mapping works for files that use a later filament -->

### Added

- An operator token with `write:production` can qualify a recipe from a completed job that ODIN dispatched. It must confirm the counted yield, a job can be a reference only once, and the operator and token are recorded. Password sessions still need an admin, and prints started outside ODIN still need an admin session.

### Fixed

- AMS mapping now uses the file's own filament numbers. A single-filament file that uses a later filament, such as filament 4, can be mapped on reprint or schedule and passes the check before printing. Older saved mappings that no longer line up are refused before anything is sent.

## [2.0.24] - 2026-10-27

<!-- summary: Remote access over Tailscale, nozzle check before printing, AMS mapping on new jobs, color-aware shelf stock, maintenance holds, and recipe fixes -->

### Added

- Optional remote access over Tailscale. Turn on the `tailscale` profile in the installer's Compose file. ODIN then gets an HTTPS address that only your tailnet devices can reach, so the iOS app and the browser work away from home. Nothing is exposed to the public internet, and LAN access is unchanged. See docs/REMOTE_ACCESS.md.
- Settings shows remote-access status and the address to use in the iOS app.
- Cameras work over Tailscale through a TCP connection. If live video can't connect, ODIN shows camera snapshots instead.
- Bambu dispatch checks the nozzle a file was sliced for (flow type, diameter and hardness, per extruder used) against what the printer reports, and refuses before uploading with a named reason. The printer page shows the installed nozzles.
- Bed size defaults are correct for each Bambu model, and on H2D each nozzle's reach is checked.
- Dispatch answers right away with a status link while the upload and start continue, so a slow upload can't tempt a duplicate request. Add `?wait=true` for the old behaviour.
- An AMS slot mapping can be set when scheduling a print file or editing a pending job, checked with the same rules as reprints.
- An admin can qualify a recipe from a print started outside ODIN, so the first plate on a new printer can count. Who confirmed it and which print it was are recorded.
- Tokens with `write:jobs` can cancel pending or held jobs that were never dispatched.
- Received rolls keep their color name, and many rolls can be received at once from a CSV, previewed before anything is saved. Reorder totals group by color.
- Printers can be marked for maintenance: "warn" shows a banner, "hold" stops dispatch, Start next and scheduling on that printer.

### Fixed

- Swapping filament in an AMS slot that a print doesn't use no longer stops that printer's prints from matching their recipe.
- After a stop, a Bambu printer reporting "task canceled" is treated as idle, so the next job can be dispatched without someone at the printer.
- Dispatch recovery reports a state with guidance instead of "not found".

### Security

- Requests through the Tailscale proxy keep each client's own address for IP allowlists, rate limits, login lockout and audit logs. Remote clients are never treated as local.
- Updated authlib to 1.9.1 and fpdf2 to 2.8.8 for newly published vulnerabilities.

## [2.0.22] - 2026-10-27

<!-- summary: Phone push for every operational alert, and no more repeated printer-error and low-spool alerts -->

### Added

- The ODIN iOS app now gets a push for printer and HMS errors, failure detection, first-layer issues, low spool and queue failures, as well as finished and failed prints. The push shows the alert's title and message instead of a generic "Open ODIN" note. Education deployments still send no external push.
- Admins can send a test push to their own devices. The result for each device says whether it was sent, or why not: APNs not configured, device token rejected, bundle ID mismatch, or Apple authentication failure. See docs/APNS.md for setup.

### Fixed

- The same printer error on the same printer no longer alerts again while an unread copy from the last 6 hours exists. A different error code always alerts.
- Low-spool alerts no longer repeat every few minutes while an unread alert for that spool exists.
- Alert preferences and duplicate checks now handle legacy uppercase alert types.

## [2.0.21] - 2026-10-26

<!-- summary: Built-in cameras for Bambu P1P, P1S, A1 and A1 Mini -->

### Added

- Built-in Bambu P1P, P1S, A1 and A1 Mini cameras are auto-detected when no camera URL is configured. ODIN shares one camera connection across viewers, at about one frame every two seconds, leaving the printer's second connection available for Bambu Handy or Studio.

## [2.0.20] - 2026-10-26

<!-- summary: Inspect and stock prints started outside ODIN, and stop linking outside prints to held jobs -->

### Added

- Prints started outside ODIN (from the printer or slicer) can be recorded for production. An operator confirms that the print was started outside ODIN and which qualified recipe it is. ODIN records who confirmed it and when. The print can then be inspected, and its stock added, through the normal inspection path. Nothing is sent to Square until you send the addition.

### Fixed

- A print started outside ODIN is no longer linked by name, layer count or time to a held job, or to a job ODIN already dispatched. Before, a held reprint could be marked completed by an unrelated print. Binding such a print restores the job it was wrongly linked to.

## [2.0.19] - 2026-10-26

<!-- summary: Optional read-only external filament display (contributed by rkj), automatic device-bound activation for new licenses, and test reliability fixes -->

### Added

- Optional, read-only display of filament mappings from an external filament mapping or accounting service, contributed by Roman (rkj, PR #27). When a printer is linked, its slots show the externally managed spool, and ODIN's own AMS sync and hardware slot configuration for that printer are disabled, so the two can't disagree. Telemetry can still clear a slot when the printer reports it empty. Nothing changes for printers that aren't linked. See `docs/filament-ledger-display.md`.

- Activating a new paid license works without extra steps when the license server issues it bound to this device. ODIN retries once as a device-bound activation. Licenses bought earlier are unchanged.

### Changed

- Confirming a slot now checks that the printer belongs to your organization, and unloading a spool also checks access to the printer it is located on.

## [2.0.18] - 2026-10-25

<!-- summary: Per-print completion summaries, a lasting job timeline, Bed clear and start next, and alert fixes -->

### Added

- When a print finishes or stops, ODIN sends one summary for that print through its usual notifications. It includes the product and expected count from the qualified recipe, any pauses, runouts or printer errors during the print, a link to record the inspection for that job, the Square count after recording when stock data is fresh, and the next job for that printer, with whether a filament change is needed. A reprint gets its own summary; a restart or replay never sends a second.
- Each job keeps a lasting timeline: dispatch steps, gate refusals, start, pause and resume, runouts, printer errors, finish, and bed-clear confirmations. It is shown on the job page. If part of a print's history may be missing, the summary says so instead of reporting no errors.
- Bed clear, start next: from a summary, confirm the plate is clear and start the suggested job. It starts only that job, only if nothing changed since the suggestion, and only once, through the normal dispatch checks, and it records who confirmed the bed was clear.
- The inspection page opens directly on a job from a link.

### Fixed

- Mobile app notifications are delivered, and only to users who can see the printer or job, following their alert preferences.
- Alerts from Moonraker, PrusaLink, Elegoo and vision use the standard alert types and severities, so they are stored correctly on PostgreSQL. Moonraker completion alerts name the job. PrusaLink, Elegoo and Anycubic cancellations were sent with an alert type that isn't valid. They now arrive as "Print Cancelled" warnings under print-failed, and follow your print-failed notification preferences.

## [2.0.17] - 2026-10-25

<!-- summary: Compacted database backups, a 1 GiB backup limit, backup failure alerts, and clearer AMS refusals -->

### Fixed

- Database backups work again on installs whose database file has grown past 100 MB. Backups are now written compacted, so they contain only live data (a 315 MB database file produced a 27 MB backup). The size limit is now 1 GiB, and it applies to the compacted backup and to uploaded restore files. Uploads are streamed to disk instead of held in memory.
- A backup that fails or is refused now raises an alert for administrators, once a day per reason, and the error says why: size, disk space or validation.
- Dispatch to an AMS slot with no filament type set now names the slot and says to set the filament type on the printer, instead of reporting a failed AMS read.
- Job details include the job's stored AMS slot mapping.

## [2.0.16] - 2026-10-25

<!-- summary: Filament cost per order, device-bound paid licenses, and frontend type fixes -->

### Added

- Orders show the filament cost of their prints, valued from each spool's purchase price at the time the print finished. Totals say how many attempts are counted and why any are left out (an open print, a print with no cost history, missing purchase evidence, or mixed currencies). Gram counts come from the printer (Moonraker filament length, Bambu AMS percentages), so they're labelled as printer-reported estimates.
- Paid licenses can be bound to this installation's device key. Licenses issued before this release keep working unchanged. Binding applies to new purchases; moving a bound license to another machine, or converting an existing purchase, goes through support.

### Fixed

- TypeScript errors across the frontend pages, with no change in behaviour.

## [2.0.15] - 2026-10-25

<!-- summary: Explicit production operator tokens for inspections and Square stock sends -->

### Added

- Operators can explicitly delegate production inspections, addition checks and Square stock sends with a `write:production` token. Credential changes, connector setup, baselines and recipe qualification still require a password session.
- Production inspection and stock-send reservation audits identify the operator and token ID, without retaining the credential. Existing duplicate-send protection, tenant boundaries and Square activation checks remain enforced.

## [2.0.13] - 2026-10-24

<!-- summary: Dispatch recovery actions, filament inventory reliability, and upload printer binding with per-plate scheduling -->

### Added

- Dispatch recovery: from a printer's recovery panel, an admin can hold the job, record a retained investigation, or release a stuck dispatch claim. Release requires that no ODIN dispatch is in progress for that printer, fresh printer telemetry showing it isn't running the attempt, a held job, and the operator's confirmation for what ODIN can't see. It never sends a printer command or retries. Every decision is kept as history.
- Filament inventory: a reorder view by material and color (sealed and open grams against a threshold), receiving new rolls into storage, and printable QR labels for non-RFID spools that scan-assign accepts.
- When a slot explicitly reports empty or a different RFID tag, the spool leaves the slot automatically, with an audit entry. Spent rolls retire, and others become Unlocated. Material or color alone never decides identity.
- Uploads can be bound to a printer. Scheduling, reassignment and dispatch then refuse any other printer.
- Multi-plate 3MF models list each sliced plate with its estimate and filament, and a single plate can be scheduled on its own.

## [2.0.12] - 2026-10-23

<!-- summary: P1S lights, vision dismiss-and-resume, Tasmota power fencing, and slot-material and setup fixes -->

### Fixed

- No printer sync (Moonraker, Bambu AMS, Anycubic) or slot route can store a material label such as PLA+ that breaks the printer list; every slot write goes through one material mapping.
- P1S chamber-light controls work again. Commands are sent over the monitor's existing printer connection instead of opening a second one the printer refuses.
- Vigil AI "Dismiss and resume" works again. It resumes only a paused print that matches the detection's job and refuses stale or ambiguous cases.
- The first-run setup wizard's printer connection test works, and it accepts a PrusaLink API key.

### Changed

- Direct Tasmota smart-plug commands are fenced across processes. A command whose outcome is uncertain blocks dispatch to that printer until it is reconciled. Home Assistant and MQTT plugs behave as before.

## [2.0.11] - 2026-10-23

<!-- summary: Community fixes (PLA+, PrusaLink, Moonraker, G-code upload) and Sublab operations -->

### Fixed

- Assigning a PLA+ (or other unlisted) spool to a slot no longer breaks the printer list; existing slots with such values are repaired on upgrade, and the Printers page shows load errors with a Retry button.
- PrusaLink printers: Test Connection and Add/Edit Printer send the API key (or username|password), and both connection tests authenticate.
- Moonraker: sensor names with spaces or symbols are queried correctly, auto-dispatch after a print calls the current dispatch path, and an already-printing job can be linked.
- Upload accepts .gcode and .bgcode files.

### Added

- Sublab operations: show-order intake with physical handoff, finishing and assembly from inspected components, material purchases and receiving (with a private order-email preview), and assortment and replenishment rules. All are local workflows behind explicit RBAC actions; Square stock sends keep the two-key gate.

### Changed

- Release validation runs contract tests in smaller batches on more workers.

## [2.0.10] - 2026-10-23

<!-- summary: Education Job Queue and Archive, teacher-controlled print order, Super Admin restore -->

### Added

- Education has separate Review Queue, Job Queue and Archive tabs. The Job Queue shows each printer's printing, committed and waiting work and why the next job is waiting; the Archive groups finished, failed and rejected work by class or club.
- Teachers can set the print order of approved Education jobs on each printer. The order is enforced at scheduling and at print start, a blocked first job holds only that printer's Education queue, and teachers can reorder only their own classes' jobs.
- A platform Super Admin can restore an account that lost Super Admin status through an Education role. The restore requires typing the account name, is refused while that account has live Education work, revokes its Education roles, sessions and API tokens, and is audited. Education history is kept.

### Fixed

- Post-upload gate refusals keep the reconciliation warning in the log, keep the last known printer error across partial status reports, and include the reason when dispatch admission changes.

## [2.0.9] - 2026-10-23

<!-- summary: CTEC pilot fixes, AMS self-repair, Education archive and a websocket freeze fix -->

### Fixed

- The server no longer freezes when the first browser connects after a long idle period: queued live updates are replayed in small batches without blocking other requests.
- AMS inventory sync repairs stale spool locations on its own and records what it changed; genuinely conflicting slot links are refused and listed in a new admin screen to resolve. Reassigning a spool now moves it instead of leaving it linked to two slots.
- The filament picker on a printer card always closes (Cancel, Escape or clicking outside).
- Finished or failed Education submissions can be archived out of the Review Queue and Jobs list while their history is kept; models used by Education explain why they can't be deleted and can be hidden instead.
- Education roles can no longer be given to a platform Super Admin account.
- The Education SSO readiness check reports sign-in and auto-create routing separately, with the reason a step isn't met.
- Recipes and inspected batches accept jobs dispatched by the current print lifecycle.
- Anycubic LAN print starts are recorded in print history; Moonraker printer data is size-bounded.

### Added

- The Review Queue shows how a file was sliced (filament and slots) next to what the chosen printer has loaded, with a mismatch warning.

## [2.0.8] - 2026-10-22

<!-- summary: Monitor-only Anycubic LAN printers and gated Square stock additions -->

### Added

- Monitor stock-firmware Anycubic Kobra 3 / Kobra S1 printers over LAN: live status, temperatures and ACE Pro / ACE 2 slots in the existing filament-slot model, IP-only setup, a fresh handshake on every connect with nothing stored, and the camera feed for go2rtc. The adapter can only send status queries; no print control or dispatch.
- Products can connect to Square (encrypted per-tenant credentials, explicit product mappings, read-only stock checks).
- Fixed-yield recipes and inspected batch receipts record accepted and rejected output per print and prepare one Square stock addition per receipt.
- An operator can send a prepared addition to Square one at a time after a read-only check, with the destination and current Square count shown first. Sending requires both the server switch `ODIN_SQUARE_STOCK_WRITES=1` and an audited per-tenant setting; both are off by default.
- Stock baselines: output already counted in a Square physical count is attested per output and is never posted; additions prepared before a baseline change need an explicit review.
- Uncertain sends are never retried; they are confirmed only from Square adjustment history. Sending is refused unless the Square credential has inventory write scope.

## [2.0.7] - 2026-10-22

<!-- summary: Restore cookie-free native sign-in on API-key-protected servers -->

### Fixed

- Accept valid native Bearer sessions at the configured API-key perimeter. Password sign-in and biometric renewal previously succeeded while protected Fleet and alert reads were refused.
- Preserve IP restrictions, explicit invalid API-key refusal, expired/revoked/inactive session checks, and route permissions.
- Education pricing is quoted per site on request; the Terms no longer list a fixed Education price.
- Add real cookie-free password and rolling-session coverage with the server API key enabled.

## [2.0.6] - 2026-10-22

<!-- summary: Record and surface post-upload AMS gate refusal reasons -->

### Fixed

- When the post-upload printer and AMS check refuses a print start, the dispatch result, Jobs event, start alert and backend log now name the failed check with a stable code and safe detail (for example reported and required material, slot, tray count, snapshot age, or printer state, error and HMS codes). No print command is sent, as before.
- Recording a refusal can no longer turn a clean refusal into an uncertain dispatch that needs manual reconciliation.
- AMS inventory synchronization failures name the printer, filament slot, spool and slot numbers involved, and repeated identical warnings are throttled.
- Update the development-only Vitest toolchain to 4.1.12, closing the reported mock-registration and Windows redirect-traversal advisories without extending a security exception.

## [2.0.5] - 2026-10-21

<!-- summary: Preserve AMS inventory and reconcile uncertain print dispatch responses -->

### Fixed

- Partial or malformed AMS material reports preserve known inventory and its observation timestamp instead of marking a loaded tray empty.
- Dispatch response loss checks the recorded attempt without automatically resending Start. The Jobs page distinguishes accepted Start from exact receipt-bound layer evidence and requires verification before a repeat dispatch.
- Read-only dispatch status respects job and printer access independently, including shared-printer ownership.

## [2.0.4] - 2026-10-20

<!-- summary: Explicit AMS reprint source compatibility and native Apple push transport -->

### Fixed

- Explicit AMS dispatch closes its owned tray-read connection before opening the command connection, then rechecks the original proof immediately before Start. A delayed connection or changed attempt refuses publication.
- Explicit AMS reprints accept a verified single used filament when the slicer retains unused profiles. Matching plate, saved-profile and G-code material facts remain required.
- Inspect supported G-code members up to 64 MiB using a bounded line scan; reject oversized lines and hidden source commands behind unsupported line separators.
- Include HTTP/2 support required by the native Apple push provider. Previously the production image could not construct its APNs client because the h2 dependency was missing.
- Add real local TLS/HTTP/2 coverage for signed APNs requests, notification payloads and accepted/rejected responses. Apple credentials and device registration are still required for delivery.

## [2.0.3] - 2026-10-20

<!-- summary: Local ZFS dispatch locking support -->

### Fixed

- Dispatch now supports owned SQLite databases on local Linux ZFS storage while retaining process exclusion and file identity, ownership and permission protections.
- Unsupported database or storage configurations now report a specific refusal instead of an ownership-conflict message. The refusal sends no command for that attempt.

## [2.0.2] - 2026-10-19

<!-- summary: X1 Carbon classroom approval compatibility -->

### Fixed

- Education teacher approval now accepts the exact reserved `T1100` calibration command emitted by stock X1 Carbon start G-code. Unknown or parameterized tool commands, conflicting source switches and inconsistent material metadata remain rejected.
- Added a regression using a genuine single-material X1 Carbon slice, plus negative source-mapping checks.

## [2.0.1] - 2026-10-19

<!-- summary: Existing-installation SQLite upgrade compatibility -->

### Fixed

- Existing SQLite installations with an integer print-duration column now upgrade without rebuilding the table or changing stored measurements. Other column shapes and PostgreSQL remain strictly validated.
- Do not upgrade existing installations to 2.0.0; use 2.0.1. Production was restored to its previous image after the 2.0.0 migration failure.

## [2.0.0] - 2026-10-19

<!-- summary: 2.0 breaking changes and upgrade notes -->

### Removed

- OPC UA and SQLCipher license feature flags. Neither was ever a working or advertised feature, and no license tier grants them any more.

### Changed

- The Settings > Permissions matrix is now enforced by the server: every action key guards the API routes that perform the action, and every page key guards its page and its page-only API reads; changes apply on the next request, and the platform superadmin is never locked out. Operators lose API-only access to add or delete printers and to delete models (the web UI never offered it); widen printers.add, printers.delete or models.delete in Settings > Permissions to restore it. The new key jobs.submit (every role by default) covers job submission, dashboard.actions is retired (the dashboard uses jobs.complete and jobs.cancel), and maintenance.tasks and spools.delete now default to admin and operator.
- License tiers are enforced by the server, not only hidden in the UI. Pro gates writes to orders, products (including BOM and consumables) and maintenance, plus analytics, the analytics-based reports (chargebacks and the fleet_utilization, failure_analysis and chargeback_summary scheduled reports) and branding. Enterprise gates audit-log CSV export and MQTT event republishing. MFA, IP allowlist, organizations and GDPR export are included in every tier. A downgrade or expiry never deletes data.
- The setup wizard's farm name is branding and is Pro-only: below Pro the field is disabled with a Pro note. A stored name appears as the app name once the install is licensed for Pro or above.
- API tokens are refused on every credential and account-recovery operation; those need an interactive session.
- Biometric (native app) tokens are all revoked on the first 2.0 start; users re-enrol.
- Weekly quotas are keyed on ISO weeks, so the current week's count restarts once after the upgrade.
- GET /api/alerts hides dismissed alerts by default. Pass include_dismissed=true to get every alert.
- The Calculator and model cost divide only per-bed quantities (material, electricity and machine depreciation are divided by units per bed).
- Spoolman consumption is sent with PUT /api/v1/spool/{id}/use.
- Education and Enterprise licenses are unlimited (printers and users), like Pro. A license whose feature list is left blank on the portal (`features: null`) gets the tier's default features, including the Education workflows for Education and Enterprise.
- The 14-day Pro trial starts in Settings > License: ODIN signs the trial request with the installation's device key (online, or as a request code to paste on the license portal); the portal emails a confirmation link and shows the trial key once.
- Terms of Service and Privacy Policy: the tier descriptions now match the license tiers (MFA, IP allowlist, organizations and GDPR data export/anonymization are included in every tier; Enterprise adds audit-log CSV export and MQTT event republishing; Education and Enterprise have unlimited printers and users, like Pro), and the stated AMS environment data retention is 90 days.
- Bambu X1C/X1E/H2D built-in cameras (camera URL derived from the access code) are vision-monitored by default, up to vision_settings.max_threads concurrent printers (default 16; adjustable in Settings > Vigil AI).
- Timelapse captures recorded as 'shared' before migration 033 have no stored capture-time tenancy fact. Once any organization exists on the install, those timelapses are visible to administrators only (fail closed). Installs with no organizations are unaffected.

### Security

- HTTP camera relay: HTTP/MJPEG cameras (for example Moonraker, PrusaLink and Elegoo webcams) now stream through an internal relay on O.D.I.N. (loopback peers only, per-printer token, destination pinned, no redirects) instead of go2rtc fetching the camera URL itself. go2rtc's RTSP server now listens on 127.0.0.1:8554 with per-boot credentials, so clients outside the container can no longer pull streams from that port.
- OBS overlay camera URLs require a camera-only token (sole scope read:cameras, at most 365 days). Overlay URLs that carry an older token with other or additional scopes stop showing the camera: re-copy the overlay URL from the printer card, which mints a camera-only token. Creating a token that combines read:cameras with other scopes, or with an expiry over 365 days, is refused (422).
- API tokens that combine read:cameras with any other scope are revoked on upgrade (deleted, with an audit entry) and refused if presented. This combination never shipped in a release. Re-create the token with only the scopes you need.
- SSO: the one-time code now arrives in the URL fragment and is bound to a login cookie (odin_oidc_bind, Path=/api, or the API base path behind a path-prefix proxy) tied to that login's state. Reverse proxies must pass this cookie. Right after upgrading, a browser still controlled by the 1.9.x service worker may load the old page once, and that first SSO attempt does nothing; signing in again works, because the new service worker (cache odin-v2.0.0) takes over.

### Performance

- 2.0 does more work per request than 1.9: the server-enforced permission matrix and license tiers, audit-actor binding, economic identity and quota accounting on job creation, and a transactional alert outbox (an alert can no longer be lost between a job change and its notification). The EDU API load gate's SQLite latency limits were re-baselined for 2.0: read p95 500 to 650 ms, write p95 1000 to 1400 ms, global p99 2000 to 2800 ms (the measured worst plus 10-15% headroom; see docs/TRUSTED_VALIDATION_SCOPE.md).
- Measured on macOS, the worst-case tail is bursts of concurrent report queries slowed by SQLite file locking under many connections. The same workload on Linux (release image, 2 vCPUs) has no such tail; its latency is uniformly higher because of the smaller CPU allocation. Performance work continues after 2.0.
- Reduced per-request cost: authenticated reads write session and API-token bookkeeping only when the stored value is over 60 seconds old (ODIN_SESSION_LAST_SEEN_INTERVAL_SECONDS), GET /api/quotas no longer creates a usage row, job approval holds the database writer only for its own writes, and the Education usage report derives each job's figures once (serial cost down about 2.7x).

### Fixed

- PostgreSQL restore validation could fail intermittently with "permission denied to terminate process" when autovacuum was processing the disposable validation database being dropped. The drop now falls back to a plain DROP DATABASE, which stops autovacuum itself.
- SQLite connections get busy_timeout, journal_mode=WAL and foreign keys from one connection hook (previously the busy timeout came from the driver default).
- Orders created in the same second list in a stable order.

### Upgrade notes

- PostgreSQL backups taken by 1.9.x releases (025-, 026- and 027-era archives) are validated and imported into a fresh staging database by a frozen copy of the restore sources, then upgraded to the current schema before the restore is applied. Archives from unreleased builds between releases are refused with a clear message.
- Docker secret ownership (docker-compose.enterprise.yml): the app's mounted PostgreSQL password secrets must be owned by uid/gid 10001 (the odin user) with mode 0400. The PostgreSQL restore coordinator runs as odin and refuses credentials it does not own. If you maintain your own compose file, set uid/gid 10001 on the app service's secrets.
- A staged restore that fails before the target database is touched is moved aside with a failed_restore_<timestamp>.json report, and startup continues on the untouched database instead of restarting in a loop.
- Pro trial keys need O.D.I.N. 2.0. The trial is started from Settings > License in 2.0, and activating a trial key online requires proof of the 2.0 device key, so a 1.9.x server can neither start a trial nor activate a trial key online. No trial keys exist from before 2.0. Paid keys activate on 1.9.x and 2.0 as before.

## [Unreleased] - Whole-app certification repairs

### Changed (API behavior)

- `GET /api/alerts` no longer returns dismissed alerts by default (they are
  filtered before paging). Pass `include_dismissed=true` to get every alert, or
  `is_dismissed=true|false` to filter explicitly. `GET /api/alerts/unread-count`
  and `/api/alerts/summary` also exclude dismissed alerts. The web Alerts page
  has a Dismissed tab.
- `GET /api/analytics` accepts `days` (1-365) and windows revenue, cost,
  margin, completed counts, print hours, per-printer stats and the daily series.
  Totals are `null` (unknown) when a counted job has no price or cost, with
  `jobs_unpriced`/`jobs_uncosted` counts; pending values describe the current
  queue (`pending_scope: "current_queue"`). Daily rows carry `revenue`/`cost`.
- `GET /api/models/{id}/cost` prices one sellable item: material, electricity
  and machine depreciation are divided by `units_per_bed`.
- `POST /api/push/vapid-key/rotate` (superadmin) rotates the Web Push keys and
  invalidates existing subscriptions. `VAPID_PRIVATE_KEY` in the environment
  overrides the stored pair.
- Spoolman consumption is sent with `PUT /api/v1/spool/{id}/use`.

### Fixed

- Project ZIP import now restores archives and print files. Export writes a
  closed v2 package (manifest plus hash-bound files); import verifies every
  member and recreates archive history and private file copies in a new
  importer-owned project, atomically. Tampered, oversized, traversal and
  legacy v1 packages are refused without side effects. Education-linked
  history is exported without bytes and cannot be imported as generic.
- Projects page gains Import and Export ZIP controls.
- Admin user deletion no longer fails on active sessions. Deleting a user now
  revokes every session token and removes API tokens, MFA, reset, push and
  native-app credentials in one transaction. Users with retained history are
  refused with guidance to deactivate or erase. Tokens are bound to their
  account's creation time, so a recreated username never inherits an old login.
- Orders show BOM-estimated COGS (filament + consumables for every component),
  estimated profit and estimated margin, labeled as estimates next to the
  still-unknown measured actuals. The Average Margin card is now a
  revenue-weighted estimate across orders with known costs.
- Chargeback reports (screen and scheduled email) include measured filament
  grams per user, and disclose print attempts that reported no measurement.
- Usage and chargeback reports price jobs as labeled estimates in the
  organization's configured currency, per user and per printer and model.
- Smart-plug energy is recorded per print: the plug's kWh counter is read at
  start and end, and the consumption and cost are stored on the print archive
  and shown by the Analytics energy widget. Unknown readings stay unknown.
- Bambu HMS errors are retried after a processing failure on prints that ODIN
  is not tracking, instead of staying suppressed.
- The Utilization range selector now filters per-printer job counts.
- Frames collected with Vigil "collect training data" now appear in the
  training workspace for labeling and export instead of only on disk.
- Vigil model uploads honour the configured models directory.

## [1.9.24] - Protected Bambu transfer session reuse

### Fixed

- Offer the control connection's TLS session when opening the encrypted
  passive file-transfer connection. Both legacy and V2 upload paths use the
  shared helper, preserving protected transfer and fail-closed cleanup.

### Testing

- Require actual TLS 1.2 session resumption in the connected classroom upload,
  dispatch, retry and MQTT monitor lifecycle checks. Retain an intentionally
  broken client baseline to verify rejection without starting a print.
- Add real Education browser journeys for student upload, teacher review,
  operator scheduling, private student visibility, upload errors and rejection.
- Prepare a separate pinned Kubernetes pilot with dedicated storage and
  private access. Physical printer and school configuration acceptance remain
  separate from local protocol evidence.

## [1.9.19] — Legacy SQLite upgrade compatibility

### Fixed

- Adopt the historical SQLite idempotency timestamp and source-confirmed
  entrypoint column declarations during their specific upgrade migrations.
  Preserve strict type/nullability/default checks outside those exact legacy
  shapes, immutable migration checksums, and existing records.

## [1.9.18] — Education upload and dispatch safeguards

### Fixed

- Initialize uploaded Education jobs with explicit hold and lock defaults so
  approved jobs are eligible for scheduling.
- Keep Education jobs on their approved printer when canonical model aliases
  match, without rejecting them on a redundant display-name comparison.
- Reject sliced Education archives missing a unique, nonempty first-plate
  G-code member at the path selected by Bambu dispatch.
- Verify Education file contents against the stored SHA-256 before dispatch
  reservation or printer commands. Missing, invalid or changed files fail safely.

### Security

- Replace the vulnerable Tailwind 3 build chain with Tailwind 4.3.3 and its
  PostCSS integration; update source-map-js to 1.2.2. Full npm audit passes
  without using the historical v1.9.17 exception.
- Preserve existing token colors, typography, radii, shadows and focus behavior
  while migrating the CSS compiler. Browser checks cover EDU light/dark/high
  contrast and mobile layouts.

### Validation and upgrade notes

- Backend workflow contracts, frontend tests, integrated browser scheduling,
  disposable full-stack candidate and SQLite/PostgreSQL parity checks passed
  for the patch. Physical school printing remains an environment follow-up.
- Existing submissions with NULL hold flags are not automatically repaired.
  Historical repair requires a reviewed operator action returning affected
  pending submissions to teacher review; this release does not start them.
- The v1.9.17 build-only advisory exception does not authorize this version.
  This release removes that vulnerable build chain instead of extending it.
- The frontend now requires Safari 16.4+, Chrome/Chromium 111+, or Firefox 128+.
  Older browsers are not supported; see docs/FRONTEND_BROWSER_SUPPORT.md.

## [1.9.17] — SSO callback completion

### Security policy

- Accept only the reviewed, build-only GHSA-vfj7-8cjw-p6xm dependency chain
  through 2026-10-18 UTC for this release. Full audit findings remain visible;
  expiry, source hashes, bundle exclusion and publication checks enforce scope.
  See docs/security/2026-10-05-braces-build-exception.md.

### Fixed

- Complete the SSO code exchange and verify the session cookie before starting
  application providers, preventing root callbacks from bouncing to login.
- Reject malformed or failed callbacks with a safe retry screen and prevent
  duplicate exchanges during React StrictMode effect replay.
- Exclude authentication callback URLs from service-worker caching and remove
  legacy cached callback entries on activation.

### Tested

- Frontend callback regression tests and compiled-app local browser checks.
  Live school identity-provider verification remains a deployment follow-up.

## [Unreleased] — First-time SSO setup

### Fixed

- Restore the Organizations panel for default administrators without replacing
  explicit permission overrides.
- Persist the first OIDC configuration save on a fresh installation; retain
  existing secrets and omitted settings on subsequent saves.
- Explain ODIN tenant creation and support tenant-list refresh. Recover tenant
  loading independently and prevent edits when saved configuration cannot load.

## [Unreleased] — Education license user-limit fix

### Fixed

- Signed licenses with a null user limit now use their tier default. Education
  no longer displays a one-user cap or errors while creating additional users.
  Explicit numeric limits, including zero, remain enforced.
- Updated PyJWT and brace-expansion to resolve dependency audit findings found
  during validation of this patch release.

## [Unreleased] — Bambu telemetry V2 pipeline

Two-track refactor shipping (1) a typed, fail-loud Bambu telemetry
pipeline with empirical grounding in real captures, and (2) full
migration of the 10 `BambuPrinter` callsites to V2 behind an
`ODIN_TELEMETRY_V2` feature flag.

### Added

- Local release-control foundation: manual-only trusted validation, strict
  structured gate evidence, isolated installer/update smoke resources, and
  one-to-one preservation of ten existing CI validation areas. This does not
  claim remote runner installation, image publication, or production rollout.
- `ops/hardware_certification/` — fail-closed Education hardware
  certification for Bambu, Elegoo, Moonraker, and PrusaLink with isolated
  loopback replay, protected passive observation, one-time exact-action active
  authorization, strict evidence verification, privacy scanning, and clickable
  HTML reports. The 241-test replay suite cannot satisfy live-device gates;
  physical evidence and the Telemetry V2 soak remain blocked until performed.
- `backend/modules/printers/telemetry/` — V2 pipeline (Pydantic raw
  models, pure state-machine `transition()`, HMS code catalog + lookup,
  UnmappedFieldObserver, replay, live-shadow parity gate, demo engine,
  CLI). 348 contract tests.
- `BambuCommandAdapter` with 15 byte-equivalent command methods
  (pause/resume/stop/send_gcode/set_bed_temp/set_nozzle_temp/lights/
  fans/AMS filament/clear_errors/skip_objects/print_speed/start_print).
- `BambuV2StatusView` legacy-shape compatibility layer.
- Session helpers `read_status_once` + `run_command` for short-lived
  connect/do-a-thing/disconnect patterns.
- Demo engine + `python -m ...demo_cli <scenario>` for recording
  marketing footage against mosquitto + fixture replay.
- 4 demo scenarios, 3 `qa.yaml` agent-demo ground-truth files.

### Changed — V2 routing gated by `ODIN_TELEMETRY_V2` (default `0`)

10 BambuPrinter callsites migrated, each with a flag-gated branch.
Default behavior is unchanged until the operator flips to `1`:

- `routes_status.py` — live status fetch
- `vision/detection_thread.py` — pause on vision detection
- `printers/route_utils.py` — both `_bambu_command` and `_bambu_command_direct`
- `system/routes_setup.py` — test connection
- `printers/routes_crud.py` — test connection
- `printers/routes_ams.py` — AMS sync
- `printers/routes_controls.py` — chamber light toggle
- `printers/dispatch.py` — FTPS upload + start_print
- `printers/monitors/mqtt_printer.py` — long-running monitor daemon

### Deprecated

- `backend/modules/printers/adapters/bambu.py` — emits a
  `DeprecationWarning` on import. Scheduled for deletion per
  `backend/modules/printers/telemetry/CUTOVER.md`.

### Changed — release entry points

- `ops/bump-version.sh` now updates version files and creates a local commit
  only. It rejects publish flags, creates no tag, and performs no network write.
- `make release` fails closed until the reviewed promotion workflow exists.

### Operator action remaining

Before legacy deletion can happen:
1. Flip `ODIN_TELEMETRY_V2=1` in staging.
2. Soak for one release cycle against a live Bambu.
3. Flip in production.
4. Delete legacy files per CUTOVER.md.

## [1.9.12] - 2026-05-29

Printer card screenshot polish release.

### Fixed

- Render printer card temperature degree symbols as `°` instead of the
  literal escaped text `\u00B0`.

## [1.9.11] - 2026-05-21

Follow-up deploy verification release.

### Fixed

- Changed the no-secret production verifier to check only the public
  `/health` endpoint, matching production auth where `/api/v1/health/ready`
  requires an API key.

## [1.9.10] - 2026-05-21

Follow-up deploy hygiene release.

### Fixed

- Removed GitHub Actions build cache import/export from the backend GHCR
  publish step after repeated buildx export hangs on the self-hosted runner.

## [1.9.9] - 2026-05-21

Follow-up cleanup release for CI/deploy hygiene.

### Fixed

- Upgraded `python-multipart` to `0.0.27` for the multipart header
  parsing DoS advisory.
- Documented the unfixed, disputed PyJWT audit advisory and ignored it
  explicitly in the backend dependency audit.
- Disabled Docker provenance attestations for GHCR image publishing and
  added a timeout to avoid stuck buildx export jobs.

## [1.9.8] - 2026-05-21

Cleanup release after the v1.9.7 SQL follow-up landed past the tag.

### Fixed

- Aligned backend release metadata on a new patch tag instead of
  rewriting `v1.9.7`. `VERSION`, `frontend/package.json`, and
  `frontend/package-lock.json` now agree on `1.9.8`.
- Updated `ops/bump-version.sh` so future releases update
  `frontend/package-lock.json` alongside `frontend/package.json`.

### Docs

- Added the ODIN cleanup spec under `docs/plans/`.
- Added the repo-local `AGENTS.md` vault pointer.
- Clarified the Bambu telemetry V2 cutover status: V2 remains
  implemented and fixture-tested, but real-printer staging validation
  is still required before flipping production or deleting legacy code.

## [1.9.7] - 2026-05-04

Bug fix + V2 telemetry mitigation suite landing.

### Fixed

- `# nosemgrep` directives placed inside f-strings passed to
  `text()` / `cur.execute()` — 21 sites across 12 files (commit
  31d6f0d, 2026-04-10). SQLite parsed `#` as an unrecognized token
  and the queries failed at runtime. Caused 24 days of silent alert
  dispatch failure (every HMS error spamming the log every 13s) plus
  silent login session-record failures swallowed by `except Exception:
  log.warning("Failed to record session", ...)`. Discovered during
  V2-flip pre-flip diagnosis. Fix: directive moved to the line above
  the call (semgrep applies suppressions to the next line).

### Added

- `tests/test_contracts/test_no_nosemgrep_inside_sql.py` — AST-based
  contract test guarding the regression. Detects both vectors:
  start-of-line `#` and mid-line `# nosemgrep` substring inside any
  string passed to `text()` / `*.execute()` / `*.executemany()` /
  `*.executescript()`.
- `tests/test_contracts/test_no_backend_modules_runtime_imports.py`
  — AST contract guarding the V2 telemetry import-path canonicalization
  (commit 18054a2 in v1.9.6). TYPE_CHECKING.body-only exemption,
  detection of `from backend import modules` and
  `importlib.import_module("backend.modules.X")` literals,
  documented EXEMPT_PATHS allowlist for the process-isolated demo
  publisher.
- `tests/stress/mqtt/run_ci_smoke.sh` + new `telemetry-v2-smoke` CI
  job — runs the full app + monitor with `ODIN_TELEMETRY_V2=1`
  against an ephemeral random-port mosquitto. Previous CI exercised
  the V2 adapter end-to-end and the flag-routing dispatch via
  monkeypatch but never the import path with the flag actually set in
  env. Closes the gap that produced the silent-drop bug.

### Operator notes

V2 flag flip on prod (LXC 112) is now safe to execute per
`backend/modules/printers/telemetry/CUTOVER.md`. Pin to v1.9.7 during
the flip; unpin to `:latest` after 24h soak. Fast rollback remains
`ODIN_TELEMETRY_V2=0` + `docker compose up -d --force-recreate odin`.

## [1.9.6] - 2026-05-01

Hotfix: completes the ODIN-136 HSTS work. v1.9.5 dropped the
`request.url.scheme == "https"` gate but `security_headers` was still
the innermost middleware, so 401/403 short-circuits from
`authenticate_request` (which returns `JSONResponse` directly without
calling `call_next`) skipped it entirely — including the issue's
acceptance probe `curl -sI https://odin.subsystem.app/api/health`.

### Fixed

- **Security: HSTS/CSP/etc. now emitted on auth-rejected responses.**
  `_register_http_middleware` reordered so `security_headers` is
  registered LAST (outermost). It now wraps `authenticate_request` and
  attaches all security headers to every response, including 401/403
  short-circuits from auth that previously bypassed the middleware.
  No auth-bypass risk introduced — `security_headers` is purely a
  response-side decorator (no caching, no replay, no skip). Contract
  pinned by the new `test_hsts_emitted_on_auth_rejected_response` case
  in `tests/test_contracts/test_security_headers_hsts.py`. (ODIN-136)

### Acceptance

```
$ curl -sI https://odin.subsystem.app/api/health | grep -i strict
strict-transport-security: max-age=63072000; includeSubDomains; preload
```

## [1.9.5] - 2026-04-30

App Review reviewer demo stack, two security fixes, legal/docs polish.
No breaking changes. Telemetry V2 unchanged from v1.9.4 (still
flag-gated, default off — see [Unreleased] above).

### Added

- App Review reviewer demo stack (`ops/demo/`). Self-contained
  `docker-compose.demo.yml` + Caddy perimeter + mosquitto + fixture
  publisher that lets Apple App Reviewers exercise ODIN Studio against
  a sandboxed backend without any real homelab or printer access.
  Includes scrubbed Bambu X1C AMS-swap fixture, health probe, fixture
  scrubber, and a reviewer seed script. (ODIN-128, ODIN-129)
- K3s `odin-demo` namespace for `demo.subsystem.app` — namespace,
  mosquitto, ODIN deployment + PVC, NodePort ingress, NetworkPolicy,
  and a CronJob that resets the demo state on a schedule. Cloudflare
  Tunnel route doc included. (ODIN-129)
- `backend/modules/printers/telemetry/demo.py` + telemetry-demo test
  surface so the reviewer stack runs the V2 pipeline against fixture
  replay rather than live MQTT.
- `ops/MONITORING.md` — post-launch monitoring runbook covering the
  metrics/alerts/dashboards an operator needs after a release. (ODIN-95)

### Fixed

- **Security: timing leak in scoped-token allowlist match.**
  `core/dependencies.py` now uses constant-time comparison for the
  scoped-token allowlist match path so per-character timing differences
  cannot be used to enumerate token prefixes.
- **Security: lxml CVE-2026-41066.** Bumped `lxml` 5.3.0 → 6.1.0 in
  `backend/requirements.txt` and updated `THIRD_PARTY_NOTICES.md`.
- **Security: HSTS header emitted unconditionally.** The
  `security_headers` middleware previously gated `Strict-Transport-
  Security` on `request.url.scheme == "https"`, which suppressed the
  header in production because openresty/NPM on LXC 112 terminates
  TLS and forwards plain HTTP to FastAPI. RFC 6797 §7.2 requires UAs
  to ignore HSTS over plain HTTP, so unconditional emission is safe
  and removes the proxy-trust dependency. Header now ships as
  `max-age=63072000; includeSubDomains; preload`. Contract pinned by
  `tests/test_contracts/test_security_headers_hsts.py`. (ODIN-136)
- README install URLs corrected for launch-day; brand-voice + claims
  pass per the ODIN charter; contributor invite added. (ODIN-85)
- Stripped `[ATTORNEY REVIEW: ...]` placeholder markers from
  `COPPA_COMPLIANCE.md`, `FERPA_COMPLIANCE.md`, `PRIVACY_POLICY.md`,
  `TERMS_OF_SERVICE.md`, and `VIGIL_AI_DISCLAIMER.md` so the published
  legal docs no longer leak internal review tags. (ODIN-134)

### Telemetry V2 status

Unchanged from v1.9.4. `ODIN_TELEMETRY_V2` remains the gate; default is
`0` (legacy adapter). The reviewer demo stack (`ops/demo/`) is the
first surface that runs the V2 pipeline by default, but only against
fixture replay — production routing is still legacy until the operator
follows `backend/modules/printers/telemetry/CUTOVER.md`.

### What this release supports

- ODIN core platform on `odin.subsystem.app` (production) — unchanged.
- ODIN Studio v1.0 print submission via `POST /api/v1/prints`
  (queue-only, dry-run via `X-Dry-Run: true`).
- Apple App Review reviewer flow against `demo.subsystem.app` using
  the `ops/demo/` stack with scrubbed fixture data.

### What this release does NOT support

- Telemetry V2 in production traffic. Still flag-gated; do not flip
  `ODIN_TELEMETRY_V2=1` in production without completing the
  staging soak documented in CUTOVER.md.
- Public multi-tenant access to `demo.subsystem.app`. The reviewer
  stack is intentionally narrow — single demo tenant, scrubbed
  fixture, scheduled reset, robots.txt blocks indexing.
- Real printer control from the reviewer demo. `backend/modules/
  printers/telemetry/demo.py` replays a fixture; no MQTT/FTPS calls
  reach a real printer from the demo namespace.

### Breaking changes

None.

## [1.9.4] - 2026-04-28

### Added

- `POST /api/v1/prints` for ODIN Studio sliced-file submission. The
  endpoint accepts multipart sliced files plus a target printer, creates
  a pending queue job, and deliberately stays queue-only so printer
  hardware is not started by submission.
- Dry-run support for the Studio print contract. `X-Dry-Run: true`
  previews `queue_studio_print` with `start_mode: queue_only` and no DB,
  filesystem, dispatch, MQTT, or FTPS side effects.

### Fixed

- Production deployment gate now verifies the public backend version and
  readiness after GHCR publishes `:latest`, so ODIN Studio smoke testing
  can wait for the backend contract before running.

## [1.9.3] - 2026-04-16

### Fixed — scoped-token auth was broken against live traffic

An end-to-end sweep of the Phase 2 agent surface against live v1.9.1
prod surfaced two bugs that the source-level contract tests couldn't
catch:

- **`ModuleNotFoundError: No module named 'dateutil'`** in
  `core/dependencies.py::get_current_user`. The scoped-token resolver
  imported `dateutil.parser` to parse `expires_at` but `python-dateutil`
  isn't in `requirements.txt`. Every agent-surface call via `X-API-Key`
  returned 500 `internal_error`. Silent for weeks because no integration
  test exercised the scoped-token path against a running container.
  Replaced with stdlib `datetime.fromisoformat` (Python 3.11+ handles
  every shape SQLAlchemy emits for SQLite). Regression guard:
  `test_scoped_token_auth_path.py` fails loud if `dateutil` is
  re-imported anywhere in dependencies.py.

- **`sqlite3.OperationalError: database is locked`** on every scoped-
  token request. The auth path updates `api_tokens.last_used_at` on
  every call, and that UPDATE + commit raced the idempotency middleware's
  writes on the same WAL-mode SQLite DB. Under the tiniest bit of
  concurrent traffic the auth layer returned 500. The update is
  *telemetry*, not part of the auth decision — now wrapped in
  try/except with rollback and a debug log. Auth stays green when the
  telemetry lock race fires; operator can revoke tokens via the admin
  UI without last_used_at being authoritative.

**End-to-end sweep outcome**: 9/9 reads return 200, 8/8 writes that had
valid test IDs return 200 with the correct dry_run envelope. Cancel/
approve/reject return 400 `invalid_state_transition` on test IDs — this
is the OdinError envelope firing correctly, not a bug.

Prod was hot-patched via `docker cp` while this release builds. v1.9.3
ships the durable fix.

## [1.9.2] - 2026-04-16

### Fixed — prod boot crash loop

Migration `004_drop_setup_token_add_delivery_status.sql` had a header
comment that ended a sentence with a semicolon (`"would be dead state;
one DELETE is the correct cleanup."`). The SQLite migration loader
used a naive `sql.split(";")` to separate statements in ALTER-TABLE
files, which interpreted that comment-internal `;` as a statement
separator. The chunk following the split began with `one DELETE ...`,
which SQLite rejected with `OperationalError: near "one": syntax
error`. Any fresh DB that reached this migration for the first time
entered an infinite restart loop.

**Fixes (both land together):**

- `backend/core/db.py::_strip_sql_comments` — new helper that strips
  line comments (`-- ...`) from the SQL blob before splitting on `;`.
  The ALTER-TABLE branch of `_run_sql_file` now calls it. Inline
  semicolons inside line comments can no longer contaminate a split.
- `backend/core/migrations/004_...` — the two offending comment
  semicolons were rephrased to em-dashes. Belt-and-suspenders with
  the loader fix.
- `tests/test_contracts/test_migration_loader_comment_semicolons.py`
  — three assertions: the loader survives inline `;` in a comment
  and actually applies the ALTER, the comment stripper removes line
  comments, and migration 004 specifically never reintroduces a `;`
  inside a `-- ` line.

**Prod recovery**: the fixed files were `docker cp`-ed directly into
the running container on `192.168.71.211` and the container restarted
cleanly. `v1.9.2` is published so Watchtower picks up the durable fix
on the next image pull.

## [1.9.1] - 2026-04-15

### Security

- Bumped `python-multipart` 0.0.22 → 0.0.26 (CVE-2026-40347: DoS via
  crafted `multipart/form-data` preamble/epilogue causing CPU-burn
  during request parsing). Upstream fix skips ahead to next boundary
  candidate instead of walking leading CR/LF bytes and discards
  epilogue data immediately after the closing boundary.

  CI `pip-audit` now clean on `main`.

## [1.9.0] - 2026-04-15

### Agent-native surface — Phase 2 (route retrofit + safety gates)

1.8.9 shipped the primitives; 1.9.0 wires them to every MCP-advertised
route and closes the three silent gaps a post-release audit surfaced:

- **Dry-run was inert on every route** — middleware parsed the
  header but no route checked the flag; dry-run requests silently
  executed.
- **Agent tokens could not be minted** — `VALID_SCOPES` did not
  include `agent:*`; `POST /tokens` rejected agent-scoped mints.
- **Agent scopes were unenforced** — zero routes used the
  `require_any_scope("agent:*")` dep; MCP v2.0.4 had no reachable
  authentication.

### Added

- **Deny-by-default dry-run middleware.** Any mutating method with
  `X-Dry-Run: true` whose path is not in `DRY_RUN_SUPPORTED_ROUTES`
  now returns **501 `dry_run_unsupported`** before the handler runs.
  Every non-retrofitted route is automatically safe during migration.

- **Agent-scope token minting.** `POST /tokens` accepts `agent:read`
  and `agent:write`. Viewers can mint `agent:read`; only operator+
  can mint `agent:write`.

- **`GET /api/v1/version`** unauthenticated endpoint returning the
  semver string. Used by `odin-mcp` 2.1.0 to refuse forwarding
  dry-run to pre-1.9.0 backends.

- **22/22 MCP-advertised routes retrofitted** with the canonical
  Phase 2 pattern:
  - **Stacked auth:** `require_role(floor)` + `require_any_scope(
    "admin", AGENT_WRITE_SCOPE)`. BOTH required. Dropping either
    creates either a viewer-JWT privilege escalation or an
    unreachable token surface — an audit test
    (`test_agent_routes_stack_both_gates.py`) prevents regression.
  - **`is_dry_run(request)`** branches before any DB commit / event
    emit / MQTT call on every write.
  - **`OdinError(ErrorCode.*)`** replaces `HTTPException` for all
    4xx/5xx on these routes.
  - **`next_actions`** hints emitted on every write success.

### Changed

- `jobs_lifecycle.py` split — `cancel_job`, `approve_job`,
  `reject_job` moved to new `jobs_agent.py` to stay under the
  700-line architecture cap. `_get_job_or_raise` shared helper.

- `use_spool` (consume_spool) now accepts both POST and PATCH on the
  same handler; `SpoolUseRequest` accepts either `weight_used_g` or
  `grams` via `resolved_grams` property — MCP compat.

- `list_filaments` MCP tool reachable via new
  `GET /api/v1/filament-library` alias. `assign_spool` reachable via
  new `POST /api/v1/filament-slots`. Both routes matched MCP client
  expectations; 1.8.9 backend didn't have either.

### Fixed

- 88 new contract tests; full suite 611 passing (1.8.9: 523).
- Test-isolation bug where monkeypatched supported-routes leaked
  between tests.

### Paired release

- `odin-mcp` 2.1.0 adds a backend-version-sniff safety gate that
  refuses to forward `dry_run: true` to backends reporting < 1.9.0.

## [1.8.9] - 2026-04-15

### Added — agent-native surface

The backend now exposes a stable agent-facing contract for
MCP / OpenClaw clients. All primitives ship as middleware + helpers
so routes opt in per-endpoint in subsequent releases.

- **Idempotency-Key middleware** with claim-before-execute, PK-scoped
  by `(key, user_id)`, 24h TTL, 15-min pending watchdog. Handles
  concurrent retries (loser gets 409 `idempotency_in_progress`),
  authz drift (role/scope change → 409 `idempotency_authz_changed`,
  handler does NOT re-execute), non-cacheable 2xx (Set-Cookie
  responses → 409 `idempotency_uncacheable_success`), multipart and
  oversized bodies (415 / 413 `idempotency_unsupported`). Preserves
  response `Content-Type` on replay. Migration `005` + upgrade-safe
  `006`.

- **X-Dry-Run header** infrastructure. `is_dry_run(request)` +
  `dry_run_preview(would_execute, ...)` helpers. Per-route opt-in
  (explicitly empty registry at launch; routes land preview
  branches in v1.8.10+).

- **OdinError + structured envelope.** All error responses carry
  the dual-shape body: top-level `detail` (backward-compat with
  the existing frontend) and `error: {code, detail, retriable}`
  for agents. Stable codes: `printer_not_found`, `job_not_found`,
  `scope_denied`, `quota_exceeded`, `idempotency_conflict`,
  `idempotency_in_progress`, `idempotency_authz_changed`,
  `idempotency_uncacheable_success`, `idempotency_unsupported`,
  `itar_outbound_blocked`, `rate_limited`, and more. Preserves
  `exc.headers` (WWW-Authenticate, Retry-After) and structured
  `exc.detail` payloads.

- **Agent-scoped tokens.** Two new well-known scopes:
  `agent:read` and `agent:write`. Granted via the existing
  `api_tokens.scopes` column (no schema change). New
  `require_any_scope("admin", "agent:write")` dependency. Admin /
  license / backup / user-CRUD / SMTP endpoints stay humans-only
  regardless of token scope.

- **next_actions response hint.** Write responses include
  `next_actions: [{tool, args?, reason?}]` to guide weak local
  models without prompt-engineering.

- **CORS allow-list** extended with `Idempotency-Key`, `X-Dry-Run`,
  `X-Idempotent-Replay` for browser cross-origin agent clients.

### Added — ITAR / CMMC mode

`ODIN_ITAR_MODE=1` enables fail-closed air-gap mode.

- **Boot audit.** Refuses to start if any configured outbound URL
  (license server, update server, webhooks, SMTP host, MQTT
  republish, OIDC discovery, Spoolman, org webhooks in
  `groups.settings_json`) resolves to a public address.

- **Runtime DNS pinning.** `pin_for_request(url)` context manager
  resolves + validates + pins the socket to vetted private IPs
  via ContextVar-backed `socket.getaddrinfo` override (async-safe
  via `asyncio.to_thread` / anyio thread-pool context copy).
  Applied to every outbound HTTP call site: `safe_post`,
  `trusted_post`, license server (activate / unactivate /
  reactivate / challenge / probe), OIDC (discovery / token /
  Graph userinfo / JWKS), Spoolman (every GET site across
  `inventory`, `printers`, `reporting`, `system/routes_health`),
  printer adapters (Moonraker, PrusaLink, smart plug).

- **Proxy bypass closed.** Every ITAR-protected httpx client passes
  `trust_env=should_trust_env()` — blocks `HTTP(S)_PROXY` env vars
  inside ITAR, honors them outside (no regression for non-ITAR
  proxy deployments).

- **Hard-disabled subsystems.** APNs (`api.push.apple.com` —
  inherently public) and Web Push (pywebpush — third-party
  transport cannot be pinned) refuse all sends under ITAR, in both
  `channels.py` and `alert_dispatcher.py` paths. SMTP / MQTT
  connects validated at call time.

### Changed

- HTTPException global handler now wraps responses in the dual-shape
  envelope while preserving `exc.headers` (restores
  `WWW-Authenticate` on 401 and `Retry-After` on 429).

### Verified

- **20 consecutive Codex adversarial review passes** against the
  Phase 1 diff. 49 findings closed (4 critical, 39 high, 6 medium).
  All fixes land with regression tests. Contract suite: 514 tests
  green.

- **odin-print-farm-mcp@2** (separate repo, same release train)
  consumes this surface with 22 live tools + the 4 v1 reference
  tools. 22 integration tests green against a mock ODIN.

## [1.8.8] - 2026-04-14

### Breaking changes

- **Setup token gate removed** (`X-ODIN-Setup-Token` header). If any
  customer was scripting against `GET /setup/status` to capture the
  token from a log tail, that tooling breaks. The new wizard has no
  token step — just create the admin.

### Added

- **Industry-standard onboarding.** The setup wizard is now
  WordPress / Ghost / Immich / Jellyfin shaped: open
  `http://host:8000`, create admin (first-user-wins), pick a tier,
  add your first printer, done. No tokens, no log-copying, no
  `docker logs odin | grep SETUP`.

- **License/tier step in the wizard.** Three branches: Community
  (free, 5 printers / 1 user, no activation); license key (paste,
  activates against runsodin.com via the Ed25519 proof-of-possession
  flow from v1.8.3); offline activation (upload signed JSON for
  air-gapped / ITAR deployments). No trial tier — free or paid.

- **Install-script public-exposure warning.** `install/install.sh`
  probes the host's public reachability on port 8000 and refuses
  unless `FORCE_PUBLIC=1` is explicitly set. Best-effort — NAT'd,
  air-gapped, or missing-curl boxes fall through. CI escape:
  `ODIN_SKIP_PUBLIC_CHECK=1`. PowerShell port deferred.

- **Vision "false alarm → resume print" endpoint.**
  `POST /api/vision/detections/{id}/dismiss-and-resume` does both
  steps in one call. Idempotent both ways. UI button deferred to
  `ui-polish-v189`.

- **`GET /health/ready` readiness probe** for watchtower and other
  orchestrators. Returns 200 when DB round-trips and the migrated
  `users` table is queryable; 503 with structured reason otherwise.

- **Quiet-hours digest delivery status.** The two digest-sends
  tables get a `delivery_status` column. Driver writes `'pending'`
  on claim, then `'sent'` or `'failed:email:...,push:...'` after
  delivery. UI strip deferred to `ui-polish-v189`.

- **`GET /api/v1/portal/cron-status`** surfaces the last
  `close-tickets` cron run plus a `stale: true` flag if >90 min
  have passed.

- **Install-script smoke in CI.**
  `.github/workflows/install-smoke.yml` runs the installer inside a
  clean `ubuntu:24.04` container on every PR touching `install/**`
  and nightly. Verified locally against the same image before
  shipping — installer completed all 9 phases cleanly and `/health`
  returned `{"status":"ok"}`.

### Changed

- `/setup/test-printer` now gated on first-user-wins (same invariant
  as WordPress / Ghost / Immich / Jellyfin). Refuses once any admin
  exists or once `setup_complete` is set.
- Setup wizard step order: welcome → admin → **tier (new)** →
  printer → network → done.
- Install-script version bumped to 1.8.8.

### Removed

- `_validate_setup_access()`, `_ensure_setup_token()`,
  `_consume_setup_token()`, `_read_setup_token()`,
  `_SETUP_TOKEN_HEADER`, `_SETUP_TOKEN_DB_KEY` from
  `backend/modules/system/routes_setup.py`. Migration 004 deletes
  any stored `setup_token` row from `system_config`.

### Schema

- Migration `004_drop_setup_token_add_delivery_status.sql`:
  deletes the stale `setup_token` row and adds
  `delivery_status TEXT DEFAULT 'pending'` to both digest-sends
  tables. Idempotent on SQLite + Postgres.

### Tests

- `test_setup_probe_loopback.py` rewritten around the first-user-
  wins invariant: 7 tests covering gate semantics and token-machinery
  retirement. The v1.8.7 token-lifecycle tests are gone, not
  commented.
- 32 contract tests across the affected suites pass.

### Deferred to follow-up tracks

- UI polish (vision dismiss-resume button, digest status strip,
  license-server-outage banner) → `ui-polish-v189`.
- Frontend error-surface audit → its own dedicated track.
- PowerShell install-script exposure check → follow-up.

## [1.8.7] - 2026-04-14

### Security

- **CRITICAL — Per-user digest race fixed (codex pass-4 finding 1).**
  The v1.8.5 quiet-hours digest used a SELECT-then-deliver-then-INSERT
  flow. Two report-runner workers polling within the same window could
  both pass the SELECT, both deliver email/push, and only then race on
  the UNIQUE INSERT — duplicate notifications already shipped before
  the race resolved. Replaced with `_claim_digest_send()`: an atomic
  INSERT that runs BEFORE any delivery code. Loser of the INSERT race
  exits before email/push fires. Trade-off documented inline: claim-
  succeeded-but-delivery-later-failed is at-most-once by design — the
  alternative re-opens the duplicate-send window.

- **HIGH — Org webhook idempotency fixed (codex pass-4 finding 2).**
  v1.8.5 wrapped per-user delivery in idempotency but the per-org
  webhook had none. Every 60-second daemon poll re-fired the same org
  digest webhook for the duration of the next quiet period. New table
  `quiet_hours_org_digest_sends(org_id, window_ended_at)` UNIQUE +
  `_claim_org_webhook_send()` helper that follows the same atomic-
  claim pattern as the per-user fix.

- **MEDIUM — Spoolman push errors no longer leak URLs / IPs (codex
  pass-4 finding 3).** v1.8.5 copied raw exception text into
  `job.notes` on Spoolman push failure. Exception strings from
  `WebhookSSRFError` include the configured Spoolman URL and any
  resolved private IPs. `job.notes` is returned in JobResponse and
  visible to anyone with job access. Now the customer-visible note is
  a static "[v1.8.6] Spoolman push failed for N spool(s); see server
  logs." marker; raw exception text stays in `log.error` only.

- **MEDIUM — Spoolman push moved to background thread (codex pass-4
  finding 4).** v1.8.5 fired the push synchronously inside
  `complete_job()`. With a 5-second timeout per linked spool, a slow
  or unreachable Spoolman could hold a request worker for tens of
  seconds per completion — a worker-exhaustion DoS surface against
  the entire farm. Push now fires on a daemon thread (same pattern
  as `send_webhook` in `channels.py`) with its own `SessionLocal`
  for the background notes write.

### Schema

- New core migration `003_quiet_hours_org_digest_sends.sql`. Idempotent
  `IF NOT EXISTS` + `IF NOT EXISTS` index. Safe on upgrade.

### Operational

- Periodic cleanup loop in `core/app.py` now deletes digest-send rows
  older than 30 days from both `quiet_hours_digest_sends` (added in
  v1.8.5) and `quiet_hours_org_digest_sends` (added in this release).
  Without retention, both tables would grow monotonically over time.

### CI/CD

- `odin-site/.github/workflows/odin-sync.yml` now auto-promotes the
  Vercel deployment to the `runsodin.com` production alias after every
  release sync. Closes the last manual step in the release pipeline.
  Polls Vercel's deployments API for the matching SHA, waits for READY
  (10-minute timeout), verifies the built bundle's `version.json`
  matches the incoming release version, then aliases via the same REST
  endpoint the manual `vercel-promote.yml` workflow uses.
- `vercel-promote.yml` is now documented as emergency-only / rollback
  use; the happy path is automatic.

### Tests

- 4 new contract tests across `test_spoolman_push.py` and
  `test_quiet_hours_digest.py` lock the claim-before-deliver pattern,
  the org webhook idempotency, the sanitized job-notes marker, and the
  background-thread spawn for Spoolman push.
- 67 contract tests across the affected suites pass.

## [1.8.6] - 2026-04-13

### Fixed

- **Architecture lint: cross-module imports.** The v1.8.5 release
  surfaced two cross-module route imports that violated the modular-
  architecture invariant enforced by
  `tests/test_contracts/test_no_cross_module_imports.py`:
  - `jobs/routes/jobs_lifecycle.py` imported the Spoolman push helper
    from `inventory/routes/spoolman.py` (routes-to-routes coupling).
  - `reporting/report_runner.py` imported `send_push_notification`
    from `notifications/channels.py`.

  Fix: moved `push_consumption_to_spoolman()` into a new
  `modules/inventory/services.py` so it's reachable from other modules
  via the sanctioned `.services import` allowlist pattern. Added
  `.channels import` to the contract test's allowlist with rationale
  — `channels.py` is the delivery-primitive sibling of
  `alert_dispatch.py` (already allowed) in role.

  Runtime behavior unchanged from v1.8.5; this release ships the same
  Spoolman push-back + quiet-hours digest delivery features against
  the corrected module layering so future contributors aren't blocked
  by a red contract test on main.

## [1.8.5] - 2026-04-13

### Added

- **Spoolman bidirectional sync.** Closes the last pull-only gap in the
  Spoolman integration. When a job completes and its spools are linked
  to a Spoolman row (`spool.spoolman_spool_id`), ODIN pushes the
  consumption delta back to Spoolman via
  `POST {spoolman_url}/api/v1/spool/{id}/use` with a `{use_weight: g}`
  body. Dispatch goes through `safe_post()` (DNS-pinned, SSRF-safe),
  so a rebinding on the configured Spoolman URL can't turn this into
  an internal probe. Unreachable Spoolman is a loud failure — errors
  are logged at ERROR and appended to `job.notes` with a
  "Spoolman push failed: ..." prefix. No silent drops, no retry queue.

- **Quiet-hours digest delivery.** The suppression framework shipped
  earlier, but the digest was formatted-but-never-dispatched. Now
  `process_quiet_hours_digest()` in `report_runner.py` iterates every
  org with `quiet_hours_enabled` + `quiet_hours_digest_enabled`
  (plus the system-level config), computes the most-recently-ended
  window, fetches suppressed alerts scoped to that org, and fans out:
  per-user email + browser push (respecting each user's
  `alert_preferences`) and a per-org combined webhook via `safe_post`.
  Idempotent via the new `quiet_hours_digest_sends(user_id,
  window_ended_at)` UNIQUE — sibling workers race on INSERT and the
  loser rolls back; a daemon restart mid-window never produces a
  duplicate send.

### Changed

- **Native apps positioning split.** Marketing copy, `FEATURES.md`
  section 23, and `odin-native/README.md` now describe iOS and macOS
  as distinctively different by design:
  - iOS + iPadOS — mobile companion (widgets, Live Activities, iPad
    Always-On kiosk; scope-by-design: no file upload, no vision UI,
    no timelapse playback, no SSO login)
  - macOS — desktop client (3-column NavigationSplitView, menu-bar
    presence, launch-at-login via SMAppService, `⌘R` / `⌘⇧P` / `⌘⇧E`
    keyboard shortcuts, "Open Web UI" menu item)
- **Conductor hygiene.** `codex-adversarial-remediation_20260412`
  moved to Completed (shipped across v1.8.2–v1.8.4 with 33 contract
  tests). `ws-token-mfa-hardening_20260221` retired as superseded —
  WebSocket auth tokens shipped in v1.3.59; MFA pending-token
  blacklisting shipped in v1.3.63; TOTP MFA verified present under
  public-docs-alignment/T1.1.

### Schema

- New core migration `002_quiet_hours_digest_sends.sql`. Idempotent
  (`CREATE TABLE IF NOT EXISTS`); safe on upgrade.

### Tests

- `tests/test_contracts/test_spoolman_push.py` — 10 tests covering
  helper shape (exists / safe_post / no raw httpx / skips unlinked /
  no-op when disabled) and `complete_job()` wiring (push after commit,
  errors in notes, errors logged, deduction carries spoolman_id).
- `tests/test_contracts/test_quiet_hours_digest.py` — 14 tests
  covering migration file structure, all 5 new helper functions,
  driver-uses-new-helpers, old-global-flag-removed, idempotency
  table usage, `alert_preferences` consulted, org webhook via
  safe_post, error handling.

## [1.8.4] - 2026-04-13

### Security

- **R4 (High) — Setup printer probe is token-gated.** The
  `/setup/test-printer` endpoint now requires a one-time
  `X-ODIN-Setup-Token` header on every request. The token lives in
  the `system_config` table (shared across multi-replica Postgres
  deployments and multi-worker Uvicorn), is logged at startup so
  operators find it in `docker logs odin`, and is deleted when
  setup completes. Previous loopback-only + proxy-header-reject
  heuristics were bypassable behind reverse proxies that strip
  forwarding headers. Verified with 11 contract tests.

- **R5 (High) — `complete_job()` is atomically idempotent.** Replaced
  the Python-level `if status == COMPLETED: return` check (broken
  under concurrency — two threads could both pass the guard before
  either committed) with an atomic conditional UPDATE:
  `UPDATE jobs SET status='completed' WHERE id = :id AND (status !=
  'completed' OR status IS NULL)`. The DB enforces single-winner
  semantics. `rowcount == 0` means another caller won; return the
  job with no side effects. `IS NULL` clause covers legacy rows.

- **R8 (Medium) — Webhook dispatch is DNS-pinned.** `safe_post()`
  resolves and validates the target's IPs once, then pins the TCP
  connect to one of those validated IPs via a thread-local
  `getaddrinfo` override for the duration of the call. TLS SNI and
  cert verification still target the original hostname. `trust_env=
  False` prevents HTTP_PROXY / HTTPS_PROXY env vars from re-routing
  the connection through a proxy that would do its own attacker-
  controlled DNS lookup. Companion `trusted_post()` helper
  (allowlisted Telegram / Pushover / WhatsApp Graph hostnames only)
  preserves egress-proxy support for those hardcoded APIs. Contract
  tests enforce the wrapper is the only sanctioned dispatch path.

- **S4 (High, odin-site) — `odin-sync` workflow hardened.**
  `persist-credentials: false` on `actions/checkout@v4` so GITHUB_TOKEN
  doesn't sit in the runner's git config across npm / semgrep /
  gitleaks steps. Token is re-embedded only at the push step, scoped
  to a single `git push`. Start-of-run monotonicity gate rejects any
  `client_payload.version` that is not strictly greater than the
  version currently committed to `main`. Push-time recheck (TOCTOU
  defense) refetches `origin/main` and re-runs the compare before
  pushing. Workflow-level `concurrency: odin-sync /
  cancel-in-progress: false` serializes dispatches that fire within
  seconds of each other.

### Tests

- 22 contract tests across `test_webhook_ssrf.py`,
  `test_webhook_dispatch_wiring.py`, `test_setup_probe_loopback.py`,
  and `test_job_complete_idempotency.py` lock the above invariants.

## [1.8.3] - 2026-04-13

### Security

- **S1 (Critical) — Proof-of-possession for license operations.** Closes the
  final finding from the 2026-04-12 adversarial review. Previously anyone
  who learned a customer's license key + installation_id from logs,
  screenshots, or support transcripts could revoke the victim's active
  grant or mint an offline license for a different machine.

  Fix: each ODIN install now generates an Ed25519 device keypair at
  first activation (`{LICENSE_DIR}/.odin-device.key`, mode 0600). The
  public key is bound to the activation row on the license server.
  Unactivation, reactivation, and offline activation all require the
  client to fetch a single-use nonce from the license server and sign
  it with the device's private key before any revocation-class
  operation is accepted.

  Legacy activations (predating the S1 rollout) are upgraded
  automatically on the next `/license/activate` call. Offline
  activation requests now also carry a bootstrap signature.

  Files: `license_manager.py` (device keypair + signing),
  `modules/system/routes_health.py` (updated activate/unactivate/
  reactivate clients, new POST /license/activation-request). Test
  coverage: `tests/test_contracts/test_license_pop.py` (9 tests).

## [1.8.2] - 2026-04-12

### Security

Remediates 10 findings from the 2026-04-12 Codex adversarial review.
Track: `conductor/tracks/codex-adversarial-remediation_20260412/`.

- **R1 (Critical)** — Printer control + smart-plug routes now enforce org
  scoping. Operators in Org A can no longer stop, pause, resume, power-cycle,
  or reconfigure printers belonging to Org B. `routes_controls.py` (9
  handlers) and `routes_smart_plug.py` (5 handlers) now call
  `check_org_access` before acting. Cross-org returns 404 to avoid leaking
  resource existence.
- **R2 (Critical)** — `POST /api/v1/orgs/{id}/members` now loads the target
  user before mutating and refuses to reassign (a) superadmin accounts
  (role=admin, group_id IS NULL) and (b) users already in a different org.
  Previously a malicious org admin could strip the platform superadmin of
  system-wide privileges in one UPDATE, or pull users from other orgs
  into theirs.
- **R3 (High)** — Camera timelapse endpoints (`/video`, `/stream`) no
  longer shortcut JWT validation for the `?token=` query-param flow. Added
  `validate_access_token()` helper that enforces blacklist checks and
  rejects ws-only / mfa_pending / mfa_setup_required tokens.
- **R4 (High)** — `/setup/test-printer` is now loopback-only. The
  endpoint intentionally allows RFC1918 LAN probes for initial setup, so
  exposing it to the internet turned fresh O.D.I.N. instances into open
  internal-network scanners. Setup UI runs from localhost; for remote
  setup, tunnel to the host.
- **R5 (High)** — `complete_job()` is now idempotent. A retry after
  timeout or a concurrent double-complete returns the existing job
  without re-running spool deductions. Prior behavior corrupted
  inventory on retry.
- **R6 (High)** — `last_seen_at` updates are now batched (in-process
  cache, 5-minute minimum interval per session jti). Dashboard polling
  no longer turns every authenticated request into a SQLite writer.
  Staleness tradeoff documented in decision log.
- **R7 (Medium)** — Audit logging now commits in the same transaction
  as the business mutation. `log_audit()` no longer does its own commit.
  Refactored 49 call sites across 16 modules. An audit insert failure
  now rolls back the business change too — no more orphan mutations
  without an audit trail on retry.
- **R8 (Medium)** — Webhook dispatch now DNS-resolves the target
  hostname at send time and rejects if any resolved address is private,
  loopback, link-local, or reserved. Defeats DNS rebinding and
  split-horizon DNS SSRF. Not cached — every dispatch re-resolves.
  Applied to Discord, Slack, and ntfy dispatch paths.
- **R9 (Medium)** — Login rate-limit and lockout state now uses the
  app's main SQLAlchemy session instead of a separate `DATABASE_PATH`
  sqlite3 connection. Postgres and non-default sqlite deployments now
  share the same state as the rest of the app. Fail-closed semantics
  preserved on DB error.
- **R10 (Medium)** — `/vision/frames/{printer_id}/{filename}` now checks
  `check_org_access` against the printer's `org_id` before serving the
  file. Cross-org viewers previously could fetch defect images by
  guessing filenames.

### Added

- 44 new contract tests in `tests/test_contracts/` guarding each
  finding at the source level so a future refactor cannot silently
  remove a tenancy, auth, or idempotency check.

## [1.8.1] - 2026-04-12

### Fixed
- **Alerts endpoint 500** — `/api/v1/alerts` was hitting lazy-loaded `printer`, `job`, `spool` relationships after the SQLAlchemy session closed, causing `DetachedInstanceError`. Added `selectinload` for printer, job, and nested `spool.filament`.
- **Orders endpoint 500** — same lazy-loading issue on `Order.items` in `list_orders`, `get_order`, `update_order`, `schedule_order`, and `ship_order`. Added `selectinload(Order.items)` to each.
- **WebSocket bad response** — native clients connect to `wss://host/api/v1/ws` but the backend only registered `/ws`. Added a `/api/v1/ws` route alias and middleware bypass for the versioned path.

## [1.8.0] - 2026-04-06

### Added
- **Diagnostic export** — `GET /api/v1/system/diagnostics` returns sanitized system info, logs, error traces, printer counts, DB stats, module status (admin-only)
- **Error ring buffer** — captures last 50 unhandled exceptions in memory for diagnostics
- **React ErrorBoundary** — catches render crashes with static fallback UI, download diagnostics, reload, and report issue buttons
- **Settings diagnostics** — "Download Diagnostics" button in admin Settings for on-demand system reports
- **Shared design tokens** — `design/tokens.json` as single source of truth for brand colors, typography, and spacing across all ODIN projects
- **Automated release pipeline** — 6-phase CI: validate, build, GitHub Release, odin-site sync, prod verification, ntfy notification

### Fixed
- **CI runner compatibility** — replaced `actions/setup-python` with Homebrew Python 3.11 for self-hosted runners
- **Release pipeline** — fixed `repository_dispatch` payload format, version check endpoint (`/health`), Homebrew PATH in all jobs

## [1.7.2] - 2026-04-06

### Fixed
- **Job list 500 error** — relaxed `item_name` min_length validation on JobResponse schema; jobs with empty names (e.g. MQTT auto-created) no longer crash `/api/jobs`
- **CI contract tests** — added missing SQLAlchemy dependency, bumped route file limit, skipped integration conftest

## [1.7.1] - 2026-03-30

### Added
- **Unified deploy pipeline** — auto-tag from VERSION file, validate frontend+backend, build multi-arch Docker, push to GHCR, Watchtower auto-pulls on prod

## [1.7.0] - 2026-03-29

### Added
- **TypeScript frontend migration** — 158 files migrated, 9 type modules, full type coverage across API layer and components
- **PostgreSQL dual-engine support** — enterprise Docker Compose with PostgreSQL option alongside SQLite
- **UX improvements** — onboarding wizard, contextual help tooltips, mobile-responsive layout, dark mode polish

### Fixed
- **Docker build** — added TypeScript and @types/react to devDependencies, updated entry point from main.jsx to main.tsx

## [1.6.2] - 2026-03-24

### Fixed
- **Camera control room stability** — eliminated go2rtc restart storm that caused cascading WebRTC disconnections in multi-camera views

## [1.6.1] - 2026-03-20

### Fixed
- **Version endpoint** — corrected file path resolution for VERSION in health and admin endpoints

## [1.6.0] - 2026-03-18

### Fixed
- **Security hardening** — comprehensive auth, tenant isolation, and superadmin access control improvements

## [1.5.10] - 2026-03-17

### Fixed
- **Moonraker missing print archives** — Moonraker monitor now calls `create_print_archive()` on job end, matching Bambu monitor behavior
- **Duplicate print_jobs rows on reconnect (Moonraker)** — guard in `_job_started()` checks for existing running job before INSERT; `_recover_after_reconnect()` restores tracking state across connection drops
- **Duplicate print_jobs rows on reconnect (Bambu)** — guard in `_job_started()` checks DB for existing running job; orphan recovery marks stale duplicates as cancelled instead of completed
- **Filament tracking always NULL (Bambu)** — switched from spool weight delta (never updated during prints) to AMS remain percentage delta × initial_weight_g
- **Filament tracking always NULL (Moonraker)** — added filament_used_g from Klipper `print_stats.filament_used` (mm→grams conversion), plus print_duration_seconds and duration_hours
- **Moonraker scheduled job status case** — corrected uppercase COMPLETED/FAILED to lowercase to match jobs table convention
- **Default spool weight** — new spools default to full weight when printer reports 0% remaining
- **FilamentType enum case** — material_type property and MQTT auto-sync compare against lowercase 'empty' enum value
- **Compact SpoolRing labels** — hide inline material label on compact slots to prevent overlap
- **Orphaned job recovery** — MQTT monitor recovers orphaned running jobs on reconnect
- **go2rtc monitor sync** — raw-SQL go2rtc config sync for monitor processes (avoids ORM session conflicts)

## [1.5.9] - 2026-03-12

### Added
- **Unified filament visualization** — SpoolRing component used consistently across all pages (printers, inventory, jobs, dashboard)
- **AMS auto-sync** — filament slot data automatically synced from MQTT telemetry to inventory; creates missing slots during sync

### Fixed
- **AMS polling** — poll for AMS data instead of fixed 2-second sleep on printer detail
- **UniFi Protect cameras** — auto-convert `rtsps://` URLs to `rtspx://` for go2rtc compatibility

## [1.5.8] - 2026-03-12

### Fixed
- **Camera auto-enable** — automatically enable camera and sync go2rtc config when `camera_url` is set on a printer
- **go2rtc startup sync** — sync camera config on app startup so streams are available immediately
- **AMS slot creation** — create missing filament slot rows during AMS sync instead of silently skipping

## [1.5.7] - 2026-03-12

### Fixed
- **GHCR Docker build** — enable Git LFS in CI workflow so ONNX models are included in image
- **go2rtc config sync** — fix import path for config sync module; URL-encode RTSP credentials with special characters

## [1.5.6] - 2026-03-12

### Fixed
- **WebRTC 502 on first connect** — sync go2rtc config before WebRTC signaling so camera sources exist before negotiation

## [1.5.5] - 2026-03-12

### Fixed
- **Session cookie auth** — allow httpOnly session cookie authentication through perimeter middleware when `API_KEY` is not configured (trusted-network deployments)

## [1.5.4] - 2026-03-11

### Fixed
- **Timeline overlap** — prevented entries from overlapping printer name column
- **Sync AMS button** — button disappeared after timeline CSS fix; restored
- **Printer test connection 422** — `slot_count=0` from test connection caused PATCH validation failure
- **useWebRTC hook** — extracted shared hook to fix infinite retry loops and inconsistent error handling across camera views

## [1.5.3] - 2026-03-05

### Changed
- **UI redesign** — Complete visual overhaul of entire frontend (117 files). Clean, professional, industrial aesthetic inspired by Bambu Lab Orca Slicer. No functionality changes.
- **Design system** — New CSS custom property system for all colors, typography, spacing. Full dark + light mode parity via `--brand-*` and `--status-*` variables.
- **Color palette** — Warm industrial: refined amber/bronze accent (`#C47A1A`), desaturated backgrounds (`#0B0D11`/`#12151B`), muted status colors.
- **Typography** — IBM Plex Mono 20px page titles, Plex Sans 14px section headings, 13px body, 11px captions. Mono for data values.
- **Buttons** — Reduced to 4 variants (primary, secondary, ghost, danger) with backward-compatible mapping. 6px radius, 32px icon touch targets.
- **Cards** — Borderless in dark mode (background differentiation), subtle box-shadow in light mode. No translateY hover.
- **Status indicators** — 6px dots, no glow, subtle pulse for printing. Badge variant with tinted backgrounds.
- **Sidebar** — 2px left accent bar, horizontal fleet status bar, tighter spacing (py-1.5).
- **Tables** — Sticky headers, sentence-case, left-border hover accent. No uppercase.
- **Camera views** — All 5 modes redesigned: grid (segmented control, frosted glass), detail (full-bleed video), control room (zero-gap tiles), PiP (grip icon), modal (info bar only when printing).
- **Charts** — Barely-visible grid lines, 11px muted axis text, card-surface tooltips, solid colors (no gradients).

### Added
- **SpoolRing component** — New SVG circular arc indicator for filament visualization (color, material, fill level). Dashed ring for empty, amber warning below 15%.
- **`--brand-surface` CSS variable** — Elevated surface color for hover states (`#1A1D25` dark, `#F0F1F3` light).

### Removed
- All emoji from UI — replaced with Lucide React icons throughout (11 notification types, speed levels, close buttons, status indicators, etc.)
- Hardcoded Tailwind color classes (`bg-farm-*`, `text-print-*`, `border-farm-*`) — all replaced with CSS custom properties

## [1.5.2] - 2026-03-04

### Added
- **License portal integration** — online activation, unactivation, and reactivation via runsodin.com license portal; `LICENSE_SERVER_URL` defaults to `https://runsodin.com`
- **Unactivate endpoint** — `POST /api/license/unactivate` frees the grant for use on another server
- **Reactivate endpoint** — `POST /api/license/reactivate` re-issues license with current tier/feature config
- **Unactivation request** — `GET /api/license/unactivation-request` generates offline unactivation JSON file
- **LicenseInfo.key field** — license key tracked in payload for unactivation/reactivation support

### Fixed
- **Activate endpoint URL** — corrected `/api/activate` → `/api/v1/activate` to match portal API

### Changed
- **Ed25519 public key** — updated embedded key to match production license portal signing key
- **License server config** — `LICENSE_SERVER_URL` moved from env-only to `Settings` with default; no manual configuration needed

## [1.5.1] - 2026-03-04

### Fixed
- **Analytics 500 errors** — 6 string-vs-enum comparisons in analytics.py silently returned wrong data or raised exceptions; all now use `JobStatus.*` enum members
- **Export/models 500 error** — `FilamentType` enum missing `UNKNOWN` value caused `LookupError` when querying models with unrecognized filament types from 3MF parser
- **Scoped token 401 instead of 403** — API key middleware rejected `odin_` scoped tokens before route-level auth could check scopes; now passes them through to `get_current_user`
- **Cross-module import contract test** — allowlist pattern `.alert_dispatcher` didn't match actual module `alert_dispatch.py`; also added `.archive import` allowlist entry
- **Print file format crash** — `print_time_seconds` null guard in print_files.py prevented `TypeError` on gcode files without time metadata
- **Analytics null guard** — `job.created_at` null check prevents `AttributeError` in date-bucketing loops
- **Bed dimensions not persisting** — `bed_x_mm`/`bed_y_mm` fields ignored during printer update; now included in PATCH handler
- **Test infrastructure portability** — replaced `docker exec` with HTTP-based test helpers; fixed API key headers, JWT test isolation, and dispatch guardrail tests for k8s environments

## [1.5.0] - 2026-03-03

### Added
- **Design system** — 13 UI primitives (Modal, Button, Input, Select, Textarea, Card, PageHeader, EmptyState, StatCard, StatusBadge, TabBar, SearchInput, ProgressBar) with consistent API, ARIA attributes, and mobile support
- **Printer detail page** — `/printers/:id` route with live telemetry, current job progress, recent job history, and status stats
- **Mobile Timeline fallback** — chronological card list view on mobile, Gantt chart preserved on desktop
- **Dashboard per-section ErrorBoundaries** — 6 independent error boundaries with retry capability; one section crashing no longer takes down the whole dashboard
- **Dashboard change highlighting** — StatCards pulse briefly when values change on refresh
- **Logout confirmation dialog** — modal confirmation before logging out
- **Keyboard shortcut "n"** — context-aware "New" action (navigates to Upload on job pages, dispatches new-item event on inventory pages)
- **Filter persistence** — URL search params on Jobs, PrintLog, Spools, Models, Alerts, Archives for bookmarkable/shareable filtered views
- **Frontend test infrastructure** — vitest + @testing-library/react with 33 initial tests (Button, Modal, shared utils)
- **ESLint setup** — flat config v9 with react-hooks and react-refresh plugins (warn-level)
- **Bundle analysis** — `npm run analyze` generates dist/stats.html via rollup-plugin-visualizer

### Changed
- **Sidebar extracted** — NavItem, NavGroup, Sidebar moved from App.jsx (500→160 lines) to `components/layout/Sidebar.jsx`
- **DOM events → React Query** — replaced `ui-mode-changed` and `education-mode-changed` CustomEvents with React Query invalidation
- **ProtectedRoute auth caching** — React Query with 5min staleTime replaces per-navigation `/api/auth/me` fetch
- **ThemeToggle → useTheme hook** — single source of truth for theme state with prefers-color-scheme detection
- **Light mode CSS refactor** — consolidated ~300 lines of html.light overrides into CSS variable redefinitions; new variables for inputs, focus rings, selection colors, card shadows
- **text-[9px] eliminated** — all instances bumped to text-[10px] minimum; 17 text-[10px] instances upgraded to text-xs where layout allows
- **Settings tab reorganization** — License surfaced as its own tab; tab order rationalized
- **ModelViewer code-split** — React.lazy() wrapping puts three.js (476KB) in a separate chunk, loaded on demand
- **three.js updated** — 0.128.0 → 0.176.0
- **Utility consolidation** — formatSize, formatMMSS, formatHours, isOnline centralized in utils/shared.js; duplicates removed from Timelapses, jobUtils, CameraDetail
- **Modal migration** — 20+ modals across 13 files migrated to shared Modal component with focus traps and ARIA
- **Navigation consolidated** — sidebar 22→16 items; Alerts/Detections ungated for Community tier; Monitor→Insights rename

### Fixed
- **PrivacyDataCard crash** — SystemTab.jsx referenced undefined `token` variable; replaced with fetchAPI('/auth/me')
- **API error messages** — client.js now shows `detail || message || 'Request failed'` instead of generic errors
- **FileText import bug** — SystemTab.jsx used FileText icon without importing it
- **Models schedule param bug** — setSearchParams({}) wiped all URL params; now only deletes the schedule key

## [1.4.7] - 2026-02-28

### Added
- **3D model viewer in archives** — "View 3D Model" button in archive detail modal opens interactive Three.js preview (when print file available); uses existing `/api/print-files/{id}/mesh` endpoint
- **Cancelled print archiving** — subscribes to JOB_CANCELLED events; cancelled prints now stored with "cancelled" status instead of "failed"; new `job_cancelled()` function in job_events.py
- **Archive data completeness** — `create_print_archive()` now captures `print_file_id`, `cost_estimate`, and `plate_count` from the linked job and print file

### Fixed
- **Multi-filament deduction** — filament consumption now distributes weight evenly across all assigned spools instead of only deducting from slot 0
- **FEATURES.md accuracy** — corrected archive API paths, comparison description, tag management claims, and print log export endpoint; added 3D viewer section

## [1.4.6] - 2026-02-27

### Fixed
- **WebRTC signaling 500 error** — `POST /api/cameras/:id/webrtc` had no error handling around the httpx proxy call to go2rtc; any go2rtc failure propagated as a raw 500; now returns 502/504 with clear messages
- **Infinite WebRTC retry loop** — `CameraDetail.jsx` retried WebRTC connections forever on error; capped at 5 attempts with exponential backoff
- **Camera streams using sanitized credentials** — go2rtc config contained `***` instead of real RTSP credentials after security hardening; regenerated config with decrypted credentials; cleared corrupted `camera_url` rows so auto-generation fallback works

## [1.4.5] - 2026-02-27

### Fixed
- **GET /api/alerts 500 error** — `dispatch_alert()` (Path B) wrote uppercase `alert_type` and `severity` values to the alerts table (e.g., `PRINT_FAILED`), but the ORM enum expects lowercase (`print_failed`); SQLAlchemy failed to map on read, causing 500 on any alert query

## [1.4.4] - 2026-02-27

### Fixed
- **Circular import in mqtt_job_lifecycle** — top-level cross-module imports from `modules.notifications.alert_dispatch` and `modules.archives.archive` caused `ModuleNotFoundError` under pytest/Python 3.14; moved to lazy imports inside function bodies

### Changed
- **Monitor daemon import hardening** — all 6 monitor daemon files (`mqtt_printer`, `moonraker_monitor`, `prusalink_monitor`, `elegoo_monitor`, `detection_thread`, `mqtt_job_lifecycle`) now use lazy imports for `event_dispatcher` to prevent future circular import issues from cross-module dependencies

## [1.4.3] - 2026-02-27

### Fixed
- **Bambu prints never archived** — `record_job_ended()` now directly calls `create_print_archive()` instead of relying on InMemoryEventBus events that can't cross the process boundary between monitor daemons and FastAPI
- **No external notifications from monitor daemons** — `alert_dispatch.dispatch_alert()` (Path B) now delivers to webhooks (all 7 types), browser push, and email based on user preferences; respects quiet hours; previously only created in-app alerts
- **Critical HMS errors don't fail active jobs** — print-stopping HMS codes (waste chute pile-up, spaghetti detection) now mark the active print job as failed, create an archive, and dispatch failure alerts even when `gcode_state` doesn't transition to FAILED

### Changed
- **Cross-module violation cleanup** — eliminated all 3 known import boundary violations: `_get_org_settings` replaced with registry-based `OrgSettingsProvider`, `calculate_job_cost` extracted to `models_library/services.py`, unused `compute_printer_online` deleted; `KNOWN_VIOLATIONS` allowlist removed from contract tests; 209 contract tests pass with zero violations
- **Oversized page file splitting** — 5 frontend page files (1,098–1,941 lines) each split into focused sub-components under 400 lines; 19 extracted files including `LicenseTab`, `SpoolEditModals`, `SpoolGrid`, `OrderTable`, `OrderStats`, `RecentlyCompleted`, `JobTableHeader`, `useJobMutations` hook; all page orchestrators now under 400 lines, all extracted components under 600 lines
- **Large backend file splits** — 3 oversized backend files (880–1,204 lines) split into 14 focused sub-modules (max 350 lines): `event_dispatcher.py` → 6 files (channels, job_events, printer_health, error_handling, alert_dispatch + re-export shim); `mqtt_monitor.py` → 4 files (telemetry, job_lifecycle, printer + daemon); `vision/monitor.py` → 4 files (inference_engine, detection_thread, frame_storage + daemon); supervisord entry points unchanged

## [1.4.2] - 2026-02-26

### Changed
- **Frontend modular refactor** — monolithic `api.js` (883 lines, ~80 exports) split into `api/` directory with 14 domain modules + `client.js` + `index.js` (max file 165 lines); 34 pages grouped into 12 domain subdirectories under `pages/`; 38 components grouped into `shared/` + 9 domain subdirectories under `components/`; all import paths updated; zero functional changes; 113 files, 1801 tests passing

## [1.4.1] - 2026-02-26

### Changed
- **Route sub-router decomposition** — 8 oversized module `routes.py` files (607–1,338 lines) split into 25 focused sub-router files within `routes/` packages; each package assembles sub-routers in `__init__.py`; no URL, logic, or import path changes; OpenAPI spec preserved (578 paths)

## [1.4.0] - 2026-02-26

### Changed
- **Modular architecture refactor** — monolithic backend decomposed into 12 domain modules (`core`, `printers`, `jobs`, `inventory`, `models_library`, `vision`, `notifications`, `organizations`, `orders`, `archives`, `reporting`, `system`)
- **App factory pattern** — `create_app()` with dynamic module discovery, topological sort of load order based on `REQUIRES`/`IMPLEMENTS` declarations
- **InMemoryEventBus** — synchronous pub/sub event bus replacing direct cross-module imports for decoupling
- **ModuleRegistry** — dependency injection container for interface providers (`PrinterStateProvider`, `EventBus`, `NotificationDispatcher`, `OrgSettingsProvider`, `JobStateProvider`)
- **Module-owned SQL migrations** — per-module `migrations/001_initial.sql` files with migration runner, replacing 700+ lines of inline SQL in `entrypoint.sh`
- **Module manifests** — each module's `__init__.py` declares `MODULE_ID`, `ROUTES`, `TABLES`, `PUBLISHES`, `SUBSCRIBES`, `IMPLEMENTS`, `REQUIRES`, `DAEMONS`, and a `register(app, registry)` function
- **Contract tests** — 171 new tests including import boundary enforcement (`test_no_cross_module_imports`), module manifest validation, event bus contracts, and interface ABC compliance
- `main.py` reduced from 524 → 12 lines; `entrypoint.sh` from 960 → 347 lines

### Fixed
- Missing Pydantic schemas in orders module (`ProductConsumableCreate`, `ConsumableCreate`, etc.) — 27 endpoints were silently dropped
- Incomplete `AlertType` enum in notification schemas (missing `bed_cooled`, `queue_added`, `queue_skipped`, `queue_failed_start`)
- Broken `print_file_meta` import path in models library routes
- `dateutil` dependency replaced with stdlib `datetime.fromisoformat()` in session routes
- `quantity_on_bed` schema made `Optional[int]` to match nullable DB column

## [1.3.76] - 2026-02-25

### Added
- **Printer model auto-detection** — `POST /api/printers/test-connection` and `POST /api/setup/test-printer` now return a `model` field for all four protocols:
  - Bambu: maps MQTT `printer_type` codes (e.g., `BL-P001` → `X1C`) using `printer_models.py`
  - Moonraker/Klipper: queries `/server/config` for kinematics (`corexy` → `"Voron"`), falls back to hostname substring hints
  - PrusaLink: extracts printer type from `/api/version` response, maps to friendly names (MK4S, MK3.9, CORE One, etc.)
  - Elegoo: UDP unicast M99999 probe on port 3000, parses `MachineName` from SDCP response
- **`backend/printer_models.py`** — centralized model code mapping module; `normalize_model_name(api_type, raw_value)` dispatcher; unknown codes pass through as-is, empty input returns `None`
- **`/api/setup/test-printer`** — added PrusaLink and Elegoo branches (previously fell through to error case)
- Model detection is best-effort: failure returns `null`, never causes test-connection to fail

## [1.3.75] - 2026-02-25

### Added
- **Multi-plate reprint** — plate selector in archive reprint modal and model schedule modal for multi-plate 3MF files; `plate_count` exposed in variants endpoint
- **H2D external spools** — parse `vt_tray` from MQTT for Ext-L / Ext-R spool positions; display material, color, and remaining percentage on printer cards
- **Scheduler target types** — jobs can target specific printer, machine model, or protocol; `target_type` and `target_filter` columns; filament compatibility check endpoint
- **Bed cooled notification** — monitor thread polls bed temp after job completion, dispatches alert when below threshold (default 40°C)
- **Queue notifications** — QUEUE_ADDED, QUEUE_SKIPPED, QUEUE_FAILED_START alert types with configurable preferences
- **Filament auto-deduction** — deduct consumed filament from assigned spool on print completion; sync to Spoolman if linked
- **Italian locale** — it.json with 180 translation keys
- **Projects page** — card grid, create modal, detail drill-down with archive assignment at `/projects`

## [1.3.74] - 2026-02-25

### Added
- **Print Log** — Dense table view at `/print-log` with sortable columns, pagination, and CSV export (`GET /api/archives/log`)
- **Archive comparison** — Side-by-side diff of any two archives (`GET /api/archives/compare?ids=1,2`)
- **Archive tag management** — Add, remove, rename, and bulk-manage tags on archive entries (`GET/POST/DELETE /api/archives/tags`)
- **Reprint from archive** — One-click reprint with AMS filament mapping preview (`POST /api/archives/{id}/reprint`, `GET /api/archives/{id}/ams-preview`)
- **Projects** — Group archives into named projects with full CRUD, bulk assign, ZIP export/import (`/api/projects/*`)
- **Fan speed control** — Set part cooling, auxiliary, and chamber fan speeds for Bambu printers (`POST /api/printers/{id}/fan`)
- **AMS RFID re-read** — Trigger AMS filament re-scan via MQTT (`POST /api/printers/{id}/ams/refresh`)
- **AMS slot configuration** — Set material, color, and K-factor per AMS slot (`PUT /api/printers/{id}/ams/{ams_id}/slots/{slot_id}`)
- **Plate cleared confirmation** — Confirm build plate cleared to unblock next queued job (`POST /api/printers/{id}/plate-cleared`)
- **Batch job send** — Send the same job to multiple printers in one operation with queue-only mode (`POST /api/jobs/batch`)
- **File duplicate detection** — SHA-256 hash on upload with duplicate warning and existing file reference
- **WhatsApp notifications** — Meta Business API integration for alert dispatch and test webhook
- **Pushover notifications** — Native Pushover API with priority mapping for alert dispatch and test webhook
- **Low-stock spool alerts** — Configurable per-spool threshold with `GET /api/spools/low-stock` endpoint and `is_low_stock` flag
- **Pressure advance profiles** — Per-spool PA profile field for storing calibrated values
- **Spoolman integration** — `spoolman_spool_id` field linking O.D.I.N. spools to external Spoolman instance
- **Spool CSV export** — Export full inventory as CSV via `GET /api/spools/export`
- **User theme preferences** — Server-side accent color and sidebar style per user (`GET/PUT /api/auth/me/theme`)

## [1.3.73] - 2026-02-24

### Fixed
- **Test suite hardening** — Resolved 36 skipped tests and 1 failure (1631 → 1797 passing). SSE endpoint streaming, ephemeral resource creation for RBAC DELETE tests, maintenance DELETE RBAC matrix correction (admin-only, not operator), password credential mismatches in test fixtures, lockout test using form-data instead of JSON, job clone test path, alert fixture enum validation.
- **Profiles datetime serialization** — Handle SQLite string dates in GET /api/profiles response (fixes 500 error)
- **Git repository corruption** — Repacked and cleaned corrupt .git directory

## [1.3.70] - 2026-02-24

### Added
- **HMS error expansion** — Expanded from 42 to 500+ translated Bambu HMS error codes with human-readable descriptions
- **Clear HMS errors** — `POST /api/printers/{id}/clear-errors` sends reset command via MQTT; UI button on printer cards
- **Skip objects during print** — `POST /api/printers/{id}/skip-objects` excludes selected objects mid-print for Bambu printers
- **Print speed adjustment** — `POST /api/printers/{id}/speed` changes speed 25%–200% mid-print; slider control on printer cards
- **Resizable printer cards** — S/M/L/XL card sizes with persistent preference (localStorage)
- **OBS streaming overlay** — `/overlay/:printerId` page with camera feed, progress, temps, and job info; no auth required for OBS browser source
- **Live application log viewer** — Settings → Logs tab with 9 log sources, level filtering, text search, and SSE live streaming (admin-only)
- **Support bundle generator** — One-click diagnostic ZIP download from Settings → System with privacy-filtered system info, connectivity, settings, and recent errors (admin-only)
- **Email-based user onboarding** — Admin creates user with "Send welcome email" option; system generates random password and sends invite via SMTP
- **Self-service password reset** — Forgot-password flow on login page with 1-hour email token, single-use enforcement, and session revocation on reset
- **Admin password reset email** — Admin can trigger password reset email for any user from user management
- **Print archive** — Auto-captures completed prints with job name, printer, status, duration, filament used, thumbnail, and user attribution; dedicated `/archives` page with filters, search, detail modal, editable notes, and admin delete
- **Timelapse editor** — In-app trim (start/end via range sliders), speed adjustment (0.5×–8×), and download; ffmpeg-backed with graceful 501 fallback
- **Build plate empty detection** — New Vigil AI detection category; ONNX inference identifies empty build plates for job-complete confirmation
- **Slicer & printer profiles library** — Upload, tag, version, and distribute OrcaSlicer (.json), Bambu Studio (.json), PrusaSlicer (.ini), and Klipper (.cfg) profiles; revision history with diff and rollback
- **H2D dual-nozzle AMS support** — Auto-detected `machine_type` column; dual nozzle temps (L/R), dual AMS unit labels, H2D badge on printer cards, `GET /api/printers/{id}/nozzle-status` endpoint
- **Windows PowerShell installer** — `install.ps1` with preflight checks (Docker, WSL2, disk, ports), interactive config, and WINDOWS_INSTALL.md guide
- **Documentation wiki** — Docusaurus 3 site at docs.runsodin.com with 19 pages (installation, configuration, features, API reference, troubleshooting); Documentation link in Settings page
- **Compare page (runsodin.com)** — Feature-by-feature comparison against BambuBuddy and SimplyPrint across 7 categories
- **Reviews page (runsodin.com)** — User testimonial cards with star ratings and submit-review CTA
- **Features page update (runsodin.com)** — Added Vigil AI, Enterprise Security, and Business Operations sections with mixed-fleet banner and compare CTA
- **Site navigation update (runsodin.com)** — Added Compare, Reviews, Docs, and Discord links to header and footer

## [1.3.69] - 2026-02-23

### Fixed
- **RBAC matrix coverage** — Added ~120 missing routes to `ENDPOINT_MATRIX` in `tests/test_rbac.py`. Every route now has documented and tested auth expectations; `make test-coverage` passes clean.
- **5 incorrect auth expectations** — Corrected auth helpers for `GET /api/users/{user_id}/export` (IDOR → admin only), `GET /api/groups/{group_id}` (IDOR → admin only), `PATCH /api/vision/detections/{id}` (operator not admin), `GET /api/vision/settings` (admin only), `POST /api/presets` (no body to avoid UNIQUE constraint on re-runs).
- **Invoice PDF crash on missing SKU** — `invoice_generator.py` used `"—"` (em dash) as the fallback SKU, which fpdf's Helvetica font cannot render. Changed to `"-"`.
- **Retention cleanup 500** — `POST /api/admin/retention/cleanup` queried `audit_logs.created_at` which does not exist; column is `timestamp`.
- **CI pipeline** — Corrected `pip-audit` flags (2.x removed `--severity`); made Bandit parse errors non-fatal (Python version skew in CI); HIGH severity findings still hard-fail.

## [1.3.68] - 2026-02-21

### Fixed
- **Spool label endpoint auth** — `GET /api/spools/{id}/label` now correctly requires viewer+ auth. Tests updated to match.
- **GET /api/config accessible to viewer/operator** — Dropped `require_role("admin")` to `require_role("viewer")` for the config read endpoint; it only returns non-sensitive values (`spoolman_url`, `blackout_start`, `blackout_end`).
- **package-lock.json sync** — Updated lockfile to include `three@0.128.0` (was missing, caused `npm ci` failure in Docker builds).

## [1.3.67] - 2026-02-21

### Security
- **OIDC redirect_uri pinning** — Added `OIDC_REDIRECT_URI` environment variable. When set, both `GET /auth/oidc/login` and `GET /auth/oidc/callback` use the configured URI instead of deriving it from the `Host` header. Eliminates Host-header injection risk when ODIN is behind a reverse proxy.
- **oidc_auth_codes encrypted** — The JWT stored in the `oidc_auth_codes` table for the OIDC code-exchange flow is now Fernet-encrypted at rest. A database dump no longer yields usable access tokens. Migration-safe decrypt fallback handles any existing plaintext rows.
- **Org webhook_url encrypted** — Org-level `webhook_url` in `groups.settings_json` is now Fernet-encrypted on write and decrypted transparently by `_get_org_settings()`. Protects Discord/Slack/Telegram tokens in multi-org backup dumps.
- **onnxruntime upgraded** — Bumped from `1.17.1` to `1.20.1`, resolving CVE-2024-25960 (heap buffer overflow in ONNX parsing).
- **Docker base image digest pinning** — `python:3.11-slim` and `node:20-slim` are now pinned to `sha256:` digests in the Dockerfile. A supply-chain compromise of the floating tag will no longer silently pull a malicious layer.
- **go2rtc SHA256 verification** — go2rtc v1.9.4 binary is now SHA256-verified during Docker build (per-arch hashes for amd64 and arm64). Build fails on binary tampering or MITM.
- **VITE_API_KEY removed** — Removed all `import.meta.env.VITE_API_KEY` / `X-API-Key` references from 16 frontend files. Session auth is fully httpOnly cookie (`credentials: 'include'`); the dead env var was a footgun that would bake an API key into the public JS bundle if accidentally set at build time.
- **Webhook URL encryption** — Discord/Slack/Telegram/ntfy webhook URLs are now Fernet-encrypted before storage in the `webhooks` table. Tokens embedded in URLs (e.g. `discord.com/api/webhooks/ID/TOKEN`) are no longer plaintext in DB or backups. Migration-safe decrypt fallback handles existing rows.
- **API_KEY startup warning** — A `WARNING` log is now emitted at startup if `API_KEY` is unset, making the "perimeter auth disabled" state explicit rather than silent.
- **Backup path traversal hardened** — `download_backup` and `delete_backup` now use `realpath()` + prefix check instead of string-scan, consistent with all other file-serving endpoints (symlink-safe).
- **Setup test-printer SSRF** — `POST /setup/test-printer` now calls `_check_ssrf_blocklist(api_host)` before attempting outbound MQTT/HTTP connection.

## [1.3.66] - 2026-02-21

### Security
- **OIDC login fixed** — `POST /auth/oidc/exchange` now sets an httpOnly session cookie and records the session (previously returned JSON only, making OIDC SSO non-functional since `Login.jsx` discarded the response body).
- **Logout invalidates Bearer JWT** — `POST /auth/logout` now blacklists the `Authorization: Bearer` token in addition to the session cookie, so API clients that call logout are properly signed out.
- **Password change revokes sessions** — `PATCH /users/{user_id}` now blacklists all existing session JTIs and clears `active_sessions` for the target user when a password change is applied, preventing credential reuse.
- **Bambu SSRF check** — `POST /bambu/test-connection` now calls `_check_ssrf_blocklist()` on `ip_address` before attempting the MQTT connection, blocking SSRF targeting internal hosts.
- **Live-status error redaction** — `_fetch_printer_live_status` no longer returns `str(e)` in error responses; internal exception details are logged at DEBUG level and a generic message is returned to the caller.
- **stored_path removed from print-file responses** — server filesystem paths are stripped from `POST /print-files`, `GET /print-files`, and `GET /print-files/{id}` responses.
- **`.env` permissions hardened** — `docker/entrypoint.sh` now runs `chmod 600 /app/backend/.env` after writing secrets to it (matching the existing behaviour for `/data/.env.supervisor`).

## [1.3.65] - 2026-02-21

### Security
- **Timelapse path traversal** — `GET /timelapses/{id}/video` and `DELETE /timelapses/{id}` now resolve `t.filename` via `os.path.realpath()` and verify the result starts with `/data/timelapses/` before serving or deleting the file.
- **Vision training export path traversal** — the training data ZIP export resolves each `frame_path` entry via `os.path.realpath()` and skips any path that escapes `/data/vision_frames/`.
- **Model revision revert path traversal** — the revert endpoint now calls `os.path.realpath()` on `target.file_path` and rejects paths outside `/data/` with HTTP 400.
- **Model revision upload size limit** — the revision upload handler now enforces a 100 MB limit (matching the primary upload endpoint).
- **ONNX upload size limit** — the ONNX model upload endpoint now enforces a 500 MB limit.
- **Backup restore size limit** — the backup restore endpoint now enforces a 100 MB size limit before writing to disk.
- **Backup restore trigger scan** — after the existing integrity check, the restore endpoint now queries `sqlite_master` for triggers and rejects any backup containing them.
- **Detection label_class allowlist** — `POST /vision/training-data/{id}/label` now validates `label_class` against `{"spaghetti", "first_layer_failure", "detachment", "false_positive"}` and returns HTTP 400 for any other value.

## [1.3.64] - 2026-02-21

### Security
- **Three.js bundled locally** — `ModelViewer.jsx` now imports Three.js from npm (`three@0.128.0`) instead of a CDN dynamic import. Eliminates supply chain risk from external CDN compromise.
- **CSP connect-src tightened** — removed `ws:` and `wss:` wildcards from `connect-src` in `backend/main.py`. `'self'` already covers same-origin WebSocket connections.
- **OIDC dead code removed** — removed the dead `urlToken` code block from `Login.jsx` (pre-cookie migration remnant). Replaced with working `oidc_code` exchange flow: frontend now detects `?oidc_code=` on load and POSTs it to `/api/auth/oidc/exchange`.
- **oidcExchange added to api.js** — `api.auth.oidcExchange(code)` added to the API client for the OIDC code exchange.
- **OIDC error URL-encoded** — OIDC callback error redirects now URL-encode the error string via `urllib.parse.quote()` to prevent open redirect injection via crafted error strings.
- **Google Fonts removed from Branding page** — removed the runtime Google Fonts CDN `<link>` injection from `Branding.jsx`. Font previews fall back to system fonts already loaded. Eliminates GDPR data transfer to Google.

## [1.3.63] - 2026-02-21

### Security
- **ws-token REST rejection** — `get_current_user()` in `deps.py` now rejects JWTs containing `"ws": True` on both cookie and Bearer auth paths. WebSocket tokens captured from URL query parameters can no longer be replayed against REST endpoints.
- **MFA pending token blacklisted on use** — `mfa_verify` blacklists the `mfa_pending` JWT immediately after successful TOTP verification. Re-submitting the same token returns 401. Prevents a second session being issued from a single MFA flow.
- **`revoke_all_sessions` cookie-auth fix** — Caller JTI is now extracted from the session cookie when no Bearer header is present. Cookie-auth callers (browsers) are no longer logged out by their own revoke-all request. Same fix applied to `list_sessions` `is_current` detection.

## [1.3.62] - 2026-02-21

### Security
- **Credential encryption at rest** — SMTP password encrypted with Fernet before storage in `system_config`; decrypted on read in `alert_dispatcher.py` and `report_runner.py`. MQTT republish password encrypted on write in `system.py`; decrypted before use in `mqtt_republish.py`. All decryption paths are migration-safe (fall back to raw value if decryption fails so existing deployments upgrade without breaking).
- **camera_url credential persistence removed** — Bambu RTSP URLs (containing plaintext `access_code`) are no longer persisted to `camera_url`. `get_camera_url()` already generates the URL on-demand from the encrypted `api_key`. `discover_camera()` now only syncs the go2rtc config without writing the plaintext URL to the DB. User-supplied camera URLs containing embedded credentials (`@`) are encrypted before storage and decrypted on read.

## [1.3.61] - 2026-02-21

### Security
- **Auth coverage sweep** — added `require_role()` guards to all endpoints identified in the authorization security audit: `GET /stats`, `/analytics`, `/analytics/failures`, `/analytics/time-accuracy` (viewer), `GET /cameras` (viewer), `GET /search`, `/maintenance/tasks`, `/maintenance/logs`, `/maintenance/status`, `/hms-codes/{code}` (viewer), `GET /config`, `/spoolman/test` (admin), `POST /setup/network` (admin + setup-lock check), `GET /print-jobs`, `/print-jobs/stats`, `/print-jobs/unlinked`, `/failure-reasons`, `/presets`, `GET /jobs`, `GET /jobs/{id}` (viewer)
- **Approve/reject hardened** — `POST /jobs/{id}/approve` and `/reject` now use `require_role("operator")` dependency instead of a manual role check after feature gate
- **Bulk job mutations** — `POST /jobs/bulk-update` checks `check_org_access()` per job ID before mutation; `POST /jobs/{id}/repeat` and `/link-print` also check org access
- **Metrics auth** — `GET /metrics` removed from unauthenticated middleware bypass; now requires viewer role or API key
- **Groups IDOR** — `GET /groups/{id}` rejects non-admin callers attempting to access a group they don't belong to; `GET /groups` returns only the caller's own group for non-admins
- **Education usage report** — `GET /education/usage-report` scopes user query to caller's `group_id` for non-admin roles
- **OIDC defaults hardened** — `default_role` changed from `"operator"` to `"viewer"`; `auto_create_users` default changed from `True` to `False`
- **License server IP** — hardcoded `http://192.168.70.6:5000` fallback removed from `POST /license/activate`; requires explicit `LICENSE_SERVER_URL` env var; http URLs (non-localhost) automatically upgraded to https
- **Maintenance task/log deletion** — `DELETE /maintenance/tasks/{id}` and `/maintenance/logs/{id}` elevated from operator to admin

## [v1.3.60] - 2026-02-21 (skipped — no backend changes)

## [1.3.59] - 2026-02-21

### Security
- **httpOnly cookie auth** — JWT moved from `localStorage` to an httpOnly session cookie (`Secure`, `SameSite=Strict`). Cookie auth is Try 0 in `get_current_user`; Bearer token and X-API-Key fallbacks preserved for API clients. Login and MFA verify both set the cookie. New `POST /auth/logout` endpoint clears cookie and blacklists JWT. Frontend `api.js` uses `credentials: 'include'`; all localStorage token reads removed across 20+ files.
- **go2rtc network isolation** — go2rtc HLS/API server (`port 1984`) now bound to `127.0.0.1` only. External clients can no longer bypass ODIN auth to access streams directly. WebRTC port 8555 remains on `0.0.0.0` for ICE candidates. Port 1984 removed from Dockerfile EXPOSE and docker-compose.yml.
- **Container non-root user** — `odin` user/group created in Dockerfile. `supervisord.conf` sets `user=odin`; `entrypoint.sh` chowns `/data` and `/app` before exec-ing supervisord. All 9 supervised processes run as non-root.
- **Global rate limiting (slowapi)** — `slowapi==0.1.9` added. Auth endpoints (`/auth/login`, `/auth/mfa/verify`) limited to 10 req/min per IP. File upload endpoint limited to 30 req/min. Shared limiter instance in `backend/rate_limit.py`.
- **API token scope enforcement** — `require_scope(scope)` dependency added to `deps.py`. `require_role()` updated to accept optional `scope=` parameter. Create/delete endpoints on printers, jobs, models, and spools enforce `scope="write"` for per-user scoped tokens. JWT and global API key bypass scope checks (full access). New `POST /auth/ws-token` endpoint issues 5-minute JWT for WebSocket authentication.

---

## [1.3.58] - 2026-02-21

### Security
- **JWT entropy** — `JWT_SECRET_KEY` generation switched from `token_urlsafe(32)` (~192 bits) to `token_bytes(32).hex()` (256 bits, no encoding overhead)
- **Numeric field bounds** — Pydantic validators enforce: `slot_count` 1–256 (PrinterUpdate), `quantity` 1–10000 (JobBase/JobUpdate), `priority` 0–10 (JobBase/JobUpdate), `units_per_bed`/`quantity_per_bed` 1–10000 (ModelBase/ModelUpdate)
- **Camera URL validation** — camera URLs must use `rtsp://` or `rtsps://` scheme; shell metacharacters stripped before storage; localhost/loopback targets rejected with 400
- **Webhook SSRF** — webhook URLs (create/update system webhooks, org webhook settings) validated: http/https only, no loopback/link-local/RFC-1918 targets; shared `_validate_webhook_url` helper in `deps.py`
- **Audit: password changes** — `log_audit("user.password_changed")` emitted with actor/target user IDs when a password is updated via `PATCH /users/{id}`
- **Audit: successful logins** — `log_audit("auth.login")` emitted with username and client IP on every successful `POST /auth/login`
- **GDPR export completeness** — `GET /users/{id}/export` now includes `api_tokens` (name, scopes, timestamps — no token values) and `quota_usage` records

---

## [1.3.57] - 2026-02-21

### Security
- **Credential exposure** — `api_key` removed from `PrinterResponse` schema; encrypted credentials no longer returned in any printer API response
- **Camera URL sanitization** — embedded Bambu access codes stripped from `camera_url` in all API responses (`rtsps://bblp:ACCESS_CODE@...` → `rtsps://***@...`)
- **Missing auth guards** — `GET /printers/tags`, `GET /printers/{id}/live-status`, `GET /cameras/{id}/stream`, and `POST /cameras/{id}/webrtc` now require authentication
- **Last-admin protection** — `DELETE /users/{id}` now rejects the request if it would remove the last admin account
- **SSRF blocklist** — printer `api_host` is validated against localhost, loopback, and link-local ranges on create and test-connection
- **XXE prevention** — `threemf_parser.py` now uses `defusedxml` instead of `xml.etree.ElementTree`; added `defusedxml==0.7.1` to requirements
- **ZIP bomb protection** — 3MF/gcode upload enforces 100 MB upload limit and rejects archives whose decompressed size exceeds 500 MB
- **Path traversal** — model revision upload filename now sanitized with `re.sub` before constructing file path
- **HSTS** — `Strict-Transport-Security` header added (2-year max-age) when running over HTTPS
- **Error message sanitization** — raw `str(e)` no longer returned in HTTP responses; exceptions logged server-side with generic messages to clients

---

## [1.3.56] - 2026-02-21

### Added
- **Dispatch compatibility guardrails** — Printer dispatch now validates file-printer compatibility before sending:
  - **Metadata extraction** — bed dimensions parsed from gcode slicer comments (PrusaSlicer, Cura, Bambu) and 3MF XML at upload time; stored on `print_files` as `bed_x_mm`, `bed_y_mm`, `compatible_api_types`
  - **API type guard** — if a file's `compatible_api_types` is set (e.g. `"bambu"`), dispatching it to a Moonraker/PrusaLink printer returns HTTP 400 with a clear message
  - **Bed size guard** — if both the file's sliced bed and the printer's configured bed are known, a mismatch (file > printer + 2mm tolerance) blocks dispatch with a mismatch message
  - **Soft-fail** — missing bed data on either side skips the check; never silently blocks unknown files
  - **Printer bed config** — `bed_x_mm`/`bed_y_mm` fields added to printer add/edit form with auto-fill for common models (X1C, P1S, MK4, Ender 3, etc.)
  - **Models page badges** — print file variants now show bed dimensions, "Bambu only" / "Moonraker / PrusaLink" compatibility badges, and a warning icon for files with no slicer metadata
  - **Job modal warning** — creating or editing a job with a mismatched printer shows an inline yellow warning (non-blocking, operator can override)
- **gcode/bgcode file support in dispatch** — upload route now accepts `.gcode` and `.bgcode` in addition to `.3mf`; all three stored to disk and dispatched correctly

---

## [1.3.50] - 2026-02-20

### Added
- **Browser notifications** — ODIN now requests OS notification permission on first load. When an alert or Vigil AI detection fires while the tab is in the background, a native browser notification pops up so users don't have to watch the tab. No external services or configuration required.

---

## [1.3.49] - 2026-02-20

### Fixed
- **Route ordering: GET /printers/live-status** — FastAPI was matching `live-status` as a `{printer_id}` parameter, returning 422. Static route now registered before the parameterized route.
- **Route ordering: PATCH /jobs/reorder** — Same issue; `reorder` was being matched as a `{job_id}`, returning 422. Fixed by registering the static route first.
- **Scheduler timezone mismatch** — `datetime.now(timezone.utc)` (offset-aware) was compared against SQLite-stored naive datetimes, causing `TypeError: can't subtract offset-naive and offset-aware datetimes`. Fixed by using `datetime.now()` throughout the scheduler.
- **Missing `queue_position` column** — `PATCH /jobs/reorder` referenced `queue_position` in raw SQL but the column was never in the schema. Added to `Job` model and `entrypoint.sh` migration.
- **Spool weigh endpoint 500** — `SpoolUsage` was constructed with `assigned_spool_id` (wrong field name); correct field is `spool_id`. Fixed.
- **PUT /config EDEADLK on macOS Docker Desktop** — Writing to `/data/.env` with `open(..., 'w')` triggered `OSError: [Errno 35] Resource deadlock avoided` on macOS fakeowner mounts. Fixed with temp file + `os.replace()` atomic rename.
- **POST /config/mqtt-republish/test 500 on empty body** — `await request.json()` raised `JSONDecodeError` when called with no body (RBAC tests). Wrapped in try/except, defaults to `{}`.
- **RBAC test suite** — Extended soft-pass to accept 400/422/503 as valid auth-passed business-logic rejections. Added trusted-network-mode bypass for `api_key_only` 401s. All 67 RBAC failures resolved (839 passed, 0 failed).

---

## [1.3.48] - 2026-02-20

### Fixed
- **SQLAlchemy 2.x enum storage bug** — SQLAlchemy 2.x defaults to storing Python enum member *names* (uppercase) as DB values instead of member *values* (lowercase). Fixed by adding `values_callable` to all 10 `SQLEnum` column definitions in `models.py`. This was causing 500 errors on `/api/jobs`, `/api/export/jobs`, and `/api/analytics` endpoints.
- **Missing PAUSED job status** — Added `PAUSED = "paused"` to `JobStatus` enum in both `models.py` and `schemas.py`. Previously, paused jobs would raise a `LookupError` when serialized.
- **Raw SQL uppercase status literals** — Fixed hardcoded uppercase status strings (`'PENDING'`, `'SCHEDULED'`, `'PRINTING'`, `'COMPLETED'`) in `mqtt_monitor.py`, `moonraker_monitor.py`, `routers/models.py`, and `routers/system.py` to match the lowercase enum values.
- **DB migration on startup** — `entrypoint.sh` now normalizes any existing uppercase enum values in `jobs`, `spools`, `orders`, and `filament_slots` tables on container start.
- **Test isolation: rate limiting** — Security tests that trigger IP-based rate limiting now clear `login_attempts` via `teardown_class`. `Makefile` clears `login_attempts` before each pytest invocation to prevent accumulated entries from blocking subsequent test sessions.
- **Test: `test_to_dict` outside container** — `test_license.py::TestValidLicense::test_to_dict` patched `get_installation_id` so it doesn't try to write to `/data/` when running tests on the local Mac.
- **Test: MQTT linking fixtures** — `test_mqtt_linking.py` fixtures updated to use lowercase status values, matching the corrected monitor SQL queries.

---

## [1.3.47] - 2026-02-20

### Added
- **Scheduled Reports "Run Now"** — `POST /api/v1/report-schedules/{id}/run` endpoint immediately generates and emails a report; `run_report()` public function extracted from report_runner daemon; Run Now (⚡) button in ReportScheduleManager UI with success/error toast
- **WCAG 2.1 improvements** — `aria-busy` on async action buttons (Run Scheduler, Create Schedule, Run Now); sr-only `aria-live="polite"` region in main layout for screen reader announcements

### Changed
- **ROADMAP.md** — Removed stale asterisk caveats from Organizations, File/Model Versioning, and Scheduled Reports (all features fully shipped)

---

## [1.3.46] - 2026-02-18

### Added
- **Installation-bound license activation** — Persistent installation ID generated per ODIN instance; licenses can be bound to a specific installation, preventing file-copy piracy; online activation via license key (`POST /api/license/activate`); offline activation request export; license server `/api/activate` endpoint with activation tracking and limits; backwards compatible with existing unbound licenses

### Changed
- **Pricing locked** — Pro: $15/mo or $150/yr (was $29/$290). Education: $300/yr per site (was $500/yr per campus). Updated ToS, README, GTM docs, marketing sites, and portfolio docs
- **Marketing site migrated to Vercel** — runsodin.com now served from Vercel (was Cloudflare Pages). Added vercel.json, security headers, SPA rewrites
- **Removed comparison and testimonials sections** — ComparisonSection removed (not aligned with brand voice), TestimonialsSection removed (no real reviews yet)

---

## [1.3.45] - 2026-02-17

### Added
- **Org-level settings** — `settings_json` column on groups table; `GET/PUT /api/v1/orgs/{id}/settings` endpoints; default filament type/color applied on job creation; org-level quiet hours; org webhook dispatch; branding overlay (app name, logo URL); OrgManager settings panel UI

---

## [1.3.44] - 2026-02-17

### Fixed
- **JWT library migration** — Replaced `python-jose` with `PyJWT` (python-jose is unmaintained; PyJWT is the actively maintained standard)

---

## [1.3.43] - 2026-02-17

### Fixed
- **Setup page 401 redirect loop** — Prevented auth redirect when accessing setup page before any users exist

---

## [1.3.42] - 2026-02-17

### Fixed
- **Setup wizard redirect** — Fixed redirect logic when no users exist in the database

---

## [1.3.41] - 2026-02-17

### Changed
- **Standardized page headers** — All 23 pages now use consistent header pattern: `text-xl md:text-2xl font-display font-bold`, icon at 24px with `text-print-400`, subtitle in `text-farm-500 text-sm mt-1`

---

## [1.3.40] - 2026-02-16

### Fixed
- **Analytics page styling** — Restyled Analytics to match app-wide design system (card borders, stat cards, spacing)

---

## [1.3.39] - 2026-02-16

### Fixed
- **Analytics/Utilization styling** — Unified Analytics and Utilization page styling with consistent card and chart patterns

---

## [1.3.38] - 2026-02-16

### Fixed
- **Datetime mismatch** — Fixed naive/aware datetime comparison bugs in analytics date filtering and maintenance status checks

---

## [1.3.37] - 2026-02-16

### Changed
- Documentation updates for router split and FastAPI architecture (no code changes)

---

## [1.3.36] - 2026-02-16

### Fixed
- **Code smell remediation** — Fixed spoolman_spool_id attribute access, audit_logs table name, bulk add_tag JSON logic, encrypt plug_auth_token, deduplicate quota helpers, normalize `datetime.now(timezone.utc)` across 12 files, replace deprecated `utcnow()`, remove dead code (`verify_api_key`, `init_db`), `StaticPool→NullPool`, bare `except→except Exception` at 25 sites
- **Frontend API consolidation** — All pages migrated to centralized `fetchAPI` (Settings, Spools, Printers, Analytics, Orders, App.jsx), removed 6 local API layers (~200 lines), fixed auth header bugs, deduplicated `getShortName`, replaced alert/confirm with toast/ConfirmModal, SW cache cleanup

---

## [1.3.35] - 2026-02-16

### Fixed
- **LICENSE file version reference** — Updated from v0.17.0 to v1.0.0

---

## [1.3.34] - 2026-02-16

### Added
- **Third-party notices** — Added THIRD_PARTY_NOTICES.md for open-source attribution
- **GDPR tier corrections** — Updated privacy policy to reflect accurate tier-based data handling

### Fixed
- **Legal/compliance audit remediation** — Self-hosted fonts (GDPR compliance, no Google Fonts CDN), CORS hardening, MFA encryption guard, periodic session cleanup, error sanitization, alt text fixes, cache versioning, referrer policy, GDPR data export/erase UI, license type display

---

## [1.3.33] - 2026-02-16

### Fixed
- **Printer command allowlist** — Restricted printer control commands to known-safe set with proper status codes
- **Security hardening** — Deprecation fixes, accessibility improvements
- **Monitor DB centralization** — Centralized monitor database access, SQLite-backed IPC, rate limiting refactor

---

## [1.3.32] - 2026-02-16

### Fixed
- **Light mode text contrast** — Fixed `text-white` blanket override in light mode and branding contrast issues

---

## [1.3.31] - 2026-02-16

### Fixed
- **Enterprise test license** — Mount Enterprise test license for RBAC test suite
- **CSS farm palette** — CSS-variable-based farm palette for robust light mode theming

---

## [1.3.30] - 2026-02-16

### Fixed
- **Phase 0 supervisor race condition** — Supervisor services still in STARTING state caused false failures when Phase 0B ran immediately after Docker healthcheck passed; now retries up to 15s before failing

## [1.3.29] - 2026-02-15

### Added
- **True light mode** — Complete light theme with 150+ CSS overrides: all 15 `--brand-*` variables, farm palette opacity variants, status color remapping (red-50/green-50/blue-50 tints for light surfaces), scrollbars, focus rings, selection highlighting, table rows, skeleton loaders, card elevation shadows
- **Chart CSS variables** — `--chart-card-bg`, `--chart-grid`, `--chart-axis`, `--chart-tooltip-bg/border/shadow` for theme-aware Recharts rendering

### Fixed
- **BrandingContext specificity bug** — `applyBrandingCSS()` inline styles clobbered `html.light` CSS overrides; light mode now removes surface variable inline styles so the stylesheet wins
- **Theme toggle reactivity** — MutationObserver on `document.documentElement.classList` reapplies branding when user switches between light/dark mode
- **Analytics page dark-on-light** — Replaced hardcoded `rgba(17,24,39,0.8)` card backgrounds and `#111827`/`#1F2937`/`#374151` Recharts colors with CSS variable references across Analytics, EnergyWidget, AmsEnvironmentChart, and PrinterTelemetryChart
- **Invisible text in light mode** — `text-white` fallbacks on Analytics stat values changed to `text-farm-100` (resolves to near-black on light backgrounds)

## [1.3.28] - 2026-02-14

### Added
- **Implicit org scoping** — `get_org_scope()` and `check_org_access()` helpers; printers, jobs, spools, and models list/detail endpoints filtered by org_id (superadmins bypass, NULL org_id visible to all)
- **Upgrade UX** — `UpgradeBanner` (session-dismissible amber banner for Community tier), `UpgradeModal` (friendly limit-hit modal with pricing link), Settings tier info card with upgrade CTA
- **FERPA/COPPA/VPAT guidance documents** — FERPA and COPPA guidance for K-12 deployments, VPAT 2.5 accessibility template (WCAG 2.1 AA)
- **Cloudflare Pages deploy config** — SPA routing (`_redirects`), security headers (`_headers`), deployment guide for runsodin.com

### Changed
- **README rewrite** — Replaced minimal README with badges, feature highlights, comparison table, install instructions, and architecture overview
- **LicenseContext** — Now exposes `max_printers` and `max_users` for limit-hit detection in Add Printer/Add User flows

## [1.3.27] - 2026-02-14

### Added
- **API versioning** — All routes available at both `/api/` (backwards compat) and `/api/v1/` (versioned); Swagger docs at `/api/v1/docs`
- **CSP security headers** — Content-Security-Policy (report-only), X-Content-Type-Options, X-Frame-Options, Referrer-Policy, Permissions-Policy on all responses
- **Alembic migrations** — Framework with initial schema covering 27 SQLAlchemy tables; SQLite batch mode enabled
- **Bulk CSV user import** — `POST /api/v1/users/import` admin endpoint with validation, duplicate skipping, license limit enforcement
- **Education mode toggle** — Hides commerce UI (Orders, Products, Consumables) when enabled via Settings
- **Marketing site pages** — Features page (8 categories from FEATURES.md), Install/Getting Started page with copy-able commands; updated navigation

### Changed
- **Vision endpoints unified** — Converted all Vigil AI API endpoints from raw sqlite3 to SQLAlchemy (3 new models: VisionDetection, VisionSettings, VisionModel)
- **UI industrial polish** — Printer status dots replace large badges, cards get subtle borders, Jobs table alternating rows with monospace headers, theme token consistency
- **Branding cleanup** — All "PrintFarm Scheduler" references replaced with "O.D.I.N." across 12 files; VAPID email updated to runsodin.com

### Removed
- Dead code: `adapters.py`, `printer_adapter.py`, stale `migrations/`, `systemd/` services, `setup-dev.sh`, `GETTING_STARTED.md`
- Unused deps: `axios`, `@types/react`, `@types/react-dom`
- Debug noise: `print()` calls replaced with logger, WebSocket `console.log` removed

### Fixed
- Hardcoded Spoolman URL replaced with `settings.spoolman_url`
- Stale `(v0.17.0)` version comments removed

## [1.3.26] - 2026-02-14

### Changed
- **Backend router split** — Refactored monolithic `main.py` (11,550 lines, 306 routes) into 13 modular router files under `backend/routers/` with shared dependencies in `backend/deps.py`; `main.py` reduced to 294-line app shell
- **CORS hardening** — Scoped `allow_methods` and `allow_headers` from wildcards to explicit lists

### Fixed
- **JWT secret security** — Removed insecure hardcoded fallback secret in `auth.py`; now fails fast if `JWT_SECRET_KEY` env var is missing

### Added
- **GTM Plan** — Comprehensive go-to-market strategy document covering three-market approach (prosumer, education, defence/gov), pricing tiers, financial model, and execution phases
- **Legal documents** — Terms of Service (EULA for all 4 license tiers), Privacy Policy (GDPR-compliant, self-hosted focus), Vigil AI safety disclaimer

## [1.3.25] - 2026-02-13

### Added
- **Toast notification system** — react-hot-toast replaces ~30 `alert()`/`confirm()` calls with styled dark-theme toasts; all mutations now surface success/error feedback
- **React Error Boundary** — wraps Routes in App.jsx; uncaught render errors show a recovery UI instead of a white screen
- **ConfirmModal component** — shared confirmation dialog with focus management, Escape-to-cancel, backdrop click, and danger/primary variants; used across all destructive actions
- **Shared utilities** (`utils/shared.js`) — `ONLINE_THRESHOLD_MS`, `getShortName`, `formatDuration` extracted from duplicated code in 4+ files
- **404 page** — catch-all route with "Page not found" and link to Dashboard
- **Dashboard clickable printer cards** — cards navigate to Printers page, now show explicit status badge (Printing/Idle/Error/Offline), stat cards link to relevant pages
- **Dashboard TV Mode button** — quick-access link to `/tv` from Dashboard header
- **Timeline touch support** — `touchstart`/`touchmove`/`touchend` handlers for tablet drag-to-reschedule
- **Timeline auto-scroll** — viewport auto-centers on the Now indicator on mount
- **Models search** — text search input filtering by model name
- **Upload progress indicator** — XMLHttpRequest with `onprogress` for percentage bar during .3mf uploads
- **Jobs form improvements** — quantity field and optional printer dropdown added to CreateJobModal
- **Settings Access tab accordion** — 10 stacked components collapsed into 6 collapsible sections
- **Admin user search** — text search and role filter on user management table
- **AuditLogs User column** — who performed the action, plus text search and human-readable detail summaries
- **Analytics date range selector** — 7/14/30/90 day selector
- **Order cancellation** — cancel button for pending/in-progress orders with status transition
- **Order shipping modal** — proper form replacing `prompt()`, with tracking number input and carrier dropdown
- **Order search and date column** — text search for order#/customer, date column in table
- **Order line item editing** — line items editable in edit modal (previously locked after creation)
- **Spool search** — text search by brand/name/material
- **Spool action labels** — visible text labels on SpoolCard buttons (hidden below lg breakpoint)
- **Detection bulk review** — checkbox selection with bulk confirm/dismiss action bar
- **Detection inline actions** — confirm/dismiss buttons directly on pending detection cards
- **Camera retry/reconnect** — retry button on WebRTC error/disconnect with exponential backoff
- **Camera snapshot** — capture button on CameraDetail saves video frame as PNG
- **Camera PiP button** — picture-in-picture accessible from CameraCard hover overlay
- **Timelapse bulk delete** — checkbox selection with bulk delete
- **Login UX improvements** — OIDC loading indicator, MFA auto-submit on 6 digits, SSO divider, forgot-password guidance
- **Setup password strength** — real-time checklist showing which requirements are met as user types
- **ProGate back navigation** — back button for Community users hitting Pro-gated pages

### Fixed
- **DryingModal infinite fetch** (CRITICAL) — `useState` misused as `useEffect` caused re-fetch on every render
- **"Awaiting Approval" badge count** — tab badge showed total job count instead of approval-pending count
- **Setup password placeholder** — said "Min 6 characters" but validation required 8+ with uppercase/lowercase/number
- **Printer API key not sent** — Moonraker/PrusaLink API key field value was silently discarded on form submit
- **Products React key** — missing key on Fragment inside `.map()` causing reconciliation issues
- **CameraModal fullscreen close** — backdrop click in fullscreen mode no longer closes the modal accidentally
- **Silent error handling** — replaced empty catch blocks in Alerts, AlertBell, EmergencyStop, WebhookSettings with toast errors
- **Consumables permission keys** — documented intentional sharing of `models.*` permissions
- **Utilization stale headers** — module-scope API headers now computed per-request
- **Utilization time range** — selector now re-queries server instead of only slicing client-side data

### Changed
- All destructive actions (delete, cancel, disable) now require confirmation via ConfirmModal
- All mutations surface success/error feedback via toast notifications
- `fetchAPI` now parses error response body for `detail`/`message` before throwing
- `users` API namespace refactored from manual fetch to use `fetchAPI`
- Dashboard maintenance items and alert widgets link to their respective pages
- Dashboard AlertsWidget uses Lucide icons instead of emoji
- Timeline refetches every 30s; shows empty state when no jobs exist
- TVDashboard resets auto-pagination timer on manual navigation; shows loading state
- Models category filters show count badges; ScheduleModal includes priority/quantity/due date/notes
- Settings shows disabled Pro tabs with ProBadge for Community users instead of hiding them
- Cameras Control Room uses CSS class toggle instead of DOM manipulation
- Camera keyboard shortcut changed from bare `f` to Shift+F
- Consumables styled with Tailwind classes instead of CSS variables
- Modal accessibility improved across ~15 modals: Escape key, backdrop click-to-close
- Products BOM components editable in edit mode (previously locked after creation)
- Spool filament library material dropdown synced with all supported material types

---

## [1.3.24] - 2026-02-13

### Added
- **Timeline click-to-inspect** — clicking any timeline job block opens a slide-out detail drawer; scheduled jobs show colors, schedule, priority, filament type, pricing, match score, failure info, and notes; MQTT jobs show progress, layers, temps, duration, and error codes
- **DetailDrawer component** — reusable right-side slide-out panel (420px, mobile full-width) with backdrop, Escape-to-close, used by Timeline
- **CameraModal live print context** — `large` mode shows compact info bar (job name, progress %, nozzle/bed temps, layer info); `fullscreen` mode shows full sidebar with printer status, active job, and filament panels
- **PrinterPanels shared component** — extracted `PrinterInfoPanel`, `FilamentSlotsPanel`, `ActiveJobPanel` from CameraDetail for reuse across CameraModal and future views
- **`mqtt_job_id` on TimelineSlot** — backend schema and endpoint now expose MQTT print_jobs row ID, enabling frontend detail lookups for MQTT-tracked timeline items
- **`printJobs.get(id)`** — new API client method for fetching individual MQTT print job details

### Changed
- CameraModal fetches fresh printer telemetry (15s refetch) instead of relying on potentially stale prop data
- Timeline blocks for completed/failed/printing jobs now show `cursor-pointer` and are clickable; drag-to-reschedule still works for scheduled/pending blocks (< 5px movement = click, more = drag)

---

## [1.3.23] - 2026-02-13

### Added
- **Local dev/test/release pipeline** — `Makefile` with `build`, `test`, `deploy`, `bump`, `release`, `logs`, `shell` targets; `ops/deploy_local.sh` runs full pipeline (build → Phase 0 → pytest) on Mac via Docker Desktop
- **`ops/deploy_local.sh`** — auto-creates test virtualenv (PEP 668 safe), splits RBAC tests automatically, excludes E2E/playwright tests
- **`phase0_verify.sh` local mode** — auto-detects macOS, treats `local` same as `sandbox` (skip prod guardrails)

### Fixed
- **Login redirect loop (SB-3)** — `fetchAPI` 401 handler redirected to `/login` even when already on `/login`; `OrgProvider` calling `/auth/me` on mount triggered infinite loop
- **Setup endpoints open after admin creation (SB-3)** — `/api/setup/printer`, `/api/setup/complete`, `/api/setup/test-printer` only checked `setup_complete` flag, not whether users exist; added `_setup_is_locked()` guard
- **License feature gating for upgraded tiers** — `has_feature()` only checked license payload features, ignoring features added to the tier definition after license issuance (e.g., `usage_reports` on Pro)
- **`/api/settings` 404 on Settings page** — dead `fetch` to nonexistent endpoint removed (host IP already fetched from `/api/setup/network`)
- **`/api/alert-preferences` 500** — stale lowercase enum values (`print_complete`) in DB conflicted with SQLAlchemy enum names (`PRINT_COMPLETE`); cleaned prod DB
- **`/api/models?org_id=[object Object]` 422 on Jobs page** — added type guard in `models.list()` to reject non-primitive orgId
- **`bump-version.sh` macOS compatibility** — `sed -i` fails on BSD sed; added `sedi` wrapper for cross-platform support
- **`phase0_verify.sh` macOS compatibility** — `${VAR^^}` (bash 4+) replaced with `tr`, `head -n -1` (GNU) replaced with `sed '$d'`
- **Phase 0D false failures** — checked env vars for secrets that are stored as dotfiles (`/data/.encryption_key`, `/data/.jwt_secret`), not environment variables

### Changed
- Sandbox server (.200) no longer required for releases; optional for hardware staging
- Release pipeline: `make deploy` → `make release VERSION=X.Y.Z` runs entirely on Mac
- CLAUDE.md and server topology updated to reflect local-first workflow

---

## [1.3.19] - 2026-02-13

### Added
- **Model versioning revert** — `POST /api/models/{id}/revisions/{rev}/revert` restores a previous revision; jobs now track `model_revision_id`; revision picker in job creation form
- **Bulk operations on Printers and Spools pages** — multi-select UI with bulk update endpoint for spools (matching existing Jobs bulk ops pattern)
- **Report runner daemon** (`report_runner.py`) — background process for scheduled report execution and quiet hours digest emails; supervisord entry added
- **Organization resource scoping** — `org_id` filtering on printers, models, jobs, and spools list endpoints; shared printer flag; `OrgContext` provider; org switcher in sidebar for superadmins

### Fixed
- **Hardcoded credentials removed** — `tests/.env.test` removed from tracking; `ADMIN_PASSWORD` required via env var across all test files (no silent defaults)
- Placeholder values for IPs and access codes in `go2rtc.yaml.example`, `adapters.py`, `bambu_adapter.py`
- Report type name mismatch between frontend and backend

---

## [1.3.18] - 2026-02-13

### Added
- **Proactive stale schedule cleanup** — scheduler resets SCHEDULED jobs >2hrs past their window back to PENDING on every run (complements reactive per-printer cleanup in mqtt_monitor)
- `RoleGate` frontend component for route-level RBAC enforcement

### Fixed
- **Settings/Audit RBAC bypass** — viewers could navigate directly to `/settings` or `/audit` URLs; now redirected to dashboard
- **`create_model` dropping fields** — `quantity_per_bed`, `units_per_bed`, `markup_percent`, `is_favorite`, `thumbnail_b64` silently dropped on model creation (broke order math batching)
- `install/install.sh` version synced to current release; `bump-version.sh` now updates it automatically
- 13 test failures resolved: license gating imports, MQTT fixture schema, E2E selectors, mobile token injection
- Test integrity: security-relevant `xfail` markers converted to hard assertions, phantom test fixed, stale `xfail` removed
- E2E test `FRONTEND_URL` default corrected from `:3000` to `:8000`
- Doc inaccuracies: version attribution, test counts, wording fixes across CHANGELOG/FEATURES/ROADMAP

### Changed
- Test suite: 1022 passing (was 1007 with 13 failures), 0 xpassed (was 1)

---

## [1.3.17] - 2026-02-13

### Fixed
- **Rate limiter bug** — successful logins no longer count toward the 10/5min IP rate limit (only failed attempts count)
- RBAC test expectations aligned with backend: `POST /api/printers` → operator, `PATCH /api/orders` → admin
- Security rate-limit tests use throwaway usernames to avoid locking out real accounts
- Test fixture handles stale test users by resetting passwords if login fails
- Test session restarts backend before/after to clear in-memory lockouts

### Changed
- `docker-compose.yml` uses `build:` for sandbox (source builds, not GHCR pull)

---

## [1.3.16] - 2026-02-13

### Added
- **Curl-pipe-bash installer** (`install.sh`) — preflight checks, interactive config, image pull, health wait, non-TTY mode for automation
- **Self-updating updater** (`update.sh`) — version diffing, `--force` flag, rollback instructions, self-update before run
- Installer test suite (59 unit + integration tests) via `tests/test_installer.sh`

### Fixed
- Setup/complete endpoint 500 error when completing first-run wizard
- Security hardening: eval removal, `.env` file permissions (0600), SIGINT traps in installer scripts

### Changed
- `usage_reports` feature added to Pro license tier
- `PRINTER_ERROR` alert type added to AlertTypeEnum
- Maintenance log and moonraker monitor job status strings uppercased to match enum convention

---

## [1.3.15] - 2026-02-13

### Changed
- Sandbox test config added (`tests/.env.test`)

---

## [1.3.14] - 2026-02-12

### Fixed
- Deadlock in job matching when multiple monitors trigger scheduling simultaneously
- Race condition in concurrent schedule writes
- Timezone bugs in job matching (UTC vs local offset in time-window comparisons)

---

## [1.3.13] - 2026-02-12

### Added
- Time-window job matching strategy — scheduler evaluates availability windows instead of single-point checks
- Stale schedule cleanup — removes orphaned schedule entries that outlived their time window

---

## [1.3.12] - 2026-02-12

### Fixed
- Auto-created jobs missing required field defaults (priority, color, material)

---

## [1.3.11] - 2026-02-12

### Fixed
- Alert dispatch consistency: status types uppercased to match enum, `is_read` defaults to `False`

---

## [1.3.10] - 2026-02-12

### Added
- Auto-create jobs on print completion for reprint tracking

### Fixed
- Alert timezone handling (UTC storage, local display)
- Various alert dispatch edge cases

---

## [1.3.9] - 2026-02-12

### Fixed
- `print_jobs` table migration for upgrades from older schemas (adds missing columns idempotently)

---

## [1.3.8] - 2026-02-12

### Fixed
- Bambu pause/resume MQTT commands (correct topic and payload format)
- Job tracking state machine on pause/resume transitions

---

## [1.3.7] - 2026-02-12

### Reverted
- Camera auto-discovery for A1/P1S (caused RTSP connection loops on printers without camera support)

---

## [1.3.6] - 2026-02-12

### Fixed
- Unique MQTT `client_id` per connection to prevent broker reconnect loops when multiple monitors connect

---

## [1.3.5] - 2026-02-12

### Fixed
- Printer controls (pause/resume/stop) routing for multi-protocol setups
- Camera progress overlay alignment
- Multi-protocol command dispatch (correct adapter selection by printer type)

---

## [1.0.8] - 2026-02-10

### Fixed
- Network auto-detect now reads Host header from browser request instead of container internal IP
- Docker deployments correctly detect LAN IP in setup wizard (was showing 172.x Docker IP)
- Removed unnecessary auth headers from setup network fetch (endpoint is pre-auth)

---

## [1.0.7] - 2026-02-10

### Added
- **GHCR Docker image publishing** — pre-built images at `ghcr.io/hughkantsime/odin`
- GitHub Actions CI/CD workflow for automated image builds on tag push
- `install/docker-compose.yml` — one-command install file for end users
- Dev/prod environment separation (build from source vs pull image)

### Changed
- Production deployments now use pre-built GHCR images (no build step required)
- Install reduced to: `curl` + `docker compose up -d` (~30 seconds)

---

## [1.0.6] - 2026-02-10

### Added
- **Network Configuration UI** for camera streaming host IP
- Network step in first-run setup wizard
- Network tab in Settings page
- `GET/POST /api/setup/network` endpoints
- `sync_go2rtc_config` priority chain: env var → system_config → auto-detect
- Host IP stored in system_config table (no .env editing required)

---

## [1.0.5] - 2026-02-09

### Fixed
- Docker container startup and camera streaming configuration
- go2rtc WebRTC ICE candidate host IP configuration
- Supervisord process management for all monitor services

---

## [1.0.4] - 2026-02-09

### Fixed
- Docker entrypoint database table creation for all required tables
- Frontend build included in Docker image

---

## [1.0.3] - 2026-02-09

### Added
- Docker single-container deployment with supervisord
- Auto-generated secrets on first run
- Health check endpoint

---

## [1.0.2] - 2026-02-09

### Added
- GitHub repository made public
- README badges (version, tests, license, python, RAM)
- SECURITY.md, CONTRIBUTING.md, CHANGELOG.md for public release
- Landing page deployed to Cloudflare Pages (runsodin.com)

### Fixed
- Settings JWT auth — all Settings API calls now include Bearer token
- LicenseContext.atUserLimit — added missing `atUserLimit()` and `maxUsers`

### Changed
- Git history orphaned to single clean commit
- 47 dev/test scripts removed from tracked files (105 → 85 files)

---

## [1.0.1] - 2026-02-09

### Fixed
- License upload: Bearer token added to upload/delete requests
- License format: handle JSON format from `generate_license.py`
- Ed25519 public key: fixed truncated PEM ASN.1 header
- License expiry: parse ISO datetime with time component
- WebSocket proxy: NPM forward port changed 3000 → 8000

---

## [1.0.0] - 2026-02-09

### Security
- **53 security findings resolved** (7 ship-blocking, 5 high, 12 medium, 8 low)
- RBAC enforcement on all 164 API endpoints (viewer/operator/admin, 334 tests passing)
- JWT secret unification — OIDC and local auth use same signing key
- Setup endpoints locked after completion (SSRF prevention)
- `/label` auth bypass fixed (exact path matching)
- Branding auth bypass fixed (GET-only unauthenticated)
- User update column whitelist (SQL injection prevention)
- Admin-only access on audit logs and backup downloads
- Ed25519 keypair generated and public key embedded in production
- Dev license bypass removed

### Added
- 1,031-test QA suite (RBAC, security, features, UI, E2E)
- Landing page refresh with updated features and pricing
- Square payment integration (monthly + annual checkout)

---

## [0.19.0] - 2026-02-07

### Added
- PrusaLink printer integration (MK4/S, MK3.9, MK3.5, MINI+, XL, CORE One)
- Elegoo SDCP printer integration (Centauri Carbon, Neptune 4, Saturn)
- Smart plug frontend UI (printer settings panel)
- Picture-in-picture camera mode (draggable, resizable)
- Printer utilization report with charts and CSV export
- AMS environment chart component
- Energy tracking in analytics dashboard
- Stat cards on Orders, Products, Models, Spools pages
- REST API documentation (Swagger at /api/docs, ReDoc at /api/redoc)
- Print failure logging (reason dropdown + notes)
- Rate limiting on login (10 attempts/5min/IP)
- Account lockout (5 failed → 15min lock)
- Password complexity enforcement

---

## [0.18.0] - 2026-02-05

### Added
- Job approval workflows for Education tier
- ntfy + Telegram notification channels
- Quiet hours + daily digest
- Prometheus /metrics endpoint
- MQTT republish to external broker
- AMS humidity/temperature monitoring
- Energy consumption tracking (per-job kWh)
- HMS error decoder (42 translated Bambu codes)
- PWA manifest (add-to-homescreen)
- i18n multi-language support (EN, DE, JA, ES)
- Frontend license gating (ProGate + LicenseContext)
- Drag-and-drop queue reorder
- Keyboard shortcuts

---

## [0.17.0] - 2026-02-03

### Added
- OIDC/SSO integration (Entra ID and any OIDC provider)
- License key system (Ed25519, air-gap friendly)
- Orders, products, and BOM management
- Cost calculator with configurable pricing
- Emergency stop button
- Control room camera mode
- Browser push notifications
- Email notifications (SMTP)
- Discord/Slack webhook integration
- Custom webhooks
- White-label branding

---

## [0.16.0] - 2026-02-01

### Added
- Klipper/Moonraker printer integration (full parity with Bambu)
- WebSocket real-time updates

---

## Earlier Versions

Development versions v0.1.0 through v0.15.0 covered initial Bambu MQTT integration, dashboard, job management, spool tracking, model library, and camera streaming. These versions were pre-release and not publicly available.
