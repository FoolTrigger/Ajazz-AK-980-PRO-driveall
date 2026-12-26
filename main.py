"""Запуск: python main.py [--dry-run] [--layout путь/к/rgb-keyboard.xml] [--db путь]"""
import argparse
import sys
from pathlib import Path

from ak980.layout import LayoutError, find_layout, parse_layout
from ak980.storage import Storage, default_db_path


def _layout_dirs() -> list[Path]:
    dirs = [Path.cwd()]
    if getattr(sys, "frozen", False):
        dirs.append(Path(sys.executable).parent)
        if hasattr(sys, "_MEIPASS"):
            dirs.append(Path(sys._MEIPASS))
    dirs.append(Path(__file__).parent)
    return dirs


def main() -> int:
    ap = argparse.ArgumentParser(description="Настройка AJAZZ AK980 по USB и 2.4G")
    ap.add_argument("--dry-run", action="store_true", help="не обращаться к устройству, писать пакеты в журнал")
    ap.add_argument("--layout", type=Path, help="путь к layouts/rgb-keyboard.xml из оригинального драйвера")
    ap.add_argument("--db", type=Path, default=default_db_path(), help="файл SQLite с настройками")
    args = ap.parse_args()
    try:
        layout = parse_layout(args.layout) if args.layout else find_layout(_layout_dirs())
    except LayoutError as exc:
        print(exc, file=sys.stderr)
        if getattr(sys, "frozen", False):
            from PySide6.QtWidgets import QApplication, QMessageBox
            QApplication.instance() or QApplication([])
            QMessageBox.critical(None, "AK980 Config — ошибка раскладки", str(exc))
        return 1
    from ak980.gui import run
    return run(layout, Storage(args.db), args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
