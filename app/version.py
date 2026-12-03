"""Version der laufenden Instanz (letzter git-Tag), eigenes Modul, damit
app/question_log.py sie ohne Import-Zyklus über app/main.py nutzen kann
(Idee 7a0fe1f7)."""
import subprocess
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _get_version() -> str:
    try:
        return (
            subprocess.check_output(
                ["git", "describe", "--tags", "--abbrev=0"],
                cwd=BASE_DIR,
                stderr=subprocess.DEVNULL,
                timeout=2,
            )
            .decode()
            .strip()
        )
    except Exception:
        return "dev"


APP_VERSION = _get_version()
