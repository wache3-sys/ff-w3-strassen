"""Autobahnen, Schnellstraßen, Bundes- und Landesstraßen in Kärnten samt Kilometrierung
(OpenStreetMap / Overpass) -> daten/fernstrassen.csv

Zeilenformat:  f|<Titel>|<km-Werte ; getrennt>|<Art · Hinweis>|<Prio>|<Abstand km>
  Titel   z. B. "A2 Süd Autobahn", "B70 Packer Straße", "L71 Ebentaler Straße"
  km      aus Kilometersteinen (highway=milestone, distance=...) entlang der Straße,
          Dezimalpunkt ("312.4"); ohne Kilometersteine ganze km über die Länge (geschätzt)
  Prio    1 = bis 15 km von der Wache, 2 = bis 40 km, 3 = übriges Kärnten
Nur Python-Standardbibliothek.
"""
import json
import math
import re
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

WACHE = (46.6466, 14.2667)            # Wache 3 / FF St. Georgen am Sandhof (Näherung, wird überschrieben)
SERVER = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter",
          "https://overpass.private.coffee/api/interpreter"]
UA = "FF-W3-Strassenliste/1.0 (OpenStreetMap-Daten fuer interne Einsatzberichte)"
ZIEL = Path(__file__).parent / "daten"
# feste Kilometerbereiche für das Einsatzgebiet (ganze km, Vorgabe der Wache)
KM_VORGABE = {"A2": (290, 340)}
ART = {"A": "Autobahn", "S": "Schnellstraße", "B": "Bundesstraße", "L": "Landesstraße"}

ABFRAGE = """[out:json][timeout:900];
area["name"="Kärnten"]["admin_level"="4"]->.k;
nwr(area.k)["amenity"="fire_station"]["name"~"Sandhof|St\\\\.? ?Georgen",i];out center;
way(area.k)["highway"~"^(motorway|trunk|primary|secondary|tertiary|unclassified)(_link)?$"]["ref"~"^[ABSL] ?[0-9]"];
out tags geom;
node(area.k)["highway"="milestone"];
out;
"""


def holen(q):
    warte = 30
    for _ in range(6):
        for url in SERVER:
            try:
                req = urllib.request.Request(url, data=urllib.parse.urlencode({"data": q}).encode(),
                                             headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=960) as r:
                    t = r.read().decode("utf-8")
                if t.lstrip().startswith("{"):
                    return json.loads(t)
                print(f"  {url}: keine JSON-Antwort", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"  {url}: {e}", flush=True)
        time.sleep(warte)
        warte = min(warte * 2, 600)
    raise RuntimeError("Overpass nicht erreichbar")


