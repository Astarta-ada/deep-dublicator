"""Проверки сквозных сценариев и устаревших сессий."""

from cli.cli import run
from core.file_ops import move_to_backup
from core.session import build_session_from_groups
from gui.scan_tab import ScanTab
from PySide6.QtWidgets import QMessageBox


def test_cli_does_not_delete_file_changed_at_confirmation(tmp_path, monkeypatch, capsys):
    first = tmp_path / "first.txt"
    second = tmp_path / "second.txt"
    first.write_bytes(b"identical")
    second.write_bytes(b"identical")

    def confirm(_prompt):
        # Изменяем оба файла, чтобы проверка одного лишь равенства не прошла.
        first.write_bytes(b"changed together")
        second.write_bytes(b"changed together")
        return "yes"

    monkeypatch.setattr("builtins.input", confirm)
    result = run([str(tmp_path), "--no-cache", "--apply", "delete"])
    assert result == 0
    assert first.exists() and second.exists()
    assert "ошибок: 1" in capsys.readouterr().out


def test_backup_does_not_overwrite_existing_file(tmp_path):
    original = tmp_path / "original.txt"
    original.write_bytes(b"duplicate")
    backup = tmp_path / "backup"
    backup.mkdir()
    previous = backup / original.name
    previous.write_bytes(b"previous backup")
    try:
        move_to_backup(backup, original, tmp_path)
    except FileExistsError:
        pass
    else:
        raise AssertionError("Операция должна отклонить занятый путь")
    assert original.read_bytes() == b"duplicate"
    assert previous.read_bytes() == b"previous backup"


def test_old_session_requires_rescan(qtbot, tmp_path, mocker):
    mocker.patch("gui.scan_tab.user_settings._settings")
    tab = ScanTab()
    qtbot.addWidget(tab)
    original, duplicate = tmp_path / "a.txt", tmp_path / "b.txt"
    original.write_text("same")
    duplicate.write_text("same")
    old_session = build_session_from_groups(
        {"hash": [original, duplicate]}, str(tmp_path), {}
    )
    tab._populate(tab._restore_session_data(old_session))
    tab._on_category_expanded(tab.model.item(0).index())
    warning = mocker.patch("gui.scan_tab.QMessageBox.warning")
    worker = mocker.patch("gui.scan_tab.ApplyWorker")
    tab._apply()
    warning.assert_called_once()
    assert "сканирование" in warning.call_args.args[1].lower()
    worker.assert_not_called()
