"""Sinir agi isleri ("visit-nn" sureci): RhythmFormer (nabiz), BigSmall (solunum), RAFT-Small + CliffPhys (solunum).

Yalnizca DOGRULAYICIDIR: tek basina sayi uretmez, sinyal isleme sonucuyla uyusursa olcum gecerli sayilir.
Agirliklar resmi depolardan, commit'e sabitli iner (modelstore.py). Agirligi olmayan model YUKLENMEZ: rastgele
agirlikla calistirma yolu yoktur (load_state_dict strict). Modeller bir kez yuklenir ve surecte kalir.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import sys
import time
import types

import cv2
import numpy as np

from ..config import MODELS
from . import signal as sig

RF, BS, CP, RAFT = (MODELS / n for n in ("visit-rhythmformer", "visit-bigsmall", "visit-cliffphys", "visit-raft"))


def _load(name: str, path) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    with contextlib.redirect_stdout(io.StringIO()):
        spec.loader.exec_module(mod)
    return mod


def _shim() -> None:
    """RhythmFormer yalnizca timm'in iki kucuk islevini kullanir; paketin tamami kurulmaz."""
    import torch

    if "timm" in sys.modules:
        return

    class DropPath(torch.nn.Identity):  # cikarimda etkisiz
        def __init__(self, p: float = 0.0) -> None:
            super().__init__()

    layers = types.ModuleType("timm.models.layers")
    layers.trunc_normal_, layers.DropPath = torch.nn.init.trunc_normal_, DropPath
    for n in ("timm", "timm.models", "neural_methods", "neural_methods.model", "neural_methods.model.base"):
        sys.modules[n] = types.ModuleType(n)
        sys.modules[n].__path__ = []
    sys.modules["timm.models.layers"] = layers
    _load("neural_methods.model.base.rrsda", RF / "rrsda.py")
    _load("neural_methods.model.base.video_bra", RF / "video_bra.py")


def _state(path):
    import torch

    s = torch.load(path, map_location="cpu", weights_only=True)
    s = s.get("state_dict", s) if isinstance(s, dict) else s
    return {k.removeprefix("module."): v for k, v in s.items()}


def uniform(t: np.ndarray, x: np.ndarray, fs: float) -> np.ndarray:
    """Kareleri gercek zaman damgalarindan esit aralikli dizine ara degerle (float32, N H W 3)."""
    tt = np.arange(t[0], t[-1], 1 / fs)
    j = np.clip(np.searchsorted(t, tt, side="right") - 1, 0, len(t) - 2)
    a = ((tt - t[j]) / np.maximum(t[j + 1] - t[j], 1e-6)).astype(np.float32)[:, None, None, None]
    return x[j] * (1 - a) + x[j + 1] * a


