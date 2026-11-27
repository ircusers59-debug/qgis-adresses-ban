"""
Panneau « Adresses BAN » : recherche avec suggestions, identification au clic (adresse + parcelle),
historique avec copie rapide, géocodage d'un fichier d'adresses.
"""
import html
import json
import re
import time

from qgis.core import (QgsCoordinateTransform, QgsCsException, QgsFeature, QgsField, QgsGeometry,
                       QgsMapLayerProxyModel, QgsMarkerSymbol, QgsPointXY, QgsProject, QgsSettings,
                       QgsSingleSymbolRenderer, QgsVectorLayer, QgsWkbTypes)
from qgis.gui import (QgsFieldComboBox, QgsMapLayerComboBox, QgsMapToolEmitPoint, QgsRubberBand,
                      QgsVertexMarker)
from qgis.PyQt.QtCore import QEvent, QTimer, QUrl, QVariant, Qt
from qgis.PyQt.QtGui import QColor, QDesktopServices
from qgis.PyQt.QtWidgets import (QApplication, QCheckBox, QComboBox, QDockWidget, QDoubleSpinBox, QFormLayout,
                                 QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                                 QListWidgetItem, QProgressBar, QPushButton, QScrollArea, QTabWidget,
                                 QVBoxLayout, QWidget)

from .api import ECHELLES, WGS84, appel_async, libelle_type, lire_coordonnees, normaliser, vers_l93
from .lot import A_VERIFIER, NON_TROUVE, OK, GeocodageLot

CLE = "adresses_ban/"
HISTO_MAX = 50
GRIS = "#9e9e9e"
FILTRES_TYPE = [("Tout", ""), ("Numéro", "housenumber"), ("Voie", "street"), ("Lieu-dit", "locality"),
                ("Commune", "municipality")]
PROP_REPERES = "adresses_ban_reperes"


