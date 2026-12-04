from app.main import app
from fastapi.testclient import TestClient

client = TestClient(app)


def test_health_repond():
    reponse = client.get("/api/health")
    assert reponse.status_code == 200
    corps = reponse.json()
    assert corps["statut"] == "ok"
    assert set(corps["dependances"]) == {"postgresql", "redis", "stockage_s3"}


def test_analyse_demo():
    reponse = client.get("/api/analyses/demo")
    assert reponse.status_code == 200
    assert reponse.json()["metadata"]["sport"] == "football"


def test_analyse_inconnue():
    assert client.get("/api/analyses/inexistante").status_code == 404


def test_identifiant_invalide():
    assert client.get("/api/analyses/a.b").status_code == 400
