"""Vizit servisi (ana surec): kare kuyrugu, isci surecleri, zamanlama, bildirim. Agir hesap burada YAPILMAZ.

Uc bagimsiz hat: (1) kare -> motor, her kare; (2) monitor OCR'i, ~1 sn; (3) sinir agi dogrulamasi, ~2,5 sn. Biri
yavaslarsa ya da cokerse digerleri ve canli goruntu etkilenmez.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Callable

from ..config import VisitSettings
from ..worker import Worker, WorkerError
from .announce import Announcer
from .monitor import Readings


class FrameClock:
    """Telefon kare zamanini (ms) sunucu saatine cevirir: ag gecikmesinin EN KUCUGU sabit ofset sayilir.

    Varis zamani oynaktir; nabiz evresini bozar. Uygulama zaman gondermiyorsa varis zamani kullanilir.
    """

    def __init__(self) -> None:
        self.off: deque[tuple[float, float]] = deque()
        self.last = 0.0
        self.source = "varis"

    def __call__(self, arrival: float, t_ms: float | None) -> float:
        if t_ms is None:
            self.source, t = "varis", arrival
        else:
            d = arrival - t_ms / 1000
            if self.off and abs(d - self.off[-1][1]) > 5:
                self.off.clear()  # telefon saati degisti / yeniden baglandi
            self.off.append((arrival, d))
            while self.off[0][0] < arrival - 30:
                self.off.popleft()
            self.source, t = "telefon", t_ms / 1000 + min(x for _, x in self.off)
        t = max(t, self.last + 0.001) if t > self.last - 2 else t  # zaman geri gitmez
        self.last = t
        return t


class VisitService:
    BATCH = 8

    def __init__(self, cfg: VisitSettings, ocr: Worker, emit: Callable, speak: Callable[[str, str], None], cancel: Callable[[], None], log: Callable) -> None:
        self.cfg, self.ocr, self.emit, self.speak, self.cancel, self.log = cfg, ocr, emit, speak, cancel, log
        c = cfg.model_dump()
        self.engine = Worker("visit", "healthvision.visit.engine:VisitEngine", cfg=c)
        self.nn = Worker("visit-nn", "healthvision.visit.neural:NeuralService", cfg=c)
        self.use_nn = cfg.rhythmformer or cfg.bigsmall or cfg.cliffphys
        self.on = False
        self.started: float | None = None
        self._q: deque = deque(maxlen=cfg.queue_frames)
        self._c = threading.Condition()
        self._gen = 0  # her acilista artar: onceki oturumun gec kalan sonuclari yok sayilir
        self.received = self.dropped = self.done = 0
        self.times: deque[float] = deque(maxlen=60)
        self.nn_info: dict = {}
        self._off_t = 0.0
        self._clear()

    def _clear(self) -> None:
        self.clock, self.voice, self.screens = FrameClock(), Announcer(self.cfg.say_insufficient), {}
        self.last: dict | None = None
        self.monitor_box: dict[int, dict] = {}
        self.ocr_ms = self.age_ms = None
        self._emit_t = 0.0
        self.reasons: dict[str, int] = {}

    # ------------------------------------------------------------ yasam dongusu
    def start(self) -> None:
        if self.on:
            return
        self._gen += 1
        with self._c:
            self._q.clear()
        self._clear()
        self.received = self.dropped = self.done = 0
        self.on, self.started = True, time.time()
        self.log("visit_start", engine=self.engine.state, nn=self.nn.state)
        g = self._gen
        for f in (self._frames_loop, self._monitor_loop, *([self._neural_loop] if self.use_nn else [])):
            threading.Thread(target=f, args=(g,), daemon=True, name=f.__name__).start()

    def stop(self) -> None:
        if not self.on:
            return
        self.on, self._off_t = False, time.time()
        self._gen += 1
        with self._c:
            self._q.clear()
            self._c.notify_all()
        self.cancel()
        self.log("visit_stop", seconds=round(time.time() - (self.started or 0)), frames=self.received, dropped=self.dropped, reasons=self.reasons)
        self._clear()
        threading.Thread(target=self._forget, args=(self._gen,), daemon=True).start()

    def _forget(self, g: int) -> None:
        """Hasta tamponlarini hemen sil; sinir agi sureci bir sure sonra kapanir (VRAM ve RAM EKG'ye kalir)."""
        try:
            if self.engine.state == "ready":
                self.engine.call("reset", timeout=20)
        except WorkerError:
            pass
        end = time.time() + self.cfg.nn_keep_s
        while time.time() < end:
            if self._gen != g:
                return  # Vizit yeniden acildi: modeller yuklu kaldi
            time.sleep(0.5)
        if self._gen == g and self.nn.state == "ready":
            self.nn.stop()
            self.nn._stopping = False
            self.log("visit_nn_unloaded")

    def shutdown(self) -> None:
        self.on = False
        self._gen += 1
        self.engine.stop()
        self.nn.stop()

    # ------------------------------------------------------------ kareler
    def on_frame(self, jpeg: bytes, arrival: float, t_ms: float | None = None) -> None:
        if not self.on:
            return
        with self._c:
            self.received += 1
            self.dropped += len(self._q) == self._q.maxlen  # dolunca EN ESKI kare atilir: gecikme birikmez
            self._q.append((self.clock(arrival, t_ms), jpeg))
            self._c.notify()

    def _live(self, g: int) -> bool:
        return self.on and g == self._gen

    def _frames_loop(self, g: int) -> None:
        while self._live(g):
            with self._c:
                if not self._q:
                    self._c.wait(0.5)
                batch = [self._q.popleft() for _ in range(min(self.BATCH, len(self._q)))]
            if not batch:
                continue
            try:
                r = self.engine.call("step", batch, timeout=60)
            except WorkerError as e:
                self.log("worker_error", name="visit", error=str(e).splitlines()[0][:160])
                time.sleep(1)
                continue
            if not self._live(g):
                return
            now = time.time()
            self.done += len(batch)
            self.times.extend([now] * len(batch))
            if r is not None:
                self.last, self.age_ms = r, round((now - r["t"]) * 1000)
                self._report(now, r)

    def _fps(self) -> float:
        now = time.time()
        return round(sum(now - t < 3 for t in list(self.times)) / 3, 1)

    def _report(self, now: float, r: dict) -> None:
        f = next((p for p in r["people"] if p["focus"]), None)
        live = {s["id"] for s in r["screens"]} | {0}
        for i in [i for i, x in self.screens.items() if i not in live and not x.view(now)]:
            del self.screens[i]
            self.monitor_box.pop(i, None)
        ok = {i: {k: v["value"] for k, v in x.view(now).items() if v["confirmed"] and v["age_s"] < 6} for i, x in self.screens.items()}
        cancel, say = self.voice.step(now, f, ok)
        if cancel:
            self.cancel()
        if say:
            self.speak(*say)
        if f:
            k = f["hr"]["reason"] or f["hr"]["level"]
            self.reasons[k] = self.reasons.get(k, 0) + 1
        if now - self._emit_t >= 0.11:
            self._emit_t = now
            self.emit(self.message(now, r))

    def message(self, now: float, r: dict) -> dict:
        mons = [{"screen": i, "box": self.monitor_box.get(i, {}).get("box"), "values": x.view(now), "patient": None, "match": "dogrulanmadi"}
                for i, x in self.screens.items() if x.view(now)]
        return {"type": "hv_visit", **r, "monitors": mons, "age_ms": self.age_ms, "fps": self._fps(), "queue": len(self._q), "dropped": self.dropped,
                "clock": self.clock.source, "models": self.models(), "infer_ms": {**r["ms"], "ocr": self.ocr_ms, **self.nn_info.get("ms", {})},
                "device": self.nn_info.get("device"), "research": "Araştırma prototipi"}

    def models(self) -> list[str]:
        m = ["YOLO26n", "ByteTrack", *(["Face Landmarker"] if self.cfg.face_model else []), *(["Pose Landmarker"] if self.cfg.pose_model else []), "POS", "CHROM",
             *(["PP-OCRv6"] if self.cfg.monitor_ocr and self.ocr.state == "ready" else [])]
        names = {"rhythmformer": "RhythmFormer", "bigsmall": "BigSmall", "cliffphys": "CliffPhys", "raft": "RAFT-Small"}
        return m + [names[k] for k in self.nn_info.get("models", [])] if self.nn.state == "ready" else m

    # ------------------------------------------------------------ monitor
    def _monitor_loop(self, g: int) -> None:
        whole_t = 0.0
        while self._live(g):
            time.sleep(0.15)
            if not self.cfg.monitor_ocr or self.engine.state != "ready" or self.ocr.state != "ready" or self.last is None:
                continue
            t0 = time.time()
            whole = t0 - whole_t > self.cfg.ocr_whole_s
            if not whole and not self.last["screens"]:
                continue
            try:
                job = self.engine.call("monitor_job", whole, timeout=30)
                if job is None:
                    continue
                whole_t = t0 if job["screen"] == 0 else whole_t
                r = self.ocr.call("monitor", job["jpeg"], timeout=30)
            except WorkerError as e:
                self.log("worker_error", name="visit-ocr", error=str(e).splitlines()[0][:160])
                time.sleep(2)
                continue
            if not self._live(g):
                return
            self.ocr_ms = round((time.time() - t0) * 1000)
            if r["monitor"]:
                self.screens.setdefault(job["screen"], Readings()).add(job["t"], r["values"])
                b, size = job["box"], self.last["size"]
                self.monitor_box[job["screen"]] = {"box": [round(b[0] / size[0], 4), round(b[1] / size[1], 4), round(b[2] / size[0], 4), round(b[3] / size[1], 4)]}
                if job["screen"] == 0:
                    whole_t = 0.0  # kadrajda monitor var ama ekran olarak bulunamadi: dogrulama okumasini bekletme
            # Islemcinin en az ucte biri kare hattina kalsin
            time.sleep(max(0.0, self.cfg.ocr_every_s - (time.time() - t0), 0.5 * (time.time() - t0)))

    # ------------------------------------------------------------ sinir agi
    def _neural_loop(self, g: int) -> None:
        while self._live(g):
            t0 = time.time()
            if self.engine.state != "ready":
                time.sleep(0.3)
                continue
            try:
                if self.nn.state != "ready" or not self.nn_info:
                    self.nn_info = self.nn.call("health", timeout=60)  # ilk cagrida modeller yuklenir (bir kez)
                    self.log("visit_nn", **{k: self.nn_info.get(k) for k in ("device", "models", "errors")}, load_s=self.nn.started)
                job = self.engine.call("neural_job", timeout=30) if self._live(g) else None
                if job:
                    r = self.nn.call("run", job["patient"], face=job.get("face"), body=job.get("body"), timeout=60)
                    self.nn_info["ms"] = r["ms"]
                    if r["res"] and self._live(g):
                        self.engine.call("neural_result", r["patient"], r["res"], timeout=30)
            except WorkerError as e:
                self.nn_info = {}
                self.log("worker_error", name="visit-nn", error=str(e).splitlines()[0][:160])
                time.sleep(20)  # model yoksa / bellek yetmiyorsa sinyal isleme tek basina surer
            time.sleep(max(0.3, self.cfg.neural_every_s - (time.time() - t0)))

    # ------------------------------------------------------------ durum
    def health(self) -> dict:
        e = self.engine.health()
        return {**e, "active": self.on, "fps": self._fps(), "received": self.received, "dropped": self.dropped, "age_ms": self.age_ms, "ocr_ms": self.ocr_ms,
                "neural": {**self.nn.health(), **self.nn_info}, "clock": self.clock.source}
