# HealthVision API ve Mimari

Etkileşimli doküman sunucu açıkken: `http://127.0.0.1:8101/docs`

## Akış

```
Ray-Ban Meta Gen 2 ──DAT SDK──► iPhone (HealthVision)
                                   │  wss://PC:8443/ingest     kareler (GlassBridge ile aynı seq/ack protokolü)
                                   │  wss://PC:8443/ws/mobile  olaylar, sorular, bildirimler
                                   ▼
            ┌──────────── ana süreç (FastAPI) ────────────┐
            │ LatestFrame ► Belge algılama (ONNX, CPU)     │
            │            ► Smart Medical Capture Engine    │
            │ Arşiv (AES-256-GCM + SQLite) · Sohbet · STT  │
            └──────┬───────────────┬───────────────┬──────┘
             OCR işçisi      EKG işçisi       llama-server
          (PP-OCRv6+Tess.) (torch, GPU)     (Vulkan, 127.0.0.1)
```

Mevcut `server.js` (port 8000), GlassBridge ve NetSight değişmedi. İstenirse HealthVision onun `/view` kanalına sıradan bir izleyici gibi bağlanır.

OCR ve EKG ayrı süreçlerdedir. Bunun iki nedeni var: birbirlerini ve canlı görüntüyü bloke etmezler; ayrıca torch, onnxruntime ve scikit-learn aynı süreçte yüklenince Windows'ta kilitleniyordu. Biri çökerse yalnızca o servis yeniden başlar.

## Kapılar ve yetki

| Kapı | Kim | Yetki |
|---|---|---|
| `0.0.0.0:8443` (TLS) | iPhone | `Authorization: Bearer <cihaz jetonu>`. Uygulama yalnızca eşleştirmede öğrendiği sertifika parmak izini kabul eder |
| `127.0.0.1:8101` | Bu bilgisayardaki panel | Jeton yok; Host ve Origin yerel değilse 401 |
| `127.0.0.1:8102` | llama-server | Her açılışta değişen rastgele anahtar |

Eşleştirme: `GET /api/pairing` (yalnızca panel) tek kullanımlık kod üretir → telefon `POST /api/pair {code, name}` → `{token}`. 5 dakikada 10 hatalı denemeden sonra 429.

## REST

| Yöntem ve yol | Açıklama |
|---|---|
| `GET /api/health`, `/api/health/{servis}` | Servis durumu; hazır değilse 503 |
| `GET /api/status` | Donanım, modeller, gecikmeler, ayarlar |
| `POST /api/session/start?source=phone\|relay`, `/api/session/stop` | Tarama oturumu. Oturum yokken gelen kare işlenmez ve tutulmaz |
| `POST /api/capture/{id}/photo` | Telefonun DAT fotoğrafı (ham JPEG) |
| `POST /api/capture/{id}/failed` | Fotoğraf alınamadı; en iyi video karesi kullanılır |
| `POST /api/upload?kind=auto\|ecg\|lab` | Elle görüntü yükleme (ham JPEG/PNG) |
| `GET /api/records` | Süzgeç: `kind, subtype, since, until, archived, limit, offset` |
| `GET / PATCH / DELETE /api/records/{id}` | Kayıt; PATCH: `archived, user_verified, physician_verified, physician_note, user_note` |
| `GET /api/records/{id}/files/{ad}` | `original.jpg, corrected.jpg, enhanced.jpg, signal.csv/.hea/.dat` |
| `POST /api/records/{id}/calibration` | `{speed, gain}`: EKG'yi onaylanan kâğıt hızıyla yeniden hesaplar |
| `POST /api/records/{id}/labs/{anahtar}` | `{value}`: kullanıcının belgeden doğruladığı değer |
| `GET /api/records/{id}/compare?other=` | Önceki kayıtla fark; farklı kişiye aitse reddeder |
| `GET /api/trends/{anahtar}` | Parametrenin zaman serisi (ortak birimde) |
| `GET /api/records/{id}/export.{pdf\|json\|csv\|zip}` | ZIP, EKG için WFDB içerir |
| `GET /api/tts?text=` | Windows Türkçe sesiyle WAV |
| `POST /api/ask` | `{text, record?, conversation?, history?}`: tek seferlik soru |
| `GET/DELETE /api/devices` | Eşleşmiş telefonlar |

## `/ws/mobile` mesajları

Sunucudan: `hv_state`, `hv_live` (algılama kutusu, kalite, gecikme), `hv_event` (`detected, captured, analyzing, duplicate, low_quality, error`), `hv_capture_request {id}`, `hv_record {record}`, `hv_deleted {id}`, `hv_speak {text, level}`, `hv_answer {event: question|context|sentence|blocked|error|done}`.

Telefondan: `hello {caps}`, `session {on, source}`, `ask {text, record, conversation, history}`, `ask_cancel {conversation}`, `conversation_new`, `photo_failed {id}`, `ping`.

## `/ws/voice`

İkili PCM16 mono 16 kHz gönderilir; `hv_transcript {final, text}` döner. `{"type":"end"}` bas-konuş bırakıldı demektir.

## Kayıt durumları

`ok` · `needs_calibration` (kâğıt hızı okunamadı, sayı üretilmedi) · `insufficient` (okunamadı) · `failed` (hata; orijinal saklanır)

## Veri dizini

```
data/
  archive.db        üstveri açık, içerik şifreli
  records/<id>/     *.enc (AES-256-GCM)
  secrets/          DPAPI korumalı ana anahtar, TLS anahtarı, cihaz jetonu özetleri
  logs/
```

## Yapılandırma

`data/settings.json` veya `HV_` önekli ortam değişkeni: `HV_TLS_PORT`, `HV_PANEL_PORT`, `HV_LLM_ENABLED`, `HV_LLM_VRAM_FREE`, `HV_DEVICE=cpu`, `HV_ECG_TILE`, `HV_ECG_RESAMPLE`, `HV_DATA`, `HV_MODELS`.
