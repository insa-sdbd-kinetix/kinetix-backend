"""Adaptation des deux sorties du pipeline foot au contrat de kinetix-front."""

from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from itertools import pairwise
from math import isfinite

# Clé du front, code, libellé, filtre.
ACTIONS = {
    "pass": ("passe", "PAS", "Passe", "Passes"),
    "shot": ("tir", "TIR", "Tir", "Tirs"),
    "goal": ("but", "BUT", "But", "Buts"),
    "carry": ("conduite", "CON", "Conduite de balle", "Conduites de balle"),
    "recovery": ("recup", "REC", "Récupération", "Récupérations"),
    "ball_out": ("sortie", "SOR", "Sortie de balle", "Sorties de balle"),
}
EQUIPES = {
    "home": {"nom": "Domicile", "court": "DOM"},
    "away": {"nom": "Extérieur", "court": "EXT"},
}
type Point = tuple[float, float, int]


def camps(teams: dict) -> dict:
    """Le camp a attaque vers la droite, quelle que soit l'équipe à domicile."""
    sens = {"right": "a", "left": "b"}
    resultat = {nom: sens[info["attacks_towards"]] for nom, info in teams.items()}
    if len(resultat) == 1:
        nom = next(iter(resultat))
        resultat["away" if nom == "home" else "home"] = "b" if resultat[nom] == "a" else "a"
    if set(resultat) != set(EQUIPES) or set(resultat.values()) != {"a", "b"}:
        raise ValueError("Sens d'attaque indéterminé")
    return resultat


def journal(identifiant, actions, temps, debut, correspondance, equipes):
    def instant(action):
        indice = action.get("frame_index")
        if indice in temps:
            return temps[indice]
        return round(action["timestamp_s"] - debut, 9)

    evenements = []
    nombres = Counter()
    buts = {"a": 0, "b": 0}
    gauche, droite = equipes["a"]["court"], equipes["b"]["court"]
    for i, action in enumerate(sorted(actions, key=instant)):
        genre = action["type"]
        cle, code, libelle, _ = ACTIONS[genre]
        nombres[genre] += 1
        equipe = correspondance.get(action.get("team"))
        score = tableau = None
        if genre == "goal" and equipe is not None:
            buts[equipe] += 1
            score = f"{buts['a']} – {buts['b']}"
            tableau = f"{gauche} {score} {droite}"
        evenements.append(
            {
                "indice": i,
                "t": instant(action),
                "type": cle,
                "code": code,
                "libelle": libelle,
                "equipe": equipe,
                "joueurId": action.get("player"),
                "majeur": score is not None,
                "score": score,
                "tableau": tableau,
            }
        )
    return {
        "analyseId": identifiant,
        "tableauInitial": f"{gauche} 0 – 0 {droite}",
        "types": [
            {"cle": cle, "libelle": pluriel, "code": code, "nombre": nombres[genre]}
            for genre, (cle, code, _, pluriel) in ACTIONS.items()
            if nombres[genre]
        ],
        "evenements": evenements,
    }


@dataclass
class Resultat:
    analyse: dict
    participants: dict
    evenements: dict
    instants: list[float]
    positions: list[dict[str, Point]]
    bilans_equipes: dict[str, dict]
    bilans_joueurs: dict[str, dict]
    joueurs_connus: set[str]
    fps: float

    def image(self, t, ids):
        i = bisect_right(self.instants, t) - 1
        avant = self.positions[i]
        # La dernière mesure couvre la fraction d'image restante à la fin du clip.
        if self.instants[i] == t or i == len(self.instants) - 1:
            return {"t": t, "joueurs": [avant.get(j) for j in ids], "ballon": avant.get("ball")}
        apres = self.positions[i + 1]
        k = (t - self.instants[i]) / (self.instants[i + 1] - self.instants[i])

        def interpoler(cle):
            if cle not in avant or cle not in apres:
                return None
            x, y, _ = avant[cle]
            xx, yy, _ = apres[cle]
            return (x + (xx - x) * k, y + (yy - y) * k, 0)

        return {"t": t, "joueurs": [interpoler(j) for j in ids], "ballon": interpoler("ball")}

    def segment(self, debut, fin):
        ids = [j["id"] for j in self.participants["joueurs"]]
        images = []
        # Pas décimal exact pour éviter de doubler la borne finale.
        origine = Decimal(str(debut))
        for i in range(600):
            t = float(origine + Decimal(i) / 10)
            if t >= fin:
                break
            images.append(self.image(t, ids))
        images.append(self.image(fin, ids))
        return {
            "analyseId": self.analyse["id"],
            "debut": debut,
            "fin": fin,
            "frequence": 10,
            "joueurs": ids,
            "images": images,
        }


