"""mevzuat.gov.tr'den inen kanun metinlerini (.doc ya da düz .txt) kütüphane biçimine çevirir.

python mevzuat.py <doc klasörü> <cikti klasörü>     -> metinler.json (kutuphane.py metin ile .kut olur)

Belgeler https://www.mevzuat.gov.tr/MevzuatMetin/<tür>.<tertip>.<no>.doc adresinden iner; dosya adı aynı kalır.
Site yanıt vermezse aynı metin düz yazı (.txt) olarak da konabilir; YARIM metin konmaz.
Resmen yayımlanan kanunların çoğaltılması ve yayılması serbesttir (FSEK m. 31). LibreOffice gerekir.
"""
import json, os, re, subprocess, sys, tempfile
from kutuphane import sade

# dosya, kısa ad (sıra ekrandaki sıradır)
KANUNLAR = [
    ("1.3.7269", "Afet Yardımları Kanunu"),
    ("1.5.6305", "Afet Sigortaları Kanunu (DASK)"),
    ("1.5.6306", "Kentsel Dönüşüm Kanunu"),
    ("1.5.5902", "Afet ve Acil Durum Yönetimi Kanunu"),
    ("1.3.7126", "Sivil Savunma Kanunu"),
    ("1.5.7126", "Sivil Savunma Kanunu"),
    ("1.4.634", "Kat Mülkiyeti Kanunu"),
    ("1.5.634", "Kat Mülkiyeti Kanunu"),
    ("1.5.6502", "Tüketicinin Korunması Hakkında Kanun"),
    ("1.5.6331", "İş Sağlığı ve Güvenliği Kanunu"),
    ("1.5.4857", "İş Kanunu"),
    ("1.5.6284", "Ailenin Korunması ve Kadına Karşı Şiddetin Önlenmesi Kanunu"),
    ("1.5.2709", "Türkiye Cumhuriyeti Anayasası"),
    ("1.5.2941", "Seferberlik ve Savaş Hali Kanunu"),
    ("1.5.2935", "Olağanüstü Hal Kanunu"),
]
MADDE = re.compile(r"^((?:(?:Ek|Geçici|Mükerrer)\s+)*Madde\s+\d+(?:\s*/\s*[A-ZÇĞİÖŞÜ])?)\s*[-–—]+\s*(.*)$", re.I)
SON = re.compile(r"SAYILI (KANUN|YASA).*(EK VE DEĞİŞİKLİK|YÜRÜRLÜĞE GİRİŞ)|EK VE DEĞİŞİKLİK GETİREN|İŞLENEMEYEN HÜKÜMLER|YÜRÜRLÜKTEN KALDIR.*LİSTE|^\W*\d*\W*KANUNUN YÜRÜRLÜĞE", re.I)
UST = re.compile(r"^[A-ZÇĞİÖŞÜ0-9 ,.()/–-]{6,}$")


def duzmetin(doc, gecici):
    if doc.endswith(".txt"):
        return open(doc, encoding="utf-8-sig").read()
    subprocess.run(["soffice", "--headless", "--convert-to", "txt:Text (encoded):UTF8", "--outdir", gecici, doc], check=True, capture_output=True, timeout=180)
    return open(os.path.join(gecici, os.path.basename(doc)[:-4] + ".txt"), encoding="utf-8-sig").read()


def ayir(metin):
    """(resmî bilgi satırları, [(madde adı, satırlar)])"""
    kunye, maddeler, bekleyen = [], [], []
    for ham in metin.split("\n"):
        s = re.sub(r"\s+", " ", ham).strip()
        if not s:
            continue
        if maddeler and SON.search(s):
            break
        m = MADDE.match(s)
        if m:
            ad = " ".join(k[:1].upper() + k[1:].lower() for k in m[1].replace("İ", "i").replace("I", "ı").split())
            # Maddeden hemen önceki kısa satır onun kenar başlığıdır
            konu = ""
            if bekleyen and not UST.match(bekleyen[-1]) and len(bekleyen[-1]) < 110 and not re.search(r"[.;,]$", bekleyen[-1]):
                konu = bekleyen.pop().strip()
                konu = re.sub(r"(\s*\[\d+\])+$", "", konu).rstrip(":0123456789 ").strip()
            for b in bekleyen:
                (maddeler[-1][1] if maddeler else kunye).append(b)
            maddeler.append((ad + (": " + konu if konu else ""), []))
            bekleyen = [m[2]] if m[2] else []
            maddeler[-1][1].extend(bekleyen)
            bekleyen = []
            continue
        if not maddeler:
            bekleyen.append(s)
            continue
        # Cümle gibi bitmeyen kısa satır, sonraki maddenin başlığı olabilir
        bekleyen = bekleyen + [s] if bekleyen or len(s) < 110 and not re.search(r"[.;,)]\d*$", s) and not re.match(r"^(\W|\w{1,2}[).])", s) else bekleyen
        if not (bekleyen and bekleyen[-1] == s):
            maddeler[-1][1].append(s)
        elif len(bekleyen) > 3 or re.search(r"[.;]\d*$", s):
            maddeler[-1][1].extend(bekleyen)
            bekleyen = []
    if maddeler:
        maddeler[-1][1].extend(bekleyen)
    return kunye, maddeler


def satir(s):
    return "2" + s if UST.match(s) and len(s) < 90 and s.upper() == s and re.search(r"[A-Z]{4}", s) else "p" + s


def kanun(yol, kisa, gecici):
    no = os.path.basename(yol)[:-4]
    kunye, maddeler = ayir(duzmetin(yol, gecici))
    adet = [int(m) for a, _ in maddeler for m in re.findall(r"^Madde (\d+)", a)]
    eksik = sorted(set(range(1, max(adet) + 1)) - set(adet))
    print(f"{no} {kisa}: {len(maddeler)} madde, son {max(adet)}, eksik {eksik}")
    ilk = [{"baslik": f"{kisa}: künye", "metin": "\n".join("p" + k for k in kunye)}] if kunye else []
    p = no.split(".")
    return {"ad": kisa, "alt": f"{p[2]} sayılı kanun", "adres": f"https://www.mevzuat.gov.tr/mevzuat?MevzuatNo={p[2]}&MevzuatTur={p[0]}&MevzuatTertip={p[1]}",
            "maddeler": ilk + [{"baslik": a, "metin": "\n".join(satir(s) for s in m) or "p(Metin yok)"} for a, m in maddeler]}


if __name__ == "__main__":
    kaynak, cikti = sys.argv[1:]
    os.makedirs(cikti, exist_ok=True)
    with tempfile.TemporaryDirectory() as g:
        k = [kanun(y, ad, g) for d, ad in KANUNLAR
             for y in [os.path.join(kaynak, d + u) for u in (".doc", ".txt")] if os.path.exists(y)]
    json.dump(k, open(os.path.join(cikti, "metinler.json"), "w"), ensure_ascii=False, indent=0)
