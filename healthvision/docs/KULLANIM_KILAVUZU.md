# HealthVision AI Kullanım Kılavuzu

> HealthVision araştırma amaçlıdır. Tıbbi cihaz değildir, tanı koymaz. Göğüs ağrısı, nefes darlığı, bayılma gibi belirtilerde sonucu beklemeden **112'yi arayın**. Bir bulgunun listelenmemesi, olmadığı anlamına gelmez.

## 1. Bilgisayarı başlatma

PowerShell'de:

```powershell
C:\AI\glass-stream\healthvision\START_HEALTHVISION.ps1
```

Servislerin durumu yazılır ve panel açılır (`http://127.0.0.1:8101`). Kapatmak için aynı komutun sonuna `-Stop` ekleyin.

| Seçenek | Ne yapar |
|---|---|
| `-GlassBridge` | Mevcut GlassBridge yayını için node sunucusunu da açar |
| `-NoLlm` | Dil modelini açmaz; asistan hazır açıklamalarla yanıt verir |
| `-NoBrowser` | Paneli tarayıcıda açmaz |

**Bilgisayarın başında olmayacaksanız:** sunucu çalıştığı sürece bilgisayarın boşta kalıp uykuya geçmesini kendisi engeller (ekran kapanabilir; `data\settings.json` içinde `"keep_awake": false` ile kapatılır). Bunu aşan iki şey vardır: **dizüstünün kapağını kapatmayın ve prizde tutun.** Telefon bilgisayara aynı Wi-Fi ağından ulaşır; farklı ağdaysanız iki cihazda da Tailscale açık ve giriş yapılmış olmalıdır.

## 2. Gözlüksüz veya yeni uygulama kurmadan deneme

- **Dosyadan:** panelde *Dosyadan analiz → Görüntü seç*.
- **GlassBridge ile:** scripti `-GlassBridge` ile başlatın, iPhone'da GlassBridge'den yayını açın (adres `ws://BİLGİSAYAR:8000/ingest`), panelde *GlassBridge yayınını tara*'ya basın. Bu yolda yüksek çözünürlüklü fotoğraf alınmaz, video karesi kullanılır.

GlassBridge yayını şifresizdir ve 8000 portundaki sayfadan ağdaki herkes izleyebilir. Gerçek sağlık belgelerini bu yolla değil, HealthVision uygulamasıyla tarayın.

## 3. iPhone uygulaması

1. GitHub'da **Actions → Build HealthVision** çalışmasından `HealthVision-ipa` dosyasını indirin, zip'ten çıkarın.
2. Sideloadly ile iPhone'a yükleyin (GlassBridge'deki adımların aynısı). Ücretsiz Apple ID ile 7 günde bir yenilenmelidir.
3. Panelde *iPhone eşleştir → QR kodu göster*, iPhone'un **Kamera** uygulamasıyla okutun. Kod tek kullanımlık ve 10 dakika geçerlidir. Evdeyken 192.168… ile başlayan, dışarıdayken Tailscale'in 100… ile başlayan adresini seçin.
4. Uygulamada *Ayarlar → Meta AI ile eşleştir*.

Her derlemede iki dosya üretilir. `HealthVision-ipa` gerçek gözlükte çalıştığı bilinen SDK 1.0.1 ile derlenir; **bunu kurun.** `HealthVision-ipa-sdk1.1.1`, kamera yayınını 500 kbps ile sınırlayan hatanın düzeltildiği SDK ile derlenir ve canlı görüntü daha net olabilir; ancak bazı 2. nesil gözlüklerde "Gözlük yazılımını güncelle" döngüsü bildirilmiştir. Denemek isterseniz kurun; tarama açılmıyorsa `HealthVision-ipa`'yı yeniden kurun (eşleştirme korunur).

**Önemli:** Meta, Geliştirici Modu'nda aynı anda tek uygulamanın kayıtlı kalmasına izin verir. HealthVision'ı eşleştirince GlassBridge ve NetSight'ın kaydı düşer; onlara dönmek için o uygulamadan yeniden eşleştirin.

## 4. Tarama

1. *Sağlık taramasını başlat*.
2. Belgeye bakın ve başınızı birkaç saniye sabit tutun. Başka bir şey yapmanız gerekmez: belge algılanır, net kare seçilir, gözlük fotoğraf çeker, analiz edilir, arşivlenir ve sonuç seslendirilir.
3. Aynı belgeye bakmaya devam etmek yeni kayıt açmaz.
4. Bitince *Taramayı durdur*.

İyi sonuç için kâğıt karenin çoğunu doldursun, düz dursun ve ışık yansımasın.

Tarama sırasında sonuç gelince ekran kapanmaz: sonuç canlı görüntünün altında *Son sonuç* kartında görünür ve seslendirilir; karta dokununca ayrıntı açılır.

### Monitörden ve uzaktan okuma

