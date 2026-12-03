# Сведения о проекте

- Приложение на Python и PySide6: точка входа — `main.py`, логика поиска и операций — в `core/`, интерфейс — в `gui/`, CLI — в `cli/`.
- CI запускает тесты командой `pytest tests/ -q` с `QT_QPA_PLATFORM=offscreen` на Windows, Linux и macOS.
- При импорте `utils/config.py` создаются каталоги данных и логов приложения в системных путях Qt.
