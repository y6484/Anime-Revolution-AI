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

Dépendances système : Python 3.11+ et FFmpeg.

## Lancement
```bash
pip install -r requirements.txt
python bot.py
```

Ne publie jamais le token Telegram dans le dépôt ou dans une conversation. Configure-le comme variable secrète sur l'hébergeur.

Utilise uniquement des images que tu as le droit de partager et ajoute une narration/ analyse originale.
