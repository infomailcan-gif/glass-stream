"""Yapilandirma. Oncelik: ortam degiskeni (HV_*) > data/settings.json > varsayilan."""

from __future__ import annotations

import json
import os
from pathlib import Path

from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parents[2]  # ...\healthvision
DATA = Path(os.environ.get("HV_DATA", ROOT / "data"))
MODELS = Path(os.environ.get("HV_MODELS", ROOT / "models"))
TOOLS = ROOT / ".tools"
SETTINGS_FILE = DATA / "settings.json"


class Settings(BaseModel):
    # Ag: telefon TLS portuna baglanir, panel yalnizca bu bilgisayardan acilir
    tls_port: int = 8443
    panel_port: int = 8101
    # Mevcut GlassBridge yayinini da kaynak olarak dinle (node server.js /view)
    relay_enabled: bool = False
    relay_url: str = "ws://127.0.0.1:8000/view"

    # Algilama / yakalama
    detect_fps: float = 10.0
    detect_min_conf: float = 0.55
    stable_hits: int = 3  # son `stable_window` karede en az bu kadar ayni belge
    stable_window: int = 5
    min_quality: float = 0.45
    photo_timeout_s: float = 10.0  # gercek gozlukte foto 3,1-5,3 sn suruyor (2026-12-25 oturumu); 6 sn sinirdaydi
    low_quality_hint_s: float = 4.0
    # EKG'de hiz yazisi okunamazsa (monitorden okuma) 25 mm/sn varsay ve bunu bildir. Kapaliyken olcum uretilmez.
    assume_standard_calibration: bool = True
    read_retries: int = 2  # okunamayan belge icin sessiz yeniden cekim sayisi
    # Sunucu calisirken bilgisayar "bosta" diye uyumasin (ekran kapanabilir). Hekim bilgisayarin basinda degilken
    # Windows varsayilan olarak dakikalar icinde uykuya gecer ve telefon sunucuya ulasamaz.
    keep_awake: bool = True
    # Hizli sonuctan sonra gozlugun 12 MP fotografiyla ayrintili okuma (QRS / QT / aks / ST). Telefon yayini kisa sure durdurur.
    hires_detail: bool = True
    # Aktarim suresini dosya boyutu belirler (Bluetooth ~25-40 KB/sn): low ~0,2-0,5 MB, medium ~0,5 MB, high 1-1,5 MB.
    # Okuma bozulursa "medium" yapilir; uygulamayi yeniden derlemek gerekmez (istekle birlikte gonderilir).
    hires_quality: str = Field("low", pattern="^(low|medium|high)$")
    hires_resolution: str = Field("full", pattern="^(large|full)$")
    # 12 MP, yayin fotografinin ~2,7 kati cozunurluk verir (gercek oturum 2026-12-25: 1,59 -> 4,34 ve 2,13 -> 5,61 px/mm).
    # Hizli okumada cozunurluk bunun altindaysa 12 MP de ayrintili okuma esigine (ecg.pipeline.LOWRES_PX_MM = 4,3)
    # cikamaz: yayin 12-17 sn bosuna durur. O durumda 12 MP istenmez. 1,55 x 2,7 = 4,2 (sinirda olan da denenir).
    hires_min_px_mm: float = 1.55

    # Konusma modeli
    llm_enabled: bool = True
    llm_url: str = "http://127.0.0.1:8102"
    llm_ctx: int = 6144

    # Bildirim
    speech_detail: str = Field("detailed", pattern="^(short|detailed)$")


def load_settings() -> Settings:
    data: dict = {}
    if SETTINGS_FILE.exists():
        try:
            data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except ValueError:
            data = {}
    for name in Settings.model_fields:
        env = os.environ.get("HV_" + name.upper())
        if env is not None:
            data[name] = env
    return Settings(**data)


def save_settings(s: Settings) -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(s.model_dump_json(indent=2), encoding="utf-8")


settings = load_settings()
