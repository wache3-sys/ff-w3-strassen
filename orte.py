"""Findet neue und geschlossene Lokale, Geschäfte, Kirchen und andere Orte in Kärnten.

Ergebnis ist daten/orte.json mit drei Listen:
- neu:      neu in OpenStreetMap, Adresse durch das österreichische Adressregister bestätigt.
- zu:       geschlossen, umbenannt oder aufgelassen, von mindestens einer Quelle ausdrücklich so gemeldet.
- fraglich: vielleicht geschlossen. Wird nur gemeldet und nicht entfernt.

Neue Orte ohne bestätigte Adresse werden nur gezählt („ohne_adresse“).

Der erste Lauf merkt sich nur den Bestand (daten/orte-bekannt.txt) und meldet nichts.
Danach zählt nur, was sich seither geändert hat. So kommt nichts zurück, was bei
der Prüfung am 2.1.2027 bewusst weggelassen wurde.

Jede Änderung steht bis zum nächsten Lauf in der Datei, danach nicht mehr. Löscht jemand
einen neuen Ort wieder aus der Liste, kommt er deshalb nicht zurück. Der Power-Automate-Flow
überspringt, was schon erledigt ist, und kann gefahrlos wiederholt werden.

Ablauf: nach strassen.py und entfernungen.py (braucht deren Straßen, km und Postleitzahlen).
Feuerwehren und Ärzte sind ausgenommen, sie werden von Hand gepflegt.
"""
import collections
import difflib
import json
import math
import re
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

from entfernungen import KX, KY, RUESTHAUS, ausgaben, gleich, hnr, norm, speicher, tabelle, zeilen_lesen
from strassen import SERVER, UA, ZIEL

BEKANNT = ZIEL / "orte-bekannt.txt"
AUSGABE = ZIEL / "orte.json"
MERKEN_TAGE = 20  # Abstand der Läufe rund 30 Tage: jede Änderung geht genau einmal an den Flow
HOECHSTENS = 200  # mehr Änderungen in einem Monat deuten auf einen Datenfehler hin

AMENITY = ("restaurant|cafe|bar|pub|fast_food|biergarten|ice_cream|food_court|pharmacy|hospital|clinic|veterinary|"
           "school|kindergarten|childcare|college|university|music_school|driving_school|place_of_worship|monastery|"
           "townhall|police|courthouse|prison|bank|post_office|fuel|cinema|theatre|arts_centre|community_centre|"
           "social_centre|social_facility|nursing_home|library|nightclub|casino|events_venue|conference_centre|"
           "exhibition_centre|bus_station|crematorium|animal_shelter")
TOURISM = "hotel|guest_house|hostel|motel|camp_site|caravan_site|museum|gallery|zoo|theme_park|alpine_hut|chalet"
LEISURE = "sports_centre|sports_hall|stadium|swimming_pool|water_park|fitness_centre|golf_course|ice_rink|marina|horse_riding"
FRUEHER = re.compile(r"^(disused|abandoned|was|closed|removed|demolished|razed|old)(:|$)")
ARTEN = ("amenity", "shop", "tourism", "leisure")
ALLGEMEIN = set("trafik kirche kapelle turnhalle werkstatt galerie haarstudio restaurant kiosk kindergarten volksschule "
                "schule parkplatz buffet kantine friseur bäckerei apotheke tankstelle bank post cafe café bar hotel "
                "hofladen campingplatz sportplatz spielplatz schwimmbad bücherei".split())
FUELL = set("gmbh kg og cafe restaurant gasthaus gasthof hotel klagenfurt villach der die das und apotheke bar "
            "filiale shop store am im in an bei st sankt zur zum".split())


def abfrage() -> str:
    teile = "".join(f'nwr(area.k)["name"]["{k}"~"^({w})$"];' for k, w in
                    (("amenity", AMENITY), ("tourism", TOURISM), ("leisure", LEISURE)))
    return ('[out:json][timeout:900];area["name"="Kärnten"]["admin_level"="4"]->.k;('
            + teile + 'nwr(area.k)["name"]["shop"]["shop"!~"^(vacant|no)$"];);out tags center qt;')


