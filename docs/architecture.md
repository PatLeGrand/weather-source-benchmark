# Architecture v1.0 — résumé

**Statut : v1.0 validée le 2026-11-11 (UTC) par Patrick et Zohra.**

## Principe et fournisseurs
La station VEVOR YT60234 fournit les observations locales. Les prévisions sont
archivées dès leur collecte puis comparées par zone, variable et horizon.
Les quatre fournisseurs sont **Open-Meteo (multi-modèles), OpenWeatherMap,
WeatherAPI et Environnement Canada (GeoMet)**. Une source comparée est un couple
(fournisseur, modèle) : deux fournisseurs peuvent partager un modèle sous-jacent.
Voir le [registre](../config/providers.yaml) et les [fiches fournisseurs](providers/open-meteo.md).

## Topologie cible
- **Raspberry Pi : collecte station seulement**, réception locale des envois Weather
  Underground, tampon et transmission au VPS ; pas de base ni de pipeline analytique.
- **VPS : PostgreSQL, archive brute, collecte des prévisions, pipeline et API prévue**.
  Le pipeline déterministe suit : normalisation → QC → appariement → erreurs → classement.

Python, PostgreSQL, Docker et FastAPI constituent la stack prévue. L’ingestion,
l’archive, la normalisation, le QC et l’appariement sont présents dans le dépôt ;
le déploiement et la sortie MVP ne sont pas attestés par ce document. L’API de lecture
`/api` sert la démo ; `/api/observations` donne les mesures de la station en UTC, chacune
marquée valide ou non selon les mêmes règles que l’appariement (QC, mise en service).
Les observations horaires de trois stations officielles ECCC voisines sont aussi archivées
(job `voisines`, [fiche](providers/eccc-climat-horaire.md)) pour contrôler la dérive du capteur ;
ce ne sont pas des sources de prévision.

## Garanties métier
Tout est en **UTC**. L’archive brute reste **immuable**, après masquage des secrets
à l’entrée ; le QC marque les données sans supprimer le brut. Aucun secret dans le dépôt.
Aucun LLM dans les erreurs, scores ou choix des fournisseurs. Aucun classement sans
**intervalle de confiance** ; les écarts indiscernables restent ex æquo, sauf entre sources
d’un même modèle sous-jacent : si ce modèle bat nettement tous les autres, sa meilleure source
est retenue (deux redistributeurs du même modèle ne sont pas deux avis). La veille
assistée par IA reste hors pipeline, soumise à validation humaine.

## Jalons
Le MVP vise la collecte fiable d’une station et des quatre fournisseurs, l’archive,
le QC, l’appariement et les erreurs descriptives. Son critère de sortie reste
**30 jours consécutifs à > 98 % de complétude d’ingestion**, à démontrer.
La rigueur statistique et les classements avec IC, puis le dashboard et l’extension
multi-stations, sont des étapes ultérieures.

La phase 2 sort sur **une conclusion défendable avec IC sur ≥ 3 mois**. `wsb sortie-phase2`
le vérifie à partir des décisions du job hebdomadaire : il faut une décision `selected`
encore valide, avec IC, sans source maintenue par l’hystérésis, et au moins 90 jours
calendaires depuis la mise en service (la plus récente s’il y a plusieurs stations).
Sinon, la commande dit ce qui manque à chaque cellule : durée, effectif ou IC qui se
chevauchent. Une conclusion saisonnière demande 12 mois.
