# Workspace projets

Chaque dossier de premier niveau est un dépôt de projet indépendant, développé depuis un fil local Codex rattaché à la racine du portable. Lis son README racine, son `AGENTS.md` applicable, son cahier des charges, sa roadmap et sa mémoire locale avant de reprendre le travail.

Les dossiers source maintenus ont chacun un `README.md` local; la précision augmente avec la profondeur. Audite et restructure la documentation du projet à chaque changement. La règle complète est dans [le guide du workspace](../docs/workspace-structure.md).

Les worktrees d’agents se trouvent dans `.worktrees/` et sont générés par l’orchestrateur. Les données de service, staging d’import, dépendances, caches et builds ne sont pas des dossiers source et ne reçoivent pas de README individuel; leur dossier propriétaire décrit leur cycle de vie.

Les projets eux-mêmes sont ignorés par le dépôt portable et conservent leur propre Git et leur propre remote.
