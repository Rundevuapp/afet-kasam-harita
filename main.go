// haritauret: Türkiye PMTiles dosyasını sadeleştirir ve il il böler.
// kullanım: haritauret -in tr14.pmtiles -iller iller.geojson -out cikti
//
//	haritauret -ulke de -in de14.pmtiles -iller almanya.geojson -out cikti
//
//	temel_turkiye.pmtiles (z0–10, bütün Türkiye) + il_XX.pmtiles (z11–14, il sınırı + tampon) + harita_katalog.json
package main

import (
	"bytes"
	"compress/gzip"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"math"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"sync"

	"github.com/protomaps/go-pmtiles/pmtiles"
	"google.golang.org/protobuf/encoding/protowire"
)

const temelZ, ilMinZ, ilMaxZ = 10, 11, 14
const tamponKm = 4.0
const temelTamponKm = 25.0 // genel haritada Türkiye dışında bırakılan pay

// Saklanan katmanlar ve özellikler. Listede olmayan her şey atılır.
var katmanlar = map[string][]string{
	"earth":      {"kind"},
	"landuse":    {"kind"},
	"landcover":  {"kind"},
	"water":      {"kind", "name"},
	"boundaries": {"kind"},
	"buildings":  {"kind"},
	"roads":      {"kind", "kind_detail", "name", "ref", "is_tunnel", "is_bridge"},
	"places":     {"kind", "kind_detail", "name", "population_rank"},
	"pois":       {"kind", "name"},
}

var poiTurleri = map[string]bool{
	"hospital": true, "clinic": true, "pharmacy": true, "police": true, "fire_station": true, "school": true, "university": true,
	"drinking_water": true, "fuel": true, "bus_station": true, "station": true, "aerodrome": true, "ferry_terminal": true, "stadium": true,
	"townhall": true, "peak": true, "park": true, "place_of_worship": true, "camp_site": true, "shelter": true, "helipad": true, "supermarket": true,
}

func latin(s string) bool {
	for _, r := range s {
		if r > 0x24F && !(r >= 0x2010 && r <= 0x2027) {
			return false
		}
	}
	return s != ""
}

func strDeger(v []byte) (string, bool) {
	n, t, l := protowire.ConsumeTag(v)
	if l > 0 && n == 1 && t == protowire.BytesType {
		b, m := protowire.ConsumeBytes(v[l:])
		if m > 0 {
			return string(b), true
		}
	}
	return "", false
}

func strKodla(s string) []byte {
	return protowire.AppendBytes(protowire.AppendTag(nil, 1, protowire.BytesType), []byte(s))
}

// Genel haritada (z0–10) yalnızca büyük resim kalır; dosya küçülür.
func atla(z uint8, ad, tur string) bool {
	switch ad {
	case "buildings":
		return z < 13
	case "landuse":
		return z <= temelZ && tur != "residential" && tur != "forest" && tur != "wood"
	case "boundaries":
		return tur != "country" && tur != "region" && !(tur == "county" && z >= 9)
	case "pois":
		return !poiTurleri[tur]
	}
	return false
}

