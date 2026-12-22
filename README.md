# Türkiye ve Almanya haritaları (PMTiles)

81 ilin internetsiz kullanılabilen vektör haritaları. Hazır dosyalar [Releases](../../releases) bölümündedir.

- `il_XX.pmtiles`: XX plaka kodlu il ve sınırından yaklaşık 4 km dışarısı, yakınlaştırma 11–14
- `temel_turkiye.pmtiles`: bütün Türkiye, yakınlaştırma 0–10
- `harita_katalog.json`: her dosyanın boyutu, SHA-256 özeti ve sınır kutusu

Almanya (`v…-de` sürümleri):

- `de_XX.pmtiles`: 38 bölge (Regierungsbezirk veya eyalet) ve sınırından yaklaşık 4 km dışarısı, yakınlaştırma 11–14
- `temel_almanya.pmtiles`: bütün Almanya, yakınlaştırma 4–10
- `harita_katalog_de.json`: dosya bilgileri ve aramada kullanılan şehir adları

## Kaynak ve lisans

Harita verisi © [OpenStreetMap katkıcıları](https://www.openstreetmap.org/copyright), [Open Database License (ODbL) 1.0](https://opendatacommons.org/licenses/odbl/1-0/). Bu depodaki `.pmtiles` dosyaları OpenStreetMap'ten türetilmiş veritabanlarıdır ve aynı lisansla (ODbL 1.0) dağıtılır. Kullanırken "© OpenStreetMap katkıcıları" yazısını gösterin.

Karolar [Protomaps](https://protomaps.com) temel haritasından üretilir; bazı katmanlar ve özellikler çıkarılarak küçültülür. İl sınırları [Natural Earth](https://www.naturalearthdata.com) verisidir (kamu malı) ve yaklaşıktır. Almanya bölge sınırları: © GeoBasis-DE / [BKG](https://www.bkg.bund.de) (2021), [dl-de/by-2-0](https://www.govdata.de/dl-de/by-2-0), [geoBoundaries](https://www.geoboundaries.org) üzerinden, sadeleştirilmiştir.

Harita verisinde eksik ya da eski bilgi olabilir. Yol, yapı ve sınır bilgisi resmî kaynak yerine geçmez.

## Yeniden üretmek

`SURUM` dosyası değişince GitHub Actions haritaları üretir ve `v<sürüm>` adıyla yayımlar. Elle:

```
go install github.com/protomaps/go-pmtiles@v1.31.2
go-pmtiles extract <kaynak .pmtiles adresi> tr14.pmtiles --bbox=25.5,35.7,44.95,42.25 --maxzoom=14
go run . -in tr14.pmtiles -iller iller.geojson -out cikti -surum 2026.03
```

Kaynak adresi `.github/workflows/uret.yml` içindedir.

Almanya için `SURUM_DE` dosyası ve `.github/workflows/almanya.yml` kullanılır:

```
go-pmtiles extract <kaynak .pmtiles adresi> de14.pmtiles --bbox=5.7,47.1,15.2,55.2 --maxzoom=14
go run . -ulke de -in de14.pmtiles -iller almanya.geojson -out cikti -surum 2026.03-de
```
