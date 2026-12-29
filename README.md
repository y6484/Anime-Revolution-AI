# Anime Révolution AI — V5

Bot Telegram de narration manga/anime, création et modification vidéo, adapté avec prudence à un petit serveur (2 Go RAM).

## Parcours principal : images vers vidéo racontée

1. Envoie jusqu'à 30 images dans l'ordre de lecture.
2. Après 5 secondes sans nouvelle image, le bot lance automatiquement l'analyse visuelle via FreeModel (modèle vision) si configuré, sinon Gemini.
3. Le bot prépare une narration originale en français et l'affiche pour vérification.
4. Choisis **CRÉER LA VIDÉO** ou **MODIFIER LA NARRATION**.
5. Le bot génère une vidéo MP4 verticale avec mouvement léger des images, narration vocale, musique facultative et sous-titres français incrustés en bas de l'image.
6. La vidéo terminée est renvoyée dans Telegram.

Tu peux aussi lancer `/ia` manuellement. Configure `FREEMODEL_API_KEY` et un modèle compatible vision pour utiliser FreeModel ; à défaut, le bot peut utiliser `GEMINI_API_KEY`.

## Fonctions disponibles

- Menu Telegram permanent.
- Importation jusqu'à 30 photos par projet.
- Importation de vidéos MP4/MOV/MKV/WebM et de fichiers audio.
- Analyse des images dans leur ordre avec FreeModel en priorité ; Gemini est utilisé en secours uniquement si sa clé est configurée.
- Les images originales ne sont chargées et encodées pour Gemini que si FreeModel échoue, afin de réduire la mémoire consommée.
- Narration française modifiable.
- Choix de voix masculine ou féminine selon les moteurs vocaux disponibles.
- Création de vidéo MP4 avec narration et sous-titres incrustés en bas.
- Musique de fond facultative, mixée moins fort que la narration.
- Montage photo avec mouvement léger, transitions par assemblage et export vertical 720p par défaut, 30 images/seconde et assemblage sans transitions xfade pour limiter la RAM.
- Export 1080p sélectionnable, mais déconseillé sur un serveur de 2 Go.
- Studio de modification vidéo : luminosité, contraste, saturation, ralenti, accélération, rotation, format vertical, suppression du son et découpage.
- Historique des exports avec SQLite.
- Une seule tâche lourde à la fois par utilisateur.
- Données conservées dans `DATA_DIR`.

## Commandes

`/start`, `/aide`, `/id`, `/quota`, `/testvideo` (administrateur configuré uniquement), `/video`, `/analyse`, `/texte`, `/voix`, `/qualite`, `/musique`, `/animation`, `/manga`, `/continue`, `/series`, `/medias`, `/projets`, `/renvoyer`, `/reset`, `/supprimer_session`, `/promo`.

## Variables d'environnement