func katmanSuz(z uint8, k []byte) []byte {
	var ad string
	var ozellikler [][]byte
	var anahtar []string
	var deger [][]byte
	var kalan []byte
	for b := k; len(b) > 0; {
		n, t, l := protowire.ConsumeTag(b)
		if l < 0 {
			panic("bozuk katman")
		}
		m := protowire.ConsumeFieldValue(n, t, b[l:])
		if m < 0 {
			panic("bozuk alan")
		}
		switch n {
		case 1:
			v, _ := protowire.ConsumeBytes(b[l:])
			ad = string(v)
			kalan = append(kalan, b[:l+m]...)
		case 2:
			v, _ := protowire.ConsumeBytes(b[l:])
			ozellikler = append(ozellikler, v)
		case 3:
			v, _ := protowire.ConsumeBytes(b[l:])
			anahtar = append(anahtar, string(v))
		case 4:
			v, _ := protowire.ConsumeBytes(b[l:])
			deger = append(deger, v)
		default:
			kalan = append(kalan, b[:l+m]...)
		}
		b = b[l+m:]
	}
	tut, var_ := katmanlar[ad]
	if !var_ {
		return nil
	}
	yeniA, yeniD := map[string]uint64{}, map[string]uint64{}
	var aListe []string
	var dListe []string
	sayi := 0
	var govde []byte
	for _, o := range ozellikler {
		var etiket, diger []byte
		for b := o; len(b) > 0; {
			n, t, l := protowire.ConsumeTag(b)
			m := protowire.ConsumeFieldValue(n, t, b[l:])
			if n == 2 {
				etiket, _ = protowire.ConsumeBytes(b[l:])
			} else if n != 1 { // feature id gereksiz
				diger = append(diger, b[:l+m]...)
			}
			b = b[l+m:]
		}
		oz := map[string][]byte{}
		for len(etiket) > 0 {
			a, l := protowire.ConsumeVarint(etiket)
			etiket = etiket[l:]
			d, l2 := protowire.ConsumeVarint(etiket)
			etiket = etiket[l2:]
			oz[anahtar[a]] = deger[d]
		}
		if tur, _ := strDeger(oz["kind"]); atla(z, ad, tur) {
			continue
		}
		// Ad: Türkçe adı, yoksa Latin harfli yerel adı, yoksa İngilizcesi
		secilen := ""
		for _, a := range []string{"name:tr", "name", "name:en"} {
			if s, ok := strDeger(oz[a]); ok && latin(s) {
				secilen = s
				break
			}
		}
		if secilen != "" {
			oz["name"] = strKodla(secilen)
		} else {
			delete(oz, "name")
		}
		if ad == "places" && secilen == "" {
			continue
		}
		var yeni []byte
		for _, a := range tut {
			v, ok := oz[a]
			if !ok {
				continue
			}
			ai, ok := yeniA[a]
			if !ok {
				ai = uint64(len(aListe))
				yeniA[a] = ai
				aListe = append(aListe, a)
			}
			di, ok := yeniD[string(v)]
			if !ok {
				di = uint64(len(dListe))
				yeniD[string(v)] = di
				dListe = append(dListe, string(v))
			}
			yeni = protowire.AppendVarint(protowire.AppendVarint(yeni, ai), di)
		}
		f := protowire.AppendBytes(protowire.AppendTag(nil, 2, protowire.BytesType), yeni)
		f = append(f, diger...)
		govde = protowire.AppendBytes(protowire.AppendTag(govde, 2, protowire.BytesType), f)
		sayi++
	}
	if sayi == 0 {
		return nil
	}
	c := append(kalan, govde...)
	for _, a := range aListe {
		c = protowire.AppendBytes(protowire.AppendTag(c, 3, protowire.BytesType), []byte(a))
	}
	for _, d := range dListe {
		c = protowire.AppendBytes(protowire.AppendTag(c, 4, protowire.BytesType), []byte(d))
	}
	return c
}

func karoSuz(z uint8, gz []byte) []byte {
	r, err := gzip.NewReader(bytes.NewReader(gz))
	kontrol(err)
	ham, err := io.ReadAll(r)
	kontrol(err)
	var c []byte
	for b := ham; len(b) > 0; {
		n, t, l := protowire.ConsumeTag(b)
		m := protowire.ConsumeFieldValue(n, t, b[l:])
		if m < 0 {
			panic("bozuk karo")
		}
		if n == 3 {
			v, _ := protowire.ConsumeBytes(b[l:])
			if k := katmanSuz(z, v); k != nil {
				c = protowire.AppendBytes(protowire.AppendTag(c, 3, protowire.BytesType), k)
			}
		}
		b = b[l+m:]
	}
	var w bytes.Buffer
	g, _ := gzip.NewWriterLevel(&w, 9)
	g.Write(c)
	g.Close()
	return w.Bytes()
}

type karo struct {
	id   uint64
	z    uint8
	x, y uint32
	veri []byte
}

