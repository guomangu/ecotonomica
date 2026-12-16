# Structure documentaire de `workspace/`

## Règle de portée

Chaque projet et chaque dossier source maintenu sous `workspace/` possède un `README.md` court. Il décrit le rôle du dossier, ce qu’il contient ou produit, ses limites et le workflow local utile à la reprise. Plus le dossier est profond, plus la description est locale et précise. Le README enfant complète celui du parent sans répéter son objectif général.

Un README n’est pas un journal. Il garde les faits et commandes encore utiles, indique les dépendances entre dossiers et renvoie vers les contrats ou instructions de référence. Les commandes de build, test, démarrage ou déploiement ne sont publiées qu’après vérification.

## Mise à jour des documents

Chaque changement dans un projet déclenche une revue de tous les documents de sa hiérarchie. Restructurer les pages touchées en une description compacte et à jour; retirer les anciennes consignes et les doublons au lieu d’ajouter une entrée chronologique. Les changements de structure créent ou déplacent le README du dossier concerné et mettent à jour l’index parent. Un changement de responsabilité, de workflow ou d’interface peut aussi nécessiter la mise à jour des README ancêtres et enfants.

Les rôles des documents restent séparés :

- README local : objectif du dossier, limites, contenu et workflow de ce niveau;
- `AGENTS.md` : consignes de travail applicables aux agents;
- `CAHIER_DES_CHARGES.md` : intention et critères d’acceptation utilisateur;
- `ROADMAP.md` : jalons actionnables et état courant;
- `Mémoire.md` : contexte vérifié nécessaire à la reprise, sans historique narratif.

Les README locaux restent compacts : quelques rubriques courtes, les chemins importants et les commandes utiles suffisent. Évite les inventaires de tous les fichiers quand leur nom et leur code sont explicites.

## Dossiers exclus

Ne crée pas de README dans les contenus gérés par un autre outil ou contenant des données d’exécution : `.git`, `.worktrees` et ses clones d’agents, staging d’import, `node_modules`, `.venv`, `vendor`, caches, `dist`, `build`, exports temporaires, bases de données, médias et données utilisateur. Leur dossier propriétaire documente leur génération, leur cycle de vie, leur exclusion de Git et les précautions d’usage. N’insère pas de documentation dans des secrets ou des données privées.

Les dossiers ignorés par le dépôt orchestrateur restent documentés dans leur dépôt de projet s’ils sont du code source. Le fichier `workspace/README.md` est suivi séparément comme index local du workspace; les dépôts de projets restent isolés.

## Vérification de fin de cycle

Avant `DONE`, relis l’index `workspace/README.md`, le README du projet et ceux des dossiers touchés; confirme qu’ils reflètent le code intégré, les workflows vérifiés et les limites connues. Consigne brièvement la revue documentaire dans le résultat du cycle.
