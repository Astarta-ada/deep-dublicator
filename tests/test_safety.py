"""Регрессионные проверки безопасности файловых операций."""

from pathlib import Path

from core.duplicate_finder import find_zero_fill_files
from core.file_ops import apply_action_to_group, rename_duplicates, replace_with_hardlink
from core.file_validation import snapshot_file


def test_link_replacement_preserves_existing_backup_and_temp(tmp_path, mocker):
    original = tmp_path / "original"
    duplicate = tmp_path / "duplicate"
    original.write_bytes(b"same")
    duplicate.write_bytes(b"same")
    backup = tmp_path / "duplicate.bak_link"
    temporary = tmp_path / "duplicate.tmp_link"
    backup.write_bytes(b"backup data")
    temporary.write_bytes(b"temporary data")
    mocker.patch("core.file_ops.log_action")
    replace_with_hardlink(original, duplicate)
    assert original.samefile(duplicate)
    assert backup.read_bytes() == b"backup data"
    assert temporary.read_bytes() == b"temporary data"
    assert not list(tmp_path.glob(".deepdublicator-link-*"))


def test_direct_link_replacement_rejects_different_files(tmp_path):
    original = tmp_path / "original"
    duplicate = tmp_path / "duplicate"
    original.write_bytes(b"first")
    duplicate.write_bytes(b"other")
    try:
        replace_with_hardlink(original, duplicate)
    except ValueError:
        pass
    else:
        raise AssertionError("Различающиеся файлы нельзя заменять ссылкой")
    assert duplicate.read_bytes() == b"other"


def test_zero_files_are_checked_to_end(tmp_path):
    zero = tmp_path / "zero.bin"
    mixed = tmp_path / "mixed.bin"
    zero.write_bytes(b"\0" * (1024 * 1024 + 1))
    mixed.write_bytes(b"\0" * (1024 * 1024) + b"x")
    assert find_zero_fill_files([zero, mixed]) == {}


def test_changed_file_is_not_deleted(tmp_path, mocker):
    original = tmp_path / "original"
    duplicate = tmp_path / "duplicate"
    original.write_bytes(b"same")
    duplicate.write_bytes(b"same")
    snapshots = {str(p): snapshot_file(p) for p in (original, duplicate)}
    duplicate.write_bytes(b"new contents")
    delete = mocker.patch("core.file_ops.delete_file")
    count, errors = apply_action_to_group(original, [duplicate], "delete", snapshots=snapshots)
    assert count == 0 and errors
    delete.assert_not_called()
    assert duplicate.read_bytes() == b"new contents"


def test_strict_rechecks_content_without_cache(tmp_path, mocker):
    original = tmp_path / "original"
    duplicate = tmp_path / "duplicate"
    original.write_bytes(b"one")
    duplicate.write_bytes(b"two")
    delete = mocker.patch("core.file_ops.delete_file")
    count, errors = apply_action_to_group(original, [duplicate], "delete")
    assert count == 0 and errors
    delete.assert_not_called()


def test_approximate_mode_cannot_replace_different_file(tmp_path, mocker):
    original = tmp_path / "original"
    duplicate = tmp_path / "duplicate"
    original.write_bytes(b"one")
    duplicate.write_bytes(b"two")
    replace = mocker.patch("core.file_ops.replace_with_hardlink")
    count, errors = apply_action_to_group(original, [duplicate], "hardlink", mode="name")
    assert count == 0 and errors
    replace.assert_not_called()


def test_rename_does_not_overwrite_existing_path(tmp_path):
    original = tmp_path / "original.txt"
    duplicate = tmp_path / "duplicate.txt"
    destination = tmp_path / "duplicate_copy1.txt"
    original.write_bytes(b"same")
    duplicate.write_bytes(b"same")
    destination.write_bytes(b"user data")
    count, errors = rename_duplicates(original, [duplicate])
    assert count == 0 and errors
    assert duplicate.exists() and destination.read_bytes() == b"user data"
