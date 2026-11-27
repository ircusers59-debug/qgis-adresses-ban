# Adresses BAN — extension QGIS

Recherche et identification d'adresses françaises avec le service de géocodage de la
**Géoplateforme IGN** (Base Adresse Nationale), qui remplace l'ancienne API
`api-adresse.data.gouv.fr` fermée en janvier 2026.

## Fonctions

Un panneau latéral (bouton « Adresses BAN » de la barre d'outils, ou menu Internet) avec trois onglets :

**Adresse**
- Recherche avec suggestions pendant la frappe, en priorité autour de la zone affichée ;
  filtre par type (numéro, voie, lieu-dit, commune).
- Coordonnées acceptées dans le champ : GPS (`49.8974, 2.2901`) ou Lambert 93 (`648952 6977867`).
- Bouton « Cliquer sur la carte » : adresse la plus proche (avec la distance) et parcelle cadastrale
  (contour dessiné sur la carte).
- Copier l'adresse, les X Y Lambert 93, les coordonnées GPS ou toute la fiche ; ouvrir Google Maps
  ou Street View ; enregistrer le point dans la couche temporaire « Adresses repérées ».

**Historique** : les 50 dernières adresses, conservées d'une session à l'autre.

**Fichier** : géocodage d'une table d'adresses ouverte dans QGIS (Excel, CSV…) vers une couche de
points temporaire en Lambert 93, avec un statut par ligne : `OK`, `À vérifier` (score faible ou
précision à la voie / commune) ou `Non trouvé`. Un fichier d'essai est fourni dans `exemples/`.

**Barre de recherche QGIS** (Ctrl+K) : tapez une adresse, ou `ban ` suivi de l'adresse.

## Installation

- Depuis QGIS : Extensions › Installer/Gérer les extensions › rechercher « Adresses BAN ».
- Ou depuis un zip : Extensions › Installer depuis un ZIP.

QGIS 3.22 minimum. Connexion Internet nécessaire ; les requêtes passent par les réglages réseau
de QGIS (proxy). Aucune clé d'API. Couverture : France.

## Service utilisé

- Recherche : `https://data.geopf.fr/geocodage/search`
- Inverse (adresse ou parcelle) : `https://data.geopf.fr/geocodage/reverse`
- Limite du service : 50 requêtes par seconde et par adresse IP (le géocodage de fichier envoie
  6 requêtes à la fois et réessaie automatiquement si le service est saturé).

## Signaler un problème

Utilisez l'onglet *Issues* de ce dépôt.

---

## English

QGIS plugin to search and identify French addresses with the IGN Géoplateforme geocoding service
(BAN): address search with suggestions, reverse geocoding (nearest address + cadastral parcel),
quick copy tools, history, and batch geocoding of address tables. User interface in French.
France only. No API key required.

## Licence

GNU General Public License v2 ou toute version ultérieure (voir `LICENSE`).
