"""
Géocodage d'une table d'adresses (Excel, CSV… ouverte dans QGIS) vers une couche de points temporaire.
Les requêtes partent en parallèle (6 à la fois, sous la limite de 50 requêtes/s du service) sans bloquer QGIS.
"""
import time

from qgis.core import (QgsCategorizedSymbolRenderer, QgsFeature, QgsFeatureRequest, QgsField, QgsFields,
                       QgsGeometry, QgsMarkerSymbol, QgsPointXY, QgsRendererCategory, QgsVectorLayer)
from qgis.PyQt.QtCore import QObject, QTimer, QVariant, pyqtSignal

from .api import annuler, appel_async, libelle_type, normaliser

EN_PARALLELE = 6
ESSAIS_MAX = 4
OK, A_VERIFIER, NON_TROUVE = "OK", "À vérifier", "Non trouvé"
COULEURS_STATUT = {OK: "#2e7d32", A_VERIFIER: "#fb8c00"}

CHAMPS_BAN = [
    ("ban_statut", QVariant.String), ("ban_motif", QVariant.String), ("ban_adresse", QVariant.String),
    ("ban_score", QVariant.Double), ("ban_precision", QVariant.String), ("ban_cp", QVariant.String),
    ("ban_commune", QVariant.String), ("ban_insee", QVariant.String), ("ban_id", QVariant.String),
    ("ban_x_l93", QVariant.Double), ("ban_y_l93", QVariant.Double),
    ("ban_lat", QVariant.Double), ("ban_lon", QVariant.Double), ("ban_requete", QVariant.String),
]


def texte_valeur(v):
    if v is None or (hasattr(v, "isNull") and v.isNull()):
        return ""
    s = str(v).strip()
    if s.upper() in ("NULL", "NONE"):
        return ""
    if s.endswith(".0") and s[:-2].isdigit():     # code postal lu comme nombre dans Excel : 80000.0
        s = s[:-2]
    return s


class GeocodageLot(QObject):
    progression = pyqtSignal(int, int)       # traités, total
    termine = pyqtSignal(object, dict)       # couche (ou None si annulé), statistiques

    def __init__(self, couche, champs_requete, score_min, selection_seule, nom_sortie, parent=None):
        super().__init__(parent)
        self.couche = couche
        self.score_min = score_min
        self.nom_sortie = nom_sortie
        self.annule = False
        self.en_cours = {}
        self.debut = time.time()
        req = QgsFeatureRequest()
        entites = couche.getSelectedFeatures(req) if selection_seule else couche.getFeatures(req)
        self.lignes = []
        for f in entites:
            morceaux = [texte_valeur(f[c]) for c in champs_requete if c]
            requete = " ".join(m for m in morceaux if m)
            self.lignes.append({"attrs": f.attributes(), "requete": requete, "res": None, "essais": 0})
        self.a_faire = list(range(len(self.lignes)))
        self.faits = 0

    def lancer(self):
        if not self.lignes:
            self.termine.emit(None, {"total": 0})
            return
        self.progression.emit(0, len(self.lignes))
        self.alimenter()

    def annuler(self):
        self.annule = True
        self.a_faire.clear()
        for rep in list(self.en_cours.values()):
            annuler(rep)
        self.en_cours.clear()
        self.termine.emit(None, {"annule": True})

    def alimenter(self):
        while not self.annule and self.a_faire and len(self.en_cours) < EN_PARALLELE:
            i = self.a_faire.pop(0)
            ligne = self.lignes[i]
            if len(ligne["requete"]) < 3:
                ligne["res"] = "vide"
                self.une_de_plus()
                continue
            params = {"q": ligne["requete"][:200], "limit": 1, "autocomplete": False, "index": "address"}
            self.en_cours[i] = appel_async("search", params, lambda d, e, c, i=i: self.reponse(i, d, e, c))

    def reponse(self, i, donnees, erreur, code):
        self.en_cours.pop(i, None)
        if self.annule:
            return
        ligne = self.lignes[i]
        if erreur and ligne["essais"] < ESSAIS_MAX and (code in (429, 502, 503, 504) or code is None):
            ligne["essais"] += 1                       # service saturé ou coupure : on réessaie un peu plus tard
            QTimer.singleShot(1000 * ligne["essais"], lambda i=i: self.relancer(i))
            return
        if erreur:
            ligne["res"] = f"erreur : {erreur}"
        else:
            feats = (donnees or {}).get("features") or []
            ligne["res"] = normaliser(feats[0]) if feats else None
        self.une_de_plus()

    def relancer(self, i):
        if not self.annule:
            self.a_faire.insert(0, i)
            self.alimenter()

    def une_de_plus(self):
        self.faits += 1
        self.progression.emit(self.faits, len(self.lignes))
        if self.faits >= len(self.lignes):
            self.creer_couche()
        else:
            QTimer.singleShot(0, self.alimenter)

    def statut(self, res):
        if isinstance(res, str):
            return NON_TROUVE, "Adresse vide" if res == "vide" else res
        if res is None:
            return NON_TROUVE, "Aucun résultat"
        motifs = []
        if (res.get("score") or 0) < self.score_min:
            motifs.append(f"score faible ({res['score']:.2f})")
        if res.get("type") != "housenumber":
            motifs.append(f"précision : {libelle_type(res).lower()}")
        return (A_VERIFIER, " ; ".join(motifs)) if motifs else (OK, "")

    def creer_couche(self):
        champs = QgsFields(self.couche.fields())
        noms = set(champs.names())
        ajout = []
        for nom, typ in CHAMPS_BAN:
            nom_final = nom if nom not in noms else nom + "_2"
            ajout.append(QgsField(nom_final, typ))
        sortie = QgsVectorLayer("Point?crs=EPSG:2154", self.nom_sortie, "memory")
        pr = sortie.dataProvider()
        pr.addAttributes(list(champs) + ajout)
        sortie.updateFields()
        stats = {"total": len(self.lignes), OK: 0, A_VERIFIER: 0, NON_TROUVE: 0}
        feats = []
        for ligne in self.lignes:
            res = ligne["res"]
            statut, motif = self.statut(res)
            stats[statut] += 1
            f = QgsFeature(sortie.fields())
            if isinstance(res, dict):
                f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(res["x"], res["y"])))
                ban = [statut, motif, res.get("label"), round(res.get("score") or 0, 3), libelle_type(res),
                       res.get("cp"), res.get("commune"), res.get("insee"), res.get("ban_id") or res.get("id"),
                       round(res["x"], 2), round(res["y"], 2), round(res["lat"], 7), round(res["lon"], 7),
                       ligne["requete"]]
            else:
                ban = [statut, motif] + [None] * (len(CHAMPS_BAN) - 3) + [ligne["requete"]]
            f.setAttributes(list(ligne["attrs"]) + ban)
            feats.append(f)
        pr.addFeatures(feats)
        sortie.updateExtents()
        nom_statut = ajout[0].name()
        cats = [QgsRendererCategory(st, QgsMarkerSymbol.createSimple(
            {"name": "circle", "color": c, "outline_color": "#ffffff", "outline_width": "0.4", "size": "3"}), st)
            for st, c in COULEURS_STATUT.items()]
        sortie.setRenderer(QgsCategorizedSymbolRenderer(nom_statut, cats))
        stats["duree"] = time.time() - self.debut
        self.termine.emit(sortie, stats)
