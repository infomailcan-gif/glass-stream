# Model Registry

Son güncelleme: 2026-12-17. Hedef donanım: RTX 3050 Laptop (4 GB VRAM), sürücü 512.89 (yalnızca CUDA 11.x), 16 GB RAM, i7-11800H, Windows 11.

"Ölçüldü" yazan değerler bu bilgisayarda ölçülmüştür; diğerleri kaynağın kendi beyanıdır. Ayrıntılı sonuçlar: [TEST_RAPORU.md](TEST_RAPORU.md), [BENCHMARK.md](BENCHMARK.md).

## Kullanılan modeller

### Belge algılayıcı (HealthVision, yerelde eğitildi)

| | |
|---|---|
| Tür | Nesne algılama, YOLO26n ince ayarı, 3 sınıf: EKG, tahlil, düz belge |
| Ağırlık | Yayımlanmadı; `training/train_detector.py` ile üretilir, `models/doc-detector/model.onnx` |
| Lisans | **AGPL-3.0** (Ultralytics tabanı). Kapalı kaynak bir ürüne dönüştürülürse Ultralytics ticari lisansı gerekir |
| Boyut / bellek | ~10 MB, CPU'da çalışır, VRAM kullanmaz |
| Performans | Ölçüldü: eğitimde kullanılmayan 342 gerçek EKG görüntüsünün %100'ü bulundu; 600 ilgisiz fotoğrafta EKG/tahlil yanlış alarmı 0; kare başına 25 ms |
| Sınırlar | Tahlil sınıfı **sentetik** raporlarla eğitildi ve test edildi; gerçek Türk laboratuvar kâğıtlarında ölçülmedi. Tansiyon cihazı, oksimetre ve monitör sınıfları yok |
| Gerekçe | Hazır YOLO modelleri EKG tanımaz (COCO sınıflarında yok) |

### Open-ECG-Digitizer 1.9.4 (EKG fotoğrafı → sinyal)

| | |
|---|---|
| Kaynak | https://github.com/Ahus-AIM/Open-ECG-Digitizer, commit `345f44e` |
| Ağırlık | `unet_weights_07072025.pt` (90 MB), `lead_name_unet_weights_07072025.pt` (23 MB), aynı depoda |
| Lisans | Kod ve ağırlık **CC BY-SA 4.0**. Kodu bu depoya kopyalanmaz, kurulumda indirilir |
| Bellek | Ölçüldü: karolu fp16 ile 0,8-1,2 GB VRAM. Üst kaynağın tek parça yöntemi 2000 pikselde 4 GB'ı aşıyor |
| Bilimsel performans | Yayımlanan SNR: tarayıcı 19,7 dB, telefon 10,5-12,2 dB (Ahus) |
| Bizim eklediklerimiz | Karolu GPU çıkarımı; 5000 örneğe esnetilmiş çıktı yerine gerçek zaman ekseni; `standard_6x2_with_r1` yerleşimindeki V2/V3 yazım hatasının düzeltilmesi |
| Sınırlar | Tanımadığı yerleşimde derivasyon adları verilmez; ritim şeridinin adı benzerlikle tahmin edilir |

### HealthVision EKG ölçüm motoru

Model değil, sinyal işleme (SciPy). PTB-XL+ içindeki GE 12SL ölçümlerine göre ayarlandı ve ayrı yarıda sınandı. Derivasyon başına medyan atım, ortak QRS/P/T sınırları.

### ECGFounder (EKG sınıflandırma)

| | |
|---|---|
| Kaynak | https://github.com/PKUDigitalHealth/ECGFounder, commit `04edac7` |
| Ağırlık | `PKUDigitalHealth/ECGFounder` (HF): `12_lead_ECGFounder.pth` 370 MB, `1_lead_ECGFounder.pth` 370 MB |
| Lisans | **MIT** (kod ve ağırlık) |
| Girdi / çıktı | (12 veya 1, 5000) @500 Hz → 150 olasılık |
| Bellek | ~0,9 GB RAM, CPU'da çalıştırılır |
| Doğrulama | Dış doğrulama, ölçüldü (PTB-XL, 3x4 kâğıt düzeni): AF AUC 0,97, RBBB 0,98, LBBB 0,99, PVC 0,92, PAC 0,97, flutter 0,97, LAFB 0,96, anteroseptal infarkt 0,94 |
| **Kapatılan sınıflar** | Birinci ve ileri derece AV blok, LVH, inferior infarkt, uzun QT: kâğıt düzeninde yeterli duyarlılık göstermedi, uygulamada raporlanmaz |
| Güvenlik | Dosya pickle biçiminde; `weights_only=True` ve tip izin listesiyle yüklenir |

### PP-OCRv6 medium (RapidOCR 3.10, ONNX)

| | |
|---|---|
| Kaynak | https://github.com/RapidAI/RapidOCR, modeller ModelScope'tan ilk çalıştırmada iner |
| Lisans | Apache-2.0 |
| Boyut | Tanıma 73 MB + algılama; CPU |
| Türkçe | Sözlüğünde ğ ş ı İ ç ö ü, µ, ², ³, ≤, ≥ bulunur |
| Bilinen sorun | Metin yönü sınıflandırıcısı kısa hücreleri 180° döndürüyor ("99,0" → "066"). **Kapatıldı** |

