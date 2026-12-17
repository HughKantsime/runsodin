# Alerts

Under **Settings → Notifications**, choose which alerts appear in the app and which arrive by push or email. Every plan includes browser push. Pro, Education and Enterprise also include email and webhooks. Webhook setup lists the supported destinations and lets you choose which alert types each destination receives.

## Alert delivery

With in-app alerts off, the same alert reaches you by email or push at most once in five minutes.

Set **Spool Low** to the weight at which you want an alert. The default is 100 g. ODIN checks when a print uses filament, an AMS records a measurement, or someone weighs or corrects a spool. This applies to spools loaded on a printer or assigned to a slot. Shared webhooks and MQTT fire once when the weight drops below the lowest threshold among users who can see the spool. Each threshold resets when the weight rises above it by at least 5 g or 5% of the threshold, whichever is larger.

Platform administrators can set **Farm alert quiet hours** in the web app at any screen width. Choose start and end times and whether to send a digest when the window ends. Hours use UTC until you confirm the displayed local time zone. An organization with its own quiet hours uses its own settings.

ODIN holds email, browser push and webhook alerts and checks every minute for digests to send. Changing the time zone, editing the hours or switching quiet hours off releases held alerts once the current quiet hours have ended. Turning off the digest for the farm or organization that held an alert discards that delivery. Alerts held for more than 48 hours expire. In-app alerts stay available, and the Alerts page shows when quiet hours ended. If a settings change releases alerts, the page shows when ODIN first saw that quiet hours were over. Alerts held by the previous version during the quiet hours that are open while you update stay in the app, but recipients who see alerts in the app do not get them in that one email or push digest. Recipients without in-app alerts still get their digest. Quiet hours can also silence native mobile notifications and MQTT alerts. Those channels do not receive a digest.

Turn on **Critical alerts ignore quiet hours** to receive critical alerts immediately and omit them from the digest. The switch starts off. Warning alerts still wait, and in-app alerts remain available throughout the window. Existing urgent database health alerts retain their immediate delivery.

## Print started and Bed cooled

Turn on **Print started** to hear when ODIN sees a print begin. It works for prints sent by ODIN and prints started at the printer. Resuming a print or reconnecting to a running print sends no start alert. Education prints stay private. This alert is off by default. Select it by name for each webhook that should receive it. MQTT does not republish it.

**Bed cooled** is on in the app by default. After a successful print, ODIN checks the bed temperature every 30 seconds for up to two hours, including on Klipper printers connected through Moonraker. It alerts you once the bed drops below the set temperature (40 °C by default). Printers that report no bed temperature send no alert. Starting another print or restarting ODIN ends the wait.

## Camera photos for webhook alerts

Platform administrators can enable **Attach a camera photo to alerts (Experimental)** for installation webhooks. This setting is off by default. Eligible printer alerts send one still image off the server to Discord, Telegram, ntfy or Pushover. Photos are sent only for alerts about a print ODIN is running as an ordinary job on that printer. An alert sent within ten minutes of that print ending (for example Print complete) can also carry a photo; it shows the bed as it is when the alert is sent. Alerts with no job, prints started outside ODIN, class prints, organisation prints and controlled work are text only. ITAR mode disables photos. If a photo upload stalls, the alert is sent as text, up to about 15 seconds later. Turning the setting off stops new photos; an upload already in progress may still complete.

## Printer offline alerts

When an active printer falls silent, its heartbeat expires 90 seconds after last contact. ODIN then waits the configured delay before sending one **Printer offline** alert. With the default 5-minute delay, expect the alert about 6½ minutes after last contact. If a monitor explicitly reports the printer offline sooner, the delay can start sooner. An individual alert names the printer and shows its last contact time. If a print was running at last contact, the alert is critical. The print may still be running while ODIN cannot see it. An idle printer raises a warning.

In **Settings → Notifications**, choose how to receive printer offline alerts. Platform administrators can set the farm-wide **Offline alert delay** to any whole number from 2 to 60 minutes. During quiet hours, critical offline alerts follow the **Critical alerts ignore quiet hours** setting.

A printer on maintenance hold, a deactivated printer, or one that has never reported is skipped. After a server restart, ODIN waits the full delay before sending an alert. Reading or dismissing the alert does not start another one. A new outage can raise an alert after the printer reports again.

### When several printers stop answering together

ODIN sends one alert if at least three printers with the same connection type in one organization stop answering within 30 minutes and reach the alert delay together. They must account for at least half of the active printers of that type seen in the last 24 hours. Printers on maintenance hold do not count. Shared printers and printers with restricted access get individual alerts.

An idle printer can wait up to two extra minutes if another printer in the group has stopped answering and its delay has not ended. A printer that was printing gets its own critical alert as soon as the configured delay ends, even during a group outage. It still counts toward the group and makes the group alert critical. Idle printers joining the same outage within the original 30 minutes do not trigger another alert, even if the first printers have recovered.

During quiet hours, a group alert stays in the digest while any printer listed in it is still offline. Automation hooks and generic JSON webhooks include `printer_ids` (the affected printer IDs) and `printer_count` (how many stopped answering). In a webhook digest, these fields appear on the individual alert. The automation hook’s `printer` still identifies the first printer. Individual alerts keep their existing fields.

The alert says whether other printer types are responding and how many affected printers changed firmware in the last seven days, with up to three examples. Check the network first, then check whether the maker released an update. Some updates turn off local access. A recent change alone cannot tell you why a printer went offline.

**Printer details** shows the firmware version when the printer reports it. After a change, the date shows when ODIN first saw that version. An available update appears only when the printer reports one. ODIN keeps the latest 20 versions and removes the history when you delete the printer.

On the **Alerts** page, choose **Printer offline** in the **Alert type** filter to see these alerts.
