#!/usr/bin/env python3
from __future__ import annotations

import json
import logging
import os
import random
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

try:
    import psutil
except ImportError:
    psutil = None

import monitor
from storage import TrackerDB

REPO_DIR = Path(__file__).resolve().parent.parent
PRODUCTS_PATH = REPO_DIR / monitor.PRODUCTS_FILE
DATA_PATH = REPO_DIR / monitor.DATA_FILE
PID_FILE = REPO_DIR / "data" / "runner.pid"

BRANCH = "self-hosted"
DAY_INTERVAL_MIN = 135      # ~2h 15m (08:00-24:00)
NIGHT_INTERVAL_MIN = 270    # ~4h 30m (00:00-08:00)
FETCH_INTERVAL_SEC = 60     # Controllo rapido comandi pending
GIT_TIMEOUT_SEC = 120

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


def _is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if psutil is not None:
        return psutil.pid_exists(pid)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _acquire_lock() -> None:
    PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    if PID_FILE.exists():
        try:
            old_pid = int(PID_FILE.read_text(encoding="utf-8").strip())
            if _is_pid_running(old_pid):
                log.error("Istanza già attiva (PID %d). Esco.", old_pid)
                sys.exit(1)
        except ValueError:
            pass
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")


def _release_lock() -> None:
    try:
        if PID_FILE.exists() and PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
            PID_FILE.unlink()
    except OSError:
        pass


def run_git(args: list[str], check: bool = False) -> subprocess.CompletedProcess:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        return subprocess.run(
            ["git", *args],
            cwd=REPO_DIR,
            text=True,
            capture_output=True,
            timeout=GIT_TIMEOUT_SEC,
            env=env,
            check=check,
        )
    except subprocess.TimeoutExpired:
        log.error("Timeout (%ds) durante: git %s", GIT_TIMEOUT_SEC, " ".join(args))
        return subprocess.CompletedProcess(
            args=["git", *args],
            returncode=124,
            stdout="",
            stderr="git timeout",
        )


def _next_delay_sec() -> int:
    hour = datetime.now().hour
    base_min = DAY_INTERVAL_MIN if 8 <= hour < 24 else NIGHT_INTERVAL_MIN
    jitter_sec = random.randint(-15 * 60, 15 * 60)
    return max(30 * 60, base_min * 60 + jitter_sec)


def _has_remote_pending_command() -> bool:
    fetch = run_git(["fetch", "origin", BRANCH])
    if fetch.returncode != 0:
        return False
    show = run_git(["show", f"origin/{BRANCH}:{monitor.PRODUCTS_FILE}"])
    if show.returncode != 0 or not show.stdout:
        return False
    try:
        remote_cfg = json.loads(show.stdout)
        settings = (remote_cfg or {}).get("settings") or {}
        return bool(settings.get("pending_scan") or settings.get("pending_discover"))
    except json.JSONDecodeError:
        return False


def git_pull_latest() -> bool:
    fetch = run_git(["fetch", "origin", BRANCH])
    if fetch.returncode != 0:
        log.error("Errore git fetch: %s", fetch.stderr.strip())
        return False

    dirty = run_git(["status", "--porcelain"])
    if dirty.returncode == 0 and dirty.stdout.strip():
        log.warning("Modifiche locali rilevate: salvo con git stash.")
        run_git(["stash", "push", "-u", "-m", "runner-autostash"])

    res = run_git(["pull", "--rebase", "origin", BRANCH])
    if res.returncode != 0:
        log.warning("Conflitto durante git pull --rebase: riallineo a origin/%s.", BRANCH)
        run_git(["rebase", "--abort"])
        reset = run_git(["reset", "--hard", f"origin/{BRANCH}"])
        if reset.returncode != 0:
            log.error("Errore git reset --hard: %s", reset.stderr.strip())
            return False
    return True


def git_push_results(products_changed: bool) -> None:
    files_to_stage = [monitor.DATA_FILE]
    if products_changed:
        files_to_stage.append(monitor.PRODUCTS_FILE)

    run_git(["add", *files_to_stage])
    diff = run_git(["diff", "--cached", "--quiet"])
    if diff.returncode == 0:
        return

    msg = (
        "chore(monitor): aggiorna prezzi e ASIN"
        if products_changed
        else "chore(monitor): aggiorna prezzi e stato"
    )
    commit = run_git(["commit", "-m", msg])
    if commit.returncode != 0:
        log.error("Errore git commit: %s", commit.stderr.strip())
        return

    for attempt in range(3):
        push = run_git(["push", "origin", BRANCH])
        if push.returncode == 0:
            log.info("Push su origin/%s completato (%s).", BRANCH, ", ".join(files_to_stage))
            return

        log.warning("Push rifiutato (tentativo %d/3), riallineo con rebase...", attempt + 1)
        rebase = run_git(["pull", "--rebase", "origin", BRANCH])
        if rebase.returncode != 0:
            run_git(["rebase", "--abort"])
            log.error("Conflitto rebase durante push: annullo per preservare i dati remoti.")
            return

    log.error("Impossibile completare git push dopo 3 tentativi.")


def execute_cycle() -> None:
    if not git_pull_latest():
        return

    cfg = monitor.load_json(str(PRODUCTS_PATH), {"products": []})
    settings = monitor.get_settings(cfg)
    pending_scan = settings.get("pending_scan")
    pending_disc = settings.get("pending_discover")

    force_pid = (
        pending_disc.strip().lower()
        if isinstance(pending_disc, str) and pending_disc.strip()
        else None
    )
    is_manual = bool(force_pid or pending_disc or pending_scan)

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

        log.info(
            "Avvio scansione (%s)...",
            f"discovery={force_pid}" if force_pid else ("manuale" if is_manual else "automatica"),
        )
        scan_kwargs: dict = {"force_discover_pid": force_pid}
        if "consumed_pending" in monitor.scan.__code__.co_varnames:
            scan_kwargs["consumed_pending"] = {
                "pending_scan": pending_scan,
                "pending_discover": pending_disc,
            }
        products_changed = monitor.scan(cfg, db, data, **scan_kwargs)

    git_push_results(products_changed=products_changed)


def main() -> None:
    _acquire_lock()
    try:
        os.chdir(REPO_DIR)
        log.info("Runner avviato su branch '%s' (polling fetch ogni %ds).", BRANCH, FETCH_INTERVAL_SEC)
        next_run_ts = time.time() + random.randint(10, 40)
        next_fetch_ts = time.time() + FETCH_INTERVAL_SEC

        while RUNNING:
            now = time.time()
            if now >= next_fetch_ts and now < next_run_ts:
                if _has_remote_pending_command():
                    log.info("Comando pending rilevato su origin/%s: avvio immediato.", BRANCH)
                    next_run_ts = now
                next_fetch_ts = time.time() + FETCH_INTERVAL_SEC

            if time.time() >= next_run_ts:
                try:
                    execute_cycle()
                except Exception:
                    log.exception("Errore imprevisto durante execute_cycle:")
                next_run_ts = time.time() + _next_delay_sec()
                next_fetch_ts = time.time() + FETCH_INTERVAL_SEC
                log.info(
                    "Prossima scansione alle %s.",
                    datetime.fromtimestamp(next_run_ts).strftime("%H:%M:%S"),
                )

            time.sleep(1.0)
    finally:
        _release_lock()
        log.info("Runner arrestato.")


if __name__ == "__main__":
    main()