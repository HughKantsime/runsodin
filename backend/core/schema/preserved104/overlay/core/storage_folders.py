"""Descriptor walks for mounts that must stay separate from ODIN's own storage."""
from contextlib import contextmanager, suppress
import os
from pathlib import Path

DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


@contextmanager
def separate_folder(path, protected, conflict):
    primaries = {Path('/data'), Path(os.getenv('ODIN_DATA_DIR', '/data')), *protected}
    identities = []
    ancestors = []
    for primary in primaries:
        primary = primary.resolve()
        if path.is_relative_to(primary) or primary.is_relative_to(path):
            raise conflict
        with suppress(FileNotFoundError):
            identities.append(primary.stat())
        for parent in primary.parents:
            with suppress(FileNotFoundError):
                ancestors.append(parent.stat())

    def check(identity):
        if any(os.path.samestat(identity, other) for other in identities):
            raise conflict

    fd = os.open('/', DIRECTORY)
    try:
        for part in path.parts[1:]:
            parent, fd = fd, os.open(part, DIRECTORY, dir_fd=fd)
            os.close(parent)
            check(os.fstat(fd))
        root = os.fstat(fd)
        if any(os.path.samestat(root, other) for other in ancestors):
            raise conflict
        yield fd, check
    finally:
        os.close(fd)
