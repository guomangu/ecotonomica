# Audit — arrêt des agents après redémarrage de ChatGPT

## Constat

Le 13 décembre 2026, vers 00:53 (heure locale), l’ancien scope systemd de ChatGPT s’est terminé et un nouveau scope a démarré. Le journal de l’ancien scope indique `Result=success`; il ne contient ni code de crash exploitable ni signal fatal. `coredumpctl` ne trouve aucun dump, le journal noyau ne rapporte pas d’OOM, et `~/.config/Codex/Crash Reports` ne contient aucun rapport de crash. Une erreur de rendu `ResizeObserver loop completed with undelivered notifications` apparaît vers 00:45, sans lien démontré avec le redémarrage. **La cause profonde du crash de l’application reste donc inconnue avec les traces disponibles.**

La cause de l’arrêt des sous-agents est identifiable : en mode visible, Codex et ses processus enfants s’exécutent dans le scope systemd de l’application ChatGPT. La fermeture de ce scope arrête aussi ces processus. Au moment du diagnostic, le service indépendant `codex-swarm-guuu.service` était inactif et désactivé; sa dernière exécution s’était arrêtée volontairement par `SIGTERM` le 12 décembre à 17:08. `Linger=yes` était déjà actif, mais il ne maintient pas un service qui a été arrêté et désactivé. Il n’existait donc aucun superviseur indépendant pour reprendre ces cycles.

## Fiabilisations

- Après la fin du cycle visible en cours, lancer le démon systemd utilisateur sans échéance pour `guuu`. `Restart=on-failure`, l’activation au démarrage, `Linger=yes` et l’inhibition de veille gardent ce processus hors du cycle de vie de l’application ChatGPT.
- Ne jamais faire tourner le démon et l’orchestration visible en même temps pour le même projet. ChatGPT peut consulter l’instantané persistant avec `get_swarm_status` et `get_swarm_activity`; les enfants CLI détachés ne deviennent pas des sous-agents natifs du panneau ChatGPT.
- `get_swarm_status` traitait à tort un PID historique comme une interruption même quand la base enregistrait déjà un arrêt volontaire. Il respecte désormais l’état terminal enregistré et signale aussi si l’unité systemd est désactivée. Une régression couvre ce cas.
- Le serveur MCP pouvait démarrer sans `XDG_RUNTIME_DIR` ni `DBUS_SESSION_BUS_ADDRESS`; `systemctl --user` échouait alors malgré un bus utilisateur disponible. Le lanceur déduit maintenant ces deux valeurs depuis `/run/user/<uid>/bus` quand elles manquent, et la commande MCP les prépare aussi au démarrage. La régression simulée et l’essai de la commande TOML avec un environnement vidé passent.
- Le CLI média reçoit aussi une régression pour un second `Ctrl-C` pendant la confirmation de l’arrêt du scope : le verrou doit rester détenu jusqu’à confirmation de l’inactivité. Le plafond média configuré reste à 30 %.

## Limites de l’enquête

Les journaux locaux permettent de relier la fin du scope à l’arrêt des processus enfants, mais pas de déterminer pourquoi l’application ChatGPT a redémarré. Aucun dump, rapport Crashpad, événement OOM ou trace de crash exploitable n’était disponible. Les autres installations de développement ont été inspectées en lecture seule; aucune n’a été modifiée dans cet audit.

## État de la mise en service

Après redémarrage de l’ordinateur, le serveur MCP a chargé la configuration D-Bus corrigée. Le prompt du cycle détaché précise maintenant de ne pas confondre une session ChatGPT ouverte avec une demande d’arrêt. Les tentatives précédentes recevaient `SIGTERM` après 13 à 16 secondes; la surveillance n’a pas identifié l’émetteur, donc l’ambiguïté du prompt est une cause probable, pas une attribution certaine.

Le démarrage qui a suivi est resté actif plus de deux minutes : unité systemd activée, `Linger=yes`, inhibiteur de veille présent, processus dans son cgroup de service séparé et zéro redémarrage systemd au contrôle. Le cycle Codex était encore en cours, sans sous-agents observés. Une mesure instantanée du processus Codex indiquait environ 400 Mio de RAM et 1–2 % CPU. Le service est confirmé actif au moment de ce contrôle; cela ne constitue pas une garantie de disponibilité permanente.
