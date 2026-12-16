from __future__ import annotations

import fcntl
import re
import subprocess
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from tools.project_memory import ensure_project_memory

BASE_DIR = Path(__file__).resolve().parent.parent
WORKSPACE_DIR = BASE_DIR / "workspace"
WORKTREES_BASE_DIR = WORKSPACE_DIR / ".worktrees"
WORKER_NAMES = ["worker_frontend", "worker_backend", "worker_db", "worker_tests"]
PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$")
BOOTSTRAP_IGNORE_RULES = (
    "/Mémoire.md",
    "/Memoire.md",
    ".env",
    ".env.*",
    "!.env.example",
    "*.key",
    "*.pem",
    "*.p12",
    "*.pfx",
    "*.seed",
    "wallet*.json",
    "node_modules/",
    ".venv/",
    "__pycache__/",
    "*.py[cod]",
    "*.log",
    "dist/",
    "build/",
    "target/",
)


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
    # Preserve leading spaces in porcelain status output; they carry Git state.
    return proc.returncode, proc.stdout.rstrip("\n"), proc.stderr.strip()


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
    existing = gitignore.read_text(encoding="utf-8") if gitignore.exists() else ""
    present = set(existing.splitlines())
    missing = [rule for rule in BOOTSTRAP_IGNORE_RULES if rule not in present]
    if not missing:
        return
    prefix = existing
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    if prefix and not prefix.endswith("\n\n"):
        prefix += "\n"
    gitignore.write_text(prefix + "\n".join(missing) + "\n", encoding="utf-8")


def _is_bootstrap_ignored_path(path: str) -> bool:
    candidate = Path(path)
    basename = candidate.name
    if path in {"Mémoire.md", "Memoire.md"}:
        return True
    if basename == ".env" or (basename.startswith(".env.") and basename != ".env.example"):
        return True
    if basename.endswith((".key", ".pem", ".p12", ".pfx", ".seed", ".pyc", ".pyo", ".pyd", ".log")):
        return True
    if basename.startswith("wallet") and basename.endswith(".json"):
        return True
    ignored_directories = {"node_modules", ".venv", "__pycache__", "dist", "build", "target"}
    return bool(ignored_directories.intersection(candidate.parts))


def _unstage_bootstrap_ignored_files(project_dir: Path) -> None:
    """Keep ignored secret/build files on disk but out of the initial commit."""
    tracked = _must_git(["ls-files", "-z"], project_dir)
    for path in (item for item in tracked.split("\0") if item and _is_bootstrap_ignored_path(item)):
        _must_git(["rm", "--cached", "--", f":(literal){path}"], project_dir)


def _ensure_git_identity(repo_dir: Path, name: str, email: str) -> None:
    """Set fallback commit identity only when the repository has none."""
    for key, value in (("user.name", name), ("user.email", email)):
        code, _, _ = run_git(["config", "--get", key], repo_dir)
        if code != 0:
            _must_git(["config", key, value], repo_dir)


def _require_clean_checkout(project_dir: Path) -> None:
    status = _must_git(
        [
            "status",
            "--porcelain=v1",
            "--untracked-files=all",
            "--no-renames",
            "-z",
        ],
        project_dir,
    )
    ignored_submodule_paths: set[str] = set()
    gitmodules = project_dir / ".gitmodules"
    if gitmodules.is_file():
        code, configured_paths, err = run_git(
            [
                "config",
                "-z",
                "--file",
                str(gitmodules),
                "--get-regexp",
                r"^submodule\..*\.path$",
            ],
            project_dir,
        )
        if code not in {0, 1}:
            raise RuntimeError(f"Lecture de {gitmodules} impossible : {err or configured_paths}")
        for record in configured_paths.split("\0"):
            _, separator, submodule_path = record.partition("\n")
            if not separator:
                continue
            code, submodule_status, err = run_git(
                ["submodule", "status", "--", f":(literal){submodule_path}"],
                project_dir,
            )
            if code:
                raise RuntimeError(
                    f"État du sous-module {submodule_path!r} illisible : {err or submodule_status}"
                )
            marker = submodule_status[:1]
            submodule_dir = project_dir / submodule_path
            if marker == "-":
                # Gitlinks with no checkout are safe: each worker will initialize
                # the exact commit recorded by the parent repository.
                ignored_submodule_paths.add(submodule_path)
            elif marker == " " and (submodule_dir / ".git").exists():
                # A nested, uninitialized gitlink makes the parent appear modified
                # in the outer status. Recursively verify its contents before
                # treating that status as safe to ignore.
                _require_clean_checkout(submodule_dir)
                ignored_submodule_paths.add(submodule_path)

    changed_paths = []
    for entry in status.split("\0"):
        if not entry:
            continue
        path = entry[3:] if len(entry) > 3 else entry
        if path not in ignored_submodule_paths:
            changed_paths.append(path)
    if changed_paths:
        sample = ", ".join(changed_paths[:8])
        suffix = " …" if len(changed_paths) > 8 else ""
        raise RuntimeError(
            f"Checkout {project_dir} contient des modifications locales "
            f"({sample}{suffix}). Elles sont préservées; crée un commit propre ou "
            "une copie Git propre avant d'initialiser les worktrees."
        )


