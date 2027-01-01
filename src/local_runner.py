#!/usr/bin/env python3
import json
import logging
import os
import random
import signal
import subprocess
import sys
import time
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent.parent
PRODUCTS_FILE = REPO_DIR / "data" / "products.json"
MONITOR_SCRIPT = REPO_DIR / "src" / "monitor.py"

BRANCH = os.getenv("GIT_BRANCH", "self-hosted")
POLL_INTERVAL_SEC = int(os.getenv("POLL_INTERVAL_SEC", "30"))
# 235 minuti: supera il gate interno di 230 minuti per le scansioni automatiche
AUTO_SCAN_INTERVAL_SEC = int(os.getenv("AUTO_SCAN_INTERVAL_SEC", str(235 * 60)))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("local_runner")

RUNNING = True


def _handle_signal(signum, _frame):
    global RUNNING
    log.info("Segnale %s ricevuto: arresto al termine del ciclo corrente...", signum)
    RUNNING = False


signal.signal(signal.SIGTERM, _handle_signal)
signal.signal(signal.SIGINT, _handle_signal)


def run_cmd(cmd: list[str], env: dict | None = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        cwd=REPO_DIR,
        env=env,
        text=True,
        capture_output=True,
        check=check,
    )


def git_sync_pull() -> bool:
    """Scarica gli aggiornamenti da origin/<BRANCH> con rebase sicuro."""
    try:
        run_cmd(["git", "fetch", "origin", BRANCH])
        local_head = run_cmd(["git", "rev-parse", "HEAD"]).stdout.strip()
        remote_head = run_cmd(["git", "rev-parse", f"origin/{BRANCH}"]).stdout.strip()

        if local_head == remote_head:
            return False

        res = run_cmd(["git", "pull", "--rebase", "-X", "ours", "origin", BRANCH], check=False)
        if res.returncode != 0:
            log.error("Conflitto rebase rilevato, eseguo abort: %s", res.stderr.strip())
            run_cmd(["git", "rebase", "--abort"], check=False)
            return False

        log.info("Repository aggiornato a %s", remote_head[:7])
        return True
    except subprocess.CalledProcessError as exc:
        log.error("Errore git_sync_pull: %s", exc.stderr.strip())
        return False


def read_pending_flags() -> tuple[bool, str, str]:
    """Legge eventuale richiesta manuale salvata dal Worker in products.json."""
    if not PRODUCTS_FILE.exists():
        return False, "", ""
    try:
        data = json.loads(PRODUCTS_FILE.read_text(encoding="utf-8"))
    except Exception as exc:
        log.warning("Impossibile leggere products.json: %s", exc)
        return False, "", ""

    settings = data.get("settings") or {}
    pending_discover = settings.get("pending_discover") or data.get("pending_discover")
    if pending_discover:
        pid = pending_discover if isinstance(pending_discover, str) else ""
        return True, "discover", pid

    if settings.get("pending_scan") or data.get("pending_scan"):
        return True, "scan", ""

    return False, "", ""


def git_push_results() -> None:
    """Committa e invia stato e dashboard con retry in caso di push concorrente dal Worker."""
    files_to_track = ["docs/data.json", "data/bot_state.json", "data/products.json"]
    existing = [f for f in files_to_track if (REPO_DIR / f).exists()]
    if not existing:
        return

    run_cmd(["git", "add", *existing], check=False)
    diff = run_cmd(["git", "diff", "--cached", "--quiet"], check=False)
    if diff.returncode == 0:
        log.info("Nessuna modifica da committare.")
        return

    run_cmd(["git", "commit", "-m", "chore(self-hosted): aggiorna prezzi e stato"], check=False)

    for attempt in range(1, 4):
        push = run_cmd(["git", "push", "origin", BRANCH], check=False)
        if push.returncode == 0:
            log.info("Push completato su origin/%s.", BRANCH)
            return
        log.warning("Push rifiutato (tentativo %d/3), riallineo con pull --rebase...", attempt)
        res = run_cmd(["git", "pull", "--rebase", "-X", "ours", "origin", BRANCH], check=False)
        if res.returncode != 0:
            run_cmd(["git", "rebase", "--abort"], check=False)
            break
        time.sleep(2 * attempt)

    log.error("Impossibile completare git push dopo 3 tentativi.")


def execute_monitor(is_manual: bool, action: str = "", target_pid: str = "") -> None:
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    if is_manual:
        env["TRIGGER_SOURCE"] = "manual"
        if action:
            env["ACTION"] = action
        if target_pid:
            env["TARGET_PID"] = target_pid
    else:
        jitter = random.randint(10, 45)
        log.info("Avvio scansione schedulata tra %ds...", jitter)
        time.sleep(jitter)
        env["TRIGGER_SOURCE"] = "cron"

    log.info("Esecuzione monitor.py (mode=%s, action=%s, pid=%s)", env["TRIGGER_SOURCE"], action or "-", target_pid or "-")
    proc = subprocess.run([sys.executable, str(MONITOR_SCRIPT)], cwd=REPO_DIR, env=env)
    if proc.returncode != 0:
        log.error("monitor.py terminato con codice %d", proc.returncode)

    git_push_results()


def main() -> None:
    log.info("Avvio PriceTracker local_runner sul branch '%s' (poll=%ds)", BRANCH, POLL_INTERVAL_SEC)
    last_auto_run = 0.0

    while RUNNING:
        git_sync_pull()
        has_pending, action, target_pid = read_pending_flags()
        now = time.monotonic()

        if has_pending:
            execute_monitor(is_manual=True, action=action, target_pid=target_pid)
            last_auto_run = time.monotonic()
        elif (now - last_auto_run) >= AUTO_SCAN_INTERVAL_SEC:
            execute_monitor(is_manual=False)
            last_auto_run = time.monotonic()

        deadline = time.monotonic() + POLL_INTERVAL_SEC
        while RUNNING and time.monotonic() < deadline:
            time.sleep(1)


if __name__ == "__main__":
    main()
