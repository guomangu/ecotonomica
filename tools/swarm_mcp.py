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
    WORKER_NAMES,
    WORKTREES_BASE_DIR,
    get_project_git_overview,
    merge_worker_into_main,
    project_lock,
    setup_project_worktrees,
    validate_project_name,
)
from tools.runtime_config import load_runtime_config  # noqa: E402
from tools.anythingllm import configured as anythingllm_configured  # noqa: E402
from tools.anythingllm import research as anythingllm_research_query  # noqa: E402
from tools.anythingllm import status as anythingllm_configuration_status  # noqa: E402
from tools.swarm_telemetry import git_activity_counts  # noqa: E402
from tools.daemon_service import (  # noqa: E402
    install_unit,
    render_unit,
    require_persistent_user_manager,
    systemctl,
    unit_name,
    unit_directory,
    unit_properties,
    verify_sleep_inhibitor,
    sleep_inhibitor_active,
)

STATE_DIR = BASE_DIR / "state"
DB_PATH = STATE_DIR / "swarm.db"
VALID_STATUSES = {"PENDING", "IN_PROGRESS", "BLOCKED", "DONE", "FAILED", "SUPERSEDED"}
mcp = FastMCP("swarm_tools")


@mcp.tool()
def anythingllm_status() -> str:
    """Show whether the optional AnythingLLM research connection is configured; never reveals its API key."""
    config = load_runtime_config(BASE_DIR)
    return anythingllm_configuration_status(config)


@mcp.tool()
def anythingllm_research(query: str, scope: str = "knowledge") -> str:
    """Retrieve AnythingLLM RAG context; use scope='web' only with audited read-only agent skills."""
    config = load_runtime_config(BASE_DIR)
    if scope == "web" and not anythingllm_configured(config):
        return anythingllm_configuration_status(config)
    return anythingllm_research_query(config, query, scope)


