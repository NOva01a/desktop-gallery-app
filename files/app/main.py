import os
import sys
import traceback

# The bundled (embeddable) Python only looks where its ._pth file says, not next to the
# script, so make sure the app's own folder is importable.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _install_crash_log():
    """The app runs without a console window, so unexpected errors are written to a log
    file and shown in a message box instead of disappearing silently."""
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    log_dir = os.path.join(base, "DesktopGallery")
    os.makedirs(log_dir, exist_ok=True)
    log_path = os.path.join(log_dir, "error.log")
    shown = {"done": False}

    def hook(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                import datetime
                f.write(f"\n===== {datetime.datetime.now():%Y-%m-%d %H:%M:%S} =====\n{text}")
        except Exception:
            pass
        if sys.stderr:
            sys.stderr.write(text)
        if not shown["done"]:
            shown["done"] = True
            try:
                from PySide6.QtWidgets import QApplication, QMessageBox
                if QApplication.instance():
                    QMessageBox.warning(None, "Desktop Gallery - unexpected error",
                                        f"Something went wrong:\n\n{exc}\n\nDetails were saved to:\n{log_path}")
            except Exception:
                pass

    sys.excepthook = hook


if __name__ == "__main__":
    _install_crash_log()
    from dgallery.app import main
    main()
