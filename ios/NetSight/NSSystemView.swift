import SwiftUI

/// Sistem: PC baglantisi, gozluk kaydi, yayin profili, ses, veriler
struct NSSystemView: View {
  @Bindable var model: BridgeModel
  @State private var confirmWipe: String?

  var body: some View {
    NSPage(title: "Sistem", subtitle: "Bağlantı, gözlük ve yayın ayarları.") {
      if let err = model.errorMessage {
        NSPanel(title: "SON HATA") {
          HStack(alignment: .top) {
            Text(err).font(.system(size: 13)).foregroundStyle(NS.alert)
            Spacer()
            Button { model.errorMessage = nil } label: {
              Image(systemName: "xmark").font(.system(size: 12)).foregroundStyle(NS.muted)
            }
          }
        }
      }

      NSPanel(title: "BAĞLANTI") {
        VStack(alignment: .leading, spacing: 10) {
          HStack(spacing: 14) {
            NSStatus(on: model.socketConnected, label: "PC")
            NSStatus(on: model.hasDevice, label: "GÖZLÜK")
            NSStatus(on: model.isRunning, label: "YAYIN", value: model.isRunning ? "\(model.sentFPS) kare/sn" : nil)
          }
          Text("PC ADRESİ").font(NS.mono(10, .semibold)).foregroundStyle(NS.muted)
          TextField("ws://100.109.18.85:8000/ingest", text: $model.serverURL)
            .font(NS.mono(13)).foregroundStyle(NS.text)
            .textInputAutocapitalization(.never).autocorrectionDisabled()
            .keyboardType(.URL)
            .padding(10)
            .background(NS.panelHi, in: RoundedRectangle(cornerRadius: 8))
          Text("Her yerde çalışması için Tailscale adresini kullan; Tailscale telefonda açık olmalı.")
            .font(.system(size: 12)).foregroundStyle(NS.muted)
          if model.isRegistered {
            NSButton(title: model.isRunning ? "YAYINI DURDUR" : "YAYINI BAŞLAT",
                     icon: model.isRunning ? "stop.fill" : "play.fill",
                     color: model.isRunning ? NS.alert : NS.ice) {
              model.isRunning ? model.stop() : model.start()
            }
          }
        }
      }

      NSPanel(title: "GÖZLÜK", trailing: model.registrationText) {
        VStack(alignment: .leading, spacing: 10) {
          if model.isRegistered {
            Text("Gözlük NetSight'a kayıtlı.").font(.system(size: 13)).foregroundStyle(NS.text)
            NSGhostButton(title: "KAYDI KALDIR", icon: "link.badge.plus", color: NS.muted) { model.unregister() }
          } else {
            Text("Meta AI uygulamasında geliştirici modu açık olmalı. Kaydet'e basınca Meta AI açılır; onayla ve geri dön.")
              .font(.system(size: 13)).foregroundStyle(NS.muted)
            NSButton(title: "GÖZLÜĞÜ KAYDET", icon: "eyeglasses") { model.register() }
          }
          if model.needsGlassesAppUpdate {
            NSGhostButton(title: "GÖZLÜK UYGULAMASINI GÜNCELLE", icon: "arrow.down.circle", color: NS.warn) {
              model.openGlassesAppUpdate()
            }
          }
          NSGhostButton(title: "GÖZLÜK YAZILIM GÜNCELLEMESİ", icon: "cpu", color: NS.muted) { model.openFirmwareUpdate() }
        }
      }

      NSPanel(title: "YAYIN PROFİLİ", trailing: model.onWiFi ? "Wi-Fi" : "mobil veri") {
        VStack(alignment: .leading, spacing: 8) {
          ForEach(StreamProfile.allCases) { p in
            Button { model.profile = p } label: {
              HStack {
                Image(systemName: model.profile == p ? "largecircle.fill.circle" : "circle")
                  .foregroundStyle(model.profile == p ? NS.ice : NS.muted)
                VStack(alignment: .leading, spacing: 2) {
                  Text(p.title).font(NS.mono(13, .semibold)).foregroundStyle(NS.text)
                  Text(p.detail).font(.system(size: 12)).foregroundStyle(NS.muted)
                }
                Spacer()
              }
            }
            .buttonStyle(.plain)
          }
          Text("Portları saymak için Detay (720p) daha iyi; mobil veride Otomatik daha akıcı. Değişiklik yayın yeniden başlayınca geçerli olur.")
            .font(.system(size: 12)).foregroundStyle(NS.muted)
        }
      }

      NSPanel(title: "SES") {
        VStack(alignment: .leading, spacing: 10) {
          Toggle(isOn: Binding(get: { model.voiceEnabled }, set: { model.setVoice($0) })) {
            VStack(alignment: .leading, spacing: 2) {
              Text("Sesli komutlar").font(NS.mono(13, .semibold)).foregroundStyle(NS.text)
              Text("“Tara”, “bu hata ne”, “bilgisayarımdaki hata ne”").font(.system(size: 12)).foregroundStyle(NS.muted)
            }
          }
          Toggle(isOn: $model.speechEnabled) {
            Text("Sonuçları sesli oku").font(NS.mono(13, .semibold)).foregroundStyle(NS.text)
          }
          if let h = model.lastHeard {
            Text("Duyulan: “\(h)”").font(NS.mono(11)).foregroundStyle(NS.muted)
          }
        }
        .tint(NS.ice)
      }

      NSPanel(title: "VERİLER") {
        VStack(spacing: 10) {
          NSGhostButton(title: "CİHAZ RAPORLARINI SİL", icon: "trash", color: NS.alert) { confirmWipe = "it" }
          NSGhostButton(title: "QR GEÇMİŞİNİ SİL", icon: "trash", color: NS.alert) { confirmWipe = "qr" }
          Text("Kayıtlar PC'de tutulur; silinen kayıtlar geri alınamaz.").font(.system(size: 12)).foregroundStyle(NS.muted)
        }
      }

      Text("NetSight · Canberk Şıklı AI Systems\nCihaz verisi: Roboflow Universe (CC BY 4.0)")
        .font(NS.mono(10)).foregroundStyle(NS.muted).padding(.top, 4)
    }
    .confirmationDialog(confirmWipe == "qr" ? "QR geçmişi silinsin mi?" : "Tüm cihaz raporları silinsin mi?",
                        isPresented: Binding(get: { confirmWipe != nil }, set: { if !$0 { confirmWipe = nil } }),
                        titleVisibility: .visible) {
      Button("Sil", role: .destructive) {
        if let w = confirmWipe { model.wipe(w) }
        confirmWipe = nil
      }
      Button("Vazgeç", role: .cancel) { confirmWipe = nil }
    } message: {
      Text("Fotoğraflar ve raporlar PC'den kalıcı olarak silinir.")
    }
  }
}
