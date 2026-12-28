"""Ergänzt in daten/<bezirk>.csv die Entfernung ab Rüsthaus (Fahrstrecke in km).

Zeilenformat danach:
    s|<Straße>|<Hausnummern>|<Gemeinde>|<km>|<Nr=km;Nr=km;…>

- km: typischer Wert der Straße, eine Nachkommastelle, Dezimalpunkt. Leer, wenn
  keine passende Straße gefunden wurde.
- Nr=km: nur bei Straßen, deren Hausnummern mehr als 0,8 km auseinanderliegen.

Quelle: Straßennetz und Adressen aus Overture Maps (öffentlicher Speicher, ohne
Anmeldung). Die neueste Ausgabe wird selbst gefunden, es ist nichts von Hand
einzustellen. Scheitert die Berechnung, bleiben die zuletzt gespeicherten Werte
erhalten und der Lauf endet mit einem Fehler.
"""
import collections
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ZIEL = Path(__file__).parent / "daten"
RUESTHAUS = (46.6530041, 14.3303541)  # St. Georgener Straße 8, Klagenfurt
SPEICHER = "overturemaps-us-west-2/release/"
RAHMEN = (12.6, 46.35, 15.1, 47.15)  # Kärnten mit Rand: West, Süd, Ost, Nord
MINDESTANTEIL = 0.75  # so viele Straßen müssen einen Wert bekommen
TEMPO = dict(motorway=100, trunk=80, primary=60, secondary=55, tertiary=50, unclassified=40,
             residential=30, living_street=12, service=15, track=8, unknown=15)
KFZ = {"vehicle", "motor_vehicle", "car"}
KX, KY = 76278.6, 111170.0  # Meter je Grad auf 46,75° Breite


def norm(x: str) -> str:
    x = x.lower().replace("strasse", "straße").replace("sankt", "st").replace("str.", "straße")
    return re.sub(r'[\s\-\.,"]', "", x)


def hnr(x: str) -> str:
    return (x or "").lower().replace(" ", "")


# ---------- Laden ----------

def speicher():
    import pyarrow.fs as fs
    extra = {}
    if os.environ.get("HTTPS_PROXY"):
        extra["proxy_options"] = os.environ["HTTPS_PROXY"]
    if os.environ.get("AWS_CA_BUNDLE"):
        extra["tls_ca_file_path"] = os.environ["AWS_CA_BUNDLE"]
    return fs.S3FileSystem(anonymous=True, region="us-west-2", **extra)


def ausgaben(f) -> list[str]:
    """Alle verfügbaren Ausgaben, neueste zuerst."""
    import pyarrow.fs as fs
    namen = [i.base_name for i in f.get_file_info(fs.FileSelector(SPEICHER)) if i.type == fs.FileType.Directory]
    namen = [n for n in namen if re.fullmatch(r"\d{4}-\d\d-\d\d\.\d+", n)]
    return sorted(namen, key=lambda n: (n[:10], int(n[11:])), reverse=True)


def tabelle(f, ausgabe: str, thema: str, typ: str, spalten: list[str]):
    import pyarrow.compute as pc
    import pyarrow.dataset as ds
    w, s, o, n = RAHMEN
    b = lambda k: pc.field("bbox", k)  # noqa: E731
    t0 = time.time()
    t = ds.dataset(f"{SPEICHER}{ausgabe}/theme={thema}/type={typ}/", filesystem=f).to_table(
        columns=spalten, filter=(b("xmin") < o) & (b("xmax") > w) & (b("ymin") < n) & (b("ymax") > s))
    print(f"  {typ}: {t.num_rows} Einträge, {time.time() - t0:.0f} s", flush=True)
    if not t.num_rows:
        raise RuntimeError(f"{typ} in Ausgabe {ausgabe} ist leer")
    return t


def laden(f, ausgabe: str):
    return (
        tabelle(f, ausgabe, "transportation", "segment",
                ["geometry", "class", "subtype", "names", "connectors", "access_restrictions"]),
        tabelle(f, ausgabe, "addresses", "address", ["geometry", "street", "number", "country", "address_levels"]),
        tabelle(f, ausgabe, "divisions", "division_area", ["geometry", "names", "country", "subtype"]),
    )


# ---------- Berechnen ----------

