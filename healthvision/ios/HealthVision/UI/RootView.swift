import SwiftUI

enum HVTab: Hashable { case dashboard, scan, ecg, labs, archive }

struct RootView: View {
  @Environment(AppModel.self) private var app
  @State private var tab = HVTab.dashboard

  init() {
    let a = UITabBarAppearance()
    a.configureWithOpaqueBackground()
    a.backgroundColor = UIColor(HV.surface)
    UITabBar.appearance().standardAppearance = a
    UITabBar.appearance().scrollEdgeAppearance = a
  }

  var body: some View {
    @Bindable var app = app
    TabView(selection: $tab) {
      page { DashboardView(tab: $tab) }.tabItem { Label("Panel", systemImage: "square.grid.2x2") }.tag(HVTab.dashboard)
      page { ScanView() }.tabItem { Label("Canlı Tarama", systemImage: "viewfinder") }.tag(HVTab.scan)
      page { RecordsView(kind: "ecg") }.tabItem { Label("EKG", systemImage: "waveform.path.ecg") }.tag(HVTab.ecg)
      page { RecordsView(kind: "lab") }.tabItem { Label("Tahliller", systemImage: "testtube.2") }.tag(HVTab.labs)
      page { HistoryView() }.tabItem { Label("Geçmiş", systemImage: "archivebox") }.tag(HVTab.archive)
    }
    .tint(HV.accent)
    .preferredColorScheme(.dark)
    .overlay(alignment: .top) { BannerView() }
    .sheet(isPresented: Binding(get: { app.assistantOpen }, set: { if !$0 { app.closeAssistant() } })) { AssistantView() }
    .sheet(item: $app.opened) { r in NavigationStack { RecordDetailView(id: r.id, closable: true) }.preferredColorScheme(.dark) }
    .alert("HealthVision", isPresented: Binding(get: { app.alert != nil }, set: { if !$0 { app.alert = nil } })) {
      Button("Tamam", role: .cancel) {}
    } message: { Text(app.alert ?? "") }
    .alert("Sesli bildirim okunamıyor", isPresented: Binding(get: { app.speaker.askSpeaker }, set: { app.speaker.askSpeaker = $0 })) {
      Button("Hoparlörden oku") { app.speaker.allowSpeakerNow() }
      Button("Hayır", role: .cancel) {}
    } message: {
      Text("Gözlük ya da kulaklık ses çıkışı olarak bağlı değil (şu an: \(app.audio.outputName)). Sonuçlar telefon hoparlöründen okunsun mu? Çevredekiler duyabilir. Ayarlar > Ses bölümünden kapatabilirsiniz.")
    }
  }

  /// Her ekranda alt kisimda PROMPT VER dugmesi
  private func page<V: View>(@ViewBuilder _ v: () -> V) -> some View {
    NavigationStack { v() }
      .safeAreaInset(edge: .bottom) { PromptButton().padding(.horizontal, 16).padding(.vertical, 8).background(HV.bg.opacity(0.94)) }
  }
}

struct PromptButton: View {
  @Environment(AppModel.self) private var app
  var body: some View {
    Button { app.openAssistant() } label: { Label("PROMPT VER", systemImage: "mic.fill").font(.headline) }
      .buttonStyle(PrimaryButton())
      .accessibilityHint("Sesli asistanı açar")
  }
}

struct BannerView: View {
  @Environment(AppModel.self) private var app
  var body: some View {
    if let b = app.speaker.banner {
      HStack(alignment: .top, spacing: 10) {
        Image(systemName: b.attention ? "exclamationmark.triangle.fill" : b.muted ? "speaker.slash.fill" : "speaker.wave.2.fill")
          .foregroundStyle(b.attention ? HV.yellow : HV.accent)
        Text(b.text).font(.subheadline).foregroundStyle(HV.text).fixedSize(horizontal: false, vertical: true)
        Spacer(minLength: 0)
      }
      .padding(14)
      .background(HV.raised, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
      .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).strokeBorder(b.attention ? HV.yellow.opacity(0.6) : HV.line))
      .padding(.horizontal, 12)
      .onTapGesture { app.speaker.banner = nil }
      .transition(.move(edge: .top).combined(with: .opacity))
      .animation(.easeOut(duration: 0.2), value: b)
    }
  }
}

// MARK: - Panel

