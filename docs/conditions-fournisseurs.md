# Conditions d'utilisation des fournisseurs (#215)

Pages officielles lues le 2026-12-04 (Open-Meteo, OpenWeatherMap, conditions WeatherAPI) et le
2026-12-08 (tarifs et attribution WeatherAPI, ECCC). `consulte_le` du registre = dernière
lecture. Ce n'est pas un avis juridique.
**À valider par un humain** avant toute API publique (§15.2). Le registre reprend ces
conclusions dans `licence` (`config/providers.yaml`).

| | Stocker | Redistribuer | Usage commercial | Attribution |
|---|---|---|---|---|
| Open-Meteo (API gratuite) | non documenté | autorisé (CC BY 4.0) | **interdit** en gratuit | lien « Weather data by Open-Meteo.com » |
| OpenWeatherMap (Free) | non documenté | limité (ODbL, share-alike) | autorisé | visible, libellé variable (voir ⚠) |
| WeatherAPI.com (Free) | **limité : 24 h** | limité (pas de vente) | autorisé | nom ou logo, obligatoire en Free |
| ECCC GeoMet / Datamart | non documenté | autorisé | autorisé | « Data Source: Environment and Climate Change Canada » |

## Open-Meteo — [terms], [licence], [pricing]
- API gratuite « only … for non-commercial purposes » ; commercial = abonnement, publicité,
  recherche non divulguée en entreprise. Données sous CC BY 4.0 : copie, redistribution et
  adaptation permises, avec un lien près des données affichées.
- Gratuit : 600 appels/min, 5 000/h, 10 000/jour, 300 000/mois ; > 10 variables ou > 2 semaines
  comptent en fraction d'appel. Single Runs API inclus en gratuit, **absent du plan Standard**.
- ⚠ API non commerciale, mais données CC BY qui autorisent l'usage commercial : on ne sait pas
  si un résultat dérivé publié par un projet commercial reste permis. Statut commercial du
  projet à trancher. Licences amont NOAA et CMC propres, non vérifiées ici.

## OpenWeatherMap — [owm-price], [owm-faq], [owm-guide]
- Tous les plans en ODbL ; « commercial and non-commercial applications » permis.
- Free : 60 appels/min, 1 000 000/mois ; 5 day / 3 hour inclus (Hourly 4 days exclu).
- Une base dérivée diffusée hors de l'organisation reste sous ODbL (share-alike) ; un graphique
  ou une carte est un « Produced Work » (attribution seule).
- ⚠ Stockage : la FAQ renvoie aux « terms of your licence », sans durée. Attribution : le guide
  recommande « Weather data © OpenWeather », la FAQ demande « Weather data provided by
  OpenWeather » + lien + logo. Le guide dit aussi « Free plans … for evaluation and
  development ». Conditions de vente (PDF) non lues : téléchargement forcé.

## WeatherAPI.com — [wa-terms] (onglet API), [wa-price], [wa-attr]
- Cache : conditions actuelles 60 min, **prévisions 24 h max**, historique sans limite ;
  stocker au-delà de l'abonnement est une violation. **Notre archive brute des prévisions
  contredit ces conditions** (déjà signalé dans la fiche fournisseur).
- Copies permises pour usage personnel ou commercial ; vente des données interdite ; les
  « derivative works » restent la propriété de WeatherAPI. Une clé par application.
- Tout service qui expose leurs données doit afficher un **avertissement imposé** aux
  utilisateurs finaux (nouvelle clause).
- Free : 100 000 appels/mois, 10 req/s, 3 jours de prévision, historique limité à la veille ; au-delà,
  pause jusqu'au 1er du mois (UTC).
- ⚠ Attribution obligatoire selon les conditions, simple souhait selon la page de doc.

## ECCC (MSC GeoMet, Datamart) — [eccc-lic] (v2.1.1, août 2026), [eccc-pol], [eccc-dm]
- Licence mondiale, gratuite, perpétuelle, « including for commercial purposes » : copier,
  modifier, publier, distribuer. Pas d'aval officiel suggéré ; données « as is ».
- Politique d'usage : au-delà de 86 400 requêtes/jour, contacter le MSC ; User-Agent explicite ;
  pas de `no-cache` ; **une archive locale doit passer par Datamart, pas GeoMet**.
- Datamart : rétention de 30 jours.
- ⚠ Stockage non nommé, mais couvert par « copy » (déduction). Notre archive WMS de GeoMet
  va contre la bonne pratique : à reprendre avec la collecte.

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
