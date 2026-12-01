import SwiftUI

/// Canli tarama: gozluk goruntusu + PC'nin buldugu cihaz / port kutulari,
/// anlik sayaclar ve "Tara" (Claude ile ayrintili cihaz raporu, fotografli).
struct NSScanView: View {
  var model: BridgeModel
  var isActive: Bool

  private var streaming: Bool { model.isRunning && model.preview != nil }
  private var analyzing: Bool {
    if let c = model.itCurrent, !c.done { return true }
    return false
  }

  var body: some View {
    ZStack {
      NS.bg.ignoresSafeArea()
      NSGrid()
      ScrollView {
        VStack(spacing: 12) {
          header
          viewport
          counters
          if let c = model.itCurrent, c.kind == "hw" {
            currentCard(c)
          }
          actions
        }
        .padding(.horizontal, 16)
        .padding(.bottom, 20)
      }
    }
    .onAppear { model.liveActive = isActive }
    .onChange(of: isActive) { _, on in model.liveActive = on }
  }

  // MARK: Ust bilgi

  private var header: some View {
    HStack(alignment: .center) {
      Text("NETSIGHT").font(NS.mono(16, .heavy)).tracking(3).foregroundStyle(NS.ice)
      Spacer()
      HStack(spacing: 12) {
        NSStatus(on: model.hasDevice && model.isRunning, label: "GÖZLÜK")
        NSStatus(on: model.socketConnected, label: "PC")
        NSStatus(on: model.aiOn == true, label: "YZ",
                 value: model.aiOn == true ? model.analysisLatency.map { "\($0)ms" } : nil)
      }
    }
    .padding(.top, 8)
  }

  // MARK: Goruntu

  private var viewport: some View {
    ZStack {
      RoundedRectangle(cornerRadius: 12, style: .continuous).fill(NS.panel)
      if let img = model.preview, model.isRunning {
        Image(uiImage: img)
          .resizable()
          .scaledToFit()
          .overlay { NSBoxesLayer(boxes: model.aiOn == true ? model.detBoxes : []) }
          .overlay { NSScanline() }
          .overlay(alignment: .topLeading) { hud }
          .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
      } else {
        idle
      }
      NSReticleCorners().padding(6)
    }
    .aspectRatio(9.0 / 16.0, contentMode: .fit)
    .frame(maxWidth: .infinity)
  }

  private var hud: some View {
    VStack(alignment: .leading, spacing: 2) {
      Text("\(model.sentFPS) KARE/SN").font(NS.mono(9, .semibold))
      if let ms = model.analysisLatency, model.aiOn == true { Text("ANALİZ \(ms) MS").font(NS.mono(9)) }
    }
    .foregroundStyle(NS.ice.opacity(0.85))
    .padding(6)
    .background(NS.bg.opacity(0.55), in: RoundedRectangle(cornerRadius: 4))
    .padding(10)
  }

  private var idle: some View {
    VStack(spacing: 14) {
      Image(systemName: "dot.radiowaves.left.and.right")
        .font(.system(size: 34, weight: .light)).foregroundStyle(NS.muted)
      Text(model.isRunning ? "Gözlük görüntüsü bekleniyor" : "Yayın kapalı")
        .font(NS.mono(13, .semibold)).foregroundStyle(NS.text)
      Text(model.isRegistered
           ? "Taramaya başlamak için gözlük yayınını aç."
           : "Önce Sistem sekmesinden gözlüğü kaydet.")
        .font(.system(size: 13)).foregroundStyle(NS.muted).multilineTextAlignment(.center)
      if model.isRegistered {
        Button { model.isRunning ? model.stop() : model.start() } label: {
          Text(model.isRunning ? "YAYINI DURDUR" : "YAYINI BAŞLAT")
            .font(NS.mono(12, .bold)).foregroundStyle(NS.bg)
            .padding(.horizontal, 18).padding(.vertical, 10)
            .background(NS.ice, in: RoundedRectangle(cornerRadius: 8))
        }
        .buttonStyle(.plain)
      }
    }
    .padding(24)
  }

  // MARK: Sayaclar

