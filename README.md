# Türkiye il haritaları (PMTiles)

81 ilin internetsiz kullanılabilen vektör haritaları. Hazır dosyalar [Releases](../../releases) bölümündedir.

- `il_XX.pmtiles`: XX plaka kodlu il ve sınırından yaklaşık 4 km dışarısı, yakınlaştırma 11–14
- `temel_turkiye.pmtiles`: bütün Türkiye, yakınlaştırma 0–10
- `harita_katalog.json`: her dosyanın boyutu, SHA-256 özeti ve sınır kutusu

## Kaynak ve lisans

Harita verisi © [OpenStreetMap katkıcıları](https://www.openstreetmap.org/copyright), [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/). Bu depodaki `.pmtiles` dosyaları OpenStreetMap'ten türetilmiş veritabanlarıdır ve aynı lisansla (ODbL 1.0) dağıtılır. Kullanırken "© OpenStreetMap katkıcıları" yazısını gösterin.

Karolar [Protomaps](https://protomaps.com) temel haritasından üretilir; bazı katmanlar ve özellikler çıkarılarak küçültülür. İl sınırları [Natural Earth](https://www.naturalearthdata.com) verisidir (kamu malı) ve yaklaşıktır.

Harita verisinde eksik ya da eski bilgi olabilir. Yol, yapı ve sınır bilgisi resmî kaynak yerine geçmez.

## Yeniden üretmek

`SURUM` dosyası değişince GitHub Actions haritaları üretir ve `v<sürüm>` adıyla yayımlar. Elle:

```
go install github.com/protomaps/go-pmtiles@v1.31.2
go-pmtiles extract <kaynak .pmtiles adresi> tr14.pmtiles --bbox=25.5,35.7,44.95,42.25 --maxzoom=14
go run . -in tr14.pmtiles -iller iller.geojson -out cikti -surum 2026.03
```

Kaynak adresi `.github/workflows/uret.yml` içindedir.