def _get_db() -> sqlite3.Connection:
    STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(STATE_DIR, 0o700)
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    os.chmod(DB_PATH, 0o600)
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
            status TEXT NOT NULL,
            exit_reason TEXT,
            exit_code INTEGER,
            stop_signal INTEGER,
            restart_count INTEGER NOT NULL DEFAULT 0,
            last_cycle INTEGER
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS daemon_cycles (
            run_id TEXT NOT NULL,
            project_name TEXT NOT NULL,
            cycle INTEGER NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            status TEXT NOT NULL,
            exit_code INTEGER,
            duration_seconds REAL,
            input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            event_count INTEGER NOT NULL DEFAULT 0,
            no_actionable_gaps INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (run_id, cycle)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_activity (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            project_name TEXT NOT NULL,
            run_id TEXT NOT NULL,
            cycle INTEGER NOT NULL,
            agent_id TEXT NOT NULL,
            agent_name TEXT NOT NULL,
            status TEXT NOT NULL,
            started_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            finished_at TEXT,
            UNIQUE (run_id, cycle, agent_id)
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS agent_activity_project_updated "
        "ON agent_activity(project_name, updated_at DESC)"
    )
    columns = {row[1] for row in conn.execute("PRAGMA table_info(daemon_runs)")}
    migrations = {
        "exit_reason": "TEXT",
        "exit_code": "INTEGER",
        "stop_signal": "INTEGER",
        "restart_count": "INTEGER NOT NULL DEFAULT 0",
        "last_cycle": "INTEGER",
    }
    for column, definition in migrations.items():
        if column not in columns:
            conn.execute(f"ALTER TABLE daemon_runs ADD COLUMN {column} {definition}")
    conn.commit()
    return conn


def _project_status_rows(project_name: str) -> list[tuple[str, str, str | None, str]]:
    validate_project_name(project_name)
    conn = _get_db()
    try:
        return conn.execute(
            "SELECT milestone_title, status, summary, updated_at "
            "FROM milestones WHERE project_name = ? "
            "AND status IN ('PENDING', 'IN_PROGRESS', 'BLOCKED', 'FAILED') ORDER BY id ASC",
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
    """Persist a milestone and regenerate ROADMAP.md from open work only."""
    validate_project_name(project_name)
    title = milestone_title.strip()
    normalized_status = status.strip().upper()
    if not title or len(title) > 200:
        raise ValueError("Le titre du jalon doit contenir de 1 à 200 caractères.")
    if normalized_status not in VALID_STATUSES:
        raise ValueError(f"Statut invalide. Valeurs permises : {', '.join(sorted(VALID_STATUSES))}.")
    if normalized_status in {"BLOCKED", "SUPERSEDED"} and not summary.strip():
        raise ValueError("Un jalon BLOCKED ou SUPERSEDED doit préciser la cause et la condition de reprise dans le résumé.")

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
            "WHERE project_name = ? "
            "AND status IN ('PENDING', 'IN_PROGRESS', 'BLOCKED', 'FAILED') ORDER BY id ASC",
            (project_name,),
        ).fetchall()
    finally:
        conn.close()

    project_dir = WORKSPACE_DIR / project_name
    project_dir.mkdir(parents=True, exist_ok=True)
    roadmap = [
        f"# Roadmap — {project_name}\n",
        f"_Dernière mise à jour : {now}_\n",
        "Cette page contient uniquement les objectifs ouverts. L'historique détaillé se consulte dans Git.",
        "",
    ]
    if not rows:
        roadmap.append("Aucun objectif ouvert. Au prochain cycle, auditer le projet selon `CULTURE.md`.")
    for row_title, row_status, row_summary, updated_at in rows:
        checkbox = "-" if row_status == "BLOCKED" else " "
        roadmap.append(f"- [{checkbox}] **{row_title}** (`{row_status}` — {updated_at})")
        if row_summary:
            roadmap.append(f"  - {row_summary}")
    (project_dir / "ROADMAP.md").write_text("\n".join(roadmap) + "\n", encoding="utf-8")
    return f"Jalon '{title}' enregistré ({normalized_status}); ROADMAP.md mis à jour."


@mcp.tool()
def get_swarm_status(project_name: str) -> str:
    """Show open milestones, completion count, runner status, and recent logs."""
    validate_project_name(project_name)
    rows = _project_status_rows(project_name)
    conn = _get_db()
    try:
        run = conn.execute(
            "SELECT run_id, pid, max_hours, started_at, finished_at, status, exit_reason, "
            "exit_code, stop_signal, restart_count, last_cycle "
            "FROM daemon_runs WHERE project_name = ? ORDER BY started_at DESC LIMIT 1",
            (project_name,),
        ).fetchone()
        completed_count = conn.execute(
            "SELECT COUNT(*) FROM milestones WHERE project_name = ? AND status = 'DONE'",
            (project_name,),
        ).fetchone()[0]
        superseded_count = conn.execute(
            "SELECT COUNT(*) FROM milestones WHERE project_name = ? AND status = 'SUPERSEDED'",
            (project_name,),
        ).fetchone()[0]
    finally:
        conn.close()
    pid_file = STATE_DIR / f"{project_name}.pid"
    daemon_status = "ARRÊTÉ"
    service = unit_properties(project_name)
    service_active = bool(
        service
        and service.get("LoadState") == "loaded"
        and service.get("ActiveState") in {"active", "activating", "reloading"}
    )
    if run and service_active:
        try:
            pid = int((service or {}).get("MainPID", "0"))
        except ValueError:
            pid = 0
        restart_count = (service or {}).get("NRestarts", "0")
        limit = "sans échéance" if run[2] is None else f"durée {run[2]:g} h"
        if service and service.get("ActiveState") == "activating":
            daemon_status = f"REPRISE EN COURS (systemd, {restart_count} redémarrage(s))"
        elif pid and _is_runner_process(pid, project_name):
            daemon_status = (
                f"ACTIF (PID {pid}, systemd utilisateur, {limit}, démarré {run[3]}, "
                f"{restart_count} redémarrage(s))"
            )
        else:
            daemon_status = f"DÉMARRAGE (systemd, {limit})"
        if pid:
            conn = _get_db()
            try:
                conn.execute(
                    "UPDATE daemon_runs SET pid = ? WHERE run_id = ?",
                    (pid, run[0]),
                )
                conn.commit()
            finally:
                conn.close()
            pid_file.write_text(str(pid), encoding="utf-8")
            os.chmod(pid_file, 0o600)
    elif run and run[5] in {"STARTING", "RUNNING", "STOPPING", "RESTARTING"} and run[1]:
        try:
            pid = int(run[1])
            if not _is_runner_process(pid, project_name):
                raise ProcessLookupError(pid)
            limit = "sans échéance" if run[2] is None else f"durée {run[2]:g} h"
            daemon_status = f"ACTIF (PID {pid}, {limit}, démarré {run[3]})"
        except (ValueError, ProcessLookupError, PermissionError):
            daemon_status = f"INTERRUPTED (dernier PID terminé; origine non attribuée)"
            conn = _get_db()
            try:
                conn.execute(
                    "UPDATE daemon_runs SET status = 'INTERRUPTED', finished_at = ?, "
                    "exit_reason = COALESCE(exit_reason, 'processus terminé sans état final; origine non attribuée') "
                    "WHERE run_id = ? AND status IN ('STARTING', 'RUNNING', 'STOPPING')",
                    (datetime.now().astimezone().isoformat(timespec="seconds"), run[0]),
                )
                conn.commit()
            finally:
                conn.close()
    elif run and run[5] in {"STARTING", "RUNNING", "STOPPING", "RESTARTING"}:
        result = service.get("Result", "inconnu") if service else "inconnu"
        main_status = service.get("ExecMainStatus", "?") if service else "?"
        reason = f"service inactif sans arrêt confirmé (systemd Result={result}, code={main_status})"
        daemon_status = "INTERRUPTED (service terminé)"
        conn = _get_db()
        try:
            conn.execute(
                "UPDATE daemon_runs SET status = 'INTERRUPTED', finished_at = ?, "
                "exit_reason = COALESCE(exit_reason, ?) WHERE run_id = ? "
                "AND status IN ('STARTING', 'RUNNING', 'STOPPING', 'RESTARTING')",
                (datetime.now().astimezone().isoformat(timespec="seconds"), reason, run[0]),
            )
            conn.commit()
        finally:
            conn.close()
    elif run:
        daemon_status = f"{run[5]} (démarré {run[3]})"
        if run[6]:
            daemon_status += f" — raison : {run[6]}"
        elif run[5] in {"STOPPED", "INTERRUPTED"}:
            daemon_status += "; motif non conservé dans l’historique précédent"
        if run[7] is not None:
            daemon_status += f"; code de sortie : {run[7]}"
        if run[8] is not None:
            daemon_status += f"; signal : {run[8]}"
        if run[9]:
            daemon_status += f"; {run[9]} démarrage(s)"
        if run[10] is not None:
            daemon_status += f"; dernier cycle : {run[10]}"

    if not service_active:
        unit_state = service.get("UnitFileState") if service else None
        if unit_state == "disabled":
            daemon_status += "; unité systemd désactivée"
        elif unit_state == "enabled":
            daemon_status += "; unité systemd activée mais arrêtée"
        elif unit_state == "masked":
            daemon_status += "; unité systemd masquée"

    lines = [
        f"=== SWARM {project_name} ===",
        f"Démon : {daemon_status}",
        f"Historique compact : {completed_count} terminés, {superseded_count} remplacés ou différés",
        "\nJalons ouverts :",
    ]
    if not rows:
        lines.append("  Aucun jalon actionnable.")
    for title, status, summary, updated_at in rows:
        suffix = f" — {summary}" if summary else ""
        lines.append(f"  - [{status}] {title} ({updated_at}){suffix}")

    conn = _get_db()
    try:
        agents = conn.execute(
            "SELECT agent_name, status, cycle FROM agent_activity WHERE project_name = ? "
            "ORDER BY updated_at DESC LIMIT 12",
            (project_name,),
        ).fetchall()
    finally:
        conn.close()
    lines.append("\nAgents observés dans les événements CLI :")
    if agents:
        for agent_name, status, cycle in agents:
            lines.append(f"  - {agent_name} — {status}, cycle {cycle}")
    else:
        lines.append("  Aucun événement d’agent enregistré pour le moment.")

    log_file = STATE_DIR / f"{project_name}.log"
    if log_file.exists():
        tail = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
        lines.extend(["\nJournal récent :", *[f"  {line}" for line in tail]])
    return "\n".join(lines)


@mcp.tool()
def get_swarm_activity(project_name: str, limit: int = 20) -> str:
    """Show persisted Codex agent events, cycle/token totals, and Git file/folder counts."""
    validate_project_name(project_name)
    if not 1 <= limit <= 100:
        raise ValueError("limit doit être compris entre 1 et 100.")
    conn = _get_db()
    try:
        totals = conn.execute(
            "SELECT COUNT(*), SUM(status = 'DONE'), SUM(status IN ('FAILED', 'INTERRUPTED')), "
            "COALESCE(SUM(input_tokens), 0), COALESCE(SUM(output_tokens), 0), "
            "COALESCE(SUM(event_count), 0) FROM daemon_cycles WHERE project_name = ?",
            (project_name,),
        ).fetchone()
        agent_totals = conn.execute(
            "SELECT COUNT(*), SUM(status = 'RUNNING'), SUM(status = 'DONE'), "
            "SUM(status IN ('FAILED', 'INTERRUPTED')) FROM agent_activity WHERE project_name = ?",
            (project_name,),
        ).fetchone()
        agents = conn.execute(
            "SELECT agent_name, status, cycle, updated_at FROM agent_activity "
            "WHERE project_name = ? ORDER BY updated_at DESC LIMIT ?",
            (project_name, limit),
        ).fetchall()
        cycles = conn.execute(
            "SELECT cycle, status, started_at, finished_at, duration_seconds, exit_code "
            "FROM daemon_cycles WHERE project_name = ? ORDER BY started_at DESC LIMIT 5",
            (project_name,),
        ).fetchall()
    finally:
        conn.close()

    cycle_count, cycle_done, cycle_failed, input_tokens, output_tokens, event_count = totals
    agent_count, agent_running, agent_done, agent_failed = agent_totals
    lines = [
        f"=== ACTIVITÉ {project_name} ===",
        (
            f"Cycles: {cycle_count}; réussis: {cycle_done or 0}; échoués/interrompus: {cycle_failed or 0}; "
            f"événements CLI: {event_count}; tokens d’entrée/sortie rapportés: "
            f"{input_tokens}/{output_tokens}."
        ),
        (
            f"Agents observés: {agent_count}; actifs: {agent_running or 0}; terminés: {agent_done or 0}; "
            f"échoués/interrompus: {agent_failed or 0}."
        ),
        "\nAgents récents :",
    ]
    if agents:
        for agent_name, status, cycle, updated_at in agents:
            lines.append(f"  - {agent_name}: {status}, cycle {cycle}, dernière activité {updated_at}")
    else:
        lines.append("  Aucune activité d’agent enregistrée; le flux JSONL ne contient pas encore d’événement reconnu.")
    lines.append("\nCycles récents :")
    if cycles:
        for cycle, status, started, finished, duration, exit_code in cycles:
            timing = f"{duration:.1f} s" if duration is not None else "en cours"
            code_text = "" if exit_code is None else f", code {exit_code}"
            lines.append(f"  - #{cycle}: {status}, {timing}{code_text} ({started} → {finished or '…'})")
    else:
        lines.append("  Aucun cycle enregistré.")

    project_dir = WORKSPACE_DIR / project_name
    repos = [("main", project_dir)]
    repos.extend(
        (worker, WORKTREES_BASE_DIR / project_name / worker)
        for worker in WORKER_NAMES
    )
    lines.append("\nGit — fichiers, dossiers et fichiers modifiés :")
    available = False
    for name, repo_dir in repos:
        counts = git_activity_counts(repo_dir)
        if counts is None:
            continue
        available = True
        files, directories, changed = counts
        file_label = "fichier" if files == 1 else "fichiers"
        directory_label = "dossier" if directories == 1 else "dossiers"
        lines.append(
            f"  - {name}: {files} {file_label}, {directories} {directory_label}, "
            f"{changed} modifié(s)/non suivi(s)"
        )
    if not available:
        lines.append("  Aucun dépôt initialisé.")
    lines.append(
        "Les événements d’agent proviennent de codex exec --json; ce relevé MCP est un instantané "
        "consultable dans le fil ChatGPT, pas une mise à jour automatique du panneau natif des sous-agents."
    )
    return "\n".join(lines)


def _finish_daemon_run(
    run_id: str,
    status: str,
    reason: str,
    *,
    exit_code: int | None = None,
    stop_signal: int | None = None,
) -> None:
    conn = _get_db()
    try:
        conn.execute(
            "UPDATE daemon_runs SET status = ?, finished_at = ?, exit_reason = ?, "
            "exit_code = ?, stop_signal = ? WHERE run_id = ?",
            (
                status,
                datetime.now().astimezone().isoformat(timespec="seconds"),
                reason,
                exit_code,
                stop_signal,
                run_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _start_autonomous_daemon_unlocked(project_name: str, max_hours: float | None = None) -> str:
    validate_project_name(project_name)
    config = load_runtime_config(BASE_DIR)
    effective_hours = config.duration_hours if max_hours is None else max_hours
    if effective_hours is not None and (not math.isfinite(effective_hours) or effective_hours <= 0):
        raise ValueError("max_hours doit être un nombre positif et fini.")
    try:
        require_persistent_user_manager()
        sleep_inhibitor = verify_sleep_inhibitor()
    except RuntimeError as exc:
        return f"Démon non démarré : {exc}"

    codex = shutil.which("codex")
    if not codex:
        return "Codex CLI est introuvable dans PATH. Installe-le avant de démarrer le démon."
    login = subprocess.run([codex, "login", "status"], capture_output=True, text=True, check=False)
    if login.returncode or "Logged in" not in login.stdout + login.stderr:
        return "Codex CLI n'est pas connecté. Lance 'codex login' puis réessaie."

    setup_project_worktrees(project_name)
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    pid_file = STATE_DIR / f"{project_name}.pid"
    service = unit_properties(project_name)
    if service and service.get("LoadState") == "loaded" and service.get("ActiveState") in {
        "active",
        "activating",
        "reloading",
    }:
        pid = service.get("MainPID", "0")
        return f"Le démon supervisé tourne déjà pour '{project_name}' (PID {pid})."
    if pid_file.exists():
        try:
            existing_pid = int(pid_file.read_text(encoding="utf-8").strip())
            if _is_runner_process(existing_pid, project_name):
                return (
                    f"Un ancien démon non supervisé tourne encore pour '{project_name}' "
                    f"(PID {existing_pid}); arrête-le avant la migration."
                )
            pid_file.unlink(missing_ok=True)
        except (ValueError, ProcessLookupError, PermissionError):
            pid_file.unlink(missing_ok=True)

    log_file = STATE_DIR / f"{project_name}.log"
    runner = BASE_DIR / "daemon" / "autonomous_runner.py"
    python_bin = BASE_DIR / ".venv" / "bin" / "python"
    if not runner.is_file() or not python_bin.is_file():
        raise RuntimeError("L'installation est incomplète. Relance ./install.sh.")

    env = os.environ.copy()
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

    unit_contents = render_unit(
        project_name,
        run_id,
        systemd_inhibit=sleep_inhibitor,
        python_bin=python_bin,
        runner=runner,
        base_dir=BASE_DIR,
        path=env.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        home=env.get("HOME", str(Path.home())),
        codex_home=env.get("CODEX_HOME"),
        xdg_config_home=env.get("XDG_CONFIG_HOME"),
        max_hours=effective_hours,
    )
    try:
        unit_file = install_unit(project_name, unit_contents)
        reload_result = systemctl("daemon-reload")
    except Exception as exc:
        _finish_daemon_run(run_id, "FAILED", f"création/chargement du service: {type(exc).__name__}", exit_code=1)
        return f"Démon non démarré : impossible d’installer son service systemd ({type(exc).__name__})."
    if reload_result.returncode:
        reason = reload_result.stderr.strip() or reload_result.stdout.strip() or "daemon-reload refusé"
        _finish_daemon_run(run_id, "FAILED", f"systemd daemon-reload: {reason}", exit_code=1)
        return f"Démon non démarré : systemd n’a pas chargé {unit_file} ({reason})."

    try:
        start_result = systemctl("enable", "--now", unit_name(project_name), timeout=60)
    except RuntimeError as exc:
        service = unit_properties(project_name)
        if not service or service.get("ActiveState") not in {"active", "activating", "reloading"}:
            systemctl("disable", "--now", unit_name(project_name), timeout=75)
            _finish_daemon_run(run_id, "FAILED", f"systemd enable/start: {exc}", exit_code=1)
            return f"Démon non démarré : {exc}"
        start_result = subprocess.CompletedProcess(
            args=["systemctl", "--user", "enable", "--now", unit_name(project_name)],
            returncode=0,
            stdout="",
            stderr="",
        )
    if start_result.returncode:
        reason = start_result.stderr.strip() or start_result.stdout.strip() or "échec systemd"
        systemctl("disable", "--now", unit_name(project_name), timeout=75)
        _finish_daemon_run(run_id, "FAILED", f"systemd enable/start: {reason}", exit_code=1)
        return f"Démon non démarré : systemd n’a pas activé le service ({reason}). Journal : {log_file}"

    startup_deadline = time.monotonic() + 45
    daemon_pid = 0
    inhibitor_ready = False
    last_inhibitor_check = 0.0
    while time.monotonic() < startup_deadline:
        service = unit_properties(project_name)
        if service and service.get("ActiveState") == "active":
            try:
                daemon_pid = int(service.get("MainPID", "0"))
            except ValueError:
                daemon_pid = 0
            if daemon_pid and _is_runner_process(daemon_pid, project_name):
                now = time.monotonic()
                if now - last_inhibitor_check >= 1:
                    inhibitor_ready = sleep_inhibitor_active(project_name)
                    last_inhibitor_check = now
                if inhibitor_ready:
                    break
        if service and service.get("ActiveState") == "failed":
            break
        time.sleep(0.2)

    if not daemon_pid or not _is_runner_process(daemon_pid, project_name) or not inhibitor_ready:
        systemctl("disable", "--now", unit_name(project_name), timeout=75)
        conn = _get_db()
        try:
            row = conn.execute(
                "SELECT status, exit_reason FROM daemon_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        finally:
            conn.close()
        status, reason = row if row else ("FAILED", "service did not become ready")
        if status in {"STARTING", "RUNNING"}:
            reason = (
                "sleep inhibitor was not acquired"
                if daemon_pid and _is_runner_process(daemon_pid, project_name) and not inhibitor_ready
                else "systemd startup timeout or runner exited before readiness"
            )
            _finish_daemon_run(run_id, "FAILED", reason, exit_code=1)
        return (
            f"Le démon supervisé ne s’est pas initialisé ({reason or status}). "
            f"Journal : {log_file}"
        )

    conn = _get_db()
    try:
        conn.execute("UPDATE daemon_runs SET pid = ? WHERE run_id = ?", (daemon_pid, run_id))
        conn.commit()
    finally:
        conn.close()
    pid_file.write_text(str(daemon_pid), encoding="utf-8")
    os.chmod(pid_file, 0o600)
    duration_text = (
        "sans échéance; reprise automatique après échec et redémarrage du poste"
        if effective_hours is None
        else f"maximum {effective_hours:g} h; reprise automatique après échec"
    )
    return (
        f"Démon démarré et supervisé pour '{project_name}' (PID {daemon_pid}, {duration_text}). "
        "Service activé au démarrage de la session système persistante.\n"
        f"Journal : {log_file}"
    )


@mcp.tool()
def start_autonomous_daemon(
    project_name: str,
    max_hours: float | None = None,
    detached_mode: bool = False,
) -> str:
    """Start a persistent, systemd-supervised runner after an explicit background request."""
    if detached_mode is not True:
        return (
            "Démon non démarré : le mode détaché doit être demandé explicitement et nécessite "
            "detached_mode=true. Si la demande est de poursuivre en arrière-plan pendant "
            "l’absence de l’utilisateur, cette option correspond à ce besoin."
        )
    validate_project_name(project_name)
    with project_lock(project_name, "daemon"):
        return _start_autonomous_daemon_unlocked(project_name, max_hours)


def _stop_autonomous_daemon_unlocked(project_name: str) -> str:
    validate_project_name(project_name)
    pid_file = STATE_DIR / f"{project_name}.pid"
    service = unit_properties(project_name)
    if service and service.get("LoadState") == "loaded":
        unit = unit_name(project_name)
        was_active = service.get("ActiveState") in {"active", "activating", "reloading"}
        if was_active:
            conn = _get_db()
            try:
                conn.execute(
                    "UPDATE daemon_runs SET status = 'STOPPING' WHERE project_name = ? "
                    "AND status IN ('STARTING', 'RUNNING', 'RESTARTING')",
                    (project_name,),
                )
                conn.commit()
            finally:
                conn.close()
        stopped = systemctl("disable", "--now", unit, timeout=75)
        if stopped.returncode:
            detail = stopped.stderr.strip() or stopped.stdout.strip() or "systemd stop failed"
            return f"Arrêt/désactivation demandé mais non confirmé par systemd : {detail}"
        final = unit_properties(project_name)
        if final and final.get("ActiveState") in {"active", "activating", "reloading"}:
            return f"Signal d’arrêt envoyé au service '{unit}'; il termine son arrêt gracieux."
        if was_active:
            conn = _get_db()
            try:
                conn.execute(
                    "UPDATE daemon_runs SET status = 'STOPPED', finished_at = ?, "
                    "exit_reason = 'arrêt volontaire via stop_autonomous_daemon', "
                    "exit_code = 0, stop_signal = 15 WHERE project_name = ? "
                    "AND status IN ('STARTING', 'RUNNING', 'STOPPING', 'RESTARTING')",
                    (datetime.now().astimezone().isoformat(timespec="seconds"), project_name),
                )
                now = datetime.now().astimezone().isoformat(timespec="seconds")
                conn.execute(
                    "UPDATE agent_activity SET status = 'INTERRUPTED', updated_at = ?, finished_at = ? "
                    "WHERE project_name = ? AND status = 'RUNNING'",
                    (now, now, project_name),
                )
                conn.commit()
            finally:
                conn.close()
        pid_file.unlink(missing_ok=True)
        if was_active:
            return f"Démon de '{project_name}' arrêté et désactivé au démarrage (service systemd confirmé inactif)."
        return f"Service systemd de '{project_name}' désactivé; aucun processus actif trouvé."
    if (unit_directory() / unit_name(project_name)).exists() and service is None:
        return (
            f"Le gestionnaire systemd utilisateur est injoignable; aucun signal direct envoyé au service "
            f"'{unit_name(project_name)}' pour éviter qu’il redémarre immédiatement."
        )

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
