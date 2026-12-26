# Détection locale des introductions et des génériques

## Mise en service

Appliquer les migrations Alembic jusqu’à `detection_scope` et déployer le serveur et les clients ensemble. Sans configuration préalable, le serveur active la détection des introductions de séries et des génériques de fin de séries et de films pour toutes les bibliothèques actives. Les réglages déjà enregistrés sont conservés.

Dans **Administration → Introductions et génériques**, régler les valeurs par défaut du serveur. Dans chaque bibliothèque, chaque détection applicable peut hériter des réglages du serveur ou être explicitement activée ou désactivée. L’interrupteur général du serveur reste prioritaire.

- Les nouveaux fichiers sont prioritaires. Le rattrapage fonctionne de 1 h à 7 h, heure locale du processus serveur. Une plage peut traverser minuit. Deux heures identiques autorisent un traitement continu.
- Dans **Tâches**, les introductions et les génériques disposent chacun de leurs propres compteurs et commandes de pause, de reprise et de réanalyse. Les deux tâches partagent la limite de calcul du serveur, fixée par défaut à un seul travail simultané.
- La pause laisse les marqueurs accessibles dans le lecteur. La désactivation les masque et conserve les résultats pour une réactivation ultérieure. Une réanalyse complète efface les résultats du type concerné après confirmation.
- Chaque travail correspond à un fichier et à un type. Un travail terminé peut ne produire aucun marqueur. Les compteurs de détection indiquent les fichiers avec au moins une plage. Le débit utilise le temps de calcul cumulé, hors attente.
- Les tâches en cours sont interrompues à la détection d’une lecture active ou d’un transcodage et reprises depuis le début du travail. Le cache survit au redémarrage. Le serveur requiert un seul processus API.
- Les réglages du profil sont indépendants pour les introductions et les fins. En mode bouton, le lecteur propose le saut. Sur TV, OK active le bouton lorsque les contrôles sont masqués. Un saut automatique laisse cinq secondes pour revenir. Un retour volontaire ne doit pas provoquer un autre saut automatique sur la même plage.

Le bouton est le choix par défaut. Dans les paramètres du profil, chaque personne peut aussi choisir le saut automatique ou désactiver les propositions, séparément pour les intros et les génériques. La préférence suit le compte sur le Web, le téléphone et Android TV. En mode automatique, le lecteur conserve les 5,5 dernières secondes du fichier pour laisser le temps d’annuler.

## Analyses manuelles

Sur le Web, depuis le menu ⋯ de la fiche d’une série ou d’un film, un administrateur peut relancer les détections activées pour ce titre. Sur une saison, maintenir le nom ou utiliser le clic droit. Le menu de la saison permet également à chaque personne de marquer ses épisodes comme vus ou non vus, après confirmation. Sur Android et Android TV, un appui long sur le nom de la saison permet uniquement de changer le statut de visionnage.

Une analyse manuelle est prioritaire, même hors plage nocturne ou pendant la pause automatique. Elle respecte les détections désactivées et cède la priorité à la lecture. Les autres titres en pause le restent. Dans **Tâches**, le compteur des analyses manuelles distingue les demandes restantes du rattrapage automatique. Suspendre ces demandes les remet dans la file ordinaire.

## Détection locale

Pour les saisons comportant au moins quatre épisodes distincts, la V7 utilise deux petits modèles locaux (`hybrid.npz` et `short.npz`). Elle examine les chapitres et compare les spectres audio de quatre épisodes, en évitant si possible le premier épisode. Elle vérifie les propositions par alignement sonore et utilise Chromaprint en cas de doute. Une signature commune permet de limiter la recherche sur les autres épisodes. Le moteur compare aussi les images aux limites de l’introduction et recherche les variantes de montage. Les données intermédiaires sont temporaires et isolées par travail.

