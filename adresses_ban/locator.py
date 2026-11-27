"""
Recherche d'adresse depuis la barre de recherche de QGIS (en bas à gauche, Ctrl+K).
Préfixe « ban » pour ne chercher que les adresses ; les résultats apparaissent aussi sans préfixe.
"""
import json

from qgis.core import QgsCsException, QgsLocatorFilter, QgsLocatorResult

from .api import appel_bloquant, libelle_type, lire_coordonnees, normaliser, vers_wgs84


class FiltreAdresses(QgsLocatorFilter):
    def __init__(self, ouvrir_resultat):
        super().__init__()
        self.ouvrir_resultat = ouvrir_resultat

    def clone(self):
        return FiltreAdresses(self.ouvrir_resultat)

    def name(self):
        return "adresses_ban"

    def displayName(self):
        return "Adresses (BAN)"

    def prefix(self):
        return "ban"

    def priority(self):
        return QgsLocatorFilter.Medium

    def fetchResults(self, texte, contexte, feedback):
        texte = (texte or "").strip()
        if len(texte) < 4 or feedback.isCanceled():
            return
        coords = lire_coordonnees(texte)
        if coords:
            lon, lat, lib = coords
            self.publier({"lon": lon, "lat": lat, "label": lib, "type": "coordonnees"}, "Aller à ces coordonnées",
                         1.0)
            return
        params = {"q": texte[:200], "limit": 8, "autocomplete": True, "index": "address"}
        try:
            if contexte.targetExtent is not None and not contexte.targetExtent.isEmpty():
                centre = vers_wgs84(contexte.targetExtent.center(), contexte.targetExtentCrs)
                params["lon"], params["lat"] = round(centre.x(), 5), round(centre.y(), 5)
        except QgsCsException:
            pass  # nosec B110 - extent not convertible to WGS84: search without location bias
        donnees = appel_bloquant("search", params, feedback)
        if not donnees or feedback.isCanceled():
            return
        for f in donnees.get("features", []):
            res = normaliser(f)
            self.publier(res, libelle_type(res), res.get("score") or 0)

    def publier(self, res, groupe, score):
        r = QgsLocatorResult()
        r.filter = self
        r.displayString = res["label"]
        r.description = groupe
        r.group = "Adresses BAN"
        r.score = float(score)
        donnees = json.dumps(res)
        if hasattr(r, "setUserData"):
            r.setUserData(donnees)
        else:
            r.userData = donnees
        self.resultFetched.emit(r)

    def triggerResult(self, resultat):
        donnees = resultat.getUserData() if hasattr(resultat, "getUserData") else resultat.userData
        if callable(donnees):
            donnees = donnees()
        try:
            res = json.loads(donnees)
        except (TypeError, ValueError):
            return
        self.ouvrir_resultat(res)
