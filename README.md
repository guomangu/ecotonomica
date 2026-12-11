# Swarm de développement portable

Ce dossier fournit un orchestrateur Codex, quatre agents spécialisés, un serveur MCP local, des Git worktrees isolés et un démon continu piloté par SQLite. Les dépendances Python sont isolées dans `.venv`; le CLI s'authentifie avec la session ChatGPT et le démon retire `OPENAI_API_KEY` de son environnement.

## Installation

Depuis le dossier parent du portable, lance `./install.sh`, ou lance `./install.sh` depuis ce dossier :

```bash
./install.sh
```

Le script crée les fichiers manquants sans écraser ceux qui existent, crée `.venv` et y installe le SDK MCP. Il vérifie Python et Git, installe Codex CLI dans l'espace utilisateur s'il manque, puis vérifie la session. Si Codex n'est pas encore connecté, lance `codex login` une fois.

## Profil dans `.env`

Le fichier `.env` à la racine est local et ignoré par Git. Il règle le modèle (`gpt-6-luna`), le raisonnement (`high`), le nombre d'agents, la profondeur, la recherche web, les pauses et les dépôts de référence. `.env.example` donne les valeurs par défaut. Lance toujours `./codex.sh` pour que le profil s'applique au parent Codex; les agents personnalisés héritent du même modèle et niveau.

`SWARM_DURATION_HOURS` vide signifie sans échéance : le démon continue même après avoir terminé les jalons courants. Une valeur comme `48` fixe la durée. Une durée explicite passée au lancement prime sur `.env`. Pour l'arrêter, demande l'arrêt du démon ou utilise `stop_autonomous_daemon`.

## Créer un projet

```bash
./init_project.sh mon-projet
```

Complète ensuite `workspace/mon-projet/CAHIER_DES_CHARGES.md`. Lance `./codex.sh` depuis la racine du portable; demande de développer `mon-projet` de façon autonome pour démarrer la boucle continue. Le projet Codex doit être approuvé afin que les réglages locaux et le serveur MCP soient chargés.

Quand la roadmap n'a plus d'objectif ouvert, le démon consulte `CULTURE.md`, audite le projet, établit un benchmark, priorise les écarts utiles et alimente la roadmap. Le suivi des jalons et exécutions se trouve dans `state/swarm.db`; les journaux sont dans `state/<projet>.log`.

## Compatibilité des projets

Les worktrees Git ne dépendent pas du langage ou du framework du projet. Chaque projet doit être directement dans `workspace/`, avoir un checkout principal propre et conserver des remotes capables de fournir les commits épinglés de ses sous-modules. Les builds et tests utilisent les outils déclarés par le projet; le portable n'installe pas automatiquement les toolchains propres à chaque dépôt. Un dépôt principal modifié localement est refusé pour éviter de créer des agents sur une base ambiguë.

Le dépôt Git du portable ignore tout le contenu de `workspace/` sauf `workspace/.gitkeep`. Les projets, fichiers et worktrees restent ainsi séparés du code et de la configuration du framework.

## Compatibilité Linux

Sur Ultramarine/Fedora Linux, cette installation cible Codex CLI et ne télécharge pas d'application ChatGPT Desktop Linux. Le verrouillage des opérations Git et les signaux du démon s'appuient sur les mécanismes POSIX de Linux. Les réglages `.codex/` et les agents personnalisés sont ceux de Codex; le CLI ne charge les réglages propres au projet que lorsque celui-ci est approuvé.
