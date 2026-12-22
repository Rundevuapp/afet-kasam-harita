"""Bir bölgenin yol tarifi ve adres arama dosyasını (.yol) üretir.

Kullanım: python rota.py -kod schwaben [-kod 35 ...] -out cikti
Veri: Overture Maps (yollar ve yer adları OpenStreetMap'ten, ODbL; işletmeler CDLA-Permissive-2.0).
Dosya biçimi README.md'de anlatılır. Çıktı aynı sürümler için her zaman bayt bayt aynıdır.
"""
import argparse, collections, gzip, hashlib, json, math, os, re, struct, time, unicodedata, zlib

import mapbox_vector_tile
import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import shapely
from pmtiles.reader import all_tiles
from shapely.geometry import shape

import overture

BICIM = 1
SINIR_PAYI = 0.04  # derece; harita dosyalarındaki ~4 km'lik pay ile aynı
HUCRE = 5000       # mikro derece (yaklaşık 500 m)

# --- Yol sınıfları (uygulamadaki YolSinifi ile aynı sırada) ---
SINIF = {s: i for i, s in enumerate([
    "motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential", "living_street",
    "service", "track", "pedestrian", "footway", "path", "steps", "cycleway", "bridleway", "unknown"])}
HIZ = dict(motorway=120, trunk=95, primary=75, secondary=65, tertiary=55, unclassified=45, residential=30,
           living_street=10, service=15, track=10, unknown=20)
ARABA_YOK = {"pedestrian", "footway", "path", "steps", "cycleway", "bridleway"}

# Kenar bayrakları
ARABA_ILERI, ARABA_GERI, YAYA, KOPRU, TUNEL, TOPRAK, KISITLI, BAGLANTI = (1 << i for i in range(8))
DONEL, ADA_ARABA, ADA_YAYA = (1 << i for i in range(8, 11))

# --- Arama türleri (uygulamadaki YerTuru ile aynı sırada) ---
TURLER = ["sokak", "sehir", "ilce", "koy", "mahalle", "istasyon", "havalimani", "otobus", "hastane", "eczane",
          "saglik", "polis", "itfaiye", "resmi", "konaklama", "market", "akaryakit", "yemek", "ibadet", "okul",
          "banka", "kultur", "spor", "park", "alisveris"]
TUR = {t: i for i, t in enumerate(TURLER)}
KATEGORI = {}
for _t, _k in {
    "istasyon": "train_station metro_station light_rail_and_subway_station",
    "havalimani": "airport airport_terminal",
    "otobus": "bus_station public_transit_facility_or_service",
    "hastane": "hospital",
    "eczane": "pharmacy",
    "saglik": "primary_care_or_general_clinic outpatient_care_facility pediatric_clinic surgery emergency_or_urgent_care_facility health_care dental_clinic",
    "polis": "police_station law_enforcement police_department",
    "itfaiye": "fire_station",
    "resmi": "government_office embassy post_office town_hall courthouse community_and_government library",
    "konaklama": "hotel lodging private_lodging holiday_rental_home guest_house bed_and_breakfast resort inn hostel motel campground",
    "market": "food_and_beverage_store drugstore grocery_store supermarket superstore convenience_store discount_store warehouse_club_store",
    "akaryakit": "gas_station ev_charging_station",
    "yemek": "restaurant casual_eatery cafe coffee_shop fast_food_restaurant bar bakery",
    "ibadet": "christian_place_of_worship muslim_place_of_worship jewish_place_of_worship place_of_worship",
    "okul": "elementary_school middle_school high_school school college_university preschool place_of_learning",
    "banka": "bank_or_credit_union atm",
    "kultur": "museum historic_site art_gallery music_venue stadium_arena theatre movie_theater event_venue",
    "spor": "swimming_pool sports_complex sport_or_fitness_facility",
    "park": "park playground zoo",
    "alisveris": "shopping shopping_mall electronics_store fashion_and_apparel_store",
}.items():
    for _x in _k.split():
        KATEGORI[_x] = TUR[_t]


# Bu türlerde genel sınıf yetmez (ör. "eczane ve parfümeri" sınıfında işitme cihazcısı da var)
KESIN = {"pharmacy_and_drug_store", "airport", "medical_service", "public_transit_facility_or_service"}
BIRLIK = re.compile(r"^(Verwaltungsgemeinschaft|Gemeindeverwaltungsverband|Landkreis|Kreis|Samtgemeinde|Amt|GVV|VVG|VG) |\(VGem\)|\(VVG")


def yer_turu(genel, asil):
    t = KATEGORI.get(asil)
    return t if t is not None or genel in KESIN else KATEGORI.get(genel)


# Acil yerler harita dosyasındaki OpenStreetMap kaydından gelir; işletme verisinde "hastane" diye muayenehaneler de var.
OSM_YER = {"hospital": ("hastane", 112), "clinic": ("saglik", 70), "police": ("polis", 100), "fire_station": ("itfaiye", 80),
           "townhall": ("resmi", 85)}
# Durak ve havalimanları: Overture "infrastructure" (OpenStreetMap)
DURAK = {"railway_station": ("istasyon", 108), "railway_halt": ("istasyon", 104), "subway_station": ("istasyon", 100),
         "bus_station": ("otobus", 95), "ferry_terminal": ("otobus", 90), "international_airport": ("havalimani", 130),
         "regional_airport": ("havalimani", 120), "municipal_airport": ("havalimani", 110), "airport": ("havalimani", 100)}