class PanneauAdresses(QDockWidget):
    def __init__(self, iface):
        super().__init__("Adresses BAN", iface.mainWindow())
        self.setObjectName("PanneauAdressesBAN")
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.reglages = QgsSettings()
        self.rep_sugg = None
        self.rep_clic = []
        self.courant = None          # contenu de la fiche affichée
        self.marqueur = None
        self.bande_parcelle = None
        self.lot = None

        self.minuteur = QTimer(self)
        self.minuteur.setSingleShot(True)
        self.minuteur.setInterval(300)
        self.minuteur.timeout.connect(self.suggerer)

        self.outil = QgsMapToolEmitPoint(self.canvas)
        self.outil.setCursor(Qt.WhatsThisCursor)
        self.outil.canvasClicked.connect(self.carte_cliquee)
        self.outil.deactivated.connect(lambda: self.b_clic.setChecked(False))

        onglets = QTabWidget()
        onglets.addTab(self.onglet_adresse(), "Adresse")
        onglets.addTab(self.onglet_historique(), "Historique")
        onglets.addTab(self.onglet_fichier(), "Fichier")
        self.onglets = onglets
        zone = QScrollArea()
        zone.setWidgetResizable(True)
        zone.setWidget(onglets)
        self.setWidget(zone)
        self.afficher_fiche()
        self.charger_historique()

    # ================================================================== onglet Adresse
    def onglet_adresse(self):
        w = QWidget()
        lay = QVBoxLayout(w)

        gb = QGroupBox("Aller à une adresse")
        lg = QVBoxLayout(gb)
        ligne = QHBoxLayout()
        self.ed_recherche = QLineEdit()
        self.ed_recherche.setPlaceholderText("Adresse, ou coordonnées GPS / Lambert 93…")
        self.ed_recherche.setClearButtonEnabled(True)
        self.ed_recherche.setToolTip("Exemples :\n  8 bd du port amiens\n  49.8974, 2.2901   (GPS)\n"
                                     "  648952 6977867   (Lambert 93)\nFlèche bas pour parcourir les suggestions.")
        self.ed_recherche.textEdited.connect(lambda _t: self.minuteur.start())
        self.ed_recherche.returnPressed.connect(self.valider)
        self.ed_recherche.installEventFilter(self)
        b_go = QPushButton("Aller")
        b_go.clicked.connect(self.valider)
        ligne.addWidget(self.ed_recherche, 1)
        ligne.addWidget(b_go)
        lg.addLayout(ligne)
        ligne2 = QHBoxLayout()
        self.cmb_type = QComboBox()
        for lib, val in FILTRES_TYPE:
            self.cmb_type.addItem(lib, val)
        self.cmb_type.setCurrentIndex(int(self.reglages.value(CLE + "filtre_type", 0)))
        self.cmb_type.currentIndexChanged.connect(lambda i: (self.reglages.setValue(CLE + "filtre_type", i),
                                                             self.suggerer()))
        self.cb_proche = QCheckBox("Priorité aux résultats proches de la carte")
        self.cb_proche.setChecked(self.reglages.value(CLE + "proche", True, type=bool))
        self.cb_proche.toggled.connect(lambda v: self.reglages.setValue(CLE + "proche", v))
        ligne2.addWidget(QLabel("Type :"))
        ligne2.addWidget(self.cmb_type)
        ligne2.addWidget(self.cb_proche, 1)
        lg.addLayout(ligne2)
        self.lst_sugg = QListWidget()
        self.lst_sugg.setMaximumHeight(170)
        self.lst_sugg.setVisible(False)
        self.lst_sugg.itemActivated.connect(self.choisir)
        self.lst_sugg.itemClicked.connect(self.choisir)
        lg.addWidget(self.lst_sugg)
        self.lab_etat = QLabel()
        self.lab_etat.setStyleSheet(f"color: {GRIS};")
        lg.addWidget(self.lab_etat)
        lay.addWidget(gb)

        gb_c = QGroupBox("Identifier sur la carte")
        lc = QVBoxLayout(gb_c)
        self.b_clic = QPushButton("Cliquer sur la carte → adresse la plus proche")
        self.b_clic.setCheckable(True)
        self.b_clic.toggled.connect(self.basculer_outil)
        self.cb_parcelle = QCheckBox("Afficher aussi la parcelle cadastrale")
        self.cb_parcelle.setChecked(self.reglages.value(CLE + "parcelle", True, type=bool))
        self.cb_parcelle.toggled.connect(lambda v: self.reglages.setValue(CLE + "parcelle", v))
        lc.addWidget(self.b_clic)
        lc.addWidget(self.cb_parcelle)
        lay.addWidget(gb_c)

        gb_r = QGroupBox("Résultat")
        lr = QVBoxLayout(gb_r)
        self.fiche = QLabel()
        self.fiche.setWordWrap(True)
        self.fiche.setTextFormat(Qt.RichText)
        self.fiche.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.fiche.setMinimumHeight(90)
        self.fiche.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        lr.addWidget(self.fiche)
        grille = QGridLayout()
        self.boutons_fiche = []
        for i, (texte, action, aide) in enumerate([
            ("Copier l'adresse", self.copier_adresse, "Adresse complète"),
            ("Copier X Y (L93)", self.copier_l93, "Coordonnées Lambert 93 : X Y"),
            ("Copier GPS", self.copier_gps, "Latitude, longitude (format Google Maps)"),
            ("Tout copier", self.copier_tout, "Adresse, parcelle et coordonnées"),
            ("Google Maps", self.ouvrir_maps, "Ouvrir le point dans Google Maps"),
            ("Street View", self.ouvrir_street_view, "Ouvrir Google Street View à cet endroit"),
            ("Enregistrer le point", self.enregistrer_point,
             "Ajouter le point à la couche temporaire « Adresses repérées »"),
            ("Effacer le repère", self.effacer_repere, "Retirer le repère de la carte"),
        ]):
            b = QPushButton(texte)
            b.setToolTip(aide)
            b.clicked.connect(action)
            grille.addWidget(b, i // 2, i % 2)
            if texte != "Effacer le repère":
                self.boutons_fiche.append(b)
        lr.addLayout(grille)
        lay.addWidget(gb_r)
        lay.addStretch(1)
        return w

    def eventFilter(self, obj, ev):
        if obj is self.ed_recherche and ev.type() == QEvent.KeyPress and ev.key() == Qt.Key_Down \
                and self.lst_sugg.count():
            self.lst_sugg.setFocus()
            self.lst_sugg.setCurrentRow(0)
            return True
        return super().eventFilter(obj, ev)

    # ------------------------------------------------------------------ recherche
    def params_recherche(self, texte, autocomplete):
        p = {"q": texte[:200], "limit": 8, "autocomplete": autocomplete, "index": "address",
             "type": self.cmb_type.currentData()}
        if self.cb_proche.isChecked():
            try:
                c = QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(), WGS84,
                                           QgsProject.instance()).transform(self.canvas.extent().center())
                if -180 <= c.x() <= 180 and -90 <= c.y() <= 90:
                    p["lon"], p["lat"] = round(c.x(), 5), round(c.y(), 5)
            except QgsCsException:
                pass  # nosec B110 - map centre outside WGS84 range: search without location bias
        return p

    def suggerer(self, autocomplete=True, puis_aller=False):
        texte = self.ed_recherche.text().strip()
        if self.rep_sugg is not None:
            self.rep_sugg.abort()
            self.rep_sugg = None
        coords = lire_coordonnees(texte)
        if coords:
            lon, lat, lib = coords
            self.remplir_suggestions([{"type": "coordonnees", "lon": lon, "lat": lat, "label": lib}])
            if puis_aller:
                self.aller(self.lst_sugg.item(0).data(Qt.UserRole))
            return
        if len(texte) < 3:
            self.remplir_suggestions([])
            self.lab_etat.setText("")
            return
        self.lab_etat.setText("Recherche…")

        def recu(donnees, erreur, _code):
            self.rep_sugg = None
            if erreur:
                self.lab_etat.setText(f"⚠ Service indisponible : {erreur}")
                return
            res = [normaliser(f) for f in (donnees or {}).get("features", [])]
            self.remplir_suggestions(res)
            if not res and autocomplete and not puis_aller:
                self.suggerer(autocomplete=False)          # mot incomplet : recherche classique
                return
            self.lab_etat.setText("" if res else "Aucune adresse trouvée")
            if puis_aller and res:
                self.aller(res[0])

        self.rep_sugg = appel_async("search", self.params_recherche(texte, autocomplete), recu)

    def remplir_suggestions(self, resultats):
        self.lst_sugg.clear()
        for r in resultats:
            if r.get("type") == "coordonnees":
                it = QListWidgetItem(f"📍 Aller à ces coordonnées — {r['label']}")
            else:
                it = QListWidgetItem(f"{r['label']}   ·   {libelle_type(r)}")
                it.setToolTip(f"{r.get('contexte') or ''}\nScore : {(r.get('score') or 0):.2f}")
            it.setData(Qt.UserRole, r)
            self.lst_sugg.addItem(it)
        self.lst_sugg.setVisible(bool(resultats))

    def valider(self):
        self.minuteur.stop()
        it = self.lst_sugg.currentItem() if self.lst_sugg.hasFocus() else None
        if it is not None:
            self.choisir(it)
        else:
            self.suggerer(autocomplete=False, puis_aller=True)

    def choisir(self, item):
        res = item.data(Qt.UserRole)
        if res:
            self.aller(res)

    # ------------------------------------------------------------------ aller / identifier
    def vers_carte(self, lon, lat):
        return QgsCoordinateTransform(WGS84, self.canvas.mapSettings().destinationCrs(),
                                      QgsProject.instance()).transform(QgsPointXY(lon, lat))

    def centrer(self, lon, lat, echelle):
        self.canvas.setCenter(self.vers_carte(lon, lat))
        self.canvas.zoomScale(echelle)
        self.canvas.refresh()

    def aller(self, res, ajouter_historique=True):
        """Zoom sur un résultat (adresse, ou coordonnées → identification de l'adresse à cet endroit)."""
        if res.get("type") == "coordonnees":
            self.centrer(res["lon"], res["lat"], 1000)
            self.identifier(QgsPointXY(res["lon"], res["lat"]), origine=res["label"])
            return
        self.effacer_parcelle()
        self.centrer(res["lon"], res["lat"], ECHELLES.get(res.get("type"), 2000))
        self.poser_marqueur(res["lon"], res["lat"])
        self.courant = {"origine": "recherche", "adresse": res, "parcelle": None,
                        "lon": res["lon"], "lat": res["lat"], "x": res["x"], "y": res["y"]}
        self.afficher_fiche()
        self.lab_etat.setText("")
        if ajouter_historique:
            self.ajouter_historique(res)

    def basculer_outil(self, actif):
        if actif:
            self.canvas.setMapTool(self.outil)
            self.iface.messageBar().pushInfo("Adresses BAN", "Cliquez sur la carte pour identifier l'adresse "
                                                             "(l'outil reste actif jusqu'à changer d'outil).")
        elif self.canvas.mapTool() is self.outil:
            self.canvas.unsetMapTool(self.outil)

    def carte_cliquee(self, pt, bouton):
        if bouton != Qt.LeftButton:
            return
        p = QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(), WGS84,
                                   QgsProject.instance()).transform(pt)
        self.identifier(p)

    def identifier(self, p_wgs, origine="clic"):
        """Adresse la plus proche (et parcelle) d'un point WGS84."""
        for r in self.rep_clic:
            r.abort()
        self.rep_clic = []
        self.effacer_parcelle()
        lon, lat = p_wgs.x(), p_wgs.y()
        self.poser_marqueur(lon, lat)
        x, y = vers_l93(lon, lat)
        etat = {"origine": origine, "adresse": None, "parcelle": None, "lon": lon, "lat": lat, "x": x, "y": y,
                "attente": 1 + (1 if self.cb_parcelle.isChecked() else 0), "erreur": None}
        self.courant = etat
        self.afficher_fiche()

        def recu(nature, donnees, erreur):
            if self.courant is not etat:
                return
            etat["attente"] -= 1
            if erreur:
                etat["erreur"] = erreur
            feats = (donnees or {}).get("features") or []
            if feats:
                etat[nature] = normaliser(feats[0])
            if nature == "parcelle" and etat["parcelle"]:
                self.dessiner_parcelle(etat["parcelle"].get("geometrie"))
            if etat["attente"] <= 0:
                self.rep_clic = []
                if etat["adresse"]:
                    h = dict(etat["adresse"])
                    self.ajouter_historique(h)
            self.afficher_fiche()

        base = {"lon": round(lon, 7), "lat": round(lat, 7), "limit": 1}
        self.rep_clic.append(appel_async("reverse", dict(base, index="address"),
                                         lambda d, e, c: recu("adresse", d, e)))
        if self.cb_parcelle.isChecked():
            self.rep_clic.append(appel_async("reverse", dict(base, index="parcel", returntruegeometry=True),
                                             lambda d, e, c: recu("parcelle", d, e)))

    # ------------------------------------------------------------------ fiche
    def afficher_fiche(self):
        c = self.courant
        for b in self.boutons_fiche:
            b.setEnabled(c is not None)
        if c is None:
            self.fiche.setText(f"<span style='color:{GRIS}'>Cherchez une adresse ou cliquez sur la carte.</span>")
            return
        lignes = []
        a = c.get("adresse")
        if c["origine"] == "recherche":
            lignes.append(f"<b style='font-size:11pt'>{html.escape(a['label'])}</b>")
            lignes.append(self.detail_adresse(a))
        else:
            titre = "Point cliqué" if c["origine"] == "clic" else html.escape(c["origine"])
            lignes.append(f"<span style='color:{GRIS}'>{titre}</span>")
            if a:
                dist = a.get("distance")
                d = f" — à {dist:.0f} m" if dist is not None else ""
                alerte = " ⚠" if dist is not None and dist > 50 else ""
                lignes.append(f"<b style='font-size:11pt'>{html.escape(a['label'])}</b>"
                              f"<span style='color:{GRIS}'>{d}{alerte}</span>")
                lignes.append(self.detail_adresse(a))
            elif c.get("attente", 0) > 0:
                lignes.append("<i>Recherche de l'adresse…</i>")
            else:
                lignes.append("<i>Aucune adresse trouvée à proximité</i>")
            p = c.get("parcelle")
            if p:
                num = (p.get("numero") or "").lstrip("0") or "0"
                lignes.append(f"Parcelle : <b>{html.escape(p.get('section') or '?')} {num}</b> — "
                              f"{html.escape(p.get('commune') or '')} "
                              f"<span style='color:{GRIS}'>({html.escape(p.get('id') or '')})</span>")
            if c.get("erreur"):
                lignes.append(f"<span style='color:#e53935'>⚠ {html.escape(c['erreur'])}</span>")
        lignes.append(f"<span style='color:{GRIS}'>L93 : {c['x']:.2f}  {c['y']:.2f}<br>"
                      f"GPS : {c['lat']:.6f}, {c['lon']:.6f}</span>")
        self.fiche.setText("<br>".join(lignes))

    @staticmethod
    def detail_adresse(a):
        morceaux = [libelle_type(a)]
        if a.get("insee"):
            morceaux.append(f"INSEE {a['insee']}")
        if a.get("contexte"):
            morceaux.append(a["contexte"])
        if a.get("score") is not None and a.get("distance") is None:
            morceaux.append(f"score {a['score']:.2f}")
        return f"<span style='color:{GRIS}'>{html.escape(' · '.join(morceaux))}</span>"

    def texte_complet(self):
        c = self.courant
        lignes = []
        if c.get("adresse"):
            lignes.append(c["adresse"]["label"])
        if c.get("parcelle"):
            p = c["parcelle"]
            num = (p.get("numero") or "").lstrip("0") or "0"
            lignes.append(f"Parcelle {p.get('section')} {num} ({p.get('id')})")
        lignes.append(f"Lambert 93 : X {c['x']:.2f}  Y {c['y']:.2f}")
        lignes.append(f"GPS : {c['lat']:.6f}, {c['lon']:.6f}")
        return "\n".join(lignes)

    def copier(self, texte, quoi):
        QApplication.clipboard().setText(texte)
        self.iface.messageBar().pushSuccess("Adresses BAN", f"{quoi} copié(e) : {texte.splitlines()[0]}")

    def copier_adresse(self):
        if self.courant and self.courant.get("adresse"):
            self.copier(self.courant["adresse"]["label"], "Adresse")
        elif self.courant:
            self.iface.messageBar().pushWarning("Adresses BAN", "Pas d'adresse trouvée pour ce point.")

    def copier_l93(self):
        if self.courant:
            self.copier(f"{self.courant['x']:.2f} {self.courant['y']:.2f}", "Coordonnées Lambert 93")

    def copier_gps(self):
        if self.courant:
            self.copier(f"{self.courant['lat']:.6f}, {self.courant['lon']:.6f}", "Coordonnées GPS")

    def copier_tout(self):
        if self.courant:
            self.copier(self.texte_complet(), "Fiche")

    def ouvrir_maps(self):
        if self.courant:
            QDesktopServices.openUrl(QUrl(
                f"https://www.google.com/maps/search/?api=1&query={self.courant['lat']:.6f},"
                f"{self.courant['lon']:.6f}"))

    def ouvrir_street_view(self):
        if self.courant:
            QDesktopServices.openUrl(QUrl(
                "https://www.google.com/maps/@?api=1&map_action=pano&viewpoint="
                f"{self.courant['lat']:.6f},{self.courant['lon']:.6f}"))

    # ------------------------------------------------------------------ repères sur la carte
    def poser_marqueur(self, lon, lat):
        if self.marqueur is None:
            self.marqueur = QgsVertexMarker(self.canvas)
            self.marqueur.setIconType(QgsVertexMarker.ICON_CIRCLE)
            self.marqueur.setIconSize(18)
            self.marqueur.setPenWidth(4)
            self.marqueur.setColor(QColor("#e53935"))
        self.marqueur.setCenter(self.vers_carte(lon, lat))
        self.marqueur.show()

    def dessiner_parcelle(self, geojson):
        if not geojson:
            return
        geom = geometrie_geojson(geojson)
        if geom is None or geom.isEmpty():
            return
        geom.transform(QgsCoordinateTransform(WGS84, self.canvas.mapSettings().destinationCrs(),
                                              QgsProject.instance()))
        self.bande_parcelle = QgsRubberBand(self.canvas, QgsWkbTypes.PolygonGeometry)
        self.bande_parcelle.setColor(QColor(255, 152, 0, 200))
        self.bande_parcelle.setFillColor(QColor(255, 152, 0, 45))
        self.bande_parcelle.setWidth(2)
        self.bande_parcelle.setToGeometry(geom, None)

    def effacer_parcelle(self):
        if self.bande_parcelle is not None:
            self.canvas.scene().removeItem(self.bande_parcelle)
            self.bande_parcelle = None

    def effacer_repere(self):
        self.effacer_parcelle()
        if self.marqueur is not None:
            self.canvas.scene().removeItem(self.marqueur)
            self.marqueur = None
        self.canvas.refresh()

    def enregistrer_point(self):
        c = self.courant
        if not c:
            return
        projet = QgsProject.instance()
        couche = next((c_ for c_ in projet.mapLayers().values() if c_.customProperty(PROP_REPERES)), None)
        if couche is None:
            couche = QgsVectorLayer("Point?crs=EPSG:2154", "Adresses repérées", "memory")
            couche.dataProvider().addAttributes([
                QgsField("adresse", QVariant.String), QgsField("type", QVariant.String),
                QgsField("cp", QVariant.String), QgsField("commune", QVariant.String),
                QgsField("insee", QVariant.String), QgsField("parcelle", QVariant.String),
                QgsField("dist_adresse_m", QVariant.Double), QgsField("x_l93", QVariant.Double),
                QgsField("y_l93", QVariant.Double), QgsField("lat", QVariant.Double),
                QgsField("lon", QVariant.Double), QgsField("origine", QVariant.String),
                QgsField("date", QVariant.String)])
            couche.updateFields()
            couche.setCustomProperty(PROP_REPERES, True)
            couche.setRenderer(QgsSingleSymbolRenderer(QgsMarkerSymbol.createSimple(
                {"name": "star", "color": "#e53935", "outline_color": "#ffffff", "size": "5"})))
            projet.addMapLayer(couche)
        a, p = c.get("adresse") or {}, c.get("parcelle")
        f = QgsFeature(couche.fields())
        f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(c["x"], c["y"])))
        f.setAttributes([
            a.get("label"), libelle_type(a) if a else None, a.get("cp"), a.get("commune"), a.get("insee"),
            p.get("id") if p else None, a.get("distance"), round(c["x"], 2), round(c["y"], 2),
            round(c["lat"], 7), round(c["lon"], 7), "recherche" if c["origine"] == "recherche" else "clic",
            time.strftime("%Y-%m-%d %H:%M")])
        couche.dataProvider().addFeatures([f])
        couche.updateExtents()
        couche.triggerRepaint()
        self.iface.messageBar().pushSuccess("Adresses BAN", f"Point ajouté à « {couche.name()} » "
                                                            f"({couche.featureCount()} point(s))")

    # ================================================================== onglet Historique
    def onglet_historique(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(QLabel("Dernières adresses trouvées (double-clic pour y retourner) :"))
        self.lst_histo = QListWidget()
        self.lst_histo.itemDoubleClicked.connect(lambda it: self.aller(it.data(Qt.UserRole)))
        lay.addWidget(self.lst_histo, 1)
        grille = QGridLayout()
        boutons = [("Aller", self.histo_aller), ("Copier l'adresse", self.histo_copier),
                   ("Supprimer la ligne", self.histo_supprimer), ("Tout effacer", self.histo_vider)]
        for i, (texte, action) in enumerate(boutons):
            b = QPushButton(texte)
            b.clicked.connect(action)
            grille.addWidget(b, i // 2, i % 2)
        lay.addLayout(grille)
        return w

    def charger_historique(self):
        try:
            self.historique = json.loads(self.reglages.value(CLE + "historique", "[]") or "[]")
        except ValueError:
            self.historique = []
        self.maj_liste_historique()

    def sauver_historique(self):
        self.reglages.setValue(CLE + "historique", json.dumps(self.historique[:HISTO_MAX]))

    def ajouter_historique(self, res):
        res = {k: v for k, v in res.items() if k != "geometrie"}
        res["quand"] = time.strftime("%d/%m %H:%M")
        self.historique = [h for h in self.historique if h.get("label") != res.get("label")]
        self.historique.insert(0, res)
        del self.historique[HISTO_MAX:]
        self.sauver_historique()
        self.maj_liste_historique()

    def maj_liste_historique(self):
        self.lst_histo.clear()
        for h in self.historique:
            it = QListWidgetItem(f"{h.get('label')}   ·   {libelle_type(h)}   ·   {h.get('quand', '')}")
            it.setData(Qt.UserRole, h)
            self.lst_histo.addItem(it)

    def histo_aller(self):
        it = self.lst_histo.currentItem()
        if it:
            self.aller(it.data(Qt.UserRole))

    def histo_copier(self):
        it = self.lst_histo.currentItem()
        if it:
            self.copier(it.data(Qt.UserRole).get("label", ""), "Adresse")

    def histo_supprimer(self):
        r = self.lst_histo.currentRow()
        if r >= 0:
            del self.historique[r]
            self.sauver_historique()
            self.maj_liste_historique()

    def histo_vider(self):
        self.historique = []
        self.sauver_historique()
        self.maj_liste_historique()

    # ================================================================== onglet Fichier
    def onglet_fichier(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        aide = QLabel("Ouvrez d'abord le fichier d'adresses dans QGIS (Excel, CSV… : glisser-déposer), "
                      "puis choisissez-le ici. Une couche de points temporaire est créée en Lambert 93.")
        aide.setWordWrap(True)
        aide.setStyleSheet(f"color: {GRIS};")
        lay.addWidget(aide)
        f = QFormLayout()
        self.cmb_couche = QgsMapLayerComboBox()
        self.cmb_couche.setFilters(QgsMapLayerProxyModel.VectorLayer)
        self.cmb_couche.setAllowEmptyLayer(True)
        self.cmb_couche.setLayer(None)
        f.addRow("Table d'adresses :", self.cmb_couche)
        self.cmb_adr = QgsFieldComboBox()
        self.cmb_cp = QgsFieldComboBox()
        self.cmb_ville = QgsFieldComboBox()
        for cmb in (self.cmb_cp, self.cmb_ville):
            cmb.setAllowEmptyFieldName(True)
        f.addRow("Champ adresse :", self.cmb_adr)
        f.addRow("Champ code postal :", self.cmb_cp)
        f.addRow("Champ commune :", self.cmb_ville)
        self.cmb_couche.layerChanged.connect(self.couche_fichier_changee)
        self.cb_sel = QCheckBox("Uniquement les lignes sélectionnées")
        f.addRow(self.cb_sel)
        self.sp_score = QDoubleSpinBox()
        self.sp_score.setRange(0, 1)
        self.sp_score.setSingleStep(0.05)
        self.sp_score.setValue(self.reglages.value(CLE + "score_min", 0.5, type=float))
        self.sp_score.setToolTip("En dessous de ce score, le point est marqué « À vérifier ».\n"
                                 "Un résultat à la voie ou à la commune (pas au numéro) est aussi « À vérifier ».")
        f.addRow("Score minimal fiable :", self.sp_score)
        lay.addLayout(f)
        ligne = QHBoxLayout()
        self.b_lancer = QPushButton("Géocoder")
        self.b_lancer.setStyleSheet("font-weight: bold; padding: 5px;")
        self.b_lancer.clicked.connect(self.lancer_lot)
        self.b_annuler = QPushButton("Annuler")
        self.b_annuler.setEnabled(False)
        self.b_annuler.clicked.connect(lambda: self.lot and self.lot.annuler())
        ligne.addWidget(self.b_lancer, 1)
        ligne.addWidget(self.b_annuler)
        lay.addLayout(ligne)
        self.barre = QProgressBar()
        self.barre.setVisible(False)
        lay.addWidget(self.barre)
        self.lab_bilan = QLabel()
        self.lab_bilan.setWordWrap(True)
        self.lab_bilan.setTextFormat(Qt.RichText)
        lay.addWidget(self.lab_bilan)
        lay.addStretch(1)
        return w

    def couche_fichier_changee(self, couche):
        for cmb in (self.cmb_adr, self.cmb_cp, self.cmb_ville):
            cmb.setLayer(couche)
        if couche is None:
            return
        noms = couche.fields().names()

        def deviner(motifs, exclure=()):
            for n in noms:
                if n not in exclure and re.search(motifs, n, re.I):
                    return n
            return ""

        cp = deviner(r"^(cp|code.?postal|postcode|zip)")
        ville = deviner(r"(commune|ville|city|localit)", exclure=(cp,))
        adr = deviner(r"(adresse|adr|address|voie|rue)", exclure=(cp, ville)) or (noms[0] if noms else "")
        self.cmb_adr.setField(adr)
        self.cmb_cp.setField(cp)
        self.cmb_ville.setField(ville)

    def lancer_lot(self):
        couche = self.cmb_couche.currentLayer()
        if couche is None or not self.cmb_adr.currentField():
            self.iface.messageBar().pushWarning("Adresses BAN", "Choisissez la table et le champ adresse.")
            return
        if self.cb_sel.isChecked() and couche.selectedFeatureCount() == 0:
            self.iface.messageBar().pushWarning("Adresses BAN", "Aucune ligne sélectionnée dans la table.")
            return
        self.reglages.setValue(CLE + "score_min", self.sp_score.value())
        champs = [self.cmb_adr.currentField(), self.cmb_cp.currentField(), self.cmb_ville.currentField()]
        self.lot = GeocodageLot(couche, champs, self.sp_score.value(), self.cb_sel.isChecked(),
                                f"Géocodage {couche.name()} {time.strftime('%H:%M')}", self)
        self.lot.progression.connect(self.lot_progression)
        self.lot.termine.connect(self.lot_termine)
        self.b_lancer.setEnabled(False)
        self.b_annuler.setEnabled(True)
        self.barre.setVisible(True)
        self.barre.setValue(0)
        self.lab_bilan.setText("Géocodage en cours…")
        self.lot.lancer()

    def lot_progression(self, faits, total):
        self.barre.setMaximum(max(total, 1))
        self.barre.setValue(faits)
        self.barre.setFormat(f"{faits} / {total}")

    def lot_termine(self, couche, stats):
        self.b_lancer.setEnabled(True)
        self.b_annuler.setEnabled(False)
        self.barre.setVisible(False)
        self.lot = None
        if stats.get("annule"):
            self.lab_bilan.setText("Géocodage annulé.")
            return
        if couche is None:
            self.lab_bilan.setText("La table ne contient aucune ligne à géocoder.")
            return
        QgsProject.instance().addMapLayer(couche)
        total = stats["total"]
        self.lab_bilan.setText(
            f"<b>{total} adresse(s) traitée(s)</b> en {stats['duree']:.0f} s — couche « {html.escape(couche.name())} »"
            f"<br><span style='color:#43a047'>● {stats[OK]} OK</span>"
            f"<br><span style='color:#fb8c00'>● {stats[A_VERIFIER]} à vérifier</span> (score faible ou "
            f"précision à la voie / commune)"
            f"<br><span style='color:#e53935'>● {stats[NON_TROUVE]} non trouvée(s)</span> (lignes sans point, "
            f"gardées dans la table : filtre ban_statut = '{NON_TROUVE}')")
        if couche.featureCount() and not couche.extent().isEmpty():
            ext = QgsCoordinateTransform(couche.crs(), self.canvas.mapSettings().destinationCrs(),
                                         QgsProject.instance()).transformBoundingBox(couche.extent())
            self.canvas.setExtent(ext.buffered(max(ext.width(), ext.height()) * 0.1 + 50))
            self.canvas.refresh()
        self.iface.messageBar().pushSuccess("Adresses BAN", f"Géocodage terminé : {stats[OK]} OK, "
                                                            f"{stats[A_VERIFIER]} à vérifier, "
                                                            f"{stats[NON_TROUVE]} non trouvée(s)")

    # ================================================================== nettoyage
    def nettoyer(self):
        if self.lot is not None:
            self.lot.annuler()
        if self.canvas.mapTool() is self.outil:
            self.canvas.unsetMapTool(self.outil)
        self.effacer_repere()


def geometrie_geojson(g):
    """Polygone / multipolygone GeoJSON → QgsGeometry (WGS84)."""
    try:
        if g["type"] == "Polygon":
            return QgsGeometry.fromPolygonXY([[QgsPointXY(x, y) for x, y, *_ in anneau]
                                              for anneau in g["coordinates"]])
        if g["type"] == "MultiPolygon":
            return QgsGeometry.fromMultiPolygonXY([[[QgsPointXY(x, y) for x, y, *_ in anneau] for anneau in poly]
                                                   for poly in g["coordinates"]])
    except (KeyError, TypeError, ValueError):
        return None
    return None
