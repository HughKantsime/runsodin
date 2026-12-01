# Printer offline alerts

When an active printer falls silent, its heartbeat expires 90 seconds after last contact. ODIN then waits the configured delay before sending one **Printer offline** alert. With the default 5-minute delay, expect the alert about 6½ minutes after last contact. If a monitor explicitly reports the printer offline sooner, the delay can start sooner. The alert names the printer and shows its last contact time. If a print was running at last contact, the alert is critical. The print may still be running while ODIN cannot see it. An idle printer raises a warning.

In **Settings > Notifications**, choose how to receive printer offline alerts. Platform administrators can set the farm-wide **Offline alert delay** to any whole number from 2 to 60 minutes. Quiet hours apply to these alerts.

A printer on maintenance hold, a deactivated printer, or one that has never reported is skipped. After a server restart, ODIN waits the full delay before sending an alert. Reading or dismissing the alert does not start another one. A new outage can raise an alert after the printer reports again.

On the **Alerts** page, choose **Printer offline** in the **Alert type** filter to see these alerts.