def ad_uygun(tur, ad):
    """İşletme verisindeki eczane ve hastaneleri adından doğrular."""
    a = sade(ad)
    if tur == TUR["eczane"]:
        return TUR["eczane"] if re.search("apothek|pharm|ecza", a) else TUR["saglik"]
    if tur == TUR["hastane"]:
        return TUR["hastane"] if re.search(r"hastane(si)?$|krankenhaus|klinikum", a) else TUR["saglik"]
    return tur


def harita_indir(dosya, on):
    kok = os.path.dirname(os.path.abspath(__file__))
    kat = json.load(open(os.path.join(kok, "harita_katalog_de.json" if on == "de" else "harita_katalog.json")))
    il = next(i for i in kat["iller"] if i["dosya"] == dosya)
    v = overture._al(f"https://github.com/Rundevuapp/afet-kasam-harita/releases/download/v{kat['surum']}/{dosya}")
    if hashlib.sha256(v).hexdigest() != il["sha256"]:
        raise SystemExit(f"{dosya}: özet tutmuyor")
    return v


def harita_yerleri(veri, alan, baglam):
    bul = {}
    kaynak = lambda konum, boy: veri[konum:konum + boy]
    for (z, tx, ty), v in all_tiles(kaynak):
        if z != 14:
            continue
        k = mapbox_vector_tile.decode(gzip.decompress(v), default_options={"y_coord_down": True}).get("pois")
        for f in (k or {"features": []})["features"]:
            o = f["properties"]
            if o.get("kind") not in OSM_YER or not o.get("name"):
                continue
            px, py = f["geometry"]["coordinates"]
            x = (tx + px / k["extent"]) / 2 ** 14 * 360 - 180
            y = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (ty + py / k["extent"]) / 2 ** 14))))
            # Karo kenarındaki yer iki karoda da var
            bul.setdefault((o["kind"], o["name"], round(x, 3), round(y, 3)), (x, y))
    l = [(a, q) for a, q in sorted(bul.items()) if alan.contains(shapely.Point(q))]
    if not l:
        return []
    bg = baglam(np.array([q[0] for _, q in l]), np.array([q[1] for _, q in l]))
    return [(q[1], q[0], TUR[OSM_YER[a[0]][0]], OSM_YER[a[0]][1], " ".join(a[1].split()), ", ".join(x for x in b if x))
            for (a, q), b in zip(l, bg)]


def durak_yerleri(kutu, alan, surum, baglam):
    t = overture.oku(surum, "base", "infrastructure", kutu, ["geometry", "names", "class"])
    l = []
    for g, n, s in zip(t["geometry"].to_pylist(), t["names"].to_pylist(), t["class"].to_pylist()):
        if s in DURAK and (n or {}).get("primary"):
            q = shapely.from_wkb(g).representative_point()
            if alan.contains(q):
                l.append((q.y, q.x, s, " ".join(n["primary"].split())))
    if not l:
        return []
    bg = baglam(np.array([q[1] for q in l]), np.array([q[0] for q in l]))
    return [(la, lo, TUR[DURAK[s][0]], DURAK[s][1], ad, ", ".join(x for x in b if x and x != ad)) for (la, lo, s, ad), b in zip(l, bg)]


def sade(s):
    """Uygulamadaki HaritaKatalogu.aramaMetni ile aynı sonucu verir."""
    s = s.replace("İ", "i").replace("I", "i").lower().replace("ı", "i").replace("ß", "ss")
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def erisim(kurallar, sinif, orta):
    """(araba ileri, araba geri, yaya, kısıtlı). Sonraki kural öncekini ezer."""
    araba = [sinif not in ARABA_YOK] * 2
    yaya = sinif != "motorway"
    kisitli = sinif == "track"
    for r in kurallar or ():
        ara = r["between"]
        if ara and not (ara[0] <= orta <= ara[1]):
            continue
        w = r["when"] or {}
        if w.get("vehicle") or w.get("during"):
            continue
        izin = r["access_type"] != "denied"
        kosul = (w.get("using") or []) + (w.get("recognized") or [])
        mod, yon = w.get("mode"), w.get("heading")
        if not mod or any(m in ("car", "motor_vehicle", "vehicle") for m in mod):
            for i, y in enumerate(("forward", "backward")):
                if yon and yon != y:
                    continue
                if izin and kosul:
                    gecer = any(k in ("at_destination", "as_private", "as_customer") for k in kosul)
                    araba[i] = gecer and sinif not in ARABA_YOK
                    kisitli = True
                elif izin:
                    # "allowed" tek başına yaya yolunu araba yoluna çevirmez; açıkça taşıt demeli.
                    araba[i] = bool(mod) or sinif not in ARABA_YOK
                elif not kosul:
                    araba[i] = False
        if (not mod and not yon) or (mod and "foot" in mod):
            if izin or not kosul:
                yaya = izin and not ("as_permitted" in kosul or "for_forestry" in kosul)
    return araba[0], araba[1], yaya, kisitli


def hiz(sinif, altsinif, sinirlar, orta):
    v = HIZ.get(sinif, 5)
    if altsinif == "link":
        v = min(v, 55)
    for s in sinirlar or ():
        if s["when"] or not s["max_speed"] or (s["between"] and not s["between"][0] <= orta <= s["between"][1]):
            continue
        m = s["max_speed"]["value"] * (1.609 if s["max_speed"]["unit"] == "mph" else 1)
        v = min(max(v, m) if sinif in ("motorway", "trunk", "primary", "secondary", "tertiary") else v, m)
        break
    v *= 0.9 if v > 60 else 0.72  # şehir içi: ışık ve kavşak payı
    return max(4, min(130, round(v)))


