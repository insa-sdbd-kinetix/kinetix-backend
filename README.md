# kinetix-backend

Services de Kinetix écrits en Python avec FastAPI. Chaque service a son propre Dockerfile, sa propre image et se déploie séparément.

| Dossier | Rôle |
|---|---|
| `services/api` | Point d'entrée du frontend, implémente le contrat d'API |
| `services/auth` | Comptes utilisateurs et jetons de connexion |
| `services/converter` | Transforme les résultats de l'IA en événements et statistiques |
| `services/export` | Produit les fichiers CSV, JSON, XLSX et MP4 |
| `libs/contrats` | Formats partagés : `{DATA}` et messages de la file de tâches |
| `migrations` | Évolutions du schéma de la base PostgreSQL |

## Démarrer

```bash
pip install pre-commit
pre-commit install
```

Le contrat d'API est décrit dans `kinetix/docs/api.md` du dépôt `kinetix-front`.
