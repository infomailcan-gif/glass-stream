import Charts
import SwiftUI

struct RecordRow: View {
  let record: Record
  var body: some View {
    HStack(spacing: 12) {
      RecordImage(record: record.id, contentMode: .fill, maxPixel: 240).frame(width: 62, height: 50).clipShape(RoundedRectangle(cornerRadius: 8))
      VStack(alignment: .leading, spacing: 2) {
        Text(record.title).font(.subheadline.weight(.semibold)).foregroundStyle(HV.text).lineLimit(1)
        Text(record.explanation?.summary ?? record.error ?? "").font(.caption).foregroundStyle(HV.mute).lineLimit(2).multilineTextAlignment(.leading)
        Text(HV.date(record.date)).font(.caption2).foregroundStyle(HV.mute)
      }
      Spacer(minLength: 0)
      Image(systemName: "chevron.right").font(.caption).foregroundStyle(HV.gray)
    }
    .contentShape(Rectangle())
  }
}

struct RecordsView: View {
  @Environment(AppModel.self) private var app
  let kind: String

  var body: some View {
    let items = app.records.filter { $0.kind == kind && !$0.archived }
    Screen(title: kind == "ecg" ? "EKG" : "Tahliller") {
      if items.isEmpty {
        EmptyNote(icon: kind == "ecg" ? "waveform.path.ecg" : "testtube.2", title: kind == "ecg" ? "Henüz EKG yok" : "Henüz tahlil yok",
                  text: "Taramayı başlatın ve belgeye birkaç saniye sabit bakın. Sonuç buraya kendiliğinden eklenir.")
      }
      ForEach(items) { r in Card { NavigationLink { RecordDetailView(id: r.id) } label: { RecordRow(record: r) }.buttonStyle(.plain) } }
    }
    .refreshable { await app.refresh() }
  }
}

struct EmptyNote: View {
  var icon: String
  var title: String
  var text: String
  var body: some View {
    VStack(spacing: 8) {
      Image(systemName: icon).font(.largeTitle).foregroundStyle(HV.gray)
      Text(title).font(.headline)
      Text(text).font(.subheadline).foregroundStyle(HV.mute).multilineTextAlignment(.center)
    }
    .padding(.vertical, 60).padding(.horizontal, 24)
  }
}

// MARK: - Medical Analysis Card

struct RecordDetailView: View {
  @Environment(AppModel.self) private var app
  @Environment(\.dismiss) private var dismiss
  let id: String
  var closable = false
  @State private var zoom = false
  @State private var detail = false
  @State private var comparison: Comparison?
  @State private var confirmDelete = false
  @State private var share: ShareFile?

  struct ShareFile: Identifiable {
    let id = UUID()
    let url: URL
  }

  private var record: Record? { app.records.first { $0.id == id } ?? (app.opened?.id == id ? app.opened : nil) }

  var body: some View {
    Group {
      if let r = record { content(r) } else { EmptyNote(icon: "trash", title: "Kayıt bulunamadı", text: "Bu kayıt silinmiş olabilir.") }
    }
    .toolbar { if closable { ToolbarItem(placement: .cancellationAction) { Button("Kapat") { dismiss() } } } }
    .fullScreenCover(isPresented: $zoom) { ZoomView(record: id) }
    .sheet(item: $share) { s in ShareSheet(items: [s.url]) }
    .confirmationDialog("Kayıt ve fotoğrafı kalıcı olarak silinsin mi?", isPresented: $confirmDelete, titleVisibility: .visible) {
      Button("Kalıcı olarak sil", role: .destructive) { if let r = record { app.delete(r); dismiss() } }
      Button("Vazgeç", role: .cancel) {}
    } message: { Text("Bu işlem geri alınamaz.") }
  }

