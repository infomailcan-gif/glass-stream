# Test Raporu

Tarih: 2026-12-17, sürüm 0.1.0. Tüm sonuçlar bu bilgisayarda alındı. Tekrarlamak için komutlar her bölümün sonundadır.

## Özet

| Konu | Durum |
|---|---|
| Bilgisayar tarafı (algılama, EKG, OCR, arşiv, asistan, API) | Test edildi |
| iPhone uygulaması | 2026-12-24'te derlendi, telefona kuruldu, eşleşti. 2026-12-25 değişiklikleri (ses izni sorusu, sonuç kartı, deneysel yüksek çözünürlük) **cihazda denenmedi** |
| Gerçek gözlük | 2026-12-24: görüntü akışı 15,6 kare/sn ve DAT fotoğrafı (1080×1440) çalıştı. EKG okuma o gün başarısızdı; düzeltme için bölüm 4b |
| Gerçek mikrofon, gözlükten ses | **Test edilmedi** (kullanıcı ses duymadığını bildirdi; neden cihazda doğrulanmadı) |
| Gerçek Türk laboratuvar kâğıdı | **Test edilmedi**; sonuçlar sentetik raporlardandır |
| Klinik doğrulama | **Yok** |

## 1. Bütünleşme (telefon benzeticisi): 33/33

`sim_phone.py` gerçek sunucuya TLS üzerinden bağlanır, 720x1280 kare akıtır, fotoğraf isteğini yanıtlar.

| Kontrol | Sonuç |
|---|---|
| Yetkisiz istek, yabancı Origin, sahte Host, ikinci kez kullanılan kod | Hepsi reddedildi |
| Oturum başlamadan kare işleme | Yok |
| EKG: kendiliğinden algılama ve fotoğraf | 3,3 sn |
| EKG: sonucun telefona ulaşması | +7,3 sn |
| Tahlil: ilk görüntüden sonuca | 6,4 sn, 15/15 değer doğru |
| Analiz sırasında canlı görüntü | En uzun ara 0,33 sn |
| Aynı belgeye bakmaya devam / geri dönme | Yeni kayıt açılmadı |
| Aynı şablonlu, farklı değerli tahlil | Atlanmadı |
| Fotoğraf alınamazsa | Video karesi kullanıldı ve öyle işaretlendi |
| Bağlantı kopması | 4 sn içinde kendiliğinden döndü |
| Ana sürecin çökmesi | Model süreci ve işçiler de kapandı, geride süreç kalmadı |
| Mevcut GlassBridge yayınından tarama | Çalıştı (4,4 sn); eski NetSight sayfası etkilenmedi |

Video karesinden yapılan EKG denemesinde sinyal yeterli bulunmadı (`insufficient`): yatay EKG, 720 piksellik karede küçük kalıyor. Yüksek çözünürlüklü fotoğraf EKG için pratikte şart.

## 2. Belge algılama

Gerçek görüntüler eğitimde kullanılmayan kayıtlardandır. D2'deki eğitim ve test kayıtları aynı marka cihazdan çıktığı için bu sayı başka cihazlarda düşebilir.

| Küme | n | Sonuç |
|---|---|---|
| Telefonla çekilmiş EKG kâğıdı (D0) | 38 | %100 bulundu |
| Ekrandaki EKG (D0) | 17 | %100 bulundu |
| Klinik termal kâğıt, fotoğraf (D2) | 192 | %100 bulundu |
| Klinik termal kâğıt, tarama (D2) | 95 | %100 bulundu |
| İlgisiz fotoğraf (COCO) | 600 | EKG/tahlil yanlış alarmı 0; "düz belge" yanlış alarmı 2 |
| Sentetik tahlil / düz belge | 100 / 100 | %100 / %100 doğru sınıf |

## 3. EKG ölçüm motoru (dijital sinyalde, GE 12SL'e göre)

Eşikler PTB-XL'in çift kimliklerinde ayarlandı; tablo, ayarda kullanılmayan 597 kayıttır. "Kâğıt düzeni": her derivasyon 2,5 sn + II ritim şeridi.

| Kâğıt düzeni | Yanlılık | Medyan mutlak hata | Sınır içinde |
|---|---|---|---|
| Kalp hızı | 0,0 /dk | 0,3 /dk | ±5: %97,3 |
| PR | +0,7 ms | 6 ms | ±20: %82,8 |
| QRS | +0,2 ms | 4 ms | ±15: %90,1 |
| QT | +2,0 ms | 7 ms | ±30: %89,5 |
| Aks | -1,5° | 6° | ±20: %85,1 |

