from __future__ import annotations

import argparse
import math
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from tools.git_worktree import setup_project_worktrees, validate_project_name  # noqa: E402

STATE_DIR = BASE_DIR / "state"
DB_PATH = STATE_DIR / "swarm.db"


def is_project_completed(project_name: str) -> bool:
    if not DB_PATH.exists():
        return False
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    try:
        rows = conn.execute(
            "SELECT status FROM milestones WHERE project_name = ?", (project_name,)
        ).fetchall()
        return bool(rows) and all(row[0] == "DONE" for row in rows)
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()


def _codex_environment() -> tuple[str, dict[str, str]]:
    codex = shutil.which("codex")
    if not codex:
        raise RuntimeError("Codex CLI est introuvable dans PATH.")
    login = subprocess.run([codex, "login", "status"], capture_output=True, text=True, check=False)
    if login.returncode or "Logged in" not in login.stdout + login.stderr:
        raise RuntimeError("Codex CLI n'est plus connecté. Lance 'codex login'.")
    env = os.environ.copy()
    env.pop("OPENAI_API_KEY", None)
    env.pop("CODEX_API_KEY", None)
    return codex, env


def main() -> None:
    parser = argparse.ArgumentParser(description="Démon autonome Codex basé sur la session ChatGPT")
    parser.add_argument("--project", required=True, help="Nom du projet dans workspace/")
    parser.add_argument("--max-hours", type=float, default=48.0, help="Durée maximale en heures")
    args = parser.parse_args()
    validate_project_name(args.project)
    if not math.isfinite(args.max_hours) or args.max_hours <= 0:
        parser.error("--max-hours doit être un nombre positif et fini")

    project_dir, _ = setup_project_worktrees(args.project)
    codex, env = _codex_environment()
    deadline = datetime.now().astimezone() + timedelta(hours=args.max_hours)
    cycle = 0
    print(
        f"[{datetime.now().astimezone().isoformat()}] Démon lancé pour {args.project!r}; "
        f"fin au plus tard à {deadline.isoformat()}",
        flush=True,
    )

    while datetime.now().astimezone() < deadline:
        cycle += 1
        if is_project_completed(args.project):
            print(f"Tous les jalons de {args.project!r} sont DONE; arrêt propre.", flush=True)
            break

        prompt = (
            f"Cycle autonome #{cycle} pour le projet `{args.project}` situé dans `{project_dir}`.\n"
            f"1. Lis ROADMAP.md et CAHIER_DES_CHARGES.md dans `{project_dir}`. Si la roadmap "
            "n'existe pas, crée les jalons à partir du cahier des charges avec "
            "update_roadmap_checkpoint.\n"
            "2. Choisis le prochain jalon non terminé.\n"
            "3. Délègue-le à qa_mini_orchestrator; utilise les quatre worktrees dédiés et "
            "l'outil merge_worker_branch pour intégrer le travail.\n"
            "4. Exécute les vérifications pertinentes dans le dépôt principal et enregistre "
            "le résultat du jalon. Ne le marque DONE que si les critères sont satisfaits."
        )

        remaining = (deadline - datetime.now().astimezone()).total_seconds()
        if remaining <= 0:
            break
        print(f"[{datetime.now().astimezone().isoformat()}] Lancement du cycle #{cycle}…", flush=True)
        try:
            proc = subprocess.run(
                [
                    codex,
                    "exec",
                    "--sandbox",
                    "workspace-write",
                    "--ask-for-approval",
                    "never",
                    prompt,
                ],
                cwd=str(BASE_DIR),
                env=env,
                text=True,
                check=False,
                timeout=max(1, int(remaining)),
            )
        except subprocess.TimeoutExpired:
            print("Durée maximale atteinte pendant un cycle Codex; arrêt.", flush=True)
            break

        pause = 5 if proc.returncode == 0 else 30
        if proc.returncode:
            print(f"Cycle #{cycle} arrêté avec le code {proc.returncode}; reprise différée.", flush=True)
        else:
            print(f"Cycle #{cycle} terminé.", flush=True)
        remaining = (deadline - datetime.now().astimezone()).total_seconds()
        if remaining > 0:
            time.sleep(min(pause, remaining))

    print(f"[{datetime.now().astimezone().isoformat()}] Démon terminé.", flush=True)


if __name__ == "__main__":
    main()
