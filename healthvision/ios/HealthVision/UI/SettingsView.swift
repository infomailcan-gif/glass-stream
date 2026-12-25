import SwiftUI

struct SettingsView: View {
  @Environment(AppModel.self) private var app
  @State private var link = ""
  @State private var confirmForget = false

  var body: some View {
    @Bindable var speaker = app.speaker
    @Bindable var voice = app.voice
    @Bindable var glass = app.glass
    @Bindable var audio = app.audio
    @Bindable var app = app
    Form {
      Section {
        LabeledContent("Durum", value: app.server == nil ? "Eşleştirilmedi" : app.online ? "Bağlı" : "Bağlanıyor")
        if let s = app.server {
          LabeledContent("Adres", value: "\(s.host):\(String(s.port))")
          Button("Eşleştirmeyi kaldır", role: .destructive) { confirmForget = true }
        }
        TextField("healthvision://pair?…", text: $link).textInputAutocapitalization(.never).autocorrectionDisabled()
        Button("Bağlantıyla eşleştir") {
          if let u = URL(string: link.trimmingCharacters(in: .whitespacesAndNewlines)) { app.pair(u) }
          link = ""
        }
        .disabled(link.isEmpty)
      } header: { Text("Bilgisayar") } footer: { Text("Bilgisayardaki panelde QR kodu açıp iPhone'un Kamera uygulamasıyla okutun.") }

      Section {
        LabeledContent("Kayıt", value: app.glass.registered ? "Eşleşti" : "Eşleşmedi")
        if app.glass.registered { Button("Meta AI eşleşmesini kaldır", role: .destructive) { app.glass.unregister() } } else { Button("Meta AI ile eşleştir") { app.glass.register() } }
        Button("Gözlük yazılımını güncelle") { app.glass.openGlassesUpdate() }
        Picker("Canlı yayın", selection: $glass.streamMode) {
          ForEach(GlassCamera.StreamMode.allCases) { m in Text(m.title).tag(m) }
        }
        LabeledContent("Gelen yayın", value: app.streamW > 0 ? "\(app.streamW)×\(app.streamH) · \(app.streamFPS) kare/sn" : "Tarama kapalı")
      } header: { Text("Gözlük") } footer: {
        Text("Canlı yayın gözlükten Bluetooth ile gelir; bant dar olduğu için çözünürlük ve kare hızı birlikte yükselmez, bant yetmeyince gözlük çözünürlüğü kendisi düşürür. Ayar bir sonraki taramada geçerli olur. EKG ve tahlil yayından değil, ayrıca çekilen 1080×1440 fotoğraftan okunur. Meta, Geliştirici Modu'nda aynı anda tek uygulamanın kayıtlı kalmasına izin verir. HealthVision'ı eşleştirmek GlassBridge veya NetSight'ın kaydını kaldırır; geri dönmek için o uygulamadan yeniden eşleştirin.")
      }

      Section {
        Toggle("Sesli bildirim", isOn: $speaker.enabled)
        Picker("Ayrıntı", selection: Binding(get: { app.speechDetail }, set: { app.setSpeechDetail($0) })) {
          Text("Kısa").tag("short")
          Text("Detaylı").tag("detailed")
        }
        VStack(alignment: .leading) {
          Text("Ses seviyesi")
          Slider(value: $speaker.volume, in: 0.1...1)
        }
        LabeledContent("Ses çıkışı", value: app.audio.outputName)
        Button("Sesi dene") {
          app.audio.ensureActive()
          if speaker.canSpeak { speaker.say("HealthVision sesli bildirim denemesi.") } else if speaker.enabled { speaker.askSpeaker = true } else { app.alert = "Sesli bildirim kapalı." }
        }
        Toggle("Ses yalnızca gözlükten", isOn: $audio.onlyGlasses)
        Toggle("Tarama boyunca ses hattını açık tut", isOn: $audio.keepLine)
        Toggle("Telefon hoparlörüne izin ver", isOn: $speaker.allowPhoneSpeaker)
      } header: { Text("Ses") } footer: {
        Text("\"Ses hattını açık tut\" açıkken gözlüğün ses bağlantısı kamera açılmadan önce kurulur ve tarama boyunca açık kalır (Meta'nın önerdiği sıra; kapalıyken bildirim gözlükten duyulmayabilir). Bunun için mikrofon izni istenir; ses kaydedilmez ve gönderilmez. \"Ses yalnızca gözlükten\" açıkken telefona bağlı saat ya da başka Bluetooth cihazı kullanılmaz; gözlük adı tanınmazsa kapatın. İzin kapalıyken sağlık bilgisi yalnızca gözlükten veya kulaklıktan okunur. Daha doğal ses için iOS Ayarlar > Erişilebilirlik > Seslendirilen İçerik bölümünden gelişmiş Türkçe sesi indirin.")
      }

      Section {
        LabeledContent("Konuşma tanıma", value: app.voice.onDevice ? "Telefonda" : "Kendi bilgisayarınızda")
        Toggle("Geçmiş kayıtları kullanabilsin", isOn: $app.allowHistory)
        Toggle("Yankı engelleme (deneysel)", isOn: $voice.echoCancel)
      } header: { Text("AI Asistan") } footer: { Text("Yankı engelleme bazı gözlüklerde sesi tamamen kesebiliyor; ses kaybolursa kapatın.") }

      Section {
        Text("HealthVision araştırma amaçlı bir yazılımdır. Tıbbi cihaz değildir, tanı koymaz ve hekim değerlendirmesinin yerini tutmaz. Acil belirtilerde 112'yi arayın.").font(.footnote)
        LabeledContent("Sürüm", value: Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "-")
      }
    }
    .scrollContentBackground(.hidden).background(HV.bg.ignoresSafeArea())
    .navigationTitle("Ayarlar")
    .confirmationDialog("Bilgisayar eşleştirmesi kaldırılsın mı?", isPresented: $confirmForget, titleVisibility: .visible) {
      Button("Kaldır", role: .destructive) { app.forgetServer() }
      Button("Vazgeç", role: .cancel) {}
    }
  }
}
