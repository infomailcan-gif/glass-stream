import MWDATCamera
import MWDATCore
import Observation
import UIKit

/// Gozluk baglantisi ve kamera akisi. GlassBridge'deki BridgeModel'in kanitlanmis sirasini izler:
/// DeviceSession -> kamera izni -> addCamera -> stream.start -> her kare JPEG.
@Observable
@MainActor
final class GlassCamera {
  var registration: RegistrationState
  var connected = false
  var battery: Int?
  var charging = false
  var worn: Bool?
  var hingesOpen: Bool?
  var sessionState: DeviceSessionState = .idle
  var streamState: StreamState = .stopped
  var running = false
  var preview: UIImage?
  var needsGlassesUpdate = false

  @ObservationIgnored var onFrame: (@Sendable (Data) -> Void)?
  @ObservationIgnored var onError: ((String) -> Void)?
  @ObservationIgnored var beforeStream: (() async -> Void)?  // ses yolu kameradan ONCE kurulmali

  @ObservationIgnored private let wearables: any WearablesInterface
  @ObservationIgnored private let selector: AutoDeviceSelector
  @ObservationIgnored private var session: DeviceSession?
  @ObservationIgnored private var camera: MWDATCamera.Camera?
  @ObservationIgnored private var stream: MWDATCamera.Stream?
  @ObservationIgnored private let sessionBag = ListenerTokenBag()
  @ObservationIgnored private let streamBag = ListenerTokenBag()
  @ObservationIgnored private var photoWaiter: CheckedContinuation<Data?, Never>?
  @ObservationIgnored private var userStopped = true
  @ObservationIgnored private var restarts = 0
  @ObservationIgnored private var photoGen = 0
  @ObservationIgnored let stats = FrameStats()
  @ObservationIgnored let liveQuality = LiveQuality()
  // 12 MP fotograf (SDK'nin ayri Photo yolu)
  var detailProgress: Double?  // aktarim orani (0-1); nil: cekim yok
  @ObservationIgnored private var photoState: PhotoState = .stopped
  @ObservationIgnored private var photoWired = false
  @ObservationIgnored private var detailWaiter: CheckedContinuation<Data?, Never>?
  @ObservationIgnored private var detailGen = 0

  /// Gozluk yayini (Ayarlar > Gozluk). Yayin Bluetooth uzerinden gelir ve bandi dardir: cozunurluk ile kare
  /// hizi ayni anda yukselmez; bant yetmeyince gozluk cozunurlugu kendisi bir basamak dusurur (720 -> 504).
  /// Meta belgesi: daha dusuk kare hizi istemek ayni bantta daha az sikistirilmis (daha net) kare verir.
  enum StreamMode: String, CaseIterable, Identifiable {
    case fast, sharp, smooth, detail
    var id: String { rawValue }
    var title: String {
      switch self {
      case .fast: return "Gecikmesiz · 504p · 15 kare/sn"
      case .sharp: return "Dengeli · 720p · 15 kare/sn"
      case .smooth: return "Akıcı · 504p · 24 kare/sn"
      case .detail: return "Net · 720p · 7 kare/sn"
      }
    }
    var resolution: StreamingResolution { self == .smooth || self == .fast ? .medium : .high }
    var frameRate: UInt { self == .smooth ? 24 : self == .detail ? 7 : 15 }
  }
  /// Varsayilan "Gecikmesiz": 720p ile baslayinca Bluetooth bandi yetmiyor, goruntu 4-5 sn geriden geliyor ve gozluk
  /// cozunurlugu kendisi 360p'ye kadar dusuruyordu (gercek oturum 2026-12-25). Analiz yayin karesinden degil
  /// fotograftan yapildigi icin yayinin isi yalnizca belgeyi fark etmek: dusuk bant, dusuk gecikme.
  /// Anahtar "streamMode2": eski surumde kayitli "sharp" secimi yeni varsayilani ezmesin.
  var streamMode = StreamMode(rawValue: UserDefaults.standard.string(forKey: "streamMode2") ?? "") ?? .fast {
    didSet { UserDefaults.standard.set(streamMode.rawValue, forKey: "streamMode2") }
  }