def aralikta(kurallar, deger, a, b):
    for r in kurallar or ():
        ara = r["between"] or (0.0, 1.0)
        if ara[0] < b - 1e-9 and ara[1] > a + 1e-9 and deger(r):
            return True
    return False


class Metinler:
    def __init__(self):
        self.sira, self.liste = {}, []

    def no(self, s):
        n = self.sira.get(s)
        if n is None:
            n = self.sira[s] = len(self.liste)
            self.liste.append(s)
        return n

    def yaz(self):
        b = [s.encode() for s in self.liste]
        konum = np.zeros(len(b) + 1, "<u4")
        konum[1:] = np.cumsum([len(x) for x in b])
        return konum.tobytes(), b"".join(b)


def vint(cikti, n):
    n = (n << 1) ^ (n >> 63)
    while n > 127:
        cikti.append(n & 127 | 128)
        n >>= 7
    cikti.append(n)


def ag_kur(seg, alan):
    """Yol tablosundan düğümler, kenarlar ve dönüş yasakları."""
    seg = seg.filter(pc.equal(seg["subtype"], "road"))
    geo = shapely.from_wkb(seg["geometry"].to_numpy(zero_copy_only=False))
    shapely.prepare(alan)
    tut = shapely.intersects(alan, geo)
    seg, geo = seg.filter(pa.array(tut)), geo[tut]
    # Bayt bayt aynı çıktı için sabit sıra
    sira = np.argsort(np.array(seg["id"].to_pylist()), kind="stable")
    seg, geo = seg.take(pa.array(sira)), geo[sira]
    nokta, kime = shapely.get_coordinates(geo, return_index=True)
    bas = np.searchsorted(kime, np.arange(len(geo) + 1))
    # Dönüş yasağı olan yollar ve hedefleri; diğerlerinin kavşak kimliklerini tutmaya gerek yok
    pt = seg.filter(pc.is_valid(seg["prohibited_transitions"])).select(["id", "prohibited_transitions"]).to_pylist()
    yasakli = {r["id"] for r in pt} | {x["segment_id"] for r in pt for q in r["prohibited_transitions"] for x in q["sequence"]}
    adlar = Metinler()
    adlar.no("\t")
    dugum_no, dugum = {}, []
    kenar = []   # (a, b, uzunluk dm, ad, sınıf, hız, bayrak, geometri konumu)
    geom = bytearray(b"\0")
    parca = {}   # segment -> [(bağlantı kimliği baş, son, kenar no)]
    silinebilir = []
    uyusmaz = 0

    def dugum_al(kimlik, x, y):
        nonlocal uyusmaz
        n = dugum_no.get(kimlik)
        if n is None:
            n = dugum_no[kimlik] = len(dugum)
            dugum.append((y, x))
        elif dugum[n] != (y, x):
            uyusmaz += 1
        return n

    PARTI = 50000
    for i in range(len(geo)):
        if i % PARTI == 0:  # bellek için parça parça aç
            s = {c: seg[c].slice(i, PARTI).to_pylist() for c in
                 ("id", "class", "subclass", "names", "routes", "connectors", "access_restrictions",
                  "road_surface", "road_flags", "speed_limits")}
        gi, i = i, i % PARTI
        sinif = s["class"][i] or "unknown"
        if sinif not in SINIF:
            sinif = "unknown"
        p = np.rint(nokta[bas[gi]:bas[gi + 1]] * 1e6).astype(np.int64)
        fark = np.diff(nokta[bas[gi]:bas[gi + 1]], axis=0)
        boy = np.hypot(fark[:, 0] * math.cos(math.radians(nokta[bas[gi], 1])), fark[:, 1]) * 111195
        yol = np.concatenate([[0.0], np.cumsum(boy)])
        toplam = yol[-1]
        if toplam <= 0:
            continue
        oran = yol / toplam
        # Kesme yerleri: kavşaklar ve erişim kuralının değiştiği noktalar
        kes = {}
        for c in s["connectors"][i]:
            j = int(np.argmin(np.abs(oran - c["at"])))
            kes.setdefault(j, c["connector_id"])
        for r in s["access_restrictions"][i] or ():
            for u in r["between"] or ():
                j = int(np.argmin(np.abs(oran - u)))
                kes.setdefault(j, (int(p[j, 0]), int(p[j, 1])))
        for j in (0, len(p) - 1):
            kes.setdefault(j, (int(p[j, 0]), int(p[j, 1])))
        yerler = sorted(kes)
        ad = (s["names"][i] or {}).get("primary") or ""
        # Tabelada yazan numara: "A 9" varken Avrupa yolu numarası "E 52" söylenmesin
        refler = [r["ref"] for r in s["routes"][i] or () if r["ref"]]
        ref = next((r for r in refler if not re.match(r"E ?\d", r)), refler[0] if refler else "")
        ad_no = adlar.no(ad.replace("\t", " ") + "\t" + ref)
        parcalar = []
        if s["id"][i] in yasakli:
            parca[s["id"][i]] = parcalar
        giris_yolu = s["subclass"][i] in ("driveway", "parking_aisle") and not ad
        for j, k in zip(yerler, yerler[1:]):
            a, b = oran[j], oran[k]
            orta = (a + b) / 2
            ai, ag, yy, kis = erisim(s["access_restrictions"][i], sinif, orta)
            if not (ai or ag or yy):
                continue
            by = (ARABA_ILERI * ai | ARABA_GERI * ag | YAYA * yy | KISITLI * kis
                  | BAGLANTI * (s["subclass"][i] == "link"))
            fl = s["road_flags"][i]
            by |= KOPRU * aralikta(fl, lambda r: "is_bridge" in r["values"], a, b)
            by |= TUNEL * aralikta(fl, lambda r: "is_tunnel" in r["values"], a, b)
            by |= DONEL * aralikta(fl, lambda r: "is_roundabout" in r["values"], a, b)
            by |= TOPRAK * aralikta(s["road_surface"][i], lambda r: r["value"] in ("unpaved", "gravel", "dirt"), a, b)
            na = dugum_al(kes[j], int(p[j, 0]), int(p[j, 1]))
            nb = dugum_al(kes[k], int(p[k, 0]), int(p[k, 1]))
            konum = 0
            if k - j > 1:
                konum = len(geom)
                vint(geom, k - j - 1)
                ox, oy = p[j]
                for m in range(j + 1, k):
                    vint(geom, int(p[m, 1] - oy)); vint(geom, int(p[m, 0] - ox))
                    ox, oy = p[m]
            parcalar.append((kes[j], kes[k], len(kenar)))
            kenar.append((na, nb, max(1, round((yol[k] - yol[j]) * 10)), ad_no, SINIF[sinif],
                          hiz(sinif, s["subclass"][i], s["speed_limits"][i], orta), by, konum))
            silinebilir.append(giris_yolu)

    yasak = set()
    for q in pt:
        for r in q["prohibited_transitions"]:
            w = r["when"] or {}
            mod = w.get("mode")
            if len(r["sequence"]) != 1 or w.get("during") or w.get("vehicle") or w.get("using") or w.get("recognized"):
                continue
            if mod and not any(m in ("car", "motor_vehicle", "vehicle") for m in mod):
                continue
            c, hedef = r["sequence"][0]["connector_id"], r["sequence"][0]["segment_id"]
            y1, y2 = w.get("heading"), r["final_heading"]
            gelen = [e * 2 + (0 if z == c else 1) for a, z, e in parca.get(q["id"], ())
                     if (z == c and y1 != "backward") or (a == c and y1 != "forward")]
            giden = [e * 2 + (0 if a == c else 1) for a, q, e in parca.get(hedef, ())
                     if (a == c and y2 != "backward") or (q == c and y2 != "forward")]
            yasak.update((x, y) for x in gelen for y in giden)
    print(f"  {len(dugum)} düğüm, {len(kenar)} kenar, {len(yasak)} dönüş yasağı, {uyusmaz} uyuşmaz bağlantı", flush=True)
    return sadelestir(dugum, kenar, geom, sorted(yasak), np.array(silinebilir)) + (adlar,)