type nokta [2]float64
type il struct {
	Kod string
	Ad  string
	// Yalnızca Almanya bölgelerinde
	eyalet, tanim string
	sehir         map[string]bool
	halka         [][]nokta
	kutu          [4]float64 // batı güney doğu kuzey (tamponsuz)
}

func kontrol(e error) {
	if e != nil {
		panic(e)
	}
}

func karoKutu(z uint8, x, y uint32) [4]float64 {
	n := math.Exp2(float64(z))
	enlem := func(v float64) float64 { return math.Atan(math.Sinh(math.Pi*(1-2*v/n))) * 180 / math.Pi }
	return [4]float64{float64(x)/n*360 - 180, enlem(float64(y) + 1), float64(x+1)/n*360 - 180, enlem(float64(y))}
}

func icinde(h []nokta, x, y float64) bool {
	c := false
	for i, j := 0, len(h)-1; i < len(h); j, i = i, i+1 {
		if (h[i][1] > y) != (h[j][1] > y) && x < (h[j][0]-h[i][0])*(y-h[i][1])/(h[j][1]-h[i][1])+h[i][0] {
			c = !c
		}
	}
	return c
}

// Doğru parçası kutuyu keser mi (Liang–Barsky)
func keser(a, b nokta, k [4]float64) bool {
	t0, t1 := 0.0, 1.0
	dx, dy := b[0]-a[0], b[1]-a[1]
	for _, p := range [][2]float64{{-dx, a[0] - k[0]}, {dx, k[2] - a[0]}, {-dy, a[1] - k[1]}, {dy, k[3] - a[1]}} {
		if p[0] == 0 {
			if p[1] < 0 {
				return false
			}
			continue
		}
		r := p[1] / p[0]
		if p[0] < 0 {
			t0 = math.Max(t0, r)
		} else {
			t1 = math.Min(t1, r)
		}
	}
	return t0 <= t1
}

func (i *il) degiyor(k [4]float64, km float64) bool {
	dy := km / 111.0
	dx := dy / math.Cos((k[1]+k[3])/2*math.Pi/180)
	b := [4]float64{k[0] - dx, k[1] - dy, k[2] + dx, k[3] + dy}
	if b[2] < i.kutu[0] || b[0] > i.kutu[2] || b[3] < i.kutu[1] || b[1] > i.kutu[3] {
		return false
	}
	ic := false
	for _, h := range i.halka {
		if icinde(h, (b[0]+b[2])/2, (b[1]+b[3])/2) {
			ic = !ic
		}
	}
	if ic {
		return true
	}
	for _, h := range i.halka {
		for j := 1; j < len(h); j++ {
			if keser(h[j-1], h[j], b) {
				return true
			}
		}
	}
	return false
}

func illeriOku(yol string) []*il {
	d, err := os.ReadFile(yol)
	kontrol(err)
	var g struct {
		Features []struct {
			Properties struct {
				Iso string `json:"iso_3166_2"`
				Ad  string `json:"name_tr"`
				// Almanya dosyası
				Kod, Eyalet, Tanim string
				BolgeAdi           string `json:"ad"`
			}
			Geometry struct {
				Type        string
				Coordinates json.RawMessage
			}
		}
	}
	kontrol(json.Unmarshal(d, &g))
	var sonuc []*il
	for _, f := range g.Features {
		var cok [][][]nokta
		if f.Geometry.Type == "Polygon" {
			var p [][]nokta
			kontrol(json.Unmarshal(f.Geometry.Coordinates, &p))
			cok = append(cok, p)
		} else {
			kontrol(json.Unmarshal(f.Geometry.Coordinates, &cok))
		}
		// Uygulamadaki il adlarıyla (TurkeyProvince) aynı yazım
		ad := strings.NewReplacer("Hakkâri", "Hakkari", "Elâzığ", "Elazığ").Replace(f.Properties.Ad)
		i := &il{Kod: strings.TrimPrefix(f.Properties.Iso, "TR-"), Ad: ad, kutu: [4]float64{999, 999, -999, -999}}
		if f.Properties.Kod != "" {
			i.Kod, i.Ad = f.Properties.Kod, f.Properties.BolgeAdi
			i.eyalet, i.tanim, i.sehir = f.Properties.Eyalet, f.Properties.Tanim, map[string]bool{}
		}
		for _, p := range cok {
			for _, h := range p {
				i.halka = append(i.halka, h)
				for _, n := range h {
					i.kutu = [4]float64{math.Min(i.kutu[0], n[0]), math.Min(i.kutu[1], n[1]), math.Max(i.kutu[2], n[0]), math.Max(i.kutu[3], n[1])}
				}
			}
		}
		sonuc = append(sonuc, i)
	}
	sort.Slice(sonuc, func(a, b int) bool { return sonuc[a].Kod < sonuc[b].Kod })
	return sonuc
}

