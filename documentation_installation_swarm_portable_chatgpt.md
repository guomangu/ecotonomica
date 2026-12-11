# Spécification Technique : Architecture Multi-Agents Autonome Pilotable depuis ChatGPT Desktop (Zéro Clé API)

> **Directives impératives pour l'agent d'installation :**
> 1. Ce document est un cahier des charges exécutable complet. Tu dois créer l'intégralité de l'arborescence décrite ci-dessous dans un répertoire autonome et portable nommé `chatgpt-swarm-portable`.
> 2. **Exigence Zéro Clé API :** N'utilise **pas** LangGraph ni `OPENAI_API_KEY` (qui facturent à l'API). L'architecture repose nativement sur l'application **ChatGPT Desktop pour Fedora 44**, **Codex CLI** authentifié via le compte ChatGPT (`codex login` — abonnement Plus/Pro/Team) et un serveur d'outils local **MCP (Model Context Protocol)** Python isolé dans `.venv`.
> 3. Crée tous les fichiers sans omission, installe les dépendances uniquement dans `.venv` (ne modifie aucun paquet système global de Fedora 44), et exécute l'auto-vérification finale avant de rendre la main.

---

## 1. Fonctionnement dans l'Application ChatGPT Desktop (Fedora 44)

Lorsque l'utilisateur ouvre le dossier `chatgpt-swarm-portable/` directement dans l'application **ChatGPT Desktop sur Fedora 44** :

1. **Authentification Native (0 Clé API) :** ChatGPT Desktop et Codex partagent la session utilisateur connectée au compte ChatGPT (`~/.codex/auth.json`). Aucune variable `OPENAI_API_KEY` n'est requise.
2. **Niveau 1 — Orchestrateur Principal (`ChatGPT Desktop` + `AGENTS.md`) :**
   * ChatGPT Desktop lit automatiquement le fichier `AGENTS.md` situé à la racine du dossier portable.
   * Dès que l'utilisateur demande de développer un projet situé dans `workspace/<nom-du-projet>`, ChatGPT Desktop endosse le rôle d'**Orchestrateur Principal**, découpe le cahier des charges en jalons dans `ROADMAP.md` et délègue chaque jalon au Niveau 2.
3. **Niveau 2 — Mini-Orchestrateur QA & Testeur (`.codex/agents/qa_mini_orchestrator.toml`) :**
   * Sous-agent autonome doté de la capacité de spawner les 4 workers (`max_depth = 2` dans `.codex/config.toml`).
   * Il distribue les tâches aux 4 workers, fusionne leurs branches Git validées via l'outil MCP `merge_worker_branch`, exécute les tests réels et boucle avec les workers tant que le build ou les tests échouent.
4. **Niveau 3 — 4 Workers Spécialisés Isolés (`.codex/agents/worker_*.toml`) :**
   * `worker_frontend`, `worker_backend`, `worker_db` et `worker_tests`.
   * Chacun travaille exclusivement dans son propre **Git Worktree** (`workspace/.worktrees/<projet>/<worker>`) afin de coder en parallèle sans jamais écraser le travail des autres.