def geo_oku(geom, g):
    """Kenarın ara nokta farkları: [(enlem, boylam), ...]"""
    def oku():
        nonlocal g
        r = s = 0
        while True:
            c = geom[g]; g += 1
            r |= (c & 127) << s; s += 7
            if c < 128:
                return (r >> 1) ^ -(r & 1)
    return [(oku(), oku()) for _ in range(oku())]


def sadelestir(dugum, kenar, geom, yasak, silinebilir):
    """Çıkmaz ev girişlerini atar, ortasında kavşak olmayan art arda yolları tek kenar yapar."""
    N = len(dugum)
    k = np.array(kenar, dtype=np.int64)
    korunan = {x >> 1 for c in yasak for x in c}
    for _ in range(2):
        der = np.bincount(np.r_[k[:, 0], k[:, 1]], minlength=N + 1)
        at = silinebilir & ((der[k[:, 0]] == 1) | (der[k[:, 1]] == 1))
        if korunan:
            at[list(korunan)] = False
        # Atılan kenar listede kalır (yasakların kenar numarası değişmesin); uçları kendi başına bir düğüme gider
        k[at, 0] = k[at, 1] = N
        silinebilir = silinebilir & ~at
    var = np.flatnonzero(k[:, 0] < N)
    komsu = collections.defaultdict(list)
    kl = k.tolist()
    for e in var.tolist():
        komsu[kl[e][0]].append(e)
        komsu[kl[e][1]].append(e)
    yasak_dugum = {n for e in korunan for n in kl[e][:2]}

    def ters(by):
        return by & ~(ARABA_ILERI | ARABA_GERI) | (ARABA_ILERI if by & ARABA_GERI else 0) | (ARABA_GERI if by & ARABA_ILERI else 0)

    def yonde(e, n):
        """n düğümünden çıkan yönde (ad, sınıf, hız, bayrak)"""
        r = kl[e]
        return (r[3], r[4], r[5], r[6] if r[0] == n else ters(r[6]))

    def birlesir(n):
        l = komsu.get(n, ())
        if len(l) != 2 or l[0] == l[1] or n in yasak_dugum:
            return False
        e, f = l
        ob = yonde(f, n)
        ge = yonde(e, n)
        return ge[:3] == ob[:3] and ters(ge[3]) == ob[3]

    orta = {n for n in komsu if birlesir(n)}
    gorulen, yeni, eski_yeni, g2 = set(), [], {}, bytearray(b"\0")
    dl = dugum
    for e in var.tolist():
        if e in gorulen:
            continue
        r = kl[e]
        # Zincirin başına git
        if r[0] in orta and r[1] in orta:
            continue
        bas = r[0] if r[0] not in orta else r[1]
        zincir, n, x = [], bas, e
        while True:
            gorulen.add(x)
            q = kl[x]
            obur = q[1] if q[0] == n else q[0]
            zincir.append((x, q[0] == n))
            if obur not in orta:
                break
            l = komsu[obur]
            x, n = (l[0] if l[1] == x else l[1]), obur
        ekle(yeni, eski_yeni, g2, zincir, bas, obur, kl, dl, geom, yonde)
    for e in var.tolist():  # içinde hiç kavşak olmayan halkalar
        if e not in gorulen:
            r = kl[e]
            ekle(yeni, eski_yeni, g2, [(e, True)], r[0], r[1], kl, dl, geom, yonde)
    kul = sorted({n for r in yeni for n in r[:2]})
    no = {n: i for i, n in enumerate(kul)}
    yeni = [(no[r[0]], no[r[1]]) + r[2:] for r in yeni]
    y2 = [(eski_yeni[a >> 1] * 2 + (a & 1), eski_yeni[b >> 1] * 2 + (b & 1)) for a, b in yasak]
    print(f"  sadeleşti: {len(kul)} düğüm, {len(yeni)} kenar", flush=True)
    return [dugum[n] for n in kul], yeni, g2, y2