  init(wearables: any WearablesInterface) {
    self.wearables = wearables
    selector = AutoDeviceSelector(wearables: wearables)
    registration = wearables.registrationState
    Task { [weak self] in
      for await s in wearables.registrationStateStream() { self?.registration = s }
    }
    Task { [weak self] in
      guard let stream = self?.selector.activeDeviceStream() else { return }
      for await id in stream { self?.connected = id != nil }
    }
    // Pil / takili olma durumu oturum acmadan okunabilir (SDK 1.0.1: Device.batteryLevel)
    Task { [weak self] in
      while !Task.isCancelled {
        self?.readDevice()
        try? await Task.sleep(nanoseconds: 5_000_000_000)
      }
    }
  }

  var registered: Bool { registration == .registered }

  private func readDevice() {
    guard let id = selector.activeDevice ?? wearables.devices.first, let d = wearables.deviceForIdentifier(id) else {
      battery = nil
      worn = nil
      return
    }
    AudioRouter.shared.glassesName = d.name  // ses cikisinda gozlugu saatten ayirmak icin
    battery = d.batteryLevel
    charging = d.chargingState == .charging
    worn = d.donState == .unknown ? nil : d.donState == .donned
    hingesOpen = d.hingeState == .unknown ? nil : d.hingeState == .open
  }

  func register() {
    Task {
      do { try await wearables.startRegistration() } catch { onError?(error.localizedDescription) }
    }
  }

  func unregister() {
    Task {
      do { try await wearables.startUnregistration() } catch { onError?(error.localizedDescription) }
    }
  }

  func openGlassesUpdate() {
    Task {
      do {
        try await wearables.openDATGlassesAppUpdate()
        needsGlassesUpdate = false
      } catch { onError?(error.localizedDescription) }
    }
  }

  // MARK: - Akis

  func start() {
    guard !running else { return }
    userStopped = false
    restarts = 0
    open()
  }

  private func open() {
    running = true
    UIApplication.shared.isIdleTimerDisabled = true
    do {
      let s = try wearables.createSession(deviceSelector: selector)
      session = s
      s.statePublisher.listen { [weak self] st in
        Task { @MainActor in self?.sessionChanged(st) }
      }.store(in: sessionBag)
      s.errorPublisher.listen { [weak self] e in
        let update: Bool
        if case .datAppOnTheGlassesUpdateRequired = e { update = true } else { update = false }
        let text = e.localizedDescription
        Task { @MainActor in
          if update { self?.needsGlassesUpdate = true }
          self?.onError?(text)
        }
      }.store(in: sessionBag)
      sessionState = .starting
      try s.start()
    } catch {
      onError?(error.localizedDescription)
      stop()
    }
  }

  func stop() {
    userStopped = true
    teardown()
  }

  private func teardown() {
    camera?.stop()
    camera = nil
    stream = nil
    photoWired = false
    photoState = .stopped
    detailProgress = nil
    deliver(nil)
    deliverDetail(nil)
    session?.stop()
    running = false
    preview = nil
    UIApplication.shared.isIdleTimerDisabled = false
  }

  private func sessionChanged(_ s: DeviceSessionState) {
    sessionState = s
    if s == .started, camera == nil, let session { Task { await self.startCamera(session) } }
    if s == .stopped {
      sessionBag.clear()
      streamBag.clear()
      photoWired = false
      session = nil
      camera = nil
      stream = nil
      streamState = .stopped
      let again = running && !userStopped && restarts < 5
      teardown()
      userStopped = !again
      if again {  // mentese kapanmasi / kopma: artan araliklarla yeniden dene
        restarts += 1
        let wait = UInt64(min(20, 2 * restarts)) * 1_000_000_000
        Task {
          try? await Task.sleep(nanoseconds: wait)
          if !self.userStopped, !self.running { self.open() }
        }
      }
    }
  }

