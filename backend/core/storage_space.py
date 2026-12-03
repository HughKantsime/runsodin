"""Measure the volume that will contain a storage directory before it exists."""
import os
from pathlib import Path


def print_file_storage_root():
    return Path(os.environ.get("PRINT_FILE_STORAGE_ROOT") or "/data/print_files")


def revision_storage_root():
    return Path(os.environ.get("MODEL_REVISION_STORAGE_ROOT") or "/data/model_revisions")


def existing_storage_directory(path):
    probe = Path(path).resolve()
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not probe.is_dir():
        raise OSError("Storage filesystem probe is not a directory")
    return probe
