"""Предварительные проверки перед операциями над файлами."""

import logging
import os
import shutil
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None

log = logging.getLogger(__name__)


def preflight_action(path: Path, action: str, backup_dir: Path | None = None) -> list[str]:
    """Ошибка запрещает операцию; список содержит непроверенные условия."""
    path = Path(path)
    warnings = []
    if not os.path.lexists(path):
        raise FileNotFoundError(f"Файл не существует: {path}")
    if not os.access(path.parent, os.W_OK):
        raise PermissionError(f"Нет права записи в папку: {path.parent}")
    if psutil is None:
        warnings.append("Не удалось проверить открытые файлы: psutil недоступен")
    else:
        inaccessible = False
        is_open = False
        try:
            target = os.path.normcase(os.path.abspath(path))
            for proc in psutil.process_iter(["open_files"]):
                try:
                    for opened in proc.info.get("open_files") or []:
                        if os.path.normcase(os.path.abspath(opened.path)) == target:
                            is_open = True
                            break
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    inaccessible = True
                if is_open:
                    break
        except (OSError, psutil.Error) as exc:
            warnings.append(f"Не удалось полностью проверить открытые файлы: {exc}")
        if is_open:
            raise PermissionError(f"Файл открыт процессом: {path}")
        if inaccessible:
            warnings.append("Не удалось проверить открытые файлы некоторых процессов")
    if action == "backup":
        if not backup_dir:
            raise ValueError("Не указана папка бэкапа")
        parent = Path(backup_dir)
        while not parent.exists() and parent != parent.parent:
            parent = parent.parent
        if not parent.is_dir() or not os.access(parent, os.W_OK):
            raise PermissionError(f"Нет доступа к папке бэкапа: {parent}")
        if shutil.disk_usage(parent).free < path.stat().st_size:
            raise OSError(f"Недостаточно места для бэкапа: {path}")
    return warnings
