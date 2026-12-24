import AVFoundation
import Observation
import Speech

/// "Prompt Ver" konusma girisi. Mikrofon YALNIZCA listen() ile stop() arasinda aciktir.
///  1. Telefon Turkce'yi cihaz ustunde taniyabiliyorsa ses telefondan hic cikmaz.
///  2. Taniyamiyorsa ses Apple'a DEGIL, TLS ile kendi bilgisayarina gider (/ws/voice).
/// Gozluk mikrofonu (HFP) bagliysa o, degilse iPhone mikrofonu kullanilir.
@Observable
@MainActor
final class VoiceInput {
  enum Mode { case question, stopWords }

  private(set) var listening = false
  private(set) var text = ""
  private(set) var level: Float = 0
  private(set) var engineName = ""
  var muted = false
  var echoCancel = UserDefaults.standard.bool(forKey: "echoCancel") {
    didSet { UserDefaults.standard.set(echoCancel, forKey: "echoCancel") }
  }
  @ObservationIgnored var onFinal: ((String) -> Void)?
  @ObservationIgnored var onStopWord: (() -> Void)?
  @ObservationIgnored var onError: ((String) -> Void)?
  @ObservationIgnored var config: ServerConfig?

  @ObservationIgnored private let recognizer = SFSpeechRecognizer(locale: Locale(identifier: "tr-TR"))
  @ObservationIgnored private var engine = AVAudioEngine()
  @ObservationIgnored private var request: SFSpeechAudioBufferRecognitionRequest?
  @ObservationIgnored private var task: SFSpeechRecognitionTask?
  @ObservationIgnored private var socket: PinnedSocket?
  @ObservationIgnored private var silence: Task<Void, Never>?
  @ObservationIgnored private var generation = 0
  @ObservationIgnored private var mode = Mode.question
  @ObservationIgnored private var holding = false
  @ObservationIgnored private var tapped = false

  var onDevice: Bool { recognizer?.supportsOnDeviceRecognition == true && recognizer?.isAvailable == true }

  func permissions() async -> Bool {
    guard await AVAudioApplication.requestRecordPermission() else { return false }
    guard onDevice else { return true }  // sunucu yolu konusma tanima izni istemez
    let ok = await withCheckedContinuation { c in SFSpeechRecognizer.requestAuthorization { c.resume(returning: $0 == .authorized) } }
    return ok
  }

  /// holding: bas-konus; parmak kalkana kadar sessizlikte kapanmaz
  func listen(_ m: Mode = .question, holding h: Bool = false) async {
    stop()
    guard await permissions() else {
      onError?("Mikrofon izni verilmedi. Ayarlar > HealthVision'dan açın.")
      return
    }
    mode = m
    holding = h
    if m == .stopWords && !onDevice { return }  // kesme kelimesi icin ses surekli aga gonderilmez
    generation += 1
    let gen = generation
    text = ""
    AudioRouter.shared.activate()
    engine = AVAudioEngine()
    let input = engine.inputNode
    if echoCancel { try? input.setVoiceProcessingEnabled(true) }
    let fmt = input.outputFormat(forBus: 0)
    guard fmt.sampleRate > 0, fmt.channelCount > 0 else {
      onError?("Mikrofon kullanılamıyor.")
      return
    }
    if onDevice { startApple(gen) } else { guard startServer() else { return } }
    let req = request
    let sock = socket
    let conv = sock == nil ? nil : PCM16Converter(from: fmt)
    input.installTap(onBus: 0, bufferSize: 2048, format: fmt) { @Sendable [weak self] buf, _ in
      let lv = buf.rms
      Task { @MainActor in self?.level = lv }
      if let req { req.append(buf) } else if let d = conv?.convert(buf) { sock?.send(data: d) }
    }
    tapped = true
    engine.prepare()
    do { try engine.start() } catch {
      input.removeTap(onBus: 0)
      tapped = false
      onError?("Mikrofon başlatılamadı: \(error.localizedDescription)")
      return
    }
    listening = true
  }

