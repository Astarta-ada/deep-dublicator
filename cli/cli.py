"""CLI-режим: поиск дубликатов из командной строки."""

import argparse
import logging
import sys
from pathlib import Path

from core.scanner import scan_directory, scan_directories, normalize_extensions, normalize_roots
from core.duplicate_finder import find_duplicates
from core.reports import export_html, export_txt
from core.session import build_session_from_groups
from core.file_ops import apply_action_to_group
from core.file_validation import snapshot_file
from core.preflight import preflight_action
from utils.config import EMPTY_FILE_HASH
from utils.helpers import human_size, parse_size_string

log = logging.getLogger(__name__)


def _safe_parse_size(raw: str, default: int = 0) -> int:
    """Парсит размер, возвращает default при ошибке."""
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return parse_size_string(raw)
    except (ValueError, TypeError) as e:
        print(f"Ошибка: неверный формат размера '{raw}': {e}", file=sys.stderr)
        raise


def run(argv):
    parser = argparse.ArgumentParser(
        prog="duplicate-finder --cli",
        description="Поиск дубликатов файлов в командной строке.",
    )
    parser.add_argument("path", nargs="?", help="директория для сканирования")
    parser.add_argument("--path", dest="paths", action="append", default=[],
                        help="дополнительная директория (можно повторять)")
    parser.add_argument(
        "--no-recursive", action="store_true", help="не заходить в подпапки"
    )
    parser.add_argument(
        "--min-size",
        default="1",
        help="мин. размер, напр. 1MB (по умолчанию 1 байт)",
    )
    parser.add_argument(
        "--max-size", default=None, help="макс. размер, напр. 1GB"
    )
    parser.add_argument(
        "--ext", default="", help="расширения через запятую, напр. .jpg,.png"
    )
    parser.add_argument(
        "--include-empty", action="store_true", help="искать пустые файлы"
    )
    parser.add_argument(
        "--min-savings", default="0", help="порог экономии, напр. 10MB"
    )
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument(
        "--report", default=None, help="путь для отчёта (html или txt)"
    )
    parser.add_argument(
        "--apply",
        choices=["delete", "trash", "symlink", "hardlink"],
        default=None,
        help="применить действие к дубликатам "
        "(первый файл в группе — оригинал)",
    )
    parser.add_argument("--yes", action="store_true", help="без подтверждения")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="только показать, что будет сделано (без изменений)",
    )
    parser.add_argument(
        "--deletion-list",
        default=None,
        help="сохранить список путей, подлежащих удалению",
    )

    args = parser.parse_args(argv)

    roots = [Path(p) for p in ([args.path] if args.path else []) + args.paths]
    if not roots:
        print("Ошибка: укажите хотя бы одну директорию", file=sys.stderr)
        return 2
    for root in roots:
        if not root.is_dir():
            print(f"Ошибка: не директория: {root}", file=sys.stderr)
            return 2
    roots = normalize_roots(roots, recursive=not args.no_recursive)
    root = roots[0]

    try:
        min_size = _safe_parse_size(args.min_size, default=1)
        max_size = (
            _safe_parse_size(args.max_size, default=None)
            if args.max_size
            else None
        )
        threshold = _safe_parse_size(args.min_savings, default=0)
    except ValueError:
        return 2

    if args.include_empty and min_size > 0:
        min_size = 0

    extensions = normalize_extensions(args.ext)

    # 1. Сканирование
    print(f"Сканирую {', '.join(map(str, roots))} …")
    scan_options = dict(recursive=not args.no_recursive, min_size=min_size,
                        max_size=max_size, extensions=extensions)
    files = list(scan_directory(root, **scan_options) if len(roots) == 1
                 else scan_directories(roots, **scan_options))
    print(f"Найдено {len(files)} файлов. Ищу дубликаты …")

    # 2. Поиск дубликатов
    def cb(stage, done, total, current_file=""):
        if total:
            pct = int(100 * done / total)
            sys.stdout.write(f"\r  {stage}: {pct}%  ")
            sys.stdout.flush()

    try:
        result = find_duplicates(
            files,
            progress_cb=cb,
            include_empty=args.include_empty,
            use_cache=not args.no_cache,
            workers=args.workers,
        )
    except Exception as e:
        log.exception("Ошибка поиска дубликатов")
        print(f"\nОшибка поиска дубликатов: {e}", file=sys.stderr)
        return 1
    print()

    # 3. Фильтрация по экономии
    shown = {}
    for h, paths in result.items():
        # Настоящая группа пустых файлов — всегда показываем
        if h == EMPTY_FILE_HASH:
            shown[h] = paths
            continue
        try:
            size = paths[0].stat().st_size
        except OSError:
            size = 0
        if size * (len(paths) - 1) >= threshold:
            shown[h] = paths

    if not shown:
        print("Дубликаты не найдены (или все ниже порога).")
        return 0

    total_wasted = 0
    for h, paths in shown.items():
        try:
            size = paths[0].stat().st_size
        except OSError:
            size = 0
        total_wasted += size * (len(paths) - 1)

    print(
        f"Групп: {len(shown)}. Потенциально освободится: "
        f"{human_size(total_wasted)}\n"
    )

    # 4. Вывод в консоль
    for i, (h, paths) in enumerate(shown.items(), 1):
        try:
            size = paths[0].stat().st_size
        except OSError:
            size = 0
        print(f"Группа #{i} ({len(paths)} файлов, {human_size(size)})")
        for j, p in enumerate(paths):
            mark = "★" if j == 0 else " "
            print(f"  {mark} {p}")
        print()

    # 5. Сохранение отчета
    if args.report:
        session = build_session_from_groups(
            groups=shown,
            root_dir=str(root),
            root_dirs=[str(p) for p in roots],
            filters={
                "extensions": sorted(extensions),
                "min_size": min_size,
                "max_size": max_size,
                "include_empty": args.include_empty,
            },
        )
        rp = Path(args.report)
        if rp.suffix.lower() == ".txt":
            export_txt(session, rp)
        else:
            export_html(session, rp)
        print(f"Отчёт сохранён: {rp}")

    # 5.1. Сохранение списка на удаление
    if args.deletion_list:
        dl = Path(args.deletion_list)
        lines = []
        for paths in shown.values():
            for p in paths[1:]:
                lines.append(str(p))
        dl.write_text("\n".join(lines), encoding="utf-8")
        print(f"Список на удаление сохранён: {dl} ({len(lines)} файлов)")

    # 6. Применение действий
    if args.apply:
        snapshots = {}
        for paths in shown.values():
            for path in paths:
                try:
                    snapshots[str(path)] = snapshot_file(path)
                except (OSError, ValueError):
                    pass  # Операция откажет для файлов без снимка.
        if not args.yes and not args.dry_run:
            try:
                ans = input("Применить действие? (yes/no): ").strip().lower()
            except (EOFError, KeyboardInterrupt):
                print("\nОтменено.", file=sys.stderr)
                return 130
            if ans not in ("yes", "y"):
                print("Отменено.")
                return 0

        ok_sum, err_sum = 0, 0
        for h, paths in shown.items():
            original = paths[0]
            for target in paths[1:]:
                try:
                    warnings = preflight_action(target, args.apply)
                    for warning in warnings:
                        print(f"  Предупреждение: {target}: {warning}", file=sys.stderr)
                    if warnings and not args.dry_run and not args.yes:
                        try:
                            answer = input("Проверка неполная. Обработать этот файл? (yes/no): ").strip().lower()
                        except (EOFError, KeyboardInterrupt):
                            print("\nОтменено.", file=sys.stderr)
                            return 130
                        if answer not in ("yes", "y"):
                            raise PermissionError("Операция пропущена: предварительная проверка неполная")
                        current_warnings = preflight_action(target, args.apply)
                        if any(message not in warnings for message in current_warnings):
                            raise PermissionError("Условия проверки изменились; повторите операцию")
                    ok, errors = apply_action_to_group(
                        original, [target], args.apply, dry_run=args.dry_run,
                        mode="strict", snapshots=snapshots,
                    )
                except (OSError, ValueError) as exc:
                    ok, errors = 0, [(target, str(exc))]
                ok_sum += ok
                err_sum += len(errors)
                for item in errors:
                    if isinstance(item, tuple) and len(item) == 2:
                        p, msg = item
                        print(f"  Ошибка: {p}: {msg}", file=sys.stderr)
                    else:
                        print(f"  Ошибка: {item}", file=sys.stderr)

        prefix = "[DRY-RUN] " if args.dry_run else ""
        print(f"{prefix}Обработано: {ok_sum}, ошибок: {err_sum}")

    return 0
