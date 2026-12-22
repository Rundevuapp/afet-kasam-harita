"""Çevrimdışı kütüphane dosyası (.kut) üretir.

python kutuphane.py zim <dosya.zim> <bilgi.json> <cikti.kut>
python kutuphane.py metin <klasör> <bilgi.json> <cikti.kut>      (klasör: metinler.json, bkz. mevzuat.py / klasikler.py)

Dosya biçimi (küçük uçlu, bölümler 8 bayta hizalı):
  "AKUT", sürüm (1), kodek (0: açık, 1: xz), bölüm sayısı (13); sonra her bölüm için u64 konum, u64 boy
   0 bilgi          JSON: ad, kaynak, lisans, tarih, adres, gruplar [{ad, alt, ilk, sayi}]
   1 madde          16 bayt: blok u32, blok içi konum u32, boy u32, önem u16, grup u16
   2,3 başlık       u32[n+1] konum + UTF-8
   4,5,6 anahtar    sıralı sade başlıklar ve yönlendirmeler: u32[k+1] konum + UTF-8; u32[k] madde
   7,8 blok         u64[b+1] konum + sıkıştırılmış metin blokları
   9,10 kelime      sıralı sözlük: u32[w+1] konum + UTF-8
   11,12 geçiş      u64[w+1] konum + varint listesi: (madde farkı << 1) | başlıkta mı

Madde metni satır satırdır; ilk harf türü verir:
  2 3 4 başlık | p paragraf | 0..5 liste (derinlik) | n numaralı liste | r tablo satırı | k bilgi kutusu satırı
  q alıntı | m şiir veya biçimli metin | f formül
r ve k satırlarında hücreler U+001F ile ayrılır. Satır içi: \\x01<madde no, 36 tabanı>\\x02metin\\x03 bağlantı,
\\x04..\\x05 kalın, \\x06..\\x07 yatık.
"""
import json, lzma, math, os, re, struct, sys, tempfile, unicodedata
from array import array
from collections import Counter
from multiprocessing import Pool

BLOK = 512 * 1024
KOK = 6           # kelimeler aramada ilk 6 harfiyle tutulur (Türkçe ekler için)
GIRIS_KELIME = 80  # büyük ansiklopedilerde sadece başlık ve giriş aranır


class _Sade(dict):
    def __missing__(self, k):
        c = unicodedata.category(chr(k))
        self[k] = None if c[0] == "M" else (k if c[0] in "LN" else 32)
        return self[k]


_sade = _Sade()


def sade(s):
    """Uygulamadaki KutuphaneArama.sade ile aynı olmalı."""
    s = s.replace("İ", "i").replace("I", "i").lower().replace("ı", "i").replace("ß", "ss")
    return " ".join(unicodedata.normalize("NFD", s).translate(_sade).split())


def kokler(s):
    return [k[:KOK] for k in sade(s).split() if len(k) > 1]


ARSIV = re.compile(r"\s*\d{1,2}\s*[^\W\d]+\s*\d{4}\s*tarihinde\s*(\x01[^\x02]*\x02)?Wayback Machine\x03? sitesinde arşivlendi\.?")
DENETIM = re.compile(r"[\x00-\x08\x0b-\x1f]")
BICIM = re.compile(r"\x01[^\x02]*\x02|[\x03-\x07]")


def duz(s):
    return BICIM.sub("", s).replace("\x1f", " ")


def varint(n, b):
    while n > 127:
        b.append(n & 127 | 128)
        n >>= 7
    b.append(n)


def _sikistir(b):
    return lzma.compress(b, format=lzma.FORMAT_XZ, check=lzma.CHECK_CRC32, preset=6)


def tablo(parcalar):
    k = array("I", [0])
    t = 0
    for p in parcalar:
        t += len(p)
        k.append(t)
    return k.tobytes(), b"".join(parcalar)


