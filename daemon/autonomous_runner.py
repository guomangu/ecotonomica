from __future__ import annotations

import argparse
import math
import os
import queue
import signal
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from tools.git_worktree import (  # noqa: E402
    WORKER_NAMES,
    WORKTREES_BASE_DIR,
    setup_project_worktrees,
    validate_project_name,
)
from tools.runtime_config import build_codex_command, load_runtime_config  # noqa: E402
from tools.swarm_telemetry import (  # noqa: E402
    close_cycle_agents,
    describe_agent_activity,
    parse_jsonl_event,
    git_activity_counts,
    record_jsonl_event,
)

STATE_DIR = BASE_DIR / "state"
DB_PATH = STATE_DIR / "swarm.db"
STOP_EVENT = threading.Event()
STOP_SIGNAL: int | None = None
RUNNER_PROJECT = ""
LOG_LOCK = threading.RLock()
MAX_LOG_BYTES = 5 * 1024 * 1024
LOG_BACKUPS = 3


def _write_log(project_name: str, message: str) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(STATE_DIR, 0o700)
    log_file = STATE_DIR / f"{project_name}.log"
    with LOG_LOCK:
        try:
            if log_file.exists():
                os.chmod(log_file, 0o600)
            if log_file.exists() and log_file.stat().st_size >= MAX_LOG_BYTES:
                oldest = log_file.with_name(f"{log_file.name}.{LOG_BACKUPS}")
                oldest.unlink(missing_ok=True)
                for index in range(LOG_BACKUPS - 1, 0, -1):
                    source = log_file.with_name(f"{log_file.name}.{index}")
                    if source.exists():
                        target = log_file.with_name(f"{log_file.name}.{index + 1}")
                        source.replace(target)
                        os.chmod(target, 0o600)
                backup = log_file.with_name(f"{log_file.name}.1")
                log_file.replace(backup)
                os.chmod(backup, 0o600)
        except OSError:
            pass
        stamp = datetime.now().astimezone().isoformat(timespec="seconds")
        try:
            with log_file.open("a", encoding="utf-8") as handle:
                handle.write(f"[{stamp}] {message.rstrip()}\n")
            os.chmod(log_file, 0o600)
        except OSError as exc:
            sys.stderr.write(f"{stamp} log write failed: {type(exc).__name__}\n")
            sys.stderr.flush()


def _secure_state_files() -> None:
    """Keep framework state readable only by the user running the daemon."""
    STATE_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(STATE_DIR, 0o700)
    for path in STATE_DIR.iterdir():
        try:
            if not path.is_symlink() and path.is_file():
                os.chmod(path, 0o600)
        except OSError:
            # A stale transient file should not prevent the supervised runner
            # from starting; its own state files are secured before use.
            continue


def _begin_cycle_record(project_name: str, run_id: str, cycle: int) -> str:
    started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    try:
        conn.execute(
            "INSERT INTO daemon_cycles "
            "(run_id, project_name, cycle, started_at, status) VALUES (?, ?, ?, ?, 'RUNNING') "
            "ON CONFLICT(run_id, cycle) DO UPDATE SET started_at = excluded.started_at, "
            "finished_at = NULL, status = 'RUNNING', exit_code = NULL, duration_seconds = NULL, "
            "input_tokens = 0, output_tokens = 0, event_count = 0, no_actionable_gaps = 0",
            (run_id, project_name, cycle, started_at),
        )
        conn.commit()
    finally:
        conn.close()
    return started_at


