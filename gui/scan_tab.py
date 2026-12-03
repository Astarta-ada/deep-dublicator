"""Вкладка поиска дубликатов."""

import csv
import logging
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QUrl, QTimer, QModelIndex
from PySide6.QtGui import (
    QDesktopServices,
    QKeySequence,
    QShortcut,
    QStandardItemModel,
    QColor,
)
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QPushButton,
    QLabel,
    QLineEdit,
    QInputDialog,
    QListWidget,
    QCheckBox,
    QFileDialog,
    QComboBox,
    QMessageBox,
    QProgressBar,
    QSplitter,
    QMenu,
    QFrame,
    QToolButton,
    QSlider,
    QAbstractItemView,
    QTabBar,
    QTreeView,
    QHeaderView,
)


from core.session import save_session, load_session, build_session_from_groups
from core.file_validation import snapshot_file
from core.broken_links import link_snapshot
from core.scanner import normalize_roots
from core.reports import export_txt, export_html, export_deletion_list, session_summary
from core.workers import ScanWorker, ApplyWorker
from gui.filter_panel import FilterPanel
from gui.preview_panel import PreviewPanel
from gui.result_filter_bar import ResultFilterBar
from utils.helpers import human_size
from gui.models import DuplicateDelegate, DuplicateItem
from gui.dialogs import DiffDialog, SliderDialog
from utils import settings as user_settings
from utils.config import EMPTY_FILE_HASH, DEFAULT_HASH_WORKERS, AUTOSAVE_FILE
from utils.constants import (
    TEXT_EXTS,
    IMAGE_EXTS,
    get_category,
    ROLE_PATH,
    ROLE_IS_ORIGINAL,
    ROLE_IS_CHECKED,
    ROLE_IS_GROUP,
    ROLE_IS_CATEGORY,
)

log = logging.getLogger(__name__)


