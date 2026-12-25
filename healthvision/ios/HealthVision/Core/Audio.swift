import AVFoundation
import Observation
import UIKit

/// Ses yolu. Kural: saglik bilgisi yalnizca gozluk / kulaklik gibi OZEL bir cikistan okunur.
/// Baglanti koparsa konusma hemen kesilir ve kullanici izni olmadan telefon hoparlorunden devam etmez.
@Observable
@MainActor
final class AudioRouter {
  static let shared = AudioRouter()
  private(set) var outputName = "Telefon"
  private(set) var isPrivate = false
  private(set) var inputName: String?
  @ObservationIgnored private var active = false
  @ObservationIgnored private var lastActivate = Date.distantPast
  @ObservationIgnored var onLostPrivateRoute: (() -> Void)?

  private init() {
    NotificationCenter.default.addObserver(forName: AVAudioSession.routeChangeNotification, object: nil, queue: .main) { [weak self] n in
      let raw = n.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt
      let device = raw == AVAudioSession.RouteChangeReason.newDeviceAvailable.rawValue || raw == AVAudioSession.RouteChangeReason.oldDeviceUnavailable.rawValue
      Task { @MainActor in
        guard let self else { return }
        // Gozluk sonradan baglandi / ayrildi: cihazi yeniden sec (kendi ayarimizin tetikledigi olaylari sayma)
        if device, self.active, Date().timeIntervalSince(self.lastActivate) > 2 { self.activate() } else { self.refresh() }
      }
    }
    NotificationCenter.default.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { [weak self] n in
      let ended = (n.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt) == AVAudioSession.InterruptionType.ended.rawValue
      Task { @MainActor in
        self?.active = false
        if ended { self?.activate() }
      }
    }
    // Ses yolu degisince (gozluk baglandi / ayrildi, kategori degisti) motor kendiliginden durur: yeniden kur
    NotificationCenter.default.addObserver(forName: .AVAudioEngineConfigurationChange, object: nil, queue: .main) { [weak self] n in
      let changed = (n.object as AnyObject?).map { ObjectIdentifier($0) }
      Task { @MainActor in
        guard let self, let line = self.line, changed == ObjectIdentifier(line) else { return }
        self.stopLine()
        try? await Task.sleep(nanoseconds: 300_000_000)
        self.startLine()
      }
    }
    refresh()
  }

  // MARK: - Ses hattini acik tutma

  /// Meta DAT belgesi (microphones-and-speakers): HFP yolu, kamera yayini baslamadan ONCE kurulmus ve ses
  /// AKIYOR olmali; yayin once baslarsa ses yolu sessizce bozulur. Onceki surumde yol yalnizca secilip
  /// birakiliyor, ilk ses (sonuc anonsu) yayin basladiktan SONRA aciliyordu: bildirim gozlukten duyulmadi.
  /// Bu yuzden tarama boyunca bos bir ses motoru calisir. Mikrofon verisi atilir: kaydedilmez, gonderilmez.
  /// Motor calistigi surece uygulama ekran kilitliyken / cepteyken de calismaya devam eder.
  var keepLine = UserDefaults.standard.object(forKey: "keepLine") as? Bool ?? true {
    didSet {
      UserDefaults.standard.set(keepLine, forKey: "keepLine")
      if keepLine { startLine() } else { stopLine() }
    }
  }
  private(set) var lineOpen = false
  @ObservationIgnored private var line: AVAudioEngine?
  @ObservationIgnored private var lineWanted = false
  @ObservationIgnored private var lineTapped = false

