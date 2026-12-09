# Conditions d'utilisation des fournisseurs (#215)

Pages officielles lues le 2026-12-04 (Open-Meteo, OpenWeatherMap, conditions WeatherAPI) et le
2026-12-08 (tarifs et attribution WeatherAPI, ECCC). `consulte_le` du registre = jour UTC de la
dernière lecture. Ce n'est pas un avis juridique. **À valider par un humain** avant toute API
publique (§15.2). Conclusions reprises dans `licence` (`config/providers.yaml`) ; quotas détaillés
dans le champ `quota` du registre et les fiches `docs/providers/`.

| | Stocker | Redistribuer | Usage commercial | Attribution |
|---|---|---|---|---|
| Open-Meteo (API gratuite) | non documenté | autorisé (CC BY 4.0) | **interdit** en gratuit | lien « Weather data by Open-Meteo.com » |
| OpenWeatherMap (Free) | non documenté | limité (ODbL, share-alike) | autorisé | visible, libellé variable (voir ⚠) |
| WeatherAPI.com (Free) | **limité : 24 h** (conservé pour les tests, décision de l'équipe ; module isolé, retirable ; à trancher et signaler avant toute publication des résultats) | limité (pas de vente) | autorisé | nom ou logo, obligatoire en Free |
| ECCC GeoMet / Datamart | non documenté | autorisé | autorisé | « Data Source: Environment and Climate Change Canada » |

## Open-Meteo — [terms], [licence], [pricing]
- API gratuite « only … for non-commercial purposes » (plans payants commerciaux) ; données CC BY 4.0
  (copie, redistribution, adaptation avec lien près des données). Single Runs API absent du plan Standard.
- ⚠ API non commerciale mais données CC BY : statut d'un résultat dérivé publié par un projet
  commercial incertain (statut du projet à trancher). Licences amont NOAA et CMC non vérifiées ici.

## OpenWeatherMap — [owm-price], [owm-faq], [owm-guide]
- Tous les plans en ODbL ; usage commercial et non commercial permis. Une base dérivée diffusée hors
  de l'organisation reste sous ODbL (share-alike) ; un graphique ou une carte est un « Produced Work ».
- ⚠ Stockage sans durée précisée ; libellé d'attribution variable entre guide et FAQ ; guide :
  « Free plans … for evaluation and development ». Conditions de vente (PDF) non lues.

## WeatherAPI.com — [wa-terms] (onglet API), [wa-price], [wa-attr]
- Cache : conditions actuelles 60 min, **prévisions 24 h max**, historique sans limite. **Notre archive
  brute des prévisions contredit ces conditions.** Conservé pour les tests (décision de l'équipe) ;
  module isolé, retirable ; à trancher et signaler avant toute publication des résultats.
- Copies permises (personnel ou commercial), vente interdite, « derivative works » propriété de
  WeatherAPI, une clé par application, **avertissement imposé** aux utilisateurs finaux.
- ⚠ Attribution obligatoire selon les conditions, simple souhait selon la page de doc.

## ECCC (MSC GeoMet, Datamart) — [eccc-lic] (v2.1.1, août 2026), [eccc-pol], [eccc-dm]
- Licence mondiale, gratuite, perpétuelle, y compris commerciale : copier, modifier, publier,
  distribuer. User-Agent explicite, pas de `no-cache`, **archive locale via Datamart (rétention 30 j),
  pas GeoMet**.
- ⚠ Stockage couvert par « copy » (déduction). Notre archive WMS de GeoMet va contre la bonne
  pratique : à reprendre avec la collecte.

[terms]: https://open-meteo.com/en/terms
[licence]: https://open-meteo.com/en/licence
[pricing]: https://open-meteo.com/en/pricing
[owm-price]: https://openweathermap.org/full-price
[owm-faq]: https://openweathermap.org/faq
[owm-guide]: https://openweathermap.org/guide
[wa-terms]: https://www.weatherapi.com/terms
[wa-price]: https://www.weatherapi.com/pricing
[wa-attr]: https://www.weatherapi.com/docs/attribution/
[eccc-lic]: https://eccc-msc.github.io/open-data/licence/readme_en/
[eccc-pol]: https://eccc-msc.github.io/open-data/usage-policy/readme_en/
[eccc-dm]: https://eccc-msc.github.io/open-data/msc-datamart/readme_en/
