"""Vikikaynak'tan telifi bitmiş Türk edebiyatı seçkisi çıkarır.

python klasikler.py <wikisource_tr_all_nopic.zim> <klasör>     -> <klasör>/metinler.json (kutuphane.py metin ile .kut olur)

Seçim kuralı: yazarı en az 70 yıl önce ölmüş (FSEK m. 27) ve kendi dönemi içinde (1930'dan önce) yayımlanmış ya da anonim halk
geleneğinden gelen eserler. Çağdaş çeviri ve sadeleştirmeler (Orhun, Dede Korkut çevirileri, Nasreddin Hoca derlemesi) alınmaz.
"""
import json, os, re, sys
from urllib.parse import quote
import kutuphane as k

# ad, alt yazı, Vikikaynak'taki kişi sayfası
KISILER = [
    ("Ömer Seyfettin", "Hikâyeler (1884–1920)", "Kişi:Ömer_Seyfettin"),
    ("Mehmet Âkif Ersoy", "Şiirler (1873–1936)", "Kişi:Mehmet_Âkif_Ersoy"),
    ("Yunus Emre", "Şiirler (13. yüzyıl)", "Kişi:Yunus_Emre"),
    ("Karacaoğlan", "Türküler ve şiirler (17. yüzyıl)", "Kişi:Karacaoğlan"),
    ("Pir Sultan Abdal", "Deyişler (16. yüzyıl)", "Kişi:Pir_Sultan_Abdal"),
    ("Dadaloğlu", "Şiirler (19. yüzyıl)", "Kişi:Dadaloğlu"),
    ("Ahmet Haşim", "Şiirler (1884–1933)", "Kişi:Ahmet_Haşim"),
    ("Tevfik Fikret", "Şiirler (1867–1915)", "Kişi:Tevfik_Fikret"),
    ("Namık Kemal", "Şiirler (1840–1888)", "Kişi:Namık_Kemal"),
    ("Ziya Gökalp", "Şiirler (1876–1924)", "Kişi:Ziya_Gökalp"),
    ("Fuzûlî", "Gazeller (16. yüzyıl)", "Kişi:Fuzûlî"),
    ("Bâkî", "Gazeller (16. yüzyıl)", "Kişi:Bâkî"),
    ("Nedim", "Gazeller (18. yüzyıl)", "Kişi:Nedim"),
]
CIKAR = re.compile(r"^(Kişi|Kategori|Vikikaynak|Yardım|Dizin|Sayfa|Şablon|Portal|Kullanıcı|Dosya|Mesnevi|Leylâ|Rübâb-ı_Şikeste$)")
SON = re.compile(r"^.(\W*)(Telif durumu|Kaynak ?:|Bu madde(de)? yer alan eser|Bu eser|Kategori|Bu sayfa Vikikaynak|İlk kez Osmanlı|Yazarın? ölüm)", re.I)
ATLA = re.compile(r"Yönetmelik$|^Nurullah Ata|Efsanesi$|^Tevfik Fikrete$|mezar taşındaki")  # yazarın kendi eseri olmayanlar
ADRES = "https://tr.wikisource.org/wiki/"


def temizle(m, baslik, siir=False):
    s = []
    for satir in re.sub(r"\x01[^\x02]*\x02|\x03", "", m).split("\n"):
        if SON.match(satir):
            break
        d = k.duz(satir[1:]).strip()
        if not d or set(d) <= set("¤•*·-–— ←→<>|“”\"=") or d.startswith(("←", "→", "< ", "<")) or "|" in d and len(d) < 60:
            continue
        if not s and k.sade(d) == k.sade(baslik):
            continue
        s.append("m" + satir[1:] if siir and satir[0] == "p" and len(d) < 70 else satir)
    return "\n".join(s)


def baglar(yol):
    m = k._cevir([yol])[0][2]
    return list(dict.fromkeys(re.findall(r"\x01([^\x02]*)\x02", m)))


def coz(yol):
    if not k._zim.has_entry_by_path(yol):
        return None
    e = k._zim.get_entry_by_path(yol)
    return (e.get_redirect_entry() if e.is_redirect else e).path


def madde(yol, baslik=None, siir=False):
    _, ad, m, _ = k._cevir([yol])[0]
    ad = baslik or re.sub(r" \([^)]*(hikâye|şiir|Ersoy|Haşim|Kemal|Fikret|Gökalp|Seyfettin|Karacaoğlan|Emre)[^)]*\)$", "", ad)
    m = temizle(m, ad, siir)
    return {"baslik": ad, "metin": m} if len(k.duz(m)) >= 60 else None


def kitap(ad, alt, yol, maddeler):
    maddeler = [m for m in maddeler if m]
    print(f"{ad}: {len(maddeler)} metin, {sum(len(m['metin']) for m in maddeler) // 1000} bin harf")
    return {"ad": ad, "alt": alt, "adres": ADRES + quote(yol), "maddeler": maddeler}


def nutuk():
    """Bölüm sayfaları sırayla; her bölümün parçaları içindekiler sırasındadır."""
    sonuc, gorulen = [], set()
    for b in range(1, 21):
        yol = f"Nutuk/{b}._bölüm"
        if not coz(yol):
            continue
        for y in baglar(yol):
            y = coz(y)
            if y and y.startswith(yol + "/") and y not in gorulen:
                gorulen.add(y)
                m = madde(y, y.split("/")[-1].replace("_", " "))
                if m:
                    m["metin"] = re.sub(r"\A(p[^\n]{0,20}\n)?p?[^\n]{0,12}Nutuk[^\n]{0,30}\n", "", m["metin"])
                    sonuc.append(m)
    return kitap("Nutuk", "Gazi Mustafa Kemal (1927), özgün dili", "Nutuk", sonuc)


if __name__ == "__main__":
    zim, klasor = sys.argv[1:]
    k._ac(zim)
    kitaplar, alinan = [nutuk()], set()
    for ad, alt, kisi in KISILER:
        yollar = []
        for y in baglar(kisi):
            y = coz(y)
            if y and y not in alinan and not CIKAR.match(y):
                alinan.add(y)
                yollar.append(y)
        if ad == "Tevfik Fikret":
            yollar += [y for y in map(coz, baglar("Rübâb-ı_Şikeste")) if y and y.startswith("Rübâb-ı_Şikeste/")]
        kitaplar.append(kitap(ad, alt, kisi, [madde(y, y.split("/")[-1].replace("_", " ") if "/" in y else None, ad != "Ömer Seyfettin")
                                             for y in yollar if not ATLA.search(y.replace("_", " ")) and y.split("/")[-1].replace("_", " ") != ad]))
    os.makedirs(klasor, exist_ok=True)
    json.dump(kitaplar, open(os.path.join(klasor, "metinler.json"), "w"), ensure_ascii=False, indent=0)
