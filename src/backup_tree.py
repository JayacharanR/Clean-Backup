"""Local additive file backups with independent SHA-256 receipts."""

import argparse
import json
import os
from pathlib import Path
import tempfile
import subprocess

from src.resumable_copy import resume_workspace, resumable_copy, stage_path
from src.exact_duplicates import exact_groups, regular_files, same_bytes
from src.file_operations import (
    FileConflictError,
    durable_mkdir,
    file_identity,
    fsync_directory,
    validate_roots,
    verified_transfer,
)


def _target(root, relative):
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise ValueError(f"Invalid receipt path: {relative}")
    path = root / relative
    if path.resolve() != path:
        raise FileConflictError(f"Symlink in backup path: {relative}")
    return path


def backup_tree(source, destination, manifest, *, resume_dir=None):
    source, destination = validate_roots(source, destination)
    manifest = Path(manifest).absolute()
    for root in (source, destination):
        if manifest.resolve().is_relative_to(root):
            raise ValueError("Keep the receipt outside the source and backup trees")
    if os.path.lexists(manifest):
        raise FileExistsError(f"Receipt already exists: {manifest}")
    durable_mkdir(destination)
    with resume_workspace(resume_dir, source, destination, manifest) as workspace:
        return _copy_tree(source, destination, manifest, workspace)


def _copy_tree(source, destination, manifest, workspace):
    records = {}
    copied = 0
    for path in regular_files(source):
        relative = path.relative_to(source)
        target = _target(destination, relative)
        identity = file_identity(path)
        partial = (
            stage_path(workspace, relative, identity["sha256"]) if workspace else None
        )
        if target.exists():
            if not same_bytes(path, target):
                raise FileConflictError(f"Existing backup differs: {relative}")
            if (
                partial is not None
                and partial.is_file()
                and not partial.is_symlink()
                and partial.samefile(target)
            ):
                partial.unlink()
                fsync_directory(partial.parent)
        else:
            if partial is None:
                verified_transfer(path, target, collision="error")
            else:
                resumable_copy(path, target, partial, identity["sha256"])
            copied += 1
        records[str(relative)] = identity["sha256"]

    # Re-enumerate before issuing the receipt, including files added during copying.
    if {str(p.relative_to(source)) for p in regular_files(source)} != records.keys():
        raise FileConflictError("Source file list changed during backup")
    for name, digest in records.items():
        if file_identity(_target(source, Path(name)))["sha256"] != digest:
            raise FileConflictError(f"Source changed during backup: {name}")
    problems = verify_records(destination, records)
    if problems:
        raise FileConflictError("\n".join(problems))

    durable_mkdir(manifest.parent)
    with tempfile.TemporaryDirectory(dir=manifest.parent) as staging:
        receipt = Path(staging) / "receipt.json"
        receipt.write_text(
            json.dumps({"version": 1, "sha256": records}, sort_keys=True) + "\n"
        )
        verified_transfer(receipt, manifest, collision="error")
    return copied, len(records)


def verify_records(destination, records):
    destination = Path(destination).resolve(strict=True)
    if not destination.is_dir():
        raise ValueError("Backup must be a directory")
    actual = {str(p.relative_to(destination)) for p in regular_files(destination)}
    problems = [f"Unexpected: {name}" for name in sorted(actual - records.keys())]
    for name, digest in records.items():
        path = _target(destination, Path(name))
        if name not in actual:
            problems.append(f"Missing: {name}")
        elif file_identity(path)["sha256"] != digest:
            problems.append(f"Checksum mismatch: {name}")
    return problems


def run_cli(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    backup = commands.add_parser(
        "backup-tree", help="copy regular files and save a new checksum receipt"
    )
    backup.add_argument("source", type=Path)
    backup.add_argument("destination", type=Path)
    backup.add_argument("manifest", type=Path)
    backup.add_argument(
        "--resume-dir",
        type=Path,
        help="dedicated staging directory on the destination filesystem",
    )
    verify = commands.add_parser(
        "verify-backup", help="read back files against a saved receipt"
    )
    verify.add_argument("destination", type=Path)
    verify.add_argument("manifest", type=Path)
    exact = commands.add_parser(
        "exact", help="report byte-identical groups across file types as JSON"
    )
    exact.add_argument("source", type=Path)
    similar = commands.add_parser(
        "similar-media", help="review image, video or audio matches using Czkawka CLI"
    )
    similar.add_argument("kind", choices=("image", "video", "music"))
    similar.add_argument("source", type=Path)
    similar.add_argument(
        "--czkawka", default="czkawka_cli", help="Czkawka CLI executable"
    )
    args = parser.parse_args(argv)
    try:
        if args.command == "exact":
            groups = exact_groups(regular_files(args.source.resolve(strict=True)))
            print(json.dumps([[str(p) for p in group] for _, group in groups]))
        elif args.command == "similar-media":
            source = args.source.resolve(strict=True)
            if not source.is_dir():
                raise ValueError("Source must be a directory")
            command = [
                args.czkawka,
                args.kind,
                "-d",
                str(source),
                "-m",
                "1",
                "-D",
                "NONE",
                "-Q",
                "-W",
                "-H",
            ]
            if args.kind == "music":
                command += ["-s", "CONTENT"]
            subprocess.run(command, check=True)
        elif args.command == "backup-tree":
            copied, total = backup_tree(
                args.source, args.destination, args.manifest, resume_dir=args.resume_dir
            )
            print(
                f"Verified {total} files. Copied {copied}. Receipt saved to {args.manifest}"
            )
        else:
            receipt = json.loads(args.manifest.read_text())
            if (
                not isinstance(receipt, dict)
                or receipt.get("version") != 1
                or not isinstance(receipt.get("sha256"), dict)
            ):
                raise ValueError("Invalid checksum receipt")
            problems = verify_records(args.destination, receipt["sha256"])
            if problems:
                raise FileConflictError("\n".join(problems))
            print(f"Verified {len(receipt['sha256'])} files")
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{exc}\n")
