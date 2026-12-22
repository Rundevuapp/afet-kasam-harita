"""Bölge başına üretilen .yol.json dosyalarını, uygulamanın okuduğu tek kataloga toplar.

python yol_katalog.py <klasör> <sürüm> <Overture sürümü>
"""
import glob, hashlib, json, os, sys

klasor, surum, overture = sys.argv[1:]
iller = []
for d in sorted(glob.glob(os.path.join(klasor, "*.yol.json"))):
    i = json.load(open(d))
    v = open(os.path.join(klasor, i["dosya"] + ".z"), "rb").read()
    if len(v) != i["bayt"] or hashlib.sha256(v).hexdigest() != i["sha256"]:
        raise SystemExit(f"{i['dosya']}: özet tutmuyor")
    iller.append(i)
if len(iller) != 81 + 38:
    raise SystemExit(f"119 bölge bekleniyordu, {len(iller)} var")
with open(os.path.join(klasor, "yol_katalog.json"), "w") as f:
    json.dump({"surum": surum, "veriTarihi": overture.split(".")[0], "iller": iller}, f, ensure_ascii=False, indent=1)
print(sum(i["bayt"] for i in iller) / 1e6, "MB")
