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

  /// Gozluk yayini (Ayarlar > Gozluk). Yayin Bluetooth uzerinden gelir ve bandi dardir: cozunurluk ile kare
  /// hizi ayni anda yukselmez; bant yetmeyince gozluk cozunurlugu kendisi bir basamak dusurur (720 -> 504).
  /// Meta belgesi: daha dusuk kare hizi istemek ayni bantta daha az sikistirilmis (daha net) kare verir.
  enum StreamMode: String, CaseIterable, Identifiable {
    case sharp, smooth, detail
    var id: String { rawValue }
    var title: String {
      switch self {
      case .sharp: return "Dengeli · 720p · 15 kare/sn"
      case .smooth: return "Akıcı · 504p · 24 kare/sn"
      case .detail: return "Net · 720p · 7 kare/sn"
      }
    }
    var resolution: StreamingResolution { self == .smooth ? .medium : .high }
    var frameRate: UInt { self == .smooth ? 24 : self == .detail ? 7 : 15 }
  }
  var streamMode = StreamMode(rawValue: UserDefaults.standard.string(forKey: "streamMode") ?? "") ?? .sharp {
    didSet { UserDefaults.standard.set(streamMode.rawValue, forKey: "streamMode") }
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
    deliver(nil)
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
      let previewLimit = RateLimit(30)  // onizleme gelen her kareyi gosterir (eskiden 12 ile sinirliydi: takilma hissi)
      st.videoFramePublisher.listen { [weak self] f in
        guard let img = f.makeUIImage(), let jpeg = img.jpegData(compressionQuality: 0.6) else { return }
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
  func photo(timeout: Double = 5) async -> Data? {
    guard let stream, streamState == .streaming, photoWaiter == nil else { return nil }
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
}
