from __future__ import annotations

import re
import subprocess
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
WORKSPACE_DIR = BASE_DIR / "workspace"
WORKTREES_BASE_DIR = WORKSPACE_DIR / ".worktrees"
WORKER_NAMES = ["worker_frontend", "worker_backend", "worker_db", "worker_tests"]
PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$")


def validate_project_name(project_name: str) -> str:
    """Reject names that could escape workspace/ or create confusing paths."""
    if (
        not PROJECT_NAME_RE.fullmatch(project_name)
        or project_name.startswith(".")
        or ".." in project_name
    ):
        raise ValueError(
            "Nom de projet invalide. Utilise 1 à 64 lettres, chiffres, tirets, "
            "points ou underscores, sans point de départ ni séquence '..'."
        )
    return project_name


def run_git(args: list[str], cwd: Path) -> tuple[int, str, str]:
    proc = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True, check=False
    )
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def _must_git(args: list[str], cwd: Path) -> str:
    code, out, err = run_git(args, cwd)
    if code:
        raise RuntimeError(f"git {' '.join(args)} a échoué dans {cwd}: {err or out}")
    return out


def _project_dir(project_name: str) -> Path:
    validate_project_name(project_name)
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
    workspace = WORKSPACE_DIR.resolve()
    project_dir = (WORKSPACE_DIR / project_name).resolve()
    if project_dir.parent != workspace:
        raise ValueError(f"Le projet doit rester directement dans {workspace}.")
    return project_dir


def _ensure_gitignore(project_dir: Path) -> None:
    gitignore = project_dir / ".gitignore"
    if gitignore.exists():
        return
    gitignore.write_text(
        "node_modules/\n.venv/\n__pycache__/\n*.py[cod]\n.env\n.env.*\n"
        "!.env.example\n*.log\n.DS_Store\ndist/\n.next/\n",
        encoding="utf-8",
    )


def _worktree_registered(project_dir: Path, worktree_path: Path) -> bool:
    out = _must_git(["worktree", "list", "--porcelain"], project_dir)
    wanted = str(worktree_path.resolve())
    return any(
        line.startswith("worktree ") and str(Path(line[9:]).resolve()) == wanted
        for line in out.splitlines()
    )


def setup_project_worktrees(project_name: str) -> tuple[Path, dict[str, Path]]:
    """Initialize workspace/<name> and its four isolated worker worktrees."""
    project_dir = _project_dir(project_name)
    project_dir.mkdir(parents=True, exist_ok=True)
    WORKTREES_BASE_DIR.mkdir(parents=True, exist_ok=True)
    wt_root = (WORKTREES_BASE_DIR / project_name).resolve()
    if wt_root.parent != WORKTREES_BASE_DIR.resolve():
        raise ValueError("Le répertoire des worktrees sort de workspace/.worktrees.")

    if not (project_dir / ".git").exists():
        _must_git(["init", "-b", "main"], project_dir)
    _must_git(["config", "user.name", "ChatGPTSwarm"], project_dir)
    _must_git(["config", "user.email", "swarm@local.dev"], project_dir)
    _ensure_gitignore(project_dir)

    code, _, _ = run_git(["rev-parse", "--verify", "HEAD"], project_dir)
    if code != 0:
        readme = project_dir / "README.md"
        if not readme.exists():
            readme.write_text(
                f"# {project_name}\n\nProjet développé avec l'espace swarm portable.\n",
                encoding="utf-8",
            )
        _must_git(["add", "-A"], project_dir)
        _must_git(["commit", "-m", "chore: initial project bootstrap"], project_dir)

    main_branch = _must_git(["branch", "--show-current"], project_dir)
    if not main_branch:
        raise RuntimeError(f"Impossible de déterminer la branche principale dans {project_dir}.")

    wt_root.mkdir(parents=True, exist_ok=True)
    _must_git(["worktree", "prune"], project_dir)

    worker_paths: dict[str, Path] = {}
    for worker in WORKER_NAMES:
        wt_path = (wt_root / worker).resolve()
        if wt_path.parent != wt_root:
            raise ValueError("Un chemin de worktree sort du répertoire prévu.")
        branch_name = f"agent/{worker}"

        if not _worktree_registered(project_dir, wt_path):
            if wt_path.exists():
                if not wt_path.is_dir() or any(wt_path.iterdir()):
                    raise RuntimeError(
                        f"Le chemin {wt_path} existe mais n'est pas un worktree Git enregistré. "
                        "Déplace-le ou inspecte-le avant de relancer."
                    )
                wt_path.rmdir()
            branch_code, _, _ = run_git(
                ["show-ref", "--verify", "--quiet", f"refs/heads/{branch_name}"], project_dir
            )
            if branch_code == 0:
                _must_git(["worktree", "add", str(wt_path), branch_name], project_dir)
            else:
                _must_git(
                    ["worktree", "add", "-b", branch_name, str(wt_path), main_branch],
                    project_dir,
                )

        _must_git(["config", "user.name", worker], wt_path)
        _must_git(["config", "user.email", f"{worker}@local.dev"], wt_path)
        worker_paths[worker] = wt_path

    return project_dir, worker_paths


