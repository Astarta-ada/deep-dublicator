"""Фоновые потоки (воркеры) для приложения."""

import os
import sys
import time
import logging
import threading
from pathlib import Path
from datetime import datetime
from PySide6.QtCore import (
    QThread,
    Signal,
    QStandardPaths,
    QRunnable,
    QThreadPool,
)

from core.scanner import scan_directory, scan_directories
from core.duplicate_finder import (
    find_duplicates,
    find_similar_images,
    find_similar_videos,
    find_audio_duplicates,
    find_zero_fill_files,
    find_by_name,
    find_links_to_file,
)
from core.file_ops import apply_action_to_group, rename_duplicates
from core.broken_links import find_broken_links, delete_broken_link
from core.preflight import preflight_action
from utils.config import DEFAULT_HASH_WORKERS
from utils.helpers import get_dir_stats, format_date
from core.hasher import hash_file

log = logging.getLogger(__name__)


class ScanWorker(QThread):
    """Фоновый поток для поиска дубликатов (с поддержкой ETA)."""

    progress_msg = Signal(str)
    progress_bytes = Signal(
        str, float, float, float, str
    )  # stage, done, total, eta
    finished_ok = Signal(dict)
    failed = Signal(str)

    def __init__(
        self,
        root,
        recursive,
        min_size,
        max_size,
        extensions,
        include_empty,
        use_cache,
        mode,
        globs,
        phash,
        algorithm="sha256",
        target_file=None,
    ):
        super().__init__()
        self.root = root
        self.recursive = recursive
        self.min_size = min_size
        self.max_size = max_size
        self.extensions = extensions
        self.include_empty = include_empty
        self.use_cache = use_cache
        self.mode = mode
        self.globs = globs
        self.phash = phash
        self.algorithm = algorithm
        self.target_file = Path(target_file) if target_file else None
        self._is_cancelled = False

    def cancel(self):
        self._is_cancelled = True

    def run(self):
        try:
            if self._is_cancelled:
                return
            self.progress_msg.emit("Сканирование директории…")
            is_links = self.mode in ("links", "broken_links")

            files = []
            roots = list(self.root) if isinstance(self.root, (list, tuple)) else [self.root]
            if len(roots) == 1:
                iterator = scan_directory(
                    roots[0], self.recursive, self.min_size, self.max_size,
                    self.extensions, exclude_globs=self.globs, include_links=is_links,
                )
            else:
                iterator = scan_directories(
                    roots, recursive=self.recursive, min_size=self.min_size,
                    max_size=self.max_size, extensions=self.extensions,
                    exclude_globs=self.globs, include_links=is_links,
                )
            for f in iterator:
                if self._is_cancelled:
                    self.progress_msg.emit("Отменено.")
                    return
                files.append(f)

            self.progress_msg.emit(f"Найдено {len(files)} файлов. Анализ…")

            start = time.time()
            last_emit = 0

            def cb(stage, done, total, current_file=""):
                nonlocal last_emit
                el = time.time() - start
                speed = done / el if el > 0 else 0
                eta = (total - done) / speed if speed > 0 else 0

                now = time.time()
                if now - last_emit > 0.1 or done == total:
                    self.progress_bytes.emit(
                        stage, float(done), float(total), eta, current_file
                    )
                    last_emit = now

            if self.mode == "strict":
                res = find_duplicates(
                    files,
                    cb,
                    self.include_empty,
                    self.use_cache,
                    DEFAULT_HASH_WORKERS,
                    algorithm=self.algorithm,
                )
            elif self.mode == "similar_img":
                res = find_similar_images(files, self.phash)
            elif self.mode == "similar_vid":
                res = find_similar_videos(files, self.phash)
            elif self.mode == "audio":
                res = find_audio_duplicates(files)
            elif self.mode == "name":
                res = find_by_name(files)
            elif self.mode == "zero":
                res = find_zero_fill_files(files)
            elif self.mode == "broken_links":
                res = find_broken_links(files)
            elif self.mode == "links":
                if not self.target_file or not self.target_file.exists():
                    raise ValueError(
                        "Целевой файл не выбран или не существует"
                    )
                self.progress_msg.emit("Поиск ссылок…")
                res = find_links_to_file(self.target_file, files)
            else:
                res = {}

            self.finished_ok.emit(res)
        except Exception as e:
            log.exception("Ошибка сканирования")
            self.failed.emit(str(e))