def ekle(yeni, eski_yeni, g2, zincir, bas, son, kl, dl, geom, yonde):
    if len(zincir) == 1:
        e, duz = zincir[0]
        if not duz:  # tek kenarın yönünü koru (yasaklar yöne bağlı)
            bas, son, duz = son, bas, True
            zincir = [(e, True)]
    ara, n, boy = [], bas, 0
    for i, (e, duz) in enumerate(zincir):
        r = kl[e]
        u, x = dl[r[0]]
        ic = []
        if r[7]:
            for a, b in geo_oku(geom, r[7]):
                u += a; x += b
                ic.append((u, x))
        ara += ic if duz else ic[::-1]
        n = r[1] if duz else r[0]
        boy += r[2]
        if i < len(zincir) - 1:
            ara.append(dl[n])
    konum = 0
    if ara:
        konum = len(g2)
        vint(g2, len(ara))
        u, x = dl[bas]
        for a, b in ara:
            vint(g2, a - u); vint(g2, b - x)
            u, x = a, b
    oz = yonde(zincir[0][0], bas)
    if len(zincir) == 1:
        oz = (oz[0], oz[1], oz[2], kl[zincir[0][0]][6])
        eski_yeni[zincir[0][0]] = len(yeni)
    yeni.append((bas, son, boy) + oz + (konum,))


def adalar(n, a, b, uygun, esik=400):
    """Büyük ağa bağlı olmayan küçük yol parçaları (birleşik kümeler)."""
    ata = np.arange(n)
    e = np.flatnonzero(uygun)
    while True:
        k = np.minimum(ata[a[e]], ata[b[e]])
        yeni = ata.copy()
        np.minimum.at(yeni, ata[a[e]], k)
        np.minimum.at(yeni, ata[b[e]], k)
        while True:
            z = yeni[yeni]
            if (z == yeni).all():
                break
            yeni = z
        if (yeni == ata).all():
            break
        ata = yeni
    boy = np.bincount(ata[a[e]], minlength=n)
    return uygun & (boy[ata[a]] < esik)


