from __future__ import annotations

import argparse
import math
import os
import signal
import shutil
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from tools.git_worktree import setup_project_worktrees, validate_project_name  # noqa: E402
from tools.runtime_config import build_codex_command, load_runtime_config  # noqa: E402

STATE_DIR = BASE_DIR / "state"
DB_PATH = STATE_DIR / "swarm.db"
STOP_EVENT = threading.Event()


def _handle_stop_signal(signum: int, _frame: object) -> None:
    STOP_EVENT.set()
    print(f"[{datetime.now().astimezone().isoformat()}] Signal d'arrêt reçu ({signum}).", flush=True)


def _has_open_objectives(project_name: str) -> bool:
    if DB_PATH.exists():
        conn = sqlite3.connect(str(DB_PATH), timeout=30)
        try:
            rows = conn.execute(
                "SELECT status FROM milestones WHERE project_name = ?", (project_name,)
            ).fetchall()
            if any(row[0] in {"PENDING", "IN_PROGRESS", "FAILED"} for row in rows):
                return True
        except sqlite3.OperationalError:
            pass
        finally:
            conn.close()
    roadmap = BASE_DIR / "workspace" / project_name / "ROADMAP.md"
    if not roadmap.is_file():
        return False
    return any(
        line.lstrip().startswith("- [ ]") or "`IN_PROGRESS`" in line or "`FAILED`" in line
        for line in roadmap.read_text(encoding="utf-8", errors="replace").splitlines()
    )


def _set_run_state(run_id: str, status: str, *, finished: bool = False) -> None:
    if not DB_PATH.exists():
        return
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    try:
        finished_at = datetime.now().astimezone().isoformat(timespec="seconds") if finished else None
        if finished:
            conn.execute(
                "UPDATE daemon_runs SET status = ?, finished_at = ? WHERE run_id = ?",
                (status, finished_at, run_id),
            )
        else:
            conn.execute("UPDATE daemon_runs SET status = ? WHERE run_id = ?", (status, run_id))
        conn.commit()
    finally:
        conn.close()


def _codex_environment() -> tuple[str, dict[str, str]]:
    codex = shutil.which("codex")
    if not codex:
        raise RuntimeError("Codex CLI est introuvable dans PATH.")
    login = subprocess.run([codex, "login", "status"], capture_output=True, text=True, check=False)
    if login.returncode or "Logged in" not in login.stdout + login.stderr:
        raise RuntimeError("Codex CLI n'est plus connecté. Lance `codex login`.")
    env = os.environ.copy()
    # The runner uses the ChatGPT OAuth session, never an API key from the shell.
    env.pop("OPENAI_API_KEY", None)
    env.pop("CODEX_API_KEY", None)
    return codex, env


