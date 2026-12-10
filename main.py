"""Application entry point."""

import logging
import sys
import threading
from logging.handlers import RotatingFileHandler

from config import APP_NAME, APP_VERSION, Config, app_dir


def configure_logging():
    directory = app_dir()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    handler = RotatingFileHandler(directory / "naiwa.log", maxBytes=1_000_000,
                                  backupCount=3, encoding="utf-8")
    logging.basicConfig(handlers=[handler], level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")

    def report(exc_type, value, traceback):
        logging.critical("Unhandled exception", exc_info=(exc_type, value, traceback))

    sys.excepthook = report
    threading.excepthook = lambda args: report(args.exc_type, args.exc_value, args.exc_traceback)


def main() -> int:
    configure_logging()
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from ui.main_window import MainWindow

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    application = QApplication(sys.argv)
    application.setApplicationName(APP_NAME)
    application.setApplicationDisplayName(APP_NAME)
    application.setApplicationVersion(APP_VERSION)
    window = MainWindow(Config.load())
    window.show()
    return application.exec()


if __name__ == "__main__":
    sys.exit(main())