def convertir(
    identifiant: str, meta: dict, frames: Iterable[dict], bilan: dict, date: str
) -> Resultat:
    if meta["sport"] not in ("football", "foot"):
        raise ValueError("Sport non pris en charge")
    dimensions = meta["pitch_dimensions_m"]
    mx, my = dimensions["length"] / 144, dimensions["width"] / 78
    if not all(isfinite(v) and v > 0 for v in (mx, my, meta["fps"])):
        raise ValueError("Dimensions ou fréquence invalides")
    correspondance = camps(bilan["teams"])
    equipes = {camp: EQUIPES[nom] for nom, camp in correspondance.items()}
    temps = {}
    positions = []
    presences = Counter()
    joueurs_connus = set()
    for frame in frames:
        if not positions:
            debut = frame["timestamp_s"]
        temps[frame["frame_index"]] = round(frame["timestamp_s"] - debut, 9)
        points = {}
        for objet in frame["objects"]:
            if objet["type"] == "player" and "id" in objet:
                joueurs_connus.add(objet["id"])
            if objet["type"] not in ("player", "ball") or objet.get("position_m") is None:
                continue
            x, y = objet["position_m"]
            if isfinite(x) and isfinite(y):
                cle = "ball" if objet["type"] == "ball" else objet["id"]
                points[cle] = (8 + x / mx, 6 + y / my, 0)
        positions.append(points)
        presences.update(points.keys())

    instants = list(temps.values())
    if (
        not instants
        or len(instants) != len(positions)
        or any(b <= a for a, b in pairwise(instants))
    ):
        raise ValueError("Images non ordonnées")
    # Le bilan arrondit duration_s au dixième, parfois avant la dernière image.
    duree = bilan["metadata"].get("duration_s")
    if not duree or duree < instants[-1]:
        duree = round(instants[-1] + 1 / meta["fps"], 9)
    if not isfinite(duree) or duree <= 0:
        raise ValueError("Durée incohérente")
    analyse = {
        "id": identifiant,
        "titre": meta.get("video_id") or identifiant,
        "sport": "foot",
        "date": date,
        "debut": debut,
        "fin": round(debut + duree, 9),
        "duree": duree,
        "etat": "terminee",
        "nomFichier": None,
        "graineMiniature": 0,
    }
    participants = {
        "analyseId": identifiant,
        "equipes": equipes,
        "metresParUnite": {"x": mx, "y": my},
        "joueurs": [
            {
                "id": j["id"],
                "numero": j.get("shirt_number"),
                "nom": j["id"],
                "poste": "Poste inconnu",
                "equipe": correspondance[j["team"]],
                "confiance": round(100 * presences[j["id"]] / len(positions), 1),
            }
            for j in bilan["players"]
        ],
    }
    evenements = journal(identifiant, bilan["events"], temps, debut, correspondance, equipes)
    bilans_equipes = {correspondance[n]: stats for n, stats in bilan["teams"].items()}
    bilans_joueurs = {j["id"]: j for j in bilan["players"]}
    joueurs_connus.update(bilans_joueurs)
    joueurs_connus.update(e["player"] for e in bilan["events"] if e.get("player"))
    return Resultat(
        analyse,
        participants,
        evenements,
        instants,
        positions,
        bilans_equipes,
        bilans_joueurs,
        joueurs_connus,
        meta["fps"],
    )