def yerler_kur(kutu, alan, seg_bilgi, surum, turkiye, harita_dosyasi):
    """Arama kayıtları: (enlem, boylam, tür, önem, ad, açıklama)."""
    kayit = []
    dv = overture.oku(surum, "divisions", "division", kutu,
                      ["id", "geometry", "names", "subtype", "class", "population", "hierarchies"])
    da = overture.oku(surum, "divisions", "division_area", kutu, ["division_id", "geometry", "names", "subtype", "class", "is_land"])
    tutulan = pc.is_in(da["subtype"], pa.array(["county", "localadmin", "locality", "neighborhood", "macrohood"]))
    if not turkiye:  # Berlin ve Hamburg hem şehir hem eyalet
        tutulan = pc.or_(tutulan, pc.and_(pc.equal(da["subtype"], "region"),
                                          pc.is_in(pc.struct_field(da["names"], "primary"), pa.array(["Berlin", "Hamburg"]))))
    da = da.filter(pc.and_(tutulan, pc.fill_null(da["is_land"], True)))
    # Landkreis'e bağlı olmayan şehirler (München, Köln): ilçe düzeyinde görünür, asıl adres adı odur
    buyuk_sehir = {"Berlin", "Hamburg"} | {(n or {}).get("primary") for n, c in zip(dv["names"].to_pylist(), dv["class"].to_pylist())
                                           if c in ("city", "town")}
    poli = shapely.from_wkb(da["geometry"].to_numpy(zero_copy_only=False))
    p_ad = [(x or {}).get("primary") or "" for x in da["names"].to_pylist()]
    p_tur = da["subtype"].to_pylist()
    p_alan = shapely.area(poli)
    agac = shapely.STRtree(poli)

    def baglam(x, y):
        """Her nokta için (mahalle, şehir/ilçe): ('Alsancak Mahallesi', 'Konak'), ('', 'Dillingen an der Donau')."""
        i, j = agac.query(shapely.points(x, y), predicate="within")
        bul = [[] for _ in range(len(x))]
        for u, v in zip(i.tolist(), j.tolist()):
            if p_ad[v]:
                bul[u].append((p_alan[v], p_ad[v], p_tur[v]))
        sonuc = []
        for l in bul:
            l.sort()
            ilce = [q for _, q, t in l if t == "county"]
            belde = [q for _, q, t in l if t in ("locality", "localadmin")]
            if turkiye:
                ana = (ilce or belde or [""])[0]
            else:  # Almanya: belediye; birlik ve Landkreis adı kimsenin adresinde yazmaz
                sehir = [q for _, q, t in l if t == "region"] + [q for q in ilce if q in buyuk_sehir and not BIRLIK.search(q)]
                # Aynı noktada "Mitte" ve "Hannover" varsa büyüğü şehirdir
                ana = (sehir or [q for q in belde if not BIRLIK.search(q)][::-1] or [q for q in ilce if not BIRLIK.search(q)]
                       or belde or ilce or [""])[0]
            alt = next((q for _, q, t in l if t not in ("county", "region") and q != ana and not BIRLIK.search(q)), "")
            sonuc.append((alt, ana))
        return sonuc

    # Yerleşimler
    g = shapely.from_wkb(dv["geometry"].to_numpy(zero_copy_only=False))
    ic = shapely.intersects(alan, g)
    belde_adlari = {(n or {}).get("primary") for n, t in zip(dv["names"].to_pylist(), dv["subtype"].to_pylist()) if t == "locality"}
    for t, q in zip(dv.filter(pa.array(ic)).drop(["geometry"]).to_pylist(), g[ic]):
        ad = (t["names"] or {}).get("primary")
        if not ad or t["subtype"] in ("country", "region", "dependency", "macroregion"):
            continue
        if t["subtype"] == "county" and (not turkiye or ad in belde_adlari):
            continue  # ilçe merkezi zaten ayrı kayıtta ve daha doğru yerde
        sinif = t["class"]
        tur = {"city": "sehir", "town": "ilce", "village": "koy", "hamlet": "koy"}.get(sinif)
        if tur is None:
            tur = "ilce" if t["subtype"] in ("county", "localadmin", "locality") else "mahalle"
        ust = [h["name"] for h in (t["hierarchies"] or [[]])[0] if h["division_id"] != t["id"] and h["subtype"] != "country"]
        ust = [u for u in reversed(ust) if u and u != ad and not re.search(r"\(VGem\)|\(VVG|^GVV|^VVG", u)][:2]
        onem = {"sehir": 250, "ilce": 200, "koy": 120, "mahalle": 110}[tur]
        if sinif == "hamlet":
            onem = 90
        diger = {v for k, v in ((t["names"] or {}).get("common") or []) if (k == "tr" or k == "en" and tur in ("sehir", "ilce")) and v != ad}
        nx, ny = q.x, q.y
        kayit.append((ny, nx, TUR[tur], onem, ad, ", ".join(ust)))
        for v in sorted(diger):
            kayit.append((ny, nx, TUR[tur], onem - 1, v, ", ".join([ad] + ust[:1])))

    # Sokaklar: ad + bulunduğu yer başına bir kayıt
    ad_no, ox, oy, boy, adlar = seg_bilgi
    bg = baglam(ox, oy)
    kume = collections.defaultdict(list)
    for i, n in enumerate(ad_no):
        a = adlar.liste[n].split("\t")[0]
        if a:
            kume[(a, bg[i])].append(i)
    for (a, b), l in kume.items():
        l = np.array(l)
        # Aynı adlı ama uzak parçalar (belediyesi büyük yerlerde) ayrı kayıt olsun
        grup = {}
        for i in l:
            grup.setdefault((round(oy[i] / 0.03), round(ox[i] / 0.045)), []).append(i)
        while grup:
            tohum = min(grup)
            yigin, uye = [tohum], []
            while yigin:
                h = yigin.pop()
                if h in grup:
                    uye += grup.pop(h)
                    yigin += [(h[0] + u, h[1] + v) for u in (-1, 0, 1) for v in (-1, 0, 1)]
            u = np.array(sorted(uye))
            w = boy[u]
            mx, my = np.average(ox[u], weights=w), np.average(oy[u], weights=w)
            m = u[np.argmin(np.hypot((ox[u] - mx) * 0.7, oy[u] - my))]
            kayit.append((oy[m], ox[m], TUR["sokak"], min(100, 60 + int(math.log2(1 + w.sum() / 100) * 5)), a, ", ".join(q for q in b if q)))

    # İşletme ve kurumlar
    pl = overture.oku(surum, "places", "place", kutu, ["geometry", "names", "basic_category", "taxonomy", "confidence", "addresses", "operating_status"])
    g = shapely.from_wkb(pl["geometry"].to_numpy(zero_copy_only=False))
    ic = shapely.intersects(alan, g)
    pl, g = pl.filter(pa.array(ic)), g[ic]
    durum, guven, tk = pl["operating_status"].to_pylist(), pl["confidence"].to_pylist(), pl["taxonomy"].to_pylist()
    kat = [yer_turu(b, (t or {}).get("primary")) for b, t in zip(pl["basic_category"].to_pylist(), tk)]
    ad, adr = pl["names"].to_pylist(), pl["addresses"].to_pylist()
    tut = [i for i in range(len(g)) if kat[i] is not None and (guven[i] or 0) >= (0.75 if kat[i] == TUR["hastane"] else 0.6)
           and durum[i] != "permanently_closed" and (ad[i] or {}).get("primary")]
    x, y = shapely.get_x(g[tut]), shapely.get_y(g[tut])
    bg = baglam(x, y)
    osm = harita_yerleri(harita_dosyasi, alan, baglam) + durak_yerleri(kutu, alan, surum, baglam)
    alanlar = [(q[0], q[1]) for q in osm if q[2] == TUR["havalimani"] and q[3] > 100]
    for n, i in enumerate(tut):
        # Ziyaretçi kaydıyla açılmış "München Hauptbahnhof" başka şehirde de çıkıyor: istasyonda sadece
        # OpenStreetMap'e, havalimanında gerçek bir havalimanının yakınındaki kayda güven.
        if kat[i] == TUR["istasyon"]:
            continue
        if kat[i] == TUR["havalimani"] and not any(math.hypot(y[n] - a, (x[n] - b) * 0.7) < 0.027 for a, b in alanlar):
            continue
        a = (adr[i] or [{}])[0]
        cadde = " ".join((a.get("freeform") or "").split())
        # Adreste zaten yazan yer adını tekrarlama
        parc = [q for q in [cadde if len(cadde) <= 70 else "", bg[n][1] or bg[n][0]] if q]
        if len(parc) == 2 and sade(parc[1]) in sade(parc[0]):
            parc.pop()
        t = ad_uygun(kat[i], ad[i]["primary"])
        onem = {TUR["havalimani"]: 90, TUR["hastane"]: 104, TUR["otobus"]: 80}.get(t, 50)
        kayit.append((y[n], x[n], t, onem + int(guven[i] * 10), " ".join(ad[i]["primary"].split()), ", ".join(parc)))
    kayit += osm
    # Sabit sıra: önemli olan önce; yineleneni at
    kayit = sorted({(round(a * 1e6), round(b * 1e6), c, d, e, f) for a, b, c, d, e, f in
                    ((float(q[0]), float(q[1]), *q[2:]) for q in kayit)}, key=lambda q: (-q[3], q[4], q[5], q))
    return kayit


