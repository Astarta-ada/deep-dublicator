"""Загрузка переводов Qt при запуске GUI."""

import logging
from PySide6.QtCore import QTranslator
from utils.config import get_resource_path
from utils.settings import get_language

log = logging.getLogger(__name__)


def install_saved_translation(app):
    """Вернуть переводчик, чтобы сохранить его до завершения приложения."""
    if get_language() == "ru":
        return None
    translator = QTranslator(app)
    catalog = get_resource_path("translations/app_en.qm")
    if not translator.load(str(catalog)):
        log.warning("Каталог перевода не найден: %s", catalog)
        return None
    app.installTranslator(translator)
    return translator