func yaz(yol, ad string, ks []*karo, kaynakMeta map[string]interface{}) (int64, string) {
	sort.Slice(ks, func(a, b int) bool { return ks[a].id < ks[b].id })
	var veri bytes.Buffer
	var g []pmtiles.EntryV3
	gorulen := map[[32]byte][2]uint64{}
	minZ, maxZ := uint8(99), uint8(0)
	kutu := [4]float64{999, 999, -999, -999}
	for _, k := range ks {
		oz := sha256.Sum256(k.veri)
		yer, ok := gorulen[oz]
		if !ok {
			yer = [2]uint64{uint64(veri.Len()), uint64(len(k.veri))}
			gorulen[oz] = yer
			veri.Write(k.veri)
		}
		if n := len(g); n > 0 && g[n-1].Offset == yer[0] && g[n-1].TileID+uint64(g[n-1].RunLength) == k.id {
			g[n-1].RunLength++
		} else {
			g = append(g, pmtiles.EntryV3{TileID: k.id, Offset: yer[0], Length: uint32(yer[1]), RunLength: 1})
		}
		minZ, maxZ = min(minZ, k.z), max(maxZ, k.z)
		b := karoKutu(k.z, k.x, k.y)
		if k.z == ks[len(ks)-1].z {
			kutu = [4]float64{math.Min(kutu[0], b[0]), math.Min(kutu[1], b[1]), math.Max(kutu[2], b[2]), math.Max(kutu[3], b[3])}
		}
	}
	kok := pmtiles.SerializeEntries(g, pmtiles.Gzip)
	var yaprak []byte
	var yaprakSayisi int
	for boy := 4096; len(kok) > 16000; boy *= 2 {
		yaprak = nil
		yaprakSayisi = 0
		var kokG []pmtiles.EntryV3
		for i := 0; i < len(g); i += boy {
			s := pmtiles.SerializeEntries(g[i:min(i+boy, len(g))], pmtiles.Gzip)
			kokG = append(kokG, pmtiles.EntryV3{TileID: g[i].TileID, Offset: uint64(len(yaprak)), Length: uint32(len(s)), RunLength: 0})
			yaprak = append(yaprak, s...)
			yaprakSayisi++
		}
		kok = pmtiles.SerializeEntries(kokG, pmtiles.Gzip)
	}
	meta := map[string]interface{}{
		"name": ad, "type": "baselayer", "format": "pbf",
		"attribution":   "© OpenStreetMap katkıcıları (ODbL 1.0), Protomaps",
		"vector_layers": kaynakMeta["vector_layers"],
		"kaynak_tarihi": kaynakMeta["planetiler:osm:osmosisreplicationtime"],
	}
	m, err := pmtiles.SerializeMetadata(meta, pmtiles.Gzip)
	kontrol(err)
	h := pmtiles.HeaderV3{SpecVersion: 3, RootOffset: 127, RootLength: uint64(len(kok))}
	h.MetadataOffset = h.RootOffset + h.RootLength
	h.MetadataLength = uint64(len(m))
	h.LeafDirectoryOffset = h.MetadataOffset + h.MetadataLength
	h.LeafDirectoryLength = uint64(len(yaprak))
	h.TileDataOffset = h.LeafDirectoryOffset + h.LeafDirectoryLength
	h.TileDataLength = uint64(veri.Len())
	h.AddressedTilesCount, h.TileEntriesCount, h.TileContentsCount = uint64(len(ks)), uint64(len(g)), uint64(len(gorulen))
	h.Clustered = true
	h.InternalCompression, h.TileCompression, h.TileType = pmtiles.Gzip, pmtiles.Gzip, pmtiles.Mvt
	h.MinZoom, h.MaxZoom = minZ, maxZ
	h.MinLonE7, h.MinLatE7, h.MaxLonE7, h.MaxLatE7 = int32(kutu[0]*1e7), int32(kutu[1]*1e7), int32(kutu[2]*1e7), int32(kutu[3]*1e7)
	h.CenterZoom = minZ
	h.CenterLonE7, h.CenterLatE7 = (h.MinLonE7/2 + h.MaxLonE7/2), (h.MinLatE7/2 + h.MaxLatE7/2)
	f, err := os.Create(yol)
	kontrol(err)
	oz := sha256.New()
	w := io.MultiWriter(f, oz)
	var boy int64
	for _, p := range [][]byte{pmtiles.SerializeHeader(h), kok, m, yaprak, veri.Bytes()} {
		n, err := w.Write(p)
		kontrol(err)
		boy += int64(n)
	}
	kontrol(f.Close())
	return boy, hex.EncodeToString(oz.Sum(nil))
}

