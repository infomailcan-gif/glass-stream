import MWDATCore
import Observation
import SwiftUI
import UIKit

struct ChatMessage: Identifiable, Equatable {
  enum Role { case user, assistant, note }
  let id = UUID()
  let role: Role
  var text: String
}

/// Uygulamanin tek durum kaynagi: gozluk, sunucu, kayitlar, sesli bildirim, asistan.
@Observable
@MainActor
final class AppModel {
  let glass: GlassCamera
  let speaker = Speaker()
  let voice = VoiceInput()
  let audio = AudioRouter.shared

  var server: ServerConfig?
  var online = false
  var frameOnline = false
  var services: [String: Bool] = [:]
  var serverLatency: [String: Double] = [:]
  var live = LiveState()
  var sentFPS = 0
  var networkMs: Double = 0
  var streamFPS = 0  // gozlukten GELEN kare/sn ve gercek boyut (bant yetmeyince gozluk cozunurlugu dusurur)
  var streamW = 0
  var streamH = 0
  var scanning = false
  var scanStarted: Date?
  var visiting = false {  // Vizit: EKG taramasi kapali, nabiz olculuyor
    didSet { glass.liveQuality.value = visiting ? LiveQuality.visit : LiveQuality.scan }
  }
  var visit: VisitState?
  var lastPhoto: UIImage?
  var phase: String?  // yakalama asamasi metni
  var records: [Record] = []
  var alert: String?
  var opened: Record?  // sonuc gelince acilan kart
  var lastResult: Record?  // tarama sirasinda gelen son sonuc (ekrani kapatmadan gosterilir)
  var speechDetail = "detailed"

  // Asistan
  var assistantOpen = false
  var messages: [ChatMessage] = []
  var conversation: String?
  var answering = false
  var continuous = false
  var allowHistory = UserDefaults.standard.object(forKey: "allowHistory") as? Bool ?? true {
    didSet { UserDefaults.standard.set(allowHistory, forKey: "allowHistory") }
  }
  var focus: Record?  // hangi kayit hakkinda konusuluyor

  @ObservationIgnored private(set) var api: API?
  @ObservationIgnored private var events: PinnedSocket?
  @ObservationIgnored private var frames: FrameLink?
  @ObservationIgnored private var sayAnswer = true

  init(wearables: any WearablesInterface) {
    glass = GlassCamera(wearables: wearables)
    glass.onError = { [weak self] m in self?.alert = m }
    glass.beforeStream = { await AudioRouter.shared.prepareBeforeCamera() }
    voice.onFinal = { [weak self] t in self?.ask(t) }
    voice.onError = { [weak self] m in self?.alert = m }
    voice.onStopWord = { [weak self] in self?.interrupt() }
    speaker.onSpeaking = { [weak self] on in self?.speakingChanged(on) }
    use(Keychain.load())
    Task { [weak self] in
      var tick = 0
      while !Task.isCancelled {
        try? await Task.sleep(nanoseconds: 1_000_000_000)
        guard let self else { return }
        self.sentFPS = self.frames?.takeSent() ?? 0
        self.networkMs = self.frames?.rttMs ?? 0
        let s = self.glass.stats.take()
        self.streamFPS = s.fps
        if s.fps > 0 {
          self.streamW = s.w
          self.streamH = s.h
        }
        tick += 1
        if self.scanning, tick % 5 == 0 { self.reportStatus() }
      }
    }
  }

  static let build = "\(Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "?") (\(Bundle.main.infoDictionary?["CFBundleVersion"] as? String ?? "?"))"

  /// Sunucunun kara kutusuna telefonun durumu: ses gercekten gozluge gidiyor mu, yayin hangi boyutta geliyor.
  /// Sahada "ses gelmedi / goruntu bozuktu" denildiginde neden buradan okunur. Saglik verisi icermez.
  private func reportStatus() {
    var o: [String: Any] = [
      "type": "status", "app": AppModel.build, "audio_out": audio.outputName, "audio_private": audio.isPrivate, "can_speak": speaker.canSpeak,
      "speech_on": speaker.enabled, "stream_w": streamW, "stream_h": streamH, "stream_fps": streamFPS, "sent_fps": sentFPS, "rtt_ms": Int(networkMs),
    ]
    if let b = glass.battery { o["battery"] = b }
    events?.send(o)
  }

