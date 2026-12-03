"""Регрессии мульти-путей, preflight, профилей и локализации."""

import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, call

import pytest
from PySide6.QtWidgets import QMessageBox

from core.preflight import preflight_action
from core.reports import export_session_json, session_summary
from core.session import load_session
from core.workers import ApplyWorker
from gui.scan_tab import ScanTab
from gui import i18n


def test_preflight_rejects_open_file(tmp_path, mocker):
    path = tmp_path / "open.txt"
    path.write_text("data")
    process = SimpleNamespace(info={"open_files": [SimpleNamespace(path=str(path))]})
    mocker.patch("core.preflight.psutil.process_iter", return_value=[process])
    with pytest.raises(PermissionError, match="открыт процессом"):
        preflight_action(path, "delete")
    assert path.exists()


def test_preflight_reports_inaccessible_processes(tmp_path, mocker):
    import psutil

    path = tmp_path / "file"
    path.write_text("data")
    proc = MagicMock()
    type(proc).info = mocker.PropertyMock(side_effect=psutil.AccessDenied())
    mocker.patch("core.preflight.psutil.process_iter", return_value=[proc])
    assert any("некоторых процессов" in warning for warning in preflight_action(path, "delete"))


def test_preflight_rejects_insufficient_backup_space(tmp_path, mocker):
    path = tmp_path / "file"
    path.write_text("data")
    mocker.patch("core.preflight.psutil.process_iter", return_value=[])
    mocker.patch("core.preflight.shutil.disk_usage", return_value=SimpleNamespace(free=0))
    with pytest.raises(OSError, match="Недостаточно места"):
        preflight_action(path, "backup", tmp_path)


def test_worker_progress_counts_files_after_failure(mocker):
    group = MagicMock()
    group.selected_count.return_value = 2
    group.get_selection.return_value = (Path("original"), [Path("one"), Path("two")])
    mocker.patch("core.workers.preflight_action", side_effect=[PermissionError("denied"), []])
    apply = mocker.patch("core.workers.apply_action_to_group", return_value=(1, []))
    worker = ApplyWorker([group], "delete", None, None, True)
    worker.progress = MagicMock()
    worker.finished_ok = MagicMock()
    worker.run()
    assert worker.progress.emit.call_args_list == [call(1, 2), call(2, 2)]
    assert worker.finished_ok.emit.call_args.args[0] == 1
    assert len(worker.finished_ok.emit.call_args.args[1]) == 1
    assert apply.call_count == 1
    assert apply.call_args.args[5] is True


def test_worker_does_not_apply_without_warning_confirmation(mocker):
    group = MagicMock()
    group.selected_count.return_value = 1
    group.get_selection.return_value = (Path("original"), [Path("target")])
    mocker.patch("core.workers.preflight_action", return_value=["проверка недоступна"])
    apply = mocker.patch("core.workers.apply_action_to_group", return_value=(1, []))
    worker = ApplyWorker([group], "delete", None, None, False, interactive_warnings=True)
    worker.confirmation_required.connect(lambda _: worker.respond_preflight(False))
    worker.finished_ok = MagicMock()
    worker.run()
    apply.assert_not_called()
    assert worker.finished_ok.emit.call_args.args[0] == 0
    assert worker.finished_ok.emit.call_args.args[1]


def test_worker_applies_only_after_warning_confirmation(mocker):
    group = MagicMock()
    group.selected_count.return_value = 1
    group.get_selection.return_value = (Path("original"), [Path("target")])
    mocker.patch("core.workers.preflight_action", return_value=["проверка недоступна"])
    apply = mocker.patch("core.workers.apply_action_to_group", return_value=(1, []))
    worker = ApplyWorker([group], "delete", None, None, False, interactive_warnings=True)
    worker.confirmation_required.connect(lambda _: worker.respond_preflight(True))
    worker.run()
    apply.assert_called_once()