  private var counters: some View {
    var device = 0, empty = 0, used = 0, cable = 0
    for (name, n) in model.objectCounts {
      switch NS.kind(of: name) {
      case .device: device += n
      case .empty: empty += n
      case .used: used += n
      case .cable: cable += n
      case .other: break
      }
    }
    return VStack(spacing: 8) {
      HStack(spacing: 8) {
        NSCounter(value: device, label: "CİHAZ", color: NS.ice)
        NSCounter(value: used, label: "DOLU PORT", color: NS.ok)
        NSCounter(value: empty, label: "BOŞ PORT", color: NS.warn)
        NSCounter(value: cable, label: "KABLO", color: NS.cable)
      }
      if !model.objectCounts.isEmpty {
        ScrollView(.horizontal, showsIndicators: false) {
          HStack(spacing: 6) {
            ForEach(model.objectCounts.sorted { $0.value > $1.value }, id: \.key) { item in
              HStack(spacing: 5) {
                Circle().fill(NS.color(for: item.key)).frame(width: 5, height: 5)
                Text("\(item.key) ×\(item.value)").font(NS.mono(10)).foregroundStyle(NS.text)
              }
              .padding(.horizontal, 8).padding(.vertical, 5)
              .overlay(Capsule().stroke(NS.line, lineWidth: 1))
            }
          }
        }
      }
    }
  }

  // MARK: Suren analiz

  private func currentCard(_ c: BridgeModel.ITRecord) -> some View {
    NSPanel(title: c.done ? "SON TARAMA" : "ANALİZ SÜRÜYOR",
            trailing: c.seconds.map { String(format: "%.1f sn", $0) }) {
      HStack(alignment: .top, spacing: 12) {
        NSRemoteImage(url: model.httpURL(c.image))
          .frame(width: 72, height: 96)
          .clipShape(RoundedRectangle(cornerRadius: 6))
          .overlay(RoundedRectangle(cornerRadius: 6).stroke(NS.line, lineWidth: 1))
        VStack(alignment: .leading, spacing: 6) {
          Text(c.summary.isEmpty ? "Cihaz inceleniyor…" : c.summary)
            .font(.system(size: 14, weight: .semibold)).foregroundStyle(NS.text)
            .fixedSize(horizontal: false, vertical: true)
          if let qr = c.qr { Text("QR: \(qr)").font(NS.mono(10)).foregroundStyle(NS.muted) }
          if c.done {
            Text("Ayrıntı Raporlar sekmesinde.").font(NS.mono(10)).foregroundStyle(NS.muted)
          }
        }
      }
    }
  }

  // MARK: Dugmeler

  private var actions: some View {
    VStack(spacing: 10) {
      NSButton(title: analyzing ? "ANALİZ EDİLİYOR" : "CİHAZI TARA", icon: "scope", busy: analyzing) {
        Task { await model.sendITScan() }
      }
      .disabled(!model.socketConnected || analyzing)
      .opacity(model.socketConnected ? 1 : 0.5)

      HStack(spacing: 10) {
        NSGhostButton(title: model.aiOn == true ? "KUTULAR AÇIK" : "KUTULAR KAPALI",
                      icon: model.aiOn == true ? "square.dashed.inset.filled" : "square.dashed",
                      color: model.aiOn == true ? NS.ice : NS.muted) { model.toggleAI() }
        NSGhostButton(title: model.itAuto ? "OTOMATİK: AÇIK" : "OTOMATİK: KAPALI",
                      icon: "wand.and.rays",
                      color: model.itAuto ? NS.ok : NS.muted) { model.setITAuto(!model.itAuto) }
      }
      Text("Cihaz taraması fotoğraf çeker ve Claude ile marka, port, ışık ve kablolamayı raporlar. Otomatik açıkken cihaza 1 saniye sabit bakmak yeter.")
        .font(.system(size: 12)).foregroundStyle(NS.muted)
        .frame(maxWidth: .infinity, alignment: .leading)
    }
  }
}

/// Kutular: kose parantezli kilitlenme cercevesi + terminal etiketi
struct NSBoxesLayer: View {
  var boxes: [BridgeModel.DetBox]