def overpass(query: str) -> list[dict]:
    warte, fehler = 30, ""
    for _ in range(5):
        for url in SERVER:
            try:
                r = urllib.request.Request(url, data=urllib.parse.urlencode({"data": query}).encode(),
                                           headers={"User-Agent": UA})
                with urllib.request.urlopen(r, timeout=960) as a:
                    d = json.loads(a.read().decode("utf-8"))
                if d.get("remark"):  # Zeit- oder Speichergrenze: Antwort ist unvollständig
                    raise RuntimeError(d["remark"])
                return d["elements"]
            except Exception as e:  # noqa: BLE001
                fehler = f"{url}: {e}"
                print(f"  {fehler}", flush=True)
        time.sleep(warte)
        warte = min(warte * 2, 600)
    raise RuntimeError(f"Overpass nicht erreichbar ({fehler})")


# ---------- Namen vergleichen ----------

def grund(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").lower().replace("ß", "ss")
    return "".join(c for c in s if not unicodedata.combining(c))


def schlicht(s: str) -> str:
    return re.sub(r"[\W_]", "", re.sub(r"\bsankt\b", "st", grund(s)))


def worte(s: str) -> set:
    return {w for w in re.split(r"[\W_]+", grund(s)) if len(w) > 2} - FUELL


def aehnlich(a: str, b: str) -> bool:
    x, y = schlicht(a), schlicht(b)
    if not x or not y:
        return False
    if x == y or (min(len(x), len(y)) >= 5 and (x in y or y in x)):
        return True
    return bool(worte(a) & worte(b)) or difflib.SequenceMatcher(None, x, y).ratio() > .85


def meter(a, b) -> float:
    return math.hypot((a[0] - b[0]) * KY, (a[1] - b[1]) * KX)


def luftlinie(la: float, lo: float) -> float:
    a, b, c, d = map(math.radians, (*RUESTHAUS, la, lo))
    return 12742 * math.asin(math.sqrt(math.sin((c - a) / 2) ** 2 + math.cos(a) * math.cos(c) * math.sin((d - b) / 2) ** 2))


class Raster:
    """Punkte nach Zellen von rund 300 m, für die Suche in der Nähe."""

    def __init__(self, punkte):
        self.z = collections.defaultdict(list)
        for p, x in punkte:
            self.z[self.zelle(p)].append((p, x))

    @staticmethod
    def zelle(p):
        return int(p[0] * KY // 300), int(p[1] * KX // 300)

    def nah(self, p, weit: float):
        a, b = self.zelle(p)
        aus = [(meter(p, q), x) for i in (-1, 0, 1) for j in (-1, 0, 1) for q, x in self.z.get((a + i, b + j), [])]
        return sorted((t for t in aus if t[0] <= weit), key=lambda t: t[0])


# ---------- Adressen bestätigen ----------

class Adressen:
    def __init__(self, adressen, gebiete, inhalt):
        import shapely
        self.shapely = shapely
        self.zeile = {(gleich(z[1]), norm(z[3])): z for z in inhalt}
        gem = [(norm(x["names"]["primary"]), shapely.from_wkb(x["geometry"])) for x in gebiete
               if x["country"] == "AT" and x["subtype"] in ("locality", "county")]
        bekannt = {g for _, g in self.zeile}
        self.gem = [(n, g) for n, g in gem if n in bekannt]
        self.baum = shapely.STRtree([g for _, g in self.gem])
        self.register = collections.defaultdict(list)
        adr = [x for x in adressen if x["country"] == "AT" and x["street"] and x["number"] and x["address_levels"]]
        for x, (lo, la) in zip(adr, shapely.get_coordinates(shapely.from_wkb([x["geometry"] for x in adr])).tolist()):
            self.register[gleich(x["street"]), norm(x["address_levels"][0]["value"] or ""), hnr(x["number"])].append((la, lo))

    def gemeinde(self, p):
        i = self.baum.query(self.shapely.Point(p[1], p[0]), predicate="within").tolist()
        return self.gem[i[0]][0] if i else None

    def pruefen(self, p, strasse: str, nummer: str):
        """(Straße, Nummer, Gemeinde) in der Schreibweise der Liste oder None."""
        g = self.gemeinde(p)
        z = self.zeile.get((gleich(strasse or ""), g)) if g else None
        if not z or not nummer:
            return None
        for n in (nummer, re.split(r"[;,/\-–]", nummer)[0]):
            if any(meter(p, q) <= 200 for q in self.register.get((gleich(strasse), g, hnr(n)), [])):
                return z[1], n.strip().replace(" ", ""), z[3]
        return None

    def werte(self, adresse):
        """km und Postleitzahl der Hausnummer laut Straßendatei."""
        s, n, o = adresse
        z = (self.zeile[gleich(s), norm(o)] + [""] * 3)[:7]
        km = dict(t.split("=") for t in z[5].split(";") if "=" in t)
        km = {hnr(k): v for k, v in km.items()}.get(hnr(n), z[4])
        haupt, *rest = z[6].split("&")
        for t in rest:
            p, _, nummern = t.partition("=")
            if hnr(n) in {hnr(x) for x in nummern.split(";")}:
                haupt = "" if p == "?" else p
        return km, haupt


def zerlegen(f: str):
    m = re.match(r"^(.*?\D)[\s,]+(\d+\s?[a-zA-Z]?(?:\s?[-/–]\s?\d+[a-zA-Z]?)?)\s*(?:,.*)?$", (f or "").strip())
    return (m[1].strip(" ,"), m[2].replace(" ", "")) if m else None


# ---------- Hauptteil ----------

def bereinigt(e: dict):
    t = e.get("tags", {})
    name = re.sub(r"\s+", " ", t.get("name", "").replace("|", " ").replace('"', "")).strip()
    if len(name) < 3 or name.lower() in ALLGEMEIN or re.search(r"feuerwehr|^ff ", name, re.I):
        return None
    if t.get("amenity") == "place_of_worship" and not re.search(
            r"kirche|kapelle|moschee|dom\b|saal|münster|zeugen|kloster|gemeinde|tempel|stift", name, re.I):
        name = "Kirche " + name
    p = (e["lat"], e["lon"]) if "lat" in e else (e["center"]["lat"], e["center"]["lon"]) if "center" in e else None
    if not p:
        return None
    return dict(id=e["type"][0] + str(e["id"]), t=name, p=p,
                s=t.get("addr:street") or t.get("addr:place") or "", n=t.get("addr:housenumber", ""))


def aufloesen(o: dict, adressen: Adressen, orte: Raster):
    """(Adresse, Grund). Beide Quellen dürfen sich nicht widersprechen."""
    eigen = adressen.pruefen(o["p"], o["s"], o["n"]) if o["n"] else None
    fremd = None
    for _, x in orte.nah(o["p"], 200):
        if aehnlich(o["t"], x["t"]) and x["op"] != "permanently_closed" and x["adr"]:
            fremd = adressen.pruefen(o["p"], *x["adr"])
            if fremd:
                break
    if eigen and fremd and (gleich(eigen[0]), hnr(eigen[1])) != (gleich(fremd[0]), hnr(fremd[1])):
        return None, f"zwei Adressen: {eigen[0]} {eigen[1]} oder {fremd[0]} {fremd[1]}"
    if eigen or fremd:
        return eigen or fremd, ""
    return None, "Adresse nicht bestätigt"


def lesen() -> dict:
    if not BEKANNT.exists():
        return {}
    aus = {}
    for z in BEKANNT.read_text(encoding="utf-8").splitlines():
        f = z.split("|")
        if len(f) == 7:
            aus[f[0]] = dict(id=f[0], t=f[1], p=(float(f[2]), float(f[3])), a=tuple(f[4:7]) if f[4] else None)
    return aus


def schreiben(bekannt: dict):
    BEKANNT.write_text("".join(
        "|".join([o["id"], o["t"], f"{o['p'][0]:.5f}", f"{o['p'][1]:.5f}", *(o["a"] or ("", "", ""))]) + "\n"
        for o in sorted(bekannt.values(), key=lambda o: (o["id"][0], int(o["id"][1:])))), encoding="utf-8")


def eintrag(o: dict, adressen: Adressen, heute: str) -> dict:
    s, n, g = o["a"]
    km, plz = adressen.werte(o["a"])
    prio = (4 if g == "Klagenfurt am Wörthersee" else 5) + min(luftlinie(*o["p"]), 99) / 100
    return {"id": o["id"], "t": o["t"], "g": f"{s} {n} · {g}", "h": f"@{s}|{n}|{g}", "prio": round(prio, 4),
            "km": float(km) if km else None, "plz": plz, "seit": heute}


def vergleichen(alt: dict, jetzt: dict, adressen: Adressen, orte: Raster, tags: dict, heute: str):
    """tags: heutige Angaben zu verschwundenen Objekten, {id: tags} (fehlt: gelöscht)."""
    neu, zu, fraglich, ohne, bestand = [], [], [], [], {}
    raster_alt = Raster([(o["p"], o) for o in alt.values()])
    raster_neu = Raster([(o["p"], o) for o in jetzt.values()])

    def gibt_es_noch(o):
        return any(aehnlich(o["t"], x["t"]) for _, x in raster_neu.nah(o["p"], 250))

    def melden(o, sicher, warum):
        if not o["a"]:  # ohne bestätigte Adresse steht der Ort kaum in der Liste
            return
        s, n, g = o["a"]
        offen = [x for _, x in orte.nah(o["p"], 250) if aehnlich(o["t"], x["t"])]
        if any(x["op"] == "open" for x in offen):
            # Firmenverzeichnisse hinken nach: Ein ausdrücklicher Eintrag in OpenStreetMap wiegt mehr
            warum += ", zweite Quelle meldet noch offen"
        elif any(x["op"] == "permanently_closed" for x in offen):
            sicher, warum = True, warum + ", zweite Quelle bestätigt es"
        if sicher:
            zu.append({"id": o["id"], "t": o["t"], "h": f"@{s}|{n}|{g}", "g": f"{s} {n} · {g}", "grund": warum, "seit": heute})
        else:
            fraglich.append({"t": o["t"], "h": f"@{s}|{n}|{g}", "g": f"{s} {n} · {g}", "grund": warum})

    for i, o in jetzt.items():
        a = alt.get(i)
        if a and aehnlich(a["t"], o["t"]):
            bestand[i] = dict(a, p=o["p"])
            continue
        if any(aehnlich(o["t"], x["t"]) for _, x in raster_alt.nah(o["p"], 250)):
            o["a"] = aufloesen(o, adressen, orte)[0]  # derselbe Ort, nur neu gezeichnet
            bestand[i] = o
            continue
        o["a"], warum = aufloesen(o, adressen, orte)
        bestand[i] = o
        if any(x["op"] == "permanently_closed" and aehnlich(o["t"], x["t"]) for _, x in orte.nah(o["p"], 250)):
            o["a"], warum = None, "zweite Quelle meldet geschlossen"
        if o["a"]:
            neu.append(eintrag(o, adressen, heute))
        else:
            ohne.append(o["t"])
            print(f"  nicht übernommen: {o['t']} ({o['s']} {o['n']}): {warum}", flush=True)
        if a and not gibt_es_noch(a):
            melden(a, True, f"heißt jetzt „{o['t']}“")
    for i, a in alt.items():
        if i in jetzt or gibt_es_noch(a):
            continue
        t = tags.get(i)
        if t is None:
            melden(a, False, "in OpenStreetMap gelöscht")
        elif any(FRUEHER.match(k) for k in t) or t.get("shop") == "vacant" or t.get("opening_hours") in ("closed", "off"):
            melden(a, True, "in OpenStreetMap als geschlossen eingetragen")
        else:
            melden(a, False, "in OpenStreetMap geändert")
    return neu, zu, fraglich, ohne, bestand


def zusammenfuehren(alt: dict, neu: list, zu: list, heute: str) -> tuple[list, list]:
    grenze = (date.fromisoformat(heute) - timedelta(days=MERKEN_TAGE)).isoformat()
    k = lambda x: (x["t"].lower(), x["h"].lower())  # noqa: E731
    weg, da = {k(x) for x in zu}, {k(x) for x in neu}
    n = {k(x): x for x in alt.get("neu", []) if x["seit"] >= grenze and k(x) not in weg} | {k(x): x for x in neu}
    z = {k(x): x for x in alt.get("zu", []) if x["seit"] >= grenze and k(x) not in da} | {k(x): x for x in zu}
    s = lambda d: sorted(d.values(), key=lambda x: (x["seit"], x["t"]))  # noqa: E731
    return s(n), s(z)


def laden():
    f, fehler = speicher(), "keine Ausgabe von Overture Maps gefunden"
    for a in ausgaben(f)[:2]:
        try:
            print(f"Overture Maps {a}", flush=True)
            return a, (
                tabelle(f, a, "addresses", "address", ["geometry", "street", "number", "country", "address_levels"]).to_pylist(),
                tabelle(f, a, "divisions", "division_area", ["geometry", "names", "country", "subtype"]).to_pylist(),
                tabelle(f, a, "places", "place", ["geometry", "names", "addresses", "operating_status", "confidence"]).to_pylist())
        except Exception as e:  # noqa: BLE001
            fehler = f"{a}: {e}"
            print(f"  FEHLER {fehler}", flush=True)
    raise RuntimeError(fehler)


def orte_raster(orte) -> Raster:
    import shapely
    orte = [x for x in orte if (x["names"] or {}).get("primary")]
    p = shapely.get_coordinates(shapely.from_wkb([x["geometry"] for x in orte])).tolist()
    return Raster([((la, lo), dict(t=x["names"]["primary"], op=x["operating_status"],
                                   adr=zerlegen((x["addresses"] or [{}])[0].get("freeform")))) for x, (lo, la) in zip(orte, p)])


def main() -> int:
    heute = datetime.now(timezone.utc).date().isoformat()
    alt = json.loads(AUSGABE.read_text(encoding="utf-8")) if AUSGABE.exists() else {}
    try:
        roh = overpass(abfrage())
        jetzt = {o["id"]: o for o in map(bereinigt, roh) if o}
        bekannt = lesen()
        print(f"{len(jetzt)} Orte in OpenStreetMap, {len(bekannt)} bisher bekannt", flush=True)
        if len(jetzt) < max(1000, .9 * len(bekannt)):
            raise RuntimeError(f"nur {len(jetzt)} Orte geladen – verworfen")
        ausgabe, (adr, geb, orte) = laden()
        inhalt = [z for d in ZIEL.glob("*.csv") if d.name != "fernstrassen.csv"
                  for z in zeilen_lesen(d.read_text(encoding="utf-8"))]
        adressen, raster = Adressen(adr, geb, inhalt), orte_raster(orte)
        if not bekannt:
            for o in jetzt.values():
                o["a"] = aufloesen(o, adressen, raster)[0]
            neu, zu, fraglich, ohne, bestand = [], [], [], [], jetzt
            print(f"  Erster Lauf: {sum(bool(o['a']) for o in jetzt.values())} mit bestätigter Adresse gemerkt", flush=True)
        else:
            fehlt = [i for i in bekannt if i not in jetzt]
            tags = {}
            for art, lang in (("n", "node"), ("w", "way"), ("r", "relation")):
                ids = ",".join(i[1:] for i in fehlt if i[0] == art)
                if ids:
                    tags |= {art + str(e["id"]): e.get("tags", {})
                             for e in overpass(f"[out:json][timeout:180];{lang}(id:{ids});out tags;")}
            neu, zu, fraglich, ohne, bestand = vergleichen(bekannt, jetzt, adressen, raster, tags, heute)
            if max(len(neu), len(zu)) > HOECHSTENS:
                raise RuntimeError(f"ungewöhnlich viele Änderungen ({len(neu)} neu, {len(zu)} geschlossen) – verworfen")
    except Exception as e:  # noqa: BLE001
        print(f"FEHLER {e}", flush=True)
        alt.update(ok=False, fehler=str(e)[:300])
        AUSGABE.write_text(json.dumps(alt, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return 1
    print(f"{len(neu)} neu, {len(zu)} geschlossen, {len(fraglich)} fraglich", flush=True)
    neu, zu = zusammenfuehren(alt, neu, zu, heute)
    AUSGABE.write_text(json.dumps({
        "stand": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "ok": True, "ausgabe": ausgabe,
        "bekannt": len(bestand), "ohne_adresse": len(ohne), "neu": neu, "zu": zu, "fraglich": fraglich}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    schreiben(bestand)
    return 0


if __name__ == "__main__":
    sys.exit(main())
