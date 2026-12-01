# Alerts

Under **Settings → Notifications**, choose which alerts appear in the app and which arrive by push or email. Every plan includes browser push. Pro, Education and Enterprise also include email and webhooks. Webhook setup lists the supported destinations and lets you choose which alert types each destination receives.

Set **Spool Low** to the weight at which you want an alert. The default is 100 g. ODIN checks when a print uses filament, an AMS records a measurement, or someone weighs or corrects a spool. This applies to spools loaded on a printer or assigned to a slot. Shared webhooks and MQTT fire once when the weight drops below the lowest threshold among users who can see the spool. Each threshold resets when the weight rises above it by at least 5 g or 5% of the threshold, whichever is larger.

Platform administrators can set **Farm alert quiet hours** in the web app at any screen width. Choose start and end times and whether to send a digest when the window ends. Hours use UTC until you confirm the displayed local time zone. An organization with its own quiet hours uses its own settings.

Turn on **Critical alerts ignore quiet hours** to receive critical alerts immediately and omit them from the digest. The switch starts off. Warning alerts still wait, and in-app alerts remain available throughout the window. Existing urgent database health alerts retain their immediate delivery.
