"""
Accès au service de géocodage de la Géoplateforme IGN (Base Adresse Nationale).
https://data.geopf.fr/geocodage/  —  search (adresse → point) et reverse (point → adresse / parcelle).
Les requêtes passent par le gestionnaire réseau de QGIS : le proxy réglé dans QGIS est utilisé.
"""
import json
import re

from qgis.core import (QgsBlockingNetworkRequest, QgsCoordinateReferenceSystem, QgsCoordinateTransform,
                       QgsNetworkAccessManager, QgsPointXY, QgsProject)
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QUrl, QUrlQuery
from qgis.PyQt.QtNetwork import QNetworkReply, QNetworkRequest

URL_BASE = "https://data.geopf.fr/geocodage/"
WGS84 = QgsCoordinateReferenceSystem("EPSG:4326")
L93 = QgsCoordinateReferenceSystem("EPSG:2154")
AGENT = b"QGIS-AdressesBAN/1.0"

TYPES = {"housenumber": "Numéro", "street": "Voie", "locality": "Lieu-dit", "municipality": "Commune"}
ECHELLES = {"housenumber": 1000, "street": 3000, "locality": 5000, "municipality": 25000, "parcel": 1000}


def construire_url(operation, params):
    url = QUrl(URL_BASE + operation)
    q = QUrlQuery()
    for cle, val in params.items():
        if val is None or val == "":
            continue
        if isinstance(val, bool):
            val = "true" if val else "false"
        q.addQueryItem(cle, str(val))
    url.setQuery(q)
    return url


def _requete(url):
    req = QNetworkRequest(url)
    req.setRawHeader(b"User-Agent", AGENT)
    req.setRawHeader(b"Accept", b"application/json")
    return req


def appel_async(operation, params, rappel):
    """Requête non bloquante. rappel(donnees, erreur, code_http) ; rien n'est appelé si la requête est annulée."""
    reponse = QgsNetworkAccessManager.instance().get(_requete(construire_url(operation, params)))

    def fini():
        err = reponse.error()
        code = reponse.attribute(QNetworkRequest.HttpStatusCodeAttribute)
        if err == QNetworkReply.OperationCanceledError:
            reponse.deleteLater()
            return
        donnees, message = None, None
        if err == QNetworkReply.NoError:
            try:
                donnees = json.loads(bytes(reponse.readAll()).decode("utf-8"))
            except ValueError as e:
                message = f"Réponse illisible du service ({e})"
        else:
            message = reponse.errorString()
        reponse.deleteLater()
        rappel(donnees, message, code)

    reponse.finished.connect(fini)
    return reponse


def annuler(reponse):
    """Abort a pending request. Replies already finished are deleted by Qt: ignore them safely."""
    if reponse is None:
        return
    try:
        if not sip.isdeleted(reponse) and reponse.isRunning():
            reponse.abort()
    except RuntimeError:
        pass  # nosec B110 - reply already deleted by Qt, nothing to abort


def appel_bloquant(operation, params, feedback=None):
    """Requête bloquante (pour la barre de recherche QGIS, exécutée dans un fil séparé)."""
    req = QgsBlockingNetworkRequest()
    code = req.get(_requete(construire_url(operation, params)), False, feedback)
    if code != QgsBlockingNetworkRequest.NoError:
        return None
    try:
        return json.loads(bytes(req.reply().content()).decode("utf-8"))
    except ValueError:
        return None


def vers_wgs84(pt, scr):
    if scr == WGS84:
        return QgsPointXY(pt)
    return QgsCoordinateTransform(scr, WGS84, QgsProject.instance()).transform(pt)


def vers_l93(lon, lat):
    p = QgsCoordinateTransform(WGS84, L93, QgsProject.instance()).transform(QgsPointXY(lon, lat))
    return p.x(), p.y()


def normaliser(feature):
    """Résultat de l'API → dictionnaire simple (adresse ou parcelle)."""
    pr = feature.get("properties", {}) or {}
    lon, lat = feature["geometry"]["coordinates"][:2]
    res = {"lon": lon, "lat": lat, "score": pr.get("score"), "distance": pr.get("distance"),
           "nature": pr.get("_type", "address")}
    if res["nature"] == "parcel":
        res.update({
            "type": "parcel", "id": pr.get("id"), "section": pr.get("section"), "numero": pr.get("number"),
            "commune": pr.get("city"), "insee": f"{pr.get('departmentcode', '')}{pr.get('municipalitycode', '')}",
            "prefixe": pr.get("districtcode") if pr.get("districtcode") not in (None, "000") else
            pr.get("oldmunicipalitycode", "000"),
            "geometrie": pr.get("truegeometry"),
        })
        num = (pr.get("number") or "").lstrip("0") or "0"
        res["label"] = f"Parcelle {pr.get('section', '?')} {num} — {pr.get('city', '')}"
    else:
        res.update({
            "type": pr.get("type"), "label": pr.get("label") or pr.get("name"), "id": pr.get("id"),
            "ban_id": pr.get("banId"), "numero": pr.get("housenumber"), "voie": pr.get("street"),
            "cp": pr.get("postcode"), "insee": pr.get("citycode"), "commune": pr.get("city"),
            "contexte": pr.get("context"),
        })
    if pr.get("x") is not None and pr.get("y") is not None:
        res["x"], res["y"] = float(pr["x"]), float(pr["y"])
    else:
        res["x"], res["y"] = vers_l93(lon, lat)
    return res


def libelle_type(res):
    if res.get("type") == "parcel":
        return "Parcelle"
    return TYPES.get(res.get("type"), res.get("type") or "")


_NOMBRE = r"(-?\d+(?:[.,]\d+)?)"
_COORD = re.compile(r"^\s*" + _NOMBRE + r"\s*[,;/ ]\s*" + _NOMBRE + r"\s*$")


def lire_coordonnees(texte):
    """« 49.8974, 2.2901 » (GPS lat, lon) ou « 648952 6977867 » (Lambert 93) → (lon, lat, libellé) ou None."""
    m = _COORD.match(texte or "")
    if not m:
        return None
    brut = m.groups()
    a, b = (float(v.replace(",", ".")) for v in brut)
    if 100000 <= a <= 1300000 and 6000000 <= b <= 7200000:           # Lambert 93 (X, Y)
        p = QgsCoordinateTransform(L93, WGS84, QgsProject.instance()).transform(QgsPointXY(a, b))
        return p.x(), p.y(), f"Lambert 93 : X {a:.2f}  Y {b:.2f}"
    if 100000 <= b <= 1300000 and 6000000 <= a <= 7200000:           # Y, X inversés
        p = QgsCoordinateTransform(L93, WGS84, QgsProject.instance()).transform(QgsPointXY(b, a))
        return p.x(), p.y(), f"Lambert 93 : X {b:.2f}  Y {a:.2f}"
    decimaux = all(("." in v or "," in v) for v in brut)    # « 8 12 » n'est pas pris pour des coordonnées
    if decimaux and -90 <= a <= 90 and -180 <= b <= 180:
        if 40 <= b <= 52 and -6 <= a <= 10:                              # lon, lat inversés (métropole)
            a, b = b, a
        return b, a, f"GPS : {a:.6f}, {b:.6f}"
    return None