class ScanTab(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.worker = None
        self.apply_worker = None
        # self.groups = []
        self.last_result = {}
        self._scan_mode = None
        self._scan_snapshots = None
        self._scan_roots = []
        self._status = "Готово"
        self._sort_descending = True
        self._build_ui()
        self._setup_hotkeys()
        self.setAcceptDrops(True)

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(10)

        # --- Кнопка сворачивания настроек ---
        self.btn_toggle = QToolButton()
        self.btn_toggle.setText("⚙️ Настройки (Свернуть)")
        self.btn_toggle.setCheckable(True)
        self.btn_toggle.setChecked(True)
        self.btn_toggle.setStyleSheet(
            "QToolButton { border: none; font-weight: bold; color: #2563eb; }"
        )
        self.btn_toggle.setCursor(Qt.PointingHandCursor)
        self.btn_toggle.clicked.connect(self._toggle_settings)
        root.addWidget(self.btn_toggle)

        # --- Контейнер настроек ---
        self.settings_widget = QWidget()
        settings = QVBoxLayout(self.settings_widget)
        settings.setContentsMargins(0, 0, 0, 0)
        settings.setSpacing(10)

        # Путь
        top = QHBoxLayout()
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText(
            self.tr("Директория для поиска или перетащите папку сюда…")
        )
        top.addWidget(QLabel(self.tr("Папка:")))
        top.addWidget(self.path_edit, 1)
        browse_btn = QPushButton(self.tr("Обзор…"))
        browse_btn.clicked.connect(self._browse)
        top.addWidget(browse_btn)
        settings.addLayout(top)
        self.extra_roots = QListWidget()
        self.extra_roots.setMaximumHeight(90)
        settings.addWidget(self.extra_roots)
        root_buttons = QHBoxLayout()
        add_root = QPushButton(self.tr("Добавить папку…"))
        add_root.clicked.connect(self._add_root)
        remove_root = QPushButton(self.tr("Убрать выбранную папку"))
        remove_root.clicked.connect(self._remove_root)
        root_buttons.addWidget(add_root)
        root_buttons.addWidget(remove_root)
        root_buttons.addStretch()
        settings.addLayout(root_buttons)

        # Режим и чекбоксы
        mode_row = QHBoxLayout()
        self.mode_combo = QComboBox()
        self.mode_combo.addItem(self.tr("Точные дубликаты (Хеш)"), "strict")
        self.mode_combo.addItem(self.tr("Похожие фото (pHash)"), "similar_img")
        self.mode_combo.addItem(self.tr("Похожие видео"), "similar_vid")
        self.mode_combo.addItem(self.tr("Аудио по тегам"), "audio")
        self.mode_combo.addItem(self.tr("По имени файла"), "name")
        self.mode_combo.addItem(self.tr("Мусорные файлы (Нули)"), "zero")
        self.mode_combo.addItem(self.tr("🔗 Поиск ссылок (Links)"), "links")
        self.mode_combo.addItem(self.tr("Битые символические ссылки"), "broken_links")
        self.mode_combo.currentIndexChanged.connect(self._mode_changed)

        self.algorithm_combo = QComboBox()
        self.algorithm_combo.addItem("xxHash (Самый быстрый)", "xxhash")
        self.algorithm_combo.addItem("MD5 (Стандартный)", "md5")
        self.algorithm_combo.addItem("SHA-256 (Надёжный)", "sha256")

        mode_row.addWidget(QLabel("Алгоритм:"))
        mode_row.addWidget(self.algorithm_combo)
        mode_row.addSpacing(16)

        self.phash_lbl = QLabel("Порог:")
        self.phash_lbl.hide()
        self.phash_slider = QSlider(Qt.Horizontal)
        self.phash_slider.setRange(0, 20)
        self.phash_slider.setValue(8)
        self.phash_slider.setFixedWidth(100)
        self.phash_slider.hide()

        mode_row.addWidget(QLabel("Режим:"))
        mode_row.addWidget(self.mode_combo)
        mode_row.addWidget(self.phash_lbl)
        mode_row.addWidget(self.phash_slider)
        mode_row.addSpacing(16)

        self.rec_cb = QCheckBox("Рекурсивно")
        self.rec_cb.setChecked(True)
        self.cache_cb = QCheckBox("Кэш")
        self.cache_cb.setChecked(True)
        mode_row.addWidget(self.rec_cb)
        mode_row.addWidget(self.cache_cb)
        mode_row.addStretch()
        settings.addLayout(mode_row)

        # Глобы
        self.glob_edit = QLineEdit()
        self.glob_edit.setPlaceholderText(
            "Исключить по маске (glob): *.tmp, ~$*, desktop.ini"
        )
        settings.addWidget(self.glob_edit)

        # Целевой файл (для ссылок)
        self.target_file_layout = QHBoxLayout()
        self.target_file_edit = QLineEdit()
        self.target_file_edit.setPlaceholderText(
            "Выберите файл, ссылки на который нужно найти..."
        )
        btn_browse_target = QPushButton("Выбрать файл…")
        btn_browse_target.clicked.connect(self._browse_target_file)
        self.target_file_layout.addWidget(QLabel("Целевой файл:"))
        self.target_file_layout.addWidget(self.target_file_edit, 1)
        self.target_file_layout.addWidget(btn_browse_target)

        self.target_file_container = QWidget()
        self.target_file_container.setLayout(self.target_file_layout)
        self.target_file_container.hide()
        settings.addWidget(self.target_file_container)

        # Фильтры
        self.filter_panel = FilterPanel()
        settings.addWidget(self.filter_panel)
        profiles_row = QHBoxLayout()
        self.profile_combo = QComboBox()
        self.profile_combo.addItem(self.tr("Выберите профиль"), "")
        for name in sorted(user_settings.get_scan_profiles()):
            self.profile_combo.addItem(name, name)
        save_profile = QPushButton(self.tr("Сохранить профиль…"))
        save_profile.clicked.connect(self._save_profile)
        load_profile = QPushButton(self.tr("Загрузить профиль"))
        load_profile.clicked.connect(self._load_profile)
        delete_profile = QPushButton(self.tr("Удалить профиль"))
        delete_profile.clicked.connect(self._delete_profile)
        profiles_row.addWidget(self.profile_combo)
        profiles_row.addWidget(save_profile)
        profiles_row.addWidget(load_profile)
        profiles_row.addWidget(delete_profile)
        settings.addLayout(profiles_row)
        root.addWidget(self.settings_widget)

        # --- Кнопка поиска (всегда на виду) ---
        self.scan_btn = QPushButton(self.tr("🔍  Найти дубликаты"))
        self.scan_btn.setProperty("class", "primary")
        self.scan_btn.setMinimumHeight(44)
        self.scan_btn.setCursor(Qt.PointingHandCursor)
        self.scan_btn.clicked.connect(self._start)
        root.addWidget(self.scan_btn)

        # Статус и прогресс
        self.status = QLabel(self._status)
        self.status.setObjectName("statusLabel")
        root.addWidget(self.status)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.hide()
        root.addWidget(self.progress)

        # Фильтр результатов
        self.res_filter = ResultFilterBar()
        self.res_filter.filters_changed.connect(self._apply_filter)
        root.addWidget(self.res_filter)

        # Инструменты
        tools = QHBoxLayout()
        self.sort_btn = QPushButton("↕ Сортировать (↓)")
        self.sort_btn.clicked.connect(self._sort)

        self.collapse_btn = QPushButton("⯅ Свернуть все")
        self.collapse_btn.setCheckable(True)
        self.collapse_btn.toggled.connect(self._collapse)

        self.dry_run = QCheckBox("Симуляция (Dry-run)")
        self.dry_run.setChecked(False)
        self.dry_run.setToolTip(
            "Показать, что будет сделано, но не удалять файлы"
        )

        self.vt_btn = QPushButton("🛡 VirusTotal")
        self.vt_btn.setToolTip("Проверить хеш первого файла в базе VirusTotal")
        self.vt_btn.clicked.connect(self._check_vt)

        tools.addWidget(self.sort_btn)
        tools.addWidget(self.collapse_btn)
        tools.addWidget(self.dry_run)
        tools.addWidget(self.vt_btn)
        tools.addStretch()
        root.addLayout(tools)

        # --- Вкладки категорий ---
        self.category_tabs = QTabBar()
        self.category_tabs.setExpanding(False)
        self.category_tabs.setDrawBase(False)
        self.category_tabs.setStyleSheet(
            "QTabBar::tab { padding: 6px 12px; margin-right: 4px; }"
        )
        self.category_tabs.currentChanged.connect(self._apply_category_filter)
        root.addWidget(self.category_tabs)

        # Сплиттер (Список + Превью)
        split = QSplitter(Qt.Horizontal)

        self.tree = QTreeView()
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tree.clicked.connect(self._on_tree_click)
        self.tree.setItemDelegateForColumn(0, DuplicateDelegate(self.tree))
        self.tree.expanded.connect(self._on_category_expanded)

        self.model = QStandardItemModel()
        self.model.setHorizontalHeaderLabels(["Файл / Группа"])
        self.tree.setModel(self.model)
        self.tree.header().setSectionResizeMode(QHeaderView.Stretch)

        split.addWidget(self.tree)

        # Добавляем превью в сплиттер
        self.preview = PreviewPanel()
        split.addWidget(self.preview)

        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        split.setSizes([720, 320])
        root.addWidget(split, 1)

        # Панель действий
        actions = QHBoxLayout()
        actions.setSpacing(8)

        self.action_combo = QComboBox()
        self.action_combo.addItem(self.tr("Удалить в корзину"), "trash")
        self.action_combo.addItem(self.tr("Удалить навсегда"), "delete")
        self.action_combo.addItem(self.tr("Заменить симлинком"), "symlink")
        self.action_combo.addItem(self.tr("Заменить хардлинком"), "hardlink")
        self.action_combo.addItem(self.tr("Переместить в бэкап…"), "backup")
        self.action_combo.addItem(self.tr("Переименовать копии"), "rename")

        actions.addWidget(QLabel("Действие:"))
        actions.addWidget(self.action_combo)

        self.select_all_btn = QPushButton("☑ Отметить все")
        self.select_all_btn.clicked.connect(self._sel_all)
        actions.addStretch()
        actions.addWidget(self.select_all_btn)

        self.btn_apply = QPushButton("Применить к отмеченным")
        self.btn_apply.setProperty("class", "danger")
        self.btn_apply.setCursor(Qt.PointingHandCursor)
        self.btn_apply.clicked.connect(self._apply)
        actions.addWidget(self.btn_apply)

        exp_btn = QPushButton("Экспорт ▾")
        em = QMenu(exp_btn)
        em.addAction("💾 Сохранить сессию", self._save_sess)
        em.addAction("📂 Загрузить сессию", self._load_sess)
        em.addSeparator()
        em.addAction("📊 CSV-отчёт", self._exp_csv)
        em.addAction("📄 HTML-отчёт", self._exp_html)
        em.addAction("📄 Текстовый отчёт", self._exp_report_txt)
        em.addAction("📋 Список на удаление (.txt)", self._exp_txt)
        em.addAction("💻 Скрипт для удаления (.bat)", self._exp_script)
        exp_btn.setMenu(em)
        actions.addWidget(exp_btn)

        root.addLayout(actions)

    def _setup_hotkeys(self):
        QShortcut(QKeySequence("F5"), self, activated=self._start)
        QShortcut(
            QKeySequence("Ctrl+F"),
            self,
            activated=lambda: self.res_filter.search.setFocus(),
        )
        QShortcut(QKeySequence("Delete"), self, activated=self._apply)

    def _toggle_settings(self, checked: bool):
        self.settings_widget.setVisible(checked)
        self.btn_toggle.setText(
            "⚙️ Настройки (Свернуть)"
            if checked
            else "⚙️ Настройки (Развернуть)"
        )

    def _mode_changed(self, idx):
        mode = self.mode_combo.currentData()
        show_phash = mode in ("similar_img", "similar_vid")
        self.phash_lbl.setVisible(show_phash)
        self.phash_slider.setVisible(show_phash)
        self.target_file_container.setVisible(mode == "links")

    def _browse_target_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Выберите файл")
        if path:
            self.target_file_edit.setText(path)

    def _browse(self):
        d = QFileDialog.getExistingDirectory(
            self, "Выберите директорию", self.path_edit.text() or ""
        )
        if d:
            self.path_edit.setText(d)

    def _save_profile(self):
        name, ok = QInputDialog.getText(self, "Профиль", "Название профиля:")
        if not ok or not name.strip():
            return
        name = name.strip()
        profiles = user_settings.get_scan_profiles()
        if name in profiles and QMessageBox.question(
            self, "Профиль", "Заменить существующий профиль?"
        ) != QMessageBox.Yes:
            return
        profile = self.filter_panel.as_dict()
        profile.update({"recursive": self.rec_cb.isChecked(), "cache": self.cache_cb.isChecked(),
                        "mode": self.mode_combo.currentData(), "algorithm": self.algorithm_combo.currentData(),
                        "globs": self.glob_edit.text(), "phash": self.phash_slider.value(),
                        "target_file": self.target_file_edit.text()})
        user_settings.save_scan_profile(name, profile)
        if self.profile_combo.findData(name) < 0:
            self.profile_combo.addItem(name, name)
        self.profile_combo.setCurrentIndex(self.profile_combo.findData(name))

    def _load_profile(self):
        profile = user_settings.get_scan_profiles().get(self.profile_combo.currentData())
        if not profile:
            return
        try:
            extensions = profile.get("extensions", [])
            if not isinstance(extensions, list) or not all(isinstance(x, str) for x in extensions):
                raise ValueError("extensions")
            sizes = (int(profile.get("min_size", 1)), int(profile.get("max_size") or 0))
            phash = int(profile.get("phash", 8))
            if any(not 0 <= value <= 1_000_000_000 for value in sizes):
                raise ValueError("size")
            if sizes[1] and sizes[0] > sizes[1]:
                raise ValueError("size range")
            if not self.phash_slider.minimum() <= phash <= self.phash_slider.maximum():
                raise ValueError("phash")
            for key in ("include_empty", "recursive", "cache"):
                if key in profile and not isinstance(profile[key], bool):
                    raise ValueError(key)
            if not isinstance(profile.get("globs", ""), str):
                raise ValueError("globs")
            if not isinstance(profile.get("target_file", ""), str):
                raise ValueError("target_file")
            combo_values = []
            for combo, key in ((self.mode_combo, "mode"), (self.algorithm_combo, "algorithm")):
                idx = combo.findData(profile.get(key))
                if key in profile and idx < 0:
                    raise ValueError(key)
                combo_values.append((combo, idx))
        except (TypeError, ValueError):
            QMessageBox.warning(self, "Профиль", "Некорректные настройки профиля")
            return
        self.filter_panel.ext_edit.setText(", ".join(extensions))
        self.filter_panel.min_size_spin.setValue(sizes[0])
        self.filter_panel.max_size_spin.setValue(sizes[1])
        self.filter_panel.include_empty_cb.setChecked(profile.get("include_empty", False))
        self.rec_cb.setChecked(profile.get("recursive", True))
        self.cache_cb.setChecked(profile.get("cache", True))
        for combo, idx in combo_values:
            if idx >= 0:
                combo.setCurrentIndex(idx)
        self.glob_edit.setText(profile.get("globs", ""))
        self.phash_slider.setValue(phash)
        self.target_file_edit.setText(profile.get("target_file", ""))

    def _delete_profile(self):
        name = self.profile_combo.currentData()
        if not name:
            return
        if QMessageBox.question(self, "Профиль", f"Удалить профиль «{name}»?") != QMessageBox.Yes:
            return
        user_settings.delete_scan_profile(name)
        self.profile_combo.removeItem(self.profile_combo.currentIndex())

    def _add_root(self):
        path = QFileDialog.getExistingDirectory(self, "Добавить папку")
        if path:
            self.extra_roots.addItem(path)

    def _remove_root(self):
        row = self.extra_roots.currentRow()
        if row >= 0:
            self.extra_roots.takeItem(row)

    def _selected_roots(self):
        paths = [self.path_edit.text().strip()]
        paths.extend(self.extra_roots.item(i).text() for i in range(self.extra_roots.count()))
        return [Path(p) for p in paths if p]

    def _start(self):

        # Если предыдущий поток еще работает - останавливаем его
        if self.worker and self.worker.isRunning():
            self.worker.cancel()
            self.worker.wait()

        roots = self._selected_roots()
        if not roots or any(not p.is_dir() for p in roots):
            QMessageBox.warning(
                self, "Ошибка", "Укажите существующие директории"
            )
            return
        roots = normalize_roots(roots, recursive=self.rec_cb.isChecked())
        self._scan_roots = roots

        self._clear()
        self.scan_btn.setEnabled(False)
        self.progress.show()
        self.progress.setValue(0)

        self.btn_toggle.setChecked(False)
        self._toggle_settings(False)

        globs = [
            g.strip() for g in self.glob_edit.text().split(",") if g.strip()
        ]
        target_file = (
            self.target_file_edit.text().strip()
            if self.mode_combo.currentData() == "links"
            else None
        )

        # Спиннер в трее
        main_win = self.window()
        if hasattr(main_win, "start_tray_spinner"):
            main_win.start_tray_spinner()

        self._scan_mode = self.mode_combo.currentData()
        self._scan_snapshots = None
        self.worker = ScanWorker(
            roots,
            self.rec_cb.isChecked(),
            self.filter_panel.get_min_size(),
            self.filter_panel.get_max_size(),
            self.filter_panel.get_extensions(),
            self.filter_panel.include_empty(),
            self.cache_cb.isChecked(),
            self.mode_combo.currentData(),
            globs,
            self.phash_slider.value(),
            algorithm=self.algorithm_combo.currentData(),
            target_file=target_file,
        )
        self.worker.progress_msg.connect(self.status.setText)
        self.worker.progress_bytes.connect(self._prog_bytes)
        self.worker.finished_ok.connect(self._done)
        self.worker.failed.connect(self._on_failed)
        self.worker.start()

    def _prog_bytes(self, stage, done, total, eta, current_file=""):
        try:
            if total > 0:
                pct = max(0, min(100, int(100 * done / total)))
                self.progress.setValue(pct)

                # Безопасное форматирование ETA
                e_str = (
                    f"{int(eta//60)}м {int(eta%60)}с"
                    if eta > 0 and eta != float("inf")
                    else "0с"
                )

                stage_ru = {
                    "quick_hash": "быстрый хеш",
                    "full_hash": "полный хеш",
                }.get(stage, stage)
                file_part = ""
                if current_file:
                    name = current_file
                    if len(name) > 35:
                        name = name[:32] + "…"
                    file_part = f" | {name}"

                self.progress.setFormat(
                    f"{stage_ru}{file_part}  | осталось: {e_str}"
                )
        except (OverflowError, ValueError, ZeroDivisionError):
            pass

    def _on_failed(self, msg: str):
        self.progress.hide()
        self.scan_btn.setEnabled(True)
        self.btn_toggle.setChecked(True)
        self._toggle_settings(True)

        main_win = self.window()
        if hasattr(main_win, "stop_tray_spinner"):
            main_win.stop_tray_spinner()

        QMessageBox.critical(self, "Ошибка", msg)

    def _done(self, res):
        self.progress.hide()
        self.scan_btn.setEnabled(True)
        self.last_result = res
        self._scan_snapshots = {}
        for paths in res.values():
            for path in paths:
                try:
                    self._scan_snapshots[str(path)] = (
                        link_snapshot(path) if self._scan_mode == "broken_links"
                        else snapshot_file(path)
                    )
                except (OSError, ValueError):
                    pass

        main_win = self.window()
        if hasattr(main_win, "stop_tray_spinner"):
            main_win.stop_tray_spinner()

        if not res:
            self._status = "Дубликаты не найдены 🎉"
            self.status.setText(self._status)
            return

        self._status = f"Найдено групп: {len(res)}, файлов: {sum(len(v) for v in res.values())}"
        self.status.setText(self._status)
        self._populate(res)
        summary = session_summary(self._get_sess())
        self._status += f" | возможная экономия: {human_size(summary['potential_savings'])}"
        self.status.setText(self._status)

        # --- АВТОСОХРАНЕНИЕ ---
        QTimer.singleShot(1000, self._do_autosave)

        # Уведомление в трей
        if hasattr(main_win, "notify"):
            main_win.notify("Поиск завершен", f"Найдено групп: {len(res)}")

    def restore_autosave(self):
        """Загружает сессию из автосохранения."""
        if not AUTOSAVE_FILE.exists():
            return
        try:
            s = load_session(AUTOSAVE_FILE)
            res = self._restore_session_data(s)

            if res:
                self._status = f"Восстановлено из кэша: {len(res)} групп"
                self.status.setText(self._status)
                self._populate(res, keep_orig=True)
        except Exception as e:
            log.error("Не удалось восстановить сессию: %s", e)

    def _populate(self, res, keep_orig=False):
        self.model.clear()
        self.model.setHorizontalHeaderLabels(["Файл / Группа"])
        self.last_result = res
        self._raw_cats = {}

        cats = {}
        for h, paths in res.items():
            if not paths:
                continue
            if h == EMPTY_FILE_HASH:
                c = "📭 Пустые файлы"
            elif h == "ZERO_FILL":
                c = "🗑 Мусорные файлы"
            elif h == "LINKS":
                c = "🔗 Ссылки на файл"
            elif h == "BROKEN_LINKS":
                c = "🔗 Битые ссылки"
            else:
                c = get_category(paths[0].suffix)
            cats.setdefault(c, []).append((h, paths))

        self.category_tabs.blockSignals(True)
        while self.category_tabs.count() > 0:
            self.category_tabs.removeTab(0)
        self.category_tabs.addTab("Все")
        for c_name in sorted(cats.keys()):
            self.category_tabs.addTab(c_name)
        self.category_tabs.setCurrentIndex(0)
        self.category_tabs.blockSignals(False)

        root = self.model.invisibleRootItem()
        for c_name in sorted(cats.keys()):
            cat_item = DuplicateItem(
                f"{c_name} ({len(cats[c_name])} групп)", is_category=True
            )
            cat_item.setBackground(QColor("#e2e8f0"))
            # Пасхалка для пагинации: сохраняем данные в категорию
            self._raw_cats[c_name] = cats[c_name]
            # Добавляем пустышку, чтобы появилась стрелочка раскрытия
            cat_item.appendRow(DuplicateItem("Загрузка...", is_group=True))
            root.appendRow(cat_item)

    def _on_category_expanded(self, index):
        """Ленивая загрузка групп при раскрытии категории."""
        cat_item = self.model.itemFromIndex(index)
        if not cat_item or not cat_item.is_category:
            return

        if cat_item.rowCount() > 1 or (
            cat_item.rowCount() == 1
            and cat_item.child(0).text() != "Загрузка..."
        ):
            return

        cat_item.removeRow(0)

        c_name = cat_item.text().split(" (")[0]
        groups_data = self._raw_cats.get(c_name, [])

        # Чанкинг - добавляем группы порциями, чтобы не вешать UI
        def add_chunk(start_idx):
            for i in range(start_idx, min(start_idx + 50, len(groups_data))):
                h, paths = groups_data[i]
                try:
                    size_str = human_size(paths[0].lstat().st_size) if paths else "?"
                except OSError:
                    size_str = "?"
                group_item = DuplicateItem(
                    f"Группа ({len(paths)} шт) — {size_str}", is_group=True
                )
                group_item.hash_key = h
                for j, p in enumerate(paths):
                    file_item = DuplicateItem(str(p), path=p)
                    file_item.setData(j == 0 and h != "BROKEN_LINKS", ROLE_IS_ORIGINAL)
                    file_item.setData(j != 0 or h == "BROKEN_LINKS", ROLE_IS_CHECKED)
                    group_item.appendRow(file_item)
                cat_item.appendRow(group_item)

            if start_idx + 50 < len(groups_data):
                QTimer.singleShot(10, lambda: add_chunk(start_idx + 50))

        add_chunk(0)
        self.tree.expand(index)
        self._update_selection_status()

    def _clear(self):
        self.model.clear()
        self.model.setHorizontalHeaderLabels(["Файл / Группа"])
        self.preview.clear()
        self.last_result = {}

    def _sel_all(self):
        root = self.model.invisibleRootItem()
        all_checked = True
        for i in range(root.rowCount()):
            cat = root.child(i)
            for j in range(cat.rowCount()):
                grp = cat.child(j)
                for k in range(grp.rowCount()):
                    f = grp.child(k)
                    if not f.data(ROLE_IS_ORIGINAL) and not f.data(
                        ROLE_IS_CHECKED
                    ):
                        all_checked = False
                        break

        select = not all_checked

        for i in range(root.rowCount()):
            cat = root.child(i)
            for j in range(cat.rowCount()):
                grp = cat.child(j)
                for k in range(grp.rowCount()):
                    f = grp.child(k)
                    if not f.data(ROLE_IS_ORIGINAL):
                        f.setData(select, ROLE_IS_CHECKED)

        self._update_selection_status()

    def _update_selection_status(self):
        total_checked = 0
        total_possible = 0
        root = self.model.invisibleRootItem()

        for i in range(root.rowCount()):
            cat_item = root.child(i)
            for j in range(cat_item.rowCount()):
                group_item = cat_item.child(j)
                for k in range(group_item.rowCount()):
                    file_item = group_item.child(k)
                    total_possible += 1
                    if file_item.data(ROLE_IS_CHECKED):
                        total_checked += 1

        # Вычитаем количество оригиналов из общего числа возможных
        total_possible -= self._count_groups()

        if total_checked > 0:
            self.select_all_btn.setText("☐ Снять все")
        else:
            self.select_all_btn.setText("☑ Отметить все")

        self.status.setText(f"{self._status} | отмечено: {total_checked}")

    def _count_groups(self):
        count = 0
        root = self.model.invisibleRootItem()
        for i in range(root.rowCount()):
            count += root.child(i).rowCount()
        return count

    def _apply_category_filter(self, index):
        """Скрывает/показывает группы в зависимости от выбранной вкладки."""
        if index < 0:
            return

        selected_cat = self.category_tabs.tabText(index)
        root = self.model.invisibleRootItem()

        for i in range(root.rowCount()):
            cat_item = root.child(i)
            is_match = selected_cat == "Все" or cat_item.text().startswith(
                selected_cat
            )
            self.tree.setRowHidden(i, QModelIndex(), not is_match)

    def _apply_filter(self):
        root = self.model.invisibleRootItem()
        for i in range(root.rowCount()):
            cat_item = root.child(i)
            for j in range(cat_item.rowCount()):
                grp_item = cat_item.child(j)

                orig = None
                paths = []
                savings = 0
                for k in range(grp_item.rowCount()):
                    f = grp_item.child(k)
                    paths.append(f.path)
                    if f.data(ROLE_IS_ORIGINAL):
                        orig = f.path
                    elif f.data(ROLE_IS_CHECKED):
                        try:
                            savings += f.path.stat().st_size
                        except:
                            pass

                matches = self.res_filter.matches(savings, paths)
                self.tree.setRowHidden(j, cat_item.index(), not matches)

    def _sort(self):
        self._sort_descending = not self._sort_descending
        arrow = "↓" if self._sort_descending else "↑"
        self.sort_btn.setText(f"↕ Сортировать ({arrow})")

        def get_savings(item):
            h, paths = item
            if not paths or h in (EMPTY_FILE_HASH, "ZERO_FILL"):
                return 0
            try:
                return paths[0].stat().st_size * (len(paths) - 1)
            except OSError:
                return 0

        sorted_res = dict(
            sorted(
                self._collect_results().items(),
                key=get_savings,
                reverse=self._sort_descending,
            )
        )
        self._populate(sorted_res, keep_orig=True)

    def _collapse(self, c):
        if c:
            self.tree.collapseAll()
        else:
            self.tree.expandAll()

    def _diff(self, o, d):
        if o.suffix.lower() in TEXT_EXTS and d.suffix.lower() in TEXT_EXTS:
            DiffDialog(o, d, self).exec()
        elif o.suffix.lower() in IMAGE_EXTS:
            SliderDialog(str(o), str(d), self).exec()

    def _on_tree_click(self, index):
        item = self.model.itemFromIndex(index)
        if item and item.path:
            self.preview.show_file(item.path)

    def _apply(self):
        act = self.action_combo.currentData()
        dry = self.dry_run.isChecked()

        groups_to_process = []
        root = self.model.invisibleRootItem()

        for i in range(root.rowCount()):
            cat = root.child(i)
            for j in range(cat.rowCount()):
                grp = cat.child(j)
                orig = None
                targets = []
                for k in range(grp.rowCount()):
                    f = grp.child(k)
                    if f.data(ROLE_IS_ORIGINAL):
                        orig = f.path
                    elif f.data(ROLE_IS_CHECKED):
                        targets.append(f.path)
                if self._scan_mode == "broken_links" and targets:
                    groups_to_process.append((None, targets))
                elif orig and targets:
                    groups_to_process.append((orig, targets))

        if not groups_to_process:
            QMessageBox.information(
                self, "Ничего не выбрано", "Отметьте файлы для обработки."
            )
            return
        if not self._scan_mode or not isinstance(self._scan_snapshots, dict):
            QMessageBox.warning(
                self, "Требуется сканирование",
                "В сессии нет данных проверки файлов. Выполните поиск заново.",
            )
            return
        if self._scan_mode == "broken_links" and act != "delete":
            QMessageBox.warning(self, "Битые ссылки", "Выберите удаление навсегда; восстановление доступно в истории.")
            return
        if not dry and self._scan_mode not in ("strict", "broken_links"):
            if QMessageBox.question(
                self, "Неточное совпадение",
                "Файлы найдены не по полному содержимому и могут различаться. Продолжить?",
            ) != QMessageBox.Yes:
                return

        bkp = None
        if act == "backup":
            d = QFileDialog.getExistingDirectory(
                self, "Выберите папку для бэкапа"
            )
            if not d:
                return
            bkp = Path(d)

        if not dry and act in ("delete", "trash"):
            confirm = QMessageBox.question(
                self,
                "Подтверждение",
                f"Вы уверены, что хотите обработать {sum(len(t) for _, t in groups_to_process)} файлов?\n"
                f"Действие: {self.action_combo.currentText()}",
            )
            if confirm != QMessageBox.Yes:
                return

        self.btn_apply.setEnabled(False)
        self.scan_btn.setEnabled(False)
        self.progress.show()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFormat("Обработка файлов: %p%")

        main_win = self.window()
        if hasattr(main_win, "start_tray_spinner"):
            main_win.start_tray_spinner()

        # Адаптер для ApplyWorker
        class DummyGroup:
            def __init__(self, orig, targets):
                self._orig = orig
                self._targets = targets

            def selected_count(self):
                return len(self._targets)

            def get_selection(self):
                return self._orig, self._targets

        adapted_groups = [DummyGroup(o, t) for o, t in groups_to_process]

        roots = self._scan_roots or self._selected_roots()
        backup_root = roots[0] if len(roots) == 1 else roots
        self.apply_worker = ApplyWorker(
            adapted_groups, act, bkp, backup_root, dry,
            mode=self._scan_mode, snapshots=self._scan_snapshots,
            interactive_warnings=True,
        )
        self._preflight_warnings = []
        self.apply_worker.warning.connect(self._preflight_warnings.append)
        self.apply_worker.confirmation_required.connect(self._confirm_preflight_warning)
        self.apply_worker.progress.connect(
            lambda cur, tot: self.progress.setValue(int(100 * cur / tot))
        )
        self.apply_worker.finished_ok.connect(self._on_apply_finished)
        self.apply_worker.start()

    def _confirm_preflight_warning(self, warning):
        answer = QMessageBox.question(
            self, "Неполная предварительная проверка",
            f"{warning}\n\nПродолжить обработку этого файла?",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        self.apply_worker.respond_preflight(answer == QMessageBox.Yes)

    def _on_apply_finished(self, total_ok, errors):
        self.progress.hide()
        self.btn_apply.setEnabled(True)
        self.scan_btn.setEnabled(True)

        main_win = self.window()
        if hasattr(main_win, "stop_tray_spinner"):
            main_win.stop_tray_spinner()

        if not self.apply_worker.dry_run:
            remaining = {}
            for key, paths in self._collect_results().items():
                existing = [p for p in paths if p.exists() or p.is_symlink()]
                if len(existing) >= (1 if key == "BROKEN_LINKS" else 2):
                    remaining[key] = existing
            self._populate(remaining, keep_orig=True)

        self._update_selection_status()
        msg = f"Успешно обработано: {total_ok}"
        if errors:
            msg += f"\nОшибок: {len(errors)}"
            for p, e in errors[:5]:
                msg += f"\n  {p}: {e}"
        warnings = getattr(self, "_preflight_warnings", [])
        if warnings:
            msg += f"\nПредупреждений предварительной проверки: {len(warnings)}"
            msg += "\n" + "\n".join(warnings[:5])
        QMessageBox.information(self, "Готово", msg)

    def _collect_results(self):
        # Данные, а не лениво создаваемые строки дерева, являются источником истины.
        result = {key: list(paths) for key, paths in self.last_result.items()}
        root = self.model.invisibleRootItem()
        for i in range(root.rowCount()):
            cat = root.child(i)
            for j in range(cat.rowCount()):
                grp = cat.child(j)
                key = getattr(grp, "hash_key", None)
                if key is None:
                    continue
                paths = [grp.child(k).path for k in range(grp.rowCount())]
                orig = next((grp.child(k).path for k in range(grp.rowCount())
                             if grp.child(k).data(ROLE_IS_ORIGINAL)), None)
                if orig and len(paths) > 1:
                    result[key] = [orig] + [p for p in paths if p != orig]
        return result

    def _get_sess(self):
        filters = self.filter_panel.as_dict()
        filters["scan_mode"] = self._scan_mode
        filters["file_snapshots"] = self._scan_snapshots
        return build_session_from_groups(
            self._collect_results(), self.path_edit.text(), filters,
            empty_hash_keys={EMPTY_FILE_HASH},
            root_dirs=[str(p) for p in (self._scan_roots or self._selected_roots())],
        )

    def _save_sess(self):
        if not self.model.rowCount():
            return
        p, _ = QFileDialog.getSaveFileName(
            self, "Сессия", "session.dupsession.json", "*.json"
        )
        if p:
            save_session(self._get_sess(), Path(p))

    def _restore_session_data(self, session):
        self._scan_mode = session.filters.get("scan_mode")
        self._scan_snapshots = session.filters.get("file_snapshots")
        roots = session.root_scan_dirs or ([session.root_scan_dir] if session.root_scan_dir else [])
        self._scan_roots = [Path(p) for p in roots]
        self.path_edit.setText(roots[0] if roots else "")
        self.extra_roots.clear()
        self.extra_roots.addItems(roots[1:])
        result = {}
        for group in session.groups:
            entries = [f for f in group.files if Path(f.path).exists() or Path(f.path).is_symlink()]
            entries.sort(key=lambda f: not f.is_original)
            if len(entries) >= (1 if group.hash_key == "BROKEN_LINKS" else 2):
                result[group.hash_key] = [Path(f.path) for f in entries]
        return result

    def _load_sess(self):
        p, _ = QFileDialog.getOpenFileName(self, "Сессия", "", "*.json")
        if p:
            s = load_session(Path(p))
            self._populate(self._restore_session_data(s), True)

    def _exp_csv(self):
        p, _ = QFileDialog.getSaveFileName(self, "CSV", "dups.csv", "*.csv")
        if p:
            with open(p, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f, delimiter=";")
                w.writerow(["Группа", "Файл", "Размер", "Дата"])
                root = self.model.invisibleRootItem()
                for i in range(root.rowCount()):
                    cat = root.child(i)
                    for j in range(cat.rowCount()):
                        grp = cat.child(j)
                        for k in range(grp.rowCount()):
                            path = grp.child(k).path
                            try:
                                st = path.stat()
                                w.writerow(
                                    [
                                        j,
                                        str(path),
                                        st.st_size,
                                        datetime.fromtimestamp(
                                            st.st_ctime
                                        ).strftime("%Y-%m-%d"),
                                    ]
                                )
                            except:
                                pass

    def _exp_html(self):
        p, _ = QFileDialog.getSaveFileName(
            self, "HTML", "report.html", "*.html"
        )
        if p:
            export_html(self._get_sess(), Path(p))

    def _exp_report_txt(self):
        p, _ = QFileDialog.getSaveFileName(
            self, "Текстовый отчёт", "report.txt", "*.txt"
        )
        if p:
            export_txt(self._get_sess(), Path(p))

    def _exp_txt(self):
        p, _ = QFileDialog.getSaveFileName(
            self, "Список", "delete.txt", "*.txt"
        )
        if p:
            export_deletion_list(self._get_sess(), Path(p))

    def _exp_script(self):
        p, _ = QFileDialog.getSaveFileName(
            self, "Скрипт", "delete.bat", "*.bat"
        )
        if p:
            with open(p, "w", encoding="utf-8") as f:
                f.write("@echo off\n")
                root = self.model.invisibleRootItem()
                for i in range(root.rowCount()):
                    cat = root.child(i)
                    for j in range(cat.rowCount()):
                        grp = cat.child(j)
                        for k in range(grp.rowCount()):
                            f_item = grp.child(k)
                            if f_item.data(ROLE_IS_CHECKED):
                                f.write(f'del "{f_item.path}"\n')

    def _check_vt(self):
        import requests
        from utils.settings import get_vt_api_key, set_vt_api_key
        from core.hasher import hash_file

        api_key = get_vt_api_key()
        if not api_key:
            from PySide6.QtWidgets import QInputDialog

            key, ok = QInputDialog.getText(
                self, "VirusTotal API", "Введите API-ключ VirusTotal:"
            )
            if ok and key:
                set_vt_api_key(key)
                api_key = key
            else:
                return

        if self.model.rowCount() == 0:
            return
        first_file = self.model.item(0, 0).child(0).child(0).path

        h = hash_file(first_file)
        if not h:
            return

        self.status.setText("Запрос к VirusTotal...")
        try:
            r = requests.get(
                f"https://www.virustotal.com/api/v3/files/{h}",
                headers={"x-apikey": api_key},
            )
            if r.status_code == 200:
                stats = r.json()["data"]["attributes"]["last_analysis_stats"]
                msg = f"Файл: {first_file.name}\nБезопасно: {stats['harmless']}\nВредоносно: {stats['malicious']}\nПодозрительно: {stats['suspicious']}"
                QMessageBox.information(self, "VirusTotal", msg)
            elif r.status_code == 404:
                QMessageBox.information(
                    self,
                    "VirusTotal",
                    "Файл еще не загружен в базу VirusTotal.",
                )
            else:
                QMessageBox.warning(
                    self, "Ошибка", f"Ошибка API: {r.status_code}"
                )
        except Exception as e:
            QMessageBox.critical(self, "Ошибка", str(e))
        self.status.setText(self._status)

    def _do_autosave(self):
        """Фоновое (отложенное) сохранение сессии."""
        if self.model.rowCount() == 0:
            return
        try:
            save_session(self._get_sess(), AUTOSAVE_FILE)
            log.info("Автосохранение завершено.")
        except Exception as e:
            log.error("Не удалось автосохранить сессию: %s", e)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            for url in e.mimeData().urls():
                if url.isLocalFile() and Path(url.toLocalFile()).is_dir():
                    e.acceptProposedAction()
                    return
        e.ignore()

    def dropEvent(self, e):
        for url in e.mimeData().urls():
            if url.isLocalFile():
                p = Path(url.toLocalFile())
                if p.is_dir():
                    self.path_edit.setText(str(p))
                    e.acceptProposedAction()
                    return
        e.ignore()
