"""Create private, per-project context without adding it to Git."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

MEMORY_NAME = "Mémoire.md"
IGNORE_RULES = ("/Mémoire.md", "/Memoire.md")


def _git(project: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=project, capture_output=True, text=True, timeout=15, check=False
    )


def _template(project_name: str) -> str:
    return f"""# Mémoire locale de {project_name}

Ce fichier est privé à ce checkout et ignoré par Git. Lire aussi le cahier des charges, la roadmap et les instructions applicables. Vérifier les faits avec les sources actuelles.

## Demandes et décisions de l’utilisateur

Consigner les demandes utiles sous forme de résumés datés, avec leur origine et leur portée. Une demande récente peut modifier une décision antérieure. Ne pas copier de mots de passe, clés, données personnelles ou conversations sans rapport.

## Contexte utile vérifié

Indiquer les faits propres au projet, la date de vérification et un lien ou chemin vers la preuve. Signaler les hypothèses et les informations devenues anciennes.

## Points ouverts et transmission

Noter les blocages, conditions de reprise et décisions à vérifier au prochain cycle. Garder la mémoire courte et supprimer les notes périmées après vérification.
"""


def ensure_project_memory(project: Path) -> Path:
    """Preserve existing notes, and refuse to hide or overwrite tracked files."""
    memory = project / MEMORY_NAME
    if memory.is_symlink():
        raise RuntimeError("La mémoire du projet est un lien symbolique. Vérifie son emplacement.")
    tracked = _git(project, "ls-files", "--", ":(literal)" + MEMORY_NAME, ":(literal)Memoire.md")
    if tracked.returncode or tracked.stdout.strip():
        raise RuntimeError("Une mémoire est suivie par Git ou son état est illisible. Préserve-la et traite son suivi explicitement.")
    common = _git(project, "rev-parse", "--git-common-dir")
    if common.returncode or not common.stdout.strip():
        raise RuntimeError("Impossible de déterminer le répertoire Git commun du projet.")
    git_dir = Path(common.stdout.strip())
    if not git_dir.is_absolute():
        git_dir = project / git_dir
    info = git_dir / "info"
    if info.is_symlink():
        raise RuntimeError("Le répertoire Git info est un lien symbolique.")
    info.mkdir(parents=True, exist_ok=True)
    exclude = info / "exclude"
    if exclude.is_symlink():
        raise RuntimeError("Le fichier Git exclude est un lien symbolique.")
    existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    missing = [rule for rule in IGNORE_RULES if rule not in existing.splitlines()]
    if missing:
        fd = os.open(exclude, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as stream:
            if existing and not existing.endswith("\n"):
                stream.write("\n")
            stream.write("\n".join(missing) + "\n")
    ignored = _git(project, "check-ignore", "-q", "--", MEMORY_NAME)
    if ignored.returncode != 0:
        raise RuntimeError("Git n’ignore pas la mémoire. Vérifie les règles .gitignore du projet.")
    try:
        fd = os.open(memory, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        if not memory.is_file():
            raise RuntimeError("Le chemin de mémoire existe mais n’est pas un fichier.") from None
    else:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(_template(project.name))
    return memory