  private func startLine() {
    guard keepLine, lineWanted, line == nil else { return }
    let e = AVAudioEngine()
    let out = e.outputNode.outputFormat(forBus: 0)
    guard out.sampleRate > 0, out.channelCount > 0 else { return }
    _ = e.mainMixerNode  // karistirici -> cikis: motor sessizlik calar, hat acik kalir
    lineTapped = false
    if AVAudioApplication.shared.recordPermission == .granted {
      let input = e.inputNode
      let f = input.outputFormat(forBus: 0)
      if f.sampleRate > 0, f.channelCount > 0 {
        // format: nil -> dugumun o anki bicimi. Acik bicim vermek, yol tam o sirada degisirse (telefon mikrofonu ->
        // gozluk HFP) "format mismatch" istisnasiyla uygulamayi cokertir.
        input.installTap(onBus: 0, bufferSize: 4096, format: nil) { @Sendable _, _ in }  // veri kullanilmaz
        lineTapped = true
      }
    }
    e.prepare()
    do {
      try e.start()
      line = e
      lineOpen = true
    } catch {
      NSLog("[audio] ses hatti acilamadi: \(error)")
    }
    refresh()
  }

  private func stopLine() {
    guard let e = line else { return }
    line = nil
    lineOpen = false
    if lineTapped { e.inputNode.removeTap(onBus: 0) }
    lineTapped = false
    e.stop()
  }

  /// Tarama bitti: mikrofon / ses hatti kapanir
  func releaseLine() {
    lineWanted = false
    stopLine()
  }

  private static func options(bluetooth: Bool) -> AVAudioSession.CategoryOptions {
    // .defaultToSpeaker BILEREK yok: gozluk koparsa ses hoparlore dusmesin
    guard bluetooth else { return [.duckOthers] }
    #if compiler(>=6.2)
      return [.allowBluetoothHFP, .allowBluetoothA2DP, .duckOthers]
    #else
      return [.allowBluetooth, .allowBluetoothA2DP, .duckOthers]
    #endif
  }

  /// Ses yalnizca gozluge gitsin: telefona bagli baska Bluetooth cihazi (akilli saat, araba) secilmez ve
  /// ozel cikis sayilmaz. iOS, HFP destekleyen ILK cihazi sectigi icin ses saate gidiyordu (2026-12-25).
  var onlyGlasses = UserDefaults.standard.object(forKey: "onlyGlasses") as? Bool ?? true {
    didSet {
      UserDefaults.standard.set(onlyGlasses, forKey: "onlyGlasses")
      if active { activate() } else { refresh() }
    }
  }
  /// Gozlugun Meta SDK'daki adi (or. "Wayfarer 02C8"); Bluetooth ses cihazini tanimak icin
  @ObservationIgnored var glassesName: String? {
    didSet { if oldValue != glassesName { refresh() } }
  }
  private static let hints = ["ray-ban", "rayban", "ray ban", "meta", "wayfarer", "headliner", "skyler", "oakley", "hstn", "vanguard"]

  private func wanted(_ p: AVAudioSessionPortDescription) -> Bool {
    p.portType == .bluetoothHFP && (!onlyGlasses || looksLikeGlasses(p.portName))
  }

  func looksLikeGlasses(_ port: String) -> Bool {
    let n = port.lowercased()
    guard !n.isEmpty else { return false }
    if Self.hints.contains(where: { n.contains($0) }) { return true }
    guard let g = glassesName?.lowercased(), !g.isEmpty else { return false }
    if n.contains(g) || g.contains(n) { return true }
    // Adlar farkli yazilsa da seri eki (or. "02c8") ortaktir
    if let tail = g.split(separator: " ").last, tail.count >= 4, n.contains(tail) { return true }
    return false
  }

  /// Gozluk HFP girisi secilirse cikis da gozluge gider. Kamera acikken A2DP gozlukte susturuldugu
  /// icin (Meta SDK sorunu #358) tarama sirasinda HFP kullanilir.
  func activate() {
    let s = AVAudioSession.sharedInstance()
    lastActivate = Date()
    do {
      // Bluetooth girisleri ancak kategori izin verince listelenir: once izinli kur, sonra cihazi sec
      try s.setCategory(.playAndRecord, mode: .default, options: Self.options(bluetooth: true))
      try s.setActive(true)
      active = true
      let hfp = (s.availableInputs ?? []).filter { $0.portType == .bluetoothHFP }
      if let g = hfp.first(where: { looksLikeGlasses($0.portName) }) {
        try s.setPreferredInput(g)
      } else if !onlyGlasses {
        if let any = hfp.first { try s.setPreferredInput(any) }
      } else if !hfp.isEmpty {
        // Yalnizca saat vb. bagli: Bluetooth'u kapat ki iOS sesi kendiliginden oraya yonlendirmesin
        try s.setCategory(.playAndRecord, mode: .default, options: Self.options(bluetooth: false))
      }
    } catch {
      active = false
      NSLog("[audio] oturum ayarlanamadi: \(error)")
    }
    if lineWanted { startLine() }
    refresh()
  }

