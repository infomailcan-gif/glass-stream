import MWDATCore
import SwiftUI

@main
struct HealthVisionApp: App {
  @State private var model: AppModel
  @Environment(\.scenePhase) private var phase

  init() {
    do { try Wearables.configure() } catch { NSLog("[HealthVision] Wearables.configure() basarisiz: \(error)") }
    _model = State(wrappedValue: AppModel(wearables: Wearables.shared))
  }

  var body: some Scene {
    WindowGroup {
      RootView()
        .environment(model)
        .overlay { if phase != .active { PrivacyCover() } }  // uygulama degistiricide saglik verisi gorunmesin
        .onOpenURL { url in
          if url.host == "pair" {
            model.pair(url)
            return
          }
          // Meta AI kayit / izin donusu
          let q = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems
          guard q?.contains(where: { $0.name == "metaWearablesAction" }) == true else { return }
          Task {
            do { _ = try await Wearables.shared.handleUrl(url) } catch { model.alert = error.localizedDescription }
          }
        }
        .onChange(of: phase) { if phase == .active, model.online { Task { await model.refresh() } } }
    }
  }
}

struct PrivacyCover: View {
  var body: some View {
    ZStack {
      HV.bg.ignoresSafeArea()
      Image(systemName: "lock.shield").font(.system(size: 54)).foregroundStyle(HV.accent)
    }
  }
}
