import SwiftUI

/// NetSight: bilgi islem / siber guvenlik konsolu gorunumu.
/// Koyu arduvaz zemin, buz mavisi sinyal; durum renkleri anlam tasir
/// (yesil = dolu / saglam, kehribar = bos port / uyari, kirmizi = hata).
enum NS {
  static let bg = Color(hex: 0x0B1219)
  static let panel = Color(hex: 0x101A24)
  static let panelHi = Color(hex: 0x15222F)
  static let line = Color(hex: 0x1F3042)
  static let grid = Color(hex: 0x14212E)
  static let text = Color(hex: 0xD8E4EF)
  static let muted = Color(hex: 0x7C90A4)
  static let ice = Color(hex: 0x7FE7FF)
  static let ok = Color(hex: 0x3EE0A1)
  static let warn = Color(hex: 0xFFB547)
  static let alert = Color(hex: 0xFF5A6E)
  static let cable = Color(hex: 0xA99BFF)

  /// Olcum, etiket ve sayilar icin terminal yazisi
  static func mono(_ size: CGFloat, _ weight: Font.Weight = .regular) -> Font {
    .system(size: size, weight: weight, design: .monospaced)
  }

  /// Kutu etiketine gore renk (PC'den gelen nesne adlari)
  static func color(for label: String) -> Color {
    let l = label.lowercased()
    if l.contains("boş port") || l.contains("bos port") || l.contains("empty") || l.contains("boş yuva") { return warn }
    if l.contains("dolu port") || l.contains("connected") { return ok }
    if l.contains("kablo") || l.contains("fiber") { return cable }
    if l.contains("su sızıntısı") || l.contains("duman") || l.contains("yangın") { return alert }
    if l.contains("kabinet") { return muted }
    return ice
  }

  /// Sayaclar icin kategori
  enum Kind { case device, empty, used, cable, other }
  static func kind(of label: String) -> Kind {
    let l = label.lowercased()
    if l.contains("boş port") || l.contains("empty") { return .empty }
    if l.contains("dolu port") || l.contains("connected") { return .used }
    if l.contains("kablo") || l.contains("fiber") { return .cable }
    let devices = ["switch", "router", "firewall", "patch", "sunucu", "server", "ups", "pdu", "modem",
                   "access point", "depolama", "gateway", "rack cihaz"]
    if devices.contains(where: { l.contains($0) }) { return .device }
    return .other
  }
}

/// Ince cizgili konsol paneli; baslik terminal yazisiyla
struct NSPanel<Content: View>: View {
  var title: String?
  var trailing: String?
  @ViewBuilder var content: Content

  var body: some View {
    VStack(alignment: .leading, spacing: 12) {
      if title != nil || trailing != nil {
        HStack {
          if let title { Text(title).font(NS.mono(11, .semibold)).foregroundStyle(NS.muted) }
          Spacer()
          if let trailing { Text(trailing).font(NS.mono(11)).foregroundStyle(NS.muted) }
        }
      }
      content
    }
    .padding(14)
    .frame(maxWidth: .infinity, alignment: .leading)
    .background(NS.panel, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).stroke(NS.line, lineWidth: 1))
  }
}

/// Durum gostergesi: nokta + kisa etiket. Canliyken nokta hafifce nabiz atar.
struct NSStatus: View {
  var on: Bool
  var label: String
  var value: String? = nil
  @Environment(\.accessibilityReduceMotion) private var reduceMotion
  @State private var pulse = false

  var body: some View {
    HStack(spacing: 6) {
      ZStack {
        if on && !reduceMotion {
          Circle().stroke(NS.ok.opacity(0.5), lineWidth: 1)
            .frame(width: 12, height: 12)
            .scaleEffect(pulse ? 1.6 : 0.8)
            .opacity(pulse ? 0 : 1)
        }
        Circle().fill(on ? NS.ok : NS.line).frame(width: 6, height: 6)
      }
      .frame(width: 12, height: 12)
      Text(label).font(NS.mono(10, .semibold)).foregroundStyle(on ? NS.text : NS.muted)
      if let value { Text(value).font(NS.mono(10)).foregroundStyle(NS.muted) }
    }
    .onAppear {
      guard !reduceMotion else { return }
      withAnimation(.easeOut(duration: 1.6).repeatForever(autoreverses: false)) { pulse = true }
    }
  }
}

/// Zemin: cok soluk teknik izgara (sabit, hareketsiz)
struct NSGrid: View {
  var body: some View {
    Canvas { ctx, size in
      let step: CGFloat = 28
      var p = Path()
      var x: CGFloat = 0
      while x <= size.width { p.move(to: CGPoint(x: x, y: 0)); p.addLine(to: CGPoint(x: x, y: size.height)); x += step }
      var y: CGFloat = 0
      while y <= size.height { p.move(to: CGPoint(x: 0, y: y)); p.addLine(to: CGPoint(x: size.width, y: y)); y += step }
      ctx.stroke(p, with: .color(NS.grid.opacity(0.55)), lineWidth: 0.5)
    }
    .ignoresSafeArea()
    .allowsHitTesting(false)
  }
}

/// Buyuk birincil dugme (Tara gibi)
struct NSButton: View {
  var title: String
  var icon: String
  var color: Color = NS.ice
  var busy = false
  var action: () -> Void
  @Environment(\.accessibilityReduceMotion) private var reduceMotion
  @State private var spin = false

