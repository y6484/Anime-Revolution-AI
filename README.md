# Anime Révolution AI — V3.1.0

Bot Telegram de création et de modification vidéo, conçu pour un petit hébergement (2 Go RAM).

## Fonctions présentes dans cette version
- Menu Telegram permanent.
- Importation de photos (jusqu'à 30 par projet, configurable) et de vidéos MP4/MOV/MKV/WebM.
- Analyse de photos avec Gemini (clé facultative).
- Narration française et choix de voix masculine/féminine (selon disponibilité des moteurs vocaux).
- Musique de fond.
- Montage photo/vidéo en MP4, export 720p par défaut et 1080p sélectionnable.
- Création d’un chapitre manga PDF : jusqu’à 30 images, couverture avec titre, une image par page, numérotation et envoi du PDF dans Telegram.
- Modification d'une vidéo : luminosité, contraste et saturation via /edit.
- Historique des exports avec SQLite.
- Une seule tâche de montage simultanée par utilisateur.
- Stockage des projets dans DATA_DIR.

## Limites prudentes pour KELVHOST 2 Go
Le montage utilise FFmpeg en preset ultrafast et une seule tâche simultanée. 720p est recommandé. La limite de 30 photos est configurable et ne garantit pas qu'un projet très lourd réussira : la taille des vidéos source et la durée influencent fortement la RAM, le CPU et le disque. Les vidéos longues ou volumineuses doivent être réduites avant importation.

## Variables d'environnement
- TELEGRAM_BOT_TOKEN : obligatoire.
- GEMINI_API_KEY : facultative, pour /ia.
- GEMINI_MODEL : facultative, défaut gemini-2.5-flash.
- DATA_DIR : dossier persistant, défaut ./data.
- MAX_PHOTOS : défaut 30.
- MAX_MEDIA_MB : défaut 45.
- DEFAULT_QUALITY : 720 ou 1080, défaut 720.
- TTS_VOICE_MALE : défaut fr-FR-HenriNeural.
- TTS_VOICE_FEMALE : défaut fr-FR-DeniseNeural.

Ne mets jamais de token ni de clé dans GitHub. Configure-les dans les variables secrètes de KELVHOST.

## Dépendances système
Python 3.11, FFmpeg et FFprobe. eSpeak NG est recommandé comme solution vocale de secours.

## Installation
```bash
pip install -r requirements.txt
python bot.py
```

## Commandes
/start, /aide, /texte, /ia, /creer, /edit, /pdf, /qualite, /voix, /musique, /medias, /projets, /reset, /version.

Pour créer un chapitre manga PDF :
1. Envoie les pages sous forme d’images, dans l’ordre de lecture (maximum 30).
2. Lance `/pdf` ou appuie sur « 📖 CRÉER MANGA PDF ».
3. Envoie le titre demandé. Le bot crée une couverture, place une image par page A4, numérote les pages et renvoie le PDF dans Telegram.

Cette fonction assemble les images fournies ; elle ne génère pas automatiquement de nouvelles planches ou bulles. Utilise uniquement des images originales ou autorisées.

Pour créer un chapitre manga PDF :
1. Envoie les pages sous forme d’images, dans l’ordre de lecture (maximum 30).
2. Lance `/pdf` ou appuie sur « 📖 CRÉER MANGA PDF ».
3. Envoie le titre demandé. Le bot crée une couverture, place une image par page A4, numérote les pages et renvoie le PDF dans Telegram.

Cette fonction assemble les images fournies ; elle ne génère pas automatiquement de nouvelles planches ou bulles. Utilise uniquement des images originales ou autorisées.

Pour /edit, envoie d'abord une vidéo puis :
```
/edit 0.05 1.1 1.0
```
Ordre des valeurs : luminosité (-0.5 à 0.5), contraste (0.5 à 2), saturation (0 à 2).

## Mises à jour sans remplacer manuellement les fichiers
Le bot ne peut pas remplacer de façon fiable le code qui exécute son propre processus. La solution recommandée est l'auto-déploiement du panneau KELVHOST depuis GitHub :
1. Configurer le dépôt GitHub comme source du serveur, branche main.
2. Activer l'option de synchronisation/auto-update du panneau si elle existe (dans certains panneaux basés sur Pterodactyl, variables possibles : AUTO_UPDATE=1 et GIT_ADDRESS ; les noms exacts dépendent de l'egg).
3. Conserver TELEGRAM_BOT_TOKEN et GEMINI_API_KEY dans les variables du panneau, jamais dans le dépôt.
4. Pour une mise à jour, pousser les changements sur main puis redémarrer le serveur depuis le panneau. Si le panneau récupère le dépôt au démarrage, il télécharge la nouvelle version sans remplacement manuel de ZIP.
5. Vérifier dans les paramètres KELVHOST la persistance du dossier DATA_DIR. Ne jamais placer les données utilisateurs dans un dossier temporaire.

L'activation initiale de l'auto-update peut nécessiter une configuration du panneau. Elle ne peut pas être activée à distance par le code du bot seul.

## Important
- Cette version n'a pas encore été exécutée sur KELVHOST : FFmpeg, ReportLab, mémoire disponible, accès Telegram et moteur vocal doivent être validés sur le serveur.
- La publication directe sur Facebook, YouTube, TikTok et Instagram n'est pas incluse : chaque plateforme exige ses propres API, autorisations et configuration.
- Utilise uniquement les images, vidéos et musiques que tu as le droit d'utiliser.