def yaz(cikti, bilgi, basliklar, metinler, onem, grup, yonlendirme, kodek, tam_metin):
    """metinler: sırayla okunan yineleyici (str). yonlendirme: [(başlık, madde no)]"""
    n = len(basliklar)
    madde = bytearray()
    kelimeler = {}
    sonra = array("I")  # kelime başına son madde
    listeler = []

    def isle(no, bas, govde):
        b = set(kokler(bas))
        for k in b | set(govde):
            i = kelimeler.get(k)
            if i is None:
                i = kelimeler[k] = len(listeler)
                listeler.append(bytearray())
                sonra.append(0)
            varint((no - sonra[i]) << 1 | (k in b), listeler[i])
            sonra[i] = no

    ek_baslik = {}
    for b, i in yonlendirme:
        ek_baslik.setdefault(i, []).append(b)

    def bloklar():
        tampon, blok = bytearray(), 0
        for no, m in enumerate(metinler):
            v = m.encode()
            if tampon and len(tampon) + len(v) > BLOK:
                yield bytes(tampon)
                tampon, blok = bytearray(), blok + 1
            madde.extend(struct.pack("<IIIHH", blok, len(tampon), len(v), onem[no], grup[no]))
            tampon += v
            if tam_metin:
                govde = kokler(duz(m))
            else:
                giris = []
                for s in m.split("\n"):
                    if s[:1] == "2":
                        break
                    if s[:1] == "p":
                        giris += kokler(duz(s[1:]))
                    if len(giris) > GIRIS_KELIME:
                        break
                govde = giris[:GIRIS_KELIME]
            isle(no, basliklar[no] + " " + " ".join(ek_baslik.get(no, [])), govde)
        yield bytes(tampon)

    with tempfile.TemporaryFile() as gecici, Pool() as havuz:
        konum = array("Q", [0])
        kaynak = bloklar()
        sonuc = havuz.imap(_sikistir, kaynak, 2) if kodek else kaynak
        for s in sonuc:
            gecici.write(s)
            konum.append(konum[-1] + len(s))
        assert len(madde) == 16 * n, (len(madde) // 16, n)

        anahtar = {}
        for no, b in enumerate(basliklar):
            anahtar.setdefault(sade(b), set()).add(no)
        for b, no in yonlendirme:
            anahtar.setdefault(sade(b), set()).add(no)
        sirali = sorted((k.encode(), no) for k, s in anahtar.items() if k for no in s)
        ak, ag = tablo([k for k, _ in sirali])

        # Bir kez geçen ve başlıkta olmayan sözler büyük dosyada yer kaplamasın
        def kalsin(i):
            l = listeler[i]
            return tam_metin or len(l) > 4 or l[0] & 1

        soz = sorted((k.encode(), i) for k, i in kelimeler.items() if kalsin(i))
        kk, kg = tablo([k for k, _ in soz])
        gk = array("Q", [0])
        for _, i in soz:
            gk.append(gk[-1] + len(listeler[i]))

        bk, bg = tablo([b.encode() for b in basliklar])
        bilgi = dict(bilgi, maddeSayisi=n)
        bolumler = [json.dumps(bilgi, ensure_ascii=False).encode(), bytes(madde), bk, bg, ak, ag,
                    array("I", [no for _, no in sirali]).tobytes(), konum.tobytes(), None, kk, kg,
                    gk.tobytes(), b"".join(listeler[i] for _, i in soz)]
        boylar = [konum[-1] if b is None else len(b) for b in bolumler]
        with open(cikti, "wb") as f:
            yer = 16 + 16 * len(bolumler)
            f.write(struct.pack("<4sIII", b"AKUT", 1, kodek, len(bolumler)))
            for b in boylar:
                f.write(struct.pack("<QQ", yer, b))
                yer += -(-b // 8) * 8
            for b, boy in zip(bolumler, boylar):
                if b is None:
                    gecici.seek(0)
                    while p := gecici.read(1 << 20):
                        f.write(p)
                else:
                    f.write(b)
                f.write(b"\0" * (-boy % 8))
    print(f"{cikti}: {n} madde, {len(sirali)} anahtar, {len(soz)} söz, {len(konum) - 1} blok, "
          f"metin {konum[-1] / 1e6:.1f} MB, geçiş {gk[-1] / 1e6:.1f} MB, toplam {os.path.getsize(cikti) / 1e6:.1f} MB", flush=True)


# ---------------------------------------------------------------- HTML -> madde metni

ALT = dict(zip("0123456789+-−=()aeoxhklmnpst", "₀₁₂₃₄₅₆₇₈₉₊₋₋₌₍₎ₐₑₒₓₕₖₗₘₙₚₛₜ"))
UST = dict(zip("0123456789+-−=()ni", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁼⁽⁾ⁿⁱ"))
ATLA_ETIKET = {"script", "style", "img", "figure", "audio", "video", "noscript", "button", "form", "input", "link", "meta", "svg", "map"}
ATLA_SINIF = {"mw-editsection", "navbox", "vertical-navbox", "metadata", "ambox", "tmbox", "ombox", "reference", "references", "reflist",
              "mw-references-wrap", "refbegin", "noprint", "toc", "gallery", "sistersitebox", "stub", "catlinks", "mw-cite-backlink",
              "navbar", "hatnote", "thumb", "portal", "authority-control", "mw-indicators", "printfooter", "error", "geo-nondefault",
              "ws-noexport", "pagenum", "mw-kartographer-maplink", "sidebar", "side-box", "zim-footer"}
ATLA_BOLUM = {"kaynakça", "kaynaklar", "dış bağlantılar", "notlar", "dipnotlar", "ayrıca bakınız", "galeri", "bibliyografya", "konuyla ilgili yayınlar"}
BLOKLAR = {"p", "div", "section", "article", "ul", "ol", "dl", "table", "blockquote", "pre", "h1", "h2", "h3", "h4", "h5", "h6", "center",
           "details", "summary", "main", "header", "footer", "body", "hr", "aside", "tbody", "figure"}
YUNAN = {"alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "varepsilon": "ε", "zeta": "ζ", "eta": "η", "theta": "θ",
         "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ", "pi": "π", "rho": "ρ", "sigma": "σ", "tau": "τ", "phi": "φ", "varphi": "φ",
         "chi": "χ", "psi": "ψ", "omega": "ω", "Gamma": "Γ", "Delta": "Δ", "Theta": "Θ", "Lambda": "Λ", "Pi": "Π", "Sigma": "Σ",
         "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω", "times": "×", "cdot": "·", "pm": "±", "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥",
         "neq": "≠", "ne": "≠", "approx": "≈", "infty": "∞", "sum": "∑", "int": "∫", "prod": "∏", "partial": "∂", "nabla": "∇",
         "rightarrow": "→", "to": "→", "leftarrow": "←", "Rightarrow": "⇒", "in": "∈", "notin": "∉", "subset": "⊂", "cup": "∪",
         "cap": "∩", "forall": "∀", "exists": "∃", "sqrt": "√", "ldots": "…", "cdots": "…", "dots": "…", "circ": "°", "equiv": "≡",
         "hbar": "ħ", "ell": "ℓ", "quad": " ", "qquad": " ", "div": "÷", "propto": "∝", "sim": "∼", "langle": "⟨", "rangle": "⟩"}


def formul(t):
    t = re.sub(r"\\(displaystyle|textstyle|left|right|mathrm|mathbf|mathit|mathbb|mathcal|operatorname|text|textrm|rm|bf|big|Big|bigg|,|;|!|:)(?![a-zA-Z])", "", t)
    for _ in range(4):
        t = re.sub(r"\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}", r"(\1)/(\2)", t)
        t = re.sub(r"\\sqrt\s*\{([^{}]*)\}", r"√(\1)", t)
        t = re.sub(r"\\(vec|hat|bar|overline|tilde|dot)\s*\{([^{}]*)\}", r"\2", t)
        t = re.sub(r"([_^])\s*\{([^{}]*)\}", lambda m: _ustalt(m[2].strip(), m[1] == "^"), t)
        t = re.sub(r"(?<!\\)\{([^{}]*)\}", r"\1", t)
    t = re.sub(r"([_^])([0-9a-zA-Z])", lambda m: _ustalt(m[2], m[1] == "^"), t)
    t = re.sub(r"\\([a-zA-Z]+)", lambda m: YUNAN.get(m[1], m[1] + " "), t)
    t = t.replace("\\\\", " ; ").replace("\\", "").replace("&", " ")
    return re.sub(r"\s+", " ", t).strip()


def _ustalt(s, ust):
    h = UST if ust else ALT
    if s and all(c in h for c in s):
        return "".join(h[c] for c in s)
    return ("^" if ust else "_") + (s if len(s) == 1 else f"({s})")


class Cevirici:
    """lxml ağacını madde metnine çevirir. coz(href) bağlantı hedefini (yol) veya None döndürür."""

    def __init__(self, coz):
        self.coz, self.satir, self.tampon = coz, [], []
        self.atla = 0  # atlanan bölümün başlık düzeyi
        self.baglar = []

    def ekle(self, tur, metin):
        metin = re.sub(r"[\ufeff\u200b]+", "", metin)
        metin = re.sub(r"[ \t\n\u00a0]+", " ", metin).strip()
        metin = ARSIV.sub("", metin)
        metin = re.sub(r"( /)+$", "", metin)
        # biçim işaretlerinden başka bir şey yoksa
        if not duz(metin).strip():
            return
        if tur in "234":
            d = int(tur)
            if self.atla and d <= self.atla:
                self.atla = 0
            if not self.atla and duz(metin).strip().lower().replace("i̇", "i") in ATLA_BOLUM:
                self.atla = d
            if self.atla:
                return
            metin = duz(metin)
            while self.satir and self.satir[-1][0] in "234" and self.satir[-1][0] >= tur:
                self.satir.pop()
        if self.atla:
            return
        self.satir.append(tur + metin)

    def bosalt(self, tur="p"):
        if self.tampon:
            m, self.tampon = "".join(self.tampon), []
            self.ekle(tur, m)

    @staticmethod
    def gizli(e):
        if not isinstance(e.tag, str) or e.tag in ATLA_ETIKET:
            return True
        s = e.get("class")
        if s and not ATLA_SINIF.isdisjoint(s.split()):
            return True
        st = e.get("style")
        return bool(st and "display:none" in st.replace(" ", "")) or e.get("role") == "navigation"

    def icmetin(self, e):
        """Satır içi içerik; blok etiketler boşlukla ayrılır."""
        p = [DENETIM.sub("", e.text or "")]
        for c in e:
            p.append(self.ic(c))
            p.append(DENETIM.sub("", c.tail or ""))
        return "".join(p)

    def ic(self, c):
        if c.tag == "math" or (isinstance(c.tag, str) and "mwe-math" in (c.get("class") or "")):
            m = c if c.tag == "math" else next(c.iter("{*}math", "math"), None)
            alt = (m.get("alttext") if m is not None else None) or next((i.get("alt") for i in c.iter("img") if i.get("alt")), "")
            return " " + formul(alt) + " "
        if self.gizli(c):
            return ""
        t = c.tag
        if t == "br":
            return " "
        m = self.icmetin(c)
        if not m.strip():
            return m
        if t == "a":
            y = self.coz(c.get("href") or "")
            if y is not None and "\x01" not in m:
                self.baglar.append(y)
                return f"\x01{y}\x02{m}\x03"
            return m
        if t in ("b", "strong"):
            return f"\x04{m}\x05" if "\x04" not in m else m
        if t in ("i", "em"):
            return f"\x06{m}\x07" if "\x06" not in m else m
        if t in ("sub", "sup"):
            return _ustalt(m.strip(), t == "sup") if "\x01" not in m else m
        if t in BLOKLAR or t in ("li", "dd", "dt", "tr", "td", "th"):
            return " " + m + " "
        return m

    def blok(self, e, derinlik=0):
        if self.gizli(e):
            return
        t = e.tag
        if t in ("h1",):
            return
        if t in ("h2", "h3", "h4", "h5", "h6"):
            self.bosalt()
            self.ekle(str(min(int(t[1]), 4)), self.icmetin(e))
        elif t in ("ul", "ol"):
            self.bosalt()
            self.liste(e, derinlik)
        elif t == "dl":
            self.bosalt()
            for c in e:
                if self.gizli(c):
                    continue
                if c.tag == "dt":
                    self.ekle("p", "\x04" + self.icmetin(c).replace("\x04", "").replace("\x05", "") + "\x05")
                else:
                    self.cocuklar(c, derinlik)
        elif t == "table":
            self.bosalt()
            self.tablo(e, derinlik)
        elif t == "pre" or "poem" in (e.get("class") or ""):
            self.bosalt()
            for br in e.iter("br"):
                br.tail = "\n" + (br.tail or "")
            for p in e.iter("p"):
                p.tail = "\n" + (p.tail or "")
            for s in self.icmetin(e).replace("\n\n", "\n").split("\n"):
                self.ekle("m", s)
        elif t == "blockquote":
            self.bosalt()
            b = len(self.satir)
            self.cocuklar(e, derinlik)
            self.satir[b:] = ["q" + s[1:] if s[0] == "p" else s for s in self.satir[b:]]
        else:
            self.cocuklar(e, derinlik)

    def cocuklar(self, e, derinlik=0):
        self.bosalt()
        self.tampon.append(DENETIM.sub("", e.text or ""))
        for c in e:
            if isinstance(c.tag, str) and c.tag in BLOKLAR:
                self.bosalt()
                self.blok(c, derinlik)
            else:
                self.tampon.append(self.ic(c))
            self.tampon.append(DENETIM.sub("", c.tail or ""))
        self.bosalt()

    def liste(self, e, derinlik):
        no = 0
        for c in e:
            if c.tag in ("ul", "ol"):
                self.liste(c, derinlik + 1)
                continue
            if c.tag != "li" or self.gizli(c):
                continue
            no += 1
            p, alt = [DENETIM.sub("", c.text or "")], []
            for x in c:
                if x.tag in ("ul", "ol", "dl", "table") and not self.gizli(x):
                    alt.append(x)
                else:
                    p.append(self.ic(x))
                p.append(DENETIM.sub("", x.tail or ""))
            m = "".join(p)
            if e.tag == "ol" and derinlik == 0:
                if duz(m).strip():
                    self.ekle("n", f"{no}. {m}")
            else:
                self.ekle(str(min(derinlik, 1)), m)
            for x in alt:
                if x.tag in ("ul", "ol"):
                    self.liste(x, derinlik + 1)
                else:
                    self.blok(x, derinlik + 1)

    def tablo(self, e, derinlik):
        sinif = (e.get("class") or "").split()
        satirlar = [r for r in e.iter("tr") if next(r.iterancestors("table")) is e]
        if any(s.startswith("infobox") for s in sinif) or "sinottico" in sinif or "vcard" in sinif:
            konu = ""
            for r in satirlar:
                h = [c for c in r if c.tag in ("th", "td")]
                m = [re.sub(r"\s+", " ", self.icmetin(c)).strip() for c in h if not self.gizli(c)]
                m = [x for x in m if duz(x).strip()]
                if len(m) == 1 and h[0].tag == "th":
                    konu = duz(m[0]).strip()
                if len(m) == 2:
                    ad = duz(m[0]).strip()
                    if ad.startswith("•"):  # "Nüfus" başlığının altındaki "• Toplam"
                        ad = f"{konu}: {ad[1:].strip()}" if konu else ad[1:].strip()
                    else:
                        konu = ad if h[0].tag == "th" else ""
                    self.ekle("k", ad + "\x1f" + m[1])
            return
        izgara, basliklar, tasan = [], None, {}
        for r in satirlar:
            hucre, tur, i = [], [], 0
            sira = [c for c in r if c.tag in ("th", "td")]
            while sira or i in tasan:
                if i in tasan:
                    kalan, m = tasan[i]
                    hucre.append(m)
                    tur.append("td")
                    if kalan <= 1:
                        del tasan[i]
                    else:
                        tasan[i] = (kalan - 1, m)
                    i += 1
                    continue
                c = sira.pop(0)
                m = "" if self.gizli(c) else re.sub(r"\s+", " ", self.icmetin(c)).strip()
                gen = min(int(re.sub(r"\D", "", c.get("colspan") or "") or 1), 30)
                uz = min(int(re.sub(r"\D", "", c.get("rowspan") or "") or 1), 500)
                for g in range(gen):
                    hucre.append(m if g == 0 else "")
                    tur.append(c.tag)
                    if uz > 1:
                        tasan[i] = (uz - 1, m if g == 0 else "")
                    i += 1
                if i > 60:
                    break
            if not hucre:
                continue
            if basliklar is None and len(hucre) > 1 and all(t == "th" for t in tur):
                basliklar = [duz(h).strip() for h in hucre]
                continue
            izgara.append(hucre)
        if basliklar is None and "wikitable" not in sinif:
            # yerleşim tablosu: hücreler düz metindir
            for r in satirlar:
                for c in r:
                    if c.tag in ("td", "th"):
                        self.cocuklar(c, derinlik)
            return
        for h in izgara:
            dolu = [(basliklar[i] if basliklar and i < len(basliklar) else "", x) for i, x in enumerate(h) if duz(x).strip()]
            if not dolu:
                continue
            self.ekle("r", "\x1f".join([dolu[0][1]] + [f"\x04{b}:\x05 {x}" if b else x for b, x in dolu[1:]]))

    def metin(self, govde):
        self.cocuklar(govde)
        while self.satir and self.satir[-1][0] in "234":
            self.satir.pop()
        return "\n".join(self.satir)


# ---------------------------------------------------------------- ZIM

_zim = None


def _ac(yol):
    global _zim
    from libzim.reader import Archive
    _zim = Archive(yol)


def _cevir(yollar):
    """Bir grup maddeyi çevirir. Bağlantılar bu aşamada yol olarak kalır."""
    from urllib.parse import unquote
    import posixpath
    import lxml.html
    sonuc = []
    for yol in yollar:
        e = _zim.get_entry_by_path(yol)
        ham = bytes(e.get_item().content)
        yonu = re.search(rb"""http-equiv="refresh" content="\d+;\s*URL='([^']+)'""", ham[:2000])
        if yonu:  # bir maddenin bölümüne giden yönlendirme
            hedef = lxml.html.fromstring("<a>" + yonu[1].decode("utf-8", "replace") + "</a>").text_content()
            sonuc.append((yol, e.title, None, posixpath.normpath(posixpath.join(posixpath.dirname(yol), unquote(hedef.split("#")[0])))))
            continue
        kok = lxml.html.fromstring(ham.decode("utf-8", "replace") or "<p></p>", parser=lxml.html.HTMLParser(encoding=None))
        dizin = posixpath.dirname(yol)

        def coz(h):
            if not h or h[0] in "#/" or re.match(r"[a-z]+:", h) and not h.startswith("./"):
                return None
            y = unquote(h.split("#")[0].split("?")[0])
            return posixpath.normpath(posixpath.join(dizin, y)).replace("\x02", "") if y else None

        govde = next((x for x in kok.iter("div", "main", "body") if x.get("id") in ("mw-content-text", "content", "bodyContent")), None)
        if govde is None:
            govde = kok.find("body") if kok.find("body") is not None else kok
        c = Cevirici(coz)
        sonuc.append((yol, e.title, c.metin(govde), Counter(c.baglar)))
    return sonuc


def zimden(zim, bilgi, cikti):
    from libzim.reader import Archive
    a = Archive(zim)
    yollar, yon = [], []
    for i in range(a.all_entry_count):
        e = a.get_entry_by_id(i)
        if e.is_redirect:
            yon.append((e.path, e.title, e.get_redirect_entry().path))
        elif e.get_item().mimetype.startswith("text/html"):
            yollar.append(e.path)
    print(f"{len(yollar)} sayfa, {len(yon)} yönlendirme", flush=True)
    ana = a.main_entry.get_item().path if a.has_main_entry else None
    gruplar = [yollar[i:i + 100] for i in range(0, len(yollar), 100)]
    ham = tempfile.TemporaryFile()
    kayit, gelen = [], Counter()
    with Pool(initializer=_ac, initargs=(zim,)) as havuz:
        for no, g in enumerate(havuz.imap(_cevir, gruplar)):
            for yol, baslik, metin, bag in g:
                if metin is None:
                    yon.append((yol, baslik, bag))
                    continue
                if yol == ana or len(duz(metin)) < 40:
                    continue
                v = metin.encode()
                kayit.append((baslik or yol, yol, ham.tell(), len(v)))
                ham.write(v)
                for y in bag:
                    gelen[y] += 1
            if no % 500 == 0:
                print(f"{no * 100} çevrildi", flush=True)
    kayit.sort(key=lambda k: (sade(k[0]), k[0]))
    no = {k[1]: i for i, k in enumerate(kayit)}
    hedef = dict(no)
    yonlendirme = []
    for yol, baslik, son in yon:
        if son in no:
            hedef[yol] = no[son]
            gelen[son] += gelen.pop(yol, 0)
            if sade(baslik) != sade(kayit[no[son]][0]):
                yonlendirme.append((baslik, no[son]))
    onem = [min(65535, int(1000 * math.log2(1 + gelen[k[1]]) + 400 * math.log2(1 + k[3] / 500))) for k in kayit]

    def bag(m):
        i = hedef.get(m[1])
        return "\x01" + _36(i) + "\x02" + m[2] + "\x03" if i is not None else m[2]

    def metinler():
        for _, _, konum, boy in kayit:
            ham.seek(konum)
            yield re.sub(r"\x01([^\x02]*)\x02([^\x03]*)\x03", bag, ham.read(boy).decode())

    yaz(cikti, bilgi, [k[0] for k in kayit], metinler(), onem, [0] * len(kayit), yonlendirme, 1, bilgi.pop("tamMetin", False))


def _36(n):
    s = ""
    while True:
        s = "0123456789abcdefghijklmnopqrstuvwxyz"[n % 36] + s
        n //= 36
        if not n:
            return s


def metinden(klasor, bilgi, cikti):
    """metinler.json: [{"ad", "alt", "adres", "maddeler": [{"baslik", "metin"}]}]. Uygulamayla gelir; açık yazılır (App Store paketi zaten sıkıştırır)."""
    basliklar, metinler, grup, gruplar = [], [], [], []
    for g, k in enumerate(json.load(open(os.path.join(klasor, "metinler.json")))):
        gruplar.append({"ad": k["ad"], "alt": k["alt"], "adres": k["adres"], "ilk": len(basliklar), "sayi": len(k["maddeler"])})
        for m in k["maddeler"]:
            basliklar.append(m["baslik"])
            metinler.append(m["metin"])
            grup.append(g)
    yaz(cikti, dict(bilgi, gruplar=gruplar), basliklar, iter(metinler), [1000] * len(grup), grup, [], 0, True)


if __name__ == "__main__":
    tur, kaynak, bilgi, cikti = sys.argv[1:]
    bilgi = json.load(open(bilgi))
    {"zim": zimden, "metin": metinden}[tur](kaynak, bilgi, cikti)
