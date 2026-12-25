import Foundation

/// Yeniden baglanan, sertifikasi sabitlenmis WebSocket.
class PinnedSocket: @unchecked Sendable {
  fileprivate let lock = NSLock()
  private let config: ServerConfig
  private let path: String
  private let delegate: PinningDelegate
  private let session: URLSession
  private var task: URLSessionWebSocketTask?
  private var wanted = false
  private var delay: Double = 1
  var onConnection: (@Sendable (Bool) -> Void)?
  var onText: (@Sendable (String) -> Void)?

  init(_ c: ServerConfig, path: String) {
    config = c
    self.path = path
    delegate = PinningDelegate(fingerprint: c.fingerprint)
    let s = URLSessionConfiguration.ephemeral
    s.waitsForConnectivity = false
    session = URLSession(configuration: s, delegate: delegate, delegateQueue: nil)
    delegate.onOpen = { [weak self] t in self?.opened(t) }
    delegate.onClose = { [weak self] t in self?.dropped(t) }
  }

  func connect() {
    lock.lock()
    let start = !wanted
    wanted = true
    lock.unlock()
    if start { open() }
  }

  func close() {
    lock.lock()
    wanted = false
    let t = task
    task = nil
    lock.unlock()
    t?.cancel(with: .goingAway, reason: nil)
    reset()
    onConnection?(false)
    session.finishTasksAndInvalidate()
  }

  /// Alt sinif: baglanti koptugunda sayaçlari sifirla
  func reset() {}
  func received(_ text: String) { onText?(text) }

  fileprivate var current: URLSessionWebSocketTask? {
    lock.lock()
    defer { lock.unlock() }
    return task
  }

  private func open() {
    lock.lock()
    guard wanted else { lock.unlock(); return }
    var r = URLRequest(url: config.socketBase.appendingPathComponent(path))
    r.setValue("Bearer \(config.token)", forHTTPHeaderField: "Authorization")
    r.timeoutInterval = 10
    let t = session.webSocketTask(with: r)
    t.maximumMessageSize = 16 * 1024 * 1024
    task = t
    lock.unlock()
    reset()
    t.resume()
    listen(t)
  }

  private func opened(_ t: URLSessionWebSocketTask) {
    lock.lock()
    delay = 1
    lock.unlock()
    onConnection?(true)
  }

  private func listen(_ t: URLSessionWebSocketTask) {
    t.receive { [weak self] r in
      guard let self else { return }
      switch r {
      case .success(let m):
        if case .string(let s) = m { self.received(s) }
        self.listen(t)
      case .failure:
        self.dropped(t)
      }
    }
  }

  fileprivate func dropped(_ t: URLSessionTask) {
    lock.lock()
    guard task === t else { lock.unlock(); return }
    task = nil
    let retry = wanted
    let wait = delay
    delay = min(delay * 1.6, 12)
    lock.unlock()
    t.cancel()
    reset()
    onConnection?(false)
    if retry { DispatchQueue.global().asyncAfter(deadline: .now() + wait) { [weak self] in self?.open() } }
  }

  func send(_ obj: [String: Any]) {
    guard let d = try? JSONSerialization.data(withJSONObject: obj), let s = String(data: d, encoding: .utf8) else { return }
    current?.send(.string(s)) { _ in }
  }

  func send(data: Data) { current?.send(.data(data)) { _ in } }
}

/// Kare gonderici. GlassBridge'deki FrameUploader ile ayni protokol ("seq" + JPEG, "ack" geri basinci),
/// farki TLS + cihaz jetonu. Ag yavassa yeni kare ATILIR, gecikme birikmez.
final class FrameLink: PinnedSocket, @unchecked Sendable {
  private var inFlight = 0
  private var lastAck = Date()
  private var seq = 0
  private var sent = 0
  private var pingAt: [Int: Date] = [:]
  private(set) var rttMs: Double = 0
  let maxInFlight = 2

  init(_ c: ServerConfig) { super.init(c, path: "ingest") }

  override func reset() {
    lock.lock()
    inFlight = 0
    pingAt.removeAll()
    lock.unlock()
  }

  override func received(_ text: String) {
    guard text.hasPrefix("{\"type\":\"ack\"") else { return }
    lock.lock()
    inFlight = max(0, inFlight - 1)
    lastAck = Date()
    if let k = pingAt.keys.min(), let t = pingAt.removeValue(forKey: k) { rttMs = 0.8 * rttMs + 0.2 * Date().timeIntervalSince(t) * 1000 }
    lock.unlock()
  }

  func push(_ jpeg: Data) {
    guard let t = current else { return }
    lock.lock()
    if inFlight >= maxInFlight, Date().timeIntervalSince(lastAck) > 2 { inFlight = 0; pingAt.removeAll() }
    guard inFlight < maxInFlight else { lock.unlock(); return }
    inFlight += 1
    seq += 1
    sent += 1
    let n = seq
    let now = Date()
    pingAt[n] = now
    lock.unlock()
    // "t": karenin telefondaki zamani (ms). Vizit'te nabiz bu zamana gore hesaplanir; ag oynakligi olcumu bozmaz
    t.send(.string("{\"type\":\"seq\",\"n\":\(n),\"t\":\(Int64(now.timeIntervalSince1970 * 1000))}")) { _ in }
    t.send(.data(jpeg)) { _ in }
  }

  func takeSent() -> Int {
    lock.lock()
    defer { sent = 0; lock.unlock() }
    return sent
  }
}

/// Gozlukten gelen karelerin GERCEK boyutu ve hizi. Bant yetmeyince gozluk cozunurlugu kendisi dusurur;
/// istenenle gelen farkli olabilir (kare parcacigindan yazilir, ana parcaciktan saniyede bir okunur).
final class FrameStats: @unchecked Sendable {
  private let lock = NSLock()
  private var n = 0
  private var w = 0
  private var h = 0

  func add(_ width: Int, _ height: Int) {
    lock.lock()
    n += 1
    w = width
    h = height
    lock.unlock()
  }

  func take() -> (fps: Int, w: Int, h: Int) {
    lock.lock()
    defer { n = 0; lock.unlock() }
    return (n, w, h)
  }
}

/// Saniyede en fazla N kez izin verir
/// Canli karenin JPEG kalitesi. Nabiz, ten renginde binde birkaclik degisimdir ve sikistirma onu siler: Vizit'te yuksek.
final class LiveQuality: @unchecked Sendable {
  static let scan: CGFloat = 0.6
  static let visit: CGFloat = 0.92
  private let lock = NSLock()
  private var q = LiveQuality.scan
  var value: CGFloat {
    get { lock.lock(); defer { lock.unlock() }; return q }
    set { lock.lock(); q = newValue; lock.unlock() }
  }
}

final class RateLimit: @unchecked Sendable {
  private let lock = NSLock()
  private var last = Date.distantPast
  private let interval: Double
  init(_ perSecond: Double) { interval = 1 / perSecond }
  func allow() -> Bool {
    lock.lock()
    defer { lock.unlock() }
    guard Date().timeIntervalSince(last) >= interval else { return false }
    last = Date()
    return true
  }
}
