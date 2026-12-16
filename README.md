# Swarm de développement portable

Ce dossier fournit un orchestrateur Codex, quatre agents spécialisés, un serveur MCP local, des Git worktrees isolés et un démon continu piloté par SQLite. Les dépendances Python sont isolées dans `.venv`; le CLI s'authentifie avec la session ChatGPT et le démon retire `OPENAI_API_KEY` de son environnement.

## Installation

Depuis le dossier parent du portable, lance `./install.sh`, ou lance `./install.sh` depuis ce dossier :

```bash
./install.sh
```

Le script crée les fichiers manquants sans écraser ceux qui existent, crée `.venv` et y installe le SDK MCP. Il vérifie Python et Git, installe Codex CLI dans l'espace utilisateur s'il manque, puis vérifie la session. Si Codex n'est pas encore connecté, lance `codex login` une fois.

## Profil dans `.env`

Le fichier `.env` à la racine est local et ignoré par Git. Il règle le modèle (`gpt-6-luna`), le raisonnement (`high`), le nombre d'agents, la profondeur, la recherche web, les pauses et les dépôts de référence. `.env.example` donne les valeurs par défaut. Lance `./codex.sh` pour appliquer ce profil à une session Codex CLI et à ses sous-agents; le démon reprend le même profil. Une session lancée dans l'application ChatGPT utilise les réglages de cette session et ne lit pas le profil `.env` du lanceur.

`SWARM_DURATION_HOURS` ne s'applique qu'au démon détaché. Une durée comme `48` fixe sa durée, et une durée explicite passée au lancement prime sur `.env`. Une durée vide signifie que le démon continue jusqu'à son arrêt explicite. Ces réglages ne lancent pas le démon et ne changent pas le comportement d'un fil visible.

## Recherche avec AnythingLLM

Le serveur MCP fournit `anythingllm_status` et `anythingllm_research`. Au démarrage du MCP, le framework vérifie automatiquement la connexion et l'espace configuré; si l'espace n'existe pas, il le crée lorsque le jeton a la portée requise. La recherche RAG (`scope="knowledge"`) interroge directement l'index vectoriel et n'envoie que le texte de la demande, jamais des fichiers ou le code du projet. Si AnythingLLM est indisponible ou incomplet, les autres outils MCP continuent de fonctionner.

AnythingLLM Desktop peut s'utiliser en local sans compte utilisateur AnythingLLM; sa clé Developer API reste toutefois à créer une fois dans les réglages de l'application. Copie-la dans `ANYTHINGLLM_DEVELOPER_API_KEY` dans `.env` à la racine; le framework ne l'affiche pas et ne l'envoie qu'à l'URL configurée. Pour créer automatiquement un espace manquant, le jeton doit avoir la portée `workspace`; un jeton limité à un espace existant évite ces droits et fonctionne sans création. `ANYTHINGLLM_BASE_URL` accepte HTTP sur loopback ou HTTPS pour un serveur distant. Le lanceur lit `.env` sans l'exécuter.

Si tu ne veux pas de compte, de jeton ou de service supplémentaire, laisse AnythingLLM inutilisé : le profil de développement active déjà la recherche web native de Codex (`SWARM_WEB_SEARCH=true`). Elle convient à la recherche publique sur Internet; AnythingLLM ajoute une base de connaissances RAG persistante quand tu en as besoin.

La recherche web AnythingLLM utilise son mode agent et les compétences activées dans cet espace. Elle reste désactivée par défaut; n'active `ANYTHINGLLM_AGENT_WEB_ENABLED=true` qu'après avoir limité l'espace à RAG, Web-Browsing et Web-Scraping en lecture seule. AnythingLLM permet aussi des compétences personnalisées capables d'exécuter du code ou des commandes système : n'active aucune compétence non auditée. Le mode web peut être conservé dans l'historique AnythingLLM; n'y transmets que des requêtes non sensibles. Pour les informations récentes, le modèle vérifie les sources primaires avec la recherche web native de Codex; BrowserOS Neo reste destiné à l'inspection interactive des pages.

