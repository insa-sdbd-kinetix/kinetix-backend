import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from threading import Barrier, Event

import pytest
from app import main
from app.main import app
from fastapi.testclient import TestClient

client = TestClient(app)


def test_health_repond():
    reponse = client.get("/api/health")
    assert reponse.status_code == 200
    corps = reponse.json()
    assert corps["statut"] == "ok"
    assert set(corps["dependances"]) == {"postgresql", "redis", "stockage_s3"}


def test_health_interroge_les_dependances_en_parallele(monkeypatch):
    # La barrière ne s'ouvre que si les trois essais sont en cours en même temps.
    barriere = Barrier(3, timeout=5)

    def joignable(hote, port):
        barriere.wait()
        return port == 6379

    monkeypatch.setattr(main, "_joignable", joignable)
    assert client.get("/api/health").json()["dependances"] == {
        "postgresql": False,
        "redis": True,
        "stockage_s3": False,
    }


@pytest.fixture(autouse=True)
def dossier(tmp_path, monkeypatch):
    monkeypatch.setenv("RESULTATS_DIR", str(tmp_path))
    return tmp_path


def ecrire(dossier, identifiant="essai", date=1700000000, inverse=True):
    def joueur(n, x, y):
        return {"type": "player", "id": f"player_{n}", "position_m": [x, y]}

    centre = joueur(2, 52.5, 34)
    ballon = {"id": "ball", "type": "ball", "position_m": [0, 0]}
    arbitre = {"type": "referee", "id": "referee_1", "position_m": [1, 1]}
    objets = [
        [centre, joueur(1, 0, 0), arbitre, ballon],
        [joueur(1, 105, 68), centre, {**ballon, "position_m": [105, 68]}],
        [centre],
        [joueur(1, 0, 0), centre, ballon],
    ]
    brut = {
        "metadata": {
            "sport": "football",
            "fps": 5,
            "video_id": "Extrait fictif",
            "pitch_dimensions_m": {"length": 105, "width": 68},
        },
        "frames": [
            {"frame_index": 600 + i, "timestamp_s": 120 + i / 5, "objects": objets[i]}
            for i in range(4)
        ],
    }
    bilan = {
        "metadata": {"duration_s": 0.8},
        "teams": {
            "home": {"attacks_towards": "left" if inverse else "right"},
            "away": {"attacks_towards": "right" if inverse else "left"},
        },
        "players": [
            {"id": "player_1", "team": "away", "shirt_number": None},
            {"id": "player_2", "team": "home", "shirt_number": 10},
        ],
        "events": [
            {
                "type": "goal",
                "frame_index": 603,
                "timestamp_s": 120.6,
                "team": "away",
                "player": "player_1",
            },
            {
                "type": "pass",
                "frame_index": 601,
                "timestamp_s": 120.19,
                "team": "home",
                "player": None,
            },
            {"type": "ball_out", "timestamp_s": 120.4, "team": None, "player": "player_2"},
            {"type": "ball_out", "timestamp_s": 120.5, "team": None, "player": None},
        ],
    }
    (dossier / f"{identifiant}.json").write_text(json.dumps(brut), encoding="utf-8")
    fichier = dossier / f"{identifiant}.analyse.json"
    fichier.write_text(json.dumps(bilan), encoding="utf-8")
    os.utime(fichier, (date, date))


URL = "/api/analyses/essai"


def test_catalogue(dossier):
    ecrire(dossier)
    ecrire(dossier, "ancien", 1600000000)
    (dossier / "orphelin.analyse.json").write_text("{}")
    (dossier / "seul.json").write_text("{}")
    analyses = client.get("/api/analyses").json()
    assert [a["id"] for a in analyses] == ["essai", "ancien"]
    assert (
        client.get(URL).json()
        == analyses[0]
        == {
            "id": "essai",
            "titre": "Extrait fictif",
            "sport": "foot",
            "date": datetime.fromtimestamp(1700000000).date().isoformat(),
            "debut": 120,
            "fin": 120.8,
            "duree": 0.8,
            "etat": "terminee",
            "nomFichier": None,
            "graineMiniature": 0,
        }
    )
    assert client.get("/api/analyses?sport=foot&etat=terminee&limite=1").json() == analyses[:1]
    assert client.get("/api/analyses?sport=volley").json() == []
    assert client.get("/api/analyses?etat=en_cours").json() == []
    assert client.get("/api/analyses/orphelin").status_code == 404


def test_sans_configuration(monkeypatch):
    monkeypatch.delenv("RESULTATS_DIR")
    assert client.get("/api/analyses").json() == []
    assert client.get(URL).status_code == 404


def test_participants_et_invalidation_du_cache(dossier):
    ecrire(dossier)
    p = client.get(URL + "/participants").json()
    assert p["analyseId"] == "essai"
    assert p["equipes"]["a"]["nom"] == "Extérieur"
    assert p["metresParUnite"] == {"x": 105 / 144, "y": 68 / 78}
    assert [(j["id"], j["equipe"], j["numero"], j["confiance"]) for j in p["joueurs"]] == [
        ("player_1", "a", None, 75),
        ("player_2", "b", 10, 100),
    ]
    ecrire(dossier, date=1700000001, inverse=False)
    assert client.get(URL + "/participants").json()["joueurs"][0]["equipe"] == "b"
    assert client.get(URL + "/evenements").json()["evenements"][0]["equipe"] == "a"


def test_requetes_simultanees_un_seul_chargement(dossier, monkeypatch):
    ecrire(dossier)
    appels = []

    def convertir(*args):
        appels.append(args[0])
        time.sleep(0.1)
        return conversion(*args)

    conversion = main.convertir
    monkeypatch.setattr(main, "convertir", convertir)
    routes = ["", "/participants", "/evenements", "/tracking?debut=0&fin=0.5"]
    with ThreadPoolExecutor(4) as executeur:
        reponses = list(executeur.map(lambda route: client.get(URL + route), routes))
    assert [r.status_code for r in reponses] == [200] * 4
    assert appels == ["essai"]


