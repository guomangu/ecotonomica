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
echo "Documente chaque dossier source maintenu avec un README.md local; vois workspace/README.md et docs/workspace-structure.md."
if [[ -f "$TARGET_DIR/CAHIER_DES_CHARGES.md" ]]; then
  echo "1. Édite $TARGET_DIR/CAHIER_DES_CHARGES.md"
else
  echo "Le projet n'a pas de cahier des charges modèle; lis sa documentation existante avant de le lancer."
fi
echo "Pour voir les agents dans l'application, garde '$SCRIPT_DIR' comme racine Codex, crée un fil local dédié à '$PROJECT_NAME' et demande d'y lancer le développement via qa_mini_orchestrator."
echo "Les agents actifs appartiennent à leur fil; bascule vers le fil d'un autre projet pour suivre son activité."
echo "Prompt suggéré : « Développe $PROJECT_NAME de façon autonome dans ce fil visible, avec qa_mini_orchestrator et ses 4 workers; n'utilise pas le démon détaché. Donne-moi les jalons, agents actifs et comptes des fichiers/dossiers intégrés. »"
echo "Pour une session Codex CLI, lance './codex.sh' depuis '$SCRIPT_DIR'."
