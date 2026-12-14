import argparse
from datetime import UTC, datetime
import sqlite3
import logging
from pathlib import Path
import sys

from .config import Settings, normalize_symbol
from .i18n import Translator, error_message
from .presentation import board_data, clipboard_report
from .providers import PROVIDER_LABELS, make_provider


def main():
    t = Translator()
    parser = argparse.ArgumentParser(description=t("app.title"))
    parser.add_argument("--config", help=t("cli.config"))
    parser.add_argument("--provider", choices=tuple(PROVIDER_LABELS), help=t("cli.provider"))
    parser.add_argument("--check", metavar="SYMBOL", help=t("cli.check"))
    parser.add_argument("--all", action="store_true", help=t("cli.all"))
    parser.add_argument("--no-cnn", action="store_true", help=t("cli.no_cnn"))
    parser.add_argument("--import-history", type=Path, metavar="FILE", help=t("cli.import_history"))
    args = parser.parse_args()
    try:
        settings = Settings(args.config)
        t = Translator(settings.language)
        selected = args.provider or settings.values["provider"]
        if args.import_history:
            from .history import import_history
            count = import_history(args.import_history, settings.data_dir, int(datetime.now(UTC).timestamp()))
            print(t("cli.imported", count=count))
            return 0
        if args.check:
            if callable(reconfigure := getattr(sys.stdout, "reconfigure", None)):
                reconfigure(encoding="utf-8")
            provider = make_provider(selected, settings.values | {"_runtime_data_dir": settings.data_dir})
            try:
                snapshot = provider.snapshot(normalize_symbol(args.check), datetime.now(UTC),
                                             "all" if args.all else "near")
            finally:
                provider.close()
            print(clipboard_report(board_data(snapshot, settings.values["analysis"], args.all),
                                   settings.values["copy_template"], t))
            return 0

        from tkinter import Tk
        from .ui import Viewer, enable_dpi_awareness

        if not settings.path.exists():
            settings.save()
        data = settings.data_dir
        data.mkdir(parents=True, exist_ok=True)
        logging.basicConfig(filename=data / "dashboard.log", encoding="utf-8", level=logging.INFO,
                            format="%(asctime)s %(levelname)s %(message)s")
        enable_dpi_awareness()
        root = Tk()
        Viewer(root, settings, selected, args.no_cnn)
        root.mainloop()
        return 0
    except (OSError, ValueError, KeyError, TypeError, ImportError, sqlite3.Error) as error:
        if sys.stderr is not None:
            if callable(reconfigure := getattr(sys.stderr, "reconfigure", None)):
                reconfigure(encoding="utf-8")
            print(f"GEX: {t(error_message(error, 'error.startup'))}", file=sys.stderr)
        else:
            from tkinter import messagebox
            messagebox.showerror(t("app.title"), t(error_message(error, "error.startup")))
        return 1


if __name__ == "__main__":
    sys.exit(main())
