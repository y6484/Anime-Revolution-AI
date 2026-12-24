# Anime Révolution V4 — Architecture du catalogue officiel

## Décision produit

- Catalogue recherché : mangas japonais, manhwas coréens et webtoons, sans liste fermée de titres.
- Politique de contenu : sources officielles uniquement pour les chapitres et médias récupérés automatiquement.
- Le catalogue peut afficher des œuvres même lorsqu'aucun chapitre lisible n'est accessible dans la région ou via une API autorisée.
- Le moteur de récapitulatif existant (`series_engine.py` et `video_engine.py`) ne doit pas être modifié pour cette évolution.

## Limite importante : catalogue universel ≠ accès universel aux chapitres

Aucun service unique ne donne légalement accès à tous les mangas et manhwas. « Tous » signifie ici : rechercher le plus grand catalogue de métadonnées que les fournisseurs autorisent, puis indiquer les chapitres réellement accessibles par les plateformes officielles. Les droits, langues, dates de publication et disponibilités peuvent varier selon le pays (dont le Mali).

Ne jamais contourner une connexion, un paywall, une restriction géographique, une protection technique ou les conditions d'utilisation. Ne pas aspirer les pages web ni télécharger les images de chapitres sans autorisation explicite.

## Architecture logique

```text
Telegram UI
  └── CatalogueService
       ├── Metadata providers (titres, synopsis, couvertures, genres)
       ├── OfficialSourceRegistry
       │    ├── disponibilité par pays/langue
       │    ├── lien de lecture officiel
       │    └── capacités API autorisées
       ├── ChapterAvailabilityService
       └── UserSeriesRepository (progression propre à chaque utilisateur)
                |
                v
       AuthorizedMediaAdapter (seulement si accès/API/licence autorisés)
                |
                v
       Adaptateur d'entrée isolé
                |
                v
       series_engine.py (inchangé)
                |
                v
       video_engine.py (inchangé)
```

## Fournisseurs et règles d'intégration

### Métadonnées

Un fournisseur de métadonnées peut servir à découvrir des titres, alias, formats, genres, synopsis et identifiants externes. AniList GraphQL peut être évalué comme index de métadonnées sous réserve de ses conditions et limites. Les métadonnées ne donnent aucun droit de reproduire les pages ou les couvertures : conserver l'attribution et les URLs sources, respecter les règles de cache et ne pas supposer qu'un résultat est une source de lecture officielle.

### Chapitres et médias

Chaque plateforme doit avoir un connecteur distinct, activé uniquement si elle fournit une API/documentation publique autorisant cet usage ou si Anime Révolution obtient un accord/une clé partenaire. Exemples de plateformes à étudier individuellement : MANGA Plus, WEBTOON et Tapas. Leur présence dans cette liste ne signifie pas qu'une API de téléchargement des pages est disponible.

Si aucun accès média autorisé n'existe :
- afficher le titre et les informations autorisées ;
- afficher le lien officiel de lecture lorsqu'il est connu ;
- afficher « Lecture externe — aucun média récupérable par le bot » ;
- ne pas prétendre que le chapitre a été téléchargé ou récapitulé.

Les liens, tarifs, langues, disponibilité régionale et règles d'accès doivent être vérifiés à l'exécution auprès de la source officielle.

## Modules proposés (nouveaux fichiers isolés)

- `catalogue/models.py` : modèles normalisés `Work`, `Chapter`, `SourceAvailability`.
- `catalogue/providers/base.py` : interface commune des fournisseurs.
- `catalogue/providers/anilist.py` : recherche et métadonnées, si les conditions d'utilisation le permettent.
- `catalogue/providers/official_sources.py` : registre des plateformes et liens officiels vérifiés.
- `catalogue/service.py` : recherche fédérée, dédoublonnage par identifiant externe et classement.
- `catalogue/availability.py` : vérification de disponibilité sans contourner les restrictions.
- `catalogue/media_adapter.py` : transfert temporaire vers le format d'entrée du moteur uniquement pour les médias expressément autorisés.
- `catalogue/repository.py` : stockage des favoris, sources et progression.
- `catalogue/telegram_ui.py` : écrans Telegram de recherche, fiche œuvre, chapitres et lien officiel.
- `migrations/001_catalogue.sql` : tables additionnelles indépendantes.

Ces noms sont une proposition d'organisation ; aucun de ces modules n'est déclaré implémenté par ce document.

## Schéma de données proposé

### works
- `id` : identifiant interne UUID.
- `canonical_title`, `aliases`, `media_type` (manga/manhwa/webtoon).
- `synopsis`, `genres`, `cover_url` (uniquement si leur réutilisation est autorisée).
- `metadata_provider`, `external_id`, `source_url`, `updated_at`.

### official_sources
- `id`, `work_id`, `platform`, `official_url`.
- `country_code`, `language`, `availability_status`.
- `access_mode` (external_link / documented_api / partner_api).
- `last_checked_at`, `terms_reviewed_at`.

