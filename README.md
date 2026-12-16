# Anime Révolution AI — Version 2

Bot Telegram de création de vidéos verticales à partir d'images et d'une narration française.

## Fonctions
1. Réception de 1 à 8 images.
2. Narration française saisie avec `/texte`, ou proposition de narration par IA avec `/ia`.
3. Sous-titres français incrustés automatiquement.
4. Musique de fond facultative : envoyer un fichier audio MP3, M4A, WAV ou OGG (15 Mo maximum). Le volume est mélangé doucement avec la narration.
5. Montage vertical 1080 × 1920 avec mouvement de caméra.
6. Menu interactif avec boutons pour l'IA, la narration, la musique, la création et la réinitialisation.

## Configuration
Variables d'environnement :
- `TELEGRAM_BOT_TOKEN` : obligatoire, token du bot Telegram.
- `GEMINI_API_KEY` : facultative, nécessaire pour la commande IA `/ia`. Créer une clé dans Google AI Studio et l'ajouter comme variable secrète chez l'hébergeur.
- `GEMINI_MODEL` : facultative, modèle Gemini à utiliser. Valeur par défaut : `gemini-2.5-flash`.
- `TTS_VOICE` : facultative, voix Edge TTS. Valeur par défaut : `fr-FR-HenriNeural`.

Ne publie jamais les tokens ou clés API dans le dépôt ou dans une conversation. Configure-les comme variables secrètes sur l'hébergeur.

## Installation et démarrage
Dépendances système : Python 3.11+, FFmpeg, FFprobe, espeak-ng et polices DejaVu.

```bash
pip install -r requirements.txt
python bot.py
```

## Utilisation
1. Envoyer `/start` au bot.
2. Envoyer jusqu'à 8 images.
3. Envoyer `/texte` puis la narration, ou utiliser le bouton IA après avoir configuré `GEMINI_API_KEY`.
4. Facultatif : envoyer un fichier audio comme musique de fond.
5. Appuyer sur « Créer la vidéo » ou envoyer `/creer`.

La narration IA est facultative : le bot continue de fonctionner avec une narration saisie manuellement même sans clé Gemini. Les sessions et médias sont conservés en mémoire et dans le dossier temporaire du serveur pendant l'exécution ; une réinitialisation efface les médias de la session.

Utilise uniquement des images, musiques et sons que tu as le droit de partager. Vérifie et relis toute narration générée par IA avant publication.
