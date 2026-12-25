"""Servisleri bir araya getirir: kare akisi, yakalama, analiz, bildirim, LLM sureci, saglik durumu."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import subprocess
import threading
import time
import uuid
from collections import deque

from . import __version__, explain, hardware, modelstore
from .archive import Archive
from .capture import Capture, CaptureEngine, Detection
from .config import DATA, MODELS, Settings
from .conversation import Conversation
from .imaging import decode
from .pipeline import Pipeline
from .security import Devices, Vault, ensure_certificate
from .speech import SpeechToText, TextToSpeech
from .trace import LiveSummary, Trace
from .visit.service import VisitService
from .worker import Worker


class LatestFrame:
    """Tek yuvali kare tamponu: yavas kalinirsa eski kare ATILIR, gecikme birikmez."""

    def __init__(self) -> None:
        self._c = threading.Condition()
        self._v = None
        self.received = self.dropped = 0

    def put(self, jpeg: bytes, seq: int | None) -> None:
        with self._c:
            self.received += 1
            self.dropped += self._v is not None
            self._v = (jpeg, seq, time.time())
            self._c.notify()

    def take(self, timeout: float):
        with self._c:
            if self._v is None:
                self._c.wait(timeout)
            v, self._v = self._v, None
            return v


def _kill_on_close_job() -> int | None:
    """Ana surec nasil kapanirsa kapansin (cokme dahil) llama-server'i da kapatan Windows is nesnesi."""
    import ctypes
    from ctypes import wintypes as wt

    class Basic(ctypes.Structure):
        _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", wt.DWORD), ("c", ctypes.c_size_t), ("d", ctypes.c_size_t), ("e", wt.DWORD),
                    ("f", ctypes.c_size_t), ("g", wt.DWORD), ("h", wt.DWORD)]

    class Ext(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("m", ctypes.c_size_t * 4)]

    k = ctypes.windll.kernel32
    k.CreateJobObjectW.restype = ctypes.c_void_p
    job = k.CreateJobObjectW(None, None)
    if not job:
        return None
    x = Ext()
    x.basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    return job if k.SetInformationJobObject(ctypes.c_void_p(job), 9, ctypes.byref(x), ctypes.sizeof(x)) else None


def hold_awake(continuous: bool) -> bool:
    """Bilgisayar bosta kaldi diye uyumasin (ekran kapanabilir). True: Windows istegi kabul etti.

    Istek bu is parcacigina baglidir ve surec kapaninca kendiliginden kalkar; sistem ayari DEGISMEZ.
    Dizustu kapagini kapatmak ya da pilin bitmesi bunu asar.
    """
    try:
        import ctypes

        es_continuous, es_system_required = 0x80000000, 0x00000001
        return bool(ctypes.windll.kernel32.SetThreadExecutionState((es_continuous if continuous else 0) | es_system_required))
    except (AttributeError, OSError):
        return False  # Windows degil