  private func startApple(_ gen: Int) {
    let r = SFSpeechAudioBufferRecognitionRequest()
    r.shouldReportPartialResults = true
    r.requiresOnDeviceRecognition = true  // ses Apple sunucusuna GITMEZ
    r.addsPunctuation = true
    r.contextualStrings = ["EKG", "QRS", "QTc", "PR aralığı", "troponin", "hemogram", "kreatinin", "kalsiyum", "potasyum", "TSH", "CRP", "derivasyon", "referans aralığı"]
    request = r
    engineName = "Telefonda"
    task = recognizer?.recognitionTask(with: r) { [weak self] res, err in
      let t = res?.bestTranscription.formattedString
      let final = res?.isFinal ?? false
      let failed = err != nil
      Task { @MainActor in
        guard let self, gen == self.generation, self.listening else { return }
        if let t { self.heard(t) }
        if final || (failed && !self.text.isEmpty) { self.finish() } else if failed { self.stop() }
      }
    }
  }

  private func startServer() -> Bool {
    guard let config else {
      onError?("Sunucu eşleştirilmemiş; konuşma tanınamıyor.")
      return false
    }
    let s = PinnedSocket(config, path: "ws/voice")
    let gen = generation
    s.onText = { [weak self] raw in
      guard let d = raw.data(using: .utf8), let o = try? JSONSerialization.jsonObject(with: d) as? [String: Any], o["type"] as? String == "hv_transcript" else { return }
      let t = o["text"] as? String ?? ""
      let final = o["final"] as? Bool ?? false
      Task { @MainActor in
        guard let self, gen == self.generation else { return }
        self.text = t
        if final { self.finish() }
      }
    }
    s.connect()
    socket = s
    engineName = "Kendi bilgisayarında"
    return true
  }

  private func heard(_ t: String) {
    if mode == .stopWords {
      let w = Set(t.lowercased(with: Locale(identifier: "tr-TR")).split(whereSeparator: { !$0.isLetter }).map(String.init))
      if !w.isDisjoint(with: ["dur", "sus", "yeter", "durdur", "sustur", "kes"]) { onStopWord?() }
      return
    }
    text = t
    guard !holding else { return }
    silence?.cancel()  // VAD: 1,3 sn yeni kelime gelmezse soru bitmistir
    silence = Task { [weak self] in
      try? await Task.sleep(nanoseconds: 1_300_000_000)
      if !Task.isCancelled { self?.finish() }
    }
  }

  /// Bas-konus birakildi
  func release() {
    guard listening else { return }
    holding = false
    if let socket { socket.send(["type": "end"]) } else { finish() }
  }

  private func finish() {
    let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
    stop()
    if mode == .question, t.count > 1 { onFinal?(t) }
  }

  func stop() {
    generation += 1
    silence?.cancel()
    if engine.isRunning { engine.stop() }
    if tapped {
      engine.inputNode.removeTap(onBus: 0)
      tapped = false
    }
    request?.endAudio()
    request = nil
    task?.cancel()
    task = nil
    socket?.close()
    socket = nil
    listening = false
    level = 0
  }
}

private final class Once: @unchecked Sendable { var used = false }

/// Mikrofon tamponunu 16 kHz mono PCM16'ya cevirir (ses parcacigindan cagrilir)
final class PCM16Converter: @unchecked Sendable {
  private let conv: AVAudioConverter
  private let out: AVAudioFormat
  private let ratio: Double

  init?(from f: AVAudioFormat) {
    guard let o = AVAudioFormat(commonFormat: .pcmFormatInt16, sampleRate: 16000, channels: 1, interleaved: true), let c = AVAudioConverter(from: f, to: o) else { return nil }
    out = o
    conv = c
    ratio = 16000 / f.sampleRate
  }

  func convert(_ b: AVAudioPCMBuffer) -> Data? {
    guard let o = AVAudioPCMBuffer(pcmFormat: out, frameCapacity: AVAudioFrameCount(Double(b.frameLength) * ratio) + 32) else { return nil }
    let once = Once()
    var err: NSError?
    conv.convert(to: o, error: &err) { _, st in
      if once.used {
        st.pointee = .noDataNow
        return nil
      }
      once.used = true
      st.pointee = .haveData
      return b
    }
    guard err == nil, o.frameLength > 0, let p = o.int16ChannelData else { return nil }
    return Data(bytes: p[0], count: Int(o.frameLength) * 2)
  }
}

extension AVAudioPCMBuffer {
  var rms: Float {
    guard let d = floatChannelData, frameLength > 0 else { return 0 }
    var s: Float = 0
    for i in Swift.stride(from: 0, to: Int(frameLength), by: 4) { s += d[0][i] * d[0][i] }
    return min(1, (s / Float(frameLength / 4 + 1)).squareRoot() * 8)
  }
}