### user_series_progress
- `user_id`, `work_id`, `last_completed_chapter`, `last_completed_part`.
- `checkpoint`, `updated_at`.
- Clé unique : (`user_id`, `work_id`).

### recap_jobs
- `id`, `user_id`, `work_id`, `chapter_ref`, `status`, `error_code`, `created_at`.
- Ne stocker aucun fichier de chapitre protégé sans droit explicite.

La progression existante dans `series_engine.py` est actuellement SQLite et basée sur le titre. La migration doit être progressive : ne pas supprimer ni réinitialiser `manga_series`. Prévoir une correspondance titre/clé vers `work_id`, puis une migration vérifiée et réversible. Ne pas déplacer la progression avant sauvegarde.

## Parcours Telegram cible

1. L'utilisateur choisit « Rechercher un manga » ou écrit `/catalogue Black Clover`.
2. Le bot renvoie les correspondances avec type, synopsis court et fournisseur de métadonnées.
3. L'utilisateur ouvre une fiche œuvre.
4. Le bot présente les plateformes officielles, langues et disponibilités connues ; si aucune disponibilité ne peut être confirmée, il le dit.
5. Si un connecteur autorisé expose les médias du chapitre, le bot vérifie l'accès, la licence et les limites avant toute récupération.
6. Les médias autorisés sont transmis à l'adaptateur d'entrée, qui appelle le moteur existant sans le modifier.
7. Le checkpoint n'est validé qu'après réussite complète de l'export vidéo, comme dans le flux actuel.
8. En cas d'absence d'accès média, le bot fournit le lien officiel et conserve la progression sans inventer un récap.

Commandes envisagées : `/catalogue <titre>`, `/fiche <id>`, `/sources <id>`, `/mes_series`. Elles ne doivent pas entrer en conflit avec les commandes actuelles.

## Contraintes d'hébergement (2 Go RAM)

- Recherche réseau asynchrone ou exécutée dans un thread ; timeout court et reprise limitée.
- Cache de métadonnées léger avec TTL et respect des règles du fournisseur.
- Une seule tâche vidéo lourde à la fois ; ne jamais charger un chapitre complet en mémoire.
- Téléchargement en flux uniquement lorsque la source autorise explicitement le téléchargement.
- Fichiers temporaires supprimés après traitement, sauf conservation autorisée.
- Supabase peut conserver les métadonnées et médias autorisés ; bucket privé, clés uniquement côté serveur.
- Aucun secret/API key dans GitHub. Prévoir des variables d'environnement dédiées aux connecteurs qui en exigent.

## Plan de réalisation sécurisé

### Phase 1 — Catalogue sans médias
Créer la recherche de métadonnées, les fiches œuvres, les alias, le dédoublonnage et les liens officiels. Aucun téléchargement de pages. Vérifier les quotas, conditions d'utilisation, attribution et disponibilité au Mali.

### Phase 2 — Connecteurs officiels
Évaluer chaque plateforme une par une. N'implémenter que les endpoints documentés et autorisés. À défaut, rester sur un lien externe officiel. Ne jamais scraper une interface de lecture.

### Phase 3 — Adaptateur vers le récap existant
Créer un adaptateur séparé qui fournit au moteur existant les médias expressément autorisés. Aucun changement à `series_engine.py`, `video_engine.py` ou aux fonctions de narration/montage. Si le format d'entrée existant ne convient pas, adapter uniquement la couche catalogue.

### Phase 4 — Progression et reprise
Relier les œuvres aux séries existantes sans perte de données. Tester plusieurs séries pour un même utilisateur, plusieurs utilisateurs, redémarrage du bot et reprise après échec.

### Phase 5 — Déploiement progressif
Activer d'abord le catalogue en lecture seule, puis un connecteur officiel à la fois. Faire les tests sur un environnement de préproduction avant le Pull sur le serveur principal.

## Tests d'acceptation obligatoires

- Recherche de Black Clover, Solo Leveling et titres moins connus ; afficher clairement zéro résultat si aucun fournisseur ne le connaît.
- Les résultats de métadonnées ne sont jamais présentés comme des chapitres téléchargeables.
- Une source sans API autorisée n'entraîne aucune tentative de téléchargement.
- La disponibilité régionale inconnue est affichée comme inconnue, jamais comme disponible.
- Les erreurs/quotas d'un fournisseur n'empêchent pas les autres fournisseurs de répondre.
- Les progressions de deux mangas restent indépendantes.
- Les tables et fichiers de progression actuels sont préservés.
- Tests de non-régression du récap existant : import d'images, analyse, narration, vidéo, sous-titres et export.
- Aucun changement à `series_engine.py` ni `video_engine.py` dans les commits de cette fonctionnalité.

## Critère de livraison

La V4 catalogue est prête seulement quand la recherche et les liens officiels fonctionnent, les connecteurs ont une base légale/technique vérifiée, les données de progression sont préservées et les tests de non-régression passent. La présence d'un titre dans le catalogue ne garantit jamais que ses chapitres soient accessibles automatiquement.
