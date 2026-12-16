# Add print files from a mounted folder

Use **Upload → Choose from a library folder** to browse a folder on the server
and add a copy of a `.3mf`, `.gcode` or `.bgcode` file. ODIN checks the copy and
saves it with your other uploads. You can still print the copy when the drive
is offline. ODIN does not change the original or watch for new files.

## Connect the folder

Mount only files that people using ODIN should be able to see. Use a dedicated
read-only mount. Keep it separate from ODIN data, uploaded files and the
timelapse archive. Do not put one folder inside another or mount the same data
a second time. Use real directories, without symbolic links.

For a local folder, add the following entries to your ODIN service in Compose.
Keep the service's other settings. For Enterprise use the API service. The first
path is on your host. The second path is inside the container.

```yaml
volumes:
  - /srv/print-library:/library:ro
environment:
  - ODIN_LIBRARY_ROOT=/library
```

If your environment section uses names and values, use
`ODIN_LIBRARY_ROOT: /library` instead. Without Docker, set `ODIN_LIBRARY_ROOT`
to the absolute path of the folder on the ODIN server.

### SMB or NFS share

Mount the share **read-only on the host first**. For example, on Linux, use
an existing empty mount point at `/mnt/print-library` and one of these commands.
For SMB use an account that can only read the share and enter its password when
prompted.

```sh
sudo mount -t cifs //files.example.org/prints /mnt/print-library -o ro,username=reader
sudo mount -t nfs files.example.org:/exports/prints /mnt/print-library -o ro
```

Check the expected files are visible with `ls /mnt/print-library`. Use
`/mnt/print-library:/library:ro` in Compose. Arrange for the share to mount
before ODIN starts. An empty mount point can look like an empty folder.

### Existing Docker volume

For an existing volume named `print-library`, merge these entries into Compose.
Replace the example service name with your ODIN service name.

```yaml
services:
  odin:
    volumes:
      - print-library:/library:ro
    environment:
      - ODIN_LIBRARY_ROOT=/library
volumes:
  print-library:
    external: true
```

## Choose who can browse

1. Recreate the ODIN service after changing Compose. Sign in as a platform
   administrator and open **Settings → System → Library folders**.
2. Choose **Add folder**. Give it a unique name and enter a path such as
   `fixtures/brackets`. A blank path shares the entire mount.
3. Choose one organization or **All organizations**. Anyone in that audience
   with upload permission can browse and add copies. Copies belong to the
   uploader's organization. Files you add are not marked controlled.
4. Optionally enter up to 50 patterns, one per line. Each can contain up to
   200 characters. Patterns match the whole path from this folder and ignore
   case. For example, `Drafts` hides that folder and everything below it.
   `*.old.3mf` hides older versions anywhere in the folder.
5. Choose **Save folder**. If ODIN reports that it can write to the folder,
   check both mounts and make them read-only.

Library folders are unavailable on Education. Leaving `ODIN_LIBRARY_ROOT`
unset turns off browsing without removing your settings.

## Add a copy

On **Upload**, leave the target set to **Any compatible printer**. Choose a
library folder, browse to the file and choose **Add**. ODIN skips hidden files,
links and unsupported types. It checks up to 10,000 entries per folder and
shows 200 at a time. Split larger folders into smaller ones to see all files.

**In library** means the size and modification time match a copy you can see.
If either changes, you can add another copy. If a file changes during copying,
wait for the other program to finish saving it and try again.

If a folder is offline or slow, check the host mount and read permissions.
Removing a folder from Settings leaves original files and saved copies intact.
Deleting a copy from ODIN lets you add the original again.
