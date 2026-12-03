"""Frozen app entry; same backend and desktop-host dispatch as other platforms."""

from main import run
from launcher.sessions import StartupCancelled

if __name__ == "__main__":
    try:
        run()
    except StartupCancelled:
        pass
