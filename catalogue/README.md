# Catalogue Anime Révolution

Cette première version est un **catalogue de métadonnées**, pas un agrégateur de scans.

- Recherche de titres manga/manhwa via AniList GraphQL.
- Sauvegarde des favoris dans la base SQLite existante.
- Liens de recherche vers les plateformes officielles MANGA Plus, WEBTOON et Tapas.
- Aucun scraping de lecteur, contournement de paywall ou téléchargement automatique de pages.
- Les liens de plateformes sont des portes d'entrée : la présence et la disponibilité d'un titre doivent être vérifiées sur le site officiel.
- AniList fournit des métadonnées et n'accorde pas les droits de reproduction des pages/couvertures.

Commandes Telegram :
- \`/catalogue <titre>\`
- \`/favoris\`
- \`/ajouter <numéro résultat>\` (conserve les résultats de la recherche en mémoire de conversation)

Le catalogue utilise uniquement la bibliothèque standard Python. Aucun paquet supplémentaire requis.
