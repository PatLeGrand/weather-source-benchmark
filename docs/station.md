# Station météo — comment on récupère ses données

## La station
**VEVOR YT60234** : console Wi-Fi + capteur extérieur 7-en-1 (température, humidité, vent,
direction, pluie, UV, luminosité). Précision modeste (température ±1 °C) : un écart plus
petit entre deux fournisseurs ne permet pas de les départager.

Elle n'a **pas d'API locale** : elle sait seulement envoyer ses mesures à Weather Underground.

## Le principe : on intercepte cet envoi
```
Station ──Wi-Fi──► notre machine ──(DNS : « wunderground.com » = nous)──► notre programme
```
La station croit parler à Weather Underground ; c'est notre machine qui répond et archive
la mesure. Aucune dépendance au cloud.

## Testé le 21 octobre 2026 — ça marche
- Envoi en **HTTP clair** vers `rtupdate.wunderground.com`.
- Une mesure toutes les **~78 s**, envoyée **3 fois** → on dédoublonne.
- Unités américaines (°F, inHg, mph, pouces) → converties en unités SI.
- L'heure de la console avait **1 h d'avance** → on se fie à l'heure de réception (UTC).

## Refaire le test (PC Linux)
1. Rediriger Weather Underground vers le PC :
   `/etc/NetworkManager/dnsmasq-shared.d/wu-intercept.conf` →
   `address=/wunderground.com/10.42.0.1`
2. Ouvrir le port 80 : `sudo firewall-cmd --zone=nm-shared --add-service=http`
3. Créer un point d'accès : `nmcli device wifi hotspot ifname wlo1 ssid StationTest password …`
4. Lancer l'écoute : `sudo python3 tools/capture_wu.py`
5. Configurer la station (BARO/− 3 s → Wi-Fi « WWS-… » → `http://192.168.1.1`) :
   réseau StationTest, **ID et clé Wunderground remplis** (même factices), case cochée.

⚠️ Sans ID ni clé, la station n'envoie rien.

## Suite
Une machine allumée 24/7 (Raspberry Pi recommandé) fera le point d'accès + la collecte.
Plan B si un jour la console passe en HTTPS : lire le capteur directement par radio
(915 MHz, `rtl_433`).