class LlmServer:
    """llama.cpp (Vulkan) alt sureci. Yalnizca 127.0.0.1'i dinler, rastgele anahtar ister."""

    def __init__(self, cfg: Settings) -> None:
        self.cfg, self.key, self.proc, self.error, self.device = cfg, secrets.token_urlsafe(24), None, None, None
        self.layers, self.warm_s = 0, None

    def start(self) -> None:
        exe = next((MODELS / "llama-cpp" / "bin").rglob("llama-server.exe"), None)
        gguf = MODELS / "llm" / "model.gguf"
        if not self.cfg.llm_enabled or exe is None or not gguf.exists():
            self.error = "LLM kapali ya da model indirilmemis"
            return
        port = self.cfg.llm_url.rsplit(":", 1)[1].strip("/")
        self.device = self._pick_device(str(exe))
        cmd = [str(exe), "-m", str(gguf), "-c", str(self.cfg.llm_ctx), "--host", "127.0.0.1", "--port", port, "--reasoning", "off", "-np", "1", "--no-webui"]
        self.layers = self._gpu_layers() if self.device else 0
        cmd += ["--device", self.device, "-ngl", str(self.layers)] if self.layers else ["--device", "none", "-ngl", "0"]
        log = open(self.cfg_dir() / "llm.log", "wb")
        self._job = _kill_on_close_job()
        self.proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, env={**os.environ, "LLAMA_API_KEY": self.key},
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if self._job:
            import ctypes

            ctypes.windll.kernel32.AssignProcessToJobObject(ctypes.c_void_p(self._job), ctypes.c_void_p(int(self.proc._handle)))

    @staticmethod
    def _gpu_layers() -> int:
        """Katman basina ~56 MB + ~420 MB sabit (olculdu). EKG iscisine ~2,2 GB birakilir.

        Daha azi birakilinca Windows modeli paylasilan bellege itiyor: 30 katmanda 4 tok/sn, 22 katmanda
        22 tok/sn (training/tune_llm.py, EKG iscisi yukluyken).
        """
        if os.environ.get("HV_LLM_GPU_LAYERS"):
            return int(os.environ["HV_LLM_GPU_LAYERS"])
        free = (hardware.gpu_info() or {}).get("vram_free_mb") or 0
        return max(0, min(42, int((free - int(os.environ.get("HV_LLM_VRAM_FREE", "2250")) - 420) / 56)))

    def warm_up(self) -> None:
        """Ilk istekte Vulkan golgelendiricileri derlenir (bu kartta ~90 sn). Kullanici beklemesin diye acilista yapilir."""
        import httpx

        from .conversation import SYSTEM

        for _ in range(240):
            if self.proc is None or self.proc.poll() is not None:
                return
            try:
                if httpx.get(self.cfg.llm_url + "/health", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        try:
            t0 = time.time()
            httpx.post(self.cfg.llm_url + "/v1/chat/completions", headers={"Authorization": f"Bearer {self.key}"}, timeout=300,
                       json={"messages": [{"role": "system", "content": SYSTEM * 2}, {"role": "user", "content": "Merhaba"}], "max_tokens": 8, "cache_prompt": True,
                             "chat_template_kwargs": {"enable_thinking": False}})
            self.warm_s = round(time.time() - t0, 1)
        except httpx.HTTPError as e:
            self.error = repr(e)[:200]

    @staticmethod
    def cfg_dir():
        from .config import DATA

        (DATA / "logs").mkdir(parents=True, exist_ok=True)
        return DATA / "logs"

    @staticmethod
    def _pick_device(exe: str) -> str | None:
        """NVIDIA Vulkan aygitini sec (tumlesik Intel'i degil)."""
        try:
            out = subprocess.run([exe, "--list-devices"], capture_output=True, text=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            for ln in (out.stdout + out.stderr).splitlines():
                if "NVIDIA" in ln and ":" in ln:
                    return ln.split(":")[0].strip()
        except (OSError, subprocess.SubprocessError):
            pass
        return None

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()

    def health(self) -> dict:
        alive = self.proc is not None and self.proc.poll() is None
        return {"running": alive, "warm": self.warm_s is not None, "warm_s": self.warm_s, "device": self.device, "gpu_layers": self.layers, "error": self.error}


class Hub:
    def __init__(self, cfg: Settings) -> None:
        self.cfg, self.vault, self.devices = cfg, Vault(), Devices()
        self.cert, self.cert_key, self.fingerprint = ensure_certificate()
        self.archive = Archive(self.vault)
        self.ocr, self.ecg = Worker("ocr", "healthvision.workers:OcrService"), Worker("ecg", "healthvision.workers:EcgService")
        self.pipe = Pipeline(self.archive, self.ocr, self.ecg, self._on_pipeline, lambda cid: self.engine.forget(cid))
        self.stt, self.tts, self.llm = SpeechToText(), TextToSpeech(), LlmServer(cfg)
        self.conv = Conversation(self.archive, cfg.llm_url, self.llm.key)
        self.frames = LatestFrame()
        self.mode = "ecg"  # "ecg": belge / EKG taramasi, "visit": nabiz olcumu. Ikisi AYNI ANDA calismaz
        self.visit = VisitService(cfg.visit, self.ocr, self.emit, lambda text, tag: self.speak(text, dedupe_s=2, tag=tag),
                                  lambda: self.emit({"type": "hv_speak_cancel"}), self.trace_log)
        self.engine = CaptureEngine(cfg, self._request_photo, self._on_capture, self._on_capture_event, self.archive.new_id, can_photo=self._can_photo,
                                    busy=lambda: self.pipe.active > 0 or time.time() < self._quiet_until or bool(self._detail))
        self.detector, self.detector_error = None, None
        self.session: dict | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.mobiles: dict[int, dict] = {}  # id -> {"q": Queue, "caps": set, "panel": bool}
        self.sources = self.answering = 0
        self.relay_state = "off"
        self.lat = {"decode": 0.0, "detect": 0.0, "frame_age": 0.0}
        self.proc_times: deque[float] = deque(maxlen=40)
        self.ingest_times: deque[float] = deque(maxlen=60)
        self.last_detection: dict | None = None
        self.last_jpeg: bytes | None = None
        self.preview: tuple[int, bytes] | None = None  # panel onizlemesi: (sira, JPEG); algilamayi BEKLEMEZ
        self.viewers = 0  # acik MJPEG onizleme baglantisi
        self.awake = False  # bilgisayari uyanik tutma istegi kabul edildi mi (hold_awake)
        self.trace, self._live_sum = Trace(DATA / "logs"), LiveSummary()
        self.clients: dict[str, dict] = {}  # telefonun bildirdigi durum (ses yolu, yayin boyutu); kara kutu icin
        self._photo_asked: dict[str, float] = {}
        self._said: dict[str, float] = {}
        self._quiet_until = 0.0  # sonuc anonsu bitene kadar fotograf istenmez
        self._known_said: dict[str, float] = {}  # kayit -> "daha once bakildi" / sonuc anonsunun son zamani
        self._detail: dict[str, tuple[str, float, list | None]] = {}  # bekleyen 12 MP istegi: id -> (kayit, zaman, kutu)
        self._detail_fails = 0
        self._fail: tuple[str, int, float, str] | None = None  # son okunamayan canli kayit: (id, art arda sayi, zaman, tur)
        self._stop = threading.Event()

    def trace_log(self, ev: str, **kw) -> None:
        self.trace.log(ev, **kw)

    # ------------------------------------------------------------ yasam dongusu
    def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        threading.Thread(target=self._boot_llm, daemon=True).start()
        self.ocr.start_async()
        self.ecg.start_async()
        threading.Thread(target=self._boot, daemon=True).start()
        threading.Thread(target=self._detect_loop, daemon=True, name="detect").start()
        threading.Thread(target=self._keep_warm, daemon=True, name="warm").start()

    def _boot_llm(self) -> None:
        self.llm.start()
        self.llm.warm_up()
        self.push_state()

    def _boot(self) -> None:
        try:
            from .detector import DocumentDetector

            self.detector = DocumentDetector()
        except Exception as e:
            self.detector_error = repr(e)[:200]
        try:
            self.stt.load()
        except Exception as e:
            self.stt.error = repr(e)[:200]
        self.push_state()

    def _warm_once(self, warm: bool = True) -> None:
        for w in (self.ecg, self.ocr):
            if warm and self.mode != "visit" and w.state == "ready" and not w._lock.locked():  # is varken ve Vizit'te araya girme
                try:
                    w.call("warm", timeout=30)
                except Exception as e:
                    self.trace.log("worker_error", name=w.name, error=str(e).splitlines()[0][:160])
            if w.revive():  # oldu ya da takildigi icin kapatildiysa ilk analizi bekletmeden hemen yeniden kur
                self.trace.log("worker_revive", name=w.name, restarts=w.restarts, error=(w.error or "").splitlines()[0][:120] if w.error else None)
                self.push_state()

    def _keep_warm(self) -> None:
        """Isciler 15 sn'de bir kisa bir cagriyla sicak tutulur; olen isci 5 sn icinde fark edilip yeniden baslatilir.

        Tarama kapaliyken de calisir: acilde ilk bakista soguk baslangic (~12 sn) odenmemeli.
        """
        n = 0
        self.awake = self.cfg.keep_awake and hold_awake(True)  # bu is parcacigi sunucu boyunca yasar
        self.trace.log("server_start", version=__version__, keep_awake=self.awake, llm=self.cfg.llm_enabled)
        while not self._stop.wait(5):
            n += 1
            if self.awake:
                hold_awake(False)  # bosta kalma sayacini da sifirla (surekli istegi yok sayan guc planlarina karsi)
            self._warm_once(warm=n % 3 == 0)

    def stop(self) -> None:
        self._stop.set()
        self.llm.stop()
        self.ocr.stop()
        self.ecg.stop()
        self.visit.shutdown()
        self.trace.log("server_stop")
        self.trace.close()
        self.archive.close()

    # ------------------------------------------------------------ yayin
    def emit(self, msg: dict, only_panel: bool = False) -> None:
        """Her is parcacigindan guvenle cagrilabilir."""
        if self.loop is None or self.loop.is_closed():
            return
        text = json.dumps(msg, ensure_ascii=False, default=str)
        self.loop.call_soon_threadsafe(self._fanout, text, msg.get("type") in ("hv_live", "hv_visit"), only_panel)

    def _fanout(self, text: str, lossy: bool, only_panel: bool) -> None:
        for m in self.mobiles.values():
            if only_panel and not m["panel"]:
                continue
            q: asyncio.Queue = m["q"]
            if lossy and q.qsize() > 4:
                continue  # yavas istemci: canli durum mesaji atlanir, kayit / sesli bildirim atlanmaz
            if q.qsize() < 500:
                q.put_nowait(text)

    def speak(self, text: str, level: str = "info", dedupe_s: float = 20, tag: str | None = None) -> None:
        """tag: kara kutuya yazilacak ad. Sonuc cumleleri (olcum degeri icerir) gunluge METIN olarak yazilmaz."""
        now = time.time()
        if self.mode == "visit" and not (tag or "").startswith("visit"):
            return  # Vizit'te EKG / belge anonslari susar; suren analizin kaydi yine olusur ve listede gorunur
        if now - self._said.get(text, 0) < dedupe_s:
            return
        self._said = {k: t for k, t in self._said.items() if now - t < 300}
        self._said[text] = now
        if (tag or "").startswith("result"):
            # Sonuc okunurken yeni fotograf cekilmez (deklansor sesi anonsun ustune biniyordu); ~14 harf/sn
            self._quiet_until = now + min(9.0, 1.0 + len(text) / 14)
        self.trace.log("speak", what=tag or text[:80], level=level, listeners=sum("speech" in m["caps"] for m in list(self.mobiles.values())))
        self.emit({"type": "hv_speak", "id": uuid.uuid4().hex[:10], "text": text, "level": level, "time": now})

    # ------------------------------------------------------------ oturum
    def start_session(self, source: str, mode: str | None = None) -> dict:
        """mode verilmezse suren oturumun modu korunur (telefon yeniden baglaninca Vizit kapanmasin); yeni oturum EKG'dir."""
        mode = mode or (self.mode if self.session else "ecg")
        self.engine.reset()
        self._fail = None
        self.session = {"id": uuid.uuid4().hex[:10], "started": time.time(), "source": source, "captures": 0}
        self._set_mode(mode)
        self.trace.log("session_start", id=self.session["id"], source=source, mode=self.mode, version=__version__, ecg=self.ecg.state, ocr=self.ocr.state,
                       detector=self.detector is not None, can_photo=self._can_photo())
        threading.Thread(target=self._warm_once, daemon=True).start()
        self.push_state()
        return self.session

    def _set_mode(self, mode: str) -> None:
        """EKG taramasi <-> Vizit. Vizit'te belge algilama, fotograf istegi, EKG isinmasi ve EKG anonsu DURUR."""
        if mode != self.mode:
            self.trace.log("mode", mode=mode)
        self.mode = mode
        if mode == "visit":
            self._detail.clear()  # bekleyen 12 MP istegi: gelirse yok sayilir
            self._photo_asked.clear()
            self._fail, self.last_detection = None, None
            self.frames.take(0)
            self.engine.reset()
            self.visit.start()
        else:
            self.visit.stop()

    def set_visit(self, on: bool, source: str = "phone") -> dict:
        """Vizit butonu. Oturum yoksa baslatir; kapatinca EKG taramasina doner (oturum surer)."""
        if self.session is None:
            if on:
                self.start_session(source, "visit")
            return {"mode": self.mode, "session": self.session}
        if (self.mode == "visit") != on:
            self._set_mode("visit" if on else "ecg")
            if not on:
                self.engine.reset()
                threading.Thread(target=self._warm_once, daemon=True).start()
        self.push_state()
        return {"mode": self.mode, "session": self.session}

    def stop_session(self) -> None:
        if self.session:
            self.trace.log("session_stop", id=self.session["id"], captures=self.session["captures"], frames=self.frames.received, dropped=self.frames.dropped)
        self.session, self.last_detection, self.last_jpeg, self.preview = None, None, None, None
        self._set_mode("ecg")
        self.engine.reset()
        self.push_state()

    def on_frame(self, jpeg: bytes, seq: int | None, t_ms: float | None = None) -> None:
        now = time.time()
        self.ingest_times.append(now)
        if self.session:  # oturum yoksa kare islenmez ve tutulmaz
            self.preview = ((self.preview[0] + 1) if self.preview else 1, jpeg)
            if self.mode == "visit":  # kare EKG algilamasina HIC gitmez
                self.last_jpeg = jpeg
                self.visit.on_frame(jpeg, now, t_ms)
            else:
                self.frames.put(jpeg, seq)

    def client_status(self, name: str, d: dict) -> None:
        """Telefonun kendi durumu (ses yolu, gozluk yayini). Degisince kara kutuya yazilir: 'ses neden gelmedi' sorusunun cevabi."""
        keep = {k: d.get(k) for k in ("audio_out", "audio_private", "can_speak", "speech_on", "stream_w", "stream_h", "stream_fps", "sent_fps", "rtt_ms", "battery", "photo_ms", "app")}
        if self.clients.get(name) != keep:
            self.clients[name] = keep
            self.trace.log("client", name=name, **{k: v for k, v in keep.items() if v is not None})

    @staticmethod
    def _rate(d: deque) -> float:
        now = time.time()
        r = [t for t in list(d) if now - t < 3]
        return round((len(r) - 1) / (r[-1] - r[0]), 1) if len(r) > 2 and r[-1] > r[0] else 0.0

    # ------------------------------------------------------------ algilama dongusu
    def _detect_loop(self) -> None:
        while not self._stop.is_set():
            v = self.frames.take(0.5)
            if v is None or self.session is None or self.detector is None or self.mode == "visit":
                continue
            jpeg, seq, t_in = v
            t0 = time.perf_counter()
            try:
                img = decode(jpeg)
                if img is None:
                    continue
                t1 = time.perf_counter()
                dets = self.detector.scan(img, rotate=True)
                t2 = time.perf_counter()
                st = self.engine.on_frame(jpeg, img, dets)
            except Exception as e:  # tek kare hatasi akisi durdurmasin
                self.detector_error = repr(e)[:200]
                continue
            self.last_jpeg = jpeg
            now = time.time()
            self.proc_times.append(now)
            for k, x in (("decode", (t1 - t0) * 1000), ("detect", (t2 - t1) * 1000), ("frame_age", (now - t_in) * 1000)):
                self.lat[k] = round(0.8 * self.lat[k] + 0.2 * x, 1) if self.lat[k] else round(x, 1)
            self.last_detection = st
            fps = {"in": self._rate(self.ingest_times), "ai": self._rate(self.proc_times)}
            self.emit({"type": "hv_live", "seq": seq, **st, "latency": self.lat, "fps": fps})
            self._live_sum.add(st, dets, img.shape)
            if (s := self._live_sum.due(now)) is not None:
                self.trace.log("live", **s, fps=fps, detect_ms=self.lat["detect"], age_ms=self.lat["frame_age"])
            # Analiz surerken algilama seyreltilir: islemci sayisallastirma ve yazi okumaya kalir, sonuc daha erken gelir
            rest = 1 / (3.0 if self.answering else 4.0 if self.pipe.active else self.cfg.detect_fps) - (time.perf_counter() - t0)
            if rest > 0:
                self._stop.wait(rest)

    # ------------------------------------------------------------ yakalama geri cagrilari
    def _can_photo(self) -> bool:
        if self.mode == "visit":
            return False  # fotograf cekimi gozluk yayinini durdurur: nabiz sinyali kopar
        return any("photo" in m["caps"] for m in list(self.mobiles.values())) and (self.session or {}).get("source") == "phone"

    def _request_photo(self, cid: str) -> bool:
        ok = self._can_photo()
        if ok:
            self._photo_asked = {k: t for k, t in self._photo_asked.items() if time.time() - t < 60}
            self._photo_asked[cid] = time.time()
            self.emit({"type": "hv_capture_request", "id": cid})
        return ok

    # ------------------------------------------------------------ 12 MP ayrinti fotografi
    def _request_detail(self, rec: dict, native: float | None = None) -> None:
        """Hizli sonuc (kalp hizi, ritim) soylendi: QRS / QT / aks / ST icin gozlugun 12 MP fotografini iste.

        Yayin fotografi 1080x1440 ile sinirli; monitordeki tam sayfa EKG'de bu mm basina 2-3 piksel eder.
        12 MP fotograf ayni EKG'yi ~2,8 kat daha fazla pikselle verir. Telefon bu sirada yayini durdurup yeniden
        baslatir (Meta SDK: yayin ile fotograf ayni anda calismaz); Bluetooth'ta 10-50 sn surebilir.
        Yalnizca "hires" yetenegi bildiren uygulama surumunden istenir; iki kez ust uste gelmezse oturumda birakilir.
        """
        now = time.time()
        for k in [k for k, v in self._detail.items() if now - v[1] > 90]:  # cevapsiz kalan istek
            self._detail.pop(k)
            self._detail_fails += 1
        if (not self.cfg.hires_detail or self._detail or self._detail_fails >= 2 or rec.get("source") != "dat_photo"
                or not any("hires" in m["caps"] for m in list(self.mobiles.values()))):
            return
        if native is not None and native < self.cfg.hires_min_px_mm:
            # EKG cok kucuk: 12 MP de ayrinti esigine cikamaz, yayini 12-17 sn bosuna durdurur (config.hires_min_px_mm)
            self.trace.log("detail_skip", record=rec["id"], native_px_per_mm=native)
            return
        did = self.archive.new_id("ecg")
        self._detail[did] = (rec["id"], now, rec.get("box"))
        self.trace.log("detail_request", capture=did, record=rec["id"])
        self.emit({"type": "hv_capture_request", "id": did, "hires": True, "box": rec.get("box"),
                   "quality": self.cfg.hires_quality, "resolution": self.cfg.hires_resolution})
        self.speak("Ayrıntı için yüksek çözünürlüklü fotoğraf alınıyor.", dedupe_s=5, tag="detail")

    def _detail_photo(self, did: str, data: bytes) -> bool:
        from .imaging import TURNS, encode_jpeg, relative_turn, turned

        old, t0, _ = self._detail.pop(did)
        wait_ms = int((time.time() - t0) * 1000)
        img, det, turn, how, box = decode(data), None, None, None, None
        raw_kb, raw_size = len(data) // 1024, None if img is None else f"{img.shape[1]}x{img.shape[0]}"
        if img is not None:
            # Tani icin ham fotograf hizli kaydin yaninda SIFRELI saklanir (kayit silinince o da silinir): 12 MP okuma
            # basarisiz olursa yeni kayit atiliyor ve neyin geldigi gorulemiyordu.
            try:
                self.archive.put_file(old, "detail.jpg", data)
            except OSError:
                pass
            # Gozluk 12 MP fotografi algilayicinin ham yonunde (yan) gonderiyor; yan EKG'yi algilayici yine buluyor ama
            # sayisallastirici okuyamiyor (2026-12-25: 4 denemenin 4'u). Yon once az onceki dik yayin fotografindan,
            # o olmazsa dort yonde algilayicidan (yatay kutu + guven) secilir.
            ref = self.archive.get_file(old, "original.jpg")
            ref = decode(ref) if ref else None
            turn, n = relative_turn(img, ref) if ref is not None else (None, 0)
            how = f"eslesme:{n}" if n else "algilayici"
            best = None
            if self.detector is not None:
                for t in ([turn] if n else TURNS):
                    v = turned(img, t)
                    d = next((x for x in self.detector.scan(v) if x.cls == "ecg" and x.conf >= 0.35), None)
                    if d is None:
                        continue
                    wide = (d.box[2] - d.box[0]) * v.shape[1] >= 1.2 * (d.box[3] - d.box[1]) * v.shape[0]  # EKG sayfasi yataydir
                    if best is None or d.conf * (1.0 if wide else 0.5) > best[0]:
                        best = (d.conf * (1.0 if wide else 0.5), t, d)
            if best is not None:
                turn, det = best[1], best[2]
            elif not n:
                turn = None
            img = turned(img, turn)
            if det is not None:
                # Yalnizca EKG ve cevresi (%20 pay) saklanir ve okunur: 12 MP'nin tamami 3-4 MB, her adimda yeniden cozuluyor
                h, w = img.shape[:2]
                bw, bh = det.box[2] - det.box[0], det.box[3] - det.box[1]
                x1, y1 = max(0.0, det.box[0] - 0.2 * bw), max(0.0, det.box[1] - 0.2 * bh)
                x2, y2 = min(1.0, det.box[2] + 0.2 * bw), min(1.0, det.box[3] + 0.2 * bh)
                img = img[int(y1 * h):max(int(y2 * h), int(y1 * h) + 1), int(x1 * w):max(int(x2 * w), int(x1 * w) + 1)]
                box = ((det.box[0] - x1) / (x2 - x1), (det.box[1] - y1) / (y2 - y1), (det.box[2] - x1) / (x2 - x1), (det.box[3] - y1) / (y2 - y1))
            if turn is not None or det is not None:
                data = encode_jpeg(img, 92)
        self.trace.log("detail_photo", capture=did, record=old, ok=img is not None, kb=raw_kb, wait_ms=wait_ms, size=raw_size,
                       det=None if det is None else [det.cls, round(det.conf, 2)], turn=None if img is None else 90 * TURNS.index(turn), how=how,
                       crop=None if img is None else f"{img.shape[1]}x{img.shape[0]}")
        if img is None:
            self._detail_fails += 1
            return False
        self._detail_fails = 0
        cap = Capture(did, "ecg", det.conf if det else 0.5, box, data, "dat_photo_hires", time.time(), None,
                      {"note": "ayrinti_12mp", "recheck": old, "timing": {"stabilize_ms": 0, "photo_ms": int((time.time() - t0) * 1000)}})
        self.emit({"type": "hv_event", "event": "captured", "capture": did, "cls": "ecg", "source": cap.source, "quality": None})
        return self.pipe.submit(cap)

    def photo_failed(self, cid: str) -> None:
        if cid in self._detail:  # 12 MP fotograf alinamadi: hizli sonuc gecerli kalir, sessiz
            old = self._detail.pop(cid)[0]
            self._detail_fails += 1
            self.trace.log("detail_photo", capture=cid, record=old, ok=False)
            return
        self.engine.photo_failed(cid)

    def photo(self, cid: str, data: bytes) -> bool:
        if self.mode == "visit":  # Vizit'e gecmeden hemen once istenmis fotograf
            self.trace.log("photo_ignored", capture=cid)
            return False
        if cid in self._detail:
            return self._detail_photo(cid, data)
        img = decode(data)
        det = None
        if img is not None and self.detector is not None:
            det = next((d for d in self.detector.scan(img) if d.conf >= 0.35), None)
        asked = self._photo_asked.pop(cid, None)
        self.trace.log("photo", capture=cid, kb=len(data) // 1024, size=None if img is None else f"{img.shape[1]}x{img.shape[0]}",
                       wait_ms=None if asked is None else int((time.time() - asked) * 1000), det=None if det is None else [det.cls, round(det.conf, 2)],
                       bright=None if img is None else round(float((img[::4, ::4].max(2) >= 245).mean()), 3))
        return self.engine.on_photo(cid, data, img, det)

    def upload(self, data: bytes, kind: str) -> str:
        """Elle yukleme (panel / test): algila ve dogrudan analiz et."""
        img = decode(data)
        if img is None:
            raise ValueError("Görüntü dosyası okunamadı")
        dets = self.detector.scan(img) if self.detector else []
        d = dets[0] if dets else None
        if kind in ("ecg", "lab", "document"):
            d = next((x for x in dets if x.cls == kind), None) or Detection(kind, 0.0, (0.0, 0.0, 1.0, 1.0))
        if d is None:
            raise LookupError("Görüntüde EKG ya da tahlil belgesi bulunamadı")
        cid = self.archive.new_id(d.cls)
        box = None if d.conf == 0 else d.box
        self.emit({"type": "hv_event", "event": "detected", "capture": cid, "cls": d.cls})
        if not self.pipe.submit(Capture(cid, d.cls, d.conf, box, data, "upload", time.time())):
            raise OverflowError("Analiz kuyruğu dolu")
        return cid

    def _on_capture(self, cap: Capture) -> None:
        if self.mode == "visit":
            return
        if self.session:
            self.session["captures"] += 1
        self.trace.log("captured", capture=cap.id, cls=cap.cls, source=cap.source, note=cap.meta.get("note"), timing=cap.meta.get("timing"),
                       quality=cap.quality.score if cap.quality else None, reasons=cap.quality.reasons if cap.quality else None)
        self.emit({"type": "hv_event", "event": "captured", "capture": cap.id, "cls": cap.cls, "source": cap.source, "quality": cap.quality.dict() if cap.quality else None})
        self.pipe.submit(cap)

    def _on_capture_event(self, ev: str, d: dict) -> None:
        if self.mode == "visit":
            return
        self.trace.log("event", event=ev, **d)
        self.emit({"type": "hv_event", "event": ev, **d})
        if ev == "detected":
            if not (self._fail and time.time() - self._fail[2] < 45):  # sessiz yeniden denemede tekrar anons etme
                self.speak(explain.say_detected(d["cls"]), dedupe_s=4)
        elif ev == "duplicate":
            self._say_known(d.get("record"))
        elif ev == "low_quality":  # "too_far" dahil: hekime talimat verilmez (bos metin = sessiz)
            if text := explain.say_low_quality(d["reasons"]):
                self.speak(text, dedupe_s=30)
        elif ev in ("probe_empty", "probe_known", "unconfirmed", "photo_lost"):
            # Onceki uygulama surumu "Fotograf cekiliyor" yazisini ancak bu olayla kaldirir (ses YOK: speak cagrilmaz)
            self.emit({"type": "hv_event", "event": "too_far", "silent": True})
            if ev == "probe_known":  # ayni ekrana bakmayi surdururken 40 sn'de bir yinelenir: seyrek soyle
                self._say_known(d.get("record"), again_s=180)
            if ev == "probe_empty" and d.get("hint") == "glare" and d.get("count", 0) >= 2 and not d.get("failed"):
                # Ekran yayinda da fotografta da patlak: hekim neden okunmadigini bilsin
                self.speak(explain.say_low_quality(["ekran_parlak"]), dedupe_s=90)

    def _say_known(self, rid: str | None, again_s: float = 30.0) -> None:
        """"Bu EKG'ye daha once bakildi": ayni kayit icin `again_s` icinde (ve sonucu yeni okunduysa) yinelenmez."""
        now = time.time()
        if not rid or now - self._known_said.get(rid, 0) < again_s:
            return
        self._known_said = {k: t for k, t in self._known_said.items() if now - t < 900}
        self._known_said[rid] = now
        self.speak(explain.say_known(rid.split("-")[0]), dedupe_s=8, tag="known")

    def _on_pipeline(self, ev: str, d: dict) -> None:
        if ev == "record":
            rec = d["record"]
            self._known_said[rec["id"]] = time.time()  # sonucu az once okundu: hemen ardindan "daha once bakildi" denmez
            e = rec.get("ecg") or {}
            self.trace.log("record", id=rec["id"], kind=rec["kind"], status=rec["status"], source=rec.get("source"), note=rec.get("note"), ms=rec.get("analysis_ms"),
                           timing=rec.get("timing"), size=f"{rec.get('width')}x{rec.get('height')}", limited=e.get("limited"), issues=e.get("issues"),
                           coverage=e.get("coverage"), reliability=e.get("reliability"), lab_n=len((rec.get("lab") or {}).get("results", [])) or None,
                           signal=d.get("signal") if rec["kind"] == "ecg" else None)
            live = rec.get("source") in ("dat_photo", "video_frame", "dat_photo_hires")
            if live and (self._upgrade_failed(rec) or self._retry_or_settle(rec)):
                return
            self.emit({"type": "hv_record", "record": rec})
            urgent = rec["kind"] == "ecg" and any(f.get("urgent") for f in rec["ecg"].get("findings", []))
            self.speak(explain.say_result(rec, self.cfg.speech_detail), "attention" if urgent else "info", dedupe_s=1, tag=f"result:{rec['kind']}:{rec['status']}")
            if live and rec["kind"] == "ecg" and rec["status"] == "ok" and rec["ecg"].get("limited") and self.mode != "visit":
                self.engine.allow_upgrade(rec["id"])  # yaklasilirsa ayrintili olcum icin yeniden cekilir
                # ayrintili okuma icin 12 MP fotograf (uygulama destekliyorsa ve EKG yeterince buyukse)
                self._request_detail(rec, (d.get("signal") or {}).get("native_px_per_mm") or None)
        else:
            self.trace.log("pipeline", event=ev, **{k: v for k, v in d.items() if k in ("capture", "cls", "detail", "record")})
            self.emit({"type": "hv_event", "event": ev, **d})
            if ev == "duplicate":  # "okunuyor" denildi, analiz ayni belge oldugunu buldu: sessiz kalma
                self._say_known(d.get("record"), again_s=0)
            if ev == "error":
                self.speak("Belge analiz edilemedi. Orijinal fotoğraf saklandı.")

    def _upgrade_failed(self, rec: dict) -> bool:
        """Uzaktan yalnizca hizi okunan EKG'ye yaklasilinca yapilan yeniden cekimin sonucu.

        Okunduysa eski (sinirli) kaydin yerine gecer. Okunamadiysa eski kayit kalir, yenisi sessizce atilir.
        """
        old = rec.get("upgrade_of")
        if not old or rec["kind"] != "ecg":
            return False
        hires = rec.get("source") == "dat_photo_hires"
        # 12 MP fotograf da yalnizca sinirli sonuc verdiyse yeni bir sey yok: ayni cumle iki kez okunmasin
        if rec["status"] == "ok" and not (hires and (rec.get("ecg") or {}).get("limited")):
            if self.archive.delete(old, "ayrintili_okuma"):
                self.emit({"type": "hv_deleted", "id": old})
            self._known_said[old] = time.time()
            return False
        self.archive.delete(rec["id"], "yeniden_deneme")
        self.engine.forget(rec["id"])
        if not hires:
            self.engine.allow_upgrade(old)
            self.engine.hold(6.0)
        return True

    def _retry_or_settle(self, rec: dict) -> bool:
        """Canli taramada okunamayan belge: bir kez soyle, sonra sessizce yeniden cek.

        Ayni belgenin onceki okunamayan denemesi arsivde birikmez (yerine yenisi gecer). True: kayit
        okunamadi ve burada islendi.
        """
        now, prev = time.time(), self._fail
        streak = prev[1] if prev and now - prev[2] < 45 and prev[3] == rec["kind"] else 0
        if streak:
            self.archive.delete(prev[0], "yeniden_deneme")
            self.emit({"type": "hv_deleted", "id": prev[0]})
        if rec["status"] != "insufficient":
            self._fail = None
            return False
        self._fail = (rec["id"], streak + 1, now, rec["kind"])
        self.engine.forget(rec["id"])
        # Ilk okunamayista hemen bir kez daha dene; sonra seyrekles (art arda deklansor sesi rahatsiz ediyordu).
        # Hekim yaklasirsa (belge kadrajda 1,25 kat buyurse) bekleme erken biter (CaptureEngine.hold).
        self.engine.hold((1.0, 5.0, 10.0)[min(streak, 2)])
        self.emit({"type": "hv_record", "record": rec, "retry": True})
        if streak < 2:  # ilk iki okunamayista hekimden bir sey istenmez; sistem kendisi yeniden ceker
            self.speak(explain.say_retry(rec["kind"]), dedupe_s=30, tag=f"retry:{rec['kind']}")
        else:
            self.speak(explain.say_result(rec, self.cfg.speech_detail), dedupe_s=30, tag=f"result:{rec['kind']}:{rec['status']}")
        return True

    # ------------------------------------------------------------ durum
    def services(self) -> dict[str, dict]:
        q = self.pipe.queues
        return {
            "camera_streaming": {"ready": True, "sources": self.sources, "fps": self._rate(self.ingest_times), "relay": self.relay_state, "viewers": self.viewers,
                                 "clients": self.clients},
            "document_detection": self.detector.health() if self.detector else {"ready": False, "error": self.detector_error or "yukleniyor"},
            "medical_capture": {"ready": self.detector is not None, "session": bool(self.session), "received": self.frames.received, "dropped": self.frames.dropped},
            "image_quality": {"ready": True},
            "ecg_digitization": self.ecg.health(),
            "ecg_analysis": {**self.ecg.health(), "queue": q["ecg"].qsize(), "last_total_ms": self.pipe.last_ms.get("ecg")},
            "laboratory_ocr": {**self.ocr.health(), "queue": q["doc"].qsize(), "last_total_ms": self.pipe.last_ms.get("lab")},
            "medical_explanation": {"ready": True},
            "speech_recognition": self.stt.health(),
            "text_to_speech": self.tts.health(),
            "conversation": {"ready": self.llm.health()["warm"], **self.llm.health(), "first_ms": self.conv.last_first_ms, "blocked_sentences": self.conv.blocked},
            "medical_archive": {"ready": True, "records": self.archive.stats()},
            "model_management": {"ready": True, "models": {m["name"]: m["ready"] for m in modelstore.status()}},
            "visit": self.visit.health(),
            "mobile_api": {"ready": True, "clients": sum(not m["panel"] for m in self.mobiles.values()), "keep_awake": self.awake},
        }

    def state(self) -> dict:
        s = self.services()
        return {"type": "hv_state", "version": __version__, "mode": self.mode, "session": self.session, "sources": self.sources, "relay": self.relay_state,
                "services": {k: bool(v.get("ready")) for k, v in s.items()}, "latency": {**self.lat, "ecg_ms": self.pipe.last_ms.get("ecg"), "lab_ms": self.pipe.last_ms.get("lab"),
                "assistant_first_ms": self.conv.last_first_ms}, "speech_detail": self.cfg.speech_detail, "hardware": hardware.gpu_info()}

    def push_state(self) -> None:
        self.emit(self.state())
