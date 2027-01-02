#!/usr/bin/env python3
from __future__ import annotations

import logging
import os
import random
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import monitor
from storage import TrackerDB

REPO_DIR = Path(__file__).resolve().parent.parent
PRODUCTS_PATH = REPO_DIR / monitor.PRODUCTS_FILE
DATA_PATH = REPO_DIR / monitor.DATA_FILE
PID_FILE = REPO_DIR / "data" / "runner.pid"

BRANCH = "self-hosted"
DAY_INTERVAL_MIN = 135      # ~2h 15m (08:00-24:00)
NIGHT_INTERVAL_MIN = 270    # ~4h 30m (00:00-08:00)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("runner")

RUNNING = True


def _handle_signal(signum, _frame) -> None:
    global RUNNING
    log.info("Segnale %s ricevuto: arresto...", signum)
    RUNNING = False


signal.signal(signal.SIGTERM, _handle_signal)
signal.signal(signal.SIGINT, _handle_signal)


def _acquire_lock() -> None:
    PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    if PID_FILE.exists():
        try:
            old_pid = int(PID_FILE.read_text(encoding="utf-8").strip())
            os.kill(old_pid, 0)
            log.error("Istanza già attiva (PID %d). Esco.", old_pid)
            sys.exit(1)
        except (ValueError, ProcessLookupError, PermissionError):
            pass
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")


def _release_lock() -> None:
    try:
        if PID_FILE.exists() and PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
            PID_FILE.unlink()
    except OSError:
        pass


def run_git(args: list[str], check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=REPO_DIR,
        text=True,
        capture_output=True,
        check=check,
    )


def _next_delay_sec() -> int:
    hour = datetime.now().hour
    base_min = DAY_INTERVAL_MIN if 8 <= hour < 24 else NIGHT_INTERVAL_MIN
    jitter_sec = random.randint(-15 * 60, 15 * 60)
    return max(30 * 60, base_min * 60 + jitter_sec)


def git_pull_latest() -> bool:
    try:
        run_git(["fetch", "origin", BRANCH])
        res = run_git(["pull", "--rebase", "origin", BRANCH], check=False)
        if res.returncode != 0:
            log.warning("Conflitto durante git pull --rebase: riallineo.")
            run_git(["rebase", "--abort"], check=False)
            run_git(["reset", "--hard", f"origin/{BRANCH}"], check=False)
        return True
    except subprocess.CalledProcessError as exc:
        log.error("Errore git pull: %s", exc.stderr.strip())
        return False


def git_push_results(products_changed: bool) -> None:
    files_to_stage = [monitor.DATA_FILE]
    if products_changed:
        files_to_stage.append(monitor.PRODUCTS_FILE)

    try:
        run_git(["add", *files_to_stage])
        diff = run_git(["diff", "--cached", "--quiet"], check=False)
        if diff.returncode == 0:
            return

        msg = (
            "chore(monitor): aggiorna prezzi e ASIN"
            if products_changed
            else "chore(monitor): aggiorna prezzi e stato"
        )
        run_git(["commit", "-m", msg])

        for attempt in range(3):
            push = run_git(["push", "origin", BRANCH], check=False)
            if push.returncode == 0:
                log.info("Push su origin/%s completato (%s).", BRANCH, ", ".join(files_to_stage))
                return

            log.warning("Push rifiutato (tentativo %d/3), riallineo...", attempt + 1)
            rebase = run_git(["pull", "--rebase", "origin", BRANCH], check=False)
            if rebase.returncode != 0:
                run_git(["rebase", "--abort"], check=False)
                run_git(["checkout", f"origin/{BRANCH}", "--", monitor.PRODUCTS_FILE], check=False)
                run_git(["add", monitor.DATA_FILE], check=False)
                run_git(["commit", "--amend", "--no-edit"], check=False)

        log.error("Impossibile completare git push dopo 3 tentativi.")
    except subprocess.CalledProcessError as exc:
        log.error("Errore git push: %s", exc.stderr.strip())


def execute_cycle() -> None:
    os.chdir(REPO_DIR)
    if not git_pull_latest():
        return

    cfg = monitor.load_json(str(PRODUCTS_PATH), {"products": []})
    settings = monitor.get_settings(cfg)
    pending_disc = settings.get("pending_discover")
    force_pid = (
        pending_disc.strip().lower()
        if isinstance(pending_disc, str) and pending_disc.strip()
        else None
    )
    is_manual = bool(force_pid or pending_disc or settings.get("pending_scan"))

    with TrackerDB() as db:
        now_ts = time.time()
        block_until = float(db.get_meta("global_block_until", "0") or 0)
        if not is_manual and now_ts < block_until:
            rem_min = int((block_until - now_ts) / 60)
            log.info("Watchdog IP attivo (%d min rimanenti): salto scansione.", rem_min)
            return

        data = monitor.load_json(str(DATA_PATH), {})
        if "products" not in data:
            data = {}

        log.info("Avvio scansione (%s)...", f"discovery={force_pid}" if force_pid else "automatica")
        products_changed = monitor.scan(cfg, db, data, force_discover_pid=force_pid)

    git_push_results(products_changed=products_changed)


def main() -> None:
    _acquire_lock()
    try:
        os.chdir(REPO_DIR)
        log.info("Runner avviato su branch '%s' (modalità passiva senza API polling).", BRANCH)
        next_run_ts = time.time() + random.randint(10, 40)

        while RUNNING:
            if time.time() >= next_run_ts:
                execute_cycle()
                next_run_ts = time.time() + _next_delay_sec()
                log.info(
                    "Prossima scansione alle %s.",
                    datetime.fromtimestamp(next_run_ts).strftime("%H:%M:%S"),
                )

            deadline = time.time() + 5
            while RUNNING and time.time() < deadline:
                time.sleep(1.0)
    finally:
        _release_lock()
        log.info("Runner arrestato.")


if __name__ == "__main__":
    main()