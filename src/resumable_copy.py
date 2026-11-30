"""Private, same-filesystem staging for restartable local tree backups."""

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import shutil
import stat

from src.file_operations import (
    FileConflictError,
    _publish,
    durable_mkdir,
    fcntl,
    file_identity,
    fsync_directory,
    locked_paths,
    stable_reader,
)

BLOCK = 1024 * 1024


@contextmanager
def resume_workspace(directory, source, destination, receipt):
    if directory is None:
        yield None
        return
    if fcntl is None:
        raise ValueError("Resumable staging requires POSIX process locks")
    directory = Path(directory).resolve()
    for root in (source, destination):
        if directory.is_relative_to(root) or root.is_relative_to(directory):
            raise ValueError(
                "Resume directory must be separate from source and destination"
            )
    if receipt.resolve().is_relative_to(directory):
        raise ValueError("Keep the receipt outside the resume directory")
    with locked_paths(directory):
        durable_mkdir(directory.parent)
        directory.mkdir(mode=0o700, exist_ok=True)
        fsync_directory(directory.parent)
        if directory.stat().st_dev != destination.stat().st_dev:
            raise ValueError("Resume directory must be on the destination filesystem")
        binding = hashlib.sha256(
            os.fsencode(source) + b"\0" + os.fsencode(destination)
        ).hexdigest()
        job = directory / ("v1-" + binding)
        entries = list(directory.iterdir())
        if not entries:
            job.mkdir(mode=0o700)
            fsync_directory(directory)
        elif entries != [job] or job.is_symlink() or not job.is_dir():
            raise ValueError(
                "Resume directory belongs to another job or contains unrelated files"
            )
        yield job


def stage_path(directory, relative, digest):
    key = hashlib.sha256(
        os.fsencode(relative) + b"\0" + digest.encode("ascii")
    ).hexdigest()
    return directory / (key + ".partial")


def _append_verified_prefix(reader, stage):
    """Reuse a matching prefix and restart a damaged private partial from byte zero."""
    while True:
        block = stage.read(BLOCK)
        if not block:
            break
        if reader.read(len(block)) != block:
            reader.seek(0)
            stage.seek(0)
            stage.truncate()
            break
    shutil.copyfileobj(reader, stage, BLOCK)
    stage.flush()
    os.fsync(stage.fileno())


def resumable_copy(source, target, partial, digest):
    durable_mkdir(target.parent)
    with locked_paths(source, target):
        if os.path.lexists(partial):
            info = partial.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise FileConflictError(f"Unexpected staging file identity: {partial}")
            # Publication may have been interrupted after copying a read-only source mode.
            partial.chmod(0o600)
        with stable_reader(source) as (reader, _):
            fd = os.open(partial, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "r+b") as stage:
                _append_verified_prefix(reader, stage)
            if file_identity(partial)["sha256"] != digest:
                raise FileConflictError(
                    f"Staged copy differs from the source checksum: {source}"
                )
            shutil.copystat(source, partial)
            with partial.open("rb") as stage:
                os.fsync(stage.fileno())
        _publish(partial, target)
        partial.unlink(missing_ok=True)
        fsync_directory(partial.parent)