  var body: some View {
    Button(action: action) {
      HStack(spacing: 10) {
        if busy {
          Circle().trim(from: 0, to: 0.3)
            .stroke(NS.bg, style: StrokeStyle(lineWidth: 2.5, lineCap: .round))
            .frame(width: 16, height: 16)
            .rotationEffect(.degrees(spin ? 360 : 0))
            .onAppear {
              guard !reduceMotion else { return }
              withAnimation(.linear(duration: 0.9).repeatForever(autoreverses: false)) { spin = true }
            }
        } else {
          Image(systemName: icon).font(.system(size: 15, weight: .bold))
        }
        Text(title).font(NS.mono(14, .bold))
      }
      .foregroundStyle(NS.bg)
      .frame(maxWidth: .infinity)
      .padding(.vertical, 14)
      .background(color, in: RoundedRectangle(cornerRadius: 9, style: .continuous))
    }
    .buttonStyle(.plain)
  }
}

/// Ikincil dugme: cerceveli
struct NSGhostButton: View {
  var title: String
  var icon: String
  var color: Color = NS.ice
  var action: () -> Void

  var body: some View {
    Button(action: action) {
      HStack(spacing: 8) {
        Image(systemName: icon).font(.system(size: 13, weight: .semibold))
        Text(title).font(NS.mono(12, .semibold))
      }
      .foregroundStyle(color)
      .frame(maxWidth: .infinity)
      .padding(.vertical, 11)
      .overlay(RoundedRectangle(cornerRadius: 9, style: .continuous).stroke(color.opacity(0.6), lineWidth: 1))
    }
    .buttonStyle(.plain)
  }
}

/// Sayi karosu: buyuk rakam + kisa etiket
struct NSCounter: View {
  var value: Int
  var label: String
  var color: Color

  var body: some View {
    VStack(alignment: .leading, spacing: 4) {
      Text("\(value)")
        .font(NS.mono(22, .bold))
        .foregroundStyle(value > 0 ? color : NS.muted)
        .contentTransition(.numericText())
      Text(label).font(NS.mono(9, .semibold)).foregroundStyle(NS.muted)
    }
    .frame(maxWidth: .infinity, alignment: .leading)
    .padding(.horizontal, 10).padding(.vertical, 9)
    .background(NS.panel, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
    .overlay(alignment: .leading) {
      Rectangle().fill(value > 0 ? color : NS.line).frame(width: 2).padding(.vertical, 8)
    }
    .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous).stroke(NS.line, lineWidth: 1))
    .animation(.easeOut(duration: 0.2), value: value)
  }
}

/// Saat / tarih bicimleri
enum NSFormat {
  static func time(_ t: Double) -> String {
    let f = DateFormatter()
    f.locale = Locale(identifier: "tr_TR")
    f.dateFormat = Calendar.current.isDateInToday(Date(timeIntervalSince1970: t)) ? "HH:mm" : "d MMM HH:mm"
    return f.string(from: Date(timeIntervalSince1970: t))
  }
}

/// PC'deki foto (rapor / QR); yuklenirken izgara
struct NSRemoteImage: View {
  var url: URL?
  var body: some View {
    AsyncImage(url: url) { phase in
      if let img = phase.image {
        img.resizable().scaledToFill()
      } else {
        ZStack {
          NS.panelHi
          Image(systemName: "photo").foregroundStyle(NS.line)
        }
      }
    }
  }
}

/// Rapor metni: "Baslik:" satirlari terminal yazisiyla vurgulanir, maddeler normal yazi
struct NSReportText: View {
  var text: String
  var streaming = false
  @State private var blink = false

  var body: some View {
    VStack(alignment: .leading, spacing: 6) {
      ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
        if line.isHeader {
          Text(line.text.uppercased())
            .font(NS.mono(11, .bold)).foregroundStyle(NS.ice)
            .padding(.top, 6)
        } else {
          Text(line.text).font(.system(size: 14)).foregroundStyle(NS.text)
            .fixedSize(horizontal: false, vertical: true)
        }
      }
      if streaming {
        Rectangle().fill(NS.ice).frame(width: 8, height: 14).opacity(blink ? 0 : 1)
          .onAppear { withAnimation(.easeInOut(duration: 0.5).repeatForever()) { blink = true } }
      }
    }
  }

  private struct Line { let text: String; let isHeader: Bool }

  private var lines: [Line] {
    text.split(separator: "\n", omittingEmptySubsequences: true).map { raw in
      let s = raw.trimmingCharacters(in: .whitespaces)
      // "Portlar:" gibi kisa basliklar (madde degil, iki noktayla biter ya da "Baslik: ..." ile baslar)
      if !s.hasPrefix("-"), let i = s.firstIndex(of: ":"), s.distance(from: s.startIndex, to: i) <= 26 {
        let head = String(s[..<i])
        let rest = s[s.index(after: i)...].trimmingCharacters(in: .whitespaces)
        if !head.contains(" ") || head.split(separator: " ").count <= 3 {
          return rest.isEmpty ? Line(text: head, isHeader: true) : Line(text: head + " — " + rest, isHeader: false)
        }
      }
      return Line(text: s, isHeader: false)
    }
  }
}
