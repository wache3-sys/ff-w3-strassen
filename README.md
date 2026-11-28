# Straßen und Hausnummern Kärnten (OpenStreetMap)

Datenquelle für die App **Tätigkeitsbericht W3** (Wache 3 Klagenfurt / FF St. Georgen am Sandhof).

- `strassen.py` lädt Straßen und Hausnummern aller Kärntner Bezirke aus OpenStreetMap (Overpass-API).
- `.github/workflows/strassen.yml` führt das Skript am 25. jedes Monats aus und speichert das Ergebnis in `daten/`.
- `daten/<bezirk>.csv`: je Zeile `s|Straße|Hausnummern (;-getrennt)|Gemeinde`
- `daten/stand.json`: Zeitpunkt und Ergebnis des letzten Laufs.

Ein Power-Automate-Flow gleicht diese Dateien vierteljährlich mit der SharePoint-Liste „Straßen“ ab
(fehlende Straßen und Hausnummern werden ergänzt, nichts wird gelöscht).

Manuell starten: **Actions → Straßen aktualisieren → Run workflow**.

Daten © OpenStreetMap-Mitwirkende, verfügbar unter der Open Database License (ODbL).
