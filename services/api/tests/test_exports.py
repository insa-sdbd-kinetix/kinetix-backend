"""Tests sur des données de football inventées, sans accès aux résultats réels."""

import csv
import json
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from threading import Event
from uuid import UUID
from zipfile import ZipFile

import pytest
from app import exports
from app.exports import Demande
from app.main import app
from app.stockage import JOUR, Stockage
from fastapi import HTTPException
from fastapi.testclient import TestClient
from test_api import ecrire, preparer_trajet

URL = "/api/exports"
DEMANDE = dict(analyseId="essai", format="csv", donnees=["positions"], debut=0, fin=0.8)
TYPES = ["positions", "trajectoires", "stats-generales", "stats-joueurs"]


@pytest.fixture
def api(tmp_path, monkeypatch):
    ecrire(tmp_path)
    monkeypatch.setenv("RESULTATS_DIR", str(tmp_path))
    monkeypatch.setenv("EXPORTS_DIR", str(tmp_path / "sortie"))
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("panne", ["lecture_seule", "exports.sqlite3", "generation.sqlite3"])
def test_exports_indisponibles_au_demarrage(tmp_path, monkeypatch, panne):
    ecrire(tmp_path)
    dossier = tmp_path / "sortie"
    dossier.mkdir()
    monkeypatch.setenv("RESULTATS_DIR", str(tmp_path))
    monkeypatch.setenv("EXPORTS_DIR", str(dossier))
    if panne == "lecture_seule":

        def refuser_ecriture(**kwargs):
            raise PermissionError("Lecture seule")

        monkeypatch.setattr("app.stockage.NamedTemporaryFile", refuser_ecriture)
    else:
        (dossier / panne).write_bytes(b"base SQLite invalide")

    with TestClient(app) as client:
        for reponse in (
            client.get(URL),
            client.post(URL, json=DEMANDE),
            client.get(URL + "/essai"),
            client.get(URL + "/essai/telechargement"),
        ):
            assert reponse.status_code == 503
            assert "indisponible" in reponse.json()["detail"]
        assert client.get("/api/health").json()["statut"] == "ok"
        assert client.get("/api/analyses/essai").status_code == 200
        assert client.get("/api/analyses/essai/tracking?debut=0&fin=0.4").status_code == 200


def obtenir(api, **options):
    demande = DEMANDE | options
    creation = api.post(URL, json=demande)
    assert creation.status_code == 202
    export = creation.json()
    assert UUID(export["id"]).version == 4
    assert export["etat"] == "en_cours" and export["urlTelechargement"] is None
    for _ in range(150):
        export = api.get(f"{URL}/{export['id']}").json()
        if export["etat"] != "en_cours":
            break
        time.sleep(0.02)
    assert export["etat"] == "pret" and export["progression"] == 1
    fichier = api.get(export["urlTelechargement"])
    assert fichier.status_code == 200 and len(fichier.content) == export["tailleOctets"]
    assert export["nomFichier"] in fichier.headers["content-disposition"]
    return fichier.content


def lire_csv(data):
    assert data.startswith(b"\xef\xbb\xbf")
    return list(csv.DictReader(data.decode("utf-8-sig").splitlines(), delimiter=";"))


def test_csv_francais_et_version(api, tmp_path):
    lignes = lire_csv(obtenir(api))
    assert len(lignes) == 12
    assert lignes[0]["xM"] == "0,0" and lignes[1]["xM"] == "52,5"
    assert lignes[6]["xM"] == "" and lignes[6]["tempsS"] == "0,4"
    assert lignes[2]["type"] == "ballon" and lignes[2]["joueurId"] == ""
    ancien = api.get(URL).json()[0]
    assert api.post(URL, json=DEMANDE).json() == ancien
    ecrire(tmp_path, date=1700000010)
    obtenir(api)
    liste = api.get(URL).json()
    assert len(liste) == 2 and liste[1] == ancien


def test_zip_et_json(api):
    with ZipFile(BytesIO(obtenir(api, donnees=TYPES))) as z:
        assert set(z.namelist()) == {n + ".csv" for n in TYPES}
        for nom in z.namelist():
            assert lire_csv(z.read(nom))
    data = json.loads(obtenir(api, format="json", donnees=TYPES))
    assert data["positions"][1]["xM"] == 52.5
    assert data["positions"][6]["xM"] is None
    assert data["trajectoires"][2]["xM"] is None
    assert data["stats-generales"][0]["tirsCadres"] is None
    assert data["stats-joueurs"][0]["equipe"] == "a"
    assert data["stats-joueurs"][0]["touches"] is None
    assert api.post(URL, json=DEMANDE | dict(format="json", donnees=TYPES[::-1])).status_code == 200


def test_cadence_source_et_plage(api, tmp_path):
    source = tmp_path / "essai.json"
    brut = json.loads(source.read_text())
    brut["metadata"]["fps"] = 50
    brut["frames"] = [dict(frame_index=i, timestamp_s=i / 50, objects=[]) for i in range(40)]
    source.write_text(json.dumps(brut))
    data = json.loads(obtenir(api, format="json", debut=0.01, fin=0.21))
    assert [p["tempsS"] for p in data["positions"] if p["type"] == "ballon"] == [
        0.02,
        0.06,
        0.10,
        0.14,
        0.18,
    ]


