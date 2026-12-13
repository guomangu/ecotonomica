#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SPEC_FILE="$SCRIPT_DIR/documentation_installation_swarm_portable_chatgpt.md"
usage() {
  cat <<'EOF'
Usage: ./install.sh

Prépare les fichiers de configuration manquants et installe le SDK MCP dans
.venv. Les fichiers déjà présents sont conservés.
EOF
}

for arg in "$@"; do
  case "$arg" in
    -h|--help) usage; exit 0 ;;
    *) echo "Option inconnue : $arg" >&2; usage >&2; exit 2 ;;
  esac
done

die() {
  echo "Erreur : $*" >&2
  exit 1
}

command -v python3 >/dev/null 2>&1 || die "Python 3 est requis."
command -v git >/dev/null 2>&1 || die "Git est requis."
[[ -f "$SPEC_FILE" ]] || die "Documentation introuvable : $SPEC_FILE"

python3 - "$SPEC_FILE" "$SCRIPT_DIR" <<'PY'
from __future__ import annotations

import re
import sys
from pathlib import Path

spec_path = Path(sys.argv[1])
root = Path(sys.argv[2])
source = spec_path.read_text(encoding="utf-8")


def section_block(heading_pattern: str, language: str) -> str:
    match = re.search(heading_pattern, source, flags=re.MULTILINE)
    if not match:
        raise SystemExit(f"Section introuvable dans la documentation : {heading_pattern}")
    fence = re.search(r"```([^\n]*)\n(.*?)\n```", source[match.end():], flags=re.DOTALL)
    if not fence:
        raise SystemExit(f"Bloc de code introuvable après : {heading_pattern}")
    found_language = fence.group(1).strip()
    if found_language != language:
        raise SystemExit(
            f"Bloc attendu en {language!r}, trouvé en {found_language!r} après {heading_pattern}"
        )
    return fence.group(2) + "\n"


files: dict[str, str] = {
    "AGENTS.md": section_block(r"^### 4\.1\b.*$", "markdown"),
    ".codex/config.toml": section_block(r"^### 4\.2\b.*$", "toml"),
    ".env": section_block(r"^### 4\.4\b.*$", "dotenv"),
    ".env.example": section_block(r"^### 4\.4\b.*$", "dotenv"),
    "tools/runtime_config.py": section_block(r"^### 4\.5\b.*$", "python"),
    "tools/run_codex.py": section_block(r"^### 4\.6\b.*$", "python"),
    "tools/browseros_neo.py": section_block(r"^### 4\.9\b.*$", "python"),
    "codex.sh": section_block(r"^### 4\.7\b.*$", "bash"),
    "CULTURE.md": section_block(r"^### 4\.8\b.*$", "markdown"),
    "tools/git_worktree.py": section_block(r"^### 5\.1\b.*$", "python"),
    "tools/anythingllm.py": section_block(r"^### 5\.2\b.*$", "python"),
    "tools/swarm_mcp.py": section_block(r"^### 5\.3\b.*$", "python"),
    "tools/anythingllm_bootstrap.py": section_block(r"^### 5\.4\b.*$", "python"),
    "daemon/autonomous_runner.py": section_block(r"^### 6\.1\b.*$", "python"),
    "init_project.sh": section_block(r"^### 6\.2\b.*$", "bash"),
    "requirements.txt": "mcp>=1.6.0,<2\n",
    "tools/__init__.py": "",
    "daemon/__init__.py": "",
    "state/.gitkeep": "",
    "workspace/.gitkeep": "",
}

agents_heading = re.search(r"^### 4\.3\b.*$", source, flags=re.MULTILINE)
if not agents_heading:
    raise SystemExit("Section des agents introuvable dans la documentation.")
agent_source = source[agents_heading.end():]
agent_headings = list(re.finditer(r"^#### \d+\. `([^`]+)`.*$", agent_source, flags=re.MULTILINE))
if len(agent_headings) != 5:
    raise SystemExit(f"5 agents attendus, {len(agent_headings)} trouvés.")
for index, heading in enumerate(agent_headings):
    end = agent_headings[index + 1].start() if index + 1 < len(agent_headings) else len(agent_source)
    block = re.search(r"```toml\n(.*?)\n```", agent_source[heading.end():end], flags=re.DOTALL)
    if not block:
        raise SystemExit(f"Configuration TOML introuvable pour {heading.group(1)}")
    files[heading.group(1)] = block.group(1) + "\n"

# The .env launcher sets the root model and reasoning; custom agents inherit it.
for path, content in list(files.items()):
    if path.startswith(".codex/agents/"):
        content = re.sub(r'^model = "[^"]+"\n', "", content, flags=re.MULTILINE)
        content = re.sub(r'^model_reasoning_effort = "[^"]+"\n', "", content, flags=re.MULTILINE)
        content = re.sub(r'^sandbox_mode = "[^"]+"\n', "", content, flags=re.MULTILINE)
        files[path] = content

for relative, content in files.items():
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        print(f"Conservé : {relative}")
        continue
    target.write_text(content, encoding="utf-8")
    print(f"Créé : {relative}")

gitignore = root / ".gitignore"
if not gitignore.exists():
    gitignore.write_text(
        ".venv/\n.env\n!.env.example\n__pycache__/\n*.py[cod]\nstate/*.db\nstate/*.db-*\n"
        "state/*.pid\nstate/*.log\n/workspace/*\n!/workspace/.gitkeep\n",
        encoding="utf-8",
    )
    print("Créé : .gitignore")
PY

python3 - <<'PY' || die "Python 3.10 ou plus récent est requis."
import sys
if sys.version_info < (3, 10):
    raise SystemExit(1)
PY

if ! command -v codex >/dev/null 2>&1; then
  command -v curl >/dev/null 2>&1 || die "curl est requis pour installer Codex CLI."
  echo "Codex CLI absent ; installation officielle dans l'espace utilisateur…"
  curl -fsSL https://chatgpt.com/codex/install.sh | sh
  if [[ -x "${HOME:?}/.local/bin/codex" ]]; then
    PATH="$HOME/.local/bin:$PATH"
    export PATH
  fi
  command -v codex >/dev/null 2>&1 || die "Codex CLI installé mais absent du PATH. Ouvre un nouveau terminal puis relance ./install.sh."
fi

python3 -m venv "$SCRIPT_DIR/.venv"
PYTHON="$SCRIPT_DIR/.venv/bin/python"
"$PYTHON" -m pip install --upgrade pip wheel
"$PYTHON" -m pip install -r "$SCRIPT_DIR/requirements.txt"

chmod +x "$SCRIPT_DIR/init_project.sh"
chmod +x "$SCRIPT_DIR/codex.sh"

"$PYTHON" - <<'PY'
import mcp
import sqlite3
print(f"SDK MCP : {getattr(mcp, '__version__', 'installé')}")
print(f"SQLite Python : {sqlite3.sqlite_version}")
PY

echo
echo "Installation terminée dans : $SCRIPT_DIR"
if codex login status 2>&1 | grep -q "Logged in"; then
  echo "Codex CLI : session ChatGPT connectée."
else
  echo "Authentification requise : lance 'codex login' pour utiliser ta session ChatGPT."
fi
echo "Pour créer un projet : $SCRIPT_DIR/init_project.sh <nom-du-projet>"