  private func content(_ r: Record) -> some View {
    Screen(title: r.title) {
      RecordImage(record: r.id).frame(maxWidth: .infinity, minHeight: 180, maxHeight: 340)
        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(alignment: .bottomTrailing) { Image(systemName: "plus.magnifyingglass").padding(10).background(HV.bg.opacity(0.7), in: Circle()).padding(10) }
        .onTapGesture { zoom = true }
        .accessibilityLabel("Orijinal belge fotoğrafı").accessibilityAddTraits(.isButton)
      Card {
        StatusRow(name: "Tarama", value: HV.date(r.date), on: true)
        StatusRow(name: "Kaynak", value: r.sourceText, on: r.source == "video_frame" ? nil : true)
        StatusRow(name: "Görüntü kalitesi", value: (r.quality_label ?? "-") + (r.quality.map { " · \(Int($0.score * 100))" } ?? ""), on: r.quality_label == "düşük" ? nil : true)
        if let x = r.ecg?.reliability { StatusRow(name: "Ölçüm güvenilirliği", value: x == "high" ? "Yüksek" : x == "medium" ? "Orta" : "Düşük", on: x == "low" ? nil : true) }
        if let c = r.lab?.ocr_confidence { StatusRow(name: "OCR güvenilirliği", value: "%\(Int(c * 100))", on: c < 0.85 ? nil : true) }
      }
      if let e = r.ecg { ECGSection(record: r, ecg: e, detail: detail) }
      if let l = r.lab { LabSection(record: r, lab: l) }
      if let x = r.explanation { ExplanationCard(x: x, detail: detail || r.kind != "ecg") }
      if let c = comparison { ComparisonCard(c: c) }
      actions(r)
      Text(r.model ?? "").font(.caption2).foregroundStyle(HV.mute).frame(maxWidth: .infinity, alignment: .leading)
    }
    .navigationBarTitleDisplayMode(.inline)
  }

  private func actions(_ r: Record) -> some View {
    VStack(spacing: 10) {
      Button { app.openAssistant(about: r) } label: { Label("Prompt Ver", systemImage: "mic.fill") }.buttonStyle(PrimaryButton())
      LazyVGrid(columns: [GridItem(.flexible(), spacing: 10), GridItem(.flexible())], spacing: 10) {
        if r.kind == "ecg" { Button { withAnimation { detail.toggle() } } label: { Label(detail ? "Kısa görünüm" : "Detaylı analiz", systemImage: "list.bullet.rectangle") } }
        Button { app.speaker.speaking ? app.speaker.stop() : app.readAloud(r) } label: { Label(app.speaker.speaking ? "Sesi durdur" : "Sesli açıkla", systemImage: app.speaker.speaking ? "stop.fill" : "speaker.wave.2") }
        Button { app.run { api in comparison = try await api.get("/records/\(r.id)/compare") } } label: { Label("Öncekiyle karşılaştır", systemImage: "arrow.left.arrow.right") }
        Button { pdf(r) } label: { Label("PDF oluştur", systemImage: "doc.richtext") }
        Button { app.setArchived(r, !r.archived) } label: { Label(r.archived ? "Arşivden çıkar" : "Arşivle", systemImage: "archivebox") }
        Button { confirmDelete = true } label: { Label("Sil", systemImage: "trash").foregroundStyle(HV.red) }
      }
      .buttonStyle(QuietButton())
    }
  }

  private func pdf(_ r: Record) {
    app.run { api in
      let d = try await api.data(api.request("/records/\(r.id)/export.pdf"))
      let u = FileManager.default.temporaryDirectory.appendingPathComponent("\(r.id).pdf")
      try d.write(to: u, options: [.atomic, .completeFileProtection])
      share = ShareFile(url: u)
    }
  }
}