struct DashboardView: View {
  @Environment(AppModel.self) private var app
  @Binding var tab: HVTab

  var body: some View {
    Screen(title: "HealthVision") {
      Card {
        HStack(alignment: .top) {
          VStack(alignment: .leading, spacing: 4) {
            Text(app.scanning ? "Tarama açık" : "Tarama kapalı").font(.title3.weight(.semibold))
            Text(app.scanning ? (app.visiting ? "Vizit: nabız ölçülüyor, EKG taraması kapalı" : app.phase ?? app.live.title) : "Başlattıktan sonra belgeye bakmanız yeterli.").font(.subheadline).foregroundStyle(HV.mute)
          }
          Spacer()
          if let t = app.scanStarted { Text(t, style: .timer).font(.subheadline.monospacedDigit()).foregroundStyle(HV.mute) }
        }
        if app.scanning { LiveFrame().frame(height: 220).clipShape(RoundedRectangle(cornerRadius: 12)).onTapGesture { tab = .scan } }
        Button(app.scanning ? "Taramayı durdur" : "Sağlık taramasını başlat") {
          if app.scanning { app.stopScan() } else { app.startScan(); if app.scanning { tab = .scan } }
        }
        .buttonStyle(PrimaryButton(tint: app.scanning ? HV.text : HV.accent))
        Button(app.visiting ? "Viziti bitir, EKG taramasına dön" : "Vizit") { app.toggleVisit(); if app.scanning { tab = .scan } }
          .buttonStyle(QuietButton(tint: HV.green))
      }
      Card(title: "Bağlantılar") {
        StatusRow(name: "Meta gözlük", value: glassText, on: app.glass.connected)
        StatusRow(name: "Gözlük pili", value: app.glass.battery.map { "%\($0)" + (app.glass.charging ? " · şarjda" : "") } ?? "Bilinmiyor", on: app.glass.battery.map { $0 > 15 } ?? false)
        StatusRow(name: "AI sunucusu", value: app.online ? "Bağlı" : app.server == nil ? "Eşleştirilmedi" : "Bağlanıyor", on: app.online)
        StatusRow(name: "Ses çıkışı", value: app.audio.outputName, on: app.audio.isPrivate)
        if app.glass.needsGlassesUpdate { Button("Gözlük yazılımını güncelle") { app.glass.openGlassesUpdate() }.buttonStyle(QuietButton(tint: HV.yellow)) }
      }
      Card(title: "Performans") {
        StatusRow(name: "Görüntü", value: "\(app.sentFPS) kare/sn", on: app.sentFPS > 0)
        StatusRow(name: "Ağ gecikmesi", value: ms(app.networkMs), on: app.frameOnline)
        StatusRow(name: "Belge algılama", value: ms(app.live.detectMs), on: app.services["document_detection"])
        StatusRow(name: "Son EKG analizi", value: sec("ecg_ms"), on: app.services["ecg_analysis"])
        StatusRow(name: "Son tahlil analizi", value: sec("lab_ms"), on: app.services["laboratory_ocr"])
        StatusRow(name: "Asistanın ilk cevabı", value: sec("assistant_first_ms"), on: app.services["conversation"])
      }
      latest("Son EKG", "ecg")
      latest("Son tahlil", "lab")
    }
    .toolbar { NavigationLink { SettingsView() } label: { Image(systemName: "gearshape") }.accessibilityLabel("Ayarlar") }
    .refreshable { await app.refresh() }
  }

  private var glassText: String {
    guard app.glass.registered else { return "Meta AI ile eşleştirilmedi" }
    guard app.glass.connected else { return "Bağlı değil" }
    return app.glass.hingesOpen == false ? "Bağlı · kapalı" : "Bağlı"
  }
  private func ms(_ v: Double) -> String { v > 0 ? "\(Int(v)) ms" : "—" }
  private func sec(_ k: String) -> String { app.serverLatency[k].map { ($0 / 100).rounded() / 10 }.map { "\($0.tr) sn" } ?? "—" }

  @ViewBuilder private func latest(_ title: String, _ kind: String) -> some View {
    if let r = app.records.first(where: { $0.kind == kind }) {
      Card(title: title) { NavigationLink { RecordDetailView(id: r.id) } label: { RecordRow(record: r) }.buttonStyle(.plain) }
    }
  }
}

// MARK: - Canli tarama

