# Vizit modu

**Araştırma prototipi.** Klinik doğrulaması yapılmadı, hasta monitörünün yerine geçmez. Gerçek hastada kullanmak için kurum izni ve etik onay gerekir.

## Kullanım

Panelde (`http://127.0.0.1:8101`) ya da iPhone uygulamasında **Vizit** düğmesine basın. Vizit açıkken EKG taraması, fotoğraf isteği ve EKG anonsları durur. "Viziti bitir" EKG taramasına döner. Vizit'e geçerken sürmekte olan EKG analizi tamamlanıp kaydedilir ama sesli okunmaz. Elle dosya yükleme çalışmaya devam eder.

| Renk | Anlamı |
|---|---|
| Yeşil | Geçerli kamera tahmini: en az 8 sn sinyal, yöntemler uyuşuyor |
| Sarı, `~` | Ön tahmin (3 sn'den sonra). Seslendirilmez |
| Mavi | Hasta monitöründen okunan değer. Hastaya atanmaz |
| Turuncu, `~` | En yakın tahmin, **düşük güven**: sinyal geçerli ölçüme yetmedi. "Kesin değil, en yakın nabız …" diye okunur. Yanlış olabilir; doğruluğu ölçülmedi. iPhone'da sarı ve "ön tahmin, kesin değil" yazar |
| Gri, `—` | Değer yok: yüz görünmüyor ya da 4 sn'den az görüntü var |

En iyi sonuç için yüz kadrajda en az 40 piksel genişlikte (yaklaşık 1-2 m) ve ışık yeterli olmalı.

## Nasıl çalışır

| Hat | Ne yapar | Süreç |
|---|---|---|
| Kare | YOLO26n + ByteTrack, yüz ve gövde noktaları, kamera hareketi (RANSAC), POS + CHROM nabız, göğüs hareketi | `visit` (CPU) |
| Monitör | Ekran kırpıntısı → PP-OCRv6 → etiketli değer; iki tutarlı okuma şart | mevcut `ocr` |
| Sinir ağı | RhythmFormer (nabız), BigSmall ve RAFT-Small + CliffPhys (solunum). Yalnızca doğrular, tek başına sayı üretmez | `visit-nn` (boş VRAM en az 700 MB ise GPU, yoksa CPU) |

Kareler diske yazılmaz. İz bitince ya da Vizit kapanınca tamponlar silinir. Yüz tanıma yoktur; iz numarası hasta kimliği değildir.

## Modeller

| Model | Durum | Lisans |
|---|---|---|
| Ultra-Short rPPG, Reperio-rPPG | **Kullanılmıyor**: yayımlanmış ağırlık ve lisans yok | - |
| RhythmFormer (PURE ağırlığı) | Kullanılıyor | MIT |
| BigSmall (BP4D Split1) | Kullanılıyor | MIT |
| CliffPhys30 | Kullanılıyor | GPL-3.0 |
| RAFT-Small (torchvision) | Kullanılıyor | BSD-3 |
| MediaPipe Face / Pose Landmarker | Kullanılıyor | Apache-2.0 |
| YOLO26n | Kullanılıyor | AGPL-3.0 |
| rPPG-Toolbox | Yalnızca referans | Responsible AI |

Ağırlıklar araştırma veri setleriyle eğitildi; ticari kullanım ayrıca incelenmeli.

## Ayarlar

`data/settings.json` içindeki `"visit"` bölümü, örneğin `{"visit": {"cliffphys": false, "bigsmall": false}}`. Tüm alanlar: `server/healthvision/config.py`, `VisitSettings`.

## Bilinmeyenler

- **Nabız doğruluğu yalnızca kısa bir ön kontrolden geçti** (MCD-rPPG, sabit kamera, 7 video / 6 kişi, 36 sn, JPEG 60, yüz yaklaşık 80 piksel): 106 andan 19'unda geçerli ölçüm (%18), MAE 1,3, RMSE 3,1 /dk. 19 ölçümün 14'ü tek kişiden. Eşikler sistemli olarak ayarlanmadı.
- Solunum yalnızca iki örnek kayıtta denendi; bazı pencerelerde yarı ya da iki kat değer verdi.
- Gerçek gözlük görüntüsü, gerçek hasta monitörü, yürüme, koyu ten ve loş ışık denenmedi.

Ölçüm betiği hazır (MCD-rPPG verisiyle, toplam yaklaşık 20-40 dakika sürer):

```powershell
$env:PYTHONPATH='server'; .venv\Scripts\python.exe training\eval_visit.py extract --cam Iriun; .venv\Scripts\python.exe training\eval_visit.py score
```
