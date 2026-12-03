"""Проверка состояния файлов перед операциями с результатами сканирования."""

import os
import stat
from pathlib import Path


def snapshot_file(path: Path) -> tuple[int, int, int, int, int]:
    """Снимок обычного файла; ссылки намеренно не принимаются."""
    st = Path(path).lstat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"Не является обычным файлом: {path}")
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def files_equal(original: Path, duplicate: Path) -> bool:
    """Сравнить файлы целиком, отказав при изменении во время чтения."""
    before_original = snapshot_file(original)
    before_duplicate = snapshot_file(duplicate)
    if before_original[2] != before_duplicate[2]:
        return False
    with open(original, "rb") as first, open(duplicate, "rb") as second:
        # Не доверяем путям, заменённым между lstat и open.
        for handle, snapshot in (
            (first, before_original), (second, before_duplicate)
        ):
            st = os.fstat(handle.fileno())
            # На Windows ctime через дескриптор может отличаться от lstat.
            if (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns) != snapshot[:4]:
                raise ValueError("Файл изменился до проверки")
        while True:
            left = first.read(1024 * 1024)
            right = second.read(1024 * 1024)
            if left != right:
                return False
            if not left:
                break
    if (
        snapshot_file(original) != before_original
        or snapshot_file(duplicate) != before_duplicate
    ):
        raise ValueError("Файл изменился во время проверки")
    return True


def validate_action(
    original: Path, duplicate: Path, action: str, mode: str,
    snapshots: dict[str, tuple] | None = None,
) -> None:
    """Отказать в операции, если результаты устарели или копии различаются."""
    for path in (original, duplicate):
        current = snapshot_file(path)
        if snapshots is not None:
            expected = snapshots.get(str(path))
            if expected is None or tuple(expected) != current:
                raise ValueError(f"Файл изменился после сканирования: {path}")
    if mode == "strict" or action in ("symlink", "hardlink"):
        if not files_equal(original, duplicate):
            raise ValueError("Файлы больше не совпадают по содержимому")
    if snapshots is not None:
        for path in (original, duplicate):
            if tuple(snapshots[str(path)]) != snapshot_file(path):
                raise ValueError(f"Файл изменился во время проверки: {path}")
