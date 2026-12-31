"""Adaptation du bilan de la vision aux statistiques de football."""

from statistics import mean

from .conversion import Resultat
from .trajectoires import carte


def convertir(valeur, facteur):
    return None if valeur is None else valeur * facteur


def plus_rapide(joueurs):
    mesures = [j for j in joueurs if j.get("top_speed_ms") is not None]
    if not mesures:
        return None
    j = max(mesures, key=lambda j: j["top_speed_ms"])
    return {"joueurId": j["id"], "kmh": j["top_speed_ms"] * 3.6}


def physique_equipe(bilan, joueurs):
    moyennes = [j["distance_per_min_m"] for j in joueurs if j.get("distance_per_min_m") is not None]
    return {
        "distanceKm": convertir(bilan.get("distance_m"), 0.001),
        "vitesseMoyenneKmh": mean(moyennes) * 0.06 if moyennes else None,
        "vitesseMax": plus_rapide(joueurs),
    }


def equipe(bilan):
    if bilan is None:
        return None
    return {
        "buts": bilan.get("goals"),
        "tirs": bilan.get("shots"),
        "tirsCadres": None,
        "tirsContres": None,
        "passes": bilan.get("passes"),
        "tauxPassesReussies": bilan.get("pass_accuracy"),
        "passesCles": None,
        "recuperations": bilan.get("balls_recovered"),
        "recuperationsParTiers": None,
        "entreesSurface": None,
        "possession": convertir(bilan.get("possession"), 100),
        # ball_territory inclut aussi le temps de possession adverse.
        "zonesPossession": None,
    }


def match(r: Resultat):
    joueurs = r.bilans_joueurs
    physique = {}
    for camp in ("a", "b"):
        membres = [joueurs[j["id"]] for j in r.participants["joueurs"] if j["equipe"] == camp]
        physique[camp] = physique_equipe(r.bilans_equipes.get(camp, {}), membres)
    da, db = (physique[c]["distanceKm"] for c in ("a", "b"))
    a, b = (r.bilans_equipes.get(c, {}).get("goals") for c in ("a", "b"))
    actions = r.evenements["evenements"]
    but = next((e for e in reversed(actions) if e["majeur"]), None)
    return {
        "analyseId": r.analyse["id"],
        "sport": "foot",
        "duree": r.analyse["duree"],
        "score": {
            "a": a,
            "b": b,
            "texte": f"{a} – {b}" if a is not None and b is not None else None,
            "detail": None,
            "sets": None,
            "setEnCours": None,
            "jeuEnCours": None,
            "derniereMiseAJour": {"t": but["t"], "libelle": but["libelle"]} if but else None,
        },
        "nombreEvenements": len(actions),
        "typesEvenements": r.evenements["types"],
        "physique": {
            "distanceTotaleKm": da + db if da is not None and db is not None else None,
            "plusRapide": plus_rapide(joueurs.values()),
            "equipes": physique,
        },
        "equipes": {c: equipe(r.bilans_equipes.get(c)) for c in ("a", "b")},
    }


def joueur(r: Resultat, identifiant: str):
    j = r.bilans_joueurs.get(identifiant, {})
    return {
        "analyseId": r.analyse["id"],
        "joueurId": identifiant,
        "physique": {
            "distanceKm": convertir(j.get("distance_m"), 0.001),
            "vitesseMoyenneKmh": convertir(j.get("distance_per_min_m"), 0.06),
            "vitesseMaxKmh": convertir(j.get("top_speed_ms"), 3.6),
            "vitesseMaxT": None,
            "changementsDirection": None,
            "changementsDirectionRapides": None,
        },
        "touches": j.get("touches"),
        "carteChaleur": carte(r, identifiant),
        "evenements": [e for e in r.evenements["evenements"] if e["joueurId"] == identifiant],
        "specifique": {
            "sport": "foot",
            "passesTentees": j.get("passes"),
            "passesReussies": j.get("passes_completed"),
            "tauxPassesReussies": j.get("pass_accuracy"),
            "passesCles": None,
            "tirs": j.get("shots"),
            "tirsCadres": None,
            "buts": j.get("goals"),
            "duelsAeriens": None,
        },
    }