def uret(kod, kutu, alan, surum, hedef, harita_dosyasi):
    t0 = time.time()
    seg = overture.oku(surum, "transportation", "segment", kutu,
                       ["id", "geometry", "subtype", "class", "subclass", "names", "routes", "connectors", "access_restrictions",
                        "prohibited_transitions", "road_surface", "road_flags", "speed_limits"])
    dugum, kenar, geom, yasak, adlar = ag_kur(seg, alan)
    del seg
    N = len(dugum)
    d = np.array(dugum, dtype=np.int64).reshape(-1, 2)
    k = np.array(kenar, dtype=np.int64)
    a, b, by = k[:, 0], k[:, 1], k[:, 6]
    by |= ADA_ARABA * adalar(N, a, b, (by & (ARABA_ILERI | ARABA_GERI)) != 0)
    by |= ADA_YAYA * adalar(N, a, b, (by & YAYA) != 0)

    # Yakın kayıtlar dosyada da yakın dursun: düğüm ve kenarları ızgara sırasına koy
    def izgara(la, lo):
        return (la // 20000) * 100000 + lo // 20000
    ds = np.lexsort((d[:, 1], d[:, 0], izgara(d[:, 0], d[:, 1])))
    yeni_d = np.empty(N, np.int64); yeni_d[ds] = np.arange(N)
    d, a, b = d[ds], yeni_d[a], yeni_d[b]
    es = np.lexsort((np.arange(len(a)), b, a))
    yeni_e = np.empty(len(a), np.int64); yeni_e[es] = np.arange(len(a))
    k, a, b, by = k[es], a[es], b[es], by[es]
    E = len(a)

    # Komşuluk: düğümden çıkan yönlü kenarlar (kenar*2 + yön)
    kaynak = np.concatenate([a, b])
    yonlu = np.concatenate([np.arange(E) * 2, np.arange(E) * 2 + 1])
    s = np.lexsort((yonlu, kaynak))
    ilk = np.zeros(N + 1, "<u4"); ilk[1:] = np.cumsum(np.bincount(kaynak, minlength=N))

    ys = np.array([(yeni_e[x >> 1] * 2 + (x & 1), yeni_e[y >> 1] * 2 + (y & 1)) for x, y in yasak], dtype="<u4").reshape(-1, 2)
    ys = ys[np.lexsort((ys[:, 1], ys[:, 0]))]

    # Kenar kayıtları ve konum ızgarası
    kt = np.zeros(E, dtype=[("a", "<u4"), ("b", "<u4"), ("boy", "<u4"), ("ad", "<u4"), ("geo", "<u4"),
                            ("bayrak", "<u2"), ("sinif", "u1"), ("hiz", "u1")])
    kt["a"], kt["b"], kt["boy"], kt["ad"], kt["geo"] = a, b, k[:, 2], k[:, 3], k[:, 7]
    kt["bayrak"], kt["sinif"], kt["hiz"] = by, k[:, 4], k[:, 5]
    # Hücreye, kenarın uç kutusu değil gerçek noktaları girer (uzun parçalar ara noktalarla)
    hc, he, ox, oy = hucreler(d, a, b, k[:, 7], geom)
    g0, b0 = int(d[:, 0].min()) // HUCRE - 2, int(d[:, 1].min()) // HUCRE - 2
    sat, sut = int(d[:, 0].max()) // HUCRE - g0 + 3, int(d[:, 1].max()) // HUCRE - b0 + 3
    hn = np.clip(hc[:, 0] - g0, 0, sat - 1) * sut + np.clip(hc[:, 1] - b0, 0, sut - 1)
    cift = np.unique(hn * (1 << 32) + he)
    hn, he = cift >> 32, cift & 0xFFFFFFFF
    hilk = np.zeros(sat * sut + 1, "<u4"); hilk[1:] = np.cumsum(np.bincount(hn, minlength=sat * sut))

    kayit = yerler_kur(kutu, alan, (k[:, 3], ox, oy, k[:, 2] / 10.0, adlar), surum, kod.isdigit(), harita_dosyasi)
    yad, yac = Metinler(), Metinler()
    ym = np.zeros(len(kayit), dtype=[("enlem", "<i4"), ("boylam", "<i4"), ("ad", "<u4"), ("aciklama", "<u4"),
                                     ("tur", "u1"), ("onem", "u1"), ("bos", "<u2")])
    for i, (la, lo, t, o, ad, ac) in enumerate(kayit):
        ym[i] = (la, lo, yad.no(ad), yac.no(ac), t, o, 0)
    sad, sac = Metinler2(map(sade, yad.liste)), Metinler2(map(sade, yac.liste))

    bolum = [
        d.astype("<i4").tobytes(), ilk.tobytes(), yonlu[s].astype("<u4").tobytes(), kt.tobytes(), bytes(geom),
        ys.tobytes(), *adlar.yaz(), hilk.tobytes(), he.astype("<u4").tobytes(),
        ym.tobytes(), *yad.yaz(), *yac.yaz(), *sad, *sac,
    ]
    sayilar = [N, E, len(ys), len(adlar.liste), g0, b0, sat, sut, len(kayit), len(yad.liste), len(yac.liste)]
    bas = b"AKYL" + struct.pack("<III", BICIM, len(bolum), len(sayilar)) + struct.pack(f"<{len(sayilar)}i", *sayilar)
    konum = len(bas) + 8 * len(bolum)
    tablo, govde = b"", b""
    parcalar = []
    for p in bolum:
        dolgu = -konum % 8
        parcalar += [b"\0" * dolgu, p]
        konum += dolgu
        tablo += struct.pack("<II", konum, len(p))
        konum += len(p)
    v = bas + tablo + b"".join(parcalar)
    c = zlib.compressobj(9, zlib.DEFLATED, -15)  # ham deflate: iOS NSData.decompressed(using: .zlib)
    z = c.compress(v) + c.flush()
    with open(hedef + ".z", "wb") as f:
        f.write(z)
    print(f"{kod}: {len(z) / 1e6:.1f} MB inen, {len(v) / 1e6:.1f} MB açık, {len(kayit)} yer, {time.time() - t0:.0f} sn; bölümler (MB): "
          + " ".join(f"{len(p) / 1e6:.1f}" for p in bolum), flush=True)
    return v, z


def Metinler2(liste):
    m = Metinler()
    m.liste = list(liste)
    return m.yaz()


def hucreler(d, a, b, geo, geom):
    """Her kenarın geçtiği hücreler ve kenarın orta noktası (derece)."""
    hc, he = [], []
    ox, oy = np.empty(len(a)), np.empty(len(a))
    dl, al, bl, gl = d.tolist(), a.tolist(), b.tolist(), geo.tolist()
    adim = HUCRE // 2
    for e in range(len(al)):
        y, x = dl[al[e]]
        n = [(y, x)]
        g = gl[e]
        if g:
            for u, v in geo_oku(geom, g):
                y += u; x += v
                n.append((y, x))
        n.append(tuple(dl[bl[e]]))
        m = len(n) // 2
        if len(n) % 2:
            oy[e], ox[e] = n[m][0] / 1e6, n[m][1] / 1e6
        else:
            oy[e], ox[e] = (n[m - 1][0] + n[m][0]) / 2e6, (n[m - 1][1] + n[m][1]) / 2e6
        gor = set()
        for (y1, x1), (y2, x2) in zip(n, n[1:]):
            t = max(1, math.ceil(max(abs(y2 - y1), abs(x2 - x1)) / adim))
            for i in range(t + 1):
                gor.add(((y1 + (y2 - y1) * i // t) // HUCRE, (x1 + (x2 - x1) * i // t) // HUCRE))
        for h in gor:
            hc.append(h); he.append(e)
    return np.array(hc, np.int64), np.array(he, np.int64), ox, oy


def bolgeler():
    kok = os.path.dirname(os.path.abspath(__file__))
    adlar = {i["kod"]: i["ad"] for d in ("harita_katalog.json", "harita_katalog_de.json")
             for i in json.load(open(os.path.join(kok, d)))["iller"]}
    r = {}
    for dosya, on in (("iller.geojson", "il"), ("almanya.geojson", "de")):
        for f in json.load(open(os.path.join(kok, dosya)))["features"]:
            o = f["properties"]
            kod = o.get("kod") or o["iso_3166_2"][3:]
            r[kod] = (on, adlar[kod], shape(f["geometry"]))
    return r


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("-kod", action="append", required=True)
    p.add_argument("-out", required=True)
    p.add_argument("-overture", default=open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "SURUM_OVERTURE")).read().strip())
    s = p.parse_args()
    os.makedirs(s.out, exist_ok=True)
    tum = bolgeler()
    for kod in s.kod:
        on, ad, sinir = tum[kod]
        alan = sinir.buffer(SINIR_PAYI)
        dosya = f"{on}_{kod}.yol"
        v, z = uret(kod, alan.bounds, alan, s.overture, os.path.join(s.out, dosya), harita_indir(f"{on}_{kod}.pmtiles", on))
        k = [round(x, 4) for x in sinir.bounds]
        with open(os.path.join(s.out, dosya + ".json"), "w") as f:
            json.dump({"kod": f"yol_{kod}", "ad": ad, "dosya": dosya, "bayt": len(z), "sha256": hashlib.sha256(z).hexdigest(),
                       "acikBayt": len(v), "acikSha256": hashlib.sha256(v).hexdigest(), "kutu": k}, f, ensure_ascii=False)