struct ExplanationCard: View {
  let x: Explanation
  var detail: Bool
  var body: some View {
    Card(title: "Yapay zekâ ön değerlendirmesi") {
      Text(x.summary).font(.body).foregroundStyle(HV.text)
      ForEach(Array(x.sections.enumerated()), id: \.offset) { _, s in
        if detail || s.title.hasPrefix("Potansiyel") || s.title.hasPrefix("Belirsiz") || s.title.hasPrefix("Sınır") {
          VStack(alignment: .leading, spacing: 5) {
            Text(s.title).font(.subheadline.weight(.semibold)).foregroundStyle(HV.accent)
            if let t = s.text { Text(t) }
            ForEach(s.items ?? [], id: \.self) { i in
              HStack(alignment: .firstTextBaseline, spacing: 8) {
                Circle().fill(HV.gray).frame(width: 4, height: 4)
                Text(i)
              }
            }
          }
          .font(.subheadline).foregroundStyle(HV.text)
        }
      }
      Divider().overlay(HV.line)
      Text(x.disclaimer).font(.footnote).foregroundStyle(HV.mute)
    }
  }
}

// MARK: - EKG

struct ECGSection: View {
  @Environment(AppModel.self) private var app
  let record: Record
  let ecg: ECG
  var detail: Bool

  var body: some View {
    if let m = ecg.measures {
      Card(title: "Ölçümler") {
        let d = ecg.device.values
        LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 8), count: 3), spacing: 8) {
          Metric(name: "Kalp hızı", value: m.hr, unit: "/dk", device: d["hr"])
          Metric(name: "PR", value: m.pr_ms, unit: "ms", device: d["pr"])
          Metric(name: "QRS", value: m.qrs_ms, unit: "ms", device: d["qrs"])
          Metric(name: "QT", value: m.qt_ms, unit: "ms", device: d["qt"])
          Metric(name: "QTc Frid.", value: m.qtc_fridericia, unit: "ms")
          Metric(name: "Aks", value: m.axis_deg, unit: "°")
        }
        if let r = ecg.rhythm { Text(r).font(.subheadline) }
        if detail && !m.leads.isEmpty { LeadTable(leads: m.leads) }
      }
    }
    if ecg.status == "ok", ecg.calibration.source == "assumed" {
      Card(title: "Kâğıt hızı varsayıldı: 25 mm/sn") {
        Text("Hız yazısı okunamadı. Kayıt 50 mm/sn ise gerçek kalp hızı gösterilenin iki katı, süreler yarısıdır. Doğru değeri seçerseniz ölçüm yeniden yapılır.").font(.subheadline).foregroundStyle(HV.mute)
        HStack(spacing: 10) {
          Button("25 mm/sn\n10 mm/mV") { app.calibrate(record, speed: 25, gain: 10) }
          Button("50 mm/sn\n10 mm/mV") { app.calibrate(record, speed: 50, gain: 10) }
        }
        .buttonStyle(QuietButton())
      }
    }
    if ecg.status == "needs_calibration" {
      Card(title: "Kâğıt hızını onaylayın") {
        Text("Hız okunamadığı için ölçüm yapılmadı. Yanlış hız, kalp hızını ve aralıkları iki kat hatalı gösterir. Değer genellikle kâğıdın alt kenarında yazar.").font(.subheadline).foregroundStyle(HV.mute)
        HStack(spacing: 10) {
          Button("25 mm/sn\n10 mm/mV") { app.calibrate(record, speed: 25, gain: 10) }
          Button("50 mm/sn\n10 mm/mV") { app.calibrate(record, speed: 50, gain: 10) }
        }
        .buttonStyle(QuietButton())
      }
    }
    if !ecg.device.statements.isEmpty {
      Card(title: "EKG cihazının kendi yorumu") {
        ForEach(ecg.device.statements, id: \.self) { Text($0).font(.subheadline) }
        Text("Kâğıtta basılı metindir; HealthVision'ın değerlendirmesi değildir.").font(.footnote).foregroundStyle(HV.mute)
      }
    }
  }
}

