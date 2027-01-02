"""Ergänzt in daten/<bezirk>.csv Entfernung ab Rüsthaus (Fahrstrecke in km) und Postleitzahl.

Zeilenformat danach:
    s|<Straße>|<Hausnummern>|<Gemeinde>|<km>|<Nr=km;Nr=km;…>|<Postleitzahl>

- km: typischer Wert der Straße, eine Nachkommastelle, Dezimalpunkt. Leer, wenn
  keine passende Straße gefunden wurde.
- Nr=km: nur bei Straßen, deren Hausnummern mehr als 0,8 km auseinanderliegen.
- Postleitzahl laut österreichischem Adressregister. Hat eine Straße mehrere,
  steht die häufigste zuerst, danach jede Abweichung mit ihren Hausnummern:
  „9020&9073=12;14a&9061=101&?=7“. Hinter „?“ stehen Nummern, die das Register
  nicht oder nicht eindeutig zuordnet. Leer: nicht belegbar. Der Flow macht aus
  „&“ das Zeichen „|“, das in dieser Datei schon die Felder trennt.

Davor werden Ortschaften ohne Straßennamen ergänzt (z. B. „Sabosach 23“): Dort
steht der Ortsname an der Stelle der Straße, in den Straßendaten von
OpenStreetMap kommen sie deshalb nicht vor. Die Adressen stammen aus dem
österreichischen Adressregister (über Overture Maps). Straßen ganz ohne
Hausnummern bekommen von dort ebenfalls ihre Nummern.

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

from strassen import natuerlich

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
        tabelle(f, ausgabe, "addresses", "address", ["geometry", "street", "number", "country", "address_levels", "postcode"]),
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


# ---------- Ortschaften ohne Straßennamen ----------

def gleich(x: str) -> str:
    """Schreibweisen zusammenführen, damit keine Straße doppelt entsteht."""
    x = re.sub(r"\bdoktor\b", "dr", x.lower())
    x = re.sub(r"\bvon\b", "v", x)
    return norm(x).replace("ß", "ss")


def ergaenzen(adressen, inhalt: dict) -> int:
    """Trägt fehlende Ortschaften und fehlende Hausnummern in inhalt ein. Gibt die Zahl neuer Zeilen zurück."""
    datei, vorhanden = {}, {}
    for d, zz in inhalt.items():
        for z in zz:
            datei.setdefault(norm(z[3]), (d, z[3]))
            vorhanden.setdefault((gleich(z[1]), norm(z[3])), z)
    nummern, titel = collections.defaultdict(set), {}
    for x in adressen.to_pylist():
        if x["country"] != "AT" or not x["street"] or not x["number"] or not x["address_levels"]:
            continue
        gemeinde = norm(x["address_levels"][0]["value"] or "")
        if gemeinde not in datei or "|" in x["street"]:
            continue
        key = gleich(x["street"]), gemeinde
        nummern[key].add(x["number"].strip())
        titel.setdefault(key, re.sub(r"^Sankt ", "St. ", x["street"].strip()))
    neu = 0
    for key, menge in nummern.items():
        liste = ";".join(sorted(menge, key=natuerlich))
        if key in vorhanden:
            if not vorhanden[key][2]:
                vorhanden[key][2] = liste
            continue
        # „Auen-Quellenweg“: fehlt nur der Ortsteil, steht die Straße schon in der Liste
        teile = re.split(r"[-/]", titel[key])
        if any((gleich("-".join(teile[i:])), key[1]) in vorhanden for i in range(1, len(teile))):
            continue
        d, gemeinde = datei[key[1]]
        inhalt[d].append(["s", titel[key], liste, gemeinde])
        neu += 1
    for zz in inhalt.values():
        zz.sort(key=lambda z: (z[3], natuerlich(z[1])))
    return neu


# ---------- Postleitzahlen ----------

def postleitzahlen(segmente, adressen, gebiete, strassen) -> dict:
    """{(Straße, Gemeinde): '9020' oder '9020&9073=12;14a&?=7'}, nur belegbare Werte.

    1. Adressen derselben Straße in derselben Gemeinde.
    2. Straßen ohne Adressen: Haben alle Adressen entlang der Straße dieselbe
       Postleitzahl, gilt sie auch hier.
    3. Gemeinden mit nur einer Postleitzahl.
    """
    import numpy as np
    import shapely
    from scipy.spatial import cKDTree

    adr = [x for x in adressen.to_pylist() if x["country"] == "AT" and x["street"] and x["address_levels"]
           and re.fullmatch(r"\d{4}", x["postcode"] or "")]
    je_strasse = collections.defaultdict(lambda: collections.defaultdict(set))
    ortsteil = collections.defaultdict(lambda: collections.defaultdict(set))
    je_gemeinde = collections.defaultdict(set)
    for x in adr:
        g, n = norm(x["address_levels"][0]["value"] or ""), hnr(x["number"])
        je_gemeinde[g].add(x["postcode"])
        je_strasse[gleich(x["street"]), g][n].add(x["postcode"])
        teile = re.split(r"[-/]", x["street"])
        for i in range(1, len(teile)):  # „Auen-Quellenweg“ heißt in der Liste „Quellenweg“
            ortsteil[gleich("-".join(teile[i:])), g][n].add(x["postcode"])

    baum = cKDTree(shapely.get_coordinates(shapely.from_wkb([x["geometry"] for x in adr])) * [KX, KY])
    gem = [(norm(x["names"]["primary"]), shapely.from_wkb(x["geometry"])) for x in gebiete.to_pylist()
           if x["country"] == "AT" and x["subtype"] in ("locality", "county")]
    flaechen = shapely.STRtree([g for _, g in gem])
    offen = {(gleich(s), norm(g)) for s, _, g in strassen} - set(je_strasse)
    namen = {s for s, _ in offen}
    punkte, wem = [], []
    for geo, n in zip(segmente["geometry"].to_pylist(), segmente["names"].to_pylist()):
        treffer = {gleich(v) for v in {(n or {}).get("primary")} | {r["value"] for r in (n or {}).get("rules") or []}
                   if v} & namen
        if treffer:
            # alle 50 m ein Punkt, damit auch gerade Straßen ganz erfasst sind
            p = shapely.get_coordinates(shapely.segmentize(shapely.transform(
                shapely.from_wkb(geo), lambda c: c * [KX, KY]), 50))
            punkte.append(p)
            wem += [treffer] * len(p)
    entlang = collections.defaultdict(set)
    if punkte:
        p = np.concatenate(punkte)
        weg, nah = baum.query(p, k=3)
        for i, g in zip(*[z.tolist() for z in flaechen.query(shapely.points(p / [KX, KY]), predicate="within")]):
            werte = {adr[a]["postcode"] for w, a in zip(weg[i], nah[i]) if w < 1000} or {""}
            for s in wem[i]:
                entlang[s, gem[g][0]] |= werte

    aus = {}
    for strasse, nummern, gemeinde in strassen:
        key = gleich(strasse), norm(gemeinde)
        a = je_strasse.get(key) or ortsteil.get(key)
        if not a:
            werte = entlang.get(key) or set()
            werte = werte if len(werte) == 1 and "" not in werte else je_gemeinde.get(key[1], set())
            if len(werte) == 1:
                aus[strasse, gemeinde] = next(iter(werte))
            continue
        zahl = collections.Counter(p for w in a.values() for p in w)
        haupt = min(zahl, key=lambda p: (-zahl[p], p))
        if len(zahl) == 1:
            aus[strasse, gemeinde] = haupt
            continue
        teile, liste = collections.defaultdict(list), [x.strip() for x in nummern.split(";") if x.strip()]
        # auch Nummern, die nur das Register kennt, damit von Hand getippte stimmen
        for x in liste + sorted(set(a) - {hnr(x) for x in liste} - {""}, key=natuerlich):
            w = a.get(hnr(x), set())
            if len(w) != 1:
                teile["?"].append(x)
            elif haupt not in w:
                teile[next(iter(w))].append(x)
        aus[strasse, gemeinde] = "&".join(
            [haupt] + [f"{p}={';'.join(teile[p])}" for p in sorted(teile, key=lambda p: (p == "?", p))])
    return aus


# ---------- Dateien ----------

def zeilen_lesen(text: str) -> list[list[str]]:
    return [z.split("|") for z in text.splitlines() if z.startswith("s|") and z.count("|") >= 3]


def letzter_stand(datei: Path) -> dict:
    """Entfernungen und Postleitzahlen aus der zuletzt gespeicherten Fassung (vor dem Neuladen der Straßen)."""
    r = subprocess.run(["git", "show", f"HEAD:daten/{datei.name}"], cwd=ZIEL.parent,
                       capture_output=True, text=True, encoding="utf-8")
    return {(z[1], z[3]): (z[4], z[5], z[6] if len(z) > 6 else "") for z in zeilen_lesen(r.stdout) if len(z) >= 6}


def main() -> int:
    dateien = [d for d in sorted(ZIEL.glob("*.csv")) if d.name != "fernstrassen.csv"]
    inhalt = {d: zeilen_lesen(d.read_text(encoding="utf-8")) for d in dateien}
    strassen = [(z[1], z[2], z[3]) for zz in inhalt.values() for z in zz]
    neu, plz, ausgabe, fehler = {}, {}, None, None
    try:
        f = speicher()
        for ausgabe in ausgaben(f)[:2]:  # ist die neueste noch unvollständig, die davor nehmen
            try:
                print(f"Overture Maps {ausgabe}", flush=True)
                daten = laden(f, ausgabe)
                print(f"  {ergaenzen(daten[1], inhalt)} Ortschaften ohne Straßennamen ergänzt", flush=True)
                strassen = [(z[1], z[2], z[3]) for zz in inhalt.values() for z in zz]
                neu = berechnen(*daten, strassen)
                anteil = len(neu) / len(strassen)
                if anteil < MINDESTANTEIL:
                    raise RuntimeError(f"nur {anteil:.0%} der Straßen mit Entfernung – verworfen")
                plz = postleitzahlen(*daten, strassen)
                anteil = len(plz) / len(strassen)
                if anteil < MINDESTANTEIL:
                    raise RuntimeError(f"nur {anteil:.0%} der Straßen mit Postleitzahl – verworfen")
                fehler = None
                break
            except Exception as e:  # noqa: BLE001
                neu, plz, fehler = {}, {}, f"{ausgabe}: {e}"
                print(f"  FEHLER {fehler}", flush=True)
        if not neu and not fehler:
            fehler = "keine Ausgabe von Overture Maps gefunden"
    except Exception as e:  # noqa: BLE001
        fehler = str(e)
        print(f"FEHLER {fehler}", flush=True)
    mit = mit_plz = 0
    for d, zz in inhalt.items():
        alt = letzter_stand(d)
        aus = []
        for z in zz:
            key = z[1], z[3]
            vorher = alt.get(key, ("", "", ""))
            km, einzeln = neu.get(key) or vorher[:2]
            p = plz.get(key) or vorher[2]
            mit += bool(km)
            mit_plz += bool(p)
            aus.append("|".join(z[:4] + [km, einzeln, p]))
        d.write_text("\n".join(aus) + "\n", encoding="utf-8")
    stand = json.loads((ZIEL / "stand.json").read_text(encoding="utf-8"))
    alt = stand.get("entfernungen", {})
    stand["entfernungen"] = {"ok": not fehler, "mit": mit, "ohne": len(strassen) - mit, "mit_plz": mit_plz,
                             "ausgabe": alt.get("ausgabe") if fehler else ausgabe,
                             "stand": alt.get("stand") if fehler else datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                             **({"fehler": fehler} if fehler else {})}
    (ZIEL / "stand.json").write_text(json.dumps(stand, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"{mit} von {len(strassen)} Straßen mit Entfernung, {mit_plz} mit Postleitzahl", flush=True)
    return 1 if fehler else 0


if __name__ == "__main__":
    sys.exit(main())
