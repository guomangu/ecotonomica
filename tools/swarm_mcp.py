from __future__ import annotations

import math
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

from mcp.server.fastmcp import FastMCP

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from tools.git_worktree import (  # noqa: E402
    WORKSPACE_DIR,
    get_project_git_overview,
    merge_worker_into_main,
    project_lock,
    setup_project_worktrees,
    validate_project_name,
)
from tools.runtime_config import load_runtime_config  # noqa: E402

STATE_DIR = BASE_DIR / "state"
DB_PATH = STATE_DIR / "swarm.db"
VALID_STATUSES = {"PENDING", "IN_PROGRESS", "DONE", "FAILED"}
mcp = FastMCP("swarm_tools")


def _get_db() -> sqlite3.Connection:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS milestones (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_name TEXT NOT NULL,
            milestone_title TEXT NOT NULL,
            status TEXT NOT NULL,
            summary TEXT,
            updated_at TEXT NOT NULL,
            UNIQUE(project_name, milestone_title)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daemon_runs (
            run_id TEXT PRIMARY KEY,
            project_name TEXT NOT NULL,
            pid INTEGER,
            max_hours REAL,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            status TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def _project_status_rows(project_name: str) -> list[tuple[str, str, str | None, str]]:
    validate_project_name(project_name)
    conn = _get_db()
    try:
        return conn.execute(
            "SELECT milestone_title, status, summary, updated_at "
            "FROM milestones WHERE project_name = ? ORDER BY id ASC",
            (project_name,),
        ).fetchall()
    finally:
        conn.close()


def _is_runner_process(pid: int, project_name: str) -> bool:
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False
    cmdline = Path(f"/proc/{pid}/cmdline")
    if not cmdline.is_file():
        return True
    args = [part.decode("utf-8", errors="replace") for part in cmdline.read_bytes().split(b"\0") if part]
    return any(arg.endswith("autonomous_runner.py") for arg in args) and any(
        args[index + 1] == project_name
        for index, value in enumerate(args[:-1])
        if value == "--project"
    )


@mcp.tool()
def init_project_workspace(project_name: str) -> str:
    """Initialize workspace/<name> and create the four worker Git worktrees."""
    project_dir, worker_paths = setup_project_worktrees(project_name)
    details = "\n".join(f"  - {name}: {path}" for name, path in worker_paths.items())
    return f"Projet '{project_name}' initialisé dans : {project_dir}\nWorktrees prêts :\n{details}"


@mcp.tool()
def merge_worker_branch(project_name: str, worker_name: str) -> str:
    """Commit and merge a worker branch, then fast-forward clean sibling worktrees."""
    return merge_worker_into_main(project_name, worker_name)


@mcp.tool()
def git_status_overview(project_name: str) -> str:
    """Show Git state for the project and its four worker worktrees."""
    return get_project_git_overview(project_name)


@mcp.tool()
def update_roadmap_checkpoint(
    project_name: str,
    milestone_title: str,
    status: str,
    summary: str = "",
) -> str:
    """Persist a milestone state in SQLite and regenerate the project's ROADMAP.md."""
    validate_project_name(project_name)
    title = milestone_title.strip()
    normalized_status = status.strip().upper()
    if not title or len(title) > 200:
        raise ValueError("Le titre du jalon doit contenir de 1 à 200 caractères.")
    if normalized_status not in VALID_STATUSES:
        raise ValueError(f"Statut invalide. Valeurs permises : {', '.join(sorted(VALID_STATUSES))}.")

    now = datetime.now().astimezone().isoformat(timespec="seconds")
    conn = _get_db()
    try:
        conn.execute(
            """
            INSERT INTO milestones (project_name, milestone_title, status, summary, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(project_name, milestone_title) DO UPDATE SET
                status = excluded.status,
                summary = excluded.summary,
                updated_at = excluded.updated_at
            """,
            (project_name, title, normalized_status, summary, now),
        )
        conn.commit()
        rows = conn.execute(
            "SELECT milestone_title, status, summary, updated_at FROM milestones "
            "WHERE project_name = ? ORDER BY id ASC",
            (project_name,),
        ).fetchall()
    finally:
        conn.close()

    project_dir = WORKSPACE_DIR / project_name
    project_dir.mkdir(parents=True, exist_ok=True)
    roadmap = [f"# Roadmap Autonome — {project_name}\n", f"_Dernière mise à jour : {now}_\n"]
    for row_title, row_status, row_summary, updated_at in rows:
        checkbox = "x" if row_status == "DONE" else " "
        roadmap.append(f"- [{checkbox}] **{row_title}** (`{row_status}` — {updated_at})")
        if row_summary:
            roadmap.append(f"  - {row_summary}")
    (project_dir / "ROADMAP.md").write_text("\n".join(roadmap) + "\n", encoding="utf-8")
    return f"Jalon '{title}' enregistré ({normalized_status}); ROADMAP.md mis à jour."


@mcp.tool()
def get_swarm_status(project_name: str) -> str:
    """Show saved milestones, autonomous-runner status, and recent runner logs."""
    validate_project_name(project_name)
    rows = _project_status_rows(project_name)
    conn = _get_db()
    try:
        run = conn.execute(
            "SELECT run_id, pid, max_hours, started_at, finished_at, status "
            "FROM daemon_runs WHERE project_name = ? ORDER BY started_at DESC LIMIT 1",
            (project_name,),
        ).fetchone()
    finally:
        conn.close()
    pid_file = STATE_DIR / f"{project_name}.pid"
    daemon_status = "ARRÊTÉ"
    if run and run[1]:
        try:
            pid = int(run[1])
            if not _is_runner_process(pid, project_name):
                raise ProcessLookupError(pid)
            limit = "sans échéance" if run[2] is None else f"durée {run[2]:g} h"
            daemon_status = f"ACTIF (PID {pid}, {limit}, démarré {run[3]})"
        except (ValueError, ProcessLookupError, PermissionError):
            daemon_status = f"{run[5]} (dernier PID terminé)"
            conn = _get_db()
            try:
                conn.execute(
                    "UPDATE daemon_runs SET status = 'INTERRUPTED', finished_at = ? "
                    "WHERE run_id = ? AND status IN ('STARTING', 'RUNNING', 'STOPPING')",
                    (datetime.now().astimezone().isoformat(timespec="seconds"), run[0]),
                )
                conn.commit()
            finally:
                conn.close()
    elif run:
        daemon_status = f"{run[5]} (démarré {run[3]})"

    lines = [f"=== SWARM {project_name} ===", f"Démon : {daemon_status}", "\nJalons :"]
    if not rows:
        lines.append("  Aucun jalon enregistré.")
    for title, status, summary, updated_at in rows:
        suffix = f" — {summary}" if summary else ""
        lines.append(f"  - [{status}] {title} ({updated_at}){suffix}")

    log_file = STATE_DIR / f"{project_name}.log"
    if log_file.exists():
        tail = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
        lines.extend(["\nJournal récent :", *[f"  {line}" for line in tail]])
    return "\n".join(lines)


def _start_autonomous_daemon_unlocked(project_name: str, max_hours: float | None = None) -> str:
    validate_project_name(project_name)
    config = load_runtime_config(BASE_DIR)
    effective_hours = config.duration_hours if max_hours is None else max_hours
    if effective_hours is not None and (not math.isfinite(effective_hours) or effective_hours <= 0):
        raise ValueError("max_hours doit être un nombre positif et fini.")
    codex = shutil.which("codex")
    if not codex:
        return "Codex CLI est introuvable dans PATH. Installe-le avant de démarrer le démon."
    login = subprocess.run([codex, "login", "status"], capture_output=True, text=True, check=False)
    if login.returncode or "Logged in" not in login.stdout + login.stderr:
        return "Codex CLI n'est pas connecté. Lance 'codex login' puis réessaie."

    setup_project_worktrees(project_name)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    pid_file = STATE_DIR / f"{project_name}.pid"
    if pid_file.exists():
        try:
            existing_pid = int(pid_file.read_text(encoding="utf-8").strip())
            if _is_runner_process(existing_pid, project_name):
                return f"Le démon tourne déjà pour '{project_name}' (PID {existing_pid})."
            raise ProcessLookupError(existing_pid)
        except (ValueError, ProcessLookupError, PermissionError):
            pid_file.unlink(missing_ok=True)

    log_file = STATE_DIR / f"{project_name}.log"
    runner = BASE_DIR / "daemon" / "autonomous_runner.py"
    python_bin = BASE_DIR / ".venv" / "bin" / "python"
    if not runner.is_file() or not python_bin.is_file():
        raise RuntimeError("L'installation est incomplète. Relance ./install.sh.")

    env = os.environ.copy()
    # Keep the no-API-key design: codex uses the ChatGPT OAuth session checked above.
    env.pop("OPENAI_API_KEY", None)
    env.pop("CODEX_API_KEY", None)
    run_id = uuid.uuid4().hex
    started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    conn = _get_db()
    try:
        conn.execute(
            "INSERT INTO daemon_runs (run_id, project_name, max_hours, started_at, status) "
            "VALUES (?, ?, ?, ?, 'STARTING')",
            (run_id, project_name, effective_hours, started_at),
        )
        conn.commit()
    finally:
        conn.close()

    command = [str(python_bin), "-u", str(runner), "--project", project_name, "--run-id", run_id]
    if effective_hours is not None:
        command.extend(["--max-hours", str(effective_hours)])
    with log_file.open("a", encoding="utf-8") as log:
        try:
            proc = subprocess.Popen(
                command,
                cwd=str(BASE_DIR),
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except Exception:
            conn = _get_db()
            try:
                conn.execute(
                    "UPDATE daemon_runs SET status = 'FAILED', finished_at = ? WHERE run_id = ?",
                    (datetime.now().astimezone().isoformat(timespec="seconds"), run_id),
                )
                conn.commit()
            finally:
                conn.close()
            raise
    pid_file.write_text(str(proc.pid), encoding="utf-8")
    conn = _get_db()
    try:
        conn.execute("UPDATE daemon_runs SET pid = ? WHERE run_id = ?", (proc.pid, run_id))
        conn.commit()
    finally:
        conn.close()

    startup_deadline = time.monotonic() + 30
    run_status = "STARTING"
    while time.monotonic() < startup_deadline:
        conn = _get_db()
        try:
            row = conn.execute(
                "SELECT status FROM daemon_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            run_status = row[0] if row else "FAILED"
        finally:
            conn.close()
        if run_status != "STARTING" or proc.poll() is not None:
            break
        time.sleep(0.1)

    if run_status == "STARTING":
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=5)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        conn = _get_db()
        try:
            conn.execute(
                "UPDATE daemon_runs SET status = 'FAILED', finished_at = ? "
                "WHERE run_id = ? AND status = 'STARTING'",
                (datetime.now().astimezone().isoformat(timespec="seconds"), run_id),
            )
            conn.commit()
            row = conn.execute(
                "SELECT status FROM daemon_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            run_status = row[0] if row else "FAILED"
        finally:
            conn.close()

    if run_status != "RUNNING" or proc.poll() is not None:
        # A short deadline or startup failure can finish before start returns.
        # Keep the terminal outcome and remove only this run's stale PID.
        if pid_file.exists() and pid_file.read_text(encoding="utf-8").strip() == str(proc.pid):
            pid_file.unlink(missing_ok=True)
        conn = _get_db()
        try:
            conn.execute(
                "UPDATE daemon_runs SET status = 'FAILED', finished_at = ? "
                "WHERE run_id = ? AND status IN ('STARTING', 'RUNNING') AND ? IS NOT NULL",
                (datetime.now().astimezone().isoformat(timespec="seconds"), run_id, proc.poll()),
            )
            conn.commit()
            row = conn.execute(
                "SELECT status FROM daemon_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
            run_status = row[0] if row else "FAILED"
        finally:
            conn.close()
        return (
            f"Le démon de '{project_name}' s'est terminé pendant le démarrage "
            f"({run_status}). Journal : {log_file}"
        )
    duration_text = "sans échéance; arrêt manuel requis" if effective_hours is None else f"maximum {effective_hours:g} h"
    return (
        f"Démon démarré pour '{project_name}' (PID {proc.pid}, {duration_text}).\n"
        f"Journal : {log_file}"
    )


@mcp.tool()
def start_autonomous_daemon(
    project_name: str,
    max_hours: float | None = None,
    detached_mode: bool = False,
) -> str:
    """Start a detached runner only after an explicit detached-mode request."""
    if detached_mode is not True:
        return (
            "Démon non démarré : le mode détaché doit être demandé explicitement et nécessite "
            "detached_mode=true. Une demande autonome, une durée ou « sans intervention » "
            "depuis l'application reste dans le fil visible avec ses sous-agents."
        )
    validate_project_name(project_name)
    with project_lock(project_name, "daemon"):
        return _start_autonomous_daemon_unlocked(project_name, max_hours)


def _stop_autonomous_daemon_unlocked(project_name: str) -> str:
    validate_project_name(project_name)
    pid_file = STATE_DIR / f"{project_name}.pid"
    if not pid_file.exists():
        return f"Aucun démon actif trouvé pour '{project_name}'."
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        if not _is_runner_process(pid, project_name):
            pid_file.unlink(missing_ok=True)
            return f"Aucun processus du démon '{project_name}' ne correspond au PID {pid}; fichier PID nettoyé."
        conn = _get_db()
        try:
            conn.execute(
                "UPDATE daemon_runs SET status = 'STOPPING' WHERE project_name = ? "
                "AND pid = ? AND status = 'RUNNING'",
                (project_name, pid),
            )
            conn.commit()
        finally:
            conn.close()
        os.killpg(os.getpgid(pid), signal.SIGTERM)
        return f"Signal d'arrêt envoyé au démon de '{project_name}' (PID {pid})."
    except (ValueError, ProcessLookupError, PermissionError) as exc:
        pid_file.unlink(missing_ok=True)
        conn = _get_db()
        try:
            conn.execute(
                "UPDATE daemon_runs SET status = 'STOPPED', finished_at = ? WHERE project_name = ? "
                "AND status IN ('STARTING', 'RUNNING', 'STOPPING')",
                (datetime.now().astimezone().isoformat(timespec="seconds"), project_name),
            )
            conn.commit()
        finally:
            conn.close()
        return f"Démon déjà arrêté ({exc}); fichier PID nettoyé."


@mcp.tool()
def stop_autonomous_daemon(project_name: str) -> str:
    """Stop the project's autonomous runner process group."""
    validate_project_name(project_name)
    with project_lock(project_name, "daemon"):
        return _stop_autonomous_daemon_unlocked(project_name)


if __name__ == "__main__":
    mcp.run(transport="stdio")