  // MARK: - Sunucu

  func use(_ c: ServerConfig?) {
    stopScan()
    events?.close()
    frames?.close()
    events = nil
    frames = nil
    server = c
    voice.config = c
    records = []
    online = false
    guard let c else { api = nil; return }
    api = API(c)
    let e = PinnedSocket(c, path: "ws/mobile")
    e.onConnection = { [weak self] on in
      Task { @MainActor in
        guard let self else { return }
        self.online = on
        if on {
          self.events?.send(["type": "hello", "caps": ["photo", "speech", "hires"], "app": AppModel.build])
          if self.scanning { self.events?.send(["type": "session", "on": true, "source": "phone", "mode": self.visiting ? "visit" : "ecg"]) }
          await self.refresh()
        }
      }
    }
    e.onText = { [weak self] t in Task { @MainActor in self?.handle(t) } }
    e.connect()
    events = e
  }

  func pair(_ url: URL) {
    Task {
      do {
        let c = try await API.pair(url, deviceName: UIDevice.current.name)
        Keychain.save(c)
        use(c)
        speaker.show("Bilgisayarla eşleştirildi.")
      } catch { alert = error.localizedDescription }
    }
  }

  func forgetServer() {
    Keychain.save(nil)
    use(nil)
  }

  func refresh() async {
    guard let api else { return }
    do { records = try await api.get("/records", query: ["limit": "100"]) } catch { alert = error.localizedDescription }
  }

  // MARK: - Tarama oturumu (kullanici baslatir / durdurur)

  func startScan(visit: Bool = false) {
    guard let server else { alert = "Önce bilgisayarla eşleştirin (Ayarlar)."; return }
    guard glass.registered else { alert = "Önce gözlüğü Meta AI ile eşleştirin (Ayarlar)."; return }
    guard !scanning else { return }
    scanning = true
    visiting = visit
    self.visit = nil
    scanStarted = Date()
    live = LiveState()
    lastPhoto = nil
    lastResult = nil
    phase = nil
    let f = FrameLink(server)
    f.onConnection = { [weak self] on in Task { @MainActor in self?.frameOnline = on } }
    f.connect()
    frames = f
    glass.onFrame = { [weak f] d in f?.push(d) }
    events?.send(["type": "session", "on": true, "source": "phone", "mode": visit ? "visit" : "ecg"])
    glass.start()
  }

  /// Vizit butonu. Tarama kapaliysa kamerayi Vizit ile acar; aciksa sunucuda EKG taramasi ile Vizit arasinda gecer.
  func toggleVisit() {
    if !scanning { startScan(visit: true); return }
    visiting.toggle()
    visit = nil
    phase = nil
    live = LiveState()
    events?.send(["type": "visit", "on": visiting])
  }

  func stopScan() {
    guard scanning else { return }
    scanning = false
    visiting = false
    visit = nil
    scanStarted = nil
    glass.stop()
    glass.onFrame = nil
    frames?.close()
    frames = nil
    frameOnline = false
    events?.send(["type": "session", "on": false])
    phase = nil
    audio.releaseLine()  // tarama bitti: ses hatti / mikrofon kapanir
    streamFPS = 0
  }

  // MARK: - Sunucu olaylari