### Tesseract `tur` (tessdata_best, tesserocr 2.13)

İkinci ve bağımsız sayı okuyucu. Apache-2.0, 7,5 MB. İki motor farklı okursa değer "doğrulanmalı" olur.

### Gemma 4 E4B QAT (asistan)

| | |
|---|---|
| Kaynak | `unsloth/gemma-4-E4B-it-qat-GGUF`, `gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf`, 4,22 GB |
| Çalışma zamanı | llama.cpp `b13418` Vulkan (MIT). CUDA paketleri bu sürücüyle çalışmaz; Vulkan çalışıyor |
| Lisans | Apache-2.0 |
| Görev | Yalnızca ölçülmüş kaydı Türkçe açıklamak ve soru yanıtlamak. **Ölçüm yapmaz, görüntü görmez** |
| Koruma | Kayıtta bulunmayan sayı içeren cümle kullanıcıya gösterilmeden elenir |

### ufakzeka-kulak (konuşma tanıma)

`ufakai/ufakzeka-kulak`, sherpa-onnx int8, 43 MB, **Apache-2.0**. Yayımlanan WER 0,092 (FLEURS-tr). Akışlı değil; cümleler sessizlik algılamayla bölünür. Yalnızca iPhone Türkçe'yi cihaz üstünde tanıyamazsa devreye girer.

### Seslendirme

iPhone'da AVSpeechSynthesizer (kurulu en iyi Türkçe ses). Panelde Windows'un "Tolga" sesi.

## İncelenip seçilmeyenler

| Ad | Ne olduğu | Neden seçilmedi |
|---|---|---|
| PULSE-7B | Çalıştırılabilir görsel-dil modeli, 13,2 GB, Apache-2.0 | 4 bit bile 4 GB'a sığmıyor; hazır GGUF yok |
| ECGInstruct | **Veri seti** (PULSE'un eğitim verisi) | Model değil |
| ECGBench | **Benchmark** | Model değil; lisansı belirtilmemiş |
| ECG-FM | Çalıştırılabilir model, MIT, 1 GB | fairseq-signals Windows'ta MSVC derlemesi istiyor; 17 etiket |
| ECG-Digitiser | PhysioNet 2024 birincisi, BSD-2 | TF 2.14 / Python 3.11 sabit; yalnızca 3x4 yerleşim |
| hengck23 (Kaggle) | Fotoğraf sayısallaştırma hattı | Tek yerleşime kodlanmış; ağırlık lisansı "Unknown" |
| PhysioNet 2024 Challenge | **Yarışma** ve değerlendirme altyapısı | Model değil |
| ECG-Image-Kit | **Sentetik görüntü üreteci**, BSD-3 | TensorFlow/spaCy bağımlılıkları; kendi üretecimiz yazıldı |
| Ribeiro 2020 | Çalıştırılabilir, 6 sınıf, CC BY 4.0 | TensorFlow 2.2; ECGFounder daha geniş |
| ecg_ptbxl_benchmarking | Kod GPL-3.0, eski fastai | PTB-XL üzerinde eğitildiği için bağımsız doğrulama olmazdı |
| NeuroKit2 / WFDB / SciPy | **Kütüphane**, MIT / MIT / BSD | SciPy ve WFDB kullanılıyor. NeuroKit2 kuruldu ancak çalışma hattında kullanılmıyor: kendi motorumuz 12SL'e karşı ölçüldü |
| PaddleOCR-VL 1.8 | Üretken belge modeli | Üretken olduğu için sayı kaynağı yapılmadı |
| docTR, EasyOCR, Surya, Table Transformer | OCR / tablo | Sırayla: µ yok; 2024'ten beri güncellenmedi; Docker; yalnızca yapı |
| Whisper ailesi | Konuşma tanıma | large-v3-turbo CPU'da gerçek zamandan yavaş; GPU yolu CUDA 12 istiyor |
| Piper `dfki`, XTTS-v2 | Türkçe ses | Ticari olmayan lisans |
| Supertonic 3 | Türkçe ses | Lisansı tıbbi sonuç yorumlamayı yasaklıyor |
| Kokoro | Ses | Türkçe yok |
| MedGemma 2 E4B | Tıbbi dil modeli, HAI-DEF | 5,65 GB, kısmi yükleme gerekir. Sürücü/GPU yükseltilirse denenecek ilk aday |

## Test verileri

| Veri | Lisans | Kullanım |
|---|---|---|
| PTB-XL 1.0.3 / PTB-XL+ 1.0.1 | CC BY 4.0 | Ölçüm ayarı ve testi, sınıflandırıcı kalibrasyonu |
| ECG-Image-Database (PhysioNet/Kaggle) | CC BY-ND 4.0 | Gerçek fotoğraf testi. Görüntüler yalnızca yereldedir, dağıtılmaz |
| COCO val2017 | Flickr koşulları | Arka plan ve negatif örnek |
| Sentetik tahlil raporları | Bu proje | Tahlil OCR testi; adlar rastgeledir |

## Vizit modu modelleri

YOLO26n (COCO), MediaPipe Face / Pose Landmarker, RhythmFormer, BigSmall, CliffPhys30 ve RAFT-Small. Lisanslar, seçim gerekçeleri ve ölçülmemiş noktalar: [VIZIT.md](VIZIT.md).