PR kayıtların %8'inde, QT %14'ünde ölçülemedi ve boş bırakıldı.

## 4. EKG uçtan uca (gerçek fotoğraf)

Referans: aynı kaydın özgün dijital sinyali. 70 fotoğraf.

| | D0 (baskı ve ekran fotoğrafı, 35) | D2 (klinik kâğıt, 35) |
|---|---|---|
| Kâğıt hızı doğru okundu / yanlış okundu | %100 / 0 | %100 / 0 (hepsi 50 mm/sn) |
| Kalp hızı ±5/dk | **%100** | **%100** |
| PR ±20 ms | %81 | %91 |
| QRS ±15 ms | %69, yanlılık +13,5 ms | %89 |
| QT ±30 ms | %90 | %86 |
| Cihazın bastığı hızla uyum ±5 | - | %90 (n=31) |

**Bilinen sapma:** kalın ve bulanık çizgide QRS olduğundan geniş ölçülüyor. "Geniş QRS" bulgusu fotoğrafta yanlış pozitif verebilir.

**2026-12-25, hızlandırılmış sayısallaştırıcı** (geometri GPU'da, boş karolar atlanıyor), aynı test kümesinden 40 fotoğraf (`eval_ecg_e2e.py --n 40 --fresh`): kâğıt hızı %100 doğru / 0 yanlış; kalp hızı ±5 %100 / %100; PR ±20 %93 / %92; QRS ±15 %68 (yanlılık +11,5 ms) / %95; QT ±30 %88 / %89. Sayısallaştırma + ölçüm 3,0 / 2,7 sn (önce ~6 sn). Yukarıdaki tabloyla aynı düzeyde.

## 4b. Gözlük çözünürlüğünde EKG (2026-12-25)

Gerçek gözlük oturumunda (2026-12-24) her çekim "EKG çizgisi bulunamadı" ya da "kâğıt hızı okunamadı" ile bitti. Neden: gözlük fotoğrafı 1080×1440; EKG kadrajı doldursa bile ~4 piksel/mm düşüyor, sayısallaştırıcı ~9 piksel/mm altında çizgiyi bulamıyor ve monitörde hız yazısı yok.

Yapılan: EKG kırpıntısı 2300 piksele büyütülüp hafifçe keskinleştiriliyor (doğrusal süzgeç; orijinal dosya değişmez), hız yazısı yoksa 25 mm/sn varsayılıp bildiriliyor, çözünürlüğe göre ne ölçüleceği sınırlanıyor.

Benzetim: yer gerçeği bilinen 18 fotoğraf (12 ekran, 6 kâğıt) EKG bölgesi verilen genişliğe küçültüldü, yumuşak odak + gürültü + JPEG 60 eklendi. Sunucudaki yolun aynısı çalıştırıldı.

| EKG genişliği (piksel) | Sonuç verdi | Kalp hızı ±5/dk | Ölçüm kipi | PR ±20 ms | QRS ±15 ms | QT ±30 ms | Sayısallaştırma |
|---|---|---|---|---|---|---|---|
| 650 | 16/18 (2'si "okunamadı" diye reddedildi) | **16/16** | yalnızca hız | - | - | - | 2,4 sn |
| 950 | 18/18 | **18/18** | yalnızca hız | - | - | - | 2,4 sn |
| 1300 | 18/18 | **18/18** | yalnızca hız | - | - | - | 2,4 sn |
| 1700 | 18/18 | **18/18** | 16 yalnızca hız, 2 orta | 2/2 | 0/2 | 1/1 | 2,4 sn |
| 2200 | 18/18 | **18/18** | orta (QRS yaklaşık) | 18/18 | 3/18 | 11/14 | 2,2 sn |

Gözlük fotoğrafında EKG en çok 1080 piksel genişliğinde olabilir: tablonun 950-1300 satırları. Toplam: sonuç verilen 88 ölçümün 88'inde kalp hızı ±5 içinde, 10/dk'dan büyük hata yok.

- Kalp hızı (medyan RR) her çözünürlükte doğru; aralıklar ancak yüksek çözünürlükte ölçülebiliyor.
- Bulanık orta çözünürlükte QRS medyan **+18 ms** geniş ölçülüyor (çeyrekler +16 / +21). Bu yüzden 9 piksel/mm altında "geniş QRS" eşiği 140 ms ve QRS "yaklaşık" işaretli.
- 6 piksel/mm altında yalnızca kalp hızı ve RR düzeni verilir; sınıflandırma modeli ve morfoloji bulguları çalıştırılmaz.
- Büyütmeden önce aynı testte (950 piksel) kalp hızı ±5 oranı %72, 650 pikselde %35 idi.

Gerçek gözlük çekimleri (sunucu başlatılmadan, aynı kod yoluyla):

| Çekim | Önce | Şimdi |
|---|---|---|
| Dizüstü ekranında 12 derivasyon, DAT fotoğrafı 1080×1440 (kırpıntı 1080×902, 4,1 piksel/mm) | "Kâğıt hızı okunamadı" (analiz 12,4 sn, soğuk) | "Kalp hızı yaklaşık 83, ritim düzenli. Kâğıt hızı yirmi beş varsayıldı. Ayrıntılı ölçüm için yaklaşın." Sayısallaştırma + ölçüm 2,7 sn (yazı okuma hariç; o en çok 1,6 sn ve koşut). 83 değeri fotoğrafta gözle sayımla uyumlu (80-90), dijital referansı yok |
| Uzaktan video karesi 720×1280 (kırpıntı 678×276) | "EKG çizgisi bulunamadı" | Reddediliyor: "Çok uzak. Biraz yaklaşın." İlk denemede bu kareden "64, düzensiz" gibi uydurma bir sonuç çıkmıştı; kapsama ve düzensizlik sınırları bunun için eklendi |
| Holter raporu sayfası (trend grafiği + ritim şeritleri) | "EKG çizgisi bulunamadı" | Hâlâ okunamıyor: 12 derivasyonlu EKG değil, desteklenmiyor |

**Doğrulanmayanlar:** yeni sürüm gerçek gözlükle canlı denenmedi (sunucu yeniden başlatılmadı). Benzetimdeki bulanıklık gerçek gözlük optiğinin ölçümü değil, tahminidir. Monitör parlaması ve moiré benzetimde yok. Yüksek çözünürlüklü fotoğraf (`Camera.photo`) gerçek cihazda denenmedi.

```powershell
cd C:\AI\glass-stream\healthvision\training; ..\.venv\Scripts\python.exe eval_lowres.py --n 18
```

## 4c. Parlak monitör, kendini onarma, kara kutu (2026-12-25 öğleden sonra)

**Teşhis (11:44 gerçek gözlük oturumu):** 477 kare geldi, **0 yakalama**. İki neden bulundu:

1. EKG işçisi kapalıydı: ısınma çağrısı 30 sn'de zaman aşımına uğramış, süreç kapatılmış ve bir sonraki analiz isteğine kadar yeniden kurulmamıştı (`"ecg zaman asimi (30 sn)"`).
2. Canlı yayında monitör patlıyordu: oturumun son karesinde ekran bölgesinde mavi kanalın %85'i 255, yerel kontrast ~0; algılayıcı ham karede de ton eşlemeli karede de hiçbir şey bulmadı. Kırmızı kanalda da içerik yok (yalnızca sıkıştırma blokları): yayın karesinden geri getirilecek bilgi kalmamış.

Meta DAT SDK'sında (1.0.1-1.2.0) pozlama, HDR, beyaz dengesi ya da odak denetimi **yoktur**; ayar gözlükte yapılamaz.

**Yapılan:** (a) yayında patlamış parlak ekran ya da eşik altı EKG izi sürerse fotoğrafla yoklama; (b) soluklaşmış EKG kırpıntısında arka plan düzleme; (c) parçalı + değişken RR okumalarını reddeden kural; (d) ölen işçinin 5 sn içinde fark edilip yeniden kurulması, tarama kapalıyken de sıcak tutma; (e) okunamayan denemeyle eşleşen yeniden çekimin "mükerrer" sayılıp belgeyi kilitlemesi düzeltildi; "yaklaşın" denildikten sonra belge kadrajda 1,25 kat büyürse bekleme erken biter; sunucu çalışırken bilgisayarı uyanık tutar (güç planı prizde 5 dk boşta kalınca uyutuyordu); (f) `data\logs\trace-*.jsonl` kara kutusu; (g) panel önizlemesi MJPEG.

**Algılayıcı, benzetilmiş aşırı pozlama** (18 fotoğraf, 720 piksel kare; doğrusal ışıkta kazanç + perdeleme + taşma + mavi-yeşil kayma + JPEG 60). EKG güveni ≥ 0,55 oranı:

| Pozlama kazancı | İşlemsiz | Kanal germe | Germe + CLAHE |
|---|---|---|---|
| 1 | 1,00 | 1,00 | 1,00 |
| 2 | 1,00 | 0,94 | 0,94 |
| 3,5 | 1,00 | 0,83 | 0,56 |
| 6 | 0,94 | 0,39 | 0,22 |

Algılayıcı benzetilmiş parlamaya dayanıklı, ön işleme zarar veriyor: **eklenmedi.** Gerçek yayında sorun parlamanın sıkıştırmayla birleşip içeriği tamamen silmesi; çare fotoğraf.

**Sayısallaştırma, benzetilmiş aşırı pozlama** (aynı 18 fotoğraf, EKG 950 piksel, sunucudaki yol):

| Kazanç | İşlemsiz | Arka plan düzleme | Kanal germe | Germe + CLAHE |
|---|---|---|---|---|
| 1 | 17/18, hepsi ±5 | 18/18, hepsi ±5 | 18/18 | 16/18 |
| 2 | 11/18, 10'u ±5 | **16/18, hepsi ±5** | 10/18 | 12/18 |
| 3,5 | 3/18, 1'i >10 hatalı | 1/18 | 3/18, 1'i >10 hatalı | 4/18 |
| 6 | 1/18 | 0/18 | 1/18 | 0/18 |

Düzleme yalnızca parlama imzasında uygulanır (pikselin ≥ %20'si doymuş **ve** en az doymuş kanalın en koyu %1'i ≥ 50). Temiz beyaz zeminli taramada (%45-48 doymuş, en koyu %1 = 2-16) sonuç düzlemeli ve düzlemesiz aynı çıktı; ona dokunulmuyor. **Gerçek gözlük karesi** (2026-12-24, parlak ekrandaki EKG, doymuş %29, en koyu %1 = 70): çizgi kapsaması 0,62 → 0,93, "okunamadı" → okundu (kırpıntı 678×276 olduğu için canlıda yine "çok uzak" reddedilir; ölçüm yalnızca ön işlemenin gerçek görüntüde işe yaradığını gösterir). 3,5 kat ve üzeri pozlamada çizgi görüntüde kalmıyor: **hiçbir ön işleme geri getirmiyor.**

**Daha uzaktan okuma** (EKG genişliği küçültülerek, büyütme hedefi 1900):

| EKG genişliği | Kırpıntı | Sonuç verdi | Kalp hızı ±5 | >10/dk hata |
|---|---|---|---|---|
| 380 | 0,11 MP | 6/18 | 6/6 | 0 |
| 460 | 0,16 MP | 10/18 | 9/10 | **1** |
| 550 | 0,23 MP | 15/18 | 14/15 | **1** |
| 650 | 0,33 MP | 18/18 | 17/18 | 0 |

0,22 MP eşiğinin altında yanlış kalp hızı riski artıyor: **eşik düşürülmedi.**

**Yanlış okumaların imzası:** bu iki ölçümdeki 116 sonuçta kalp hızı >5/dk sapan 6 okumanın 4'ünde çizgi parçalıydı (kapsama < 0,85) ve RR değişkendi (> 0,22). Sınırlı kipte bu ikisi birlikteyse artık sayı üretilmiyor: reddedilen 5 okumanın 4'ü yanlıştı; kalan 111'de >10/dk hata 3 → 1 (o da düzleme uygulanmamış 3,5 kat pozlama satırı). Tam okunan çizgide düzensiz ritim yine bildirilir.

**Uçtan uca** (telefon benzeticisi gerçek sunucuya TLS ile bağlandı, fotoğraf gecikmesi 1,2 sn benzetildi):

| Senaryo | Sonuç |
|---|---|
| Olağan akış | "EKG algılandı" 0,8-1,0 sn; sonuç anonsu 5,1-6,3 sn (sabitleme 0,25 + fotoğraf 1,6 + analiz 2,6-3,6 sn) |
| Yayın patlak, fotoğraf sağlam | Parlak ekran ipucu → yoklama 2,0 sn → "EKG algılandı" 3,7 sn → "Kalp hızı yaklaşık 82, ritim düzenli…" 6,6 sn. Aynı ekrana bakmaya devam: yeniden yoklandı, yeni kayıt yok |
| Yayın da fotoğraf da patlak | 1,8 ve 9,5 sn'de iki boş yoklama; 11,1 sn'de "Ekran çok parlak, içerik seçilemiyor…" |
| Panel önizlemesi (MJPEG) | Gelen her kare iletildi; bağlantı kapanınca görev bitti |
| EKG işçisi öldürüldü | 14 sn sonra hazır; ardından analiz çalıştı |

**Doğrulanmayanlar:** (1) Gerçek gözlükte fotoğrafın yayından **bağımsız pozlanıp pozlanmadığı** bilinmiyor (Meta belgelemiyor). Dünkü tek gerçek ekran fotoğrafı doğru pozlanmıştı ama o çekimde ekran kadrajı dolduruyordu. Fotoğraf da patlarsa yoklama yalnızca sesli uyarı verir. (2) Parlama benzetimi gerçek gözlük optiğinin ölçümü değildir. (3) iPhone'daki ses hattı değişikliği (aşağıda) cihazda denenmedi. (4) Benzetici 720×1280 kare yollar; gerçek yayın çoğu zaman 504×896'dır.

**iPhone (derlendi, cihazda denenmedi):** Meta belgesine göre HFP ses yolu kamera yayını başlamadan önce *ses akar durumda* kurulmalı; önceki sürüm yolu seçip bırakıyor, ilk ses yayın başladıktan sonra açılıyordu (bildirimin gözlükten duyulmamasının olası nedeni). Artık tarama boyunca boş bir ses motoru çalışıyor. Yayın açıkken kullanılamayan `Camera.photo` yolu ("Stream and Photo cannot use the camera at the same time") kaldırıldı. Canlı yayın kalitesi seçeneği, gerçek yayın boyutu göstergesi ve sunucunun kara kutusuna durum bildirimi eklendi.

```powershell
cd C:\AI\glass-stream\healthvision\server; ..\.venv\Scripts\python.exe -m pytest tests -q   # 84/84
```

## 5. EKG bulguları (PTB-XL, kâğıt düzeni, test yarısı)

| Model bulgusu | Duyarlılık | Özgüllük | Durum |
|---|---|---|---|
| Atriyal fibrilasyon | 0,89 | 0,957 | Açık |
| Atriyal flutter | 0,90 | 0,972 | Açık |
| PVC | 0,84 | 0,964 | Açık |
| PAC | 0,78 | 0,969 | Açık |
| Sağ dal bloğu | 0,87 | 0,962 | Açık |
| Sol dal bloğu | 0,98 | 0,966 | Açık |
| Sol ön fasiküler blok | 0,55 | 0,966 | Açık |
| Anteroseptal infarkt deseni | 0,66 | 0,975 | Açık |
| 1. derece / ileri AV blok | 0,15 / 0,40 | 0,96 / 0,97 | **Kapalı** |
| LVH, inferior infarkt, uzun QT | 0,25 / 0,21 / 0,35 | 0,95-0,97 | **Kapalı** |

Bu veri setinde nadir ritimler bilerek fazla örneklendi; gerçek hayattaki pozitif kestirim değeri daha düşük olur. Ritim bulguları en az 8 sn'lik kesintisiz şerit ister.

| Kurala dayalı bulgu | Duyarlılık | Özgüllük |
|---|---|---|
| Taşikardi / bradikardi | 0,98 / 0,97 | 0,91 / 0,87 |
| Erken atım | 0,89 | 0,89 |
| Geniş QRS | 0,78 | 0,91 |
| Düzensiz RR (AF etiketine göre) | 0,69 | 0,85 |
| Uzun PR | 0,42 | 0,93 |
| Yüksek voltaj (LVH etiketine göre) | 0,44 | 0,98 |
| Uzun QTc | 0,23 | 0,98 |

**ST yükselmesi güvenilir değildir.** İlk kural normal EKG'lerin %21,6'sında yanlış alarm veriyordu. J noktası ölçümüyle %2,1'e indi, ancak PTB-XL'in ST yükselmesi etiketlerinde duyarlılık yalnızca yaklaşık %4. Bu yüzden bulgu "deneysel" etiketlidir ve **uygulama STEMI'yi dışlayamaz**. Her EKG kartında bu uyarı sabittir.

## 6. Tahlil OCR (sentetik Türkçe raporlar, 60'ar rapor, 905 parametre)

| | Düz sayfa | Fotoğraf (1080x1440) | Video karesi (720x1280) |
|---|---|---|---|
| Parametre bulundu | %99,7 | %95,3 | %78,1 |
| Sayı doğru (bulunanlarda) | %99,8 | %99,2 | %96,9 |
| Birim doğru | %99,0 | %94,0 | %82,6 |
| Kullanıcıdan doğrulama istendi | %22,7 | %26,5 | %42,2 |
| **Sessiz hata** (yanlış ve uyarısız) | **0** | **0** | **0** |

Sıfır gözlenmesi sıfır olasılık demek değildir; fotoğrafta %95 güvenle üst sınır yaklaşık %0,35'tir. "Doğrulanmalı" oranının yüksek olması bilinçli bir tercihtir.

**2026-12-25.** Fotoğraf sütunu yeniden ölçüldü (60 rapor): bulundu %95,3, sayı doğru %99,2, sessiz hata 0; değişmedi. Monitörden okuma için küçük yazıyı büyütüp yeniden okumak denendi ve **işe yaramadı** (720×1280, 20 rapor: bulundu %69,3 → %67,0, sayı doğru %98,1 → %96,6, süre 2,8 → 4,0 sn); eklenmedi. **Gerçek monitörden tahlil okuma ölçülmedi:** 2026-12-24'teki tek gerçek deneme (ekrandaki tahlil, DAT fotoğrafı) bulanıktı ve hiçbir değer okunamadı. Monitörde tablo kadrajı doldurmalı (ekranı büyütün); okunamayınca artık bir kez söylenip sessizce yeniden çekiliyor.

## 7. Testlerin yakaladığı ve düzeltilen hatalar

| Hata | Etkisi | Çözüm |
|---|---|---|
| Üst kaynak iki kareyi bir kare sanıyor | Kalp hızı **iki kat** (65 yerine 128), üstelik "güvenilir" etiketli | Izgara periyodu öz-ilişkiyle bağımsız denetleniyor; doğrulanamazsa sayı yok |
| Eğik fotoğrafta satır kayması | Değerlerin **%23,5'i** bir alt/üst satırdan, uyarısız | Sayfa geometrisi yazı satırlarından çıkarılıyor; hizası şüpheli değer işaretleniyor |
| OCR yön sınıflandırıcısı | "99,0" → "066" | Kapatıldı |
| Kâğıt köşesi bulma | Tablonun yarısı kesiliyor | Yalnızca hiçbir yazıyı kesmiyorsa kullanılıyor |
| 25 mm/sn varsayımı | 50 mm/sn kâğıtta hız yarı çıkardı | Hız okunmadan sayı üretilmiyor |
| Görsel mükerrer denetimi | Aynı antetli farklı tahlil atlanabilirdi | Tahlilde karar okunan değerlere bırakıldı |
| `250.000` referansı | Normal trombosit "yüksek" | Referans da olabilirlik sınırıyla okunuyor |

## 8. Otomatik testler: 84/84

```powershell
cd C:\AI\glass-stream\healthvision\server; ..\.venv\Scripts\python.exe -m pytest tests -q
```

Diğerleri `training` klasöründe: `eval_measure.py`, `calibrate_classifier.py`, `eval_detector.py`, `eval_ecg_e2e.py`, `eval_labs.py`, `sim_phone.py` (sunucu açıkken). Veri: `fetch_data.py`.

## 9. Gerçek cihazda yapılacak kontrol listesi

- [ ] IPA derleniyor ve Sideloadly ile kuruluyor
- [ ] Gözlük eşleşiyor, görüntü akıyor, pil seviyesi görünüyor
- [ ] DAT fotoğrafı geliyor; çözünürlüğü ve ardından akışın sürdüğü not edilsin
- [ ] Kamera açıkken bildirim gözlükten duyuluyor (Meta SDK sorunu #358: A2DP bu sırada susuyor, HFP kullanılıyor; 2026-12-25'ten itibaren ses hattı kameradan önce açılıp açık tutuluyor). `trace` dosyasında `client` satırındaki `audio_out` / `can_speak` bunu kaydeder
- [ ] Parlak monitörde yoklama fotoğrafı EKG'yi gösteriyor mu (`trace`: `photo` satırında `det` ve `bright`)
- [ ] Ses hattı açıkken canlı yayın kare hızı düşüyor mu (`client` satırında `stream_fps`)
- [ ] Gözlük çıkarılınca okuma duruyor, telefon hoparlörüne geçmiyor
- [ ] Prompt Ver: gözlük mikrofonu, olmazsa iPhone mikrofonu
- [ ] Mikrofon açıkken kamera kare hızı
- [ ] En az 10 gerçek tahlil ve 10 gerçek EKG, sonuçlar elle karşılaştırılarak