struct LeadTable: View {
  let leads: [String: LeadMeasure]
  private let order = ["I", "II", "III", "aVR", "aVL", "aVF", "V1", "V2", "V3", "V4", "V5", "V6"]
  var body: some View {
    Grid(alignment: .trailing, horizontalSpacing: 14, verticalSpacing: 5) {
      GridRow { Text("mV").gridColumnAlignment(.leading); Text("R"); Text("S"); Text("ST (J)"); Text("T"); Text("Atım") }.foregroundStyle(HV.mute)
      ForEach(order.filter { leads[$0] != nil }, id: \.self) { k in
        if let l = leads[k] {
          GridRow { Text(k).fontWeight(.semibold); Text(l.r.tr); Text(l.s.tr); Text(l.st_j.tr); Text(l.t.tr); Text("\(l.beats)") }
        }
      }
    }
    .font(.caption).monospacedDigit().frame(maxWidth: .infinity, alignment: .leading)
  }
}

// MARK: - Tahlil

struct LabSection: View {
  @Environment(AppModel.self) private var app
  let record: Record
  let lab: Lab
  @State private var open: String?
  @State private var editing: LabResult?
  @State private var draft = ""

  var body: some View {
    Card(title: "Tahlil sonuçları") {
      ForEach(lab.results) { r in
        VStack(alignment: .leading, spacing: 8) {
          Button { withAnimation(.easeOut(duration: 0.18)) { open = open == r.key ? nil : r.key } } label: {
            HStack(spacing: 10) {
              RoundedRectangle(cornerRadius: 2).fill(HV.status(r.color)).frame(width: 4, height: 34)
              VStack(alignment: .leading, spacing: 1) {
                Text(r.name).font(.subheadline.weight(.medium))
                Text("Referans \(r.ref)").font(.caption).foregroundStyle(HV.mute)
              }
              Spacer(minLength: 8)
              VStack(alignment: .trailing, spacing: 3) {
                (Text(r.value_text.isEmpty ? "?" : r.value_text).font(.body.weight(.semibold)) + Text(" \(r.unit ?? "")").font(.caption).foregroundColor(HV.mute)).monospacedDigit()
                Text(r.flagText).font(.caption2.weight(.medium)).foregroundStyle(HV.status(r.color))
              }
            }
            .foregroundStyle(HV.text).contentShape(Rectangle())
          }
          .buttonStyle(.plain)
          if open == r.key { detail(r) }
        }
        if r.id != lab.results.last?.id { Divider().overlay(HV.line) }
      }
      Text("Kırmızı, değerin yalnızca belgedeki aralığın dışında olduğunu gösterir; tek başına acil durum anlamına gelmez.").font(.footnote).foregroundStyle(HV.mute)
    }
    .alert("Değeri doğrula", isPresented: Binding(get: { editing != nil }, set: { if !$0 { editing = nil } })) {
      TextField("Belgedeki değer", text: $draft).keyboardType(.decimalPad)
      Button("Kaydet") { if let e = editing { app.fixLab(record, e.key, draft) } }
      Button("Vazgeç", role: .cancel) {}
    } message: { Text("\(editing?.name ?? "") için belgede gördüğünüz değeri yazın.") }
  }

  private func detail(_ r: LabResult) -> some View {
    VStack(alignment: .leading, spacing: 7) {
      Text(r.detail.about)
      Text(r.detail.status)
      if let c = r.detail.causes { Text(c) }
      TrendChart(key: r.key, record: record.id)
      Text("Belgede: \(r.raw)\nOCR güveni %\(Int(r.confidence * 100)) · ikinci okuma \(r.second_read ?? "yok")\(r.user_verified ? " · siz doğruladınız" : "")").font(.caption).foregroundStyle(HV.mute)
      if r.color == "yellow" || r.color == "gray" {
        Button("Belgeye bakıp değeri gir") { draft = r.value_text; editing = r }.buttonStyle(QuietButton(tint: HV.accent))
      }
    }
    .font(.subheadline).foregroundStyle(HV.text).padding(12).frame(maxWidth: .infinity, alignment: .leading)
    .background(HV.raised, in: RoundedRectangle(cornerRadius: 10))
  }
}

