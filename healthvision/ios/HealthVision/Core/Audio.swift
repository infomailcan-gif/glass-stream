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
  @ObservationIgnored var onLostPrivateRoute: (() -> Void)?

  private init() {
    NotificationCenter.default.addObserver(forName: AVAudioSession.routeChangeNotification, object: nil, queue: .main) { [weak self] _ in
      Task { @MainActor in self?.refresh() }
    }
    NotificationCenter.default.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { [weak self] n in
      let ended = (n.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt) == AVAudioSession.InterruptionType.ended.rawValue
      Task { @MainActor in
        self?.active = false
        if ended { self?.activate() }
      }
    }
    refresh()
  }

  private static var options: AVAudioSession.CategoryOptions {
    // .defaultToSpeaker BILEREK yok: gozluk koparsa ses hoparlore dusmesin
    #if compiler(>=6.2)
      return [.allowBluetoothHFP, .allowBluetoothA2DP, .duckOthers]
    #else
      return [.allowBluetooth, .allowBluetoothA2DP, .duckOthers]
    #endif
  }

  /// Gozluk HFP girisi secilirse cikis da gozluge gider. Kamera acikken A2DP gozlukte susturuldugu
  /// icin (Meta SDK sorunu #358) tarama sirasinda HFP kullanilir.
  func activate() {
    let s = AVAudioSession.sharedInstance()
    do {
      try s.setCategory(.playAndRecord, mode: .default, options: Self.options)
      try s.setActive(true)
      active = true
      if let hfp = s.availableInputs?.first(where: { $0.portType == .bluetoothHFP }) { try s.setPreferredInput(hfp) }
    } catch {
      active = false
      NSLog("[audio] oturum ayarlanamadi: \(error)")
    }
    refresh()
  }

  /// Her cumlede oturumu yeniden kurmak suren konusmayi kesebiliyor: yalnizca kurulu degilse kur.
  func ensureActive() {
    if active, AVAudioSession.sharedInstance().category == .playAndRecord { refresh() } else { activate() }
  }

  /// DAT belgesi: once HFP, yol oturunca kamera. Ters sira sesi sessizce bozabiliyor.
  func prepareBeforeCamera() async {
    activate()
    guard AVAudioSession.sharedInstance().availableInputs?.contains(where: { $0.portType == .bluetoothHFP }) == true else { return }
    for _ in 0..<10 {
      if AVAudioSession.sharedInstance().currentRoute.inputs.contains(where: { $0.portType == .bluetoothHFP }) { break }
      try? await Task.sleep(nanoseconds: 200_000_000)
    }
    refresh()
  }

  private func refresh() {
    let r = AVAudioSession.sharedInstance().currentRoute
    let safe: Set<AVAudioSession.Port> = [.bluetoothHFP, .bluetoothA2DP, .bluetoothLE, .headphones, .usbAudio]
    let was = isPrivate
    isPrivate = !r.outputs.isEmpty && r.outputs.allSatisfy { safe.contains($0.portType) }
    outputName = r.outputs.first.map { isPrivate ? $0.portName : "Telefon" } ?? "Ses çıkışı yok"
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
