# Configuration — Anime Révolution Promo AI

La promotion automatique publie **au maximum une publication par jour** sur la Page Facebook Anime Révolution. Elle ne publie pas dans des groupes, ne contacte pas d'inconnus et n'envoie pas de messages privés.

## Variables privées à ajouter dans l'hébergement

- `PROMO_PAGE_ID=61598014620363`
- `PROMO_PAGE_URL=https://www.facebook.com/profile.php?id=61598014620363`
- `PROMO_PAGE_ACCESS_TOKEN=<jeton d'accès de la Page>`
- `PROMO_POST_HOUR=18`
- `PROMO_TIMEZONE=Europe/Berlin`
- `META_GRAPH_VERSION=v27.0`

Ne jamais placer le jeton dans GitHub, dans un message Telegram ou dans le code. Ajoute-le uniquement dans les variables d'environnement privées de l'hébergement.

## Connexion Meta

L'application Meta doit obtenir un jeton d'accès de Page avec les autorisations nécessaires pour publier sur une Page que tu gères, notamment `pages_manage_posts`, ainsi que les permissions de lecture de Page demandées par le flux Meta. Le compte qui autorise l'application doit disposer de la tâche de création de contenu sur cette Page. Selon le mode de l'application, Meta peut exiger une vérification ou une validation avant que d'autres personnes puissent l'utiliser.

Référence officielle : https://developers.facebook.com/docs/graph-api/reference/page/feed/

Après avoir ajouté le jeton dans les variables privées, redémarre le bot. Le bouton **PROMOUVOIR MA PAGE** affichera l'état de la configuration. Si le jeton manque, aucune publication automatique ne sera tentée.