type ulkeAyari struct {
	ad, onEk, temelDosya, katalog string
	sayi                          int
	// z0–3 karoları Türkiye genel haritasında zaten var; Almanya'nınki z4'ten başlar.
	temelMinZ uint8
	sehirler  bool
}

var ulkeler = map[string]ulkeAyari{
	"tr": {ad: "Türkiye", onEk: "il_", temelDosya: "temel_turkiye.pmtiles", katalog: "harita_katalog.json", sayi: 81},
	"de": {ad: "Almanya", onEk: "de_", temelDosya: "temel_almanya.pmtiles", katalog: "harita_katalog_de.json", sayi: 38, temelMinZ: 4, sehirler: true},
}

// Aramada kullanılan şehir ve kasaba adları bu yakınlaştırmadaki karolardan okunur.
const sehirZ = 12

type yer struct {
	nokta nokta
	adlar []string
}

func (i *il) iceriyor(n nokta) bool {
	ic := false
	for _, h := range i.halka {
		if icinde(h, n[0], n[1]) {
			ic = !ic
		}
	}
	return ic
}

func hepsi(illeri []*il) [4]float64 {
	k := [4]float64{999, 999, -999, -999}
	for _, i := range illeri {
		k = [4]float64{math.Min(k[0], i.kutu[0]), math.Min(k[1], i.kutu[1]), math.Max(k[2], i.kutu[2]), math.Max(k[3], i.kutu[3])}
	}
	for j := range k {
		k[j] = math.Round(k[j]*1e4) / 1e4
	}
	return k
}

func sehirleriBul(z uint8, x, y uint32, gz []byte) []yer {
	r, err := gzip.NewReader(bytes.NewReader(gz))
	kontrol(err)
	ham, err := io.ReadAll(r)
	kontrol(err)
	var sonuc []yer
	alanlar(ham, func(n protowire.Number, katman []byte, _ uint64) {
		if n != 3 {
			return
		}
		ad, boyut := "", 4096.0
		var ozellikler, deger [][]byte
		var anahtar []string
		alanlar(katman, func(n protowire.Number, v []byte, s uint64) {
			switch n {
			case 1:
				ad = string(v)
			case 2:
				ozellikler = append(ozellikler, v)
			case 3:
				anahtar = append(anahtar, string(v))
			case 4:
				deger = append(deger, v)
			case 5:
				boyut = float64(s)
			}
		})
		if ad != "places" {
			return
		}
		for _, o := range ozellikler {
			oz := map[string]string{}
			var geo []uint64
			alanlar(o, func(n protowire.Number, v []byte, _ uint64) {
				if n != 2 && n != 4 {
					return
				}
				var sayilar []uint64
				for len(v) > 0 {
					s, l := protowire.ConsumeVarint(v)
					sayilar = append(sayilar, s)
					v = v[l:]
				}
				if n == 4 {
					geo = sayilar
					return
				}
				for i := 0; i+1 < len(sayilar); i += 2 {
					if d, ok := strDeger(deger[sayilar[i+1]]); ok {
						oz[anahtar[sayilar[i]]] = d
					}
				}
			})
			if oz["kind"] != "locality" || (oz["kind_detail"] != "city" && oz["kind_detail"] != "town") || len(geo) < 3 {
				continue
			}
			px := float64(protowire.DecodeZigZag(geo[1])) / boyut
			py := float64(protowire.DecodeZigZag(geo[2])) / boyut
			olcek := math.Exp2(float64(z))
			s := yer{nokta: nokta{(float64(x)+px)/olcek*360 - 180,
				math.Atan(math.Sinh(math.Pi*(1-2*(float64(y)+py)/olcek))) * 180 / math.Pi}}
			for _, a := range []string{"name", "name:tr"} {
				if latin(oz[a]) {
					s.adlar = append(s.adlar, oz[a])
				}
			}
			sonuc = append(sonuc, s)
		}
	})
	return sonuc
}

