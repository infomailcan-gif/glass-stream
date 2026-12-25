import SwiftUI

// Vizit: sunucunun hv_visit mesaji ve ekran katmani. Hesap sunucudadir; burada yalnizca GELEN deger gosterilir.

struct VisitReading: Decodable, Equatable {
  var value: Double?
  var level: String
  var reason: String?
  var quality: Double
  var confidence: Double
  var last_valid: Double?
  var age_s: Double?
  var wave: [Double]

  var color: Color { value == nil ? HV.mute : level == "valid" ? HV.green : HV.yellow }
  var status: String {
    let why = reason.map { VisitReading.why[$0] ?? $0 }
    if value == nil { return "Yetersiz" + (why.map { " · \($0)" } ?? "") }
    return level == "valid" ? "Geçerli kamera tahmini" : (level == "low" ? "En yakın tahmin, düşük güven" : "Ön tahmin, kesin değil") + (why.map { " · \($0)" } ?? "")
  }
  static let why = [
    "kisa": "sinyal toplanıyor", "kesintili": "görüntü kesik kesik", "hareket": "hareket fazla", "adim": "adım ritmiyle çakışıyor", "zayif_sinyal": "sinyal zayıf",
    "sure": "ölçüm sürüyor", "uyumsuz": "yöntemler uyuşmuyor", "model_uyumsuz": "model doğrulamadı", "yuz_yok": "yüz görünmüyor", "uzak": "yüz çok uzak",
    "isik": "ışık yetersiz", "govde_yok": "gövde görünmüyor", "az_dongu": "yeterli nefes görülmedi",
  ]
}

struct VisitPerson: Decodable, Equatable, Identifiable {
  var id: Int
  var box: [Double]
  var focus: Bool
  var face: [Double]?
  var landmarks: [[Double]]
  var skin: [[[Double]]]
  var torso: [[Double]]
  var hr: VisitReading
  var rr: VisitReading
}

struct VisitMonitorValue: Decodable, Equatable {
  var value: Double
  var age_s: Double
  var confirmed: Bool
}

struct VisitMonitor: Decodable, Equatable {
  var screen: Int
  var box: [Double]?
  var values: [String: VisitMonitorValue]
}

struct VisitState: Decodable, Equatable {
  var people: [VisitPerson]
  var monitors: [VisitMonitor]
  var fps: Double
  var age_ms: Double?
  var device: String?
  var models: [String]
  var infer_ms: [String: Double?]
  var focused: VisitPerson? { people.first { $0.focus } }
}

/// Goruntunun ustune kutular, yuz noktalari, ten ve govde bolgeleri
struct VisitOverlay: View {
  let visit: VisitState
  var body: some View {
    Canvas { c, s in
      func rect(_ b: [Double]) -> CGRect {
        guard b.count == 4 else { return .zero }
        return CGRect(x: b[0] * s.width, y: b[1] * s.height, width: (b[2] - b[0]) * s.width, height: (b[3] - b[1]) * s.height)
      }
      for p in visit.people {
        c.stroke(Path(roundedRect: rect(p.box), cornerRadius: 6), with: .color(p.focus ? p.hr.color : HV.mute), lineWidth: p.focus ? 2.5 : 1)
        if let f = p.face { c.stroke(Path(rect(f)), with: .color(HV.text), lineWidth: 1) }
        for t in p.torso { c.stroke(Path(rect(t)), with: .color(.purple), style: StrokeStyle(lineWidth: 1, dash: [5, 4])) }
        for q in p.skin {
          var path = Path()
          path.addLines(q.filter { $0.count == 2 }.map { CGPoint(x: $0[0] * s.width, y: $0[1] * s.height) })
          c.fill(path, with: .color(HV.green.opacity(0.22)))
        }
        for q in p.landmarks where q.count == 2 { c.fill(Path(ellipseIn: CGRect(x: q[0] * s.width - 0.8, y: q[1] * s.height - 0.8, width: 1.6, height: 1.6)), with: .color(HV.text)) }
        c.draw(Text("İz \(p.id)").font(.caption2.weight(.semibold)).foregroundStyle(p.focus ? p.hr.color : HV.mute), at: CGPoint(x: rect(p.box).minX + 4, y: rect(p.box).minY + 4), anchor: .topLeading)
      }
      for m in visit.monitors { if let b = m.box { c.stroke(Path(rect(b)), with: .color(HV.accent), lineWidth: 2.5) } }
    }
    .allowsHitTesting(false)
  }
}

struct VisitWave: View {
  let points: [Double]
  let color: Color
  var body: some View {
    Canvas { c, s in
      guard points.count > 1 else { return }
      var p = Path()
      p.addLines(points.enumerated().map { CGPoint(x: Double($0.offset) / Double(points.count - 1) * s.width, y: s.height * (0.5 - 0.4 * max(-1.2, min(1.2, $0.element)))) })
      c.stroke(p, with: .color(color), lineWidth: 1.6)
    }
    .frame(height: points.isEmpty ? 0 : 36)
    .accessibilityHidden(true)
  }
}

struct VisitCard: View {
  @Environment(AppModel.self) private var app
  private static let names: [(String, String, String)] = [
    ("hr", "Kalp hızı", "/dk"), ("spo2", "SpO2", "%"), ("rr", "Solunum", "/dk"), ("sys", "Sistolik", "mmHg"), ("dia", "Diyastolik", "mmHg"), ("map", "Ortalama basınç", "mmHg"),
    ("temp", "Sıcaklık", "°C"), ("etco2", "EtCO2", "mmHg"),
  ]

  var body: some View {
    Card(title: "Vizit") {
      if let p = app.visit?.focused {
        reading("Nabız (kamera)", p.hr)
        reading("Solunum (kamera)", p.rr)
      } else {
        Text(app.visit == nil ? "Nabız ölçümü hazırlanıyor" : "Görüntüde kişi yok").font(.subheadline).foregroundStyle(HV.mute)
      }
      ForEach(app.visit?.monitors ?? [], id: \.screen) { m in
        Text("Monitörden okunan · hastaya atanmadı").font(.subheadline.weight(.semibold)).foregroundStyle(HV.accent)
        ForEach(Self.names, id: \.0) { k, n, u in
          if let v = m.values[k] { StatusRow(name: n, value: "\(v.value.tr) \(u)" + (v.confirmed ? " · \(Int(v.age_s)) sn önce" : " · doğrulanıyor"), on: v.confirmed) }
        }
      }
      if let v = app.visit {
        StatusRow(name: "İşlenen", value: "\(v.fps.tr) kare/sn · \(Int(v.age_ms ?? 0)) ms", on: v.fps > 0)
      }
      Text("Araştırma prototipi. Klinik doğrulaması yapılmadı, hasta monitörünün yerine geçmez. İz numarası hasta kimliği değildir.").font(.footnote).foregroundStyle(HV.mute)
    }
  }

  @ViewBuilder private func reading(_ name: String, _ e: VisitReading) -> some View {
    VStack(alignment: .leading, spacing: 3) {
      HStack(alignment: .firstTextBaseline) {
        Text(name).foregroundStyle(HV.mute)
        Spacer()
        Text(e.value.map { (e.level == "valid" ? "" : "~") + "\(Int($0.rounded())) /dk" } ?? "—").font(.title2.weight(.semibold).monospacedDigit()).foregroundStyle(e.color)
      }
      Text(e.status).font(.footnote).foregroundStyle(HV.mute)
      VisitWave(points: e.wave, color: e.color)
    }
  }
}