def _cycle_prompt(
    project_name: str,
    project_dir: Path,
    cycle: int,
    has_open_goal: bool,
    benchmark_repositories: tuple[str, ...],
    web_search: bool,
) -> str:
    if has_open_goal:
        objective_step = (
            "La base persistante contient un objectif PENDING, IN_PROGRESS ou FAILED. Lis aussi ROADMAP.md, "
            "puis poursuis le premier objectif ouvert sans en abandonner les critères."
        )
    else:
        objective_step = (
            "Il n'y a pas d'objectif ouvert enregistré. Ne termine pas le projet et n'arrête pas "
            "le cycle : effectue un audit interne, consulte CULTURE.md à la racine du portable, "
            "puis crée un petit backlog priorisé de 3 à 5 objectifs réels dans ROADMAP.md via "
            "update_roadmap_checkpoint. Choisis ensuite le premier objectif."
        )
    if benchmark_repositories:
        benchmark_hint = "Dépôts configurés par l'utilisateur : " + ", ".join(benchmark_repositories)
    elif web_search:
        benchmark_hint = (
            "Aucun dépôt de comparaison configuré. Si la roadmap n'a plus d'objectif ouvert, "
            "cherche des dépôts publics pertinents avec la recherche web et vérifie leur licence."
        )
    else:
        benchmark_hint = (
            "La recherche web est désactivée; utilise les sources locales déjà fournies et "
            "l'audit interne, sans prétendre avoir vérifié de dépôts externes."
        )
    return (
        f"Cycle autonome #{cycle} pour `{project_name}` situé dans `{project_dir}`.\n"
        f"1. Lis CAHIER_DES_CHARGES.md, ROADMAP.md, l'état Git et le code du projet. {objective_step}\n"
        f"2. {benchmark_hint} Utilise aussi workspace/{project_name}/BENCHMARKS.md s'il existe.\n"
        "3. Pour toute idée concurrente, adapte le concept au projet, n'importe pas de code, "
        "contrôle la licence, estime I, A et E sur 10, rejette A < 5 et classe par S=(I×A)/E. "
        "Préserve l'identité du projet et évite le feature bloat.\n"
        "4. Délègue l'objectif à qa_mini_orchestrator; utilise les worktrees et merge_worker_branch. "
        "Ajoute ou actualise un jalon avant de coder. Exécute les validations pertinentes et "
        "marque DONE uniquement après intégration et résultats vérifiés.\n"
        "5. Quand tous les jalons sont DONE, au prochain cycle lance un nouvel audit et ajoute "
        "d'autres améliorations justifiées. Ne t'arrête jamais parce que la roadmap est terminée. "
        "Arrête uniquement sur signal d'arrêt ou échéance explicite. S'il n'existe aucune "
        "amélioration utile, n'invente pas de fonctionnalité : documente l'audit, réponds avec "
        "le marqueur exact NO_ACTIONABLE_GAPS, puis attends la prochaine réévaluation."
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Démon Codex à objectifs continus")
    parser.add_argument("--project", required=True, help="Nom du projet dans workspace/")
    parser.add_argument("--run-id", required=True, help="Identifiant de l'exécution persistante")
    parser.add_argument(
        "--max-hours", type=float, default=None,
        help="Durée maximale; omise signifie que le démon tourne jusqu'à son arrêt explicite",
    )
    args = parser.parse_args()
    validate_project_name(args.project)
    if args.max_hours is not None and (not math.isfinite(args.max_hours) or args.max_hours <= 0):
        parser.error("--max-hours doit être un nombre positif et fini")

    signal.signal(signal.SIGTERM, _handle_stop_signal)
    signal.signal(signal.SIGINT, _handle_stop_signal)
    outcome = "FAILED"
    run_id = args.run_id
    try:
        config = load_runtime_config(BASE_DIR)
        duration_hours = args.max_hours if args.max_hours is not None else config.duration_hours
        deadline = (
            datetime.now().astimezone() + timedelta(hours=duration_hours)
            if duration_hours is not None
            else None
        )
        # Publish readiness only after signal handlers are installed. The MCP
        # start call waits for this state before exposing a stoppable PID.
        _set_run_state(run_id, "RUNNING")
        project_dir, _ = setup_project_worktrees(args.project)
        codex, env = _codex_environment()
        limit_text = deadline.isoformat() if deadline else "aucune échéance"
        print(
            f"[{datetime.now().astimezone().isoformat()}] Démon lancé pour {args.project!r}; "
            f"fin : {limit_text}",
            flush=True,
        )

        cycle = 0
        while not STOP_EVENT.is_set():
            if deadline is not None and datetime.now().astimezone() >= deadline:
                outcome = "DURATION_ELAPSED"
                break
            cycle += 1
            prompt = _cycle_prompt(
                args.project,
                project_dir,
                cycle,
                _has_open_objectives(args.project),
                config.benchmark_repositories,
                config.web_search,
            )
            command = build_codex_command(
                codex,
                config,
                [
                    "exec",
                    "--sandbox",
                    "workspace-write",
                    "--ask-for-approval",
                    "never",
                    prompt,
                ],
            )
            remaining = None if deadline is None else (deadline - datetime.now().astimezone()).total_seconds()
            if remaining is not None and remaining <= 0:
                outcome = "DURATION_ELAPSED"
                break

            print(f"[{datetime.now().astimezone().isoformat()}] Lancement du cycle #{cycle}…", flush=True)
            try:
                proc = subprocess.run(
                    command,
                    cwd=str(BASE_DIR),
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    check=False,
                    timeout=None if remaining is None else max(1, int(remaining)),
                )
            except subprocess.TimeoutExpired:
                outcome = "DURATION_ELAPSED"
                print("Échéance atteinte pendant un cycle Codex; arrêt.", flush=True)
                break

            if proc.stdout:
                print(proc.stdout, flush=True)

            if STOP_EVENT.is_set():
                outcome = "STOPPED"
                break
            no_actionable_gaps = "NO_ACTIONABLE_GAPS" in (proc.stdout or "")
            pause = (
                config.idle_pause_seconds
                if no_actionable_gaps
                else config.success_pause_seconds if proc.returncode == 0 else config.failure_pause_seconds
            )
            if proc.returncode:
                print(f"Cycle #{cycle} arrêté avec le code {proc.returncode}; reprise différée.", flush=True)
            else:
                print(f"Cycle #{cycle} terminé.", flush=True)
            if deadline is not None:
                remaining = (deadline - datetime.now().astimezone()).total_seconds()
                if remaining <= 0:
                    outcome = "DURATION_ELAPSED"
                    break
                pause = min(pause, remaining)
            if pause > 0 and STOP_EVENT.wait(pause):
                outcome = "STOPPED"
                break

        if STOP_EVENT.is_set():
            outcome = "STOPPED"
        print(f"[{datetime.now().astimezone().isoformat()}] Démon terminé ({outcome}).", flush=True)
    finally:
        _set_run_state(run_id, outcome, finished=True)
        (STATE_DIR / f"{args.project}.pid").unlink(missing_ok=True)


if __name__ == "__main__":
    main()
