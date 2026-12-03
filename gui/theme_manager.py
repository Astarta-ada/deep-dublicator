"""Управление визуальными темами приложения (применение + сохранение)."""

import logging

from PySide6.QtCore import QSettings, QObject, Signal, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from gui.theme import THEMES, DEFAULT_THEME, build_stylesheet
from utils.config import (
    ORG_NAME,
    APP_NAME,
    SETTINGS_THEME_KEY,
    get_resource_path,
)

log = logging.getLogger(__name__)


class ThemeManager(QObject):
    """Синглтон-помощник: применяет тему ко всему приложению."""

    theme_changed = Signal(str)  # ключ темы

    _instance: "ThemeManager | None" = None

    @classmethod
    def instance(cls) -> "ThemeManager":
        if cls._instance is None:
            cls._instance = ThemeManager()
        return cls._instance

    def __init__(self):
        super().__init__()
        self._settings = QSettings(ORG_NAME, APP_NAME)
        self._current = self._settings.value(SETTINGS_THEME_KEY, DEFAULT_THEME)
        if self._current not in THEMES and self._current != "system":
            self._current = DEFAULT_THEME
        app = QApplication.instance()
        if app is not None:
            hints = app.styleHints()
            if hasattr(hints, "colorSchemeChanged"):
                hints.colorSchemeChanged.connect(self._system_changed)

    # ---------- публичное API ----------

    @property
    def current(self) -> str:
        """Ключ текущей активной темы."""
        return self._current

    def available(self) -> dict[str, str]:
        """Возвращает словарь {ключ: человекочитаемое имя} для всех доступных тем."""
        return {"system": "Системная", **{k: v["name"] for k, v in THEMES.items()}}

    def apply(self, theme_key: str) -> None:
        """Применяет тему ко всему приложению и сохраняет выбор."""
        if theme_key not in THEMES and theme_key != "system":
            log.warning("Неизвестная тема: %s — пропускаю", theme_key)
            return

        app = QApplication.instance()
        if app is None:
            log.error("QApplication не создан — тема не применена")
            return

        # Сохраняем выбор system, а не вычисленную палитру.
        effective = theme_key
        if theme_key == "system":
            hints = app.styleHints()
            scheme = hints.colorScheme() if hasattr(hints, "colorScheme") else None
            effective = "dark" if scheme == Qt.ColorScheme.Dark else DEFAULT_THEME
        app.setStyleSheet(build_stylesheet(effective))
        self._current = theme_key

        # 2. Обновляем иконку главного окна
        # (Используем logo.svg, так как он адаптивный через currentColor)
        icon_path = get_resource_path("assets/logo.svg")
        if icon_path.exists():
            app.setWindowIcon(QIcon(str(icon_path)))

        # 3. Сохраняем в настройки
        self._settings.setValue(SETTINGS_THEME_KEY, theme_key)
        log.info("Тема применена: %s", theme_key)

        # 4. Оповещаем подписчиков
        self.theme_changed.emit(theme_key)

    def _system_changed(self, _scheme) -> None:
        if self._current == "system":
            self.apply("system")

    def apply_saved(self) -> None:
        """Применяет сохранённую тему при старте приложения."""
        self.apply(self._current)