class ApplyWorker(QThread):
    """Фоновый поток для удаления/замены файлов, чтобы интерфейс не зависал."""

    progress = Signal(int, int)
    warning = Signal(str)
    confirmation_required = Signal(str)
    finished_ok = Signal(int, list)

    def __init__(self, groups, action, backup_dir, base_root, dry_run,
                 mode="strict", snapshots=None, interactive_warnings=False):
        super().__init__()
        self.groups = groups
        self.action = action
        self.backup_dir = backup_dir
        self.base_root = base_root
        self.dry_run = dry_run
        self.mode = mode
        self.snapshots = snapshots
        self.interactive_warnings = interactive_warnings
        self._warning_event = threading.Event()
        self._warning_approved = False
        self._cancelled = False

    def respond_preflight(self, approved):
        self._warning_approved = bool(approved) and not self._cancelled
        self._warning_event.set()

    def cancel(self):
        self._cancelled = True
        self._warning_approved = False
        self._warning_event.set()

    def _confirm_warnings(self, target, warnings):
        if not self.interactive_warnings or self._cancelled:
            return False
        self._warning_approved = False
        self._warning_event.clear()
        if self._cancelled:
            return False
        self.confirmation_required.emit(f"{target}:\n" + "\n".join(warnings))
        # При отключённом интерфейсе операция не должна зависнуть навсегда.
        return self._warning_event.wait(120) and self._warning_approved and not self._cancelled

    def run(self):
        total_ok = 0
        all_errors = []
        total_targets = sum(g.selected_count() for g in self.groups)
        processed = 0

        for g in list(self.groups):
            o, targets = g.get_selection()
            if not targets:
                continue

            for index, target in enumerate(targets, 1):
                if self._cancelled:
                    break
                try:
                    warnings = preflight_action(target, self.action, self.backup_dir)
                    for message in warnings:
                        self.warning.emit(f"{target}: {message}")
                    if warnings and not self.dry_run:
                        if not self._confirm_warnings(target, warnings):
                            raise PermissionError("Операция пропущена: предварительная проверка неполная")
                        # Пока пользователь отвечал, права или состояние файла могли измениться.
                        current_warnings = preflight_action(target, self.action, self.backup_dir)
                        if any(message not in warnings for message in current_warnings):
                            raise PermissionError("Условия проверки изменились; повторите операцию")
                    if self._cancelled:
                        break
                    if self.mode == "broken_links":
                        if self.action != "delete":
                            raise ValueError("Для битых ссылок выберите удаление с восстановлением через историю")
                        delete_broken_link(target, (self.snapshots or {}).get(str(target)), self.dry_run)
                        a, b = 1, []
                    elif self.action == "rename":
                        a, b = rename_duplicates(
                            o, [target], self.dry_run, mode=self.mode,
                            snapshots=self.snapshots, start_index=index,
                        )
                    else:
                        a, b = apply_action_to_group(
                            o, [target], self.action, self.backup_dir,
                            self.base_root, self.dry_run, mode=self.mode,
                            snapshots=self.snapshots,
                        )
                except Exception as exc:
                    log.exception("Ошибка предварительной проверки или обработки %s", target)
                    a, b = 0, [(target, str(exc))]
                total_ok += a
                all_errors.extend(b)
                processed += 1
                self.progress.emit(processed, total_targets)

        self.finished_ok.emit(total_ok, all_errors)


class FolderScannerWorker(QThread):
    """Воркер для анализа диска (ленивая загрузка веток дерева)."""

    finished_ok = Signal(list)
    progress = Signal(str)

    def __init__(self, path):
        super().__init__()
        self.path = path

    def run(self):
        results = []
        try:
            with os.scandir(self.path) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            self.progress.emit(f"Сканирование: {e.name}...")

                            s, c = get_dir_stats(e.path)
                            results.append(
                                {
                                    "name": e.name,
                                    "path": e.path,
                                    "size": s,
                                    "files": c,
                                    "is_dir": True,
                                    "error": None,
                                }
                            )
                        elif e.is_file(follow_symlinks=False):
                            st = e.stat()
                            results.append(
                                {
                                    "name": e.name,
                                    "path": e.path,
                                    "size": st.st_size,
                                    "files": 1,
                                    "is_dir": False,
                                    "error": None,
                                    "mtime": st.st_mtime,
                                }
                            )
                    except (PermissionError, OSError) as exc:
                        results.append(
                            {
                                "name": e.name,
                                "path": e.path,
                                "size": 0,
                                "files": 0,
                                "is_dir": True,
                                "error": f"Ошибка доступа: {exc}",
                            }
                        )
        except Exception as exc:
            log.exception(
                "FolderScannerWorker: не удалось просканировать %s",
                self.path,
            )
            self.progress.emit(f"Ошибка: {exc}")
        results.sort(key=lambda x: x["size"], reverse=True)
        self.finished_ok.emit(results)


