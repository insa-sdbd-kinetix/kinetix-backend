"""API Kinetix, version minimale (SCRUM-136).

Deux routes pour poser le socle :
- GET /api/health : l'API répond, et dit si elle atteint PostgreSQL, Redis et le stockage S3.
- GET /api/analyses/{analyse_id} : renvoie un résultat d'exemple (fichier JSON fixe)
  en attendant que le pipeline vision écrive les vrais résultats.
"""

import json
import os
import re
import socket
from pathlib import Path

from fastapi import FastAPI, HTTPException

VERSION = os.getenv("APP_VERSION", "dev")
DONNEES_HOST = os.getenv("DONNEES_HOST", "")
EXEMPLES = Path(__file__).resolve().parent.parent / "exemples"

DEPENDANCES = {
    "postgresql": 5432,
    "redis": 6379,
    "stockage_s3": 8333,
}

app = FastAPI(title="Kinetix API", version=VERSION)


def _joignable(hote: str, port: int) -> bool:
    """Vrai si un port TCP répond en moins de 2 secondes."""
    if not hote:
        return False
    try:
        with socket.create_connection((hote, port), timeout=2):
            return True
    except OSError:
        return False


@app.get("/api/health")
def health() -> dict:
    dependances = {
        nom: _joignable(DONNEES_HOST, port) for nom, port in DEPENDANCES.items()
    }
    return {
        "statut": "ok",
        "version": VERSION,
        "donnees_host": DONNEES_HOST or "non configuré",
        "dependances": dependances,
    }


@app.get("/api/analyses/{analyse_id}")
def lire_analyse(analyse_id: str) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", analyse_id):
        raise HTTPException(status_code=400, detail="Identifiant invalide")
    fichier = EXEMPLES / f"{analyse_id}.json"
    if not fichier.is_file():
        raise HTTPException(status_code=404, detail="Analyse introuvable")
    return json.loads(fichier.read_text(encoding="utf-8"))