/// Canli goruntu + algilanan belge siniri
struct LiveFrame: View {
  @Environment(AppModel.self) private var app
  var body: some View {
    GeometryReader { g in
      ZStack {
        HV.surface
        if let p = app.glass.preview {
          let k = min(g.size.width / p.size.width, g.size.height / p.size.height)
          let w = p.size.width * k
          let h = p.size.height * k
          Image(uiImage: p).resizable().frame(width: w, height: h)
            .overlay(alignment: .topLeading) {
              if app.visiting {
                if let v = app.visit { VisitOverlay(visit: v).frame(width: w, height: h) }
              } else if let b = app.live.box, b.count == 4 {
                RoundedRectangle(cornerRadius: 6).strokeBorder(boxColor, lineWidth: 2.5)
                  .frame(width: max(1, (b[2] - b[0]) * w), height: max(1, (b[3] - b[1]) * h))
                  .offset(x: b[0] * w, y: b[1] * h)
                  .animation(.linear(duration: 0.12), value: b)
              }
            }
        } else {
          Text(app.scanning ? "Gözlük kamerası açılıyor" : "Kamera kapalı").font(.subheadline).foregroundStyle(HV.mute)
        }
      }
    }
    .accessibilityLabel("Gözlük kamerası. \(app.live.title)")
  }
  private var boxColor: Color { app.live.state == "low_quality" ? HV.yellow : HV.accent }
}

struct ScanView: View {
  @Environment(AppModel.self) private var app

  var body: some View {
    Screen(title: "Canlı Tarama") {
      LiveFrame().frame(height: 430).clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).strokeBorder(HV.line))
      if app.visiting { VisitCard() }
      if !app.visiting { Card {
        HStack {
          VStack(alignment: .leading, spacing: 3) {
            Text(app.phase ?? app.live.title).font(.headline)
            if let c = app.live.clsText { Text("\(c) · %\(Int(app.live.conf * 100)) eminlik").font(.subheadline).foregroundStyle(HV.mute) }
          }
          Spacer()
          if app.phase != nil { ProgressView().tint(HV.accent) }
        }
        if let q = app.live.quality {
          VStack(alignment: .leading, spacing: 5) {
            HStack { Text("Görüntü kalitesi").foregroundStyle(HV.mute); Spacer(); Text("\(Int(q * 100))").monospacedDigit() }.font(.subheadline)
            ProgressView(value: min(1, max(0, q))).tint(q < 0.45 ? HV.yellow : HV.accent)
          }
        }
        StatusRow(name: "Gözlük yayını", value: app.streamW > 0 ? "\(app.streamW)×\(app.streamH) · \(app.streamFPS) kare/sn" : "—", on: app.streamFPS > 0)
        StatusRow(name: "Gelen / işlenen", value: "\(app.live.fpsIn.tr) / \(app.live.fpsAI.tr) kare/sn", on: app.frameOnline)
        StatusRow(name: "Ses çıkışı", value: app.speaker.enabled ? (app.speaker.canSpeak ? app.audio.outputName : "Kapalı (çıkış: \(app.audio.outputName))") : "Sesli bildirim kapalı", on: app.speaker.canSpeak)
      } }
      if let r = app.lastResult {
        Card(title: "Son sonuç") {
          Button { app.opened = r } label: { RecordRow(record: r) }.buttonStyle(.plain)
          if let s = r.explanation?.summary { Text(s).font(.body).foregroundStyle(HV.text).frame(maxWidth: .infinity, alignment: .leading) }
        }
      }
      if let p = app.lastPhoto {
        Card(title: "Son fotoğraf") { Image(uiImage: p).resizable().scaledToFit().clipShape(RoundedRectangle(cornerRadius: 10)) }
      }
      Button(app.scanning ? "Taramayı durdur" : "Sağlık taramasını başlat") { if app.scanning { app.stopScan() } else { app.startScan() } }
        .buttonStyle(PrimaryButton(tint: app.scanning ? HV.text : HV.accent))
      Button(app.visiting ? "Viziti bitir, EKG taramasına dön" : "Vizit") { app.toggleVisit() }.buttonStyle(QuietButton(tint: HV.green))
      Text("Kamera yalnızca siz başlattığınızda çalışır. Gözlüğün kayıt ışığı tarama boyunca yanar.").font(.footnote).foregroundStyle(HV.mute).frame(maxWidth: .infinity, alignment: .leading)
    }
  }
}
