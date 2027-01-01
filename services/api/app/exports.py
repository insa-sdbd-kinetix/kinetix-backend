"""Contrat HTTP et cycle de vie du générateur d'exports."""

import json
import logging
import os
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event, Thread

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from .fichiers import COLONNES, ecrire
from .stockage import Stockage


def verifier_disponibilite(request: Request):
    if getattr(request.app.state, "exports", None) is None:
        raise HTTPException(503, "Le service d’export est temporairement indisponible.")


routes = APIRouter(prefix="/api/exports", dependencies=[Depends(verifier_disponibilite)])


class Demande(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, extra="forbid", strict=True)
    analyseId: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    donnees: list[str] = Field(min_length=1, max_length=4)
    format: str
    debut: float = Field(ge=0)
    fin: float = Field(gt=0)

    def valider(self):
        if self.format not in ("csv", "json"):
            raise HTTPException(422, "Format indisponible. Utilisez CSV ou JSON.")
        if not set(self.donnees) <= COLONNES.keys():
            raise HTTPException(422, "Données invalides ou vidéo indisponible")
        if self.debut >= self.fin:
            raise HTTPException(422, "Plage invalide")
        self.donnees = sorted(set(self.donnees))
        self.debut = self.debut or 0.0


def sources(identifiant):
    # Ne construire aucun chemin avec une valeur reçue. Choisir les deux entrées
    # régulières dans le répertoire de résultats configuré par le serveur.
    racine = os.getenv("RESULTATS_DIR")
    noms = (identifiant + ".json", identifiant + ".analyse.json")
    if racine:
        fichiers = {
            p.name: p
            for p in Path(racine).glob("*.json")
            if p.name in noms and not p.is_symlink() and p.is_file()
        }
        if all(n in fichiers for n in noms):
            return tuple(fichiers[n] for n in noms)
    raise HTTPException(404, "Analyse introuvable")


def generer(ligne, sortie, progression):
    from .main import _charger, lire_paire, versions_sources

    demande = Demande.model_validate_json(ligne["demande"])
    chemins = sources(demande.analyseId)
    resultat, version = lire_paire(*chemins, _charger)
    if json.dumps(version) != ligne["version"]:
        raise ValueError("Sources modifiées")
    progression(0.05)
    ecrire(sortie, resultat, demande, lambda n: progression(0.05 + 0.9 * n / len(demande.donnees)))
    if versions_sources(*chemins) != version:
        raise ValueError("Sources modifiées")


@asynccontextmanager
async def duree_de_vie(app):
    dossier = Path(os.getenv("EXPORTS_DIR", str(Path.home() / ".kinetix" / "exports")))
    app.state.exports = None
    try:
        stockage = Stockage(dossier, int(os.getenv("EXPORTS_MAX_BYTES", "2000000000")))
    except (OSError, sqlite3.Error):
        logging.exception("Stockage des exports indisponible au démarrage")
        yield
        return
    app.state.exports = stockage
    arret = Event()
    travail = Thread(target=stockage.travailler, args=(arret, generer), daemon=True)
    travail.start()
    try:
        yield
    finally:
        arret.set()
        travail.join(timeout=5)


@routes.post("", status_code=202)
def creer(demande: Demande, request: Request, response: Response):
    from .main import _resume, lire_paire

    demande.valider()
    chemins = sources(demande.analyseId)
    analyse, version = lire_paire(*chemins, _resume)
    if demande.fin > analyse["duree"]:
        raise HTTPException(422, "Plage hors de l'extrait")
    if any(n.startswith("stats-") for n in demande.donnees) and (
        demande.debut != 0 or demande.fin != analyse["duree"]
    ):
        raise HTTPException(422, "Les statistiques nécessitent la totalité de l'extrait.")
    fraction = (demande.fin - demande.debut) / analyse["duree"]
    estimation = sum(
        int(chemins[0].stat().st_size * fraction * (0.25 if n == "positions" else 0.05))
        if n in ("positions", "trajectoires")
        else chemins[1].stat().st_size
        for n in demande.donnees
    )
    export = request.app.state.exports.ajouter(
        demande, json.dumps(version), analyse["titre"], estimation
    )
    if export["etat"] == "pret":
        response.status_code = 200
    return export


@routes.get("")
def liste(request: Request):
    return request.app.state.exports.tous()


@routes.get("/{identifiant}")
def etat(identifiant: str, request: Request):
    return request.app.state.exports.lire(identifiant)


@routes.get("/{identifiant}/telechargement")
def telechargement(identifiant: str, request: Request):
    nom, fichier = request.app.state.exports.lire(identifiant, telecharger=True)
    mime = {"csv": "text/csv", "json": "application/json", "zip": "application/zip"}

    def blocs():
        with fichier:
            while bloc := fichier.read(65536):
                yield bloc

    return StreamingResponse(
        blocs(),
        media_type=mime[nom.rsplit(".", 1)[1]],
        headers={
            "Content-Disposition": f'attachment; filename="{nom}"',
            "Content-Length": str(os.fstat(fichier.fileno()).st_size),
        },
    )
