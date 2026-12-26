"""Entry point for the Load Transient Calibration Station desktop app."""

import atexit
import sys
from pathlib import Path
from version import get_version_string


def main() -> None:
    if any(arg in ("--version", "-V") for arg in sys.argv[1:]):
        print(get_version_string())
        return

    from ui.app import LoadTransientCalApp

    if getattr(sys, "frozen", False):
        base_dir = Path(sys.executable).resolve().parent
    else:
        base_dir = Path(__file__).resolve().parent

    app = LoadTransientCalApp(base_dir=base_dir)

    def _atexit_safe_reset() -> None:
        if getattr(app, "_close_completed", False):
            return
        try:
            app.scu.safe_reset_all()
        except Exception:
            pass

    atexit.register(_atexit_safe_reset)
    app.mainloop()


if __name__ == "__main__":
    main()

