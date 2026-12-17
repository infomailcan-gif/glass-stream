import SwiftUI

/// Yesil / sari / kirmizi / gri YALNIZCA klinik durum anlamina gelir; vurgu rengi buz mavisidir.
enum HV {
  static let bg = Color(rgb: 0x0A0F14)
  static let surface = Color(rgb: 0x111920)
  static let raised = Color(rgb: 0x18232C)
  static let line = Color(rgb: 0x24323D)
  static let text = Color(rgb: 0xE8EEF2)
  static let mute = Color(rgb: 0x8FA2B0)
  static let accent = Color(rgb: 0x74C5FF)
  static let onAccent = Color(rgb: 0x06121C)
  static let green = Color(rgb: 0x4CD08A)
  static let yellow = Color(rgb: 0xF2C14E)
  static let red = Color(rgb: 0xFF7A70)
  static let gray = Color(rgb: 0x7C8A95)

  static func status(_ c: String) -> Color {
    switch c {
    case "green": return green
    case "red": return red
    case "yellow": return yellow
    default: return gray
    }
  }

  static func date(_ d: Date) -> String {
    d.formatted(.dateTime.day().month(.abbreviated).year().hour().minute().locale(Locale(identifier: "tr_TR")))
  }
}

extension Color {
  init(rgb: UInt32) {
    self.init(.sRGB, red: Double((rgb >> 16) & 0xFF) / 255, green: Double((rgb >> 8) & 0xFF) / 255, blue: Double(rgb & 0xFF) / 255)
  }
}

struct Card<Content: View>: View {
  var title: String?
  @ViewBuilder var content: Content

  var body: some View {
    VStack(alignment: .leading, spacing: 12) {
      if let title { Text(title).font(.headline).foregroundStyle(HV.text) }
      content
    }
    .padding(16)
    .frame(maxWidth: .infinity, alignment: .leading)
    .background(HV.surface, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
    .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).strokeBorder(HV.line))
  }
}

struct Dot: View {
  var on: Bool?
  var body: some View {
    Circle().fill(on == true ? HV.green : on == false ? HV.gray : HV.yellow).frame(width: 8, height: 8).accessibilityHidden(true)
  }
}

/// Durum satiri: nokta, ad, deger
struct StatusRow: View {
  var name: String
  var value: String
  var on: Bool?
  var body: some View {
    HStack(spacing: 10) {
      Dot(on: on)
      Text(name).foregroundStyle(HV.mute)
      Spacer(minLength: 12)
      Text(value).foregroundStyle(HV.text).monospacedDigit().multilineTextAlignment(.trailing)
    }
    .font(.subheadline)
    .accessibilityElement(children: .combine)
  }
}

struct Metric: View {
  var name: String
  var value: Double?
  var unit: String
  var device: Int?