Gözlük fotoğrafı 1080×1440 pikseldir. EKG kadrajın tamamını doldursa bile milimetre başına yaklaşık 4 piksel düşer; bu çözünürlükte:

| Çekimde EKG | Ne ölçülür |
|---|---|
| Küçük / uzak (mm başına 6 pikselden az) | Yalnızca **kalp hızı ve ritim düzeni**. Anons: "Kalp hızı yaklaşık 83, ritim düzenli. Ayrıntılı ölçüm için yaklaşın." |
| Orta (6-9 piksel) | Hız, PR, QT; QRS yaklaşık ("geniş QRS" eşiği 140 ms) |
| Yakın / yüksek çözünürlük (9 piksel ve üzeri) | Tüm ölçümler ve bulgular |
| Çok uzak | Analiz yapılmaz: "Çok uzak. Biraz yaklaşın." |

- Uzaktan yalnızca hız okunduysa aynı EKG'ye **yaklaşmanız yeterlidir**: belge kadrajda belirgin büyüyünce kendiliğinden yeniden çekilir ve ayrıntılı sonuç eskisinin yerine geçer.
- Okunamayan belge bir kez söylenir ("EKG okunamadı. Biraz yaklaşın ve düz bakın."), ardından sessizce yeniden denenir; okunamayan denemeler arşivde birikmez.
- Ekrandaki EKG'yi büyütmek (zoom) ve ekrana dik bakmak, yaklaşmakla aynı etkiyi yapar.

### Parlak monitör