  var body: some View {
    Canvas { ctx, size in
      for b in boxes {
        let r = CGRect(x: b.x1 * size.width, y: b.y1 * size.height,
                       width: (b.x2 - b.x1) * size.width, height: (b.y2 - b.y1) * size.height)
        guard r.width > 2, r.height > 2 else { continue }
        let color = NS.color(for: b.label)
        // ince tam cerceve
        ctx.stroke(Path(r), with: .color(color.opacity(0.35)), lineWidth: 0.8)
        // kose parantezleri
        let k = min(14, min(r.width, r.height) * 0.3)
        var p = Path()
        p.move(to: CGPoint(x: r.minX, y: r.minY + k)); p.addLine(to: CGPoint(x: r.minX, y: r.minY)); p.addLine(to: CGPoint(x: r.minX + k, y: r.minY))
        p.move(to: CGPoint(x: r.maxX - k, y: r.minY)); p.addLine(to: CGPoint(x: r.maxX, y: r.minY)); p.addLine(to: CGPoint(x: r.maxX, y: r.minY + k))
        p.move(to: CGPoint(x: r.maxX, y: r.maxY - k)); p.addLine(to: CGPoint(x: r.maxX, y: r.maxY)); p.addLine(to: CGPoint(x: r.maxX - k, y: r.maxY))
        p.move(to: CGPoint(x: r.minX + k, y: r.maxY)); p.addLine(to: CGPoint(x: r.minX, y: r.maxY)); p.addLine(to: CGPoint(x: r.minX, y: r.maxY - k))
        ctx.stroke(p, with: .color(color), style: StrokeStyle(lineWidth: 2, lineCap: .square))
        // etiket
        let text = Text(b.label.uppercased()).font(NS.mono(9, .bold)).foregroundColor(NS.bg)
        let resolved = ctx.resolve(text)
        let ts = resolved.measure(in: size)
        let tag = CGRect(x: r.minX, y: max(0, r.minY - ts.height - 5), width: ts.width + 8, height: ts.height + 3)
        ctx.fill(Path(tag), with: .color(color))
        ctx.draw(resolved, at: CGPoint(x: tag.minX + 4, y: tag.minY + 1.5), anchor: .topLeading)
      }
    }
    .allowsHitTesting(false)
  }
}

/// Goruntu uzerinde yukaridan asagi gezen tarama cizgisi (hareket azaltilmissa yok)
struct NSScanline: View {
  @Environment(\.accessibilityReduceMotion) private var reduceMotion

  var body: some View {
    if reduceMotion {
      Color.clear
    } else {
      TimelineView(.animation) { tl in
        GeometryReader { g in
          let period = 2.8
          let t = tl.date.timeIntervalSinceReferenceDate.truncatingRemainder(dividingBy: period) / period
          let y = g.size.height * t
          ZStack(alignment: .top) {
            LinearGradient(colors: [NS.ice.opacity(0), NS.ice.opacity(0.10)], startPoint: .top, endPoint: .bottom)
              .frame(height: 70)
              .offset(y: y - 70)
            Rectangle().fill(NS.ice.opacity(0.55)).frame(height: 1).offset(y: y)
          }
          .frame(width: g.size.width, height: g.size.height, alignment: .top)
        }
      }
      .allowsHitTesting(false)
    }
  }
}

/// Goruntu cercevesinin koselerinde vizor isaretleri
struct NSReticleCorners: View {
  var body: some View {
    GeometryReader { g in
      let l: CGFloat = 18
      let w = g.size.width, h = g.size.height
      Path { p in
        p.move(to: CGPoint(x: 0, y: l)); p.addLine(to: .zero); p.addLine(to: CGPoint(x: l, y: 0))
        p.move(to: CGPoint(x: w - l, y: 0)); p.addLine(to: CGPoint(x: w, y: 0)); p.addLine(to: CGPoint(x: w, y: l))
        p.move(to: CGPoint(x: 0, y: h - l)); p.addLine(to: CGPoint(x: 0, y: h)); p.addLine(to: CGPoint(x: l, y: h))
        p.move(to: CGPoint(x: w - l, y: h)); p.addLine(to: CGPoint(x: w, y: h)); p.addLine(to: CGPoint(x: w, y: h - l))
      }
      .stroke(NS.ice.opacity(0.7), style: StrokeStyle(lineWidth: 1.5, lineCap: .square))
    }
    .allowsHitTesting(false)
  }
}
