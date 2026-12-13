import os
import subprocess
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOG = ROOT / "watch.log"
OLD_LOG = ROOT / "watch.log.old"
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
MAX_LOG_BYTES = 5 * 1024 * 1024
PAUSE_SECONDS = 60
RUN_TIMEOUT_SECONDS = 600


def rotate_log():
    if LOG.exists() and LOG.stat().st_size > MAX_LOG_BYTES:
        LOG.replace(OLD_LOG)


def run_once():
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    with open(LOG, "ab") as log:
        log.write(f"=== {datetime.now():%Y-%m-%d %H:%M:%S}\n".encode("utf-8"))
        log.flush()
        try:
            subprocess.run(
                [str(PYTHON), "watch.py"],
                cwd=ROOT,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=RUN_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            log.write(b"Run took too long and was stopped\n")


def main():
    while True:
        rotate_log()
        try:
            run_once()
        except Exception as error:
            with open(LOG, "ab") as log:
                log.write(f"Loop error: {type(error).__name__}\n".encode("utf-8"))
        time.sleep(PAUSE_SECONDS)


if __name__ == "__main__":
    main()