// Bir protobuf mesajının alanlarını sırayla verir.
func alanlar(b []byte, f func(n protowire.Number, v []byte, sayi uint64)) {
	for len(b) > 0 {
		n, t, l := protowire.ConsumeTag(b)
		if l < 0 {
			panic("bozuk alan")
		}
		b = b[l:]
		m := protowire.ConsumeFieldValue(n, t, b)
		if m < 0 {
			panic("bozuk alan")
		}
		switch t {
		case protowire.BytesType:
			v, _ := protowire.ConsumeBytes(b)
			f(n, v, 0)
		case protowire.VarintType:
			s, _ := protowire.ConsumeVarint(b)
			f(n, nil, s)
		}
		b = b[m:]
	}
}

func main() {
	giris := flag.String("in", "tr14.pmtiles", "")
	ilYolu := flag.String("iller", "iller.geojson", "")
	cikti := flag.String("out", "cikti", "")
	surum := flag.String("surum", "1", "")
	ulkeKodu := flag.String("ulke", "tr", "tr veya de")
	flag.Parse()
	ulke, var_ := ulkeler[*ulkeKodu]
	if !var_ {
		panic("bilinmeyen ülke: " + *ulkeKodu)
	}
	kontrol(os.MkdirAll(*cikti, 0o755))
	f, err := os.Open(*giris)
	kontrol(err)
	oku := func(o, u uint64) []byte {
		b := make([]byte, u)
		_, err := f.ReadAt(b, int64(o))
		kontrol(err)
		return b
	}
	h, err := pmtiles.DeserializeHeader(oku(0, 127))
	kontrol(err)
	var meta map[string]interface{}
	mr, err := gzip.NewReader(bytes.NewReader(oku(h.MetadataOffset, h.MetadataLength)))
	kontrol(err)
	kontrol(json.NewDecoder(mr).Decode(&meta))
	illeri := illeriOku(*ilYolu)
	if len(illeri) != ulke.sayi {
		panic(fmt.Sprint(ulke.sayi, " bölge bekleniyordu: ", len(illeri)))
	}

	isler := make(chan pmtiles.EntryV3, 1000)
	var kilit sync.Mutex
	var temel []*karo
	ilKaro := map[string][]*karo{}
	var bekle sync.WaitGroup
	for i := 0; i < runtime.NumCPU(); i++ {
		bekle.Add(1)
		go func() {
			defer bekle.Done()
			for e := range isler {
				var suz []byte
				for id := e.TileID; id < e.TileID+uint64(e.RunLength); id++ {
					z, x, y := pmtiles.IDToZxy(id)
					if z < ulke.temelMinZ {
						continue
					}
					k := &karo{id: id, z: z, x: x, y: y}
					var hedef []string
					if z >= ilMinZ {
						kt := karoKutu(z, x, y)
						for _, i := range illeri {
							if i.degiyor(kt, tamponKm) {
								hedef = append(hedef, i.Kod)
							}
						}
						if len(hedef) == 0 {
							continue
						}
					} else if z >= 7 {
						kt := karoKutu(z, x, y)
						var_ := false
						for _, i := range illeri {
							if i.degiyor(kt, temelTamponKm) {
								var_ = true
								break
							}
						}
						if !var_ {
							continue
						}
					}
					if suz == nil {
						suz = karoSuz(z, oku(h.TileDataOffset+e.Offset, uint64(e.Length)))
					}
					k.veri = suz
					var yerler []yer
					if z == sehirZ && ulke.sehirler {
						yerler = sehirleriBul(z, x, y, oku(h.TileDataOffset+e.Offset, uint64(e.Length)))
					}
					kilit.Lock()
					for _, s := range yerler {
						for _, i := range illeri {
							if i.iceriyor(s.nokta) {
								for _, a := range s.adlar {
									i.sehir[a] = true
								}
							}
						}
					}
					if z <= temelZ {
						temel = append(temel, k)
					}
					for _, kod := range hedef {
						ilKaro[kod] = append(ilKaro[kod], k)
					}
					kilit.Unlock()
				}
			}
		}()
	}
	var gez func(o, u uint64)
	gez = func(o, u uint64) {
		for _, e := range pmtiles.DeserializeEntries(bytes.NewBuffer(oku(o, u)), h.InternalCompression) {
			if e.RunLength == 0 {
				gez(h.LeafDirectoryOffset+e.Offset, uint64(e.Length))
			} else {
				isler <- e
			}
		}
	}
	gez(h.RootOffset, h.RootLength)
	close(isler)
	bekle.Wait()

	type kayit struct {
		Kod      string     `json:"kod"`
		Ad       string     `json:"ad"`
		Dosya    string     `json:"dosya"`
		Bayt     int64      `json:"bayt"`
		Sha256   string     `json:"sha256"`
		Kutu     [4]float64 `json:"kutu"`
		Eyalet   string     `json:"eyalet,omitempty"`
		Tanim    string     `json:"tanim,omitempty"`
		Sehirler []string   `json:"sehirler,omitempty"`
	}
	var kayitlar []kayit
	b, s := yaz(filepath.Join(*cikti, ulke.temelDosya), "Afet Kasam – "+ulke.ad+" genel", temel, meta)
	fmt.Println("temel", b/1e6, "MB", len(temel), "karo", s[:8])
	var top int64
	for _, i := range illeri {
		dosya := ulke.onEk + i.Kod + ".pmtiles"
		b, s := yaz(filepath.Join(*cikti, dosya), "Afet Kasam – "+i.Ad, ilKaro[i.Kod], meta)
		var ku [4]float64
		for j, v := range i.kutu {
			ku[j] = math.Round(v*1e4) / 1e4
		}
		var sehirler []string
		for a := range i.sehir {
			sehirler = append(sehirler, a)
		}
		sort.Strings(sehirler)
		kayitlar = append(kayitlar, kayit{i.Kod, i.Ad, dosya, b, s, ku, i.eyalet, i.tanim, sehirler})
		top += b
	}
	katalog := map[string]interface{}{
		"surum": *surum, "veriTarihi": fmt.Sprint(meta["planetiler:osm:osmosisreplicationtime"])[:10], "iller": kayitlar}
	if *ulkeKodu != "tr" { // Türkiye geneli uygulamayla gelir; öbür ülkelerinki iner ve doğrulanır.
		katalog["temel"] = kayit{Kod: *ulkeKodu, Ad: ulke.ad, Dosya: ulke.temelDosya, Bayt: b, Sha256: s, Kutu: hepsi(illeri)}
	}
	j, _ := json.MarshalIndent(katalog, "", " ")
	kontrol(os.WriteFile(filepath.Join(*cikti, ulke.katalog), j, 0o644))
	sort.Slice(kayitlar, func(a, b int) bool { return kayitlar[a].Bayt > kayitlar[b].Bayt })
	for _, k := range kayitlar {
		fmt.Printf("%s %.1f  ", k.Ad, float64(k.Bayt)/1e6)
	}
	fmt.Println("\ntoplam", top/1e6, "MB")
}
