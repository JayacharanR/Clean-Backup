"""Content matching shared by backup verification and automatic deduplication."""

from collections import defaultdict
from pathlib import Path
import hashlib
import stat

from src.file_operations import file_identity, stable_reader


def same_bytes(left, right):
    """Compare complete streams and check both revisions even on an early mismatch."""
    with stable_reader(left) as (a, first), stable_reader(right) as (b, second):
        if first.st_size != second.st_size:
            return False
        while True:
            chunk = a.read(1024 * 1024)
            if chunk != b.read(1024 * 1024):
                return False
            if not chunk:
                return True


def exact_groups(paths):
    """Use size and SHA-256 to shortlist files, then confirm each against its keeper."""
    by_size = defaultdict(list)
    seen_inodes = set()
    for path in sorted(set(map(Path, paths))):
        info = path.lstat()
        inode = (info.st_dev, info.st_ino)
        if stat.S_ISREG(info.st_mode) and (not info.st_ino or inode not in seen_inodes):
            by_size[info.st_size].append(path)
            seen_inodes.add(inode)

    for size, candidates in by_size.items():
        if len(candidates) < 2:
            continue
        # Large files of the same size often differ in their first block.
        # Only read them in full when another file shares the prefix.
        if size > 64 * 1024:
            prefixes = defaultdict(list)
            for path in candidates:
                with stable_reader(path) as (stream, _):
                    prefix = hashlib.sha256(stream.read(4096)).digest()
                prefixes[prefix].append(path)
            candidates = [
                p for bucket in prefixes.values() if len(bucket) > 1 for p in bucket
            ]
        by_hash = defaultdict(list)
        for path in candidates:
            by_hash[file_identity(path)["sha256"]].append(path)
        for digest, matches in by_hash.items():
            confirmed = []
            for path in matches:
                for group in confirmed:
                    if same_bytes(group[0], path):
                        group.append(path)
                        break
                else:
                    confirmed.append([path])
            for group in confirmed:
                if len(group) > 1:
                    yield digest, group


def regular_files(root, *, exclude=None):
    """Walk a tree without following symlinks, surfacing enumeration failures."""

    def failed(exc):
        raise exc

    for folder, subdirs, names in root.walk(on_error=failed):
        if exclude is not None and exclude.parent == folder and exclude.name in subdirs:
            subdirs.remove(exclude.name)
        for name in names:
            path = folder / name
            if stat.S_ISREG(path.lstat().st_mode):
                yield path
