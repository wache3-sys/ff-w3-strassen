"""Lädt Straßen und Hausnummern Kärntens aus OpenStreetMap (Overpass-API)
und schreibt je Bezirk eine Datei daten/<bezirk>.csv.

Zeilenformat (wie es der Power-Automate-Flow erwartet):
    s|<Straße>|<Hausnummern durch ; getrennt, natürlich sortiert>|<Gemeinde>

Nur Python-Standardbibliothek. Ein Bezirk, der nicht geladen werden kann,
behält seine bisherige Datei; der Lauf meldet ihn als Fehler.
"""
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BEZIRKE = [
    ("klagenfurt-stadt", "Klagenfurt am Wörthersee", True),
    ("villach-stadt", "Villach", True),
    ("klagenfurt-land", "Bezirk Klagenfurt-Land", False),
    ("villach-land", "Bezirk Villach-Land", False),
    ("feldkirchen", "Bezirk Feldkirchen", False),
    ("hermagor", "Bezirk Hermagor", False),
    ("spittal", "Bezirk Spittal an der Drau", False),
    ("st-veit", "Bezirk St. Veit an der Glan", False),
    ("voelkermarkt", "Bezirk Völkermarkt", False),
    ("wolfsberg", "Bezirk Wolfsberg", False),
]
SERVER = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]
UA = "FF-W3-Strassenliste/1.0 (GitHub Actions; OpenStreetMap-Daten fuer interne Einsatzberichte)"
BUCHST = "[A-Za-zÄÖÜäöüß]"
ZIEL = Path(__file__).parent / "daten"


def abfrage(name: str, stadt: bool) -> str:
    kopf = ('[out:csv(::type,name,h,g;false;"|")][timeout:900];'
            'area["name"="Kärnten"]["admin_level"="4"]->.k;'
            f'rel(area.k)["boundary"="administrative"]["admin_level"="6"]["name"="{name}"];')
    gs = ('map_to_area->.gs;' if stadt else
          'map_to_area->.d;rel(area.d)["boundary"="administrative"]["admin_level"="8"];map_to_area->.gs;')
    rumpf = ('foreach.gs->.g('
             f'(way(area.g)["highway"]["name"~"{BUCHST}"];'
             f'nwr(area.g)["addr:street"~"{BUCHST}"]["addr:housenumber"];)->.a;'
             'for.a(is_tag("addr:street") ? t["addr:street"] : t["name"])('
             'make s name=_.val, h=set(t["addr:housenumber"]), g=g.u(t["name"]); out;));')
    return kopf + gs + rumpf


def holen(query: str) -> str:
    warte = 30
    for versuch in range(6):
        for url in SERVER:
            try:
                req = urllib.request.Request(url, data=urllib.parse.urlencode({"data": query}).encode(),
                                             headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=960) as r:
                    text = r.read().decode("utf-8")
                if "s|" in text:
                    return text
                print(f"  leere Antwort von {url}", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"  {url}: {e}", flush=True)
        time.sleep(warte)
        warte = min(warte * 2, 600)
    raise RuntimeError("Overpass nicht erreichbar")


def natuerlich(s: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def entquoten(v: str) -> str:
    v = v.strip()
    if len(v) > 1 and v[0] == '"' and v[-1] == '"':
        v = v[1:-1].replace('""', '"')
    return v


def aufbereiten(text: str) -> list[str]:
    strassen: dict[tuple[str, str], set[str]] = {}
    for zeile in text.splitlines():
        teile = [entquoten(t) for t in zeile.split("|")]
        if len(teile) < 4 or teile[0] != "s":
            continue
        strasse, hnr, gemeinde = teile[1].replace('"', "").strip(), teile[2], teile[3].strip()
        if not strasse or not gemeinde or re.fullmatch(r"[\d\s./-]+", strasse):
            continue
        menge = strassen.setdefault((gemeinde, strasse), set())
        for h in re.split(r"[;,]", hnr.replace('"', "")):
            if h.strip():
                menge.add(h.strip())
    zeilen = []
    for (gemeinde, strasse), menge in sorted(strassen.items(), key=lambda kv: (kv[0][0], natuerlich(kv[0][1]))):
        hn = ";".join(sorted(menge, key=natuerlich))
        zeilen.append(f"s|{strasse}|{hn}|{gemeinde}")
    return zeilen


def main() -> int:
    ZIEL.mkdir(exist_ok=True)
    stand = {"stand": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "bezirke": {}}
    fehler = 0
    for slug, name, stadt in BEZIRKE:
        print(f"{name} …", flush=True)
        try:
            zeilen = aufbereiten(holen(abfrage(name, stadt)))
            if len(zeilen) < 30:
                raise RuntimeError(f"nur {len(zeilen)} Straßen – verworfen")
            (ZIEL / f"{slug}.csv").write_text("\n".join(zeilen) + "\n", encoding="utf-8")
            stand["bezirke"][slug] = {"name": name, "strassen": len(zeilen), "ok": True}
            print(f"  {len(zeilen)} Straßen", flush=True)
        except Exception as e:  # noqa: BLE001
            fehler += 1
            stand["bezirke"][slug] = {"name": name, "ok": False, "fehler": str(e)}
            print(f"  FEHLER: {e}", flush=True)
        time.sleep(20)  # Overpass schonen
    (ZIEL / "stand.json").write_text(json.dumps(stand, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 1 if fehler == len(BEZIRKE) else 0


if __name__ == "__main__":
    sys.exit(main())