def berechnen(segmente, adressen, gebiete, strassen):
    """strassen: Liste (Straße, Hausnummern, Gemeinde) -> {(Straße, Gemeinde): (km, 'Nr=km;…')}"""
    import numpy as np
    import shapely
    from scipy.sparse import csr_matrix
    from scipy.sparse.csgraph import dijkstra
    from scipy.spatial import cKDTree

    # Straßennetz als Graph
    geo = shapely.from_wkb(segmente["geometry"].to_numpy(zero_copy_only=False))
    klasse, art, namen, knoten, sperren = (segmente[c].to_pylist() for c in
                                           ("class", "subtype", "names", "connectors", "access_restrictions"))
    nr, xy, kanten, benannt = {}, [], [], []
    for i in range(len(geo)):
        if art[i] != "road":
            continue
        p = shapely.get_coordinates(geo[i]) * [KX, KY]
        if namen[i] and namen[i]["primary"]:
            benannt.append((namen[i], p))
        if klasse[i] not in TEMPO or not knoten[i]:
            continue
        hin = her = True
        for a in sperren[i] or []:
            if a["access_type"] != "denied" or a["between"]:
                continue
            wann = a["when"] or {}
            if wann.get("mode") and not KFZ & set(wann["mode"]):
                continue
            if any(wann.get(k) for k in ("using", "recognized", "vehicle", "during")):
                continue
            if wann.get("heading") == "backward":
                her = False
            elif wann.get("heading") == "forward":
                hin = False
        laenge = np.r_[0, np.cumsum(np.hypot(*np.diff(p, axis=0).T))]
        vorher = None
        for z in sorted(knoten[i], key=lambda z: z["at"]):
            d = z["at"] * laenge[-1]
            if z["connector_id"] not in nr:
                nr[z["connector_id"]] = len(xy)
                xy.append((np.interp(d, laenge, p[:, 0]), np.interp(d, laenge, p[:, 1])))
            n = nr[z["connector_id"]]
            if vorher and vorher[0] != n:
                m = max(d - vorher[1], .5)
                zeit = m * (3 if klasse[i] in ("track", "service") else 1) / TEMPO[klasse[i]] ** .3
                if hin:
                    kanten.append((vorher[0], n, zeit, m))
                if her:
                    kanten.append((n, vorher[0], zeit, m))
            vorher = (n, d)
    xy = np.array(xy)
    beste = {}
    for a, b, zeit, m in kanten:
        if (a, b) not in beste or zeit < beste[a, b][0]:
            beste[a, b] = (zeit, m)
    von, nach = np.array(list(beste)).T
    netz = csr_matrix((np.array([v[0] for v in beste.values()]), (von, nach)), (len(xy), len(xy)))
    baum = cKDTree(xy)
    start = int(baum.query([RUESTHAUS[1] * KX, RUESTHAUS[0] * KY])[1])
    zeit, davor = dijkstra(netz, indices=start, return_predecessors=True)
    strecke = np.full(len(xy), np.inf)
    strecke[start] = 0
    for n in np.argsort(zeit).tolist():
        if davor[n] >= 0:
            strecke[n] = strecke[davor[n]] + beste[int(davor[n]), n][1]
    ok = np.where(np.isfinite(strecke))[0]
    print(f"  {len(xy)} Kreuzungen, {len(ok) / len(xy):.0%} erreichbar", flush=True)
    baum = cKDTree(xy[ok])

    def abstand(p):
        q, i = baum.query(np.atleast_2d(p))
        return strecke[ok[i]] + q, q

    # Gemeinden, Adressen, benannte Straßen
    gem = [(norm(x["names"]["primary"]), shapely.from_wkb(x["geometry"])) for x in gebiete.to_pylist()
           if x["country"] == "AT" and x["subtype"] in ("locality", "county")]
    flaechen = shapely.STRtree([g for _, g in gem])
    adr = [x for x in adressen.to_pylist() if x["country"] == "AT" and x["street"]]
    punkte = shapely.get_coordinates(shapely.from_wkb([x["geometry"] for x in adr]))
    orte = collections.defaultdict(set)
    for i, g in zip(*[z.tolist() for z in flaechen.query(shapely.points(punkte), predicate="within")]):
        orte[i].add(gem[g][0])
    je_adresse = collections.defaultdict(dict)
    for i, (x, d, q) in enumerate(zip(adr, *abstand(punkte * [KX, KY]))):
        if q < 1500:
            for o in orte[i] | {norm(z["value"]) for z in x["address_levels"] or [] if z["value"]}:
                je_adresse[norm(x["street"]), o][hnr(x["number"])] = d / 1000
    je_strasse = collections.defaultdict(list)
    mitte = shapely.points(np.array([p[len(p) // 2] / [KX, KY] for _, p in benannt]))
    for i, g in zip(*[z.tolist() for z in flaechen.query(mitte, predicate="within")]):
        n, p = benannt[i]
        d, q = abstand(p)
        for name in {n["primary"]} | {r["value"] for r in n["rules"] or []}:
            je_strasse[norm(name), gem[g][0]] += (d[q < 1500] / 1000).tolist()

    aus = {}
    for strasse, nummern, gemeinde in strassen:
        key = norm(strasse), norm(gemeinde)
        a = je_adresse.get(key, {})
        werte = list(a.values()) or je_strasse.get(key)
        if not werte:
            continue
        einzeln = ""
        if a and max(a.values()) - min(a.values()) > .8:
            einzeln = ";".join(f"{x}={a[hnr(x)]:.1f}" for x in nummern.split(";") if hnr(x) in a)
        aus[strasse, gemeinde] = (f"{float(np.median(werte)):.1f}", einzeln)
    return aus


# ---------- Dateien ----------

def zeilen_lesen(text: str) -> list[list[str]]:
    return [z.split("|") for z in text.splitlines() if z.startswith("s|") and z.count("|") >= 3]


def letzter_stand(datei: Path) -> dict:
    """Entfernungen aus der zuletzt gespeicherten Fassung (vor dem Neuladen der Straßen)."""
    r = subprocess.run(["git", "show", f"HEAD:daten/{datei.name}"], cwd=ZIEL.parent,
                       capture_output=True, text=True, encoding="utf-8")
    return {(z[1], z[3]): (z[4], z[5]) for z in zeilen_lesen(r.stdout) if len(z) >= 6 and z[4]}


def main() -> int:
    dateien = [d for d in sorted(ZIEL.glob("*.csv")) if d.name != "fernstrassen.csv"]
    inhalt = {d: zeilen_lesen(d.read_text(encoding="utf-8")) for d in dateien}
    strassen = [(z[1], z[2], z[3]) for zz in inhalt.values() for z in zz]
    neu, ausgabe, fehler = {}, None, None
    try:
        f = speicher()
        for ausgabe in ausgaben(f)[:2]:  # ist die neueste noch unvollständig, die davor nehmen
            try:
                print(f"Overture Maps {ausgabe}", flush=True)
                neu = berechnen(*laden(f, ausgabe), strassen)
                anteil = len(neu) / len(strassen)
                if anteil < MINDESTANTEIL:
                    raise RuntimeError(f"nur {anteil:.0%} der Straßen mit Entfernung – verworfen")
                fehler = None
                break
            except Exception as e:  # noqa: BLE001
                neu, fehler = {}, f"{ausgabe}: {e}"
                print(f"  FEHLER {fehler}", flush=True)
        if not neu and not fehler:
            fehler = "keine Ausgabe von Overture Maps gefunden"
    except Exception as e:  # noqa: BLE001
        fehler = str(e)
        print(f"FEHLER {fehler}", flush=True)
    mit = 0
    for d, zz in inhalt.items():
        werte = {**letzter_stand(d), **neu}
        aus = []
        for z in zz:
            km, einzeln = werte.get((z[1], z[3]), ("", ""))
            mit += bool(km)
            aus.append("|".join(z[:4] + [km, einzeln]))
        d.write_text("\n".join(aus) + "\n", encoding="utf-8")
    stand = json.loads((ZIEL / "stand.json").read_text(encoding="utf-8"))
    alt = stand.get("entfernungen", {})
    stand["entfernungen"] = {"ok": not fehler, "mit": mit, "ohne": len(strassen) - mit,
                             "ausgabe": alt.get("ausgabe") if fehler else ausgabe,
                             "stand": alt.get("stand") if fehler else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                             **({"fehler": fehler} if fehler else {})}
    (ZIEL / "stand.json").write_text(json.dumps(stand, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{mit} von {len(strassen)} Straßen mit Entfernung", flush=True)
    return 1 if fehler else 0


if __name__ == "__main__":
    sys.exit(main())