  private func startCamera(_ session: DeviceSession) async {
    do {
      if try await wearables.checkPermissionStatus(.camera) != .granted {
        guard try await wearables.requestPermission(.camera) == .granted else {
          onError?("Kamera izni verilmedi.")
          stop()
          return
        }
      }
    } catch {
      onError?(error.localizedDescription)
      stop()
      return
    }
    await beforeStream?()
    guard running, camera == nil else { return }
    do {
      // Varsayilan: en yuksek cozunurluk, 15 kare/sn (gozlugun kendiliginden inebilecegi en dusuk hiz; bandi rahatlatir)
      let mode = streamMode
      guard let cam = try session.addCamera(config: StreamConfiguration(videoCodec: .raw, resolution: mode.resolution, frameRate: mode.frameRate)) else {
        onError?("Kamera oluşturulamadı. Tekrar deneyin.")
        stop()
        return
      }
      camera = cam
      let st = cam.stream
      stream = st
      st.photoDataPublisher.listen { [weak self] p in
        let d = p.data
        Task { @MainActor in self?.deliver(d) }
      }.store(in: streamBag)
      st.statePublisher.listen { [weak self] s in
        Task { @MainActor in
          self?.streamState = s
          if s == .streaming { self?.restarts = 0 }
        }
      }.store(in: streamBag)
      st.errorPublisher.listen { [weak self] e in
        let photo: Bool
        if case .photoCaptureFailed = e { photo = true } else { photo = false }
        let text = e.localizedDescription
        Task { @MainActor in
          if photo { self?.deliver(nil) } else { self?.onError?(text) }
        }
      }.store(in: streamBag)
      let sink = onFrame
      let stats = self.stats
      let quality = liveQuality
      let previewLimit = RateLimit(30)  // onizleme gelen her kareyi gosterir (eskiden 12 ile sinirliydi: takilma hissi)
      st.videoFramePublisher.listen { [weak self] f in
        guard let img = f.makeUIImage(), let jpeg = img.jpegData(compressionQuality: quality.value) else { return }
        sink?(jpeg)
        stats.add(Int(img.size.width * img.scale), Int(img.size.height * img.scale))
        if previewLimit.allow() { Task { @MainActor in self?.preview = img } }
      }.store(in: streamBag)
      streamState = .starting
      st.start()
    } catch {
      onError?(error.localizedDescription)
      stop()
    }
  }

  // MARK: - Fotograf

  /// Resmi DAT fotografi (1080x1440). Akis acik kalir; gozluk bu sirada yayini kisa sure duraklatir.
  /// SDK'nin ayri fotograf yolu (Camera.photo, 3024x4032'ye kadar) yayin acikken KULLANILAMAZ ("Stream and
  /// Photo cannot use the camera at the same time", Meta) ve aktarimi dakikalar surer: o yol kaldirildi.
  func photo(timeout: Double = 9) async -> Data? {  // 5 sn iken zayif Bluetooth'ta 4-5 sn'lik aktarimlar bosa gidiyordu
    guard let stream, streamState == .streaming, photoWaiter == nil, detailWaiter == nil else { return nil }
    return await withCheckedContinuation { (c: CheckedContinuation<Data?, Never>) in
      photoWaiter = c
      guard stream.capturePhoto(format: .jpeg) else {
        deliver(nil)
        return
      }
      expire(after: timeout)
    }
  }

  /// Zaman asimi yalnizca KENDI istegini kapatir (onceki istegin sayaci sonrakini iptal etmesin)
  private func expire(after seconds: Double) {
    photoGen += 1
    let g = photoGen
    Task { [weak self] in
      try? await Task.sleep(nanoseconds: UInt64(seconds * 1_000_000_000))
      if self?.photoGen == g { self?.deliver(nil) }
    }
  }