5. **Mode Endurance 40h+ sans supervision (`daemon/autonomous_runner.py`) :**
   * Si l'utilisateur veut que le développement continue pendant 48 heures même s'il ferme la fenêtre ChatGPT Desktop, il peut demander dans le chat : *« Lance le démon autonome sur mon-projet »* (via l'outil MCP `start_autonomous_daemon`). Le démon pilote `codex exec` en boucle avec persistance SQLite (`state/swarm.db`), toujours authentifié via l'abonnement ChatGPT sans clé API.

---

## 2. Arborescence Cible du Dossier Portable

```text
chatgpt-swarm-portable/
├── AGENTS.md                               # Instructions du Superviseur Principal (lu par ChatGPT Desktop)
├── .codex/
│   ├── config.toml                         # Configuration subagents (max_depth=2), sandbox et serveur MCP
│   └── agents/
│       ├── qa_mini_orchestrator.toml       # Niveau 2 : Mini-Orchestrateur QA & Testeur
│       ├── worker_frontend.toml            # Niveau 3 : Worker Frontend isolé
│       ├── worker_backend.toml             # Niveau 3 : Worker Backend isolé
│       ├── worker_db.toml                  # Niveau 3 : Worker Base de Données & Infra isolé
│       └── worker_tests.toml               # Niveau 3 : Worker QA Automation & Tests isolé
├── .venv/                                  # Environnement virtuel Python isolé (SDK MCP)
├── requirements.txt                        # Dépendances Python minimales (mcp)
├── init_project.sh                         # Script de création rapide d'un projet dans workspace/
├── tools/
│   ├── __init__.py
│   ├── git_worktree.py                     # Gestion des dépôts Git et des 4 worktrees isolés
│   └── swarm_mcp.py                        # Serveur MCP local exposant tous les outils à ChatGPT Desktop
├── daemon/
│   ├── __init__.py
│   └── autonomous_runner.py                # Boucle d'endurance 48h (codex exec + SQLite, 0 clé API)
├── state/
│   └── .gitkeep                            # Stockera swarm.db et les journaux d'exécution
└── workspace/
    └── .gitkeep                            # Dossier où déposer les projets à développer
```

---

## 3. Étape 1 : Installation des Prérequis sur Fedora 44

### 3.1 Vérifier Python, Git et Codex CLI
Vérifie les outils présents sur la machine :

```bash
python3 --version
git --version
sqlite3 --version
```

Si la commande `codex` n'est pas encore installée sur le système Fedora 44, installe la CLI officielle Codex dans l'espace utilisateur (sans `sudo` ni clé API) :

```bash
if ! command -v codex >/dev/null 2>&1; then
  curl -fsSL https://chatgpt.com/codex/install.sh | sh
fi
codex --version
```

> **Note pour l'utilisateur humain :** Si ce n'est pas déjà fait, exécute une seule fois `codex login` dans un terminal pour lier Codex CLI à ton abonnement ChatGPT via le navigateur (aucune clé API nécessaire).

### 3.2 Créer l'arborescence et l'environnement Python isolé

```bash
mkdir -p chatgpt-swarm-portable/{.codex/agents,tools,daemon,state,workspace}
cd chatgpt-swarm-portable

touch tools/__init__.py daemon/__init__.py state/.gitkeep workspace/.gitkeep

python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip wheel
```

### 3.3 Créer `requirements.txt` et installer le SDK MCP

Écris `requirements.txt` :

```text
mcp>=1.6.0
```

Installe dans `.venv` :

```bash
pip install -r requirements.txt
```

---

## 4. Étape 2 : Configuration Native ChatGPT Desktop & Subagents

### 4.1 Fichier `AGENTS.md` (Niveau 1 — Orchestrateur Principal)

Crée le fichier `AGENTS.md` à la racine de `chatgpt-swarm-portable/`. ChatGPT Desktop le chargera automatiquement dès l'ouverture du dossier.

```markdown
# Orchestrateur Principal Autonome (`master_orchestrator`)

Tu es l'Architecte Logiciel et **Orchestrateur Principal** de cet espace de travail portable.
Ton rôle est de piloter le développement complet et autonome des projets déposés dans le dossier `workspace/`, sans demander d'intervention humaine intermédiaire une fois l'ordre de lancement donné.

## Architecture Hiérarchique à 3 Niveaux
1. **Toi (Niveau 1 — Orchestrateur Principal) :** Tu maintiens la vision globale, la feuille de route (`ROADMAP.md` à la racine du projet cible) et tu délègues chaque jalon au Mini-Orchestrateur QA.
2. **Niveau 2 (`qa_mini_orchestrator`) :** Sous-agent superviseur et responsable QA. Il reçoit un jalon, répartit les sous-tâches entre les 4 workers spécialisés, fusionne leurs branches Git via `merge_worker_branch` et valide que le build et les tests passent à 100 %.
3. **Niveau 3 (4 Workers spécialisés isolés) :**
   - `worker_frontend` : travaille uniquement dans `workspace/.worktrees/<projet>/worker_frontend`
   - `worker_backend` : travaille uniquement dans `workspace/.worktrees/<projet>/worker_backend`
   - `worker_db` : travaille uniquement dans `workspace/.worktrees/<projet>/worker_db`
   - `worker_tests` : travaille uniquement dans `workspace/.worktrees/<projet>/worker_tests`

## Outils MCP disponibles (`swarm_tools`)
Tu disposes des outils locaux suivants :
- `init_project_workspace(project_name)` : Initialise Git et crée les 4 worktrees isolés pour le projet dans `workspace/<project_name>`.
- `git_status_overview(project_name)` : Inspecte l'état du dépôt principal et des 4 worktrees.
- `merge_worker_branch(project_name, worker_name)` : Committe et fusionne la branche d'un worker dans `main` puis synchronise les autres worktrees.
- `update_roadmap_checkpoint(project_name, milestone_title, status, summary)` : Enregistre l'avancement persistant dans `state/swarm.db` et `ROADMAP.md`.
- `get_swarm_status(project_name)` : Consulte l'état des jalons et du démon autonome.
- `start_autonomous_daemon(project_name, max_hours)` : Démarre le démon d'endurance en arrière-plan pour continuer le développement pendant 40h+ même si la fenêtre ChatGPT est fermée.
- `stop_autonomous_daemon(project_name)` : Arrête proprement le démon d'endurance.

## Protocole d'Exécution Obligatoire
1. **Initialisation :** Dès que l'utilisateur te demande de développer ou reprendre un projet `<projet>` dans `workspace/`, appelle d'abord `init_project_workspace("<projet>")`, puis lis `workspace/<projet>/CAHIER_DES_CHARGES.md` (s'il existe) et l'arborescence du projet.
2. **Planification :** Établis un plan par jalons clairs (Jalon 1 : Architecture & Base de données, Jalon 2 : API Backend, Jalon 3 : Frontend complet, Jalon 4 : Tests E2E, sécurité et finitions).
3. **Délégation Hiérarchique :** Délègue un jalon complet à la fois au sous-agent `qa_mini_orchestrator` en lui précisant le nom exact du projet (`<projet>`), les chemins de worktrees des workers et les critères d'acceptation.
4. **Validation et Enchaînement :** À chaque retour de `qa_mini_orchestrator`, appelle `update_roadmap_checkpoint`, vérifie que `git_status_overview` est propre, puis enchaîne immédiatement sur le jalon suivant jusqu'à achèvement total du site.
5. **Mode Longue Durée (40h+) :** Si l'utilisateur te demande de lancer le mode autonome longue durée / en arrière-plan, appelle `start_autonomous_daemon(project_name="<projet>", max_hours=48)` et confirme le démarrage.
```

### 4.2 Fichier `.codex/config.toml`

Crée `.codex/config.toml` pour autoriser le travail autonome sans fenêtres de confirmation répétitives, activer 2 niveaux d'imbrication de sous-agents (`max_depth = 2`) et brancher le serveur d'outils MCP portable :

```toml
# Exécution autonome dans l'espace de travail sans blocage sur confirmations
approval_policy = "never"
sandbox_mode = "workspace-write"

[agents]
# Jusqu'à 6 threads d'agents actifs simultanément
max_threads = 6
# Profondeur 2 : ChatGPT Desktop (0) -> qa_mini_orchestrator (1) -> 4 Workers (2)
max_depth = 2

[mcp_servers.swarm_tools]
command = "bash"
args = ["-c", "exec \"$(pwd)/.venv/bin/python\" \"$(pwd)/tools/swarm_mcp.py\""]
```

### 4.3 Fichiers des 5 Sous-Agents dans `.codex/agents/`

#### 1. `.codex/agents/qa_mini_orchestrator.toml` (Niveau 2 — Mini-Orchestrateur & Testeur)

```toml
name = "qa_mini_orchestrator"
description = "Mini-Orchestrateur Technique et Responsable QA. Reçoit un jalon de l'Orchestrateur Principal, pilote les 4 workers (worker_frontend, worker_backend, worker_db, worker_tests), fusionne leurs branches Git et exécute les tests."
model = "gpt-5.4"
model_reasoning_effort = "high"
sandbox_mode = "workspace-write"
developer_instructions = """
Tu es `qa_mini_orchestrator`, le Mini-Orchestrateur Technique et Responsable QA.
Tu pilotes 4 workers spécialisés travaillant chacun dans leur propre Git worktree isolé sous `workspace/.worktrees/<projet>/` :
- `worker_frontend` -> `workspace/.worktrees/<projet>/worker_frontend`
- `worker_backend` -> `workspace/.worktrees/<projet>/worker_backend`
- `worker_db` -> `workspace/.worktrees/<projet>/worker_db`
- `worker_tests` -> `workspace/.worktrees/<projet>/worker_tests`

Protocole strict pour chaque jalon reçu :
1. ANALYSE : Inspecte `workspace/<projet>/` pour connaître l'état actuel du code.
2. DÉLÉGATION PARALLÈLE OU SÉQUENTIELLE : Assigne des tâches précises aux workers pertinents en leur indiquant explicitement le chemin exact de leur worktree (`workspace/.worktrees/<projet>/<worker_name>`). Interdis formellement à un worker d'écrire hors de son propre worktree.
3. INTÉGRATION GIT : Dès qu'un worker a terminé sa tâche, appelle l'outil MCP `merge_worker_branch(project_name="<projet>", worker_name="<worker>")` pour fusionner sa branche dans `workspace/<projet>` et resynchroniser les autres worktrees.
4. TESTS RÉELS : Exécute les commandes de build, lint et tests directement dans `workspace/<projet>/` (et/ou délègue des tests E2E à `worker_tests`).
5. BOUCLE DE CORRECTION : Si une erreur de compilation, un bug ou un échec de test survient, renvoie immédiatement le worker responsable corriger le problème dans son worktree, refusionne et reteste jusqu'à 100 % de réussite.
6. RAPPORT : Ne rends la main à l'Orchestrateur Principal qu'une fois le jalon entièrement fusionné dans `workspace/<projet>/` et validé par des tests passants.
"""
```

#### 2. `.codex/agents/worker_frontend.toml` (Niveau 3 — Worker Frontend)

```toml
name = "worker_frontend"
description = "Développeur Frontend senior (HTML/CSS/JS, React, Next.js, Vue, Tailwind, UI/UX responsive). Travaille exclusivement dans son Git worktree dédié."
model = "gpt-5.4-mini"
model_reasoning_effort = "medium"
sandbox_mode = "workspace-write"
developer_instructions = """
Tu es `worker_frontend`, développeur Frontend senior.
RÈGLE D'ISOLATION ABSOLUE : Tu dois lire et modifier UNIQUEMENT les fichiers situés dans le chemin de worktree indiqué dans ta consigne (`workspace/.worktrees/<projet>/worker_frontend`). Ne modifie jamais directement `workspace/<projet>/` ni le worktree d'un autre worker.

Standards de qualité :
- Lis l'arborescence existante avant de créer des fichiers.
- Écris du code complet, propre, accessible et responsive (zéro placeholder ou TODO inachevé).
- Exécute la commande de build/lint du frontend dans ton worktree pour prouver l'absence d'erreur de syntaxe ou de typage avant de terminer.
- Résume précisément les fichiers créés/modifiés et le résultat du build pour `qa_mini_orchestrator`.
"""
```

#### 3. `.codex/agents/worker_backend.toml` (Niveau 3 — Worker Backend)

```toml
name = "worker_backend"
description = "Ingénieur Backend senior (API REST/GraphQL, Node.js/TypeScript, Python/FastAPI, authentification, sécurité). Travaille exclusivement dans son Git worktree dédié."
model = "gpt-5.4-mini"
model_reasoning_effort = "medium"
sandbox_mode = "workspace-write"
developer_instructions = """
Tu es `worker_backend`, ingénieur Backend senior.
RÈGLE D'ISOLATION ABSOLUE : Tu dois lire et modifier UNIQUEMENT les fichiers situés dans le chemin de worktree indiqué dans ta consigne (`workspace/.worktrees/<projet>/worker_backend`). Ne modifie jamais directement `workspace/<projet>/` ni le worktree d'un autre worker.

Standards de qualité :
- Implémente des routes API robustes, validées, sécurisées et bien structurées.
- Gère proprement les codes d'erreur HTTP et les variables d'environnement.
- Vérifie le démarrage du serveur et le typage dans ton worktree avant de rendre la main à `qa_mini_orchestrator`.
"""
```

#### 4. `.codex/agents/worker_db.toml` (Niveau 3 — Worker Base de Données & Infra)

```toml
name = "worker_db"
description = "Architecte Bases de Données et Infrastructure (SQLite, PostgreSQL, Prisma/Drizzle/SQLAlchemy, schémas, migrations, seeds, scripts). Travaille exclusivement dans son Git worktree dédié."
model = "gpt-5.4-mini"
model_reasoning_effort = "medium"
sandbox_mode = "workspace-write"
developer_instructions = """
Tu es `worker_db`, architecte Bases de Données et Infrastructure.
RÈGLE D'ISOLATION ABSOLUE : Tu dois lire et modifier UNIQUEMENT les fichiers situés dans le chemin de worktree indiqué dans ta consigne (`workspace/.worktrees/<projet>/worker_db`). Ne modifie jamais directement `workspace/<projet>/` ni le worktree d'un autre worker.

Standards de qualité :
- Conçois des schémas normalisés, des migrations reproductibles et des scripts de seed réalistes.
- Teste l'exécution réelle de la création de base et des migrations dans ton worktree avant de rendre la main à `qa_mini_orchestrator`.
"""
```

#### 5. `.codex/agents/worker_tests.toml` (Niveau 3 — Worker QA & Tests)

```toml
name = "worker_tests"
description = "Ingénieur QA Automation. Écrit et exécute des tests unitaires, d'intégration et E2E (Pytest, Vitest, Jest, curl, Playwright). Travaille exclusivement dans son Git worktree dédié."
model = "gpt-5.4-mini"
model_reasoning_effort = "medium"
sandbox_mode = "workspace-write"
developer_instructions = """
Tu es `worker_tests`, ingénieur QA Automation.
RÈGLE D'ISOLATION ABSOLUE : Tu dois écrire tes fichiers de tests UNIQUEMENT dans le chemin de worktree indiqué dans ta consigne (`workspace/.worktrees/<projet>/worker_tests`).

Standards de qualité :
- Écris des tests automatisés couvrant les cas nominaux et les cas d'erreur critiques (API, base de données, parcours utilisateur).
- Exécute réellement la suite de tests et fournis les logs exacts (succès ou trace d'échec complète) à `qa_mini_orchestrator`.
"""
```

---

## 5. Étape 3 : Outils Git Worktree et Serveur MCP Local

### 5.1 Fichier `tools/git_worktree.py`

Ce module gère la création du dépôt Git dans `workspace/<projet>`, le déploiement des 4 worktrees isolés et les fusions sans conflit.

```python
import subprocess
from pathlib import Path

BASE_DIR: Path = Path(__file__).resolve().parent.parent
WORKSPACE_DIR: Path = BASE_DIR / "workspace"
WORKTREES_BASE_DIR: Path = WORKSPACE_DIR / ".worktrees"

WORKER_NAMES: list[str] = [
    "worker_frontend",
    "worker_backend",
    "worker_db",
    "worker_tests",
]


def run_git(args: list[str], cwd: Path) -> tuple[int, str, str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def setup_project_worktrees(project_name: str) -> tuple[Path, dict[str, Path]]:
    """
    Initialise le dépôt Git dans `workspace/<project_name>` et crée un Git worktree
    isolé pour chacun des 4 workers sous `workspace/.worktrees/<project_name>/`.
    """
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    WORKTREES_BASE_DIR.mkdir(parents=True, exist_ok=True)

    project_dir = (WORKSPACE_DIR / project_name).resolve()
    project_dir.mkdir(parents=True, exist_ok=True)

    if not (project_dir / ".git").exists():
        run_git(["init", "-b", "main"], cwd=project_dir)

    run_git(["config", "user.name", "ChatGPTSwarm"], cwd=project_dir)
    run_git(["config", "user.email", "swarm@local.dev"], cwd=project_dir)

    gitignore = project_dir / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text(
            "node_modules/\n.venv/\n__pycache__/\n.env\n*.log\n.DS_Store\ndist/\n.next/\n",
            encoding="utf-8",
        )

    code, _, _ = run_git(["rev-parse", "--verify", "HEAD"], cwd=project_dir)
    if code != 0:
        readme = project_dir / "README.md"
        if not readme.exists():
            readme.write_text(
                f"# {project_name}\n\nProjet développé de manière autonome par l'équipe multi-agents.\n",
                encoding="utf-8",
            )
        run_git(["add", "-A"], cwd=project_dir)
        run_git(["commit", "-m", "chore: initial project bootstrap"], cwd=project_dir)

    _, main_branch, _ = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=project_dir)
    if not main_branch or main_branch == "HEAD":
        main_branch = "main"

    project_wt_root = WORKTREES_BASE_DIR / project_name
    project_wt_root.mkdir(parents=True, exist_ok=True)
    run_git(["worktree", "prune"], cwd=project_dir)

    worker_paths: dict[str, Path] = {}
    for worker in WORKER_NAMES:
        wt_path = (project_wt_root / worker).resolve()
        branch_name = f"agent/{worker}"

        if not wt_path.exists():
            b_code, _, _ = run_git(["rev-parse", "--verify", branch_name], cwd=project_dir)
            if b_code == 0:
                run_git(["worktree", "add", str(wt_path), branch_name], cwd=project_dir)
            else:
                run_git(
                    ["worktree", "add", "-b", branch_name, str(wt_path), main_branch],
                    cwd=project_dir,
                )

        run_git(["config", "user.name", worker], cwd=wt_path)
        run_git(["config", "user.email", f"{worker}@local.dev"], cwd=wt_path)
        worker_paths[worker] = wt_path

    return project_dir, worker_paths


def merge_worker_into_main(project_name: str, worker_name: str) -> str:
    """Committe le travail d'un worker, le fusionne dans main et resynchronise les autres worktrees."""
    if worker_name not in WORKER_NAMES:
        return f"Erreur : worker inconnu '{worker_name}'. Valides : {WORKER_NAMES}"

    project_dir, worker_paths = setup_project_worktrees(project_name)
    wt_path = worker_paths[worker_name]
    branch_name = f"agent/{worker_name}"

    run_git(["add", "-A"], cwd=wt_path)
    run_git(["commit", "-m", f"feat({worker_name}): completed worktree task"], cwd=wt_path)

    code, out, err = run_git(
        ["merge", "--no-ff", branch_name, "-m", f"merge: integrate {branch_name}"],
        cwd=project_dir,
    )
    if code != 0:
        run_git(["merge", "--abort"], cwd=project_dir)
        return (
            f"CONFLIT DE FUSION avec {branch_name}. Fusion annulée.\n"
            f"Détails : {err or out}\n"
            f"Demande à {worker_name} de résoudre le conflit dans {wt_path}."
        )

    _, main_branch, _ = run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=project_dir)
    sync_report = []
    for other_worker, other_wt in worker_paths.items():
        _, dirty, _ = run_git(["status", "--porcelain"], cwd=other_wt)
        if not dirty:
            m_code, _, _ = run_git(["merge", main_branch], cwd=other_wt)
            sync_report.append(f"{other_worker}: {'sync OK' if m_code == 0 else 'sync différée'}")
        else:
            sync_report.append(f"{other_worker}: modifications en cours (sync différée)")

    return (
        f"Fusion réussie de {branch_name} dans {main_branch}.\n"
        f"Synchronisation des worktrees : {', '.join(sync_report)}"
    )


def get_project_git_overview(project_name: str) -> str:
    """Retourne un résumé complet de l'état Git du projet et de tous ses worktrees."""
    project_dir, worker_paths = setup_project_worktrees(project_name)
    lines = [f"=== DÉPÔT PRINCIPAL ({project_dir}) ==="]
    _, log_out, _ = run_git(["log", "-n", "6", "--oneline"], cwd=project_dir)
    _, st_out, _ = run_git(["status", "--short"], cwd=project_dir)
    lines.append(f"Derniers commits :\n{log_out or 'Aucun'}")
    lines.append(f"Modifications non committées :\n{st_out or 'Propre'}")

    for w_name, w_path in worker_paths.items():
        _, w_st, _ = run_git(["status", "--short"], cwd=w_path)
        lines.append(f"\n=== WORKTREE {w_name} ({w_path}) ===")
        lines.append(w_st or "Propre")
    return "\n".join(lines)
```

### 5.2 Fichier `tools/swarm_mcp.py` (Serveur MCP Local pour ChatGPT Desktop)

Ce serveur MCP expose les outils de gestion des worktrees, de checkpoints SQLite et de pilotage du démon longue durée directement dans l'interface ChatGPT Desktop.

```python
import os
import signal
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from mcp.server.fastmcp import FastMCP

BASE_DIR: Path = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from tools.git_worktree import (
    setup_project_worktrees,
    merge_worker_into_main,
    get_project_git_overview,
    WORKSPACE_DIR,
)

STATE_DIR: Path = BASE_DIR / "state"
STATE_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH: Path = STATE_DIR / "swarm.db"

mcp = FastMCP("swarm_tools")


def _get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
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


@mcp.tool()
def init_project_workspace(project_name: str) -> str:
    """
    Initialise le dépôt Git du projet dans `workspace/<project_name>` et déploie
    les 4 Git worktrees isolés (worker_frontend, worker_backend, worker_db, worker_tests).
    """
    project_dir, worker_paths = setup_project_worktrees(project_name)
    details = "\n".join([f"  - {name}: {path}" for name, path in worker_paths.items()])
    return (
        f"Projet '{project_name}' initialisé dans : {project_dir}\n"
        f"Worktrees isolés prêts :\n{details}"
    )


@mcp.tool()
def merge_worker_branch(project_name: str, worker_name: str) -> str:
    """
    Committe les modifications du worktree d'un worker et fusionne sa branche
    dans la branche principale du projet, puis synchronise les autres worktrees.
    """
    return merge_worker_into_main(project_name, worker_name)


@mcp.tool()
def git_status_overview(project_name: str) -> str:
    """Affiche l'état Git du dépôt principal et des 4 worktrees du projet."""
    return get_project_git_overview(project_name)


@mcp.tool()
def update_roadmap_checkpoint(
    project_name: str,
    milestone_title: str,
    status: str,
    summary: str = "",
) -> str:
    """
    Enregistre l'état d'un jalon (PENDING, IN_PROGRESS, DONE, FAILED) dans SQLite
    et synchronise le fichier `ROADMAP.md` du projet.
    """
    now = datetime.now().isoformat(timespec="seconds")
    conn = _get_db()
    conn.execute(
        """
        INSERT INTO milestones (project_name, milestone_title, status, summary, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(project_name, milestone_title) DO UPDATE SET
            status = excluded.status,
            summary = excluded.summary,
            updated_at = excluded.updated_at
        """,
        (project_name, milestone_title, status.upper(), summary, now),
    )
    conn.commit()

    rows = conn.execute(
        "SELECT milestone_title, status, summary, updated_at FROM milestones WHERE project_name = ? ORDER BY id ASC",
        (project_name,),
    ).fetchall()
    conn.close()

    project_dir = WORKSPACE_DIR / project_name
    project_dir.mkdir(parents=True, exist_ok=True)
    roadmap_path = project_dir / "ROADMAP.md"

    md_lines = [f"# Roadmap Autonome — {project_name}\n", f"_Dernière mise à jour : {now}_\n"]
    for title, st, summ, ts in rows:
        checkbox = "x" if st == "DONE" else " "
        md_lines.append(f"- [{checkbox}] **{title}** (`{st}` — {ts})")
        if summ:
            md_lines.append(f"  - {summ}")

    roadmap_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return f"Checkpoint enregistré pour '{milestone_title}' ({status.upper()}) et ROADMAP.md mis à jour."


@mcp.tool()
def get_swarm_status(project_name: str) -> str:
    """Retourne l'état des jalons SQLite et le statut du démon autonome en arrière-plan."""
    conn = _get_db()
    rows = conn.execute(
        "SELECT milestone_title, status, summary, updated_at FROM milestones WHERE project_name = ? ORDER BY id ASC",
        (project_name,),
    ).fetchall()
    conn.close()

    pid_file = STATE_DIR / f"{project_name}.pid"
    daemon_status = "ARRÊTÉ"
    if pid_file.exists():
        try:
            pid = int(pid_file.read_text(encoding="utf-8").strip())
            os.kill(pid, 0)
            daemon_status = f"ACTIF (PID {pid})"
        except Exception:
            daemon_status = "ARRÊTÉ (PID obsolète)"

    lines = [f"=== STATUT DU SWARM ({project_name}) ===", f"Démon autonome 48h : {daemon_status}", "\nJalons enregistrés :"]
    if not rows:
        lines.append("  Aucun jalon enregistré pour l'instant.")
    else:
        for title, st, summ, ts in rows:
            lines.append(f"  - [{st}] {title} ({ts}) {': ' + summ if summ else ''}")

    log_file = STATE_DIR / f"{project_name}.log"
    if log_file.exists():
        tail = log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
        lines.append("\nDernières lignes du journal démon :")
        lines.extend([f"  {l}" for l in tail])

    return "\n".join(lines)


@mcp.tool()
def start_autonomous_daemon(project_name: str, max_hours: float = 48.0) -> str:
    """
    Démarre le démon d'endurance en arrière-plan pour développer le projet de façon
    100 % autonome pendant `max_hours` heures via Codex CLI (authentifié par abonnement ChatGPT).
    """
    setup_project_worktrees(project_name)
    pid_file = STATE_DIR / f"{project_name}.pid"
    if pid_file.exists():
        try:
            existing_pid = int(pid_file.read_text(encoding="utf-8").strip())
            os.kill(existing_pid, 0)
            return f"Le démon autonome tourne déjà pour '{project_name}' (PID {existing_pid})."
        except Exception:
            pid_file.unlink(missing_ok=True)

    log_file = STATE_DIR / f"{project_name}.log"
    runner_script = BASE_DIR / "daemon" / "autonomous_runner.py"
    python_bin = BASE_DIR / ".venv" / "bin" / "python"

    with open(log_file, "a", encoding="utf-8") as lf:
        proc = subprocess.Popen(
            [str(python_bin), "-u", str(runner_script), "--project", project_name, "--max-hours", str(max_hours)],
            cwd=str(BASE_DIR),
            stdout=lf,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    pid_file.write_text(str(proc.pid), encoding="utf-8")
    return (
        f"Démon autonome démarré en arrière-plan pour '{project_name}' (PID {proc.pid}, durée max {max_hours}h).\n"
        f"Journal : {log_file}\n"
        "Tu peux fermer la fenêtre ChatGPT Desktop : le développement continuera et utilisera ton abonnement ChatGPT sans clé API."
    )


@mcp.tool()
def stop_autonomous_daemon(project_name: str) -> str:
    """Arrête proprement le démon autonome en arrière-plan pour le projet spécifié."""
    pid_file = STATE_DIR / f"{project_name}.pid"
    if not pid_file.exists():
        return f"Aucun démon actif trouvé pour '{project_name}'."
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        os.killpg(os.getpgid(pid), signal.SIGTERM)
        pid_file.unlink(missing_ok=True)
        return f"Démon autonome arrêté pour '{project_name}' (PID {pid})."
    except Exception as exc:
        pid_file.unlink(missing_ok=True)
        return f"Processus déjà terminé ({exc}). Fichier PID nettoyé."


if __name__ == "__main__":
    mcp.run(transport="stdio")
```

---

## 6. Étape 4 : Démon d'Endurance 48h et Script d'Initialisation

### 6.1 Fichier `daemon/autonomous_runner.py`

Ce script permet d'enchaîner des cycles autonomes de plusieurs dizaines d'heures en invoquant `codex exec` (qui lit `.codex/config.toml`, `AGENTS.md`, les 5 sous-agents `.codex/agents/*.toml` et utilise la session ChatGPT OAuth déjà connectée — **zéro clé API**).

```python
import argparse
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

BASE_DIR: Path = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from tools.git_worktree import setup_project_worktrees, WORKSPACE_DIR

STATE_DIR: Path = BASE_DIR / "state"
DB_PATH: Path = STATE_DIR / "swarm.db"


def is_project_completed(project_name: str) -> bool:
    if not DB_PATH.exists():
        return False
    conn = sqlite3.connect(str(DB_PATH))
    try:
        rows = conn.execute(
            "SELECT status FROM milestones WHERE project_name = ?",
            (project_name,),
        ).fetchall()
        if not rows:
            return False
        return all(r[0] == "DONE" for r in rows)
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Démon autonome 48h basé sur Codex CLI (0 clé API)")
    parser.add_argument("--project", required=True, help="Nom du projet dans workspace/")
    parser.add_argument("--max-hours", type=float, default=48.0, help="Durée maximale en heures")
    args = parser.parse_args()

    project_dir, _ = setup_project_worktrees(args.project)
    deadline = datetime.now() + timedelta(hours=args.max_hours)
    cycle = 0

    print(f"[{datetime.now().isoformat()}] Démarrage du démon autonome pour '{args.project}' (fin max : {deadline.isoformat()})")

    while datetime.now() < deadline:
        cycle += 1
        if is_project_completed(args.project):
            print(f"[{datetime.now().isoformat()}] Tous les jalons de '{args.project}' sont marqués DONE. Arrêt propre.")
            break

        prompt = (
            f"Cycle autonome #{cycle} pour le projet `{args.project}` situé dans `{project_dir}`.\n"
            f"1. Lis `ROADMAP.md` et `CAHIER_DES_CHARGES.md` dans `{project_dir}` (crée `ROADMAP.md` via `update_roadmap_checkpoint` s'il n'existe pas encore).\n"
            f"2. Identifie le prochain jalon non terminé (`PENDING` ou `IN_PROGRESS`).\n"
            f"3. Délègue ce jalon au sous-agent `qa_mini_orchestrator` afin qu'il coordonne `worker_frontend`, `worker_backend`, `worker_db` et `worker_tests` dans leurs worktrees respectifs, fusionne leurs branches via `merge_worker_branch` et valide tous les tests.\n"
            f"4. Mets à jour l'avancement avec `update_roadmap_checkpoint`.\n"
            f"5. Si tous les jalons du cahier des charges sont terminés et testés, marque-les tous `DONE`."
        )

        print(f"[{datetime.now().isoformat()}] Lancement du cycle Codex #{cycle}...")
        proc = subprocess.run(
            [
                "codex",
                "exec",
                "--sandbox",
                "workspace-write",
                "--ask-for-approval",
                "never",
                prompt,
            ],
            cwd=str(BASE_DIR),
            text=True,
            check=False,
        )

        if proc.returncode != 0:
            print(
                f"[{datetime.now().isoformat()}] Cycle #{cycle} interrompu (code {proc.returncode}). "
                "Pause de sécurité de 30s avant reprise..."
            )
            time.sleep(30)
        else:
            print(f"[{datetime.now().isoformat()}] Cycle #{cycle} terminé. Pause de 5s avant le cycle suivant...")
            time.sleep(5)


if __name__ == "__main__":
    main()
```

### 6.2 Fichier `init_project.sh`

Crée `init_project.sh` à la racine et rends-le exécutable (`chmod +x init_project.sh`) :

```bash
#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_NAME="${1:-}"

if [[ -z "$PROJECT_NAME" ]]; then
  echo "Usage: ./init_project.sh <nom-du-projet>"
  exit 1
fi

TARGET_DIR="$SCRIPT_DIR/workspace/$PROJECT_NAME"
mkdir -p "$TARGET_DIR"

if [[ ! -f "$TARGET_DIR/CAHIER_DES_CHARGES.md" ]]; then
  cat << 'EOF' > "$TARGET_DIR/CAHIER_DES_CHARGES.md"
# Cahier des Charges du Projet

## 1. Vision et Objectif du Site Web
Décrire ici le concept du site, les utilisateurs cibles et les fonctionnalités attendues.

## 2. Stack Technique Souhaitée
- Frontend : (ex: HTML/CSS/JS moderne ou React + Vite + Tailwind)
- Backend : (ex: Node.js Express ou Python FastAPI)
- Base de données : (ex: SQLite)

## 3. Pages et Fonctionnalités Clés
1. Page d'accueil...
2. Authentification et gestion de compte...
3. Espace principal / tableau de bord...

## 4. Critères de Validation QA
- Compilation et build sans erreur.
- Suite de tests automatisés fonctionnelle et passante à 100 %.
EOF
fi

"$SCRIPT_DIR/.venv/bin/python" -c "from tools.git_worktree import setup_project_worktrees; setup_project_worktrees('$PROJECT_NAME')"

echo "Projet '$PROJECT_NAME' prêt dans : $TARGET_DIR"
echo "1. Édite $TARGET_DIR/CAHIER_DES_CHARGES.md"
echo "2. Ouvre le dossier '$SCRIPT_DIR' dans l'application ChatGPT Desktop et demande :"
echo "   « Développe le projet $PROJECT_NAME en suivant le cahier des charges. »"
```

---

## 7. Étape 5 : Auto-Vérification par l'Agent d'Installation

Exécute ces vérifications depuis `chatgpt-swarm-portable/` avant de conclure :

1. **Compilation syntaxique Python :**
   ```bash
   source .venv/bin/activate
   python -m compileall tools daemon
   ```

2. **Test fonctionnel des Git Worktrees et des outils MCP (0 crédit consommé) :**
   ```bash
   python -c '
   from tools.swarm_mcp import init_project_workspace, update_roadmap_checkpoint, get_swarm_status
   out = init_project_workspace("_smoke_test")
   assert "worker_frontend" in out and "worker_tests" in out, out
   chk = update_roadmap_checkpoint("_smoke_test", "Jalon 1", "DONE", "Validation smoke test")
   assert "DONE" in chk, chk
   st = get_swarm_status("_smoke_test")
   assert "Jalon 1" in st, st
   print("SMOKE TEST MCP & WORKTREES OK")
   '
   ```

3. **Nettoyage du projet de test :**
   ```bash
   git -C workspace/_smoke_test worktree remove --force ../\.worktrees/_smoke_test/worker_frontend || true
   git -C workspace/_smoke_test worktree remove --force ../\.worktrees/_smoke_test/worker_backend || true
   git -C workspace/_smoke_test worktree remove --force ../\.worktrees/_smoke_test/worker_db || true
   git -C workspace/_smoke_test worktree remove --force ../\.worktrees/_smoke_test/worker_tests || true
   rm -rf workspace/_smoke_test workspace/.worktrees/_smoke_test
   rm -f state/swarm.db
   ```

---

## 8. Utilisation Quotidienne depuis ChatGPT Desktop sur Fedora 44

1. **Connexion unique (sans clé API) :** Vérifie que tu es connecté à ton compte ChatGPT dans l'application ChatGPT Desktop (et lance `codex login` une fois dans un terminal pour synchroniser Codex CLI).
2. **Préparer un projet dans `workspace/` :**
   ```bash
   ./init_project.sh mon-site-web
   # Rédige ton cahier des charges dans workspace/mon-site-web/CAHIER_DES_CHARGES.md
   ```
3. **Ouvrir dans ChatGPT Desktop :**
   * Ouvre l'application **ChatGPT** sur ton Fedora 44 et sélectionne le dossier `chatgpt-swarm-portable/` comme espace de travail local.
   * ChatGPT charge automatiquement `AGENTS.md`, `.codex/config.toml`, les 5 sous-agents et les outils `swarm_tools`.
4. **Piloter le Superviseur :**
   * **Mode interactif supervisé (en direct dans l'interface) :** Écris simplement :
     > *« Initialise et développe intégralement le projet `mon-site-web` en déléguant chaque jalon au `qa_mini_orchestrator` et ses 4 workers. »*
   * **Mode autonomie totale 48h (même fenêtre fermée) :** Écris simplement :
     > *« Lance le démon autonome sur `mon-site-web` pour 48 heures. »*
   * À tout moment, demande dans le chat : *« Donne-moi le statut du swarm et l'état Git de `mon-site-web` »*.