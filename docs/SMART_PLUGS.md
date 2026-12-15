# Smart plug power commands

## Before power-off

ODIN checks active printers that share a plug just before an automatic power-off. It skips the command if any of them is preparing, printing, paused, has a print start in progress, or has received a new print since the cooldown was scheduled. ODIN does not retry a skipped power-off. A later print can schedule its own power-off if that printer has automatic power-off enabled.

If ODIN loses contact with a printer that was preparing, printing or paused, it keeps the plug on even if the print started at the printer. An offline or unknown status also pauses automatic power-off. This protection ends when the printer reports that it is no longer busy, you deactivate it or you move it to another plug. The Printers page and audit log show why ODIN skipped power-off. These notices stay with the plug if you move a printer.

If a printer is busy, operators and administrators with plug control can confirm a manual power cut. This can fail every print on that plug. ODIN records the confirmation in the audit log once the command is accepted. The same check applies to **Toggle** when ODIN can read that the plug is on. MQTT and unreadable plugs have no such state check. If two printers share a Tasmota relay, ODIN refuses the command even with confirmation. To cut power, use the plug or printer.

The Printers page warns when the last plug reading was off and ODIN shows a print running. The reading may be older than the print. Check the printer. ODIN leaves the print and the plug alone. MQTT cannot report a measured state. Restarting ODIN clears the cooldown notices.

## Open issues register — B236

- A print can start after the final check, while the power-off is being sent. ODIN cannot recall a command already sent. Home Assistant or an MQTT broker may apply it late.
- A plug can change state between reading it and sending **Toggle**. Two simultaneous print starts can both send **On**.
- Tasmota can refuse control if two printers already share the destination. Adding a second printer while a command is underway can still leave it without power. An unfinished command for one printer may still allow another printer to start on that plug.
- Use the same address for every printer on the plug. ODIN cannot tell that two different addresses point to one device. Home Assistant also matches the switch entity. MQTT matches the broker, topic and on/off messages.

## Command history

Direct Tasmota HTTP manual commands and automatic on/off commands use the existing power journal. ODIN closes commands known to have ended before sending. If a command might have been sent and its outcome is unknown, ODIN keeps the existing restrictions on that printer until the uncertainty is resolved.

Home Assistant and MQTT have no such journal. A reply from Home Assistant or an acknowledgement from a broker does not prove that the device finished the command. These plugs accept the web client's request identifier without guaranteeing that a retry will run only once.