  private func deliver(_ d: Data?) {
    guard let w = photoWaiter else { return }
    photoWaiter = nil
    photoGen += 1
    w.resume(returning: d)
  }

  // MARK: - 12 MP fotograf

  /// Gozlugun tam cozunurluklu fotografi (3024x4032). Yayin fotografi 1080x1440 ile sinirli; monitordeki tam sayfa
  /// EKG'de bu mm basina 2-3 piksel eder ve QRS / QT / aks / ST olculemez. SDK'da yayin ile Photo ayni anda
  /// kamerayi kullanamaz (Meta): yayin durdurulur, fotograf cekilir, yayin yeniden baslatilir. Bluetooth'ta
  /// aktarim 10-50 sn surebilir; hizli sonuc (kalp hizi, ritim) bundan ONCE soylenmis olur.
  /// quality: aktarim suresini dosya boyutu belirler (Bluetooth ~25-40 KB/sn). 12 MP "low" ~0,2-0,5 MB, "medium"
  /// ~0,5 MB, "high" 1-1,5 MB (topluluk olcumleri). Sunucu istekle birlikte gonderir; yeniden derlemeden ayarlanir.
  func detailPhoto(resolution: String = "full", quality: String = "low", timeout: Double = 40) async -> Data? {
    guard let camera, let stream, streamState == .streaming, photoWaiter == nil, detailWaiter == nil, detailProgress == nil else { return nil }
    let p = camera.photo
    if !photoWired {
      photoWired = true
      p.statePublisher.listen { [weak self] s in
        Task { @MainActor in self?.photoState = s }
      }.store(in: streamBag)
      p.photoDataPublisher.listen { [weak self] d in
        let data = d.imageData
        Task { @MainActor in self?.deliverDetail(data) }
      }.store(in: streamBag)
      p.errorPublisher.listen { [weak self] e in
        let text = "\(e)"
        Task { @MainActor in
          NSLog("[foto12] hata: \(text)")
          self?.deliverDetail(nil)
        }
      }.store(in: streamBag)
      p.transferProgressPublisher.listen { [weak self] t in
        let f = t.fraction
        Task { @MainActor in if self?.detailProgress != nil { self?.detailProgress = f } }
      }.store(in: streamBag)
    }
    detailProgress = 0
    stream.stop()
    await wait(2.0) { self.streamState == .stopped }
    try? await Task.sleep(nanoseconds: 500_000_000)  // gozluk kamerasi yayin durduktan sonra kisa sure mesgul kaliyor (Meta)
    p.start()
    await wait(5) { self.photoState == .started }
    var data: Data?
    if photoState == .started, running {
      data = await withCheckedContinuation { (c: CheckedContinuation<Data?, Never>) in
        detailWaiter = c
        detailGen += 1
        let g = detailGen
        p.capturePhoto(resolution: PhotoResolution(rawValue: resolution) ?? .full, quality: PhotoQuality(rawValue: quality) ?? .low)
        Task { [weak self] in
          try? await Task.sleep(nanoseconds: UInt64(timeout * 1_000_000_000))
          if self?.detailGen == g { self?.deliverDetail(nil) }
        }
      }
    }
    // Fotograf geldi: yayina donus arka planda yapilir, veri HEMEN dondurulur (yukleme ve analiz 3-4 sn erken baslar)
    Task { @MainActor in
      p.stop()
      await self.wait(3) { self.photoState == .stopped }
      self.detailProgress = nil
      if self.running, self.stream != nil { stream.start() }
    }
    return data
  }

  private func wait(_ seconds: Double, until done: () -> Bool) async {
    let end = Date().addingTimeInterval(seconds)
    while !done(), Date() < end { try? await Task.sleep(nanoseconds: 100_000_000) }
  }

  private func deliverDetail(_ d: Data?) {
    guard let w = detailWaiter else { return }
    detailWaiter = nil
    detailGen += 1
    w.resume(returning: d)
  }
}
