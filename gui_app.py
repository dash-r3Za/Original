# gui_app.py (v25 – FIS v52: polished entry point with logging and global exception handling)
import tkinter as tk
import logging
import traceback
import os
import sys
import threading
import faulthandler
from logging.handlers import RotatingFileHandler

from gui_core import FISAppCore
from gui_analysis import AnalysisMixin
from gui_display import DisplayMixin

# P2-19a: canonical MODULE_VERSION for provenance tracking
MODULE_VERSION = "v25"


_CRASH_LOG_HANDLE = None


def setup_logging():
    """Persistent diagnostics for Python exceptions and native fatal signals."""
    global _CRASH_LOG_HANDLE
    log_dir = os.path.dirname(os.path.abspath(__file__))
    log_path = os.path.join(log_dir, "fis_runtime.log")
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    if not any(isinstance(h, RotatingFileHandler) and
               getattr(h, "baseFilename", None) == os.path.abspath(log_path)
               for h in root_logger.handlers):
        handler = RotatingFileHandler(log_path, maxBytes=2 * 1024 * 1024,
                                      backupCount=2, encoding="utf-8")
        handler.setFormatter(logging.Formatter(
            "%(asctime)s - %(levelname)s - %(threadName)s - %(name)s - %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S"))
        root_logger.addHandler(handler)
    try:
        _CRASH_LOG_HANDLE = open(os.path.join(log_dir, "fis_fatal.log"), "a", buffering=1)
        faulthandler.enable(file=_CRASH_LOG_HANDLE, all_threads=True)
    except Exception:
        logging.exception("Could not enable faulthandler")

    def _thread_exception_hook(args):
        logging.critical("Unhandled worker-thread exception",
                         exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
    try:
        threading.excepthook = _thread_exception_hook
    except Exception:
        pass
    logging.info("FIS GUI startup; platform=%s; python=%s", sys.platform, sys.version)


class FISApp(AnalysisMixin, DisplayMixin, FISAppCore):
    """کلاس نهایی FISApp – ترکیب تحلیل، نمایش و هستهٔ UI."""
    pass


def main():
    setup_logging()
    root = tk.Tk()

    # مدیریت استثناهای پیش‌بینی‌نشده در UI
    def handle_ui_exception(exc_type, exc_value, exc_tb):
        logging.error(
            "Unhandled UI exception:\n%s",
            "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        )

    root.report_callback_exception = handle_ui_exception

    app = FISApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()