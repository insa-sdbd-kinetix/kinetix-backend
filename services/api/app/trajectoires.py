"""Trajectoires et occupation du terrain à 5 Hz."""

from collections import deque
from decimal import Decimal
from math import dist, floor

from .conversion import Resultat


def position(r: Resultat, joueur: str, t: float):
    point = r.image(t, [joueur])["joueurs"][0]
    return point[:2] if point is not None else None


def echantillons(r, joueur):
    return [position(r, joueur, i / 5) for i in range(floor(r.analyse["duree"] * 5) + 1)]


def carte(r: Resultat, joueur: str):
    cellules = [0] * (16 * 9)
    points = [p for p in echantillons(r, joueur) if p is not None]
    for x, y in points:
        colonne = min(15, max(0, floor(x / 10)))
        ligne = min(8, max(0, floor(y / 10)))
        cellules[ligne * 16 + colonne] += 1

    # Une apparition très brève peut tomber entre deux échantillons.
    if not points:
        points = [image[joueur][:2] for image in r.positions if joueur in image]
    if not points:
        return None
    moyenne = r.bilans_joueurs.get(joueur, {}).get("average_position_m")
    if moyenne is not None:
        echelle = r.participants["metresParUnite"]
        x, y = 8 + moyenne[0] / echelle["x"], 6 + moyenne[1] / echelle["y"]
    else:
        x = sum(p[0] for p in points) / len(points)
        y = sum(p[1] for p in points) / len(points)
    return {
        "colonnes": 16,
        "lignes": 9,
        "cellules": cellules,
        "positionMoyenne": {"x": x, "y": y},
    }


# Adaptation de morceaux() et lisser() de kinetix-vision,
# vision/modules/statistiques/statistiques.py, à 5 images par seconde.
def lisser(points):
    """Produit les centres des fenêtres complètes de 5 points, en mètres."""
    vues = [(i, p) for i, p in enumerate(points) if p is not None]
    if len(vues) < 2:
        return
    fenetre = deque(maxlen=5)
    precedent = None
    for rang, (i, p) in enumerate(vues):
        # Vitesse centrée sur 0,4 s, avec les voisins visibles comme dans la vision.
        a, debut = vues[max(0, rang - 1)]
        b, fin = vues[min(len(vues) - 1, rang + 1)]
        if dist(debut, fin) > 12 * (b - a) / 5:
            fenetre.clear()
            precedent = None
            continue
        if precedent is not None:
            j, q = precedent
            if (i - j) / 5 > 0.5:
                fenetre.clear()
            elif i - j == 2:
                # À 5 Hz, un seul point manquant peut être interpolé.
                fenetre.append(((p[0] + q[0]) / 2, (p[1] + q[1]) / 2))
                if len(fenetre) == 5:
                    yield i - 3, centre(fenetre)
        fenetre.append(p)
        if len(fenetre) == 5:
            yield i - 2, centre(fenetre)
        precedent = i, p


def centre(fenetre):
    return sum(p[0] for p in fenetre) / 5, sum(p[1] for p in fenetre) / 5


def distances_cumulees(r, joueur, debut, instants):
    """Un seul lissage par joueur, même pour un export de tout l'extrait."""
    echelle = r.participants["metresParUnite"]
    metres = [
        None if p is None else ((p[0] - 8) * echelle["x"], (p[1] - 6) * echelle["y"])
        for p in echantillons(r, joueur)
    ]
    # La grille est ancrée à zéro. Seules les longueurs sont découpées aux bornes.
    total = None
    lisses = dict(lisser(metres))
    gauche = debut * 5
    for t in instants:
        droite = t * 5
        while gauche < droite:
            j = floor(gauche)
            borne = min(j + 1, droite)
            if j in lisses and j + 1 in lisses:
                total = (total or 0) + dist(lisses[j], lisses[j + 1]) * (borne - gauche)
            gauche = borne
        yield total


def distance(r, joueur, debut, fin):
    return next(distances_cumulees(r, joueur, debut, [fin]))


def trajectoire(r, joueur, debut, fin):
    origine = Decimal(str(debut))
    points = []
    for i in range(600):
        t = float(origine + Decimal(i) / 5)
        if t >= fin:
            break
        points.append(position(r, joueur, t))
    points.append(position(r, joueur, fin))
    return {
        "analyseId": r.analyse["id"],
        "joueurId": joueur,
        "debut": debut,
        "fin": fin,
        "points": points,
        "distanceM": distance(r, joueur, debut, fin),
    }
