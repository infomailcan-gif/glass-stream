"""Fizyolojik sinyal isleme: zaman damgali ornekler -> nabiz / solunum tahmini + kalite.

Ilkeler:
  * Kareler ESIT ARALIKLI DEGILDIR; gercek zaman damgasi kullanilir.
  * Kopuk goruntuler birlestirilmez: her kesintisiz parca kendi basina incelenir, yalnizca GUC SPEKTRUMLARI toplanir.
  * Yeterli sure, yeterli dongu ve birbirinden bagimsiz yontemlerin uyumu yoksa sayi URETILMEZ (None + neden).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from functools import lru_cache

import numpy as np
from scipy.signal import butter, sosfiltfilt

HR_BAND = (0.7, 3.5)  # Hz: 42-210 /dk
RESP_BAND = (0.1, 0.7)  # Hz: 6-42 /dk
FS = 30.0


# ---------------------------------------------------------------- temel islemler
def bandpass(x: np.ndarray, fs: float, lo: float, hi: float) -> np.ndarray:
    sos = butter(2, [lo, min(hi, 0.45 * fs)], btype="band", fs=fs, output="sos")
    return sosfiltfilt(sos, x - np.mean(x), padlen=min(len(x) - 1, int(3 * fs)))


def segments(t: np.ndarray, max_gap: float = 0.45, min_s: float = 2.0) -> list[slice]:
    """Ara vermeden izlenen parcalar. max_gap'tan uzun bosluk DOLDURULMAZ, parca orada biter."""
    if len(t) < 2:
        return []
    cut = np.flatnonzero(np.diff(t) > max_gap) + 1
    return [slice(int(a), int(b)) for a, b in zip([0, *cut], [*cut, len(t)]) if b - a >= 8 and t[b - 1] - t[a] >= min_s]


def resample(t: np.ndarray, x: np.ndarray, fs: float = FS) -> np.ndarray:
    tt = np.arange(t[0], t[-1], 1 / fs)
    x = x.reshape(len(t), -1)
    return np.stack([np.interp(tt, t, x[:, i]) for i in range(x.shape[1])], 1)


