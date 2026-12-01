import SwiftUI

/// Cihaz raporlari: her taramanin fotografi + Claude raporu (marka, port, isik, kablolama, oneri)
struct NSReportsView: View {
  var model: BridgeModel
  @State private var open: BridgeModel.ITRecord?

  private var reports: [BridgeModel.ITRecord] { model.itHistory.filter { $0.kind == "hw" } }

  var body: some View {
    NSPage(title: "Cihaz raporları", subtitle: "Taranan her cihaz fotoğrafıyla saklanır.") {
      if reports.isEmpty {
        NSPanel {
          VStack(alignment: .leading, spacing: 8) {
            Text("Henüz rapor yok").font(NS.mono(13, .semibold)).foregroundStyle(NS.text)
            Text("Tarama sekmesinde bir switch'e, kabinete ya da sunucuya bakıp “Cihazı tara”ya bas. Sesli komutla da olur: “tara”.")
              .font(.system(size: 13)).foregroundStyle(NS.muted)
          }
        }
      } else {
        LazyVStack(spacing: 10) {
          ForEach(reports) { r in
            Button { open = r } label: { NSReportRow(model: model, r: r) }
              .buttonStyle(.plain)
          }
        }
      }
    }
    .sheet(item: $open) { r in NSReportDetail(model: model, r: r) }
  }
}

struct NSReportRow: View {
  var model: BridgeModel
  var r: BridgeModel.ITRecord

  var body: some View {
    HStack(alignment: .top, spacing: 12) {
      NSRemoteImage(url: model.httpURL(r.image))
        .frame(width: 64, height: 84)
        .clipShape(RoundedRectangle(cornerRadius: 6))
        .overlay(RoundedRectangle(cornerRadius: 6).stroke(NS.line, lineWidth: 1))
      VStack(alignment: .leading, spacing: 6) {
        Text(r.summary.isEmpty ? "Rapor hazırlanıyor…" : r.summary)
          .font(.system(size: 14, weight: .semibold)).foregroundStyle(NS.text)
          .lineLimit(3).multilineTextAlignment(.leading)
        HStack(spacing: 8) {
          Text(NSFormat.time(r.time))
          if let p = r.place { Text("· " + p).lineLimit(1) }
        }
        .font(NS.mono(10)).foregroundStyle(NS.muted)
        if let qr = r.qr { Text("QR \(qr)").font(NS.mono(10)).foregroundStyle(NS.ice) }
      }
      Spacer(minLength: 0)
      Image(systemName: "chevron.right").font(.system(size: 12)).foregroundStyle(NS.line).padding(.top, 4)
    }
    .padding(12)
    .background(NS.panel, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    .overlay(RoundedRectangle(cornerRadius: 10, style: .continuous).stroke(NS.line, lineWidth: 1))
  }
}

struct NSReportDetail: View {
  var model: BridgeModel
  var r: BridgeModel.ITRecord
  @Environment(\.dismiss) private var dismiss

  var body: some View {
    ZStack {
      NS.bg.ignoresSafeArea()
      ScrollView {
        VStack(alignment: .leading, spacing: 14) {
          HStack {
            Text(r.kind == "error" ? "HATA ANALİZİ" : "CİHAZ RAPORU").font(NS.mono(12, .bold)).foregroundStyle(NS.ice)
            Spacer()
            Button { dismiss() } label: {
              Image(systemName: "xmark").font(.system(size: 14, weight: .semibold)).foregroundStyle(NS.muted)
            }
          }
          NSRemoteImage(url: model.httpURL(r.image))
            .frame(maxWidth: .infinity)
            .frame(height: 320)
            .clipShape(RoundedRectangle(cornerRadius: 10))
            .overlay(RoundedRectangle(cornerRadius: 10).stroke(NS.line, lineWidth: 1))
          if let url = model.httpURL(r.image) {
            ShareLink(item: url) {
              Label("Fotoğrafı paylaş / kaydet", systemImage: "square.and.arrow.up").font(NS.mono(11, .semibold))
            }
            .tint(NS.ice)
          }
          if !r.summary.isEmpty {
            Text(r.summary).font(.system(size: 17, weight: .semibold)).foregroundStyle(NS.text)
          }
          if let u = r.urgent {
            Text("ACİL: " + u).font(NS.mono(12, .bold)).foregroundStyle(NS.alert)
          }
          HStack(spacing: 10) {
            Text(NSFormat.time(r.time))
            if let s = r.seconds { Text(String(format: "%.1f sn", s)) }
            if let p = r.place { Text(p).lineLimit(1) }
          }
          .font(NS.mono(10)).foregroundStyle(NS.muted)
          if let qr = r.qr { Text("QR / cihaz kimliği: \(qr)").font(NS.mono(11)).foregroundStyle(NS.ice) }
          Divider().overlay(NS.line)
          NSReportText(text: r.body, streaming: !r.done)
        }
        .padding(16)
      }
    }
    .preferredColorScheme(.dark)
  }
}