@contextmanager
def project_lock(project_name: str, purpose: str) -> Iterator[None]:
    """Serialize concurrent setup or daemon control for one project."""
    validate_project_name(project_name)
    if purpose not in {"setup", "daemon"}:
        raise ValueError("Type de verrou de projet invalide.")
    lock_dir = WORKTREES_BASE_DIR / ".locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"{project_name}.{purpose}.lock"
    with lock_path.open("a", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _worktree_registered(project_dir: Path, worktree_path: Path) -> bool:
    out = _must_git(["worktree", "list", "--porcelain"], project_dir)
    wanted = str(worktree_path.resolve())
    return any(
        line.startswith("worktree ") and str(Path(line[9:]).resolve()) == wanted
        for line in out.splitlines()
    )


def _setup_project_worktrees_unlocked(project_name: str) -> tuple[Path, dict[str, Path]]:
    """Initialize workspace/<name> and its four isolated worker worktrees."""
    project_dir = _project_dir(project_name)
    project_dir.mkdir(parents=True, exist_ok=True)
    WORKTREES_BASE_DIR.mkdir(parents=True, exist_ok=True)
    wt_root = (WORKTREES_BASE_DIR / project_name).resolve()
    if wt_root.parent != WORKTREES_BASE_DIR.resolve():
        raise ValueError("Le répertoire des worktrees sort de workspace/.worktrees.")

    if not (project_dir / ".git").exists():
        _must_git(["init", "-b", "main"], project_dir)

    # Keep one local memory in the main checkout, never one per worker.
    ensure_project_memory(project_dir)

    code, _, _ = run_git(["rev-parse", "--verify", "HEAD"], project_dir)
    if code == 0:
        _require_clean_checkout(project_dir)
    else:
        _ensure_gitignore(project_dir)
        _ensure_git_identity(project_dir, "ChatGPTSwarm", "swarm@local.dev")
        readme = project_dir / "README.md"
        if not readme.exists():
            readme.write_text(
                f"# {project_name}\n\n"
                "## Objectif\n\n"
                "Décris ici le besoin utilisateur, le périmètre et les limites du projet.\n\n"
                "## Structure documentaire\n\n"
                "Chaque dossier source maintenu possède un README.md concis sur son rôle et son workflow local. "
                "La précision augmente avec la profondeur; évite de répéter le README parent. "
                "Audite et restructure la documentation du projet à chaque changement. "
                "Voir `workspace/README.md` dans le dépôt orchestrateur.\n\n"
                "## Développement et validation\n\n"
                "Ajoute les commandes de démarrage, build et validation propres au projet après les avoir vérifiées.\n",
                encoding="utf-8",
            )
        _unstage_bootstrap_ignored_files(project_dir)
        _must_git(["add", "-A"], project_dir)
        _must_git(["commit", "-m", "chore: initial project bootstrap"], project_dir)

    _ensure_git_identity(project_dir, "ChatGPTSwarm", "swarm@local.dev")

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
        created_worktree = False
        created_branch = False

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
                created_worktree = True
            else:
                _must_git(
                    ["worktree", "add", "-b", branch_name, str(wt_path), main_branch],
                    project_dir,
                )
                created_worktree = True
                created_branch = True

        # A newly created Git worktree checks out gitlinks but leaves their
        # working directories empty. Initialize those exact revisions before an
        # agent uses the worktree. Never update submodules in an existing worker:
        # it may contain in-progress submodule work that must be preserved.
        if (wt_path / ".gitmodules").is_file():
            if created_worktree:
                code, out, err = run_git(
                    ["submodule", "update", "--init", "--recursive"], wt_path
                )
                if code:
                    remove_code, _, remove_error = run_git(
                        ["worktree", "remove", "--force", str(wt_path)], project_dir
                    )
                    if remove_code == 0 and created_branch:
                        run_git(["branch", "-D", branch_name], project_dir)
                    elif remove_code:
                        raise RuntimeError(
                            f"Impossible d'initialiser les sous-modules de {wt_path}: "
                            f"{err or out}. Le nettoyage du nouveau worktree a aussi échoué: "
                            f"{remove_error}"
                        )
                    raise RuntimeError(
                        f"Impossible d'initialiser les sous-modules de {wt_path} aux révisions "
                        f"enregistrées dans le dépôt: {err or out}"
                    )
            else:
                code, out, err = run_git(
                    ["submodule", "status", "--recursive"], wt_path
                )
                if code:
                    raise RuntimeError(
                        f"Lecture des sous-modules existants de {wt_path} impossible: "
                        f"{err or out}"
                    )
                if any(line.startswith("-") for line in out.splitlines()):
                    raise RuntimeError(
                        f"Le worktree existant {wt_path} contient des sous-modules non "
                        "initialisés. Aucun fichier n'a été modifié; initialise-les "
                        "manuellement après avoir vérifié leur état."
                    )

        worker_paths[worker] = wt_path

    return project_dir, worker_paths


def setup_project_worktrees(project_name: str) -> tuple[Path, dict[str, Path]]:
    """Initialize project worktrees serially to prevent branch races."""
    validate_project_name(project_name)
    with project_lock(project_name, "setup"):
        return _setup_project_worktrees_unlocked(project_name)


def _merge_worker_into_main_unlocked(project_name: str, worker_name: str) -> str:
    """Commit a worker's changes, merge them, and fast-forward clean worktrees."""
    if worker_name not in WORKER_NAMES:
        return f"Erreur : worker inconnu {worker_name!r}. Valides : {', '.join(WORKER_NAMES)}"

    project_dir, worker_paths = _setup_project_worktrees_unlocked(project_name)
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


def merge_worker_into_main(project_name: str, worker_name: str) -> str:
    """Serialize Git mutations for one project while integrating a worker."""
    validate_project_name(project_name)
    with project_lock(project_name, "setup"):
        return _merge_worker_into_main_unlocked(project_name, worker_name)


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