def _finish_cycle_record(
    project_name: str,
    run_id: str,
    cycle: int,
    status: str,
    exit_code: int | None,
    duration_seconds: float,
    no_actionable_gaps: bool,
) -> None:
    finished_at = datetime.now().astimezone().isoformat(timespec="seconds")
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    try:
        conn.execute(
            "UPDATE daemon_cycles SET finished_at = ?, status = ?, exit_code = ?, "
            "duration_seconds = ?, no_actionable_gaps = ? WHERE run_id = ? AND cycle = ?",
            (
                finished_at,
                status,
                exit_code,
                duration_seconds,
                int(no_actionable_gaps),
                run_id,
                cycle,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    close_cycle_agents(str(DB_PATH), run_id, cycle, status if status in {"DONE", "FAILED"} else "INTERRUPTED")
    metrics = sqlite3.connect(str(DB_PATH), timeout=30)
    try:
        row = metrics.execute(
            "SELECT event_count, input_tokens, output_tokens FROM daemon_cycles "
            "WHERE run_id = ? AND cycle = ?",
            (run_id, cycle),
        ).fetchone()
    finally:
        metrics.close()
    event_count, input_tokens, output_tokens = row if row else (0, 0, 0)
    repositories = [("main", BASE_DIR / "workspace" / project_name)]
    repositories.extend(
        (worker, WORKTREES_BASE_DIR / project_name / worker) for worker in WORKER_NAMES
    )
    git_stats = []
    for name, repo_dir in repositories:
        counts = git_activity_counts(repo_dir)
        if counts is not None:
            files, directories, changed = counts
            git_stats.append(f"{name}={files}f/{directories}d/{changed}ch")
    git_summary = ", ".join(git_stats) if git_stats else "git=n/a"
    _write_log(
        project_name,
        f"Cycle #{cycle} statistiques: {event_count} événements CLI, tokens entrée/sortie "
        f"{input_tokens}/{output_tokens}; fichiers/dossiers/modifiés {git_summary}.",
    )


def _last_cycle_number(run_id: str) -> int:
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    try:
        row = conn.execute("SELECT COALESCE(last_cycle, 0) FROM daemon_runs WHERE run_id = ?", (run_id,)).fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


def _stream_codex_cycle(
    command: list[str],
    *,
    project_name: str,
    run_id: str,
    cycle: int,
    env: dict[str, str],
    timeout: float | None,
) -> tuple[int, bool, bool, float]:
    started_monotonic = time.monotonic()
    _begin_cycle_record(project_name, run_id, cycle)
    proc = subprocess.Popen(
        command,
        cwd=str(BASE_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    if proc.stdout is None:
        raise RuntimeError("Codex CLI n’a pas ouvert son flux de sortie.")
    output_queue: queue.Queue[str | None] = queue.Queue(maxsize=128)
    reader_stop = threading.Event()

    def _enqueue(line: str | None) -> bool:
        while not reader_stop.is_set():
            try:
                output_queue.put(line, timeout=0.25)
                return True
            except queue.Full:
                continue
        return False

    def _read_output() -> None:
        try:
            for output_line in proc.stdout:
                if not _enqueue(output_line):
                    return
        finally:
            _enqueue(None)

    reader = threading.Thread(target=_read_output, name=f"codex-output-{cycle}", daemon=True)
    reader.start()
    no_actionable_gaps = False
    non_json_reported = False
    timed_out = False
    eof = False
    try:
        while not eof:
            if timeout is not None and time.monotonic() - started_monotonic >= timeout and proc.poll() is None:
                timed_out = True
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
            try:
                output_line = output_queue.get(timeout=0.25)
            except queue.Empty:
                if proc.poll() is not None and not reader.is_alive():
                    break
                continue
            if output_line is None:
                eof = True
                continue
            if "NO_ACTIONABLE_GAPS" in output_line:
                no_actionable_gaps = True
            event = parse_jsonl_event(output_line)
            if event:
                record_jsonl_event(
                    str(DB_PATH),
                    project_name=project_name,
                    run_id=run_id,
                    cycle=cycle,
                    event=event,
                )
                agent = describe_agent_activity(event)
                if agent:
                    _write_log(
                        project_name,
                        f"Agent {agent['agent_name']} — {agent['status']} (cycle {cycle}).",
                    )
            elif not non_json_reported and output_line.strip():
                _write_log(project_name, "Codex CLI a émis une ligne hors JSONL; contenu ignoré.")
                non_json_reported = True
        if timeout is None:
            exit_code = proc.wait()
        else:
            remaining = max(0.0, timeout - (time.monotonic() - started_monotonic))
            try:
                exit_code = proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                timed_out = True
                proc.terminate()
                try:
                    exit_code = proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    exit_code = proc.wait(timeout=5)
    except Exception:
        reader_stop.set()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        reader.join(timeout=1)
        raise
    finally:
        proc.stdout.close()

    duration_seconds = max(0.0, time.monotonic() - started_monotonic)
    status = "INTERRUPTED" if timed_out or STOP_EVENT.is_set() else "DONE" if exit_code == 0 else "FAILED"
    _finish_cycle_record(
        project_name,
        run_id,
        cycle,
        status,
        exit_code,
        duration_seconds,
        no_actionable_gaps,
    )
    return exit_code, no_actionable_gaps, timed_out, duration_seconds


def _handle_stop_signal(signum: int, _frame: object) -> None:
    global STOP_SIGNAL
    STOP_SIGNAL = signum
    STOP_EVENT.set()
    message = f"Signal d'arrêt reçu ({signum})."
    if RUNNER_PROJECT:
        _write_log(RUNNER_PROJECT, message)
    else:
        print(f"[{datetime.now().astimezone().isoformat()}] {message}", flush=True)


def _objective_snapshot(project_name: str) -> tuple[list[tuple[str, str, str]], list[tuple[str, str]]]:
    actionable: list[tuple[str, str, str]] = []
    blocked: list[tuple[str, str]] = []
    if DB_PATH.exists():
        conn = sqlite3.connect(str(DB_PATH), timeout=30)
        try:
            rows = conn.execute(
                "SELECT milestone_title, status, COALESCE(summary, '') FROM milestones "
                "WHERE project_name = ? ORDER BY id ASC",
                (project_name,),
            ).fetchall()
            if rows:
                for title, status, summary in rows:
                    if status in {"PENDING", "IN_PROGRESS", "FAILED"}:
                        actionable.append((title, status, summary))
                    elif status == "BLOCKED":
                        blocked.append((title, summary))
                return actionable, blocked
        except sqlite3.OperationalError:
            pass
        finally:
            conn.close()
    roadmap = BASE_DIR / "workspace" / project_name / "ROADMAP.md"
    if not roadmap.is_file():
        return actionable, blocked
    for line in roadmap.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.lstrip()
        if not stripped.startswith("- [") or len(stripped) < 5:
            continue
        title = stripped[5:].split(" (`", 1)[0].strip(" *") or "jalon sans titre"
        if "`BLOCKED`" in stripped or stripped.startswith("- [-]"):
            blocked.append((title, stripped))
        elif "`DONE`" in stripped or stripped.startswith("- [x]"):
            continue
        elif (
            stripped.startswith("- [ ]")
            or "`IN_PROGRESS`" in stripped
            or "`FAILED`" in stripped
            or stripped.startswith("- [~]")
        ):
            status = "IN_PROGRESS" if "`IN_PROGRESS`" in stripped else "PENDING"
            actionable.append((title, status, stripped))
    return actionable, blocked


def _set_run_state(
    run_id: str,
    status: str,
    *,
    finished: bool = False,
    exit_reason: str | None = None,
    exit_code: int | None = None,
    stop_signal: int | None = None,
    cycle: int | None = None,
) -> None:
    if not DB_PATH.exists():
        return
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    try:
        finished_at = datetime.now().astimezone().isoformat(timespec="seconds") if finished else None
        if finished:
            conn.execute(
                "UPDATE daemon_runs SET status = ?, finished_at = ?, exit_reason = ?, "
                "exit_code = ?, stop_signal = ?, last_cycle = COALESCE(?, last_cycle) "
                "WHERE run_id = ?",
                (status, finished_at, exit_reason, exit_code, stop_signal, cycle, run_id),
            )
        elif cycle is not None:
            conn.execute(
                "UPDATE daemon_runs SET status = ?, last_cycle = ? WHERE run_id = ?",
                (status, cycle, run_id),
            )
        elif status == "RUNNING":
            now = datetime.now().astimezone().isoformat(timespec="seconds")
            conn.execute(
                "UPDATE daemon_runs SET status = ?, pid = ?, finished_at = NULL, "
                "exit_reason = NULL, exit_code = NULL, stop_signal = NULL, "
                "restart_count = COALESCE(restart_count, 0) + 1 WHERE run_id = ?",
                (status, os.getpid(), run_id),
            )
            conn.execute(
                "UPDATE agent_activity SET status = 'INTERRUPTED', updated_at = ?, finished_at = ? "
                "WHERE run_id = ? AND status = 'RUNNING'",
                (now, now, run_id),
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
    actionable: list[tuple[str, str, str]],
    blocked: list[tuple[str, str]],
    benchmark_repositories: tuple[str, ...],
    web_search: bool,
) -> str:
    if actionable:
        objective_list = "; ".join(f"{title} [{status}]" for title, status, _ in actionable)
        objective_step = (
            "Objectifs actionnables enregistrés : " + objective_list + ". Lis ROADMAP.md et choisis "
            "un jalon PENDING, IN_PROGRESS ou FAILED qui n’attend pas une personne. Priorise un travail "
            "autonome; ne sélectionne aucun BLOCKED."
        )
    else:
        objective_step = (
            "Aucun objectif actionnable n’est enregistré. N’attends aucune réponse dans ce cycle : "
            "effectue un audit interne, consulte CULTURE.md à la racine du portable, puis crée un petit "
            "backlog priorisé de 3 à 5 améliorations réelles via update_roadmap_checkpoint. Choisis "
            "ensuite une facette utile et indépendante."
        )
    if blocked:
        blocked_list = "; ".join(f"{title} (reprise : {reason})" for title, reason in blocked)
        blocked_step = (
            "Jalons explicitement BLOCKED et à sauter tant que leur condition n’est pas résolue : "
            + blocked_list
            + ". Ne pose pas de question et ne les remets pas automatiquement en IN_PROGRESS."
        )
    else:
        blocked_step = "Aucun jalon BLOCKED n’est enregistré."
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
        "Ce processus est le démon systemd détaché déjà autorisé pour continuer indépendamment de ChatGPT. "
        "Les consignes destinées à l'orchestrateur visible ne s'appliquent pas à ce cycle. Ne déduis pas "
        "une demande d'arrêt du fait que ChatGPT est ouvert; n'appelle pas `stop_autonomous_daemon` et ne "
        "lance pas un second orchestrateur visible. Continue ce cycle et laisse systemd superviser les suivants.\n"
        f"0. Avant toute opération, lis AGENTS.md et CULTURE.md à la racine du portable, les instructions "
        f"applicables au projet, puis {project_dir}/Mémoire.md si présent. Cette mémoire locale résume "
        "les demandes et les preuves datées. Vérifie ses faits et donne priorité aux demandes actuelles. "
        "Consigne les nouvelles décisions utiles sans secret dans cette mémoire du checkout principal.\n"
        f"1. Lis le README, CAHIER_DES_CHARGES.md, ROADMAP.md, l'état Git et le code du projet. {objective_step} {blocked_step}\n"
        f"2. {benchmark_hint} Utilise aussi workspace/{project_name}/BENCHMARKS.md s'il existe.\n"
        "3. Recherche les bonnes pratiques pertinentes pour la technologie et les versions utilisées. "
        "Vérifie les sources primaires récentes et note la date, la preuve et les limites. "
        "Pour toute idée concurrente, adapte le concept au projet, n'importe pas de code, "
        "contrôle la licence, estime I, A et E sur 10, rejette A < 5 et classe par S=(I×A)/E. "
        "Préserve l'identité du projet et évite le feature bloat.\n"
        "4. Si une étape exige une réponse humaine, enregistre immédiatement le jalon BLOCKED avec "
        "la raison et la condition précise de reprise dans son résumé; poursuis une autre facette "
        "sans questionner ni attendre la personne. Lorsqu’une réponse arrive dans un fil visible, "
        "ce fil devra remettre explicitement ce jalon en PENDING ou IN_PROGRESS. "
        "Délègue chaque jalon actionnable à qa_mini_orchestrator; utilise les worktrees et merge_worker_branch. "
        "Ajoute ou actualise un jalon avant de coder. Exécute les validations pertinentes et "
        "marque DONE uniquement après intégration au projet existant, vérification des parcours concernés, "
        "tests et build pertinents et documentation des résultats et limites.\n"
        "5. Quand il n’existe aucun jalon actionnable (tous DONE ou les seuls restants BLOCKED), "
        "au prochain cycle lance un nouvel audit et ajoute "
        "d'autres améliorations justifiées. Ne t'arrête jamais parce que la roadmap est terminée. "
        "Arrête uniquement sur signal d'arrêt ou échéance explicite. S'il n'existe aucune "
        "amélioration utile, n'invente pas de fonctionnalité : documente l'audit, réponds avec "
        "le marqueur exact NO_ACTIONABLE_GAPS, puis attends la prochaine réévaluation."
    )


def main() -> None:
    global RUNNER_PROJECT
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

    RUNNER_PROJECT = args.project
    signal.signal(signal.SIGTERM, _handle_stop_signal)
    signal.signal(signal.SIGINT, _handle_stop_signal)
    outcome = "FAILED"
    run_id = args.run_id
    cycle = 0
    pid_file = STATE_DIR / f"{args.project}.pid"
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
        _secure_state_files()
        _set_run_state(run_id, "RUNNING")
        cycle = _last_cycle_number(run_id)
        temporary_pid = pid_file.with_suffix(".pid.tmp")
        temporary_pid.write_text(str(os.getpid()), encoding="utf-8")
        os.chmod(temporary_pid, 0o600)
        temporary_pid.replace(pid_file)
        project_dir, _ = setup_project_worktrees(args.project)
        codex, env = _codex_environment()
        limit_text = deadline.isoformat() if deadline else "aucune échéance"
        _write_log(args.project, f"Démon lancé; échéance : {limit_text}.")

        while not STOP_EVENT.is_set():
            if deadline is not None and datetime.now().astimezone() >= deadline:
                outcome = "DURATION_ELAPSED"
                break
            cycle += 1
            _set_run_state(run_id, "RUNNING", cycle=cycle)
            prompt = _cycle_prompt(
                args.project,
                project_dir,
                cycle,
                *_objective_snapshot(args.project),
                config.benchmark_repositories,
                config.web_search,
            )
            command = build_codex_command(
                codex,
                config,
                [
                    "exec",
                    "--json",
                    "--sandbox",
                    "workspace-write",
                    "--trust",
                    prompt,
                ],
            )
            remaining = None if deadline is None else (deadline - datetime.now().astimezone()).total_seconds()
            if remaining is not None and remaining <= 0:
                outcome = "DURATION_ELAPSED"
                break

            _write_log(args.project, f"Lancement du cycle #{cycle}.")
            try:
                exit_code, no_actionable_gaps, timed_out, duration_seconds = _stream_codex_cycle(
                    command,
                    project_name=args.project,
                    run_id=run_id,
                    cycle=cycle,
                    env=env,
                    timeout=None if remaining is None else max(0.0, remaining),
                )
            except Exception:
                _write_log(args.project, f"Cycle #{cycle} interrompu par une exception; relance supervisée différée.")
                raise
            if timed_out:
                outcome = "DURATION_ELAPSED"
                _write_log(args.project, "Échéance atteinte pendant un cycle Codex; arrêt.")
                break
            if STOP_EVENT.is_set():
                outcome = "STOPPED"
                break
            pause = (
                config.idle_pause_seconds
                if no_actionable_gaps
                else config.success_pause_seconds if exit_code == 0 else config.failure_pause_seconds
            )
            if exit_code:
                _write_log(
                    args.project,
                    f"Cycle #{cycle} terminé avec le code {exit_code} après {duration_seconds:.1f} s; reprise différée.",
                )
            else:
                _write_log(
                    args.project,
                    f"Cycle #{cycle} terminé après {duration_seconds:.1f} s.",
                )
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
        _write_log(args.project, f"Démon terminé ({outcome}).")
    finally:
        if STOP_EVENT.is_set():
            outcome = "STOPPED"
            exit_reason = f"signal reçu: {signal.Signals(STOP_SIGNAL).name}" if STOP_SIGNAL else "arrêt demandé"
            stop_signal = STOP_SIGNAL
        elif outcome == "DURATION_ELAPSED":
            exit_reason = "échéance configurée atteinte"
            stop_signal = None
        else:
            current_error = sys.exc_info()[1]
            exit_reason = (
                f"exception non gérée: {type(current_error).__name__}"
                if current_error is not None
                else "fin du runner sans état attendu"
            )
            stop_signal = None
        exit_code = 0 if outcome in {"STOPPED", "DURATION_ELAPSED"} else 1
        if RUNNER_PROJECT:
            _write_log(args.project, f"État final {outcome}: {exit_reason}; code={exit_code}.")
        _set_run_state(
            run_id,
            outcome,
            finished=True,
            exit_reason=exit_reason,
            exit_code=exit_code,
            stop_signal=stop_signal,
            cycle=cycle,
        )
        try:
            if pid_file.read_text(encoding="utf-8").strip() == str(os.getpid()):
                pid_file.unlink(missing_ok=True)
        except (FileNotFoundError, OSError):
            pass


if __name__ == "__main__":
    main()
