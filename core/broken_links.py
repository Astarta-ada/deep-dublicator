"""Поиск и безопасное удаление неработающих символических ссылок."""

import errno
import json
import os
import stat
import sys
from pathlib import Path

from utils.history import log_action_required, mark_as_undone


def link_snapshot(path: Path):
    """Снимок ссылки без перехода к цели, пригодный для хранения в JSON."""
    path = Path(path)
    st = path.lstat()
    if not stat.S_ISLNK(st.st_mode):
        raise ValueError(f"Не является символической ссылкой: {path}")
    target = os.readlink(path)
    is_dir = bool(getattr(st, "st_file_attributes", 0) & 0x10)
    return [st.st_dev, st.st_ino, st.st_mtime_ns, target, is_dir]


def is_broken_link(path: Path) -> bool:
    """True только когда отсутствует цель, но не при отказе в доступе."""
    link_snapshot(path)
    try:
        os.stat(path)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR):
            return True
        raise
    return False


def find_broken_links(files: list[Path]) -> dict[str, list[Path]]:
    results = []
    for path in files:
        try:
            if path.is_symlink() and is_broken_link(path):
                results.append(path)
        except (OSError, ValueError):
            continue
    return {"BROKEN_LINKS": results} if results else {}


def delete_broken_link(path: Path, expected, dry_run: bool = False) -> None:
    """Удалить только ранее найденную битую ссылку, записав данные для undo."""
    path = Path(path)
    before = link_snapshot(path)
    if expected is None or list(expected) != before or not is_broken_link(path):
        raise ValueError(f"Ссылка изменилась или её цель теперь существует: {path}")
    if dry_run:
        return
    meta = json.dumps({"target": before[3], "target_is_directory": before[4]})
    action_id = log_action_required("delete_broken_link", str(path), 0, meta)
    try:
        if link_snapshot(path) != before or not is_broken_link(path):
            raise ValueError(f"Ссылка изменилась перед удалением: {path}")
        if sys.platform == "win32" and before[4]:
            os.rmdir(path)
        else:
            os.unlink(path)
    except Exception:
        mark_as_undone(action_id)
        raise
