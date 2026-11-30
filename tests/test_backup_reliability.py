import json
import os

import pytest
from PIL import Image, PngImagePlugin

from src.backup_tree import backup_tree, verify_records
from src.duplicate_handler import handle_duplicates
from src.exact_duplicates import exact_groups
from src.file_operations import FileConflictError
from src.organiser import organise_files
from src import phash


def test_exact_scan_requires_content_even_on_hash_collision(tmp_path, monkeypatch):
    paths = [
        tmp_path / name
        for name in ("a.bin", "renamed", "different", "hardlink", "symlink")
    ]
    for path, data in zip(paths, [b"abc", b"abc", b"abd"]):
        path.write_bytes(data)
    os.link(paths[0], paths[3])
    paths[4].symlink_to(paths[0])
    monkeypatch.setattr(
        "src.exact_duplicates.file_identity", lambda _: {"sha256": "collision"}
    )
    assert list(exact_groups(paths)) == [("collision", paths[:2])]


@pytest.mark.parametrize("backend", [True, False])
def test_visual_chain_must_match_its_anchor(backend, monkeypatch):
    monkeypatch.setattr(phash, "_USE_RUST", backend)
    records = {
        path: (f"{n:016x}", rank)
        for path, n, rank in [("a", 0, 30), ("b", 1, 20), ("c", 3, 10)]
    }
    assert [(g.best, g.paths) for g in phash.group_hashes(records, 1)] == [
        ("a", ["a", "b"])
    ]


@pytest.mark.parametrize("operation", ["copy", "move"])
def test_organize_preserves_distinct_metadata_and_only_skips_verified_copy(
    tmp_path, monkeypatch, operation
):
    monkeypatch.chdir(tmp_path)
    source, dest = tmp_path / "photos", tmp_path / "sorted"
    source.mkdir()
    image = Image.new("RGB", (16, 16), "red")
    image.save(source / "photo.png")
    note = PngImagePlugin.PngInfo()
    note.add_text("caption", "different original")
    image.save(source / "photo (1).png", pnginfo=note)
    (source / "renamed.png").write_bytes((source / "photo.png").read_bytes())
    originals = {p.read_bytes() for p in source.iterdir()}
    stats = organise_files(source, dest, operation, check_duplicates=True)
    assert (stats["processed"], stats["duplicates"], stats["errors"]) == (2, 1, 0)
    assert {p.read_bytes() for p in dest.rglob("*.png")} == originals


