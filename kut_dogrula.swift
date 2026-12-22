// Üretilen .kut dosyalarını Apple'ın kendi açıcısıyla dener: bütün bloklar açılıyor mu, maddeler sınırların içinde mi?
// swiftc -O kut_dogrula.swift -o kut_dogrula && ./kut_dogrula *.kut
import Foundation

for yol in CommandLine.arguments.dropFirst() {
    let v = try! NSData(contentsOfFile: yol, options: .mappedIfSafe)
    let p = v.bytes
    func u32(_ k: Int) -> Int { Int(p.loadUnaligned(fromByteOffset: k, as: UInt32.self)) }
    func u64(_ k: Int) -> Int { Int(p.loadUnaligned(fromByteOffset: k, as: UInt64.self)) }
    precondition(u32(0) == 0x5455_4B41 && u32(4) == 1 && u32(12) == 13, "başlık")
    func bolum(_ i: Int) -> (yer: Int, boy: Int) { (u64(16 + 16 * i), u64(24 + 16 * i)) }
    let madde = bolum(1), konum = bolum(7), blok = bolum(8), xz = u32(8) == 1
    var maddeler: [Int: [(Int, Int)]] = [:]
    for i in 0..<(madde.boy / 16) {
        let m = madde.yer + 16 * i
        maddeler[u32(m), default: []].append((u32(m + 4), u32(m + 8)))
    }
    let sayi = konum.boy / 8 - 1
    DispatchQueue.concurrentPerform(iterations: sayi) { b in
        let a = u64(konum.yer + 8 * b), s = u64(konum.yer + 8 * b + 8)
        let ham = NSData(bytes: p + blok.yer + a, length: s - a)
        let acik = xz ? try! ham.decompressed(using: .lzma) : ham
        for (yer, boy) in maddeler[b] ?? [] {
            precondition(yer + boy <= acik.length, "blok \(b)")
            precondition(String(data: acik.subdata(with: NSRange(location: yer, length: boy)), encoding: .utf8) != nil, "metin \(b)")
        }
    }
    print("\(yol): \(sayi) blok, \(madde.boy / 16) madde açıldı")
}
