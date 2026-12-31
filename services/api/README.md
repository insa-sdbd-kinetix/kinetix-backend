# API Kinetix

L’API lit les résultats foot déjà calculés par `kinetix-vision`. Les routes
suivent le contrat de `kinetix-front/kinetix/docs/api.md` (SCRUM-194).
La santé du service reste disponible sur `GET /api/health`.

## Utiliser des résultats

Placer chaque paire **hors du dépôt** dans un même dossier. Pour une analyse
`v1`, utiliser `v1.json` (sortie de `run.py`) et `v1.analyse.json` (sortie de
`analyser.py`). Les identifiants acceptent 1 à 64 lettres ASCII, chiffres,
tirets ou tirets bas. Le compte du conteneur doit pouvoir lire les deux fichiers.

Exemple PowerShell depuis `services/api` avec un dossier local existant.

```powershell
docker build -t kinetix-api:scrum-194 .
$dossier = (Resolve-Path "$HOME/kinetix-resultats").Path
docker run --rm -p 127.0.0.1:8000:8000 `
  --mount "type=bind,source=$dossier,target=/resultats,readonly" `
  -e RESULTATS_DIR=/resultats kinetix-api:scrum-194
```

Sans Docker, renseigner `RESULTATS_DIR` avec le chemin local et lancer
`python -m uvicorn app.main:app` depuis ce dossier après installation de
`requirements.txt`.

## Routes GET

| Chemin | Réponse |
|---|---|
| `/api/analyses` | Analyses terminées, par date de modification décroissante du bilan. Filtres facultatifs `?sport=foot&etat=terminee&limite=1`. |
| `/api/analyses/{id}` | Métadonnées de l’extrait. |
| `/api/analyses/{id}/participants` | Équipes, joueurs du bilan et mètres par unité sur chaque axe. |
| `/api/analyses/{id}/evenements` | Actions triées par temps et compteurs par type, y compris les actions sans équipe ou sans joueur. |
| `/api/analyses/{id}/tracking?debut=0&fin=30` | Temps relatifs en secondes, 10 images/s, bornes incluses. La fin est ramenée à la durée après validation de la fenêtre demandée (60 s maximum). |
| `/api/analyses/{id}/statistiques` | Score de l'extrait, événements, bilan physique et statistiques des camps a et b. |
| `/api/analyses/{id}/joueurs/{joueurId}/statistiques` | Bilan physique, touches, carte de chaleur, événements et statistiques de foot du joueur. |
| `/api/analyses/{id}/joueurs/{joueurId}/trajectoire?debut=0&fin=30` | Points 2D toutes les 0,2 s, bornes incluses. Fenêtre de 120 s maximum entièrement dans l'extrait, sinon 422. |

Sans configuration ni paire complète, la liste est vide. Une paire absente
renvoie 404, un identifiant invalide 400 et une fenêtre invalide 422.
Un résultat illisible est omis du catalogue et renvoie 500 à la lecture directe.
Les modifications des fichiers invalident le cache en mémoire (deux résultats
convertis et 128 résumés par processus).

### Statistiques et trajectoires

Un identifiant de joueur inconnu renvoie 404. Un joueur suivi mais absent du
bilan garde sa trajectoire et sa carte. Les mesures manquantes valent `null`.
Les distances du bilan sont en km, les vitesses en km/h, la possession en %
et les taux de passes réussies entre 0 et 1.

La carte compte les positions à 5 Hz dans 16 × 9 cellules de 10 unités.
Les positions hors cadre comptent dans les cellules du bord. La position
moyenne vient du bilan ou, à défaut, des positions suivies. Sans position,
la carte vaut `null`.

Les points affichés gardent les absences (`null`). Seule `distanceM` utilise
les positions lissées en mètres sur tout l'extrait avant découpage. Les sauts
au-dessus de 12 m/s et les intervalles de plus de 0,5 s coupent le trajet.
Les trous courts sont interpolés avant la moyenne glissante de cinq points.
Sans deux points lissés consécutifs couvrant une partie de la fenêtre,
la distance vaut `null`.

## Conventions du POC

- Le titre reprend `video_id` ou l’identifiant du fichier. La date vient du
  bilan sur disque. Le nom du fichier vidéo est inconnu et la graine vaut zéro.
- Le premier horodatage vidéo fixe l’origine. À indice égal, le temps de
  l’image prévaut sur celui de l’action. La dernière image couvre la fin de
  l’extrait. Les absences restent à `null`, la hauteur vaut zéro.
- L’équipe qui attaque vers la droite est `a` pour les joueurs et les actions.
  Les arbitres sont écartés. Le nom affiché est l’identifiant du joueur.
  La confiance est le pourcentage d’images avec position.
- Le score compte uniquement les buts attribués dans l’extrait, à partir de
  0–0. Le score antérieur au début de la vidéo est inconnu.

## Vérification

Depuis la racine du dépôt, installer les deux fichiers de dépendances de
`services/api` et Ruff, puis lancer `python -m pytest` et `ruff check .`.
Les tests créent des paires fictives dans des dossiers temporaires.