def test_health_pendant_la_lecture_des_images(dossier, monkeypatch):
    ecrire(dossier)
    debut, reprise = Event(), Event()
    conversion = main.convertir

    def convertir(identifiant, meta, frames, bilan, date):
        assert iter(frames) is frames
        debut.set()
        assert reprise.wait(5)
        return conversion(identifiant, meta, frames, bilan, date)

    monkeypatch.setattr(main, "convertir", convertir)
    attendu = client.get("/api/health").json()
    with ThreadPoolExecutor(2) as executeur:
        chargement = executeur.submit(client.get, URL)
        try:
            assert debut.wait(5)
            health = executeur.submit(client.get, "/api/health").result(timeout=3)
            assert health.status_code == 200
            assert health.json() == attendu
        finally:
            reprise.set()
        assert chargement.result().status_code == 200


def test_metadonnees_apres_les_images(dossier):
    ecrire(dossier)
    source = dossier / "essai.json"
    brut = json.loads(source.read_text())
    source.write_text(json.dumps({"frames": brut["frames"], "metadata": brut["metadata"]}))
    assert client.get(URL).json()["titre"] == "Extrait fictif"
    assert client.get(URL + "/participants").json()["joueurs"][0]["confiance"] == 75


@pytest.mark.parametrize("erreur", ["vide", "doublon", "tronque"])
def test_images_invalides(dossier, erreur):
    ecrire(dossier)
    source = dossier / "essai.json"
    brut = json.loads(source.read_text())
    if erreur == "vide":
        brut["frames"] = []
    elif erreur == "doublon":
        brut["frames"][1]["frame_index"] = brut["frames"][0]["frame_index"]
    contenu = json.dumps(brut)
    source.write_text(contenu[:-1] if erreur == "tronque" else contenu)
    assert client.get(URL).status_code == 500
    assert client.get("/api/analyses").json() == []


def test_journal(dossier):
    ecrire(dossier)
    journal = client.get(URL + "/evenements").json()
    actions = journal["evenements"]
    assert [(e["indice"], e["t"], e["equipe"], e["joueurId"]) for e in actions] == [
        (0, 0.2, "b", None),
        (1, 0.4, None, "player_2"),
        (2, 0.5, None, None),
        (3, 0.6, "a", "player_1"),
    ]
    assert {t["cle"]: t["nombre"] for t in journal["types"]} == {"but": 1, "passe": 1, "sortie": 2}
    assert actions[0]["score"] is None and not actions[0]["majeur"]
    assert actions[-1]["tableau"] == "EXT 1 – 0 DOM"
    assert actions[-1]["majeur"]


def test_tracking(dossier):
    ecrire(dossier)
    segment = client.get(URL + "/tracking?debut=0&fin=2").json()
    assert segment["frequence"] == 10 and segment["fin"] == 0.8
    assert segment["joueurs"] == ["player_1", "player_2"]
    images = segment["images"]
    assert [im["t"] for im in images] == [i / 10 for i in range(9)]
    assert [im["joueurs"][0] for im in images[:7]] == [
        [8, 6, 0],
        [80, 45, 0],
        [152, 84, 0],
        None,
        None,
        None,
        [8, 6, 0],
    ]
    for im in images:
        assert im["ballon"] == im["joueurs"][0]
        assert im["joueurs"][1] == [80, 45, 0]
    gauche = client.get(URL + "/tracking?debut=0.01&fin=0.25").json()["images"]
    droite = client.get(URL + "/tracking?debut=0.25&fin=0.7").json()["images"]
    assert [im["t"] for im in gauche] == [0.01, 0.11, 0.21, 0.25]
    assert gauche[-1] == droite[0]
    assert client.get(URL + "/tracking?debut=0&fin=60").status_code == 200


@pytest.mark.parametrize(
    "fenetre",
    [
        "-1&fin=1",
        "0&fin=0",
        "0.8&fin=1",
        "0&fin=60.01",
        "0&fin=nan",
        "0&fin=inf",
        "0",
        "0.5&fin=0.1",
    ],
)
def test_fenetre_invalide(dossier, fenetre):
    ecrire(dossier)
    assert client.get(URL + "/tracking?debut=" + fenetre).status_code == 422


def test_resultat_invalide(dossier):
    ecrire(dossier)
    (dossier / "essai.json").write_text("{")
    assert client.get(URL).status_code == 500
    ecrire(dossier, "lisible")
    assert [a["id"] for a in client.get("/api/analyses").json()] == ["lisible"]


def test_minute_complete(dossier):
    ecrire(dossier)
    source = dossier / "essai.json"
    brut = json.loads(source.read_text())
    brut["frames"] = [
        {"frame_index": 600 + i, "timestamp_s": 120 + i / 5, "objects": []} for i in range(301)
    ]
    source.write_text(json.dumps(brut))
    fichier = dossier / "essai.analyse.json"
    bilan = json.loads(fichier.read_text())
    bilan["metadata"]["duration_s"] = 60.2
    fichier.write_text(json.dumps(bilan))
    images = client.get(URL + "/tracking?debut=0.1&fin=60.1").json()["images"]
    assert [im["t"] for im in images] == [i / 10 for i in range(1, 602)]


@pytest.mark.parametrize("route", ["", "/participants", "/evenements", "/tracking?debut=0&fin=1"])
def test_analyse_inconnue(route):
    assert client.get("/api/analyses/inexistante" + route).status_code == 404


def test_identifiant_invalide():
    assert client.get("/api/analyses/a.b").status_code == 400
