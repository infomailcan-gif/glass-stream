import SwiftUI

/// Envanter ve QR: gozlukle okunan cihaz etiketleri; envanterde kayitliysa ad, konum, IP
struct NSInventoryView: View {
  var model: BridgeModel

  var body: some View {
    NSPage(title: "Envanter", subtitle: "Cihaz etiketindeki QR'a bakınca kartı açılır ve kaydedilir.") {
      if let qr = model.itQR {
        let text = qr.0
        let item = qr.1
        NSPanel(title: "SON OKUNAN", trailing: item == nil ? "envanterde yok" : "envanterde") {
          VStack(alignment: .leading, spacing: 8) {
            Text(text).font(NS.mono(14, .semibold)).foregroundStyle(NS.ice).textSelection(.enabled)
            if let item {
              field("Ad", item["ad"] as? String)
              field("Konum", item["konum"] as? String)
              field("IP", item["ip"] as? String)
              field("Not", item["not"] as? String)
            } else {
              Text("Bu kod envanter listesinde kayıtlı değil. PC'de vision/inventory.json dosyasına eklenebilir.")
                .font(.system(size: 12)).foregroundStyle(NS.muted)
            }
          }
        }
      }

      NSPanel(title: "OKUNAN ETİKETLER", trailing: "\(model.qrHistory.count)") {
        if model.qrHistory.isEmpty {
          Text("Henüz QR okunmadı.").font(.system(size: 13)).foregroundStyle(NS.muted)
        } else {
          VStack(spacing: 10) {
            ForEach(model.qrHistory) { q in
              HStack(alignment: .top, spacing: 10) {
                NSRemoteImage(url: q.image.flatMap { model.httpURL($0) })
                  .frame(width: 48, height: 48)
                  .clipShape(RoundedRectangle(cornerRadius: 6))
                VStack(alignment: .leading, spacing: 3) {
                  Text(q.name ?? q.text).font(.system(size: 14, weight: .semibold)).foregroundStyle(NS.text).lineLimit(2)
                  if q.name != nil { Text(q.text).font(NS.mono(10)).foregroundStyle(NS.ice).lineLimit(1) }
                  HStack(spacing: 6) {
                    Text(NSFormat.time(q.time))
                    if let ip = q.ip { Text("· " + ip) }
                    if let p = q.place ?? q.where_ { Text("· " + p).lineLimit(1) }
                  }
                  .font(NS.mono(10)).foregroundStyle(NS.muted)
                }
                Spacer(minLength: 0)
              }
              if q.id != model.qrHistory.last?.id { Divider().overlay(NS.line) }
            }
          }
        }
      }
    }
  }

  @ViewBuilder private func field(_ k: String, _ v: String?) -> some View {
    if let v, !v.isEmpty {
      HStack(alignment: .top) {
        Text(k.uppercased()).font(NS.mono(10, .semibold)).foregroundStyle(NS.muted).frame(width: 64, alignment: .leading)
        Text(v).font(.system(size: 14)).foregroundStyle(NS.text)
      }
    }
  }
}
