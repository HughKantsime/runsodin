# Power circuits

On Pro, Education and Enterprise, an administrator can group printers that share an electrical circuit. If you use organizations, the platform administrator manages circuits across them.

ODIN adds up the watts you enter here. It does not measure the circuit and is not a breaker.

1. Open **Settings → General → Power circuits** and choose **Add circuit**.
2. Name the circuit and enter the watt limit for the printers that share it.
3. Select each printer and enter its draw in watts. Check the printer’s nameplate or read a power meter at the plug while the printer heats up.
4. Save the circuit. Each printer can belong to one circuit.

The planner looks for a time when the whole print fits. Setup and bed clearing do not count. Paused prints still count. Prints started at the printer hold their share until the reported time runs out or, if there is no known end, until they finish.

Automatic starts wait if the circuit has no room now. The Jobs page explains the wait for a job tied to one printer. You can still move a print on the Timeline or start one by hand. If you lower the limit, the planner moves the jobs with the latest start times first. If two jobs start at the same time, it moves the one with the higher job number first. Running prints stay in place.

If someone creates a circuit or adds a printer to it while you move a job by hand, two planned prints can briefly overlap on that circuit. ODIN won’t automatically start the second print while the first is running. The next planning run moves the later print.
