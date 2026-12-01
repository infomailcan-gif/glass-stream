import MWDATCore
import SwiftUI

/// NetSight: yalnizca bilgi isleme yonelik saha uygulamasi.
/// GlassBridge ile ayni PC sistemini kullanir; baglaninca PC'yi BT profiline alir
/// (sunucu odasi nesneleri, cihaz taramasi, hata analizi, envanter / QR).
@main
struct NetSightApp: App {
  @State private var model: BridgeModel
  @State private var booted = false

  init() {
    do {
      try Wearables.configure()
    } catch {
      NSLog("[NetSight] Wearables.configure() basarisiz: \(error)")
    }
    let m = BridgeModel(wearables: Wearables.shared)
    m.connectProfile = "it"
    _model = State(wrappedValue: m)
  }

  var body: some Scene {
    WindowGroup {
      ZStack {
        if booted {
          NSRootView(model: model)
            .transition(.opacity)
        } else {
          NSBootView(host: URL(string: model.serverURL)?.host) {
            withAnimation(.easeOut(duration: 0.35)) { booted = true }
          }
        }
      }
      .preferredColorScheme(.dark)
      // Meta AI uygulamasi kayit / izin sonrasi bu URL ile geri doner
      .onOpenURL { url in
        guard
          let components = URLComponents(url: url, resolvingAgainstBaseURL: false),
          components.queryItems?.contains(where: { $0.name == "metaWearablesAction" }) == true
        else { return }
        Task {
          do {
            _ = try await Wearables.shared.handleUrl(url)
          } catch {
            model.report(error.localizedDescription)
          }
        }
      }
    }
  }
}

/// Acilis: terminal tarzi sistem baslatma satirlari, bir kez (~2 sn).
struct NSBootView: View {
  var host: String?
  var onFinish: () -> Void
  @State private var shown = 0
  @State private var titleOn = false
  @Environment(\.accessibilityReduceMotion) private var reduceMotion

  private var lines: [(String, String)] {
    [("gözlük arayüzü", "hazır"),
     ("görüntü işleme", "YOLOE-26-L"),
     ("analiz motoru", "Claude"),
     ("bağlantı", host ?? "ayarlanmadı"),
     ("profil", "bilgi işlem")]
  }

  var body: some View {
    ZStack {
      NS.bg.ignoresSafeArea()
      NSGrid()
      VStack(alignment: .leading, spacing: 22) {
        VStack(alignment: .leading, spacing: 6) {
          Text("NETSIGHT")
            .font(NS.mono(34, .heavy))
            .foregroundStyle(NS.ice)
            .tracking(6)
          Text("Canberk Şıklı AI Systems · bilgi işlem saha gözü")
            .font(NS.mono(11))
            .foregroundStyle(NS.muted)
        }
        .opacity(titleOn ? 1 : 0)

        VStack(alignment: .leading, spacing: 8) {
          ForEach(Array(lines.enumerated()), id: \.offset) { i, l in
            if i < shown {
              HStack(spacing: 0) {
                Text("> ").foregroundStyle(NS.ice)
                Text(l.0).foregroundStyle(NS.text)
                Text(String(repeating: ".", count: max(2, 18 - l.0.count))).foregroundStyle(NS.line)
                Text(" " + l.1).foregroundStyle(NS.ok)
              }
              .font(NS.mono(12))
              .transition(.opacity)
            }
          }
        }
      }
      .padding(.horizontal, 28)
      .frame(maxWidth: .infinity, alignment: .leading)
    }
    .onAppear(perform: run)
  }

  private func run() {
    if reduceMotion {
      titleOn = true
      shown = lines.count
      DispatchQueue.main.asyncAfter(deadline: .now() + 0.6, execute: onFinish)
      return
    }
    withAnimation(.easeOut(duration: 0.3)) { titleOn = true }
    for i in 1...lines.count {
      DispatchQueue.main.asyncAfter(deadline: .now() + 0.25 + Double(i) * 0.26) {
        withAnimation(.easeOut(duration: 0.15)) { shown = i }
      }
    }
    DispatchQueue.main.asyncAfter(deadline: .now() + 0.25 + Double(lines.count) * 0.26 + 0.5, execute: onFinish)
  }
}

/// Sekmeler: Tarama, Raporlar, Envanter, Hata, Sistem
struct NSRootView: View {
  var model: BridgeModel
  @State private var tab = 0

  init(model: BridgeModel) {
    self.model = model
    let a = UITabBarAppearance()
    a.configureWithOpaqueBackground()
    a.backgroundColor = UIColor(NS.panel)
    a.shadowColor = UIColor(NS.line)
    let item = UITabBarItemAppearance()
    let font = UIFont.monospacedSystemFont(ofSize: 9, weight: .semibold)
    item.normal.titleTextAttributes = [.font: font, .foregroundColor: UIColor(NS.muted)]
    item.normal.iconColor = UIColor(NS.muted)
    item.selected.titleTextAttributes = [.font: font, .foregroundColor: UIColor(NS.ice)]
    item.selected.iconColor = UIColor(NS.ice)
    a.stackedLayoutAppearance = item
    UITabBar.appearance().standardAppearance = a
    UITabBar.appearance().scrollEdgeAppearance = a
  }

  var body: some View {
    TabView(selection: $tab) {
      NSScanView(model: model, isActive: tab == 0)
        .tabItem { Label("TARAMA", systemImage: "viewfinder") }.tag(0)
      NSReportsView(model: model)
        .tabItem { Label("RAPORLAR", systemImage: "doc.text.magnifyingglass") }.tag(1)
      NSInventoryView(model: model)
        .tabItem { Label("ENVANTER", systemImage: "qrcode") }.tag(2)
      NSErrorView(model: model)
        .tabItem { Label("HATA", systemImage: "exclamationmark.triangle") }.tag(3)
      NSSystemView(model: model)
        .tabItem { Label("SİSTEM", systemImage: "gearshape") }.tag(4)
    }
    .tint(NS.ice)
  }
}

/// Sekme sayfasi iskeleti: izgara zemin + baslik + kaydirilabilir icerik
struct NSPage<Content: View>: View {
  var title: String
  var subtitle: String?
  @ViewBuilder var content: Content

  var body: some View {
    ZStack {
      NS.bg.ignoresSafeArea()
      NSGrid()
      ScrollView {
        VStack(alignment: .leading, spacing: 14) {
          VStack(alignment: .leading, spacing: 4) {
            Text(title).font(NS.mono(20, .bold)).foregroundStyle(NS.text)
            if let subtitle { Text(subtitle).font(.system(size: 13)).foregroundStyle(NS.muted) }
          }
          .padding(.top, 8)
          content
        }
        .padding(.horizontal, 16)
        .padding(.bottom, 24)
      }
    }
  }
}
