"""File SQLite partagée par les processus de l'API sur un volume local."""

import json
import logging
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime
from io import BufferedWriter, RawIOBase
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from fastapi import HTTPException

JOUR = 86400


def description(ligne):
    demande = json.loads(ligne["demande"])
    identifiant = ligne["id"]
    pret = ligne["etat"] == "pret"
    return {
        "id": identifiant,
        "analyseId": demande["analyseId"],
        "titreAnalyse": ligne["titre"],
        "nomFichier": ligne["nom"],
        "format": demande["format"],
        "tailleOctets": ligne["taille"],
        "creeLe": datetime.fromtimestamp(ligne["creation"]).isoformat(timespec="seconds"),
        "etat": "en_cours" if ligne["etat"] == "attente" else ligne["etat"],
        "progression": ligne["progression"],
        "expireBientot": time.time() >= ligne["creation"] + 27 * JOUR,
        "urlTelechargement": f"/api/exports/{identifiant}/telechargement" if pret else None,
    }


class Stockage:
    def __init__(self, dossier: Path, limite: int):
        self.dossier = dossier
        self.limite = limite
        dossier.mkdir(exist_ok=True, parents=True)
        # Une base existante peut rester lisible sur un volume en lecture seule.
        with NamedTemporaryFile(dir=dossier) as essai:
            essai.write(b"ok")
        self.verrou = dossier / "generation.sqlite3"
        # Vérifier la base du générateur avant de lancer son thread, sans prendre
        # le verrou d'écriture que l'autre processus peut déjà détenir.
        with closing(sqlite3.connect(self.verrou, timeout=10)) as db:
            db.execute("PRAGMA schema_version").fetchone()
        self.base = dossier / "exports.sqlite3"
        with self.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS exports (
                id TEXT PRIMARY KEY, creation REAL, demande TEXT, version TEXT, titre TEXT,
                nom TEXT, taille INTEGER, etat TEXT, progression REAL, essais INTEGER
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS dates ON exports(creation)")
            db.execute("UPDATE exports SET etat=etat WHERE 0")

    @contextmanager
    def transaction(self, ecriture=True):
        with closing(sqlite3.connect(self.base, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE" if ecriture else "BEGIN")
            yield db

    def ajouter(self, demande, version, titre, estimation):
        contenu = demande.model_dump_json()
        with self.transaction() as db:
            ligne = db.execute(
                """SELECT * FROM exports WHERE demande=? AND version=? AND etat!='erreur'
                   AND creation>?""",
                (contenu, version, time.time() - 30 * JOUR),
            ).fetchone()
            if ligne:
                if ligne["etat"] != "pret" or (self.dossier / ligne["nom"]).is_file():
                    return description(ligne)
                db.execute("DELETE FROM exports WHERE id=?", (ligne["id"],))
            if db.execute("SELECT count(*) FROM exports WHERE etat='attente'").fetchone()[0] >= 5:
                raise HTTPException(429, "Cinq exports sont déjà en attente. Réessayez plus tard.")
            identifiant = str(uuid4())
            extension = demande.format
            if extension == "csv" and len(demande.donnees) > 1:
                extension = "zip"
            nom = f"kinetix-{identifiant}.{extension}"
            ligne = db.execute(
                """INSERT INTO exports VALUES (?,?,?,?,?,?,?,'attente',0,0) RETURNING *""",
                (identifiant, time.time(), contenu, version, titre, nom, estimation),
            ).fetchone()
            return description(ligne)

    def tous(self):
        with self.transaction(False) as db:
            return [
                description(ligne)
                for ligne in db.execute(
                    "SELECT * FROM exports WHERE creation>? ORDER BY creation DESC",
                    (time.time() - 30 * JOUR,),
                )
            ]

    def lire(self, identifiant, telecharger=False):
        with self.transaction(False) as db:
            ligne = db.execute(
                "SELECT * FROM exports WHERE id=? AND creation>?",
                (identifiant, time.time() - 30 * JOUR),
            ).fetchone()
            if not ligne:
                raise HTTPException(404, "Export introuvable ou expiré")
            if not telecharger:
                return description(ligne)
            if ligne["etat"] != "pret":
                raise HTTPException(409, "Export indisponible")
            # Le nom est généré côté serveur. Ouvrir avant de libérer la transaction.
            try:
                fichier = (self.dossier / ligne["nom"]).open("rb")
            except FileNotFoundError as exc:
                raise HTTPException(404, "Export expiré") from exc
            return ligne["nom"], fichier

    def nettoyer(self):
        with self.transaction() as db:
            expires = db.execute(
                "SELECT * FROM exports WHERE creation<?", (time.time() - 30 * JOUR,)
            ).fetchall()
            for ligne in expires:
                fichier = self.dossier / ligne["nom"]
                fichier.unlink(missing_ok=True)
                fichier.with_suffix(".part").unlink(missing_ok=True)
                db.execute("DELETE FROM exports WHERE id=?", (ligne["id"],))
            # Un arrêt brutal peut laisser un fichier après renommage ou avant validation.
            prets = {x["nom"] for x in db.execute("SELECT nom FROM exports WHERE etat='pret'")}
            for ligne in db.execute("SELECT nom FROM exports WHERE etat!='pret'"):
                fichier = self.dossier / ligne["nom"]
                fichier.unlink(missing_ok=True)
                fichier.with_suffix(".part").unlink(missing_ok=True)
            for nom in prets:
                if not (self.dossier / nom).is_file():
                    db.execute("DELETE FROM exports WHERE nom=?", (nom,))
        self.reserver(0)

    def reserver(self, supplement):
        """Évincer les plus anciens fichiers prêts, y compris pendant une écriture."""
        utilise = sum(
            p.stat().st_size
            for p in self.dossier.iterdir()
            if p.is_file() and not p.name.endswith("-journal")
        )
        libre = self.limite - utilise
        if libre >= supplement:
            return libre
        with self.transaction() as db:
            for ligne in db.execute(
                "SELECT * FROM exports WHERE etat='pret' ORDER BY creation"
            ).fetchall():
                fichier = self.dossier / ligne["nom"]
                if fichier.exists():
                    taille = fichier.stat().st_size
                    fichier.unlink()
                    libre += taille
                db.execute("DELETE FROM exports WHERE id=?", (ligne["id"],))
                if libre >= supplement:
                    break
        if supplement and libre < supplement:
            raise OSError("Quota des exports dépassé")
        return libre

    def suivant(self):
        # Appelé uniquement avec le verrou de génération. Toute tâche déjà en cours
        # a donc perdu son processus. Deux démarrages au maximum, reprise comprise.
        with self.transaction() as db:
            db.execute("UPDATE exports SET etat='erreur' WHERE etat='en_cours' AND essais>=2")
            return db.execute("""UPDATE exports
                SET etat='en_cours', essais=essais+1, progression=0.01
                WHERE id=(SELECT id FROM exports WHERE etat IN ('attente','en_cours')
                          ORDER BY creation LIMIT 1) RETURNING *""").fetchone()

    def produire(self, ligne, generer):
        identifiant = ligne["id"]
        fichier = self.dossier / ligne["nom"]
        temporaire = fichier.with_suffix(".part")

        def progression(n):
            with self.transaction() as db:
                db.execute("UPDATE exports SET progression=? WHERE id=?", (n, identifiant))

        try:
            with BufferedWriter(Sortie(self, temporaire), buffer_size=65536) as sortie:
                generer(ligne, sortie, progression)
            if self.reserver(0) < 0:
                raise OSError("Quota des exports dépassé")
            taille = temporaire.stat().st_size
            temporaire.replace(fichier)
            with self.transaction() as db:
                db.execute(
                    "UPDATE exports SET etat='pret', progression=1, taille=? WHERE id=?",
                    (taille, identifiant),
                )
        except Exception:
            logging.exception("Échec de l'export %s", identifiant)
            temporaire.unlink(missing_ok=True)
            with self.transaction() as db:
                db.execute("UPDATE exports SET etat='erreur' WHERE id=?", (identifiant,))

    def travailler(self, arret, generer):
        # Une deuxième base vide sert de verrou interprocessus. Le système libère
        # ce verrou si le processus meurt, sans bloquer les requêtes sur exports.sqlite3.
        with closing(sqlite3.connect(self.verrou, timeout=1)) as verrou:
            while not arret.is_set():
                try:
                    verrou.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError:
                    arret.wait(0.5)
                    continue
                try:
                    nettoyage = time.monotonic()
                    while not arret.is_set():
                        if time.monotonic() >= nettoyage:
                            self.nettoyer()
                            nettoyage = time.monotonic() + 60
                        ligne = self.suivant()
                        if ligne:
                            self.produire(ligne, generer)
                        else:
                            arret.wait(0.25)
                except (sqlite3.Error, OSError):
                    logging.exception("File des exports indisponible")
                    arret.wait(1)
                finally:
                    verrou.rollback()


class Sortie(RawIOBase):
    """Flux non repositionnable pour compter aussi les octets compressés du ZIP."""

    def __init__(self, stockage, chemin):
        self.stockage = stockage
        self.fichier = chemin.open("wb", buffering=0)
        self.libre = 0

    def writable(self):
        return True

    def write(self, data):
        if len(data) > self.libre:
            self.libre = min(self.stockage.reserver(len(data)), 1024 * 1024)
        n = self.fichier.write(data)
        self.libre -= n
        return n

    def close(self):
        self.fichier.close()
        super().close()
