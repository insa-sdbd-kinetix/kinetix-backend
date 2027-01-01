"""API de lecture des résultats Kinetix."""

import json
import logging
import os
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Annotated

import ijson
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from . import exports, statistiques
from .conversion import Resultat, convertir
from .trajectoires import trajectoire as trajet

VERSION = os.getenv("APP_VERSION", "dev")
DONNEES_HOST = os.getenv("DONNEES_HOST", "")
IDENTIFIANT = re.compile(r"[A-Za-z0-9_-]{1,64}")

DEPENDANCES = {
    "postgresql": 5432,
    "redis": 6379,
    "stockage_s3": 8333,
}

app = FastAPI(title="Kinetix API", version=VERSION, lifespan=exports.duree_de_vie)
app.include_router(exports.routes)

# lru_cache laisse des requêtes simultanées charger chacune le même fichier : l'écran Tracking
# en envoie plusieurs à la fois, ce qui multiplierait le temps et la mémoire.
_chargement = Lock()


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
    # En parallèle : si la VM données ne répond plus, la réponse arrive en 2 s et non en 6 s,
    # avant le délai de 3 s du HEALTHCHECK Docker.
    with ThreadPoolExecutor(len(DEPENDANCES)) as executeur:
        etats = executeur.map(lambda port: _joignable(DONNEES_HOST, port), DEPENDANCES.values())
        dependances = dict(zip(DEPENDANCES, etats, strict=True))
    return {
        "statut": "ok",
        "version": VERSION,
        "donnees_host": DONNEES_HOST or "non configuré",
        "dependances": dependances,
    }


def versions_sources(brut: Path, bilan: Path):
    a, b = brut.stat(), bilan.stat()
    return a.st_mtime_ns, b.st_mtime_ns, a.st_size, b.st_size, a.st_ino, b.st_ino


@lru_cache(maxsize=2)
def _charger(brut: Path, bilan: Path, versions: tuple[int, ...]) -> Resultat:
    """Les dates de modification invalident le cache dès qu'un fichier change."""
    date = datetime.fromtimestamp(versions[1] / 1e9).date().isoformat()
    with brut.open("rb") as source, bilan.open(encoding="utf-8") as analyse:
        # Les métadonnées peuvent aussi se trouver après les images.
        meta = next(ijson.items(source, "metadata", use_float=True), None)
        if not isinstance(meta, dict):
            raise ValueError("Métadonnées absentes ou invalides")
        source.seek(0)
        frames = ijson.items(source, "frames.item", use_float=True)
        return convertir(brut.stem, meta, frames, json.load(analyse), date)


@app.exception_handler(RequestValidationError)
async def parametres_invalides(request: Request, erreur: RequestValidationError):
    champ = erreur.errors()[0]["loc"][-1]
    return JSONResponse(
        status_code=422, content={"detail": f"Paramètre absent ou invalide : {champ}"}
    )


@lru_cache(maxsize=128)
def _resume(brut: Path, bilan: Path, versions: tuple[int, ...]) -> dict:
    # Un historique long ne doit pas recharger toutes les positions à chaque visite.
    return _charger(brut, bilan, versions).analyse


def _lire(analyse_id: str, charger):
    if not IDENTIFIANT.fullmatch(analyse_id):
        raise HTTPException(status_code=400, detail="Identifiant invalide")
    dossier = os.getenv("RESULTATS_DIR")
    if not dossier:
        raise HTTPException(status_code=404, detail="Analyse introuvable")
    brut = Path(dossier) / f"{analyse_id}.json"
    bilan = Path(dossier) / f"{analyse_id}.analyse.json"
    return lire_paire(brut, bilan, charger)[0]


def lire_paire(brut, bilan, charger):
    try:
        versions = versions_sources(brut, bilan)
        with _chargement:
            return charger(brut, bilan, versions), versions
    except FileNotFoundError as exc:
        raise HTTPException(404, "Analyse introuvable") from exc
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        ijson.JSONError,
    ) as exc:
        raise HTTPException(500, "Résultat illisible ou incomplet") from exc


def resultat(analyse_id: str) -> Resultat:
    return _lire(analyse_id, _charger)


Donnees = Annotated[Resultat, Depends(resultat)]
Secondes = Annotated[float, Query(ge=0, allow_inf_nan=False)]


@app.get("/api/analyses")
def lister_analyses(
    sport: str | None = None,
    etat: str | None = None,
    limite: Annotated[int | None, Query(ge=1)] = None,
) -> list[dict]:
    dossier = os.getenv("RESULTATS_DIR")
    if not dossier or sport not in (None, "foot") or etat not in (None, "terminee"):
        return []
    fichiers = Path(dossier).glob("*.analyse.json")
    analyses = []
    for fichier in sorted(fichiers, key=lambda f: f.stat().st_mtime_ns, reverse=True):
        identifiant = fichier.name.removesuffix(".analyse.json")
        if not IDENTIFIANT.fullmatch(identifiant):
            continue
        try:
            analyses.append(_lire(identifiant, _resume))
        except HTTPException as exc:
            if exc.status_code != 404:
                logging.warning("Analyse ignorée car illisible : %s", identifiant)
        if len(analyses) == limite:
            break
    return analyses


@app.get("/api/analyses/{analyse_id}")
def lire_analyse(donnees: Donnees) -> dict:
    return donnees.analyse


@app.get("/api/analyses/{analyse_id}/participants")
def participants(donnees: Donnees) -> dict:
    return donnees.participants


@app.get("/api/analyses/{analyse_id}/evenements")
def evenements(donnees: Donnees) -> dict:
    return donnees.evenements


@app.get("/api/analyses/{analyse_id}/tracking")
def tracking(donnees: Donnees, debut: Secondes, fin: Secondes) -> dict:
    duree = donnees.analyse["duree"]
    if fin <= debut or fin > debut + 60 or debut >= duree:
        raise HTTPException(422, "Fenêtre invalide ou supérieure à 60 secondes")
    return donnees.segment(debut, min(fin, duree))


@app.get("/api/analyses/{analyse_id}/statistiques")
def statistiques_match(donnees: Donnees) -> dict:
    return statistiques.match(donnees)


def joueur_connu(donnees: Donnees, joueurId: str) -> str:
    if joueurId not in donnees.joueurs_connus:
        raise HTTPException(404, "Joueur introuvable")
    return joueurId


Joueur = Annotated[str, Depends(joueur_connu)]


@app.get("/api/analyses/{analyse_id}/joueurs/{joueurId}/statistiques")
def statistiques_joueur(donnees: Donnees, joueur: Joueur) -> dict:
    return statistiques.joueur(donnees, joueur)


@app.get("/api/analyses/{analyse_id}/joueurs/{joueurId}/trajectoire")
def trajectoire(donnees: Donnees, joueur: Joueur, debut: Secondes, fin: Secondes) -> dict:
    if fin <= debut or fin > debut + 120 or fin > donnees.analyse["duree"]:
        raise HTTPException(422, "Fenêtre invalide, hors extrait ou supérieure à 120 secondes")
    return trajet(donnees, joueur, debut, fin)
