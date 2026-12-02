# Stations et zones

Un fichier `config/stations/<id>.yaml` par station (le nom du fichier = `id`), plus les zones
dans `config/zones.yaml`. `wsb seed` les charge en base ; `src/wsb/referentiel.py` les valide.
Les métadonnées réelles de la station sont à saisir dans l'issue #23.

```yaml
# config/zones.yaml
version: 1
zones:
  montreal:                     # code stable, minuscules et tirets
    nom: Montréal
    type: ville                 # ville | bassin | region
```

```yaml
# config/stations/sta-01.yaml
version: 1
id: sta-01
nom: Station du toit
zone: montreal                  # doit exister dans zones.yaml
marque: VEVOR
modele: YT60234
emplacement: {lat: 45.50171, lon: -73.56732, altitude_m: 30.0}   # GPS, 5 décimales
classe_omm: 4                   # 1 à 5, optionnel
mise_en_service: 2026-10-21     # date UTC ; absente → aucun score (#158)
fuseau_console: America/Toronto # IANA, optionnel ; sert à la remise à zéro de la pluie
serveur_ntp: pool.ntp.org       # optionnel
notes_site: "..."               # optionnel
capteurs:                       # clé = code de variable de config/variables.yaml
  temperature_2m: {precision: 1.0, hauteur_m: 1.5, abri: non_ventile}
```

- `precision` : précision constructeur (±) **dans l'unité canonique** de la variable (°C, %,
  hPa, m/s, degrés, mm), pas dans l'unité de la notice. Elle entre dans le plancher
  d'incertitude (`config/planchers.yaml`) à la place de la valeur par défaut.
- `abri` : `ventile` | `non_ventile` | `aucun`. Tous les champs d'un capteur sont optionnels.
- Retirer un fichier ne supprime rien en base : la station passe à « inactive ».
- Normales climatologiques : station ECCC la plus proche, choisie par
  `wsb ingest-climate-normals` ; celle de `sta-01` est dans
  [docs/providers/normales-eccc.md](../../docs/providers/normales-eccc.md).
