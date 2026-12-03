"""Мульти-пути и обратная совместимость сессий."""

import os
import pytest

from core.scanner import scan_directories
from core.session import Session, build_session_from_groups, save_session, load_session
from core.file_ops import move_to_backup
from cli.cli import run


def test_overlapping_roots_only_scan_once(tmp_path):
    sub = tmp_path / "sub"
    sub.mkdir()
    file = sub / "file.txt"
    file.write_text("data")
    assert list(scan_directories([sub, tmp_path, sub])) == [file]


def test_explicit_nested_root_is_scanned_even_when_parent_excludes_it(tmp_path):
    nested = tmp_path / ".venv"
    nested.mkdir()
    file = nested / "inside.txt"
    file.write_text("data")
    assert list(scan_directories([tmp_path, nested])) == [file]
    assert list(scan_directories([nested, tmp_path])) == [file]


def test_explicit_nested_root_is_scanned_even_when_excluded_by_glob(tmp_path):
    nested = tmp_path / "skip-dir"
    nested.mkdir()
    file = nested / "inside.txt"
    file.write_text("data")
    assert list(scan_directories([tmp_path, nested], exclude_globs=["skip*"])) == [file]


def test_root_alias_is_not_scanned_twice(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    file = root / "file.txt"
    file.write_text("data")
    alias = tmp_path / "alias"
    try:
        os.symlink(root, alias, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Создание симлинков недоступно: {exc}")
    assert list(scan_directories([root, alias])) == [file]


def test_nonrecursive_keeps_nested_root(tmp_path):
    sub = tmp_path / "sub"
    sub.mkdir()
    file = sub / "file.txt"
    file.write_text("data")
    assert list(scan_directories([tmp_path, sub], recursive=False)) == [file]


def test_cli_searches_across_roots(tmp_path, capsys):
    left, right = tmp_path / "left", tmp_path / "right"
    left.mkdir()
    right.mkdir()
    (left / "a").write_text("same")
    (right / "b").write_text("same")
    assert run(["--path", str(left), "--path", str(right), "--no-cache"]) == 0
    assert "Групп: 1" in capsys.readouterr().out


def test_cli_includes_explicit_excluded_nested_root(tmp_path, capsys):
    nested = tmp_path / ".venv"
    nested.mkdir()
    (tmp_path / "outside.txt").write_text("same")
    (nested / "inside.txt").write_text("same")
    assert run([str(tmp_path), "--path", str(nested), "--no-cache"]) == 0
    assert "Групп: 1" in capsys.readouterr().out


def test_session_v1_migrates_to_v2_and_keeps_snapshots():
    data = {"version": 1, "root_scan_dir": "/old", "filters": {"file_snapshots": {"a": [1, 2]}}}
    restored = Session.from_dict(data)
    assert restored.version == 2
    assert restored.root_scan_dirs == ["/old"]
    assert restored.filters["file_snapshots"] == {"a": [1, 2]}


def test_session_v2_roundtrip_multiple_roots(tmp_path):
    session = build_session_from_groups({}, str(tmp_path), {}, root_dirs=["one", "two"])
    path = tmp_path / "test.dupsession.json"
    save_session(session, path)
    assert load_session(path).root_scan_dirs == ["one", "two"]


def test_backup_same_relative_name_different_roots(tmp_path, mocker):
    mocker.patch("core.file_ops.log_action")
    left, right = tmp_path / "left", tmp_path / "right"
    left.mkdir()
    right.mkdir()
    a, b = left / "same", right / "same"
    a.write_text("left")
    b.write_text("right")
    backup = tmp_path / "backup"
    move_to_backup(backup, a, [left, right])
    move_to_backup(backup, b, [left, right])
    assert {p.read_text() for p in backup.rglob("same")} == {"left", "right"}
