# Kurulum ve Derleme

## Bilgisayar

```powershell
powershell -ExecutionPolicy Bypass -File C:\AI\glass-stream\healthvision\scripts\INSTALL_HEALTHVISION.ps1
```

Python 3.12, sanal ortam, sabitlenmiş paketler ve modeller (yaklaşık 5,3 GB) kurulur. Yönetici izni gerekmez. `-SkipLlm` 4,2 GB'lık dil modelini atlar. OCR modelleri ilk çalıştırmada iner.

## Algılayıcıyı eğitme

`models/doc-detector` depoya girmez ve indirilemez. Yeni bir bilgisayarda ya bu klasörü eskisinden kopyalayın ya da yeniden eğitin (RTX 3050'de ~50 dk):

```powershell
cd C:\AI\glass-stream\healthvision\training
```

```powershell
foreach ($x in 'ecgdb','ptbxl','coco') { ..\.venv\Scripts\python.exe fetch_data.py $x }
```

```powershell
..\.venv\Scripts\python.exe make_detector_data.py
```

```powershell
& "$env:USERPROFILE\.glass-venv\Scripts\python.exe" train_detector.py
```

Son adım, eski görüntü işleme ortamındaki Ultralytics'i kullanır.

## iPhone uygulaması

`.github/workflows/build-healthvision.yml`, `healthvision/ios` değiştiğinde veya elle başlatıldığında çalışır ve imzasız `HealthVision-ipa` üretir. GlassBridge derlemesinden bağımsızdır. İndirilen IPA'yı `healthvision\build` klasörüne koyabilirsiniz (depoya girmez).

| | |
|---|---|
| Bundle kimliği | `com.glassstream.healthvision` |
| URL şeması | `healthvision://` |
| Meta DAT SDK | 1.0.1 (GlassBridge'de çalıştığı bilinen sürüm) |
| En düşük iOS | 17.2 |
| İmzalama | Sideloadly, kendi Apple ID'niz; ücretsiz hesapta 7 gün |

**SDK 1.1.1'e geçiş:** kullandığımız çağrıların imzaları aynı ve 500 kbps'lik görüntü sınırını düzeltiyor. Ancak Gen 2 gözlükte bitmeyen "güncelleme gerekli" döngüsü bildirilmiş (#417). Önce 1.0.1 ile deneyin; görüntü bulanıksa `project.yml` içindeki `exactVersion` değerini değiştirin.

**Meta Geliştirici Modu:** 9 Aralık 2026'dan beri doğrulanmış geliştirici hesabı istendiği bildirildi. Eşleştirme başarısız olursa önce bunu kontrol edin: https://wearables.developer.meta.com/docs/develop/verification/

## Güvenlik notları

- Depo herkese açık olabilir. `data/`, `models/`, anahtarlar ve eğitim verisi `.gitignore` ile dışarıda tutulur. Göndermeden önce `git status` ile kontrol edin.
- `NSAllowsArbitraryLoads` yalnızca kendinden imzalı sertifikaya izin vermek içindir; uygulama parmak izini kendisi doğrular ve düz HTTP kullanmaz.
- Arşiv anahtarı Windows DPAPI ile hesabınıza bağlıdır. Windows yeniden kurulursa arşiv açılamaz.