  private func handle(_ raw: String) {
    guard let d = raw.data(using: .utf8), let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any], let type = o["type"] as? String else { return }
    switch type {
    case "hv_live": handleLive(o)
    case "hv_visit":
      if scanning, visiting, let v = try? JSONDecoder().decode(VisitState.self, from: d) { visit = v }
    case "hv_speak_cancel": speaker.stop()  // hasta degisti: onceki hastanin cumlesi okunmasin
    case "hv_state":
      if scanning, o["session"] is [String: Any], let m = o["mode"] as? String { visiting = m == "visit" }  // panelden de degistirilebilir
      services = o["services"] as? [String: Bool] ?? [:]
      speechDetail = o["speech_detail"] as? String ?? speechDetail
      serverLatency = (o["latency"] as? [String: Any] ?? [:]).compactMapValues { ($0 as? NSNumber)?.doubleValue }
    case "hv_speak":
      if let t = o["text"] as? String { speaker.notify(t, attention: o["level"] as? String == "attention") }
    case "hv_capture_request":
      if let id = o["id"] as? String {
        let hires = o["hires"] as? Bool ?? false
        let box = (o["box"] as? [NSNumber])?.map { $0.doubleValue }
        let quality = o["quality"] as? String ?? "low"
        let resolution = o["resolution"] as? String ?? "full"
        Task { if hires { await self.captureDetail(id, box: box, quality: quality, resolution: resolution) } else { await self.capture(id) } }
      }
    case "hv_event": handleEvent(o)
    case "hv_record":
      guard let r = o["record"], let rd = try? JSONSerialization.data(withJSONObject: r) else { return }
      do {
        let rec = try JSONDecoder().decode(Record.self, from: rd)
        upsert(rec)
        if o["retry"] as? Bool == true {
          let note = "Okunamadı, yeniden deneniyor"  // sunucu ayni belgeyi sessizce yeniden cekecek
          phase = note
          Task { [weak self] in
            try? await Task.sleep(nanoseconds: 6_000_000_000)
            if self?.phase == note { self?.phase = nil }
          }
        } else if o["update"] as? Bool != true {
          phase = nil
          focus = rec
          // Vizitte tarama ekrani kapanmasin: sonuc canli gorunumun altinda kart olarak gosterilir
          if scanning { lastResult = rec } else { opened = rec }
        }
      } catch { NSLog("[kayit] cozulemedi: \(error)") }
    case "hv_deleted":
      records.removeAll { $0.id == o["id"] as? String }
      if lastResult?.id == o["id"] as? String { lastResult = nil }
    case "hv_answer": handleAnswer(o)
    default: break
    }
  }

  private func handleLive(_ o: [String: Any]) {
    var s = LiveState()
    s.state = o["state"] as? String ?? "searching"
    s.cls = o["cls"] as? String
    s.conf = o["conf"] as? Double ?? 0
    s.box = (o["box"] as? [NSNumber])?.map(\.doubleValue)
    s.quality = (o["quality"] as? [String: Any])?["score"] as? Double
    let lat = o["latency"] as? [String: Any], fps = o["fps"] as? [String: Any]
    s.detectMs = lat?["detect"] as? Double ?? 0
    s.frameAgeMs = lat?["frame_age"] as? Double ?? 0
    s.fpsIn = fps?["in"] as? Double ?? 0
    s.fpsAI = fps?["ai"] as? Double ?? 0
    s.hint = (o["probe"] as? String) ?? (o["hint"] as? String)
    if s != live { live = s }
  }

  private func handleEvent(_ o: [String: Any]) {
    switch o["event"] as? String {
    case "detected": phase = "Belge algılandı"
    case "captured": phase = "Görüntü alındı"
    case "analyzing": phase = o["cls"] as? String == "ecg" ? "EKG analiz ediliyor" : "Değerler okunuyor"
    case "too_far": phase = nil  // cok uzak: cekim iptal edildi, tarama suruyor
    case "probe": phase = o["hint"] as? String == "glare" ? "Parlak ekran: fotoğrafla bakılıyor" : "Zayıf EKG izi: fotoğrafla bakılıyor"
    case "probe_empty", "probe_known": phase = nil  // yoklama fotografinda yeni belge yok
    case "duplicate":
      phase = nil
      speaker.show("Bu belge daha önce tarandı; yeni kayıt açılmadı.")
    case "error":
      phase = nil
      alert = o["text"] as? String
    default: break
    }
  }

  private func upsert(_ r: Record) {
    if let i = records.firstIndex(where: { $0.id == r.id }) { records[i] = r } else { records.insert(r, at: 0) }
    if opened?.id == r.id { opened = r }
    if focus?.id == r.id { focus = r }
  }

  /// Sunucu belgeyi sabit gordugunde resmi DAT fotografi cek. Olmazsa sunucu en iyi video karesini kullanir.
  private func capture(_ id: String) async {
    guard let api else { return }
    phase = "Fotoğraf çekiliyor"
    if let d = await glass.photo() {
      lastPhoto = UIImage(data: d)
      if (try? await api.data(api.request("/capture/\(id)/photo", "POST", body: d, type: "image/jpeg"))) != nil { return }
    }
    events?.send(["type": "photo_failed", "id": id])
  }

  /// Ayrintili okuma icin gozlugun 12 MP fotografi. Sunucu hizli sonucu soyledikten sonra ister; yayin bu sirada
  /// kisa sure durur. box: belgenin 1080x1440 fotograftaki yeri (0-1); yalnizca o bolge (payli) gonderilir.
  private func captureDetail(_ id: String, box: [Double]?, quality: String, resolution: String) async {
    guard let api else { return }
    phase = "Ayrıntı için 12 MP fotoğraf çekiliyor"
    defer { if phase == "Ayrıntı için 12 MP fotoğraf çekiliyor" { phase = nil } }
    if let raw = await glass.detailPhoto(resolution: resolution, quality: quality), let jpeg = Self.prepareDetail(raw, box: box) {
      lastPhoto = UIImage(data: jpeg)
      if (try? await api.data(api.request("/capture/\(id)/photo", "POST", body: jpeg, type: "image/jpeg"))) != nil { return }
    }
    events?.send(["type": "photo_failed", "id": id])
  }

  /// HEIC -> dik JPEG. Belgenin yeri biliniyorsa cevresinde %25 payla kirpilir (bas arada oynamis olabilir):
  /// 12 MP'nin tamami 2-4 MB tutar, kirpilmis hali ~1 MB; yukleme o kadar kisalir.
  static func prepareDetail(_ data: Data, box: [Double]?) -> Data? {
    guard let img = UIImage(data: data), img.size.width > 0, img.size.height > 0 else { return nil }
    let size = img.size
    var rect = CGRect(origin: .zero, size: size)
    if let b = box, b.count == 4, size.height > size.width {  // kutu dik fotografa gore; yatay gelen goruntu kirpilmaz
      let w = b[2] - b[0], h = b[3] - b[1]
      let x0 = max(0, b[0] - 0.25 * w), y0 = max(0, b[1] - 0.25 * h), x1 = min(1, b[2] + 0.25 * w), y1 = min(1, b[3] + 0.25 * h)
      if x1 - x0 > 0.05, y1 - y0 > 0.05 {
        rect = CGRect(x: x0 * size.width, y: y0 * size.height, width: (x1 - x0) * size.width, height: (y1 - y0) * size.height)
      }
    }
    let f = UIGraphicsImageRendererFormat()
    f.scale = 1
    f.opaque = true
    let out = UIGraphicsImageRenderer(size: rect.size, format: f).image { _ in
      img.draw(at: CGPoint(x: -rect.minX, y: -rect.minY))
    }
    return out.jpegData(compressionQuality: 0.85)
  }

  // MARK: - Kayit islemleri

  func run(_ work: @escaping @MainActor (API) async throws -> Void) {
    guard let api else { alert = "Sunucu bağlantısı yok."; return }
    Task { do { try await work(api) } catch { self.alert = error.localizedDescription } }
  }

  func setArchived(_ r: Record, _ on: Bool) {
    run { api in
      let n: Record = try await api.send("/records/\(r.id)", "PATCH", json: ["archived": on])
      self.upsert(n)
    }
  }

  func delete(_ r: Record) {
    run { api in
      _ = try await api.data(api.request("/records/\(r.id)", "DELETE"))
      self.records.removeAll { $0.id == r.id }
      if self.opened?.id == r.id { self.opened = nil }
      if self.focus?.id == r.id { self.focus = nil }
    }
  }

  func calibrate(_ r: Record, speed: Double, gain: Double) {
    run { api in self.upsert(try await api.send("/records/\(r.id)/calibration", "POST", json: ["speed": speed, "gain": gain])) }
  }

  func fixLab(_ r: Record, _ key: String, _ value: String) {
    run { api in self.upsert(try await api.send("/records/\(r.id)/labs/\(key)", "POST", json: ["value": value])) }
  }

  func setSpeechDetail(_ v: String) {
    speechDetail = v
    run { api in _ = try await api.data(api.request("/settings", "PATCH", body: try JSONSerialization.data(withJSONObject: ["speech_detail": v]))) }
  }

  /// "Sesli acikla": kartin aciklamasini ozel ses cikisindan oku
  func readAloud(_ r: Record) {
    guard let e = r.explanation else { return }
    guard speaker.canSpeak else {
      alert = speaker.enabled ? "Gözlük veya kulaklık bağlı değil. Sağlık bilgisi telefon hoparlöründen okunmaz; Ayarlar'dan izin verebilirsiniz." : "Sesli bildirim kapalı."
      return
    }
    speaker.stop()
    speaker.say(e.summary)
    for s in e.sections {
      if let t = s.text { speaker.say(t) }
      for i in (s.items ?? []).prefix(8) { speaker.say(i) }
    }
    speaker.say(e.disclaimer)
  }

  // MARK: - Asistan

  func openAssistant(about r: Record? = nil) {
    if let r { focus = r }
    assistantOpen = true
  }

  func newConversation() {
    interrupt()
    messages = []
    conversation = nil
    focus = nil
    events?.send(["type": "conversation_new"])
  }

  func ask(_ text: String) {
    guard online else { alert = "Sunucu bağlantısı yok."; return }
    interrupt()
    answering = true
    messages.append(ChatMessage(role: .user, text: text))
    messages.append(ChatMessage(role: .assistant, text: ""))
    var o: [String: Any] = ["type": "ask", "text": text, "history": allowHistory]
    if let conversation { o["conversation"] = conversation }
    if let f = focus { o["record"] = f.id }
    events?.send(o)
  }

  private func handleAnswer(_ o: [String: Any]) {
    if let c = o["conversation"] as? String { conversation = c }
    let t = o["text"] as? String ?? ""
    switch o["event"] as? String {
    case "sentence":
      guard answering else { return }  // kesilen cevabin yoldaki cumleleri
      if let i = messages.lastIndex(where: { $0.role == .assistant }) { messages[i].text += (messages[i].text.isEmpty ? "" : " ") + t }
      speaker.say(t)
    case "blocked", "error": messages.append(ChatMessage(role: .note, text: t))
    case "done":
      answering = false
      if continuous, !speaker.speaking { resumeListening() }
    default: break
    }
  }

  /// Konusmayi kes: ses aninda durur, modelin uretimi iptal edilir
  func interrupt() {
    speaker.stop()
    if answering, let conversation { events?.send(["type": "ask_cancel", "conversation": conversation]) }
    answering = false
  }

  func toggleContinuous() {
    continuous.toggle()
    if continuous { resumeListening() } else { voice.stop() }
  }

  func closeAssistant() {
    continuous = false
    voice.stop()
    interrupt()
    assistantOpen = false
  }

  private func resumeListening() {
    guard continuous, assistantOpen, !voice.muted else { return }
    Task { await voice.listen() }
  }

  /// Asistan konusurken mikrofon soru dinlemez (gozluk hoparloru mikrofona yakin). Surekli modda
  /// yalnizca "dur / sus / yeter" kesme kelimeleri, cihaz ustunde dinlenir.
  private func speakingChanged(_ on: Bool) {
    guard assistantOpen else { return }
    if on {
      if continuous, !voice.muted { Task { await voice.listen(.stopWords) } } else { voice.stop() }
    } else if continuous, !answering { resumeListening() }
  }
}
