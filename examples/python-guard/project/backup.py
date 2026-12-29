"""Backups of the attachments folder."""

import tarfile
from pathlib import Path


def pack(folder: str, archive: str) -> None:
    """Write everything in folder to a .tar.gz file."""
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(Path(folder), arcname=".")