  /// Her cumlede oturumu yeniden kurmak suren konusmayi kesebiliyor: yalnizca kurulu degilse kur.
  func ensureActive() {
    if active, AVAudioSession.sharedInstance().category == .playAndRecord { refresh() } else { activate() }
  }

  /// DAT belgesi: once HFP + calisan ses motoru, yol oturunca (~2 sn) kamera. Ters sira sesi sessizce bozuyor.
  func prepareBeforeCamera() async {
    // Hatti acik tutmak icin mikrofon izni gerekir (ses kaydedilmez); verilmezse yalnizca cikis acilir
    if keepLine, AVAudioApplication.shared.recordPermission == .undetermined { _ = await AVAudioApplication.requestRecordPermission() }
    lineWanted = true
    activate()
    let s = AVAudioSession.sharedInstance()
    guard s.availableInputs?.contains(where: { self.wanted($0) }) == true else { return }
    for _ in 0..<10 {
      if s.currentRoute.inputs.contains(where: { self.wanted($0) }) { break }
      try? await Task.sleep(nanoseconds: 200_000_000)
    }
    if lineOpen { try? await Task.sleep(nanoseconds: 1_200_000_000) }  // hat acildi: gozluk tarafinda oturmasini bekle
    refresh()
  }

  private func refresh() {
    let r = AVAudioSession.sharedInstance().currentRoute
    let bt: Set<AVAudioSession.Port> = [.bluetoothHFP, .bluetoothA2DP, .bluetoothLE]
    let wired: Set<AVAudioSession.Port> = [.headphones, .usbAudio]
    let outs = r.outputs
    let was = isPrivate
    let external = !outs.isEmpty && outs.allSatisfy { bt.contains($0.portType) || wired.contains($0.portType) }
    let glasses = !outs.isEmpty && outs.allSatisfy { bt.contains($0.portType) && looksLikeGlasses($0.portName) }
    let wiredOnly = !outs.isEmpty && outs.allSatisfy { wired.contains($0.portType) }
    isPrivate = glasses || wiredOnly || (!onlyGlasses && external)
    outputName = outs.first.map { external ? $0.portName : "Telefon" } ?? "Ses çıkışı yok"
    inputName = r.inputs.first?.portName
    if was && !isPrivate { onLostPrivateRoute?() }
  }
}

/// Bildirim ve cevap okuma kuyrugu
@Observable
@MainActor
final class Speaker: NSObject, AVSpeechSynthesizerDelegate {
  struct Banner: Identifiable, Equatable {
    let id = UUID()
    let text: String
    let attention: Bool
    let muted: Bool
  }

  private(set) var speaking = false
  var banner: Banner?
  var enabled = UserDefaults.standard.object(forKey: "speechOn") as? Bool ?? true {
    didSet {
      UserDefaults.standard.set(enabled, forKey: "speechOn")
      if !enabled { stop() }
    }
  }
  var volume = UserDefaults.standard.object(forKey: "speechVolume") as? Double ?? 0.9 {
    didSet { UserDefaults.standard.set(volume, forKey: "speechVolume") }
  }
  /// Kullanicinin acik izni: ozel cikis yokken telefon hoparloru
  var allowPhoneSpeaker = UserDefaults.standard.bool(forKey: "allowPhoneSpeaker") {
    didSet { UserDefaults.standard.set(allowPhoneSpeaker, forKey: "allowPhoneSpeaker") }
  }
  @ObservationIgnored var onSpeaking: ((Bool) -> Void)?
  @ObservationIgnored private let synth = AVSpeechSynthesizer()
  @ObservationIgnored private var recent: [String: Date] = [:]
  @ObservationIgnored private var bannerTask: Task<Void, Never>?