Le moteur classique reste disponible pour les saisons incomplètes, les numéros en double, les durées inférieures à une minute et les échecs techniques. Une analyse V7 sans introduction confirmée reste sans marqueur. Vérifier la présence de `fp_format` dans `ffmpeg -h muxer=chromaprint`. Le moteur Python de `skipper14/` est adapté d’[Intro Skipper 721697a](https://github.com/intro-skipper/intro-skipper/tree/721697ae88f961200e5afee31204c35296957102). Sa licence GPLv3 figure dans `skipper14/COPYING`. Il ne nécessite ni Jellyfin ni .NET.

Les fins sont analysées fichier par fichier dans un processus à priorité réduite lorsque le système le permet. Le modèle embarqué `credits/illustrated.json` combine des indices visuels et sonores. Sans piste audio exploitable, le modèle visuel peut travailler seul. Le moteur examine au maximum les 780 dernières secondes d’un film ou les 290 dernières d’un épisode pour sa première passe. Les chapitres peuvent réduire cette fenêtre. Pour les films, le mode rapide affine les génériques illustrés avec les images de référence. Plusieurs plages peuvent laisser une scène intermédiaire visible. Certaines illustrations peuvent manquer et des scènes peuvent être confondues avec le générique. Conserver le mode bouton si une vérification avant le saut est souhaitée.

FFmpeg et ffprobe doivent être accessibles ensemble. Le serveur lit `FERELIX_FFMPEG_PATH` si défini. Garder de l’espace temporaire pour les images et le son pendant le calcul. Le modèle et le shader sont distribués avec le serveur. Aucune connexion à Plex ou à un service de détection externe n’est nécessaire.

En mode automatique, les deux détecteurs utilisent le même moteur wgpu sous Linux et Windows x86-64. Il sélectionne une carte physique compatible Vulkan selon le constructeur réservé par le planificateur (AMD, Intel ou NVIDIA). Le modèle des introductions compare les spectres des six paires d’épisodes sur le GPU puis évalue les réseaux principal et court selon les besoins. Les génériques de fin emploient leurs propres réseaux sur le même moteur. Chaque processus charge ses poids une fois par modèle. L’extraction des caractéristiques et les vérifications complémentaires restent sur le processeur.

Sur NVIDIA, FFmpeg peut aussi accélérer le décodage et la réduction des images via CUDA. Le conteneur doit disposer des pilotes et des bibliothèques graphiques NVIDIA pour Vulkan. Sur Linux sans GLX, chaque processus peut charger le pilote Vulkan NVIDIA via EGL à partir d’une copie temporaire du manifeste. Les variables de sélection de pilote déjà définies sont respectées.

Le périphérique affiché est celui réservé pour la tâche. Si le pilote ou le calcul GPU échoue, l’inférence reprend sur CPU. Le mode CPU désactive également le décodage matériel. Aucune installation de CuPy n’est nécessaire.

Le cache des introductions passe à la version 23. Le serveur remet les introductions activées en file selon les règles de planification. Le cache des génériques de fin reste en version 22.

## Mesure reproductible

Depuis `server`, fournir un tableau JSON local dans l’ordre de traitement souhaité. La durée est en secondes, les bornes en millisecondes absolues. Fournir une clé de saison unique par série et saison. Un tableau vide signifie une absence vérifiée. Omettre une clé pour exclure le type de la mesure.

```json
[
  {"path":"/media/s01e02.mkv","season":"show-1/s01","episode":2,"duration":2600,"intro":[[92000,151000]],"credits":[[2499000,2600000]]},
  {"path":"/media/film.mkv","duration":6200,"credits":[[5800000,6040000],[6070000,6190000]],"plex":{"credits":[[5800000,6190000]]}}
]
```

```bash
uv run python -m scripts.benchmark_segments manifest.json > cpu.json
uv run python -m scripts.benchmark_segments manifest.json --gpu vaapi --path /dev/dri/renderD128 > vaapi.json
uv run python -m scripts.benchmark_segments manifest.json --gpu nvidia --index 0 > nvidia.json
uv run python -m scripts.benchmark_segments manifest.json --gpu nvidia --reference cpu.json > parite.json
```

Avec `--reference`, fournir un rapport JSON obtenu avec le même manifeste. La section `parity` compare exactement chaque liste ordonnée de plages, y compris les listes vides. Un écart de 1 ms, un résultat manquant ou supplémentaire entraîne un code de sortie 1. Cette comparaison est indépendante de la mesure de précision sur les annotations.

Le script ne modifie pas le catalogue. Le champ `decoder` indique l’accélération demandée. Vérifier séparément son utilisation effective. L’option `--v9` permet de comparer avec le moteur Python archivé. L’option `--calibrate` nécessite `--v9 --gpu` ainsi que `codec` et `height` dans le manifeste. Le chronométrage des introductions est réparti sur les épisodes de la saison.

Un résultat correct couvre au moins 80 % d’une seule plage annotée sans en sortir. Toute sortie de plage est comptée comme potentiellement dangereuse et requiert un examen humain. Les mesures « automatic » portent sur les plages éligibles au saut automatique. Les annotations facultatives `plex` et `intro_skipper` utilisent le même format de plages en millisecondes. Elles servent à la comparaison et ne participent jamais à la détection.

Prévoir 300 épisodes de 50 séries et 100 films, avec des œuvres distinctes pour le réglage et la validation. Comparer les mêmes éditions à froid puis à chaud, avec et sans lecture concurrente. Mesurer séparément la première saison et l’ajout d’un épisode. Inclure les pilotes, génériques tardifs, éditions multiples, HDR, scènes intercalées ou finales, vidéos sans générique et images clés espacées. Vérifier aussi les paquets Docker, Linux et Windows et les lecteurs Web, Android tactile et TV en lecture directe, remux et HLS.

## Génériques interrompus et illustrés

Le détecteur conserve un déroulant d’au moins 100 secondes même si une longue scène le sépare du dernier logo. Un prédécesseur court doit rester relié à la fin par des intervalles assez proches. Les intervalles retenus restent distincts. Pour les illustrations, les observations rapprochées permettent de vérifier la continuité du son et la présence de lettrage clair ou sombre. Un trou dans les observations interdit de relier les deux fragments lors de cette passe.

Seul le modèle spécialisé de la deuxième passe a été réentraîné. Le corpus comprend 199 enregistrements initiaux et 12 séries d’observations supplémentaires tirées de sept films, dont cinq également échantillonnés à cadence rapprochée. Les 40 enregistrements de validation ont conservé leur pondération. Les 25 titres de régression ont servi à examiner les erreurs et à choisir la variante. Ils ne constituent donc pas un test à l’aveugle.

Le rapport de mesure détaille chaque proposition dans `proposals`, avec le temps à l’intérieur et à l’extérieur des annotations. Le champ `fragments` compte les propositions entièrement incluses dans une même annotation au-delà de la première. La couverture temporelle `duration_coverage` ne compte qu’une fois les secondes couvertes plusieurs fois. La précision temporelle `duration_precision` mesure la part correcte des durées proposées. Une proposition qui traverse une scène est signalée comme dangereuse même si elle retrouve une grande partie des crédits.