Gözlük kamerasının pozlaması ayarlanamaz (Meta SDK'da böyle bir denetim yok). Çevre loşken beyaz zeminli EKG açık bir monitör **canlı yayında tamamen patlayabilir**; o zaman algılayıcı yayında hiçbir şey göremez. Bunun için:

- Yayında içeriği patlamış parlak bir ekran ya da eşiğin altında kalan bir EKG izi yaklaşık 1 sn sürerse sunucu **fotoğraf çekip ona bakar** ("yoklama"). Fotoğrafta EKG ya da tahlil varsa olağan akış sürer: "EKG algılandı", ardından sonuç.
- Fotoğrafta belge yoksa yoklama 6, 12, 20 sn arayla yinelenir (her fotoğraf yayını yaklaşık 1 sn yavaşlatır). Başka yere bakınca bekleme sıfırlanır.
- Ekran fotoğrafta da patlaksa iki denemeden sonra söylenir: **"Ekran çok parlak, içerik seçilemiyor. Biraz yaklaşın ya da ekran parlaklığını kısın."** Yaklaşınca ekran kadrajın daha büyük kısmını kaplar ve kamera pozlamayı ona göre düşürür.
- Soluklaşmış (orta düzeyde parlamış) EKG fotoğrafı analizden önce düzeltilir; çizgi görüntüde hiç kalmamışsa sonuç "okunamadı" olur, sayı uydurulmaz.

### Canlı yayın kalitesi

Canlı yayın gözlükten telefona **Bluetooth** ile gelir; bant dardır ve bu SDK sürümünde yayın 500 kbps ile sınırlıdır. Çözünürlük ile kare hızı birlikte yükselmez; bant yetmeyince gözlük çözünürlüğü kendisi düşürür (720×1280 → 504×896). *Ayarlar → Gözlük → Canlı yayın*:

| Seçenek | Ne zaman |
|---|---|
| Dengeli · 720p · 15 kare/sn (varsayılan) | Genel kullanım |
| Akıcı · 504p · 24 kare/sn | Görüntü takılıyorsa |
| Net · 720p · 7 kare/sn | Kareler bulanık / bloklu geliyorsa |

Gerçekte gelen boyut ve hız Canlı Tarama ekranındaki *Gözlük yayını* satırında görünür. **EKG ve tahlil yayından değil, ayrıca çekilen 1080×1440 fotoğraftan okunur;** yayın yalnızca belgeyi bulmak içindir. `HealthVision-ipa-sdk1.1.1` derlemesi 500 kbps sınırını kaldıran SDK sürümünü kullanır (aşağıda 3. bölüm).

## 5. EKG kartı

- Üstte orijinal fotoğraf (dokununca büyür), altında ölçümler.
- Her ölçümün altında *Cihaz: …* yazıyorsa, bu EKG cihazının kâğıda bastığı değerdir.
- **Kâğıt hızı okunamazsa** (monitörde çoğu zaman yazmaz) standart **25 mm/sn varsayılır** ve bu hem kartta ("VARSAYILDI") hem anonsta ("Kâğıt hızı yirmi beş varsayıldı") söylenir. Kayıt 50 mm/sn ise gerçek kalp hızı söylenenin **iki katı**, süreler yarısıdır; kayıt kartındaki *Kâğıt hızı varsayıldı* bölümünden doğru değeri seçin, ölçüm yeniden yapılır. Kazanç (mm/mV) hiçbir zaman varsayılmaz: okunamadıysa genlik ve ST ölçümü yapılmaz.
- Varsayımı kapatmak için `data\settings.json` içine `"assume_standard_calibration": false` yazıp sunucuyu yeniden başlatın. Kapalıyken hız okunamazsa **"Kâğıt hızını onaylayın"** çıkar ve hiçbir sayı üretilmez.
- *[deneysel]* etiketli ST bulguları henüz güvenilir değildir.

## 6. Tahlil kartı

| Renk | Anlamı |
|---|---|
| Yeşil | Belgedeki referans aralığında |
| Kırmızı | Belgedeki aralığın dışında (tek başına acil durum demek değildir) |
| Sarı | Emin olunamadı; belgeye bakıp doğrulayın |
| Gri | Okunamadı; tahmin edilmedi |

Satıra dokununca açıklama, geçmiş grafiği ve belgede okunan ham metin açılır. Sarı ve gri satırlarda *Belgeye bakıp değeri gir* ile düzeltebilirsiniz.

## 7. PROMPT VER

Her ekranın altındadır. Mikrofon düğmesini **basılı tutup** konuşun veya bir kez dokunup konuşun; susunca gönderilir. *Sürekli* modda cevap bitince yeniden dinler; cevap sırasında "dur" ya da "yeter" diyerek kesebilirsiniz.

Asistan yalnızca kayıtlı ölçümleri açıklar. Kayıtta olmayan bir sayı içeren cümleyi göstermez ve bunu belirtir.

## 8. Ses ve gizlilik

- Sağlık bilgisi yalnızca gözlükten veya kulaklıktan okunur. Bağlantı koparsa okuma durur. Gözlük ses çıkışı olarak bağlı değilken ilk bildirimde uygulama **"Hoparlörden oku?"** diye sorar; siz onaylamadan telefon hoparlöründen okumaz (*Ayarlar → Ses → Telefon hoparlörüne izin ver* ile de açılıp kapanır).
- Canlı Tarama ekranındaki *Ses çıkışı* satırı sesin nereye gittiğini gösterir.
- Sonuçlar varsayılan olarak ayrıntılı okunur (kalp hızı, bulgu ve parametre adları). Gözlüğün hoparlörünü yanınızdakiler duyabilir; kalabalıkta *Ayarlar → Ses → Ayrıntı → Kısa* seçin.
- **Ses hattı:** tarama başlarken gözlüğün ses bağlantısı kameradan ÖNCE açılır ve tarama boyunca açık tutulur (Meta'nın belgelediği sıra; yayın önce başlarsa ses yolu sessizce bozuluyor). Bunun için ilk taramada mikrofon izni istenir ve tarama sırasında iPhone'da turuncu mikrofon noktası yanar. **Ses kaydedilmez ve hiçbir yere gönderilmez;** mikrofon verisi atılır. *Ayarlar → Ses → Tarama boyunca ses hattını açık tut* ile kapatılabilir (kapalıyken bildirim gözlükten duyulmayabilir).
- Mikrofonun sesi yalnızca PROMPT VER açıkken dinlenir.
- Görüntü ve kayıtlar bu bilgisayarda şifreli durur (`data` klasörü); hiçbir yapay zekâ servisine gönderilmez.
- Şifreleme anahtarı Windows hesabınıza bağlıdır. **Windows'u yeniden kurarsanız arşiv açılamaz.** Önemli kayıtları önceden PDF veya ZIP olarak dışa aktarın.

## 9. Sorun giderme

| Belirti | Çözüm |
|---|---|
| iPhone bağlanamıyor | Aynı Wi-Fi'da veya ikisinde de Tailscale açık mı? Güvenlik Duvarı'nda Python için *Özel ağlar* iznini açın |
| Gözlükten ses gelmiyor | Canlı Tarama ekranındaki *Ses çıkışı* satırı gözlüğü gösteriyor mu? Mikrofon izni verildi mi (iOS Ayarlar → HealthVision)? *Ayarlar → Ses → Tarama boyunca ses hattını açık tut* açık olsun. Taramayı durdurup yeniden başlatın. *Ayarlar → Sesi dene*. Yankı engellemeyi kapatın |
| "EKG'ye baktım, ölçmedi" | `data\logs\trace-YYYYAAGG.jsonl` (kara kutu) o an ne olduğunu satır satır gösterir: yayın boyutu, algılayıcının gördüğü en iyi iz, yoklamalar, fotoğrafın gelme süresi, analiz durumu, telefonun ses yolu. Görüntü ve ölçüm değeri içermez |
| EKG analizi "hazır değil" | Kendiliğinden 15 sn içinde yeniden başlar; olmuyorsa `data\logs\server.err.log` |
| "Gözlük yazılımını güncelle" | Düğmeye basıp Meta AI'da güncellemeyi tamamlayın |
| Sunucu açılmıyor | `data\logs\server.err.log` dosyasına bakın |
| Asistan çok yavaş | `-NoLlm` ile başlatın |
