"""Overture Maps dosyalarından (AWS Açık Veri) sadece istenen alanı indirir.

Dosyalar coğrafi sıralı Parquet'tir; satır gruplarının sınır kutusuna bakıp yalnızca gerekenleri okur.
"""
import io, os, re, threading, time, urllib.request
from concurrent.futures import ThreadPoolExecutor

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

KOK = "https://overturemaps-us-west-2.s3.amazonaws.com/"


def _al(url, aralik=None):
    for deneme in range(6):
        try:
            i = urllib.request.Request(url, headers={"Range": aralik} if aralik else {})
            with urllib.request.urlopen(i, timeout=120) as y:
                return y.read()
        except Exception:
            if deneme == 5:
                raise
            time.sleep(1.5 ** deneme)


class Uzak(io.RawIOBase):
    """HTTP aralık istekleriyle okunan dosya."""

    def __init__(self, url, boy):
        self.url, self.boy, self.yer = url, boy, 0

    def readable(self): return True
    def seekable(self): return True
    def tell(self): return self.yer

    def seek(self, n, nereden=0):
        self.yer = n + (0 if nereden == 0 else self.yer if nereden == 1 else self.boy)
        return self.yer

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.boy - self.yer
        n = min(n, self.boy - self.yer)
        if n <= 0:
            return b""
        v = _al(self.url, f"bytes={self.yer}-{self.yer + n - 1}")
        self.yer += len(v)
        return v


def dosyalar(surum, tema, tur):
    on = f"release/{surum}/theme={tema}/type={tur}/"
    x = _al(f"{KOK}?list-type=2&prefix={on}").decode()
    return [(k, int(b)) for k, b in re.findall(r"<Key>([^<]+\.parquet)</Key>.*?<Size>(\d+)</Size>", x)]


def oku(surum, tema, tur, kutu, sutunlar, isci=16):
    """kutu = (batı, güney, doğu, kuzey). Sınır kutusu bu alana değen satırları tablo olarak döndürür."""
    b, g, d, k = kutu

    def basliklar(o):
        ad, boy = o
        m = pq.read_metadata(Uzak(KOK + ad, boy))
        yol = {m.schema.column(i).path: i for i in range(m.num_columns)}
        xi, xa, yi, ya = (yol["bbox." + s] for s in ("xmin", "xmax", "ymin", "ymax"))
        secili = []
        for i in range(m.num_row_groups):
            r = m.row_group(i)
            s = lambda c: r.column(c).statistics
            if s(xi).min <= d and s(xa).max >= b and s(yi).min <= k and s(ya).max >= g:
                secili.append((ad, boy, i, m))
        return secili

    def grup(o):
        ad, boy, i, m = o
        f = pq.ParquetFile(Uzak(KOK + ad, boy), metadata=m, pre_buffer=True)
        t = f.read_row_group(i, columns=sutunlar + ["bbox"], use_threads=False)
        s = t["bbox"].combine_chunks()
        w = pc.and_(pc.and_(pc.less_equal(s.field("xmin"), d), pc.greater_equal(s.field("xmax"), b)),
                    pc.and_(pc.less_equal(s.field("ymin"), k), pc.greater_equal(s.field("ymax"), g)))
        return t.filter(w)

    with ThreadPoolExecutor(isci) as h:
        gruplar = [x for l in h.map(basliklar, dosyalar(surum, tema, tur)) for x in l]
        parcalar = list(h.map(grup, gruplar))
    print(f"{tema}/{tur}: {len(gruplar)} satır grubu, {sum(p.num_rows for p in parcalar)} satır", flush=True)
    return pa.concat_tables(parcalar)