/// Parametrenin gecmisi (ayni kisiye ait kayitlar, ortak birim)
struct TrendChart: View {
  @Environment(AppModel.self) private var app
  let key: String
  let record: String
  @State private var points: [TrendPoint] = []

  var body: some View {
    Group {
      if points.count >= 2 {
        Chart(points) { p in
          LineMark(x: .value("Tarih", p.day), y: .value("Değer", p.value)).foregroundStyle(HV.accent.opacity(0.6))
          PointMark(x: .value("Tarih", p.day), y: .value("Değer", p.value))
            .foregroundStyle(p.verified ? (p.flag == "high" || p.flag == "low" ? HV.red : HV.green) : HV.yellow).symbolSize(p.record == record ? 110 : 45)
        }
        .chartYScale(domain: .automatic(includesZero: false))
        .frame(height: 140)
        .accessibilityLabel("\(points.count) ölçümün zaman grafiği")
      }
    }
    .task(id: key) {
      guard let api = app.api else { return }
      points = (try? await api.get("/trends/\(key)", query: ["record": record])) ?? []
    }
  }
}

struct ComparisonCard: View {
  let c: Comparison
  var body: some View {
    Card(title: c.previous_date.map { "Önceki: \($0)" } ?? "Karşılaştırma") {
      if let m = c.message { Text(m).font(.subheadline).foregroundStyle(HV.mute) }
      ForEach(c.rows) { r in
        HStack {
          Text(r.name).lineLimit(1)
          Spacer()
          Text("\(r.previous.tr) → \(r.current.tr) \(r.unit ?? "")").monospacedDigit()
          Text((r.delta > 0 ? "+" : "") + r.delta.tr).monospacedDigit().foregroundStyle(r.verified ? HV.accent : HV.yellow).frame(minWidth: 52, alignment: .trailing)
        }
        .font(.subheadline)
      }
      if c.rows.contains(where: { !$0.verified }) { Text("Sarı farklar, doğrulanmamış bir değer içerir.").font(.footnote).foregroundStyle(HV.mute) }
    }
  }
}

// MARK: - Gecmis ve arsiv

struct HistoryView: View {
  @Environment(AppModel.self) private var app
  @State private var archive = false
  @State private var kind = "all"
  @State private var since = 0

  var body: some View {
    let limit = since == 0 ? Date.distantPast : Calendar.current.date(byAdding: .day, value: -since, to: Date()) ?? .distantPast
    let items = app.records.filter { $0.archived == archive && (kind == "all" || $0.kind == kind) && $0.date >= limit }
    Screen(title: archive ? "Arşiv" : "Sağlık Geçmişi") {
      Picker("Bölüm", selection: $archive) {
        Text("Sağlık geçmişi").tag(false)
        Text("Arşiv").tag(true)
      }
      .pickerStyle(.segmented)
      HStack {
        Picker("Tür", selection: $kind) {
          Text("Tüm türler").tag("all")
          Text("EKG").tag("ecg")
          Text("Tahlil").tag("lab")
          Text("Diğer belgeler").tag("document")
        }
        Spacer()
        Picker("Tarih", selection: $since) {
          Text("Tüm tarihler").tag(0)
          Text("Son 7 gün").tag(7)
          Text("Son 30 gün").tag(30)
          Text("Son 1 yıl").tag(365)
        }
      }
      .tint(HV.accent)
      if items.isEmpty {
        EmptyNote(icon: "archivebox", title: archive ? "Arşiv boş" : "Bu süzgeçte kayıt yok", text: archive ? "Bir kaydın altındaki Arşivle düğmesiyle buraya taşıyabilirsiniz." : "Tür veya tarih süzgecini genişletin.")
      }
      ForEach(items) { r in Card { NavigationLink { RecordDetailView(id: r.id) } label: { RecordRow(record: r) }.buttonStyle(.plain) } }
    }
    .refreshable { await app.refresh() }
  }
}
