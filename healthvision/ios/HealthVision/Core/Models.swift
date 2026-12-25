import Foundation

struct Quality: Codable, Equatable {
  let score: Double
  let sharpness: Double
  let glare: Double
  let reasons: [String]
}

struct LeadMeasure: Codable, Equatable {
  let r: Double
  let s: Double
  let st_j: Double
  let t: Double
  let beats: Int
}

struct Measures: Codable, Equatable {
  let hr: Double?
  let rr_ms: Double?
  let rr_cv: Double?
  let beats: Int
  let pr_ms: Double?
  let qrs_ms: Double?
  let qt_ms: Double?
  let qtc_bazett: Double?
  let qtc_fridericia: Double?
  let axis_deg: Double?
  let leads: [String: LeadMeasure]
  let quality: Double
}

struct Finding: Codable, Equatable, Identifiable {
  let key: String
  let name: String
  let reason: String?
  let score: Double?
  let experimental: Bool?
  let urgent: Bool?
  var id: String { key }
}

struct CrossNote: Codable, Equatable {
  let agree: Bool
  let text: String
}

struct DeviceReading: Codable, Equatable {
  let values: [String: Int]
  let statements: [String]
}

struct Calibration: Codable, Equatable {
  let speed: Double?
  let gain: Double?
  let source: String?
}

struct ECG: Codable, Equatable {
  let status: String
  let message: String?
  let calibration: Calibration
  let device: DeviceReading
  let leads: [String]
  let lead_count: Int
  let measures: Measures?
  let rhythm: String?
  let findings: [Finding]?
  let cross_check: [CrossNote]?
  let reliability: String?
}

struct LabDetail: Codable, Equatable {
  let about: String
  let status: String
  let causes: String?
}

struct LabResult: Codable, Equatable, Identifiable {
  let key: String
  let name: String
  let group: String
  let value: Double?
  let value_text: String
  let unit: String?
  let ref: String
  let flag: String
  let color: String
  let confidence: Double
  let raw: String
  let second_read: String?
  let user_verified: Bool
  let box: [Double]?
  let detail: LabDetail
  var id: String { key }

  var flagText: String {
    switch flag {
    case "in_range": return "Aralıkta"
    case "high": return "Yüksek"
    case "low": return "Düşük"
    case "needs_review": return "Doğrula"
    case "unreadable": return "Okunamadı"
    default: return "Referans yok"
    }
  }
}

struct Lab: Codable, Equatable {
  let results: [LabResult]
  let unmapped: [String]
  let subtype: String
  let sample_date: String?
  let ocr_confidence: Double
  let warnings: [String]
}

struct ExplanationSection: Codable, Equatable {
  let title: String
  let text: String?
  let items: [String]?
}

struct Explanation: Codable, Equatable {
  let summary: String
  let sections: [ExplanationSection]
  let disclaimer: String
}

struct Record: Codable, Equatable, Identifiable {
  let id: String
  let kind: String  // ecg | lab | document
  let subtype: String?
  let created: Double
  let status: String
  let archived: Bool
  let source: String?
  let quality: Quality?
  let quality_label: String?
  let model: String?
  let explanation: Explanation?
  let ecg: ECG?
  let lab: Lab?
  let error: String?
  let analysis_ms: Int?
  let user_verified: Bool?
  let physician_verified: Bool?
  let physician_note: String?
  let files: [String]?

  var date: Date { Date(timeIntervalSince1970: created) }
  var title: String { subtype ?? (kind == "ecg" ? "EKG" : kind == "lab" ? "Tahlil" : "Sağlık belgesi") }
  var icon: String { kind == "ecg" ? "waveform.path.ecg" : kind == "lab" ? "testtube.2" : "doc.text" }
  var sourceText: String {
    switch source {
    case "dat_photo": return "Gözlük fotoğrafı"
    case "video_frame": return "Video karesi (yüksek çözünürlüklü fotoğraf alınamadı)"
    default: return "Elle yüklendi"
    }
  }
}

struct CompareRow: Codable, Identifiable {
  let key: String
  let name: String
  let unit: String?
  let previous: Double
  let current: Double
  let delta: Double
  let pct: Double?
  let verified: Bool
  var id: String { key }
}

struct Comparison: Codable {
  let previous: String?
  let previous_date: String?
  let rows: [CompareRow]
  let message: String?
}

struct TrendPoint: Codable, Identifiable {
  let record: String
  let date: String
  let value: Double
  let unit: String?
  let flag: String
  let verified: Bool
  var id: String { record }
  /// "2026-06-25T08:15" veya "2026-06-25"
  var day: Date {
    let f = DateFormatter()
    f.locale = Locale(identifier: "en_US_POSIX")
    for p in ["yyyy-MM-dd'T'HH:mm", "yyyy-MM-dd"] {
      f.dateFormat = p
      if let d = f.date(from: date) { return d }
    }
    return .distantPast
  }
}

/// Canli tarama durumu (hv_live)
struct LiveState: Equatable {
  var state = "searching"
  var cls: String?
  var conf: Double = 0
  var box: [Double]?
  var quality: Double?
  var detectMs: Double = 0
  var frameAgeMs: Double = 0
  var fpsIn: Double = 0
  var fpsAI: Double = 0
  var hint: String?  // "glare": ekran yayinda patlak; "weak": zayif EKG izi (sunucu fotografla yoklar)

  var title: String {
    switch state {
    case "stabilizing": return "Belge sabitleniyor"
    case "low_quality": return "Görüntü kalitesi yetersiz"
    case "capturing": return hint == nil ? "Fotoğraf çekiliyor" : "Fotoğrafla bakılıyor"
    case "analyzing": return "Analiz ediliyor"
    case "done": return "Bu belge kaydedildi"
    default: return hint == "glare" ? "Parlak ekran görüldü" : hint == "weak" ? "Zayıf EKG izi görüldü" : "Sağlık belgesi aranıyor"
    }
  }
  var clsText: String? { cls.map { $0 == "ecg" ? "EKG" : $0 == "lab" ? "Tahlil" : "Belge" } }
}

extension Double {
  /// Turkce ondalik virgul, gereksiz sifir yok
  var tr: String {
    let f = NumberFormatter()
    f.locale = Locale(identifier: "tr_TR")
    f.numberStyle = .decimal
    f.usesGroupingSeparator = false
    f.maximumFractionDigits = 3
    return f.string(from: NSNumber(value: self)) ?? "\(self)"
  }
}