  var body: some View {
    VStack(alignment: .leading, spacing: 2) {
      Text(name).font(.caption).foregroundStyle(HV.mute)
      HStack(alignment: .firstTextBaseline, spacing: 3) {
        Text(value.map { $0.rounded().tr } ?? "—").font(.title2.weight(.semibold)).monospacedDigit()
        if value != nil { Text(unit).font(.caption).foregroundStyle(HV.mute) }
      }
      .foregroundStyle(HV.text)
      Text(device.map { "Cihaz: \($0)" } ?? " ").font(.caption2).foregroundStyle(HV.mute)
    }
    .frame(maxWidth: .infinity, alignment: .leading)
    .padding(12)
    .background(HV.raised, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    .accessibilityElement(children: .combine)
  }
}

struct Chip: View {
  var text: String
  var color: Color
  var body: some View {
    Text(text).font(.caption.weight(.medium)).foregroundStyle(color)
      .padding(.horizontal, 9).padding(.vertical, 3)
      .overlay(Capsule().strokeBorder(color.opacity(0.7)))
  }
}

struct PrimaryButton: ButtonStyle {
  var tint = HV.accent
  func makeBody(configuration: Configuration) -> some View {
    configuration.label.font(.body.weight(.semibold)).foregroundStyle(HV.onAccent)
      .frame(maxWidth: .infinity, minHeight: 50)
      .background(tint.opacity(configuration.isPressed ? 0.75 : 1), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
  }
}

struct QuietButton: ButtonStyle {
  var tint = HV.text
  func makeBody(configuration: Configuration) -> some View {
    configuration.label.font(.subheadline.weight(.medium)).foregroundStyle(tint)
      .frame(maxWidth: .infinity, minHeight: 44).padding(.horizontal, 8)
      .background(HV.raised.opacity(configuration.isPressed ? 0.6 : 1), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
      .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous).strokeBorder(HV.line))
  }
}

struct Screen<Content: View>: View {
  var title: String
  @ViewBuilder var content: Content
  var body: some View {
    ScrollView {
      VStack(spacing: 14) { content }.padding(.horizontal, 16).padding(.top, 8).padding(.bottom, 90)
    }
    .background(HV.bg.ignoresSafeArea())
    .navigationTitle(title)
    .toolbarBackground(HV.bg, for: .navigationBar)
  }
}

/// Sunucudaki sifreli arsivden, sertifikasi sabitlenmis baglantiyla yuklenen goruntu
struct RecordImage: View {
  @Environment(AppModel.self) private var app
  let record: String
  var name = "original.jpg"
  var contentMode: ContentMode = .fit
  var maxPixel: CGFloat = 1600
  @State private var image: UIImage?
  @State private var failed = false

  private static let cache: NSCache<NSString, UIImage> = {
    let c = NSCache<NSString, UIImage>()
    c.countLimit = 60
    return c
  }()

  var body: some View {
    ZStack {
      if let image {
        Image(uiImage: image).resizable().aspectRatio(contentMode: contentMode)
      } else {
        Rectangle().fill(HV.raised)
        if failed { Image(systemName: "photo.badge.exclamationmark").foregroundStyle(HV.mute) } else { ProgressView().tint(HV.mute) }
      }
    }
    .task(id: record + name) {
      let key = "\(record)/\(name)/\(Int(maxPixel))" as NSString
      if let c = Self.cache.object(forKey: key) { image = c; return }
      guard let api = app.api, let d = try? await api.file(record, name), let full = UIImage(data: d) else { failed = true; return }
      let k = min(1, maxPixel / max(full.size.width, full.size.height))
      let small = k < 1 ? (await full.byPreparingThumbnail(ofSize: CGSize(width: full.size.width * k, height: full.size.height * k)) ?? full) : full
      Self.cache.setObject(small, forKey: key)
      image = small
    }
  }
}

/// Yakinlastirilabilir tam ekran fotograf
struct ZoomView: View {
  @Environment(\.dismiss) private var dismiss
  let record: String
  @State private var scale: CGFloat = 1
  @State private var base: CGFloat = 1
  @State private var offset: CGSize = .zero
  @State private var start: CGSize = .zero

  var body: some View {
    ZStack(alignment: .topTrailing) {
      Color.black.ignoresSafeArea()
      RecordImage(record: record, maxPixel: 4200)
        .scaleEffect(scale).offset(offset)
        .gesture(MagnificationGesture().onChanged { scale = min(8, max(1, base * $0)) }.onEnded { _ in base = scale; if scale == 1 { offset = .zero; start = .zero } })
        .simultaneousGesture(DragGesture().onChanged { offset = CGSize(width: start.width + $0.translation.width, height: start.height + $0.translation.height) }.onEnded { _ in start = offset })
        .onTapGesture(count: 2) {
          withAnimation(.easeOut(duration: 0.2)) {
            scale = scale > 1 ? 1 : 3
            base = scale
            offset = .zero
            start = .zero
          }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
      Button { dismiss() } label: { Image(systemName: "xmark.circle.fill").font(.title).foregroundStyle(.white.opacity(0.85)) }
        .padding().accessibilityLabel("Kapat")
    }
  }
}

struct ShareSheet: UIViewControllerRepresentable {
  let items: [Any]
  func makeUIViewController(context: Context) -> UIActivityViewController { UIActivityViewController(activityItems: items, applicationActivities: nil) }
  func updateUIViewController(_ c: UIActivityViewController, context: Context) {}
}