def merge_worker_into_main(project_name: str, worker_name: str) -> str:
    """Commit a worker's changes, merge them, and fast-forward clean worktrees."""
    if worker_name not in WORKER_NAMES:
        return f"Erreur : worker inconnu {worker_name!r}. Valides : {', '.join(WORKER_NAMES)}"

    project_dir, worker_paths = setup_project_worktrees(project_name)
    worker_path = worker_paths[worker_name]
    branch_name = f"agent/{worker_name}"
    status = _must_git(["status", "--porcelain"], worker_path)
    if status:
        _must_git(["add", "-A"], worker_path)
        _must_git(["commit", "-m", f"feat({worker_name}): completed worktree task"], worker_path)

    main_branch = _must_git(["branch", "--show-current"], project_dir)
    code, out, err = run_git(
        ["merge", "--no-ff", branch_name, "-m", f"merge: integrate {branch_name}"],
        project_dir,
    )
    if code:
        run_git(["merge", "--abort"], project_dir)
        return (
            f"Fusion impossible de {branch_name}; elle a été annulée.\n"
            f"Détails : {err or out}"
        )

    sync_report = []
    for other_worker, other_path in worker_paths.items():
        if other_worker == worker_name:
            continue
        dirty = _must_git(["status", "--porcelain"], other_path)
        if dirty:
            sync_report.append(f"{other_worker}: modifications en cours, synchronisation différée")
            continue
        sync_code, sync_out, sync_err = run_git(["merge", "--ff-only", main_branch], other_path)
        sync_report.append(
            f"{other_worker}: synchronisé"
            if sync_code == 0
            else f"{other_worker}: synchronisation différée ({sync_err or sync_out})"
        )

    return (
        f"Fusion réussie de {branch_name} dans {main_branch}.\n"
        f"Worktrees : {', '.join(sync_report) if sync_report else 'aucun autre worktree'}"
    )


def get_project_git_overview(project_name: str) -> str:
    """Initialize if needed and report the repository and all worker worktrees."""
    project_dir, worker_paths = setup_project_worktrees(project_name)
    lines = [f"=== DÉPÔT PRINCIPAL ({project_dir}) ==="]
    log_out = _must_git(["log", "-n", "6", "--oneline"], project_dir)
    status = _must_git(["status", "--short"], project_dir)
    lines.extend([f"Derniers commits :\n{log_out or 'Aucun'}", f"Modifications :\n{status or 'Propre'}"])

    for name, path in worker_paths.items():
        worker_status = _must_git(["status", "--short"], path)
        lines.extend([f"\n=== WORKTREE {name} ({path}) ===", worker_status or "Propre"])
    return "\n".join(lines)
