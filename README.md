# Anime Révolution AI

Premier MVP du bot Telegram de création de vidéos manga recap.

## Fonctionnement de cette première version
1. Envoyer jusqu'à 8 images dans Telegram.
2. Envoyer `/texte` puis une narration française originale.
3. Envoyer `/creer` pour produire une vidéo verticale MP4 avec mouvements de caméra et voix française.

Cette version assemble les images et lit la narration fournie. Elle n'analyse pas encore automatiquement les images avec une IA et n'ajoute pas encore de sous-titres synchronisés. Ces fonctions viendront dans une étape suivante.

## Configuration
Variable d'environnement obligatoire :
- `TELEGRAM_BOT_TOKEN` : token du bot Telegram.
- `ADMIN_IDS` : identifiants Telegram numériques des administrateurs, séparés par des virgules (ex. `123456789,987654321`). Pour connaître ton identifiant, envoie `/id` au bot.

Dépendances système : Python 3.11+ et FFmpeg.

## Lancement
```bash
pip install -r requirements.txt
python bot.py
```

Ne publie jamais le token Telegram dans le dépôt ou dans une conversation. Configure-le comme variable secrète sur l'hébergeur.

Utilise uniquement des images que tu as le droit de partager et ajoute une narration/ analyse originale.


## Menu ADMIN

Après avoir configuré `ADMIN_IDS` dans les variables d'environnement du serveur, redémarre le bot puis envoie `/admin` depuis le compte administrateur.

Le menu permet de consulter l'état du processus, activer/désactiver le mode maintenance, consulter les journaux récents en mémoire et redémarrer le processus (avec confirmation). Le bouton de mise à jour explique la procédure de redéploiement : la mise à jour automatique dépend de l'API de l'hébergeur et n'est pas activée sans configuration sécurisée.

Le mode maintenance et les journaux sont conservés en mémoire : ils sont réinitialisés au redémarrage. Ne place jamais le token Telegram dans le code ou dans le dépôt.
