# HealthVision AI

Ray-Ban Meta Gen 2 ile görülen EKG ve tahlil belgelerini kendiliğinden algılayan, fotoğraflayan, yerel olarak analiz eden, Türkçe açıklayan ve şifreli arşivleyen araştırma platformu.

> Tıbbi cihaz değildir, tanı koymaz. Klinik doğrulaması yoktur. Acil belirtilerde 112.

```powershell
.\START_HEALTHVISION.ps1
```

| Klasör | İçerik |
|---|---|
| `server/` | FastAPI sunucusu, analiz motorları, panel, testler |
| `ios/` | SwiftUI uygulaması (XcodeGen) |
| `training/` | Algılayıcı eğitimi, kalibrasyon ve doğruluk ölçümleri |
| `scripts/` | Kurulum |
| `docs/` | Dokümanlar |

[Kullanım kılavuzu](docs/KULLANIM_KILAVUZU.md) · [Kurulum ve derleme](docs/KURULUM.md) · [API ve mimari](docs/API.md) · [Modeller ve lisanslar](docs/MODEL_REGISTRY.md) · [Test raporu](docs/TEST_RAPORU.md) · [Benchmark](docs/BENCHMARK.md)

Mevcut GlassBridge, NetSight ve `server.js` bu klasörden bağımsızdır ve değiştirilmemiştir.