## Suivre l'activité dans l'interface

Dans l'application ChatGPT, sélectionne Codex en mode **Local** et ouvre le dossier racine qui contient `AGENTS.md`, `.codex/config.toml` et `tools/swarm_mcp.py`. Après avoir approuvé la configuration, utilise cette racine pour tous les projets gérés par le framework. Crée un fil local distinct par projet cible (`workspace/<nom>`), puis demande le développement dans ce fil. La délégation doit réellement être lancée depuis le fil pour que l'activité des sous-agents y apparaisse. L'application expose les sous-agents actifs et terminés du fil; bascule vers le fil concerné pour suivre un autre projet. Elle ne reporte pas les agents d'un autre fil dans la conversation courante. Consulte le [guide officiel des sous-agents](https://learn.chatgpt.com/docs/agent-configuration/subagents) et le [guide des environnements Codex](https://learn.chatgpt.com/docs/environments/modes).

L'orchestrateur publie aussi des comptes des fichiers et dossiers intégrés dans les mises à jour de progression. Ces comptes sont des rapports textuels, pas un tableau de bord persistant fourni par le framework. Le suivi dans le fil local est le comportement par défaut, même pour une demande autonome ou une durée définie. Une demande explicite de poursuivre en arrière-plan pendant l'absence de l'utilisateur autorise le démon détaché. À chaque reprise d'un projet, consulte `get_swarm_status`; si un démon est actif et que tu veux reprendre dans l'application, arrête-le avec `stop_autonomous_daemon` et vérifie son arrêt avant de déléguer des tâches visibles.

Le démon lancé par `start_autonomous_daemon` est un service systemd utilisateur supervisant `codex exec`. Il écrit un journal tournant dans `state/<projet>.log`, redémarre après un échec et se lance au démarrage du poste; `loginctl enable-linger "$USER"` doit être actif pour le maintenir après déconnexion. Tant qu'il tourne, `systemd-inhibit` bloque la veille et libère l'inhibition à l'arrêt. `get_swarm_status` rapporte le PID, le nombre de relances et le dernier motif/code d'arrêt connu. `get_swarm_activity` expose par MCP les événements d'agents JSONL, les cycles, les jetons rapportés et les comptes de fichiers/dossiers Git; le fil ChatGPT peut le consulter comme instantané. Le panneau natif des sous-agents n'affiche pas les enfants d'un processus CLI détaché. Le serveur refuse le lancement sans `detached_mode=true`; une demande de poursuivre en arrière-plan pendant l'absence de l'utilisateur constitue cette demande explicite. `stop_autonomous_daemon` arrête et désactive le service. Ne lance jamais un démon en parallèle d'une orchestration visible pour le même projet.

Utilise `BLOCKED` pour un jalon qui attend une personne ou une dépendance externe; son résumé doit donner la cause et la condition précise de reprise. Le démon saute ces jalons et continue une autre facette utile. Il ne reçoit pas les messages du fil ChatGPT : quand l'utilisateur répond dans un fil visible, ce fil doit remettre le jalon en `PENDING` ou `IN_PROGRESS`.

## Revue de site avec BrowserOS Neo

Pour les jalons qui ont une interface web, `qa_mini_orchestrator` effectue une revue UI exploratoire dans BrowserOS Neo quand son MCP est disponible. L'agent réutilise une page déjà ouverte à l'URL du projet; sinon, il crée un seul onglet dédié et le garde pour toutes les itérations de correction. La suite Playwright/automatisée reste la validation reproductible.

BrowserOS Neo est une application et un serveur MCP locaux, distincts de `swarm_tools`. Le profil utilisateur Codex contient l'entrée MCP; ne fige jamais son URL/port dans ce dépôt. `codex mcp list` vérifie la configuration, tandis que `diagnose` contrôle le processus local, la configuration, la négociation MCP et le catalogue d'outils du serveur :

```bash
python3 tools/browseros_neo.py diagnose
python3 tools/browseros_neo.py status
python3 tools/browseros_neo.py ensure-running
```

`ensure-running` ouvre/réutilise BrowserOS et attend maintenant le handshake MCP ainsi que les six outils requis; n'ouvre le fil QA qu'après le message `BrowserOS MCP prêt`. Le diagnostic CLI ne peut pas inspecter le registre d'outils d'un fil : le QA doit vérifier cet inventaire dans sa propre session. Un fil dont le handshake a échoué ne recharge pas son registre lorsque le serveur devient prêt : ouvre un nouveau fil local après `ensure-running`. Si ce nouveau fil ne voit toujours pas les outils, redémarre Codex une fois puis vérifie un nouveau fil. Si les outils manquent encore, consigne les versions et classe le problème comme une indisponibilité de découverte/attachement MCP côté client; ne répète pas les reconnexions. Le statut d'authentification `unsupported` de `codex mcp list` ne signifie pas que le serveur est hors ligne. BrowserOS documente la prise en charge de plusieurs agents en parallèle avec des groupes d'onglets séparés; la concurrence peut charger le navigateur, mais n'explique pas à elle seule l'absence des outils MCP au chargement du fil. Sur Linux, l'outil repère le lanceur XDG et peut utiliser le mode extraction de l'AppImage si FUSE empêche son démarrage normal. Si aucun lanceur XDG n'existe, définis `BROWSEROS_NEO_APPIMAGE` vers le binaire AppImage avant `ensure-running`. Consulte la [connexion MCP BrowserOS Neo pour Codex](https://www.browseros.com/codex/) et le [serveur MCP BrowserOS Neo](https://www.browseros.com/mcp/).

La revue doit cibler localhost ou staging avec des données et comptes de test. Ne laisse pas l'agent modifier un compte ou un site de production.

## Contexte et mémoire des projets

À chaque initialisation, le framework crée `workspace/<projet>/Mémoire.md` si le fichier manque. Il conserve une seule mémoire dans le checkout principal et la fait ignorer par Git. Les quatre worktrees lisent ce fichier depuis le checkout principal. Une nouvelle copie Git possède sa propre mémoire locale. L’exclusion locale se trouve dans le répertoire Git commun, sous `info/exclude`. Les nouveaux dépôts incluent aussi la règle dans `.gitignore`.

Le coordinateur y résume les demandes utiles, les décisions, les preuves récentes et les points ouverts. Il indique la date et l’origine des notes. Les agents lisent aussi les instructions applicables, le README, le cahier des charges, la roadmap et le code pertinent avant d’agir. Le fichier ne contient pas automatiquement l’historique des conversations. Les agents mettent à jour les éléments qu’ils ont effectivement reçus. N’y inscris pas de secrets, de clés ou de données personnelles inutiles.

`Mémoire.md` est un résumé vivant à restructurer à chaque nouvelle demande, changement de priorité ou preuve importante. Supprime les éléments périmés et garde seulement le contexte nécessaire pour reprendre le travail. `ROADMAP.md` montre les tâches ouvertes et leurs blocages; les jalons terminés ou remplacés en sortent. Les versions et changements historiques appartiennent à Git et à GitHub, consultés au besoin avec `git log` ou l’historique du fichier. N’entasse pas les étapes terminées dans la mémoire ou la roadmap, et n’ajoute pas de rapport de cycle sans nécessité de QA ou de reprise.

Pour une technologie ou une pratique qui peut évoluer, les agents vérifient les sources primaires sur Internet lorsque la recherche est disponible. La culture de développement et la méthode de sélection des améliorations figurent dans [CULTURE.md](CULTURE.md). Chaque cycle intègre les changements au projet existant, vérifie les parcours concernés et documente les résultats et les limites.

## Documentation locale dans `workspace/`

Chaque projet géré et chaque dossier source maintenu possède un `README.md` bref qui explique son rôle et son workflow local. La précision augmente avec la profondeur : les sous-dossiers décrivent leurs propres fichiers et limites sans recopier la documentation du projet parent. Lorsqu’un changement touche un projet, audite toute sa hiérarchie documentaire et restructure les pages concernées pour retirer les informations périmées, redondantes ou trop générales. Voir le [guide de structure et de maintenance](docs/workspace-structure.md).

Les conventions suivent les [instructions Codex](https://learn.chatgpt.com/docs/agent-configuration/agents-md), le [guide des cycles de développement](https://developers.openai.com/cookbook/examples/codex/iterating-development-workflows-with-codex) et les [règles d’exclusion Git](https://git-scm.com/docs/gitignore). La mémoire reste locale et doit être sauvegardée séparément si nécessaire.

## Créer un projet

Pour un dépôt existant :

```bash
git clone <url-du-depot> workspace/mon-projet
./init_project.sh mon-projet
```

Pour un nouveau projet, lance simplement :

```bash
./init_project.sh mon-projet
```

Cette commande crée le dossier et un cahier des charges modèle. `init_project.sh` initialise Git si nécessaire et crée les quatre worktrees; il ne clone pas de dépôt distant et refuse un checkout principal modifié.

Complète ensuite `workspace/mon-projet/CAHIER_DES_CHARGES.md`. Dans l'application, garde ouverte la racine du portable, puis crée un fil local nommé par exemple `mon-projet — Développement et suivi`. Demande dans ce fil d'initialiser et de développer `mon-projet`; ce même fil reste pilotable et expose ses propres sous-agents. Pour suivre un autre dépôt, bascule vers son fil dédié sous la même racine du portable. N'ouvre pas le dépôt cible comme racine Codex indépendante si tu veux charger automatiquement le workflow du framework. La racine du portable doit être approuvée afin que ses consignes, agents et outils MCP soient chargés.

À l’initialisation, complète le README du projet et ajoute un README concis à chaque dossier source maintenu. Les dossiers créés par un outil, les worktrees, dépendances, caches, artefacts de build et données d’exécution sont décrits depuis leur dossier propriétaire plutôt que remplis de documentation locale.

Chaque projet utilise son propre dépôt Git. Pour un dépôt existant, conserve son remote; pour un nouveau dépôt, configure-en un avec `git -C workspace/mon-projet remote add origin <url>`. Après intégration QA, pousse la branche principale active vers le remote configuré, par exemple `git -C workspace/mon-projet push origin main` si elle s'appelle `main`.

Quand la roadmap n'a plus d'objectif ouvert, le démon consulte `CULTURE.md`, audite le projet, établit un benchmark, priorise les écarts utiles et alimente la roadmap. Le suivi persistant des jalons et exécutions se trouve dans `state/swarm.db`; les journaux récents sont dans `state/<projet>.log`. Les outils de suivi n'affichent que les jalons ouverts et un résumé compact des jalons terminés ou remplacés, afin que la roadmap reste exploitable.

## Compatibilité des projets

Les worktrees Git ne dépendent pas du langage ou du framework du projet. Chaque projet doit être directement dans `workspace/`, avoir un checkout principal propre et conserver des remotes capables de fournir les commits épinglés de ses sous-modules. Les builds et tests utilisent les outils déclarés par le projet; le portable n'installe pas automatiquement les toolchains propres à chaque dépôt. Un dépôt principal modifié localement est refusé pour éviter de créer des agents sur une base ambiguë.

Le dépôt Git du portable ignore les dépôts de projet placés dans `workspace/`; seul l’index [`workspace/README.md`](workspace/README.md) et le marqueur `.gitkeep` sont suivis ici. Les projets conservent leur propre dépôt Git, leurs fichiers et leurs worktrees, séparés du code et de la configuration du framework.

## Compatibilité Linux

L'application ChatGPT pour Linux inclut Codex en aperçu public sur Fedora 43 et 44; les autres dérivés Fedora, dont Ultramarine, ne figurent pas dans la liste des distributions officiellement prises en charge. Le portable reste utilisable avec Codex CLI sur Linux. Dans les deux cas, approuve le dépôt pour charger sa configuration locale. Le verrouillage Git et les signaux du démon s'appuient sur les mécanismes POSIX de Linux. Voir le [guide officiel de l'application Linux](https://learn.chatgpt.com/docs/linux/linux-app) pour la compatibilité et l'installation à jour.
