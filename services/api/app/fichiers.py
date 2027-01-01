"""Écriture progressive des exports foot. Les colonnes sont communes au CSV et au JSON."""

import csv
import json
from decimal import Decimal
from io import TextIOWrapper
from itertools import count
from zipfile import ZIP_DEFLATED, ZipFile

from . import statistiques
from .trajectoires import distances_cumulees, position

COLONNES = {
    "positions": "analyseId tempsS type joueurId equipe xM yM",
    "trajectoires": "analyseId joueurId equipe tempsS xM yM distanceCumuleeM",
    "stats-generales": (
        "analyseId equipe nomEquipe dureeS buts tirs tirsCadres tirsContres passes passesCles "
        "tauxPassesReussies recuperations recuperationsDefensives recuperationsMilieu "
        "recuperationsOffensives entreesSurface possessionPct possessionDefensivePct "
        "possessionMilieuPct possessionOffensivePct distanceKm vitesseMoyenneKmh "
        "vitesseMaxKmh joueurPlusRapideId"
    ),
    "stats-joueurs": (
        "analyseId joueurId equipe numero confiancePct tempsSuiviS distanceKm vitesseMoyenneKmh "
        "vitesseMaxKmh instantVitesseMaxS changementsDirection changementsDirectionRapides touches "
        "passesTentees passesReussies tauxPassesReussies passesCles tirs tirsCadres buts "
        "duelsAeriensDisputes duelsAeriensGagnes positionMoyenneXM positionMoyenneYM"
    ),
}


def metres(r, point):
    if point is None:
        return None, None
    e = r.participants["metresParUnite"]
    return round((point[0] - 8) * e["x"], 9), round((point[1] - 6) * e["y"], 9)


def lignes_positions(r, debut, fin, joueurs):
    # Sélectionner des images source, sans jamais appeler l'interpolation du tracking.
    cadence = min(25, r.fps)
    origine = None
    rang = 0
    objets = [(j, info.get("equipe")) for j, info in joueurs.items()]
    for t, image in zip(r.instants, r.positions, strict=True):
        if t < debut:
            continue
        if t > fin:
            break
        if origine is None:
            origine = t
        if t - origine + 1e-9 < rang / cadence:
            continue
        rang = int((t - origine + 1e-9) * cadence) + 1
        for j, camp in objets:
            yield r.analyse["id"], t, "joueur", j, camp, *metres(r, image.get(j))
        yield r.analyse["id"], t, "ballon", None, None, *metres(r, image.get("ball"))


def grille(debut, fin):
    origine = Decimal(str(debut))
    for k in count():
        t = float(origine + Decimal(k) / 5)
        if t >= fin:
            break
        yield t
    yield fin


def lignes_trajectoires(r, debut, fin, joueurs):
    for j, info in joueurs.items():
        distances = distances_cumulees(r, j, debut, grille(debut, fin))
        for t, distance in zip(grille(debut, fin), distances, strict=True):
            yield (
                r.analyse["id"],
                j,
                info.get("equipe"),
                t,
                *metres(r, position(r, j, t)),
                distance,
            )


def lignes_generales(r):
    bilan = statistiques.match(r)
    for camp, equipe in bilan["equipes"].items():
        e = equipe or {}
        p = bilan["physique"]["equipes"][camp]
        rapide = p["vitesseMax"] or {}
        yield (
            bilan["analyseId"],
            camp,
            r.participants["equipes"][camp]["nom"],
            bilan["duree"],
            e.get("buts"),
            e.get("tirs"),
            e.get("tirsCadres"),
            e.get("tirsContres"),
            e.get("passes"),
            e.get("passesCles"),
            e.get("tauxPassesReussies"),
            e.get("recuperations"),
            *(e.get("recuperationsParTiers") or (None,) * 3),
            e.get("entreesSurface"),
            e.get("possession"),
            *(e.get("zonesPossession") or (None,) * 3),
            p["distanceKm"],
            p["vitesseMoyenneKmh"],
            rapide.get("kmh"),
            rapide.get("joueurId"),
        )


def lignes_joueurs(r, joueurs):
    for j, info in joueurs.items():
        stats = statistiques.joueur(r, j)
        p, s = stats["physique"], stats["specifique"]
        duels = s["duelsAeriens"] or {}
        carte = stats["carteChaleur"]
        moyenne = carte["positionMoyenne"] if carte else None
        yield (
            r.analyse["id"],
            j,
            info.get("equipe"),
            info.get("numero"),
            info.get("confiance"),
            r.bilans_joueurs.get(j, {}).get("time_tracked_s"),
            p["distanceKm"],
            p["vitesseMoyenneKmh"],
            p["vitesseMaxKmh"],
            p["vitesseMaxT"],
            p["changementsDirection"],
            p["changementsDirectionRapides"],
            stats["touches"],
            s["passesTentees"],
            s["passesReussies"],
            s["tauxPassesReussies"],
            s["passesCles"],
            s["tirs"],
            s["tirsCadres"],
            s["buts"],
            duels.get("disputes"),
            duels.get("gagnes"),
            *metres(r, (moyenne["x"], moyenne["y"]) if moyenne else None),
        )


def lignes(r, demande, type_donnee):
    joueurs = {j["id"]: j for j in r.participants["joueurs"]}
    for j in sorted(r.joueurs_connus - joueurs.keys()):
        joueurs[j] = {}
    if type_donnee == "positions":
        return lignes_positions(r, demande.debut, demande.fin, joueurs)
    if type_donnee == "trajectoires":
        return lignes_trajectoires(r, demande.debut, demande.fin, joueurs)
    if type_donnee == "stats-generales":
        return lignes_generales(r)
    return lignes_joueurs(r, joueurs)


def cellule(v):
    if isinstance(v, float):
        return str(v).replace(".", ",")
    # Les identifiants et noms issus des données ne sont jamais des formules Excel.
    if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + v
    return v


def ecrire_csv(sortie, colonnes, valeurs):
    texte = TextIOWrapper(sortie, encoding="utf-8-sig", newline="")
    try:
        table = csv.writer(texte, delimiter=";")
        table.writerow(colonnes)
        table.writerows(map(cellule, ligne) for ligne in valeurs)
    finally:
        texte.detach()


def ecrire(sortie, r, demande, progression):
    types = demande.donnees
    if demande.format == "json":
        meta = dict(analyseId=demande.analyseId, sport="foot", debut=demande.debut, fin=demande.fin)
        sortie.write(json.dumps(meta)[:-1].encode())
        for i, nom in enumerate(types):
            sortie.write(f',"{nom}":['.encode())
            colonnes = COLONNES[nom].split()
            for n, ligne in enumerate(lignes(r, demande, nom)):
                if n:
                    sortie.write(b",")
                objet = dict(zip(colonnes, ligne, strict=True))
                sortie.write(json.dumps(objet, allow_nan=False, separators=(",", ":")).encode())
            sortie.write(b"]")
            progression(i + 1)
        sortie.write(b"}")
    elif len(types) == 1:
        nom = types[0]
        ecrire_csv(sortie, COLONNES[nom].split(), lignes(r, demande, nom))
    else:
        with ZipFile(sortie, "w", compression=ZIP_DEFLATED) as archive:
            for i, nom in enumerate(types):
                with archive.open(nom + ".csv", "w") as fichier:
                    ecrire_csv(fichier, COLONNES[nom].split(), lignes(r, demande, nom))
                progression(i + 1)
