import SwiftUI

/// PROMPT VER: bas-konus veya surekli konusma. Cevap hem yazilir hem (ozel cikis varsa) okunur.
struct AssistantView: View {
  @Environment(AppModel.self) private var app
  @State private var pressing = false

  private let examples = ["Az önce taradığın EKG'yi detaylı açıkla.", "Önceki EKG ile karşılaştır.", "Son üç hemogram sonucumu karşılaştır.", "Bu EKG'deki QRS süresi nasıl ölçüldü?"]

  var body: some View {
    NavigationStack {
      VStack(spacing: 0) {
        contextBar
        ScrollViewReader { proxy in
          ScrollView {
            VStack(alignment: .leading, spacing: 14) {
              if app.messages.isEmpty { suggestions }
              ForEach(app.messages) { m in bubble(m).id(m.id) }
              if app.voice.listening && !app.voice.text.isEmpty {
                Text(app.voice.text).font(.body).foregroundStyle(HV.mute).frame(maxWidth: .infinity, alignment: .trailing)
              }
            }
            .padding(16)
          }
          .onChange(of: app.messages.last?.text) { if let l = app.messages.last { withAnimation { proxy.scrollTo(l.id, anchor: .bottom) } } }
        }
        controls
      }
      .background(HV.bg.ignoresSafeArea())
      .navigationTitle("AI Asistan").navigationBarTitleDisplayMode(.inline)
      .toolbar {
        ToolbarItem(placement: .cancellationAction) { Button("Bitir") { app.closeAssistant() } }
        ToolbarItem(placement: .primaryAction) { Button { app.newConversation() } label: { Image(systemName: "square.and.pencil") }.accessibilityLabel("Yeni konuşma") }
      }
    }
    .preferredColorScheme(.dark)
    .interactiveDismissDisabled(app.voice.listening)
  }

  private var contextBar: some View {
    HStack(spacing: 8) {
      Image(systemName: app.focus?.icon ?? "doc.text.magnifyingglass").foregroundStyle(HV.accent)
      Text(app.focus.map { "\($0.title) · \(HV.date($0.date))" } ?? "Son taranan kayıt hakkında").lineLimit(1)
      Spacer()
      if app.focus != nil { Button { app.focus = nil } label: { Image(systemName: "xmark") }.accessibilityLabel("Kayıt odağını kaldır") }
    }
    .font(.footnote).foregroundStyle(HV.mute).padding(.horizontal, 16).padding(.vertical, 10).background(HV.surface)
  }

  private var suggestions: some View {
    VStack(alignment: .leading, spacing: 10) {
      Text("Kayıtlarınız hakkında konuşarak sorun").font(.title3.weight(.semibold))
      Text("Asistan yalnızca ölçülmüş değerleri açıklar; yeni ölçüm yapmaz ve tanı koymaz.").font(.subheadline).foregroundStyle(HV.mute)
      ForEach(examples, id: \.self) { e in Button(e) { app.ask(e) }.buttonStyle(QuietButton()) }
    }
  }

  @ViewBuilder private func bubble(_ m: ChatMessage) -> some View {
    switch m.role {
    case .user:
      Text(m.text).padding(.horizontal, 14).padding(.vertical, 10).background(HV.raised, in: RoundedRectangle(cornerRadius: 16)).frame(maxWidth: .infinity, alignment: .trailing).padding(.leading, 40)
    case .assistant:
      if m.text.isEmpty { ProgressView().tint(HV.accent) } else { Text(m.text).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading) }
    case .note:
      Label(m.text, systemImage: "shield.lefthalf.filled").font(.footnote).foregroundStyle(HV.yellow)
    }
  }

  private var controls: some View {
    @Bindable var voice = app.voice
    return VStack(spacing: 12) {
      if app.speaker.speaking || app.answering {
        Button { app.interrupt() } label: { Label("Konuşmayı kes", systemImage: "stop.fill") }.buttonStyle(QuietButton())
      } else if !app.speaker.canSpeak {
        Label(app.speaker.enabled ? "Gözlük veya kulaklık bağlı değil; cevap yalnızca yazılır." : "Sesli okuma kapalı.", systemImage: "speaker.slash").font(.footnote).foregroundStyle(HV.mute)
      }
      HStack(spacing: 22) {
        round(voice.muted ? "mic.slash.fill" : "mic.fill", voice.muted ? "Mikrofon kapalı" : "Sustur", on: voice.muted) {
          voice.muted.toggle()
          if voice.muted { voice.stop() }
        }
        micButton
        round("infinity", "Sürekli", on: app.continuous) { app.toggleContinuous() }
      }
      Text(status).font(.footnote).foregroundStyle(HV.mute)
    }
    .padding(.vertical, 14).padding(.horizontal, 16).frame(maxWidth: .infinity).background(HV.surface)
  }

  private var status: String {
    if app.voice.listening { return pressing ? "Dinliyorum, bırakınca gönderilir" : "Dinliyorum" + (app.voice.engineName.isEmpty ? "" : " · tanıma \(app.voice.engineName.lowercased())") }
    if app.answering { return "Cevap hazırlanıyor" }
    return "Basılı tutup konuşun ya da dokunun"
  }

  /// Basili tut: bas-konus. Kisa dokunus: susunca kendiliginden gonderir.
  private var micButton: some View {
    ZStack {
      Circle().fill(HV.accent.opacity(0.22)).frame(width: 86 + CGFloat(app.voice.level) * 34, height: 86 + CGFloat(app.voice.level) * 34).animation(.easeOut(duration: 0.1), value: app.voice.level)
      Circle().fill(app.voice.listening ? HV.accent : HV.raised).frame(width: 80, height: 80).overlay(Circle().strokeBorder(HV.accent, lineWidth: 2))
      Image(systemName: app.voice.listening ? "waveform" : "mic.fill").font(.system(size: 30, weight: .semibold)).foregroundStyle(app.voice.listening ? HV.onAccent : HV.accent)
    }
    .frame(width: 124, height: 124).contentShape(Circle())
    .onTapGesture {
      guard !app.voice.muted else { return }
      if app.voice.listening { app.voice.release() } else {
        app.interrupt()
        Task { await app.voice.listen() }
      }
    }
    .gesture(
      LongPressGesture(minimumDuration: 0.25).sequenced(before: DragGesture(minimumDistance: 0))
        .onChanged { v in
          if case .second(true, _) = v, !pressing, !app.voice.muted {
            pressing = true
            app.interrupt()
            Task { await app.voice.listen(.question, holding: true) }
          }
        }
        .onEnded { _ in
          pressing = false
          app.voice.release()
        }
    )
    .accessibilityElement().accessibilityLabel(app.voice.listening ? "Dinlemeyi bitir" : "Konuş").accessibilityAddTraits(.isButton)
  }

  private func round(_ icon: String, _ label: String, on: Bool, _ act: @escaping () -> Void) -> some View {
    Button(action: act) {
      VStack(spacing: 5) {
        Image(systemName: icon).font(.title3).frame(width: 50, height: 50).background(on ? HV.accent.opacity(0.25) : HV.raised, in: Circle()).foregroundStyle(on ? HV.accent : HV.text)
        Text(label).font(.caption2).foregroundStyle(HV.mute)
      }
      .frame(width: 86)
    }
    .buttonStyle(.plain).accessibilityAddTraits(on ? .isSelected : [])
  }
}
