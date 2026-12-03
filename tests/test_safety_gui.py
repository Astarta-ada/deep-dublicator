"""Регрессии сохранения результатов и очистки в GUI."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QListWidgetItem, QMessageBox

from core.file_validation import snapshot_file
from gui.junk_cleaner_tab import JunkCleanerTab
from gui.scan_tab import ScanTab
from utils.constants import ROLE_IS_ORIGINAL


def test_session_includes_unexpanded_groups_and_chosen_original(qtbot, tmp_path, mocker):
    mocker.patch("gui.scan_tab.user_settings._settings")
    tab = ScanTab()
    qtbot.addWidget(tab)
    a, b, c, d = (tmp_path / name for name in ("a.txt", "b.txt", "c.png", "d.png"))
    for path in (a, b, c, d):
        path.write_bytes(b"data")
    tab._scan_mode = "strict"
    tab._scan_snapshots = {str(p): snapshot_file(p) for p in (a, b, c, d)}
    tab._populate({"text": [a, b], "image": [c, d]})
    text_cat = next(tab.model.item(i) for i in range(tab.model.rowCount())
                    if "Документы" in tab.model.item(i).text())
    tab._on_category_expanded(text_cat.index())
    group = text_cat.child(0)
    group.child(0).setData(False, ROLE_IS_ORIGINAL)
    group.child(1).setData(True, ROLE_IS_ORIGINAL)
    session = tab._get_sess()
    assert {g.hash_key for g in session.groups} == {"text", "image"}
    text_group = next(g for g in session.groups if g.hash_key == "text")
    assert next(f.path for f in text_group.files if f.is_original) == str(b)
    assert session.filters["file_snapshots"][str(a)] == tab._scan_snapshots[str(a)]


def test_cleanup_reports_failed_files_and_keeps_category(qtbot, tmp_path, mocker):
    tab = JunkCleanerTab()
    qtbot.addWidget(tab)
    folder = tmp_path / "temp"
    folder.mkdir()
    file = folder / "busy.txt"
    file.write_bytes(b"data")
    item = QListWidgetItem("Temp Files")
    item.setData(Qt.UserRole, ("Temp Files", str(folder)))
    item.setCheckState(Qt.Checked)
    tab.list_widget.addItem(item)
    mocker.patch("gui.junk_cleaner_tab.QMessageBox.question", return_value=QMessageBox.Yes)
    info = mocker.patch("gui.junk_cleaner_tab.QMessageBox.information")
    mocker.patch("pathlib.Path.unlink", side_effect=PermissionError("busy"))
    tab._clean()
    assert file.exists()
    assert tab.list_widget.count() == 1
    assert "Ошибки" in info.call_args.args[2]
    assert "0.0 B" in info.call_args.args[2]
