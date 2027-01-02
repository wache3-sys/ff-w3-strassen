# Straßen und Hausnummern Kärnten (OpenStreetMap)

Datenquelle für die App **Tätigkeitsbericht W3** (Wache 3 Klagenfurt / FF St. Georgen am Sandhof).

- `strassen.py` lädt Straßen und Hausnummern aller Kärntner Bezirke aus OpenStreetMap (Overpass-API).
- `entfernungen.py` ergänzt danach die Fahrstrecke ab Rüsthaus (St. Georgener Straße 8) in Kilometern, berechnet aus dem Straßennetz und den Adressen von Overture Maps. Die neueste Ausgabe findet das Skript selbst.
- Dabei ergänzt es auch Ortschaften ohne Straßennamen (z. B. „Sabosach 23“) und fehlende Hausnummern aus dem österreichischen Adressregister (über Overture Maps).
- Ebenfalls aus dem Adressregister kommt die Postleitzahl je Straße, bei mehreren mit den abweichenden Hausnummern.
- `orte.py` findet neue und geschlossene Lokale, Geschäfte, Kirchen und andere Orte und schreibt sie nach `daten/orte.json` (`neu`, `zu`, `fraglich`). Neu zählt nur mit einer Adresse, die das Adressregister bestätigt. `daten/orte-bekannt.txt` ist der Stand des letzten Laufs zum Vergleichen.
- `.github/workflows/strassen.yml` führt alle drei Skripte am 25. jedes Monats aus und speichert das Ergebnis in `daten/`.
- `daten/<bezirk>.csv`: je Zeile `s|Straße|Hausnummern (;-getrennt)|Gemeinde|km|Nr=km;Nr=km|Postleitzahl`. Die letzten drei Felder können leer sein. Einzelne Hausnummern stehen nur dort, wo sie mehr als 0,8 km auseinanderliegen.
- Postleitzahl: `9020`, bei mehreren `9020&9073=12;14a&?=7` (häufigste zuerst, dann Abweichungen, `?` = vom Register nicht eindeutig zugeordnet). Leer = nicht belegbar.
- `daten/stand.json`: Zeitpunkt und Ergebnis des letzten Laufs.

Ein Power-Automate-Flow gleicht diese Dateien monatlich mit der SharePoint-Liste „Straßen“ ab
(fehlende Straßen, Hausnummern, Entfernungen und Postleitzahlen werden ergänzt, nichts wird gelöscht).

Manuell starten: **Actions → Straßen aktualisieren → Run workflow** (mit „Nur Lokale und Geschäfte prüfen“ ohne die Straßen).

Daten © OpenStreetMap-Mitwirkende, verfügbar unter der Open Database License (ODbL).

Entfernungen berechnet mit Daten der Overture Maps Foundation (overturemaps.org), darin OpenStreetMap (ODbL) und österreichische Adressdaten.
