# Swarm de développement portable

Ce dossier fournit un orchestrateur Codex, quatre agents spécialisés, un serveur MCP local, des Git worktrees isolés et un démon optionnel piloté par SQLite. Les dépendances Python sont isolées dans `.venv`; le CLI s'authentifie avec la session ChatGPT et le démon retire `OPENAI_API_KEY` de son environnement.

## Installation

Depuis ce dossier :

```bash
./install.sh
```

Le script crée les fichiers manquants sans écraser ceux qui existent, crée `.venv` et y installe le SDK MCP. Il vérifie aussi la disponibilité de Python, Git et Codex CLI. Si Codex n'est pas encore connecté, lance `codex login` une fois.

## Créer un projet

```bash
./init_project.sh mon-projet
```

Complète ensuite `workspace/mon-projet/CAHIER_DES_CHARGES.md`. Pour travailler sur le projet, lance `codex` depuis la racine de ce dossier et demande-lui d'initialiser et développer `mon-projet`. Le projet Codex doit être approuvé afin que les réglages locaux et le serveur MCP soient chargés.

Le démon de longue durée est optionnel : demande explicitement à Codex de le démarrer pour le projet concerné. Le suivi se trouve dans `state/swarm.db` et `state/<projet>.log`.

## Compatibilité Linux

Sur Ultramarine/Fedora Linux, cette installation cible Codex CLI. Elle ne télécharge pas d'application ChatGPT Desktop Linux. Les réglages `.codex/` et les agents personnalisés sont ceux de Codex; le CLI ne charge les réglages propres au projet que lorsque celui-ci est approuvé.
