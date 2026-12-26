# Métadonnées et continuité du visionnage

## Configuration

Chaque bibliothèque définit **une seule langue de métadonnées** (`fr-FR` initialement) et l'activation éventuelle de l'export NFO. Les préférences audio/sous-titres du lecteur restent indépendantes. Un changement de langue relance l'enrichissement sans enlever les verrous administrateur.

TMDB fonctionne dès l’installation avec le jeton de lecture fourni par Ferelix. Aucune clé n’est à saisir. Pour remplacer cet identifiant partagé, configurer l’environnement du serveur puis redémarrer. Une valeur vide de `FERELIX_TMDB_TOKEN` conserve le jeton intégré.

Le jeton intégré est public dans les distributions et dépend du compte TMDB qui l’a enregistré. Son enregistrement doit correspondre à Ferelix avant publication. Les conditions TMDB imposent une attribution et un accord adapté en cas d’usage commercial (https://developer.themoviedb.org/docs/faq).

Surcharges facultatives :

```dotenv
FERELIX_TMDB_TOKEN=<API Read Access Token ou clé API v3 TMDB>
FERELIX_METADATA_DIR=/config/metadata
```

En développement, le répertoire par défaut est `server/metadata`. Dans Docker, `/config/metadata` doit être conservé avec le volume `/config`. Sauvegarder **la base SQLite et ce répertoire**. Les secrets fournisseurs ne sont jamais renvoyés au navigateur. Le tableau de bord indique quels fournisseurs sont configurés et expose les tâches en attente, terminées, en erreur ou à identifier.

TMDB fournit les films, séries, saisons, épisodes et collections explicites. Le scan donne priorité au format S02E03 et reconnaît aussi les numéros absolus comme « Série - 013 ». Ces épisodes restent directement sous la série. Ferelix utilise une saison régulière unique ou un groupe absolu TMDB non ambigu pour enrichir les épisodes. Un numéro manquant interrompt la lecture automatique. Une correspondance ambiguë ne déclenche pas d'association automatique. L'éditeur permet de choisir une identité fournisseur ou d'associer un fichier d'épisode non identifié à un épisode existant du catalogue.

Pour les films et séries, une année entre parenthèses ou crochets reste une date explicite. Face à un nombre ambigu, le scan compare le titre complet (`Paris Police 1900`) avec le titre raccourci et son année supposée (`Paris Police`, 1900). Les homonymes sans preuve suffisante restent à identifier. Le prochain scan réessaie les fiches en attente d’identification, sauf si elles ont été dissociées ou si leur identité est verrouillée.

Dans l’éditeur, si la recherche filtrée par année ne donne aucun résultat, Ferelix relance la recherche une fois sans cette restriction et le signale dans les résultats. Le choix reste manuel.

### Sources facultatives et correspondance des saisons

Dans **Administration → Général → Sources d’identification**, saisir l’adresse et la clé API de Sonarr ou Radarr. Pour une bibliothèque vue sous `/media/TV Shows` par Ferelix et `/shares/media/TV Shows` par Sonarr, indiquer ces deux racines dans cet ordre. Chaque service accepte une paire de racines absolues de type Unix. Ferelix ne contacte le service que lors d’une identification sans identifiant prioritaire. Les films placés directement à la racine restent identifiés par leur nom.

Ferelix lit les catalogues via des requêtes GET sur les API v3. Les redirections sont refusées. Utiliser HTTPS ou un réseau privé de confiance. Les clés sont enregistrées côté serveur dans `.sonarr.json` et `.radarr.json` sous `FERELIX_METADATA_DIR`, avec des permissions limitées au propriétaire. Protéger ce répertoire et ses sauvegardes. Une clé vide conserve la valeur existante pour la même adresse. **Retirer** supprime le réglage sans modifier les associations du catalogue.

Les chemins de dossiers doivent coïncider exactement après traduction de la racine. Le cache en mémoire dure cinq minutes. En cas d’indisponibilité, Ferelix reprend la recherche autonome et attend trente secondes avant de réessayer la source. Des identifiants contradictoires imposent une vérification manuelle. Relancer un scan pour reprendre les titres non identifiés après configuration.

Si la numérotation dépasse le catalogue TMDB, Ferelix compare les ordres alternatifs, saison par saison. Plusieurs éditions de langue différente qui donnent la même suite d’identifiants comptent pour une seule possibilité. Les fichiers doubles conservent leurs deux positions et ne sont pas évalués comme deux épisodes de la durée du fichier. En cas d’ambiguïté, la série conserve sa fiche et l’éditeur affiche le motif de vérification. Les fichiers ne sont ni renommés ni déplacés.

Pour une anthologie, ouvrir **Associer par saison** dans la fenêtre de correspondance de la série. Renseigner une ligne par saison locale avec l’identifiant numérique de la série TMDB et son numéro de saison source. Par exemple, la saison locale 2 de *This Is England* peut reprendre la saison 1 de *This Is England ’88* (42174). Seules les saisons renseignées sont actualisées. Une saison qui mélange plusieurs œuvres doit d’abord être vérifiée à la source. Supprimer toutes les lignes et enregistrer réactive la recherche automatique. Les identifiants d’épisodes existants incompatibles restent protégés.

Les IDs IMDb explicites dans les noms/NFO sont résolus par identifiant via TMDB. Une absence de correspondance ou une contradiction exige une identification manuelle, sans repli silencieux vers un titre ressemblant.

Les NFO externes sont lus à côté des médias (`movie.nfo`, nom du fichier `.nfo`, `tvshow.nfo`, `season.nfo`). L'export est désactivé par défaut ; l'activer autorise les écritures de NFO à côté des fichiers. Les exports Ferelix inchangés sont reconnus par leur empreinte pour ne pas remplacer ensuite des métadonnées fournisseur plus récentes par leurs propres anciennes valeurs. Une modification extérieure du NFO le rend à nouveau prioritaire. Les images sont validées puis écrites atomiquement en local.

## Modèle et invariants

- `MediaItem` représente une œuvre : film, série, saison, épisode ou collection. Les textes structurés, identifiants, provenance, verrous, révision et empreinte sont persistants.
- `MediaItemFile` associe les œuvres à leurs fichiers physiques. Les identifiants et routes de lecture historiques restent inchangés.
- `UserItemState` porte le statut vu par utilisateur et par œuvre. `MediaView` garde une position physique par utilisateur et fichier, jamais convertie entre éditions.
- `first_available_at` conserve la première disponibilité de l'œuvre. Une seconde édition, un rescan ou une correction de synopsis ne modifie pas cette date.
- La suppression d'un fichier n'efface pas l'œuvre ni son historique utilisateur. Une bibliothèque imbriquée supprimée n'empêche pas l'accès via une bibliothèque parente encore active.

Les fichiers existants sont rattachés progressivement par le worker, par lots de 100, toutes les 15 secondes. Le choix du propriétaire utilise la bibliothèque la plus précise. Un nom explicite avec un ID fournisseur prime sur le titre ; des IDs contradictoires ne sont pas fusionnés. Les noms ou plages d'épisodes ambigus créent un élément à identifier, sans bloquer les lots suivants. Les dates originales des fichiers servent à initialiser la disponibilité ; l'import ne transforme pas tout le catalogue historique en nouveauté.

Le fournisseur importe le détail de **chaque saison**, y compris les épisodes sans fichier. La fiche distingue disponible, manquant, à venir et informations incomplètes. Un échec de récupération est visible ; il bloque l'enchaînement lorsque l'ordre complet ne peut pas être établi. Les spéciaux restent séparés de la continuité principale.

Les cartes utilisent une projection légère, sans synopsis ni distributions complètes. L'empreinte SHA-256 porte sur les champs éditoriaux effectifs et la langue ; l'historique utilisateur et les positions n'y participent pas. Aucun LLM ni index vectoriel n'est créé.

## Enrichissement et édition

Les fournisseurs produisent des propositions, puis un service de fusion applique celles-ci sous contrôle de révision et de génération. Le téléchargement se fait **hors transaction SQL**. Une réponse reçue après une modification administrateur ne peut pas écraser cette modification.

Modifier un champ verrouille ce champ, y compris une valeur vide. Les illustrations ont leurs propres verrous. Le verrou global d'une série/collection protège ses champs et images ; l'inventaire des enfants peut toujours s'enrichir. Le verrou explicite `order` suspend les changements structurels.

Les tâches sont persistantes, dédupliquées par œuvre/génération, avec bail et reprise après erreur. Les réponses TMDB sont réutilisées pendant un jour, jusqu’à 30 jours pour les anciennes saisons. Les actualisations manuelles interrogent directement TMDB. Les exports admin utilisent des tâches sans appels fournisseurs. Quatre tâches peuvent récupérer des œuvres indépendantes en parallèle. Les fusions sont sérialisées. Voir [le fonctionnement du catalogue](catalogue-performance.md). Une illustration inaccessible conserve les textes reçus, indique un résultat partiel et sera réessayée.

Les racines sont rafraîchies périodiquement pour découvrir de nouvelles saisons ou de nouveaux films d'une collection. Le service fonctionne avec **un seul worker API**, comme le scanner et le transcodeur existants.

## Visionnage

Les réglages administrateur sont : seuil vu de **90 %** et conservation dans « À suivre » de **90 jours**. `0` désactive cette expiration. Le calcul du seuil est centralisé côté serveur ; une durée inconnue ne permet pas de marquer automatiquement vu. L'ancienne exception « dernière minute » est supprimée. Modifier le seuil agit sur les prochains événements, sans retirer les coches existantes ni recalculer la reprise à la lecture du catalogue.

Les actions « vu/non vu » sont disponibles dans les menus des cartes et les fiches. Pour une saison/série, une prévisualisation indique le nombre d'épisodes concernés ; un jeton de révision protège la confirmation contre une modification simultanée du catalogue ou des états. Seuls les épisodes actuellement connus, hors épisodes explicitement futurs, sont concernés.

« Vu » retire la reprise sans fabriquer de position ni incrémenter le compteur de lectures. « Non vu » remet les reprises de l'œuvre à zéro. Une relecture peut figurer dans « Reprendre » en gardant sa coche. Chaque nouvelle session capture une nouvelle révision ; les heartbeats et fermetures d'anciennes sessions peuvent poursuivre leur suivi technique, mais ne peuvent plus réécrire l'intention utilisateur récente.

## Reprendre, À suivre et lecteur

« Reprendre » contient les positions réellement commencées et non terminées, sur le fichier effectivement utilisé. Ces positions n'expirent pas. « À suivre » part du dernier épisode principal ou film vu par le compte et propose le premier titre non vu qui vient après lui. Les épisodes suivent l’ordre des saisons et les films d’une collection suivent leur date de sortie. Quand plusieurs titres sont marqués vus ensemble, le dernier dans cet ordre sert de point de départ. Après le dernier titre, la rangée ne revient jamais aux épisodes ou films antérieurs laissés non vus. Un ensemble avec une reprise active n'a pas de proposition supplémentaire.

Sur l’accueil Web et Android, les cartes restent verticales. Un épisode reprend l’affiche et le titre de sa série, puis indique la saison et le numéro d’épisode. La fiche, la lecture et les actions restent celles de l’épisode.

Le service choisit **d'abord l'élément logique requis**, puis vérifie sa disponibilité. Avec E1 présent, E2 absent, E3 présent, E2 bloque la continuation : sa proposition est masquée sur l'accueil et E3 n'est jamais substitué. Des trous numériques, dates de collection ambiguës ou inventaires incomplets donnent `unknown_order`.

L'expiration utilise la dernière activité significative ou la première disponibilité du prochain élément requis. Un heartbeat en pause ne réactive rien. Une série terminée depuis un an réapparaît quand son prochain épisode devient disponible ; un épisode plus lointain ne permet pas de contourner le précédent.

Seul l'événement de **fin réelle** du média ouvre un compte à rebours de 10 secondes. Il peut être annulé, déclenché immédiatement ou désactivé dans les préférences utilisateur. Le serveur revérifie l'ordre et la présence du fichier avant de créer la session suivante ; la précédente est fermée. Atteindre 90 % ne coupe jamais la lecture.

Les fichiers multi-épisodes sans bornes fiables restent signalés et nécessitent un marquage manuel. L'enchaînement depuis un fichier partagé est volontairement bloqué, même si des bornes sont connues : le lecteur actuel signale la fin du fichier physique, pas la fin de chaque segment. Les positions d'un segment connu restent des secondes physiques.

## API

| Fonction | Route |
|---|---|
| Catalogue, recherche, enfants d'une saison | `GET /api/v1/items` |
| Fiche et correspondance fichier | `GET /api/v1/items/{id}`, `GET /api/v1/items/for-file/{file_id}` |
| Reprise / suites | `GET /api/v1/items/resume`, `GET /api/v1/items/next-up` |
| Vu/non vu | `PUT /api/v1/items/{id}/watch-state` avec `expected_revision` |
| Prévisualisation / confirmation groupée | `POST /api/v1/items/{id}/watch-state/bulk` |
| Continuation | `GET /api/v1/items/{id}/continuation?mode=continue\|next` |
| Éditeur, identification, refresh, images | `/api/v1/dashboard/metadata/...` |
| Association manuelle d'un épisode | `POST /api/v1/dashboard/metadata/items/{id}/associate` |

Le résultat de continuation expose `ready`, `missing`, `upcoming`, `unknown_order` ou `complete`. L'association manuelle exige les révisions source/cible, conserve les positions par fichier, reprend l'intention utilisateur la plus récente et invalide les anciennes sessions ; elle refuse les fichiers partagés ambigus et les champs source verrouillés.

La migration `metadata_catalogue` conserve les anciennes positions et initialise les reprises actives. Les associations certaines récupèrent les statuts vus ; aucun lien n'est inventé pour les fichiers historiques disparus. Le downgrade supprime les nouvelles tables/colonnes : sauvegarder avant de revenir en arrière.

Voir [les mesures et scénarios de validation](reviews/2026-11-07/metadata-viewing.md).

## Bandes-annonces

La fiche propose un seul bouton. Ferelix lit en priorité le premier fichier local dans l’ordre des chemins. Le lecteur habituel gère les pistes et le transcodage. Une bande-annonce ne modifie ni la progression ni le statut de visionnage du film ou de la série.

Voici deux exemples d’organisation des fichiers.

```text
Films/
  Matrix (1999)/
    Matrix (1999).mkv
    Matrix (1999)-trailer.mp4
    Trailers/
      Bande-annonce 2.mp4
Séries/
  Exemple/
    Trailers/
      Présentation.mp4
    Saison 01/
      Exemple S01E01.mkv
```

Dans un dossier dédié à un seul film, `trailer.mp4` convient aussi. Si plusieurs films partagent le même dossier, utilisez le nom exact du fichier principal sans extension suivi de `-trailer`. Les variantes `.trailer`, `_trailer` et ` trailer` sont reconnues. Relancez le scan après ajout ou suppression de fichiers.

En l’absence de fichier local, le serveur privilégie les bandes-annonces TMDB dans la langue et le pays de la bibliothèque, puis dans la même langue et enfin en anglais. Les teasers viennent après les bandes-annonces. Une actualisation des métadonnées récupère les vidéos disponibles. La fiche de détail expose la liste ordonnée dans `trailers` et le premier choix dans `trailer`. Le client Web contacte l’hébergeur externe uniquement à l’ouverture de la vidéo.