class HogsScanner(QThread):
    """Воркер для поиска больших файлов."""

    finished_ok = Signal(list)
    progress = Signal(str)

    def __init__(self, root, min_size, older_than_days):
        super().__init__()
        self.root = root
        self.min_size = min_size
        self.older_than_days = older_than_days
        self._is_cancelled = False

    def cancel(self):
        self._is_cancelled = True

    def run(self):
        results = []
        if not self.root or not os.path.isdir(self.root):
            self.finished_ok.emit(results)
            return
        now = datetime.now().timestamp()
        count = 0
        try:
            for dirpath, _, filenames in os.walk(self.root):
                if self._is_cancelled:
                    break
                for f in filenames:
                    if self._is_cancelled:
                        break
                    try:
                        p = Path(dirpath) / f
                        st = p.stat()
                        if st.st_size >= self.min_size:
                            if self.older_than_days > 0:
                                days_old = (now - st.st_mtime) / (24 * 3600)
                                if days_old < self.older_than_days:
                                    continue
                            results.append(
                                (
                                    str(p),
                                    st.st_size,
                                    format_date(st.st_mtime),
                                )
                            )
                    except OSError:
                        pass
                    count += 1
                    if count % 500 == 0:
                        self.progress.emit(f"Обработано файлов: {count}")
        except Exception as e:
            log.exception("Ошибка сканирования больших файлов")
            self.progress.emit(f"Ошибка: {e}")

        results.sort(key=lambda x: x[1], reverse=True)
        self.finished_ok.emit(results)


class JunkScanner(QThread):
    """Воркер для поиска системного мусора и кэшей (кроссплатформенный)."""

    finished_ok = Signal(list)

    def __init__(self, root):
        super().__init__()
        self.root = root

    def run(self):
        results = []

        # Получаем системные пути кэшей (работает на Windows, Linux, Mac)

        cache_dir = QStandardPaths.writableLocation(
            QStandardPaths.GenericCacheLocation
        )
        temp_dir = QStandardPaths.writableLocation(QStandardPaths.TempLocation)

        # Кроссплатформенные пути к кэшам браузеров
        if sys.platform == "win32":
            local = os.environ.get("LOCALAPPDATA", "")
            chrome = os.path.join(
                local, "Google", "Chrome", "User Data", "Default", "Cache"
            )
            edge = os.path.join(
                local, "Microsoft", "Edge", "User Data", "Default", "Cache"
            )
        elif sys.platform == "darwin":  # macOS
            chrome = os.path.expanduser(
                "~/Library/Caches/Google/Chrome/Default/Cache"
            )
            edge = os.path.expanduser(
                "~/Library/Caches/Microsoft Edge/Default/Cache"
            )
        else:  # Linux
            chrome = os.path.expanduser("~/.cache/google-chrome")
            edge = os.path.expanduser("~/.cache/microsoft-edge")

        caches = {
            "Temp Files": temp_dir,
            "Chrome Cache": chrome,
            "Edge Cache": edge,
            "Mozilla Cache": os.path.join(
                cache_dir, "mozilla", "firefox"
            ),  # Примерно для Linux/Mac
        }

        for name, path in caches.items():
            if path and os.path.exists(path):
                size, _ = get_dir_stats(Path(path))
                if size > 0:
                    results.append((name, path, size))

        # Мусор в выбранной папке
        cache_size, node_size = 0, 0
        cache_paths, node_paths = [], []

        if self.root and os.path.isdir(self.root):
            for dirpath, dirnames, filenames in os.walk(self.root):
                if "__pycache__" in dirnames:
                    p = os.path.join(dirpath, "__pycache__")
                    s, _ = get_dir_stats(Path(p))
                    cache_size += s
                    cache_paths.append(p)
                    dirnames.remove("__pycache__")

                if "node_modules" in dirnames:
                    p = os.path.join(dirpath, "node_modules")
                    s, _ = get_dir_stats(Path(p))
                    node_size += s
                    node_paths.append(p)
                    dirnames.remove("node_modules")

        if cache_size > 0:
            results.append(
                ("Python Cache", "\n".join(cache_paths), cache_size)
            )
        if node_size > 0:
            results.append(("Node.js", "\n".join(node_paths), node_size))

        self.finished_ok.emit(results)


class HashTask(QRunnable):
    """Задача для вычисления хеша одного файла в пуле потоков."""

    def __init__(self, path: Path, quick: bool, callback):
        super().__init__()
        self.path = path
        self.quick = quick
        self.callback = callback

    def run(self):
        h = hash_file(self.path, quick=self.quick)
        self.callback(self.path, h)