def test_worker_confirmation_is_delivered_to_gui_thread(qtbot, mocker):
    group = MagicMock()
    group.selected_count.return_value = 1
    group.get_selection.return_value = (Path("original"), [Path("target")])
    mocker.patch("core.workers.preflight_action", return_value=["проверка недоступна"])
    apply = mocker.patch("core.workers.apply_action_to_group", return_value=(1, []))
    worker = ApplyWorker([group], "delete", None, None, False, interactive_warnings=True)
    decisions = []

    def confirm(message):
        decisions.append(message)
        assert not apply.called
        worker.respond_preflight(True)

    worker.confirmation_required.connect(confirm)
    with qtbot.waitSignal(worker.finished_ok, timeout=3000):
        worker.start()
    assert worker.wait(3000)
    assert len(decisions) == 1
    apply.assert_called_once()


def test_worker_rechecks_preflight_after_user_confirmation(mocker):
    group = MagicMock()
    group.selected_count.return_value = 1
    group.get_selection.return_value = (Path("original"), [Path("target")])
    mocker.patch("core.workers.preflight_action", side_effect=[
        ["проверка недоступна"], PermissionError("файл открыт")
    ])
    apply = mocker.patch("core.workers.apply_action_to_group")
    worker = ApplyWorker([group], "delete", None, None, False, interactive_warnings=True)
    worker.confirmation_required.connect(lambda _: worker.respond_preflight(True))
    worker.finished_ok = MagicMock()
    worker.run()
    apply.assert_not_called()
    assert worker.finished_ok.emit.call_args.args[1]


def test_worker_cancel_unblocks_warning_confirmation(qtbot, mocker):
    group = MagicMock()
    group.selected_count.return_value = 1
    group.get_selection.return_value = (Path("original"), [Path("target")])
    mocker.patch("core.workers.preflight_action", return_value=["проверка недоступна"])
    apply = mocker.patch("core.workers.apply_action_to_group")
    worker = ApplyWorker([group], "delete", None, None, False, interactive_warnings=True)
    worker.confirmation_required.connect(lambda _: worker.cancel())
    with qtbot.waitSignal(worker.finished_ok, timeout=3000):
        worker.start()
    assert worker.wait(3000)
    apply.assert_not_called()


def test_worker_defaults_to_skipping_unconfirmed_warnings(mocker):
    group = MagicMock()
    group.selected_count.return_value = 1
    group.get_selection.return_value = (Path("original"), [Path("target")])
    mocker.patch("core.workers.preflight_action", return_value=["проверка недоступна"])
    apply = mocker.patch("core.workers.apply_action_to_group")
    worker = ApplyWorker([group], "delete", None, None, False)
    worker.run()
    apply.assert_not_called()


def test_profile_invalid_values_do_not_partially_modify_ui(qtbot, mocker):
    mocker.patch("gui.scan_tab.user_settings.get_scan_profiles", return_value={
        "broken": {"extensions": ["jpg"], "min_size": "bad"}
    })
    tab = ScanTab()
    qtbot.addWidget(tab)
    tab.filter_panel.ext_edit.setText("png")
    tab.profile_combo.setCurrentIndex(tab.profile_combo.findData("broken"))
    warning = mocker.patch("gui.scan_tab.QMessageBox.warning")
    tab._load_profile()
    warning.assert_called_once()
    assert tab.filter_panel.ext_edit.text() == "png"


def test_profile_rejects_invalid_target_file_without_partial_changes(qtbot, mocker):
    mocker.patch("gui.scan_tab.user_settings.get_scan_profiles", return_value={
        "broken": {"extensions": ["jpg"], "target_file": ["not", "a", "path"]}
    })
    tab = ScanTab()
    qtbot.addWidget(tab)
    tab.filter_panel.ext_edit.setText("png")
    tab.profile_combo.setCurrentIndex(tab.profile_combo.findData("broken"))
    warning = mocker.patch("gui.scan_tab.QMessageBox.warning")
    tab._load_profile()
    warning.assert_called_once()
    assert tab.filter_panel.ext_edit.text() == "png"