  override init() {
    super.init()
    synth.delegate = self
    synth.usesApplicationAudioSession = true
    AudioRouter.shared.onLostPrivateRoute = { [weak self] in
      guard let self, self.speaking, !self.allowPhoneSpeaker else { return }
      self.stop()
      self.show("Ses cihazı ayrıldı; okuma durduruldu.", attention: true, muted: true)
    }
  }

  /// En dogal kurulu Turkce ses: premium > enhanced > varsayilan
  static var voice: AVSpeechSynthesisVoice? {
    AVSpeechSynthesisVoice.speechVoices().filter { $0.language == "tr-TR" }.max { $0.quality.rawValue < $1.quality.rawValue }
      ?? AVSpeechSynthesisVoice(language: "tr-TR")
  }

  var canSpeak: Bool { enabled && (AudioRouter.shared.isPrivate || allowPhoneSpeaker) }

  /// Ozel ses cikisi yokken ilk bildirimde kullaniciya sorulur (acik izin olmadan hoparlorden okunmaz)
  var askSpeaker = false
  @ObservationIgnored private var asked = false
  @ObservationIgnored private var held: String?

  func allowSpeakerNow() {
    allowPhoneSpeaker = true
    if let t = held { say(t) }
    held = nil
  }

  /// Sunucu bildirimi: ekranda her zaman, seste yalnizca ozel cikis varsa
  func notify(_ text: String, attention: Bool) {
    let now = Date()
    recent = recent.filter { now.timeIntervalSince($0.value) < 15 }
    guard recent[text] == nil else { return }
    recent[text] = now
    if enabled { AudioRouter.shared.ensureActive() }  // yol bilgisi guncel olsun: gozluk sonradan baglanmis olabilir
    show(text, attention: attention, muted: !canSpeak)
    if attention { UINotificationFeedbackGenerator().notificationOccurred(.warning) }
    if enabled, !canSpeak {
      // Ses okunamiyor (gozluk ses yolu yok): en azindan titresimle "sonuc ekranda" de
      if !attention { UINotificationFeedbackGenerator().notificationOccurred(.success) }
      held = text
      if !asked {
        asked = true
        askSpeaker = true
      }
      return
    }
    say(text)
  }

  /// Dogrudan okuma (asistan cumlesi, "Sesli acikla"). Cumleler sirayla okunur.
  func say(_ text: String) {
    guard enabled, !text.isEmpty else { return }
    AudioRouter.shared.ensureActive()
    guard AudioRouter.shared.isPrivate || allowPhoneSpeaker else { return }
    if !AudioRouter.shared.isPrivate { try? AVAudioSession.sharedInstance().overrideOutputAudioPort(.speaker) }
    let u = AVSpeechUtterance(string: text)
    u.voice = Self.voice
    u.rate = AVSpeechUtteranceDefaultSpeechRate * 1.03
    u.volume = Float(volume)
    u.postUtteranceDelay = 0.08
    synth.speak(u)
  }

  func stop() { synth.stopSpeaking(at: .immediate) }

  func show(_ text: String, attention: Bool = false, muted: Bool = false) {
    banner = Banner(text: text, attention: attention, muted: muted)
    bannerTask?.cancel()
    bannerTask = Task { [weak self] in
      try? await Task.sleep(nanoseconds: (attention ? 10 : 5) * 1_000_000_000)
      if !Task.isCancelled { self?.banner = nil }
    }
  }

  private func set(_ on: Bool) {
    guard speaking != on else { return }
    speaking = on
    onSpeaking?(on)
  }

  nonisolated func speechSynthesizer(_ s: AVSpeechSynthesizer, didStart u: AVSpeechUtterance) {
    Task { @MainActor in self.set(true) }
  }

  nonisolated func speechSynthesizer(_ s: AVSpeechSynthesizer, didFinish u: AVSpeechUtterance) {
    Task { @MainActor in if !self.synth.isSpeaking { self.set(false) } }
  }

  nonisolated func speechSynthesizer(_ s: AVSpeechSynthesizer, didCancel u: AVSpeechUtterance) {
    Task { @MainActor in if !self.synth.isSpeaking { self.set(false) } }
  }
}
