"""Errors the app would otherwise swallow (the packaged app has no console):
saved to jmdm_data/error.log, newest last, kept under ~200 KB."""
import datetime
import os
import sys
import threading
import traceback

from .config import BUILD, VERSION
from .util import app_dir

MAX = 200_000


def log_path():
    return os.path.join(app_dir(), "jmdm_data", "error.log")


def log_error(where, exc_type=None, exc=None, tb=None):
    if exc_type is None:
        exc_type, exc, tb = sys.exc_info()
    text = "".join(traceback.format_exception(exc_type, exc, tb)) if exc_type else "(no details)\n"
    try:
        p = log_path()
        os.makedirs(os.path.dirname(p), exist_ok=True)
        if os.path.exists(p) and os.path.getsize(p) > MAX:
            with open(p, encoding="utf-8", errors="replace") as fh:
                keep = fh.read()[-MAX // 2:]
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(keep)
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {VERSION} (build {BUILD}) "
                     f"{where}\n{text}\n")
    except OSError:
        pass
    return text


def install():
    """Log uncaught errors from the main code and from background threads."""
    old = sys.excepthook

    def hook(t, e, tb):
        log_error("uncaught", t, e, tb)
        if old:
            old(t, e, tb)
    sys.excepthook = hook

    def thook(args):
        log_error(f"thread {args.thread.name if args.thread else '?'}",
                  args.exc_type, args.exc_value, args.exc_traceback)
    threading.excepthook = thook
