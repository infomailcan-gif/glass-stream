# Benchmark

i7-11800H, 16 GB RAM, RTX 3050 Laptop 4 GB (sürücü 512.89), Windows 11. 2026-12-17.

## Gecikmeler (sistem bütün olarak çalışırken)

| Aşama | Süre | Hedef |
|---|---|---|
| Belge algılama, kare başına | 25 ms tek başına, ~55 ms yük altında | < 500 ms |
| Karenin sunucuda bekleme + işlenme süresi | ~160-260 ms | - |
| Analiz edilen kare hızı | 7-8 /sn (ayar: 8) | - |
| Tahlil: OCR + ikinci okuma + ayrıştırma | ~2,6 sn | birkaç saniye |
| EKG: sayısallaştırma + ölçüm | ~6 sn (GPU) | en düşük |
| EKG: tüm analiz (OCR dahil) | 7-12 sn | - |
| Konuşma tanıma, 3 sn'lik cümle | 50-70 ms | - |
| Asistanın ilk cümlesi | 1,8-4,6 sn boşta, 2,4-6,3 sn tarama sırasında | en kısa |
| Model ısınması | 3-7 sn; sürücü önbelleği boşken ilk açılışta ~90 sn | - |

**2026-12-25 güncellemesi (gözlük fotoğrafı, EKG).** Sayısallaştırıcının geometri adımı GPU'ya alındı, boş karolar atlanıyor: 2300 piksele büyütülmüş gözlük kırpıntısında sayısallaştırma + ölçüm **~2,4-2,7 sn** (önceki sürümle aynı girdide 4,7 sn; düşük çözünürlük testinde iki sürümün toplu doğruluk oranları 950 pikselde aynı, 650 pikselde 18 kalp hızından biri farklı). Tam çözünürlüklü 40 gerçek fotoğrafta yeni sürüm: kalp hızı ±5 %100 / %100 (D0 / D2), PR ±20 %93 / %92, QRS ±15 %68 / %95, QT ±30 %88 / %89, kâğıt hızı yanlış okuma 0; sayısallaştırma + ölçüm 3,0 / 2,7 sn (önce ~6 sn). Yazı okuma EKG'yi en çok 1,6 sn bekletir ve koşut çalışır. İşçi süreçler tarama boyunca 15 sn'de bir sıcak tutulur; 2026-12-24'teki gerçek oturumda ilk analiz 12,4 sn sürmüştü (bellek takası, tarayıcı 6,8 GB kullanıyordu), aynı fotoğraf sıcakken ~4 sn. Yeni sürümün canlı oturumdaki toplam süresi **ölçülmedi**.

Benzeticide kare üretimi Python'da yapıldığı için ağdan gelen kare hızı (8-9/sn) gerçek telefonu temsil etmez. Gerçek ağ ve Bluetooth gecikmesi ölçülmedi.

## Ölçümle verilen kararlar

**OCR modeli.** Küçük model 15-20 kat hızlı. Küçük modelle düz sayfada değer doğruluğu %99,8.

| PP-OCRv6 | Tahlil sayfası | EKG kâğıdı (2132 px) |
|---|---|---|
| medium, 8 iş parçacığı | 13,3 sn | 11,9 sn |
| **small, 8 iş parçacığı** | **0,9 sn** | **1,3 sn** |

**EKG sayısallaştırma.** 12 gerçek fotoğraf, yer gerçeği sinyalle ortalama korelasyon. Karo boyutları arasındaki farklar bu örneklem için gürültü düzeyindedir; seçim VRAM'e göre yapıldı.

| Yöntem | Korelasyon | Süre | VRAM |
|---|---|---|---|
| CPU, 2000 px | 0,837 | 14,5 sn | - |
| GPU tek parça, 2000 px | bellek taşması | - | > 4 GB |
| GPU karolu 512, 2600 px | 0,851 | 4,6 sn | 0,8 GB |
| **GPU karolu 640, 2600 px** | **0,871** | 4,7 sn | 1,2 GB |
| GPU karolu 640, 3200 px | 0,808 | 4,7 sn | 1,5 GB |

**Dil modelinin GPU'ya konan katman sayısı** (EKG işçisi yüklüyken). Fazla katman VRAM'i taşırıp her şeyi yavaşlatıyor.

| Katman | Üretim | İlk cümle |
|---|---|---|
| 30 | 4 parça/sn | 12-13 sn |
| **22** | **22 parça/sn** | **1,8-4,6 sn** |
| 14 | 16 parça/sn | 2,0-5,7 sn |

Sunucu bunu açılıştaki boş VRAM'e göre kendisi seçer (bu makinede 23).

## Bellek

Sistem açıkken yaklaşık 2-4 GB RAM boş kalır. EKG sayısallaştırma anlık olarak ~4 GB kullanır ve bitince bırakır. Tarayıcı gibi ağır programlar açıkken `-NoLlm` ile başlatmak ~3 GB kazandırır.

## Sürücü güncellemesi

NVIDIA sürücüsü 2022'den kalma. 580 ve üzeri bir sürüm CUDA 12/13 derlemelerini açar; asistan ve konuşma tanıma için daha hızlı seçenekler doğar. Zorunlu değildir ve denenmedi.
