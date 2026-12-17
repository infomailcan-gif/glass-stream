import CryptoKit
import Foundation
import Security

/// Eslestirilmis HealthVision sunucusu. Jeton ve sertifika parmak izi yalnizca Anahtar Zinciri'nde durur.
struct ServerConfig: Codable, Equatable {
  var host: String
  var port: Int
  var fingerprint: String  // sunucu sertifikasinin SHA-256'si (hex)
  var token: String

  var base: URL { URL(string: "https://\(host):\(port)")! }
  var socketBase: URL { URL(string: "wss://\(host):\(port)")! }
}

enum Keychain {
  private static let query: [String: Any] = [
    kSecClass as String: kSecClassGenericPassword,
    kSecAttrService as String: "com.glassstream.healthvision",
    kSecAttrAccount as String: "server",
  ]

  static func load() -> ServerConfig? {
    var q = query
    q[kSecReturnData as String] = true
    var out: AnyObject?
    guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess, let d = out as? Data else { return nil }
    return try? JSONDecoder().decode(ServerConfig.self, from: d)
  }

  static func save(_ c: ServerConfig?) {
    SecItemDelete(query as CFDictionary)
    guard let c, let d = try? JSONEncoder().encode(c) else { return }
    var q = query
    q[kSecValueData as String] = d
    q[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
    SecItemAdd(q as CFDictionary, nil)
  }
}

/// Yalnizca eslestirilen sunucunun sertifikasini kabul eder (pinning). CA zinciri kullanilmaz.
final class PinningDelegate: NSObject, URLSessionWebSocketDelegate, @unchecked Sendable {
  let fingerprint: String
  var onOpen: (@Sendable (URLSessionWebSocketTask) -> Void)?
  var onClose: (@Sendable (URLSessionTask) -> Void)?

  init(fingerprint: String) { self.fingerprint = fingerprint.lowercased() }

  static func check(_ challenge: URLAuthenticationChallenge, _ fingerprint: String) -> (URLSession.AuthChallengeDisposition, URLCredential?) {
    guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust,
      let trust = challenge.protectionSpace.serverTrust,
      let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate], let leaf = chain.first
    else { return (.cancelAuthenticationChallenge, nil) }
    let hash = SHA256.hash(data: SecCertificateCopyData(leaf) as Data).map { String(format: "%02x", $0) }.joined()
    return hash == fingerprint ? (.useCredential, URLCredential(trust: trust)) : (.cancelAuthenticationChallenge, nil)
  }

  func urlSession(_ session: URLSession, didReceive challenge: URLAuthenticationChallenge,
                  completionHandler: @escaping @Sendable (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
    let r = Self.check(challenge, fingerprint)
    completionHandler(r.0, r.1)
  }

  func urlSession(_ session: URLSession, webSocketTask: URLSessionWebSocketTask, didOpenWithProtocol protocol: String?) {
    onOpen?(webSocketTask)
  }

  func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
    onClose?(task)
  }
}

struct APIError: LocalizedError {
  let message: String
  var errorDescription: String? { message }
}

/// REST istemcisi
final class API: @unchecked Sendable {
  let config: ServerConfig
  let session: URLSession
  private let delegate: PinningDelegate

  init(_ c: ServerConfig) {
    config = c
    delegate = PinningDelegate(fingerprint: c.fingerprint)
    let s = URLSessionConfiguration.ephemeral  // saglik verisi disk onbellegine yazilmasin
    s.timeoutIntervalForRequest = 30
    s.urlCache = nil
    session = URLSession(configuration: s, delegate: delegate, delegateQueue: nil)
  }

  deinit { session.finishTasksAndInvalidate() }

  func request(_ path: String, _ method: String = "GET", query: [String: String] = [:], body: Data? = nil, type: String = "application/json") -> URLRequest {
    var c = URLComponents(url: config.base, resolvingAgainstBaseURL: false)!
    c.path = "/api" + path
    if !query.isEmpty { c.queryItems = query.map { URLQueryItem(name: $0.key, value: $0.value) } }
    var r = URLRequest(url: c.url!)
    r.httpMethod = method
    r.setValue("Bearer \(config.token)", forHTTPHeaderField: "Authorization")
    if let body {
      r.httpBody = body
      r.setValue(type, forHTTPHeaderField: "Content-Type")
    }
    return r
  }

  func data(_ r: URLRequest) async throws -> Data {
    let (d, resp) = try await session.data(for: r)
    let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
    guard (200..<300).contains(code) else {
      let m = (try? JSONSerialization.jsonObject(with: d) as? [String: Any])?["detail"] as? String
      throw APIError(message: m ?? "Sunucu hatası (\(code))")
    }
    return d
  }

  func get<T: Decodable>(_ path: String, query: [String: String] = [:]) async throws -> T {
    try JSONDecoder().decode(T.self, from: try await data(request(path, query: query)))
  }

  func send<T: Decodable>(_ path: String, _ method: String, json: [String: Any] = [:]) async throws -> T {
    let b = try JSONSerialization.data(withJSONObject: json)
    return try JSONDecoder().decode(T.self, from: try await data(request(path, method, body: b)))
  }

  func file(_ record: String, _ name: String) async throws -> Data { try await data(request("/records/\(record)/files/\(name)")) }

  /// Eslestirme: QR'daki tek kullanimlik kodu kalici cihaz jetonuna cevirir.
  static func pair(_ url: URL, deviceName: String) async throws -> ServerConfig {
    guard let c = URLComponents(url: url, resolvingAgainstBaseURL: false), c.scheme == "healthvision", c.host == "pair" else {
      throw APIError(message: "Bu bir HealthVision eşleştirme bağlantısı değil.")
    }
    func v(_ n: String) -> String? { c.queryItems?.first { $0.name == n }?.value }
    guard let host = v("host"), let port = v("port").flatMap(Int.init), let fp = v("fp"), fp.count == 64, let code = v("code"),
      host.range(of: #"^[A-Za-z0-9.\-]+$"#, options: .regularExpression) != nil
    else { throw APIError(message: "Eşleştirme bağlantısı eksik. Panelde yeni QR kodu oluşturun.") }
    let tmp = API(ServerConfig(host: host, port: port, fingerprint: fp, token: ""))
    struct R: Decodable { let token: String }
    let r: R = try await tmp.send("/pair", "POST", json: ["code": code, "name": deviceName])
    return ServerConfig(host: host, port: port, fingerprint: fp, token: r.token)
  }
}