- `TELEGRAM_BOT_TOKEN` : obligatoire.
- `FREEMODEL_API_KEY` : clé secrète FreeModel (prioritaire pour l'analyse des images).
- `FREEMODEL_BASE_URL` : défaut `https://freemodel.in/v1`.
- `FREEMODEL_VISION_MODEL` : facultative ; si absente, le bot lit `/v1/models` et choisit automatiquement le modèle disponible le moins coûteux portant la capacité `vision`.
- `FREEMODEL_MODEL` : ancien alias facultatif pour l'identifiant du modèle.
- `GEMINI_API_KEY` : fournisseur de secours pour l'analyse principale et certaines fonctions V4/V5.
- `ENABLE_GEMINI_TTS` : défaut `false` en mode budget zéro ; passer à `true` uniquement si le compte dispose explicitement d'un quota TTS utilisable.
- `GEMINI_MODEL` : facultative, défaut `gemini-2.5-flash`.
- `DATA_DIR` : dossier de stockage persistant.
- `MAX_PHOTOS` : défaut 30.
- `MAX_MEDIA_MB` : défaut 45.
- `MAX_VIDEO_SECONDS` : durée maximale de narration/vidéo, défaut 600 secondes (10 minutes).
- `AUTO_ANALYSIS_DELAY` : délai d'attente après la dernière image, défaut 5 secondes.
- `DEFAULT_QUALITY` : 720 recommandé.
- `TTS_VOICE_MALE` : défaut `fr-FR-HenriNeural`.
- `TTS_VOICE_FEMALE` : défaut `fr-FR-DeniseNeural`.
- `DEFAULT_TTS_VOICE` : défaut `female`.
- `DAILY_VIDEO_LIMIT` : défaut 2 vidéos par utilisateur et par jour.
- `ADMIN_USER_IDS` : IDs Telegram d'administrateurs supplémentaires, séparés par des virgules. Le propriétaire du projet conserve l'accès administrateur par défaut ; utiliser `/id` pour récupérer l'ID d'un autre administrateur.

Ne mets jamais de token Telegram ni de clé Gemini dans GitHub. Configure-les uniquement dans les variables secrètes de KELVHOST. Si un token a déjà été partagé publiquement ou dans une conversation, révoque-le via BotFather et remplace-le.

## Dépendances

Python 3.11, FreeModel (facultatif), FFmpeg avec le filtre subtitles/libass, FFprobe, polices DejaVu et eSpeak NG en secours. Le Dockerfile installe FFmpeg, eSpeak NG et les polices DejaVu.

## Installation

```bash
pip install -r requirements.txt
python bot.py
```

## Limites connues et hébergement KELVHOST

- Le serveur indiqué dispose de 2 Go RAM et 5 à 10 Go de disque. 720p, une seule création à la fois et des vidéos sources courtes sont recommandés.
- 30 images est une limite logicielle, pas une garantie que toute séquence très lourde sera traitée rapidement.
- L'analyse FreeModel envoie les images au modèle vision choisi via l'API compatible OpenAI. Si `FREEMODEL_VISION_MODEL` est défini, le bot utilise directement cet identifiant sans exiger l'accès `models:read`; sinon, il découvre un modèle vision dans le catalogue. Gemini reste nécessaire pour les fonctions de génération d'illustrations des récapitulatifs de séries.
- La disponibilité des voix en ligne dépend de l'accès réseau. Les moteurs de secours peuvent produire une voix de qualité différente.
- Cette version doit encore être testée sur le serveur d'hébergement. Il faut encore vérifier les filtres FFmpeg/libass, les dépendances, les permissions de stockage et la génération vocale sur cet hébergement.
- La publication directe sur Facebook, YouTube, TikTok et Instagram n'est pas activée. Elle exige des API, autorisations et connexions de comptes distinctes.

## Mises à jour du bot sans remplacer les fichiers à la main

Le code ne peut pas remplacer de manière fiable le processus qui l'exécute. Pour mettre à jour sans renvoyer un ZIP à chaque fois, il faut configurer une seule fois le déploiement GitHub dans le panneau KELVHOST : dépôt `y6484/Anime-Revolution-AI`, branche `main`, récupération des changements au redémarrage si l'option est disponible. Garder les variables secrètes dans le panneau et le dossier `DATA_DIR` sur un stockage persistant.

Après cette configuration initiale, les changements poussés sur GitHub peuvent être récupérés au prochain redémarrage du serveur. Cette synchronisation n'est pas activée automatiquement par le code seul : les options exactes dépendent du panneau et de son système de démarrage.

## Sécurité des contenus

Utilise uniquement des images, vidéos et musiques que tu as le droit d'utiliser.

## V4 — Récapitulatifs multi-mangas
- Commandes `/manga Black Clover` et `/continue Black Clover`, ou demandes naturelles dans le chat.
- Génération d'un récit français et de quatre illustrations originales verticales par partie via Gemini.
- Progression indépendante par utilisateur et par manga : partie validée et checkpoint de continuité.
- La progression est enregistrée dans SQLite sous `DATA_DIR`; elle survit aux redémarrages si le volume de données de l'hébergeur est persistant.
- Le checkpoint est validé après l'export vidéo réussi; les vidéos trop volumineuses restent enregistrées sur le serveur.
- Modèle d'images par défaut : `gemini-3.1-flash-image`; configurable avec `GEMINI_IMAGE_MODEL`.
- La génération d'images peut consommer le quota ou la facturation de l'API Gemini. Quatre illustrations sont générées par partie.
- Les illustrations sont originales et ne reproduisent pas les pages ni les designs officiels des mangas.


## V5 — Qualité du récit et du montage
- Pour le parcours d'analyse des images, le modèle produit un segment par image, avec une cible de 18 à 28 mots par image. La génération par lots conserve l'ordre des images et le fil du récit.
- Pour le parcours de récapitulatif multi-séries, la narration est générée séparément avec une cible de 140 à 180 mots par partie et un checkpoint de continuité.
- Les sous-titres utilisent les repères de mots d'Edge TTS lorsqu'ils sont disponibles ; sinon, un minutage de secours est calculé à partir du texte.
- Le montage final est en 720×1280 à 30 i/s par défaut. L'encodage x264 est limité en threads et les séquences sont assemblées sans réencodage intermédiaire afin de réduire la charge mémoire.
- La durée maximale par défaut est de 10 minutes, configurable via `MAX_VIDEO_SECONDS`. Cette limite logicielle ne garantit pas qu'un hébergement limité en RAM puisse encoder une vidéo de cette durée ; un test réel sur le serveur reste nécessaire.
- Le projet reste en Python et conserve le stockage Supabase existant.


## V5.1 — Studio Animation 3D
- Commande `/animation` ou bouton `STUDIO ANIMATION 3D` dans le tableau de bord.
- L'utilisateur décrit une histoire originale en français ; le bot demande un clip 3D vertical de 15 secondes en 720p (9:16), avec audio généré par Gemini Omni.
- Génération via l'API Gemini Interactions (`gemini-omni-1.2-flash`) et enregistrement MP4 dans le dossier utilisateur ; copie de sortie vers Supabase si configuré.
- Le récap manga multi-séries, sa progression SQLite, les illustrations et le montage photo existants restent inchangés.
- La génération vidéo nécessite que la clé `GEMINI_API_KEY` ait accès au modèle vidéo et aux quotas correspondants. Elle peut être soumise aux limites et à la facturation du compte Google ; le code ne garantit pas un accès gratuit.
- Un clip 3D généré est limité à environ 15 secondes par demande. Les clips peuvent être rejetés ou indisponibles selon l'accès au modèle, les quotas et les filtres de contenu.
- La génération consomme le service distant ; le serveur 2 Go ne fait que recevoir, enregistrer et envoyer le MP4. Un test réel sur l'hébergement reste nécessaire.


## Catalogue V4 — recherche de mangas et manhwas

Le bouton **🔎 CATALOGUE MANGA** et les commandes `/catalogue <titre>`, `/ajouter 1` et `/favoris` permettent de rechercher des œuvres dans AniList et de conserver des favoris par utilisateur.

Le catalogue classe les œuvres par origine lorsqu'elle est connue et affiche une fiche de métadonnées. Il propose aussi des liens de recherche vers les plateformes officielles MANGA Plus, WEBTOON et Tapas.

**Limites à connaître :**
- AniList est ici une source de métadonnées, pas une bibliothèque de chapitres.
- La présence d'un manga dans les résultats ne signifie pas que ses chapitres sont disponibles au Mali, en français ou gratuitement.
- Les plateformes officielles sont ouvertes via leurs propres pages. Cette version ne télécharge pas les pages de chapitres et ne contourne aucune connexion, restriction ou protection.
- Les favoris sont stockés dans la base SQLite située sous `DATA_DIR`.
- La progression actuelle du moteur de récapitulatif et les fichiers `series_engine.py` / `video_engine.py` ne sont pas modifiés par le catalogue.

Cette première livraison active la recherche de métadonnées et les liens officiels. L'import automatique de chapitres n'est possible que pour une plateforme offrant une API documentée et un droit d'accès explicite ; aucun connecteur de téléchargement de chapitres n'est activé dans cette version.


## Mini Storm AI Studio — mode gratuit

Le studio conserve les moteurs existants et ajoute une direction de caméra déterministe par scène :
- les scènes calmes ou de dialogue peuvent rester presque fixes ;
- les scènes de découverte utilisent un léger recul ;
- les scènes d'action utilisent un léger rapprochement ;
- aucun mouvement aléatoire, tremblement ou déplacement brusque n'est ajouté.

Le choix est déduit du segment de narration associé à chaque image. Il s'agit de mouvements de caméra FFmpeg, pas d'une génération vidéo IA de personnages. Cette approche fonctionne sans abonnement ni appel API supplémentaire et reste adaptée à un hébergement limité.

Avant le montage, un contrôle de narration bloque les descriptions physiques génériques courantes (par exemple « le garçon aux cheveux noirs ») afin de demander une correction avant de produire la vidéo.

En mode budget zéro, Gemini TTS est désactivé par défaut (ENABLE_GEMINI_TTS=false). Le bot essaie ensuite Edge TTS, gTTS puis eSpeak NG hors ligne. Les voix et leur disponibilité dépendent des services accessibles depuis l'hébergement ; gTTS ne garantit pas le genre de voix. Gemini TTS peut être réactivé explicitement si le compte dispose d'un quota adapté.

Les étapes de montage, le format 9:16, la résolution choisie, le mixage audio et le contrôle MP4 existants sont conservés. Aucune clé API supplémentaire n'est requise pour ces nouveaux contrôles.


## Quota et test administrateur
- La limite publique reste de 2 vidéos par utilisateur et par jour.
- Les contrôles de quota du parcours vidéo, du rendu final et des récapitulatifs de séries sont centralisés.
- Envoyer `/id`, puis ajouter l'identifiant obtenu dans la variable secrète `ADMIN_USER_IDS` de Bot-Hosting.
- L'administrateur peut envoyer des images puis lancer `/testvideo` : un seul rendu de test est autorisé pendant 15 minutes, sans consommer le quota quotidien.
- Le verrou global d'une seule tâche à la fois et les contrôles de qualité restent actifs. Sans `ADMIN_USER_IDS`, `/testvideo` est inaccessible.
