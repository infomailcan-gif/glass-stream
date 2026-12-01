import SwiftUI

/// Hata analizi: gozlukle bakilan ekran / cihaz uyari isigi ya da bu PC'nin ekrani
struct NSErrorView: View {
  var model: BridgeModel
  @State private var note = ""
  @State private var open: BridgeModel.ITRecord?

  private var errors: [BridgeModel.ITRecord] { model.itHistory.filter { $0.kind == "error" } }
  private var current: BridgeModel.ITRecord? {
    if let c = model.itCurrent, c.kind == "error" { return c }
    return nil
  }
  private var busy: Bool { current.map { !$0.done } ?? false }

  var body: some View {
    NSPage(title: "Hata analizi", subtitle: "Hata penceresine, mavi ekrana ya da uyarı ışığına bak ve analiz et.") {
      NSPanel(title: "EK BİLGİ (İSTEĞE BAĞLI)") {
        TextField("ör. açılışta çıkıyor, yazıcı sürücüsü…", text: $note, axis: .vertical)
          .font(.system(size: 14)).foregroundStyle(NS.text)
          .lineLimit(1...3)
          .padding(10)
          .background(NS.panelHi, in: RoundedRectangle(cornerRadius: 8))
      }
      NSButton(title: busy ? "ANALİZ EDİLİYOR" : "GÖZLÜKLE HATAYI ANALİZ ET", icon: "eye", color: NS.warn, busy: busy) {
        model.itError(pc: false, text: note)
      }
      .disabled(!model.socketConnected || busy)
      .opacity(model.socketConnected ? 1 : 0.5)
      NSGhostButton(title: "BU PC'NİN EKRANINI ANALİZ ET", icon: "desktopcomputer", color: NS.warn) {
        model.itError(pc: true, text: note)
      }
      .disabled(!model.socketConnected || busy)

      if let c = current {
        NSPanel(title: c.done ? "SONUÇ" : "ANALİZ SÜRÜYOR") {
          VStack(alignment: .leading, spacing: 10) {
            if !c.summary.isEmpty {
              Text(c.summary).font(.system(size: 15, weight: .semibold)).foregroundStyle(NS.text)
            }
            NSReportText(text: c.body, streaming: !c.done)
          }
        }
      }

      if !errors.isEmpty {
        Text("GEÇMİŞ").font(NS.mono(11, .semibold)).foregroundStyle(NS.muted).padding(.top, 6)
        LazyVStack(spacing: 10) {
          ForEach(errors) { r in
            Button { open = r } label: { NSReportRow(model: model, r: r) }.buttonStyle(.plain)
          }
        }
      }
    }
    .sheet(item: $open) { r in NSReportDetail(model: model, r: r) }
  }
}
