"""Üretilen .kut dosyalarından uygulamanın okuduğu kataloğu yapar.

python kutuphane_katalog.py bilgi <kod>                           bir kitabın kutuphane.py'ye verilecek bilgisini yazar
python kutuphane_katalog.py uret <klasör> <sürüm>                 yayımlanan (gömülü olmayan) kitapların kataloğu
python kutuphane_katalog.py ekle <katalog> <klasör> <çıktı>       uygulamayla gelen kitapları yayındaki kataloğa ekler
"""
import hashlib, json, os, struct, sys
import kutuphane

LISTE = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "kutuphaneler.json")))


def kayit(k, klasor):
    yol = os.path.join(klasor, k["kod"] + ".kut")
    ozet = hashlib.sha256()
    with open(yol, "rb") as f:
        bas = f.read(16 + 16 * 13)
        assert bas[:4] == b"AKUT", yol
        bolum = [struct.unpack_from("<QQ", bas, 16 + 16 * i) for i in range(13)]
        f.seek(bolum[0][0])
        bilgi = json.loads(f.read(bolum[0][1]))
        if k["kod"] == "vikipedi-secme":  # kısayollar küçük kitapta da bulunmalı
            f.seek(bolum[4][0])
            konum = struct.unpack(f"<{bolum[4][1] // 4}I", f.read(bolum[4][1]))
            f.seek(bolum[5][0])
            g = f.read(bolum[5][1])
            anahtar = {g[a:b] for a, b in zip(konum, konum[1:])}
            yok = [m for t in LISTE["konular"] for m in t["maddeler"] if kutuphane.sade(m).encode() not in anahtar]
            if yok:
                raise SystemExit(f"kısayolu olmayan madde: {yok}")
        f.seek(0)
        while p := f.read(1 << 20):
            ozet.update(p)
    s = {a: k[a] for a in ("kod", "ad", "tanim", "ikon")}
    s |= {"dosya": k["kod"] + ".kut", "bayt": os.path.getsize(yol), "sha256": ozet.hexdigest(),
          "maddeSayisi": bilgi["maddeSayisi"], "tarih": bilgi["tarih"], "gomulu": k.get("gomulu", False)}
    if "kapsadigi" in k:
        s["kapsadigi"] = k["kapsadigi"]
    print(k["kod"], s["maddeSayisi"], "madde", round(s["bayt"] / 1e6, 1), "MB")
    return s


def yaz(yol, katalog):
    with open(yol, "w") as f:
        json.dump(katalog, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    is_, *a = sys.argv[1:]
    if is_ == "bilgi":
        k = next(k for k in LISTE["kitaplar"] if k["kod"] == a[0])
        print(json.dumps(k["bilgi"], ensure_ascii=False))
    elif is_ == "uret":
        yaz(os.path.join(a[0], "kutuphane_katalog.json"),
            {"surum": a[1], "kitaplar": [kayit(k, a[0]) for k in LISTE["kitaplar"] if not k.get("gomulu")], "konular": LISTE["konular"]})
    elif is_ == "ekle":
        d = json.load(open(a[0]))
        d["kitaplar"] = [k for k in d["kitaplar"] if not k["gomulu"]] + [kayit(k, a[1]) for k in LISTE["kitaplar"] if k.get("gomulu")]
        yaz(a[2], d)
