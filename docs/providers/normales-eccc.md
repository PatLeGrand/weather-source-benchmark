# Normales ECCC 1991-2020

Source : [Normales climatiques canadiennes ECCC](https://climate.weather.gc.ca/climate_normals/).
Licence : [Licence du gouvernement ouvert - Canada](https://open.canada.ca/fr/licence-du-gouvernement-ouvert-canada).
Attribution : Environnement et Changement climatique Canada.

Après `wsb seed`, lancer `wsb ingest-climate-normals`. Chaque station de
`config/stations/` utilise le premier résultat de la recherche nationale ECCC par proximité
(rayon 200 km, coordonnées configurées). ECCC classe les composites du plus proche au plus
lointain, selon leurs stations constitutives. Sans résultat, l'import échoue explicitement.
Aucune station réelle n'est encore configurée dans ce dépôt.

Seule `temperature_2m` est couverte : moyenne mensuelle des températures moyennes
quotidiennes, en °C via `wsb.units`. `valeur_climatologique(conn, location, variable,
valid_time)` renvoie la moyenne du mois UTC, constante à toute heure, y compris le
29 février ; `None` si non couvert. Aucune interpolation ni cycle diurne ; cette baseline
n'est pas une normale horaire. Les cumuls mensuels de pluie ne deviennent pas des pluies
horaires et les variables non disponibles restent sans baseline.

Recherche, fiche et CSV sont archivés octet pour octet avant interprétation. La table
`climate_normals` conserve le nom, l'identifiant climatique retenu et les liens d'archive
(sélection et valeurs). Le réimport conserve les normales déjà présentes, sans mise à jour.
La période 1991-2020 est fixée par le formulaire officiel archivé et le module dédié.
La fixture de Montréal retient le composite **MONTREAL TRUDEAU (AIRPORT)**,
identifiant climatique 7025250 (7025251 pour le site constitutif trouvé par proximité).
