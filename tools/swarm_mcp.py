from __future__ import annotations

import math
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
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
    setup_project_worktrees,
    validate_project_name,
)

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
    pid_file = STATE_DIR / f"{project_name}.pid"
    daemon_status = "ARRÊTÉ"
    if pid_file.exists():
        try:
            pid = int(pid_file.read_text(encoding="utf-8").strip())
            os.kill(pid, 0)
            daemon_status = f"ACTIF (PID {pid})"
        except (ValueError, ProcessLookupError, PermissionError):
            daemon_status = "ARRÊTÉ (PID obsolète)"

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


@mcp.tool()
def start_autonomous_daemon(project_name: str, max_hours: float = 48.0) -> str:
    """Start the background Codex CLI runner using the existing ChatGPT login."""
    validate_project_name(project_name)
    if not math.isfinite(max_hours) or max_hours <= 0:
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
            os.kill(existing_pid, 0)
            return f"Le démon tourne déjà pour '{project_name}' (PID {existing_pid})."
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
    with log_file.open("a", encoding="utf-8") as log:
        proc = subprocess.Popen(
            [
                str(python_bin), "-u", str(runner), "--project", project_name,
                "--max-hours", str(max_hours),
            ],
            cwd=str(BASE_DIR),
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    pid_file.write_text(str(proc.pid), encoding="utf-8")
    return (
        f"Démon démarré pour '{project_name}' (PID {proc.pid}, maximum {max_hours:g} h).\n"
        f"Journal : {log_file}"
    )


@mcp.tool()
def stop_autonomous_daemon(project_name: str) -> str:
    """Stop the project's autonomous runner process group."""
    validate_project_name(project_name)
    pid_file = STATE_DIR / f"{project_name}.pid"
    if not pid_file.exists():
        return f"Aucun démon actif trouvé pour '{project_name}'."
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        os.killpg(os.getpgid(pid), signal.SIGTERM)
        pid_file.unlink(missing_ok=True)
        return f"Démon arrêté pour '{project_name}' (PID {pid})."
    except (ValueError, ProcessLookupError, PermissionError) as exc:
        pid_file.unlink(missing_ok=True)
        return f"Démon déjà arrêté ({exc}); fichier PID nettoyé."


if __name__ == "__main__":
    mcp.run(transport="stdio")