class NeuralService:
    def __init__(self, cfg: dict | None = None) -> None:
        import torch

        self.cfg = {"rhythmformer": True, "bigsmall": True, "cliffphys": True, "neural_device": "auto", "neural_min_vram_mb": 700,
                    "rhythmformer_weights": "PURE_cross_RhythmFormer.pth", **(cfg or {})}
        self.torch = torch
        torch.set_num_threads(4)
        torch.set_grad_enabled(False)
        self.device = self._device()
        self.dtype = torch.float16 if self.device == "cuda" else torch.float32
        self.models, self.errors, self.ms = {}, {}, {}
        for name in ("rhythmformer", "bigsmall", "cliffphys"):
            if self.cfg[name]:
                try:
                    getattr(self, f"_load_{name}")()
                except Exception as e:  # tek model yuklenemezse digerleri calissin
                    self.errors[name] = repr(e)[:200]
        if not self.models:
            raise RuntimeError(f"hicbir sinir agi yuklenemedi: {self.errors}")
        self.warm()

    def _device(self) -> str:
        want = self.cfg["neural_device"]
        if want != "auto":
            return want
        if not self.torch.cuda.is_available():
            return "cpu"
        free = self.torch.cuda.mem_get_info()[0] / 2**20
        return "cuda" if free >= self.cfg["neural_min_vram_mb"] else "cpu"

    def _put(self, name: str, m, half: bool = True) -> None:
        self.models[name] = m.eval().to(self.device, self.dtype if half else self.torch.float32)

    def _load_rhythmformer(self) -> None:
        _shim()
        m = _load("rhythmformer", RF / "RhythmFormer.py").RhythmFormer()
        m.load_state_dict(_state(RF / self.cfg["rhythmformer_weights"]), strict=True)
        self._put("rhythmformer", m)

    def _load_bigsmall(self) -> None:
        mod = _load("bigsmall_models", BS / "BigSmall_models.py")
        with contextlib.redirect_stdout(io.StringIO()):
            m = mod.BigSmallSlowFastWTSM(out_size=1, n_segment=3)
        m.load_state_dict(_state(BS / "BP4D_BigSmall_Multitask_Clip3_Split1_Epoch4.pth"), strict=True)
        self._put("bigsmall", m)

    def _load_cliffphys(self) -> None:
        from torchvision.models.optical_flow import raft_small

        m = _load("cliffphys", CP / "clifford.py").CliffPhys30({"img_size": 36, "num_frames": 399}, device=self.device)
        m.load_state_dict(_state(CP / "CliffPhys30.pth"), strict=True)
        r = raft_small()
        r.load_state_dict(_state(RAFT / "raft_small_C_T_V2-01064c6d.pth"), strict=True)
        self._put("cliffphys", m, half=False)
        self._put("raft", r, half=False)

    def health(self) -> dict:
        mem = round(self.torch.cuda.max_memory_allocated() / 2**20) if self.device == "cuda" else None
        return {"device": self.device, "models": sorted(self.models), "errors": self.errors, "ms": self.ms, "vram_peak_mb": mem}

    def warm(self) -> None:
        """Ilk cagrinin derleme bedeli burada odenir."""
        t = np.arange(0, 21, 1 / 15)
        z = np.random.default_rng(0).integers(90, 110, (len(t), 128, 128, 3), np.uint8)
        self.run(0, face=(t[:90], z[:90]), body=(t, z))
        self.ms = {}

    # ------------------------------------------------------------ calistirma
    def run(self, patient: int, face=None, body=None) -> dict:
        """Doner: {"patient", "res": {ad: (dakikadaki deger, kalite)}, "ms"}"""
        out: dict = {}
        for name, data in (("rhythmformer", face), ("bigsmall", face), ("cliffphys", body)):
            if data is None or name not in self.models:
                continue
            t0 = time.perf_counter()
            try:
                r = getattr(self, "_run_" + name)(*data)
            except self.torch.cuda.OutOfMemoryError:
                self.torch.cuda.empty_cache()
                self.errors[name] = "VRAM yetmedi; bu tur atlandi"
                continue
            self.ms[name] = round((time.perf_counter() - t0) * 1000)
            if r is not None:
                out[name] = r
        return {"patient": patient, "res": out, "ms": dict(self.ms)}

    def _run_rhythmformer(self, t: np.ndarray, x: np.ndarray):
        torch = self.torch
        v = uniform(t, x.astype(np.float32), 30.0)
        if len(v) < 160:
            return None
        starts = sorted({len(v) - 160, *([max(0, len(v) - 320)] if len(v) >= 240 else [])})
        f = acc = None
        for s in starts:
            c = v[s:s + 160]
            c = (c - c.mean()) / (c.std() + 1e-6)
            y = self.models["rhythmformer"](torch.from_numpy(c.transpose(0, 3, 1, 2)[None]).to(self.device, self.dtype))[0].float().cpu().numpy()
            f, p = sig.spectrum(sig.bandpass(y.astype(float), 30.0, *sig.HR_BAND), 30.0, sig.HR_BAND[0] * 60, sig.HR_BAND[1] * 60)
            acc = p if acc is None else acc + p
        bpm, q = sig.peaks_of(f, acc / acc.sum(), 1)[0]
        return bpm, round(q, 3)

    def _run_bigsmall(self, t: np.ndarray, x: np.ndarray):
        """25 kare/sn, uclu dizi. Buyuk dal: standartlastirilmis 144x144; kucuk dal: normalize kare farki 9x9."""
        torch = self.torch
        if t[-1] - t[0] < 10:
            return None
        v = uniform(t, x.astype(np.float32) / 255, 25.0)
        n = (len(v) - 1) // 3 * 3
        big = np.stack([cv2.resize(a, (144, 144), interpolation=cv2.INTER_LINEAR) for a in v[: n + 1: 3][: n // 3]])
        big = (big - v.mean()) / (v.std() + 1e-6)
        d = (v[1:n + 1] - v[:n]) / (v[1:n + 1] + v[:n] + 1e-7)
        d /= d.std() + 1e-9
        small = np.stack([cv2.resize(a, (9, 9), interpolation=cv2.INTER_AREA) for a in d])
        m, out = self.models["bigsmall"], []
        for i in range(0, n, 96):
            s = torch.from_numpy(small[i:i + 96].transpose(0, 3, 1, 2)).to(self.device, self.dtype)
            b = torch.from_numpy(big[i // 3:(i + 96) // 3].transpose(0, 3, 1, 2)).to(self.device, self.dtype).repeat_interleave(3, 0)
            out.append(m((b, s))[2].float().cpu().numpy().ravel())
        y = np.cumsum(np.concatenate(out) - np.mean(np.concatenate(out)))  # model turevi kestirir
        rate, q, _ = sig.resp_peak(y, 25.0)
        return rate, round(q, 3)

    def flow(self, x: np.ndarray) -> np.ndarray:
        """Ardisik karelerin RAFT-Small akisi -> (N-1, 36, 36, 2), 256 piksellik kareye gore piksel."""
        torch = self.torch
        out = []
        for i in range(0, len(x) - 1, 16):
            c = torch.from_numpy(x[i:i + 17].transpose(0, 3, 1, 2)).to(self.device).float() / 127.5 - 1
            f = self.models["raft"](c[:-1], c[1:], num_flow_updates=6)[-1] * (256 / x.shape[1])
            out.append(torch.nn.functional.interpolate(f, (36, 36), mode="bilinear", align_corners=False).cpu().numpy())
        return np.concatenate(out).transpose(0, 2, 3, 1)

    def cliff(self, xy: np.ndarray) -> np.ndarray:
        """xy: (N, 36, 36, 2) akis, 20 kare/sn -> solunum dalgasi"""
        # Sabit olcek yerine pencere ici standartlastirma: kameraya uzaklik degisken (iki BP4D orneginde de biraz daha iyi)
        z = ((xy - xy.mean((0, 1, 2))) / (xy.std((0, 1, 2)) + 1e-6)).astype(np.float32).transpose(0, 3, 1, 2)[None]
        with self.torch.device(self.device):  # model kodu sabitleri varsayilan aygitta olusturuyor
            return self.models["cliffphys"](self.torch.from_numpy(z).to(self.device)).float().cpu().numpy().ravel()

    def _run_cliffphys(self, t: np.ndarray, x: np.ndarray):
        if t[-1] - t[0] < 14:
            return None
        f = self.flow(x) / np.diff(t).astype(np.float32)[:, None, None, None]  # piksel/sn: kare araligi degisken
        tm = (t[1:] + t[:-1]) / 2
        g = uniform(tm, f, 20.0) / 20.0  # 20 kare/sn'de kare basina akis
        y = self.cliff(g[-399:])
        rate, q, _ = sig.resp_peak(y.astype(float), 20.0)
        return rate, round(q, 3)
