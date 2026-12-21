"""Entry point for the Load Transient Calibration Station desktop app."""

import atexit
import sys
from pathlib import Path
from ui.app import LoadTransientCalApp


def main() -> None:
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