def test_cli_delete_keeps_distinct_contents_even_if_visual_hashes_match(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "library"
    source.mkdir()
    for name, data in [("a.png", b"abc"), ("b.png", b"abc"), ("c.png", b"def")]:
        (source / name).write_bytes(data)
    report = handle_duplicates(str(source), action="delete", threshold=64)
    assert report.duplicates_moved == 1 and report.errors == 0
    assert {p.read_bytes() for p in source.iterdir()} == {b"abc", b"def"}


def test_backup_retry_and_offline_readback(tmp_path):
    source, dest = tmp_path / "source", tmp_path / "copy"
    source.mkdir()
    (source / "photo").write_bytes(b"abc")
    dest.mkdir()
    (dest / "photo").write_bytes(b"abc")  # already published before interruption
    (source / "clip.mp4").write_bytes(b"video")
    receipt = tmp_path / "receipt"
    assert backup_tree(source, dest, receipt) == (1, 2)
    records = json.loads(receipt.read_text())["sha256"]
    assert verify_records(dest, records) == []
    (dest / "clip.mp4").unlink()
    (dest / "photo").write_bytes(b"abd")
    (dest / "extra").touch()
    assert set(verify_records(dest, records)) == {
        "Unexpected: extra",
        "Checksum mismatch: photo",
        "Missing: clip.mp4",
    }
    with pytest.raises(FileConflictError):
        backup_tree(source, dest, tmp_path / "new-receipt")
    assert (dest / "photo").read_bytes() == b"abd"
    assert not (tmp_path / "new-receipt").exists()


def test_rust_hash_uses_same_low_frequency_grid_as_python(tmp_path):
    import random

    data = random.Random(241).randbytes(32 * 32)
    image = Image.frombytes("L", (32, 32), data)
    name = tmp_path / "grayscale.png"
    image.save(name)
    assert phash._phash.compute_hash(str(name), 8) == phash._python_phash(image, 8)


def test_native_decoder_miss_falls_back_to_pillow(tmp_path, monkeypatch):
    path = str(tmp_path / "photo.webp")
    Image.new("RGB", (8, 8), "red").save(path)
    monkeypatch.setattr(
        phash._phash, "compute_hashes_with_resolution", lambda paths: {}
    )
    assert phash.compute_hashes_with_resolution([path])[path][1] == 64


@pytest.mark.skipif(os.name != "posix", reason="Linux no-replace rename")
def test_linkless_publication_keeps_existing_files(tmp_path, monkeypatch):
    import errno
    import sys
    from src.file_operations import verified_transfer

    if not sys.platform.startswith("linux"):
        pytest.skip("renameat2 is Linux-specific")

    def unsupported(*args, **kwargs):
        raise OSError(errno.EOPNOTSUPP, "hard links unavailable")

    monkeypatch.setattr(os, "link", unsupported)
    source, target = tmp_path / "source", tmp_path / "target"
    source.write_bytes(b"source")
    target.write_bytes(b"previous backup")
    with pytest.raises(FileExistsError):
        verified_transfer(source, target, "move", collision="error")
    assert source.read_bytes() == b"source"
    final = verified_transfer(source, target, "move")
    assert final.read_bytes() == b"source"
    assert target.read_bytes() == b"previous backup"
    assert not source.exists()


def test_backup_refuses_destination_symlink_and_preserves_receipt(tmp_path):
    source, dest, outside = (tmp_path / name for name in ("source", "dest", "outside"))
    for path in (source / "DCIM", dest, outside):
        path.mkdir(parents=True)
    (source / "DCIM" / "pic").write_bytes(b"test")
    (dest / "DCIM").symlink_to(outside)
    with pytest.raises(FileConflictError):
        backup_tree(source, dest, tmp_path / "receipt")
    assert not list(outside.iterdir())
    assert not (tmp_path / "receipt").exists()


def test_failed_organizer_keeper_does_not_hide_other_input(tmp_path, monkeypatch):
    from src import organiser

    monkeypatch.chdir(tmp_path)
    source, dest = tmp_path / "source", tmp_path / "dest"
    source.mkdir()
    for name in ["a.png", "b.png"]:
        (source / name).write_bytes(b"identical")
    transfer = organiser.verified_transfer

    def fail_first(path, target, *args, **kwargs):
        if path.name == "a.png":
            raise OSError("simulated write failure")
        return transfer(path, target, *args, **kwargs)

    monkeypatch.setattr(organiser, "verified_transfer", fail_first)
    result = organise_files(source, dest, "copy", check_duplicates=True)
    assert (result["processed"], result["duplicates"], result["errors"]) == (1, 0, 1)
    assert next(dest.rglob("b.png")).read_bytes() == b"identical"


@pytest.mark.skipif(os.name != "posix", reason="POSIX resumable staging")
@pytest.mark.parametrize("damage_prefix", [False, True])
def test_resume_writes_only_after_verified_prefix(tmp_path, monkeypatch, damage_prefix):
    from src import resumable_copy as resume

    source = tmp_path / "source"
    source.mkdir()
    data = os.urandom(3 * resume.BLOCK)
    (source / "clip").write_bytes(data)
    dest, stage, receipt = (tmp_path / name for name in ("dest", "stage", "receipt"))
    copy = resume.shutil.copyfileobj
    offsets = []

    def interrupt(reader, writer, size):
        writer.write(reader.read(size))
        raise OSError("transfer interrupted")

    monkeypatch.setattr(resume.shutil, "copyfileobj", interrupt)
    with pytest.raises(OSError, match="interrupted"):
        backup_tree(source, dest, receipt, resume_dir=stage)
    assert not receipt.exists()
    assert not (dest / "clip").exists()
    (partial,) = stage.rglob("*.partial")
    if damage_prefix:
        with partial.open("r+b") as stream:
            stream.write(b"damaged prefix")

    def observe(reader, writer, size):
        offsets.append(reader.tell())
        copy(reader, writer, size)

    monkeypatch.setattr(resume.shutil, "copyfileobj", observe)
    assert backup_tree(source, dest, receipt, resume_dir=stage) == (1, 1)
    assert offsets[0] == (0 if damage_prefix else resume.BLOCK)
    assert (dest / "clip").read_bytes() == data
    assert not partial.exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX resumable staging")
def test_resume_refuses_unrelated_directory(tmp_path):
    source, destination, stage = (tmp_path / n for n in ("source", "dest", "stage"))
    source.mkdir()
    stage.mkdir()
    existing = stage / "holiday.mp4"
    existing.write_bytes(b"unrelated")
    receipt = tmp_path / "receipt.json"
    with pytest.raises(ValueError, match="unrelated files"):
        backup_tree(source, destination, receipt, resume_dir=stage)
    assert existing.read_bytes() == b"unrelated"
    assert not receipt.exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX resumable staging")
def test_resume_after_publication_preserves_verified_file(tmp_path, monkeypatch):
    from src import resumable_copy as resume

    source, destination, stage = (tmp_path / n for n in ("source", "dest", "stage"))
    source.mkdir()
    (source / "photo").write_bytes(b"keep")
    receipt = tmp_path / "receipt.json"
    publish = resume._publish

    def interrupt_after_publish(partial, target):
        publish(partial, target)
        raise OSError("interrupted after publication")

    monkeypatch.setattr(resume, "_publish", interrupt_after_publish)
    with pytest.raises(OSError, match="interrupted"):
        backup_tree(source, destination, receipt, resume_dir=stage)
    assert not receipt.exists()
    assert backup_tree(source, destination, receipt, resume_dir=stage) == (0, 1)
    assert not list(stage.rglob("*.partial"))
    assert (destination / "photo").read_bytes() == b"keep"
