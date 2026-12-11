#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_NAME="${1:-}"

if [[ -z "$PROJECT_NAME" ]]; then
  echo "Usage: ./init_project.sh <nom-du-projet>"
  exit 1
fi

if [[ ! "$PROJECT_NAME" =~ ^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$ || "$PROJECT_NAME" == *..* ]]; then
  echo "Nom invalide : utilise des lettres, chiffres, underscores, points ou tirets, sans slash ni '..'." >&2
  exit 2
fi

TARGET_DIR="$SCRIPT_DIR/workspace/$PROJECT_NAME"
TARGET_HAS_PROJECT_CONTENT=false
if [[ -d "$TARGET_DIR" ]]; then
  for entry in "$TARGET_DIR"/* "$TARGET_DIR"/.[!.]*; do
    [[ -e "$entry" ]] || continue
    entry_name="${entry##*/}"
    [[ "$entry_name" == ".git" || "$entry_name" == ".gitignore" ]] && continue
    TARGET_HAS_PROJECT_CONTENT=true
    break
  done
fi
mkdir -p "$TARGET_DIR"

if [[ ! -f "$TARGET_DIR/CAHIER_DES_CHARGES.md" ]]; then
  if [[ "$TARGET_HAS_PROJECT_CONTENT" == false ]]; then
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
  else
    echo "Projet existant sans CAHIER_DES_CHARGES.md : aucun document de cadrage ajouté."
  fi
fi

"$SCRIPT_DIR/.venv/bin/python" -c 'import sys; from tools.git_worktree import setup_project_worktrees; setup_project_worktrees(sys.argv[1])' "$PROJECT_NAME"

echo "Projet '$PROJECT_NAME' prêt dans : $TARGET_DIR"
if [[ -f "$TARGET_DIR/CAHIER_DES_CHARGES.md" ]]; then
  echo "1. Édite $TARGET_DIR/CAHIER_DES_CHARGES.md"
  echo "2. Depuis la racine du portable, lance './codex.sh' et demande :"
  echo "   « Développe le projet $PROJECT_NAME en suivant le cahier des charges. »"
else
  echo "Depuis la racine du portable, lance './codex.sh' et demande le développement de $PROJECT_NAME en suivant sa documentation existante."
fi
