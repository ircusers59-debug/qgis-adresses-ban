import os

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QMessageBox


class AdressesBanPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.action = None
        self.panneau = None
        self.filtre = None

    def initGui(self):
        icone = QIcon(os.path.join(os.path.dirname(__file__), "icon.svg"))
        self.action = QAction(icone, "Adresses BAN", self.iface.mainWindow())
        self.action.setToolTip("Rechercher / identifier une adresse (Base Adresse Nationale, Géoplateforme IGN)")
        self.action.setCheckable(True)
        self.action.triggered.connect(self.basculer)
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToWebMenu("Adresses BAN", self.action)
        # barre de recherche QGIS (en bas à gauche, Ctrl+K)
        try:
            from .locator import FiltreAdresses
            self.filtre = FiltreAdresses(self.ouvrir_resultat)
            self.iface.registerLocatorFilter(self.filtre)
        except Exception:
            self.filtre = None

    def unload(self):
        if self.filtre is not None:
            self.iface.deregisterLocatorFilter(self.filtre)
            self.filtre = None
        if self.panneau:
            self.panneau.nettoyer()
            self.iface.removeDockWidget(self.panneau)
            self.panneau.deleteLater()
            self.panneau = None
        if self.action:
            self.iface.removePluginWebMenu("Adresses BAN", self.action)
            self.iface.removeToolBarIcon(self.action)
            self.action = None

    def obtenir_panneau(self):
        if self.panneau is None:
            from .panneau import PanneauAdresses
            self.panneau = PanneauAdresses(self.iface)
            self.panneau.visibilityChanged.connect(self.action.setChecked)
            self.iface.addDockWidget(Qt.RightDockWidgetArea, self.panneau)
        return self.panneau

    def basculer(self, coche):
        try:
            p = self.obtenir_panneau()
            p.setVisible(coche)
            if coche:
                p.raise_()
                p.ed_recherche.setFocus()
        except Exception as e:
            import traceback
            QMessageBox.critical(self.iface.mainWindow(), "Adresses BAN", f"Erreur :\n{e}\n\n{traceback.format_exc()}")

    def ouvrir_resultat(self, res):
        """Résultat choisi dans la barre de recherche QGIS : zoom + fiche dans le panneau."""
        p = self.obtenir_panneau()
        p.setVisible(True)
        p.raise_()
        p.onglets.setCurrentIndex(0)
        p.aller(res)