def km_abstand(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def punkt_strecke(p, a, b):
    """Abstand Punkt-Strecke in m (lokal eben)."""
    kx = 111320 * math.cos(math.radians(p[0]))
    ax, ay = (a[1] - p[1]) * kx, (a[0] - p[0]) * 110540
    bx, by = (b[1] - p[1]) * kx, (b[0] - p[0]) * 110540
    dx, dy = bx - ax, by - ay
    t = 0 if dx == dy == 0 else max(0, min(1, -(ax * dx + ay * dy) / (dx * dx + dy * dy)))
    return math.hypot(ax + t * dx, ay + t * dy)


def norm_ref(r):
    r = r.split(";")[0].strip().upper().replace(" ", "")
    m = re.match(r"^([ABSL])(\d+[A-Z]?)$", r)
    return f"{m.group(1)}{m.group(2)}" if m else None


def km_text(v):
    v = v.replace(",", ".").strip()
    m = re.match(r"^(\d+(?:\.\d+)?)", v)
    if not m:
        return None
    f = float(m.group(1))
    return (f"{f:.1f}".rstrip("0").rstrip(".")) if f < 2000 else None


def km_bereinigt(menge):
    """Ausreißer entfernen (größte zusammenhängende Gruppe, Lücken < 40 km) und ganze km dazwischen ergänzen."""
    werte = sorted({float(v) for v in menge})
    gruppen, akt = [], [werte[0]]
    for v in werte[1:]:
        if v - akt[-1] > 40:
            gruppen.append(akt)
            akt = [v]
        else:
            akt.append(v)
    gruppen.append(akt)
    g = max(gruppen, key=len)
    alle = set(g) | set(range(int(math.floor(g[0])), int(math.ceil(g[-1])) + 1))
    return [(f"{v:.1f}".rstrip("0").rstrip(".")) for v in sorted(alle)]


def main():
    d = holen(ABFRAGE)
    wache = WACHE
    strassen = defaultdict(lambda: {"namen": Counter(), "geom": [], "laenge": 0.0})
    steine = []
    for e in d["elements"]:
        t = e.get("tags", {})
        if t.get("amenity") == "fire_station":
            c = e.get("center") or e
            if "lat" in c and "sandhof" in t.get("name", "").lower():
                wache = (c["lat"], c["lon"])
        elif e["type"] == "way":
            ref = norm_ref(t.get("ref", ""))
            if not ref or not e.get("geometry"):
                continue
            g = [(p["lat"], p["lon"]) for p in e["geometry"]]
            s = strassen[ref]
            if t.get("name") and not t["highway"].endswith("_link"):
                s["namen"][t["name"]] += len(g)
            s["geom"].append(g)
            if not t["highway"].endswith("_link"):
                s["laenge"] += sum(km_abstand(g[i], g[i + 1]) for i in range(len(g) - 1))
        elif e["type"] == "node" and "lat" in e and t.get("distance"):
            steine.append(((e["lat"], e["lon"]), t))
    print(f"Wache: {wache}, Straßen: {len(strassen)}, Kilometersteine: {len(steine)}", flush=True)

    # Rasterindex der Straßenstücke (~1 km Zellen), damit die Zuordnung schnell bleibt
    raster = defaultdict(list)
    for ref, s_ in strassen.items():
        for g in s_["geom"]:
            for i in range(len(g) - 1):
                raster[(round(g[i][0] * 100), round(g[i][1] * 70))].append((ref, g[i], g[i + 1]))
    km = defaultdict(set)
    for p, t in steine:
        v = km_text(t["distance"])
        if v is None:
            continue
        ziel = norm_ref(t.get("ref", "") or "")
        best, bd = None, 60.0
        zy, zx = round(p[0] * 100), round(p[1] * 70)
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                for ref, a_, b_ in raster.get((zy + dy, zx + dx), ()):
                    if ziel and ref != ziel:
                        continue
                    dd = punkt_strecke(p, a_, b_)
                    if dd < bd:
                        best, bd = ref, dd
        if best:
            km[best].add(v)

    zeilen = []
    for ref, s in strassen.items():
        if s["laenge"] < 0.3:
            continue
        name = s["namen"].most_common(1)[0][0] if s["namen"] else ""
        titel = f"{ref} {name}".strip() if name and ref not in name else (name or ref)
        dist = min(km_abstand(wache, pt) for g in s["geom"] for pt in g[::3] + [g[-1]])
        prio = 1 if dist <= 15 else 2 if dist <= 40 else 3
        art = ART[ref[0]]
        if ref in KM_VORGABE:
            von, bis = KM_VORGABE[ref]
            werte = [str(i) for i in range(von, bis + 1)]
            hinweis = f"{art} · km {von}–{bis}"
        elif km[ref]:
            werte = km_bereinigt(km[ref])
            hinweis = f"{art} · km {werte[0]}–{werte[-1]} (Kilometersteine)"
        else:
            werte = [str(i) for i in range(0, int(math.ceil(s["laenge"])) + 1)]
            hinweis = f"{art} · km 0–{werte[-1]} (ungefähr, aus Länge)"
        km_liste = ';'.join(werte)
        zeilen.append((prio, dist, f"f|{titel}|{km_liste}|{hinweis}|{prio}|{dist:.1f}"))
        # zweiter Eintrag, der mit dem Namen beginnt ("Packer Straße (B70)"), damit die App ihn auch so findet
        if name and ref not in name:
            zeilen.append((prio, dist + 0.001, f"f|{name} ({ref})|{km_liste}|{hinweis}|{prio}|{dist:.1f}"))
    zeilen.sort(key=lambda z: (z[0], z[1]))
    if len(zeilen) < 50:
        raise RuntimeError(f"nur {len(zeilen)} Straßen – verworfen")
    ZIEL.mkdir(exist_ok=True)
    (ZIEL / "fernstrassen.csv").write_text("\n".join(z[2] for z in zeilen) + "\n", encoding="utf-8")
    print(f"{len(zeilen)} Fernstraßen geschrieben", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