def test_profile_save_load_delete(qtbot, mocker):
    profiles = {}
    settings = "gui.scan_tab.user_settings"
    mocker.patch(f"{settings}.get_scan_profiles", side_effect=lambda: profiles.copy())
    mocker.patch(f"{settings}.save_scan_profile", side_effect=lambda n, p: profiles.update({n: p}))
    mocker.patch(f"{settings}.delete_scan_profile", side_effect=lambda n: profiles.pop(n))
    mocker.patch("gui.scan_tab.QInputDialog.getText", return_value=("Images", True))
    mocker.patch("gui.scan_tab.QMessageBox.question", return_value=QMessageBox.Yes)
    tab = ScanTab()
    qtbot.addWidget(tab)
    tab.filter_panel.ext_edit.setText("jpg,png")
    tab.mode_combo.setCurrentIndex(tab.mode_combo.findData("links"))
    tab.target_file_edit.setText("/some/target.jpg")
    tab._save_profile()
    tab.filter_panel.ext_edit.clear()
    tab.target_file_edit.clear()
    tab.mode_combo.setCurrentIndex(tab.mode_combo.findData("strict"))
    tab._load_profile()
    assert tab.filter_panel.get_extensions() == {".jpg", ".png"}
    assert tab.mode_combo.currentData() == "links"
    assert tab.target_file_edit.text() == "/some/target.jpg"
    tab._delete_profile()
    assert profiles == {}


def test_session_summary_and_json_cover_unexpanded_roots(qtbot, tmp_path, mocker):
    mocker.patch("gui.scan_tab.user_settings.get_scan_profiles", return_value={})
    mocker.patch("gui.scan_tab.QTimer.singleShot")
    left, right = tmp_path / "left", tmp_path / "right"
    left.mkdir()
    right.mkdir()
    first, second = left / "a.txt", right / "b.txt"
    first.write_bytes(b"same")
    second.write_bytes(b"same")
    tab = ScanTab()
    qtbot.addWidget(tab)
    tab._scan_mode = "strict"
    tab._scan_roots = [left, right]
    tab._done({"hash": [first, second]})
    session = tab._get_sess()
    assert session_summary(session) == {
        "roots": [str(left), str(right)], "groups": 1,
        "files": 2, "potential_savings": 4,
    }
    path = tmp_path / "report.dupsession.json"
    export_session_json(session, path)
    restored = load_session(path)
    assert restored.root_scan_dirs == [str(left), str(right)]
    assert len(restored.groups[0].files) == 2


def test_broken_link_session_roundtrip_and_selection(qtbot, tmp_path, mocker):
    mocker.patch("gui.scan_tab.user_settings.get_scan_profiles", return_value={})
    mocker.patch("gui.scan_tab.QTimer.singleShot")
    link = tmp_path / "broken"
    try:
        os.symlink("missing", link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Создание симлинков недоступно: {exc}")
    tab = ScanTab()
    qtbot.addWidget(tab)
    tab._scan_mode = "broken_links"
    tab._scan_roots = [tmp_path]
    tab._done({"BROKEN_LINKS": [link]})
    session = tab._get_sess()
    assert session_summary(session)["potential_savings"] == 0
    path = tmp_path / "links.dupsession.json"
    export_session_json(session, path)
    loaded = load_session(path)
    assert loaded.filters["file_snapshots"][str(link)]
    assert tab._restore_session_data(loaded) == {"BROKEN_LINKS": [link]}
    tab._populate({"BROKEN_LINKS": [link]})
    tab._on_category_expanded(tab.model.item(0).index())
    assert tab.model.item(0).child(0).child(0).path == link


def test_translation_missing_is_safe(mocker):
    mocker.patch("gui.i18n.get_language", return_value="en")
    translator = mocker.patch("gui.i18n.QTranslator").return_value
    translator.load.return_value = False
    app = MagicMock()
    assert i18n.install_saved_translation(app) is None
    app.installTranslator.assert_not_called()


def test_translation_installed_and_returned(mocker):
    mocker.patch("gui.i18n.get_language", return_value="en")
    translator = mocker.patch("gui.i18n.QTranslator").return_value
    translator.load.return_value = True
    app = MagicMock()
    assert i18n.install_saved_translation(app) is translator
    app.installTranslator.assert_called_once_with(translator)
