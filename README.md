# Straßen und Hausnummern Kärnten (OpenStreetMap)

Datenquelle für die App **Tätigkeitsbericht W3** (Wache 3 Klagenfurt / FF St. Georgen am Sandhof).

- `strassen.py` lädt Straßen und Hausnummern aller Kärntner Bezirke aus OpenStreetMap (Overpass-API).
- `entfernungen.py` ergänzt danach die Fahrstrecke ab Rüsthaus (St. Georgener Straße 8) in Kilometern, berechnet aus dem Straßennetz und den Adressen von Overture Maps. Die neueste Ausgabe findet das Skript selbst.
- Dabei ergänzt es auch Ortschaften ohne Straßennamen (z. B. „Sabosach 23“) und fehlende Hausnummern aus dem österreichischen Adressregister (über Overture Maps).
- `.github/workflows/strassen.yml` führt beide Skripte am 25. jedes Monats aus und speichert das Ergebnis in `daten/`.
- `daten/<bezirk>.csv`: je Zeile `s|Straße|Hausnummern (;-getrennt)|Gemeinde|km|Nr=km;Nr=km`. Die letzten beiden Felder können leer sein. Einzelne Hausnummern stehen nur dort, wo sie mehr als 0,8 km auseinanderliegen.
- `daten/stand.json`: Zeitpunkt und Ergebnis des letzten Laufs.

Ein Power-Automate-Flow gleicht diese Dateien monatlich mit der SharePoint-Liste „Straßen“ ab
(fehlende Straßen, Hausnummern und Entfernungen werden ergänzt, nichts wird gelöscht).

Manuell starten: **Actions → Straßen aktualisieren → Run workflow**.

Daten © OpenStreetMap-Mitwirkende, verfügbar unter der Open Database License (ODbL).

Entfernungen berechnet mit Daten der Overture Maps Foundation (overturemaps.org), darin OpenStreetMap (ODbL) und österreichische Adressdaten.