@lru_cache(maxsize=12)
def _basis(n: int, fs: float, lo_bpm: float, hi_bpm: float, step: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    f = np.arange(lo_bpm, hi_bpm + step / 2, step)
    return f, np.exp(-2j * np.pi * np.outer(f / 60, np.arange(n) / fs)), np.hanning(n + 2)[1:-1]


def spectrum(x: np.ndarray, fs: float, lo_bpm: float, hi_bpm: float, step: float = 0.5) -> tuple[np.ndarray, np.ndarray]:
    """Hann pencereli guc spektrumu; dogrudan istenen /dk izgarasinda, bant ici toplami 1."""
    f, b, w = _basis(len(x), fs, lo_bpm, hi_bpm, step)
    p = np.abs(b @ ((x - x.mean()) * w)) ** 2
    return f, p / (p.sum() + 1e-12)


def peaks_of(f: np.ndarray, p: np.ndarray, n: int) -> list[tuple[float, float]]:
    """En guclu n yerel tepe: (frekans, tepe cevresinin (+-6/dk) bant icindeki guc payi)."""
    i = np.flatnonzero((p[1:-1] >= p[:-2]) & (p[1:-1] > p[2:])) + 1
    if not len(i):
        i = np.array([int(np.argmax(p))])
    i = i[np.argsort(-p[i])][:n]
    return [(float(f[k]), float(p[np.abs(f - f[k]) <= 6].sum())) for k in i]


# ---------------------------------------------------------------- rPPG yontemleri (girdi: N x 3 RGB ortalamasi)
def pos(rgb: np.ndarray, fs: float) -> np.ndarray:
    """POS (Wang ve ark., IEEE TBME 2017): 1,6 sn'lik kayan pencerede ten duzlemine dik izdusum."""
    n, w = len(rgb), int(round(1.6 * fs))
    h = np.zeros(n)
    if n <= w:
        return h
    c = np.lib.stride_tricks.sliding_window_view(rgb, w, axis=0)[: n - w]  # (pencere, 3, w)
    c = c / (c.mean(2, keepdims=True) + 1e-9)
    s1, s2 = c[:, 1] - c[:, 2], c[:, 1] + c[:, 2] - 2 * c[:, 0]
    y = s1 + s1.std(1, keepdims=True) / (s2.std(1, keepdims=True) + 1e-9) * s2
    y -= y.mean(1, keepdims=True)
    for j in range(w):  # ortusmeli toplama
        h[j:j + n - w] += y[:, j]
    return h


def chrom(rgb: np.ndarray, fs: float) -> np.ndarray:
    """CHROM (de Haan & Jeanne, IEEE TBME 2013), 1,6 sn'lik yarim ortusmeli pencereler."""
    n, w = len(rgb), 2 * int(round(0.8 * fs))
    h = np.zeros(n)
    if n < w + 6:
        return h
    c = rgb / (rgb.mean(0) + 1e-9)
    xs, ys = bandpass(3 * c[:, 0] - 2 * c[:, 1], fs, *HR_BAND), bandpass(1.5 * c[:, 0] + c[:, 1] - 1.5 * c[:, 2], fs, *HR_BAND)
    win = np.hanning(w)
    for i in range(0, n - w + 1, w // 2):
        a, b = xs[i:i + w], ys[i:i + w]
        s = a - a.std() / (b.std() + 1e-9) * b
        h[i:i + w] += (s - s.mean()) * win
    return h


# ---------------------------------------------------------------- nabiz
@dataclass
class HrRules:
    """Esikler BASLANGIC degeridir, veriyle AYARLANMADI. Ayar ve sinama: training/eval_visit.py (docs/VIZIT.md)."""

    fast_s: float = 3.0  # on tahmin icin en az kesintisiz sure
    valid_s: float = 8.0  # gecerli olcum icin en az toplam sure
    window_s: float = 20.0  # adaptif pencerenin ust siniri (uzun pencere: daha net tepe, daha az ziplama)
    fast_snr: float = 0.34
    valid_snr: float = 0.36
    agree_bpm: float = 6.0  # POS, CHROM ve yuz bolgeleri arasi en cok fark
    halves_bpm: float = 9.0  # pencerenin iki yarisi arasi
    cadence_bpm: float = 7.0
    motion_max: float = 0.02  # kare basina goruntu genisliginin orani
    nn_bpm: float = 7.0
    nn_min_q: float = 0.3


@dataclass
class Estimate:
    value: float | None = None
    level: str = "none"  # none | low (en yakin tahmin, dusuk guven) | preliminary | valid
    reason: str | None = None  # deger yoksa ya da on tahminde kaldiysa neden
    quality: float = 0.0  # 0-1 sinyal kalitesi (tepe cevresindeki guc payi)
    confidence: float = 0.0  # 0-1 guvenilirlik (kalite + yontem uyumu + sure)
    seconds: float = 0.0
    methods: dict = field(default_factory=dict)
    wave: list = field(default_factory=list)  # GERCEK suzulmus sinyalin son bolumu; yoksa bos

    def dict(self) -> dict:
        return asdict(self)


def near_cadence(bpm: float, cadence: list[tuple[float, float]], tol: float) -> bool:
    return any(abs(bpm - c * k) <= tol for c, _ in cadence for k in (0.5, 1.0, 2.0))


def _wave(x: np.ndarray, fs: float, sec: float, n: int = 120) -> list[float]:
    x = x[-int(sec * fs):]
    x = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x)
    return [round(float(v), 3) for v in x / (np.percentile(np.abs(x), 97) + 1e-9)]


def heart_rate(t: np.ndarray, rgb: np.ndarray, cadence: list[tuple[float, float]] = (), motion: float = 0.0, nn: dict | None = None,
               rules: HrRules = HrRules()) -> Estimate:
    """t: (N,) sn; rgb: (N, bolge, 3) ten ortalamalari. nn: {"rhythmformer": (bpm, kalite)} dogrulayici."""
    e = Estimate()
    if len(t) < 10:
        e.reason = "kisa"
        return e
    keep = t >= t[-1] - rules.window_s
    t, rgb = t[keep], rgb[keep]
    segs = segments(t, min_s=2.2)
    if not segs:
        e.reason = "kesintili" if t[-1] - t[0] > rules.fast_s else "kisa"
        return e
    e.seconds = round(sum(float(t[s][-1] - t[s][0]) for s in segs), 1)
    if e.seconds < rules.fast_s:
        e.reason = "kisa"
        return e
    f = None
    acc: dict[str, np.ndarray] = {}
    halves: list[np.ndarray] = []
    last = None
    for s in segs:
        tt, x = t[s], rgb[s]
        dur = float(tt[-1] - tt[0])
        r = resample(tt, x).reshape(-1, x.shape[1], 3)
        mean = r[:, :3].mean(1)  # alin + yanaklar; 4. bolge (yuzun tamami) iki yontemle ayri oy verir
        whole = [("chrom3", chrom(r[:, 3], FS))] if r.shape[1] > 3 else []
        for name, y in (("pos", pos(mean, FS)), ("chrom", chrom(mean, FS)), *((f"pos{i}", pos(r[:, i], FS)) for i in range(r.shape[1])), *whole):
            if not np.any(y):
                continue
            y = bandpass(y, FS, *HR_BAND)
            f, p = spectrum(y, FS, HR_BAND[0] * 60, HR_BAND[1] * 60)
            acc[name] = acc.get(name, 0) + dur * p
            if name == "pos":
                last = y
                for h in np.array_split(y, 2) if dur >= 5 else ():
                    halves.append(spectrum(h, FS, HR_BAND[0] * 60, HR_BAND[1] * 60)[1])
    if f is None or last is None:
        e.reason = "kisa"
        return e
    acc = {k: v / v.sum() for k, v in acc.items()}
    # Ana spektrum: yontem ve bolgelerin carpimsal ortalamasi. Tek bolgede / yontemde gorulen parazit tepesi soner.
    fused = np.exp(np.mean([np.log(v + 1e-5) for v in acc.values()], 0))
    fused /= fused.sum()
    # En yakin tahmin (HrBelief) icin: adim ritmi ve katlari BASTIRILIR ama silinmez. Silinince, adimla cakisan gercek
    # nabiz da kayboluyor ve tahmin alakasiz bir tepeye (ornegin 160) sicriyordu.
    e.spec = fused.copy()
    for c, _ in cadence:
        for k, w in ((0.5, 0.5), (1.0, 0.15), (2.0, 0.5)):
            e.spec[np.abs(f - c * k) <= rules.cadence_bpm] *= w
    if motion > rules.motion_max:
        e.reason = "hareket"
        return e
    top = peaks_of(f, fused, 3)
    bpm, share = top[0]
    e.methods = {k: round(peaks_of(f, v, 1)[0][0], 1) for k, v in acc.items()}
    e.quality = round(share, 3)
    if near_cadence(bpm, list(cadence), rules.cadence_bpm):
        e.reason = "adim"  # hekimin adimi / bas hareketi ile ayni frekans: nabiz oldugu kanitlanamaz
        return e
    votes = [v for k, v in e.methods.items()]
    agree = float(np.mean([abs(v - bpm) <= rules.agree_bpm for v in votes]))
    main = all(abs(e.methods.get(k, 0) - bpm) <= rules.agree_bpm for k in ("pos", "chrom"))
    hv = [peaks_of(f, h, 1)[0][0] for h in halves]
    steady = float(np.mean([abs(v - bpm) <= rules.halves_bpm for v in hv])) if hv else 0.0
    rf = (nn or {}).get("rhythmformer")
    if rf:
        e.methods["rhythmformer"] = round(rf[0], 1)
    # Kucuk / sikistirilmis yuzde ag gurultuye tepe uydurur: kendi tepesi zayifsa ne destekler ne veto eder
    rf_ok = None if not rf or rf[1] < rules.nn_min_q else abs(rf[0] - bpm) <= rules.nn_bpm
    e.confidence = round(float(np.clip(0.45 * min(1, share / 0.6) + 0.25 * agree + 0.15 * steady + 0.15 * min(1, e.seconds / 12), 0, 1)
                               * (1.0 if rf_ok is None else 1.08 if rf_ok else 0.6)), 3)
    e.confidence = min(1.0, e.confidence)
    if share < rules.fast_snr or not main:
        e.reason = "zayif_sinyal"
        return e
    e.value, e.level = round(bpm, 1), "preliminary"
    e.wave = _wave(last, FS, min(6.0, e.seconds))
    if e.seconds < rules.valid_s:
        e.reason = "sure"
    elif share < rules.valid_snr or agree < 0.6 or steady < 0.5:
        e.reason = "uyumsuz"
    elif rf_ok is False:
        e.reason = "model_uyumsuz"
    else:
        e.level, e.reason = "valid", None
    return e


class HrBelief:
    """Sinyal gecerli olcume yetmediginde EN YAKIN nabiz: olculen spektrumlarin zaman icinde biriktirilmis hali.

    "Normal nabiz" varsayimi YOKTUR: sayi yalnizca goruntudeki sinyalden gelir, tasikardi 80'e cekilmez. Sonuc her
    zaman "low" duzeyindedir; gecerli olcum yerine gecmez ve oyle gosterilmez.
    """

    MIN_S = 4.0
    TAU_S = 30.0  # gecmisin unutulma suresi
    SWITCH_S = 3.0  # farkli bir tepe bu kadar surmeden sayi degismez

    def __init__(self) -> None:
        self.f = np.arange(HR_BAND[0] * 60, HR_BAND[1] * 60 + 0.25, 0.5)
        self.log, self.t = np.zeros(len(self.f)), None
        self.shown: tuple[float, float] | None = None  # (deger, zaman) ekrandaki en yakin tahmin
        self.good: tuple[float, float] | None = None  # (deger, zaman) son gecerli olcum
        self.away: float | None = None  # tepe baska yere gectiginden beri

    def update(self, t: float, e: Estimate, rf: tuple[float, float] | None = None) -> None:
        spec = getattr(e, "spec", None)
        if spec is None:
            return
        dt = 0.7 if self.t is None else min(10.0, max(0.05, t - self.t))
        self.t = t
        k = np.exp(-0.5 * (np.arange(-16, 17) / (4.0 * np.sqrt(dt))) ** 2)  # nabiz saniyede ~2/dk degisebilir
        old = self.log * np.exp(-dt / self.TAU_S)
        p = np.exp(old - old.max())
        p = np.convolve(np.pad(p, 16, mode="edge"), k / k.sum(), mode="valid")
        w = 0.3 if e.reason == "hareket" else 1.0
        self.log = np.log(p + 1e-9) + w * np.log(spec / spec.max() + 0.02)
        if rf and rf[1] >= HrRules.nn_min_q:
            self.log += np.log(0.3 + np.exp(-0.5 * ((self.f - rf[0]) / 5) ** 2))
        if e.level == "valid":  # gecerli olcum capadir: sinyal kisa sure zayiflarsa tahmin onun yakininda kalir
            self.log += np.log(0.1 + np.exp(-0.5 * ((self.f - e.value) / 5) ** 2))

    def fill(self, e: Estimate) -> Estimate:
        """Deger yoksa en yakin tahmini yazar; neden (reason) korunur. Ekrandaki sayi yumusak degisir."""
        if e.level == "valid" and self.t is not None:
            if self.good and self.t - self.good[1] <= 6 and abs(e.value - self.good[0]) <= 6:
                e.value = round(0.5 * e.value + 0.5 * self.good[0], 1)
            self.good = self.shown = (e.value, self.t)
            self.away = None
        if e.value is None and self.t is not None and getattr(e, "spec", None) is not None and e.seconds >= self.MIN_S:
            p = np.exp(self.log - self.log.max())
            v = float(self.f[int(np.argmax(p))])
            if self.shown and self.t - self.shown[1] <= 12:
                old = self.shown[0]
                if abs(v - old) <= 8:
                    v, self.away = old + 0.35 * (v - old), None
                else:
                    self.away = self.t if self.away is None else self.away
                    if self.t - self.away < self.SWITCH_S:
                        v = old
                    else:
                        self.away = None
            self.shown = (v, self.t)
            e.value, e.level = round(v, 1), "low"
            e.confidence = round(min(0.3, 0.3 * float(p[np.abs(self.f - v) <= 6].sum() / p.sum())), 3)
        return e


# ---------------------------------------------------------------- solunum
@dataclass
class RespRules:
    min_s: float = 14.0
    window_s: float = 30.0
    min_cycles: float = 3.0
    snr: float = 0.5  # +-2,5/dk icindeki guc payi
    agree_rpm: float = 3.0
    motion_max: float = 0.008


def resp_peak(x: np.ndarray, fs: float) -> tuple[float, float, np.ndarray]:
    y = bandpass(x, fs, *RESP_BAND)
    f, p = spectrum(y, fs, RESP_BAND[0] * 60, RESP_BAND[1] * 60, 0.25)
    k = int(np.argmax(p))
    return float(f[k]), float(p[np.abs(f - f[k]) <= 2.5].sum()), y


def respiration(t: np.ndarray, chest: np.ndarray, cadence: list[tuple[float, float]] = (), motion: float = 0.0, nn: dict | None = None,
                rules: RespRules = RespRules()) -> Estimate:
    """chest: (N, 2) gogus ve karnin, kamera ve bas hareketinden arindirilmis dusey yer degistirmesi.

    Gecerli sayilmasi icin gogus hareketi ile en az bir bagimsiz kaynagin (sinir agi ya da ikinci bolge) uyusmasi gerekir.
    """
    e = Estimate()
    if len(t) < 30:
        e.reason = "kisa"
        return e
    keep = t >= t[-1] - rules.window_s
    t, chest = t[keep], chest[keep]
    segs = segments(t, max_gap=0.8, min_s=8)
    if not segs:
        e.reason = "kisa"
        return e
    s = max(segs, key=lambda s: t[s][-1] - t[s][0])  # solunumda parcalar toplanmaz: dongu sayisi az, faz onemli
    t, chest = t[s], chest[s]
    e.seconds = round(float(t[-1] - t[0]), 1)
    if e.seconds < rules.min_s:
        e.reason = "kisa"
        return e
    if motion > rules.motion_max:
        e.reason = "hareket"
        return e
    r = resample(t, chest, 10.0)
    if r.std(0).max() < 1e-6:
        e.reason = "zayif_sinyal"
        return e
    res = [resp_peak(r[:, i], 10.0) for i in range(r.shape[1]) if r[:, i].std() > 1e-6]
    rate, share, wave = max(res, key=lambda x: x[1])
    e.methods = {f"govde{i}": round(x[0], 1) for i, x in enumerate(res)}
    others = [x[0] for x in res if x[2] is not wave]
    for k, v in (nn or {}).items():
        e.methods[k] = round(v[0], 1)
        others.append(v[0])
    e.quality, e.best = round(share, 3), rate
    if near_cadence(rate, [c for c in cadence if c[0] <= 45], 2.0):
        e.reason = "adim"
        return e
    ok = [abs(o - rate) <= rules.agree_rpm for o in others]
    e.confidence = round(float(np.clip(0.55 * min(1, share / 0.8) + 0.3 * (np.mean(ok) if ok else 0) + 0.15 * min(1, e.seconds / 25), 0, 1)), 3)
    if share < rules.snr:
        e.reason = "zayif_sinyal"
        return e
    if rate / 60 * e.seconds < rules.min_cycles:
        e.reason = "az_dongu"
        return e
    e.value, e.level, e.wave = round(rate, 1), "preliminary", _wave(wave, 10.0, min(20.0, e.seconds))
    if any(ok):
        e.level = "valid"
    else:
        e.reason = "uyumsuz"
    return e