def test_rejets(api):
    for options in [
        dict(analyseId="../essai"),
        dict(format="xlsx"),
        dict(format="mp4"),
        dict(donnees=["video"]),
        dict(donnees=[]),
        dict(debut=-1),
        dict(fin=1),
        dict(debut=0.5, fin=0.1),
        dict(donnees=["stats-generales"], fin=0.5),
        dict(donnees=["stats-joueurs"], debut=0.2),
    ]:
        assert api.post(URL, json=DEMANDE | options).status_code == 422
    assert api.post(URL, json=DEMANDE | dict(analyseId="inconnu")).status_code == 404
    assert api.get(URL + "/inconnu/telechargement").status_code == 404
    assert api.get(URL).json() == []


def test_concurrence_limite_et_reprise(tmp_path):
    a, b = Stockage(tmp_path, 1000000), Stockage(tmp_path, 1000000)
    d = Demande(**DEMANDE)
    with ThreadPoolExecutor(8) as pool:
        ids = list(pool.map(lambda s: s.ajouter(d, "v1", "titre", 100)["id"], [a, b] * 8))
    assert len(set(ids)) == 1
    for i in range(2, 6):
        a.ajouter(d, str(i), "titre", 100)
    assert b.ajouter(d, "v1", "titre", 100)["id"] == ids[0]
    with pytest.raises(HTTPException) as erreur:
        b.ajouter(d, "autre", "titre", 100)
    assert erreur.value.status_code == 429
    with pytest.raises(HTTPException) as erreur:
        b.lire(ids[0], telecharger=True)
    assert erreur.value.status_code == 409
    assert a.suivant()["essais"] == 1
    reprise = b.suivant()
    assert reprise["id"] == ids[0] and reprise["essais"] == 2
    assert a.suivant()["id"] != ids[0]
    assert b.lire(ids[0])["etat"] == "erreur"


def test_quota_et_expiration(tmp_path):
    s = Stockage(tmp_path, 150000)

    def produire(ligne, sortie, progression):
        sortie.write(b"x" * 80000)

    for i in range(2):
        s.ajouter(Demande(**DEMANDE), str(i), "titre", 0)
        s.produire(s.suivant(), produire)
    assert len(s.tous()) == 1
    assert s.tous()[0]["etat"] == "pret"
    assert sum(p.stat().st_size for p in tmp_path.iterdir()) <= s.limite
    with s.transaction() as db:
        db.execute("UPDATE exports SET creation=creation-?", (31 * JOUR,))
    s.nettoyer()
    assert not s.tous() and not list(tmp_path.glob("*.csv"))
    s.ajouter(Demande(**DEMANDE), "gros", "titre", 0)
    s.produire(s.suivant(), lambda ligne, f, p: f.write(b"x" * 200000))
    assert s.tous()[0]["etat"] == "erreur"
    assert not list(tmp_path.glob("*.part"))


def test_distance_cumulee_sur_plage(api, tmp_path):
    positions = [[i, 0] for i in range(16)]
    positions[7] = None
    preparer_trajet(tmp_path, positions)
    demande = dict(format="json", donnees=["trajectoires"], debut=0.55, fin=2.68)
    lignes = json.loads(obtenir(api, **demande))["trajectoires"]
    joueur = [ligne for ligne in lignes if ligne["joueurId"] == "player_1"]
    assert joueur[0]["distanceCumuleeM"] is None
    assert joueur[-1]["distanceCumuleeM"] == pytest.approx((2.6 - 0.55) * 5)
    assert all(
        ligne["distanceCumuleeM"] is None for ligne in lignes if ligne["joueurId"] == "player_2"
    )


def test_file_publique(tmp_path, monkeypatch):
    debut, suite = Event(), Event()

    def bloquer(ligne, sortie, progression):
        debut.set()
        assert suite.wait(10)
        sortie.write(b"ok")

    monkeypatch.setattr(exports, "generer", bloquer)
    monkeypatch.setenv("EXPORTS_DIR", str(tmp_path / "sortie"))
    monkeypatch.setenv("RESULTATS_DIR", str(tmp_path))
    ecrire(tmp_path)
    with TestClient(app) as client:
        try:
            actif = client.post(URL, json=DEMANDE).json()
            assert debut.wait(3)
            for i in range(1, 6):
                assert client.post(URL, json=DEMANDE | dict(fin=i / 10)).status_code == 202
            assert client.post(URL, json=DEMANDE | dict(fin=0.6)).status_code == 429
            assert client.post(URL, json=DEMANDE).json()["id"] == actif["id"]
            assert client.get(URL + "/" + actif["id"] + "/telechargement").status_code == 409
            assert client.get("/api/health").status_code == 200
        finally:
            suite.set()
