"""ECG Digitization Service: EKG fotografi -> gercek zaman eksenli sinyal (Open-ECG-Digitizer).

Ust kaynak, satirlari kagit hizindan bagimsiz 5000 ornege esnetir; bu haliyle kalp hizi ve
araliklar YANLIS cikar. Burada ham piksel satirlari izgaradan bulunan mm/piksel ile gercek
zamana (500 Hz) ve mV'a cevrilir. Eksik bolgeler NaN kalir, doldurulmaz.
"""

from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

from ..config import MODELS

LEADS = ["I", "II", "III", "aVR", "aVL", "aVF", "V1", "V2", "V3", "V4", "V5", "V6"]
FS = 500
BASE = MODELS / "ecg-digitizer"


@dataclass
class Segment:
    lead: str
    row: int
    start: float  # sn (baskinin basindan)
    end: float
    rhythm: bool = False


@dataclass
class Digital:
    rows: np.ndarray  # (satir, ornek) mV @500 Hz; ayni sutun = ayni an. 25 mm/sn ve 10 mm/mV varsayimiyla
    segments: list[Segment]
    layout: str
    layout_cost: float
    px_per_mm: tuple[float, float]
    aligned: np.ndarray  # duzlestirilmis goruntu (BGR)
    coverage: float  # satirlarda okunabilen orneklerin orani
    ms: int
    device: str
    resample: int
    issues: list[str] = field(default_factory=list)

    @property
    def seconds(self) -> float:
        return self.rows.shape[1] / FS if self.rows.size else 0.0

    def lead_signal(self, seg: Segment) -> np.ndarray:
        return self.rows[seg.row, int(seg.start * FS):int(seg.end * FS)]


def verify_grid(profile: np.ndarray, mm_per_px: float) -> tuple[float, bool]:
    """Izgara periyodunu oz-iliski ile bagimsiz denetle. Doner: (duzeltilmis mm/piksel, dogrulandi_mi)

    Ust kaynak bazen iki kareyi bir kare saniyor (alt harmonik): zaman ekseni yariya iner, kalp hizi
    IKI KAT cikar. Gercek 5 mm periyodunun yarisinda cizgi yoktur; varsa bulunan periyot iki kattir.
    """
    if not mm_per_px or not np.isfinite(mm_per_px):
        return mm_per_px, False
    p = profile.astype(np.float64)
    T = 5.0 / mm_per_px
    if T < 6 or len(p) < 6 * T:
        return mm_per_px, False
    k = int(2.2 * T) | 1
    p = p - np.convolve(np.pad(p, k // 2, mode="edge"), np.ones(k) / k, "valid")[: len(p)]
    p -= p.mean()

    def ac(lag: float) -> float:
        best = -1.0
        for d in range(max(1, int(lag * 0.94)), int(lag * 1.06) + 2):
            x, y = p[:-d], p[d:]
            best = max(best, float((x * y).sum() / (np.sqrt((x**2).sum() * (y**2).sum()) + 1e-9)))
        return best

    full, half = ac(T), ac(T / 2)
    if half > 0.35 and half > 0.6 * full:
        return 2 * mm_per_px, ac(T / 4) < 0.6 * half  # gercek kare T/2
    if full < 0.2 and ac(2 * T) > max(0.35, 2 * full):
        return mm_per_px / 2, True
    return mm_per_px, full > 0.3


def grid_period_near(profile: np.ndarray, expect: float, tol: tuple[float, float] = (0.75, 1.3)) -> tuple[float, float]:
    """Izgara profilinde `expect` piksel cevresindeki periyodu oz-iliskiyle ara. Doner: (periyot, guc); yoksa (0, 0).

    Tepe pencerenin kenarindaysa (gercek tepe disarida) ya da yarisinda / ucte birinde de guclu bir tepe varsa
    (bulunan sey bir ust katman) reddedilir.
    """
    p, n = profile.astype(np.float64), len(profile)
    if not np.isfinite(expect) or expect < 8 or n < 6 * expect:
        return 0.0, 0.0
    k = int(2.2 * expect) | 1
    p = p - np.convolve(np.pad(p, k // 2, mode="edge"), np.ones(k) / k, "valid")[:n]
    p -= p.mean()

    def ac(d: int) -> float:
        x, y = p[:-d], p[d:]
        return float((x * y).sum() / (np.sqrt((x**2).sum() * (y**2).sum()) + 1e-9))

    lo, hi = max(4, int(expect * tol[0])), int(expect * tol[1]) + 1
    v = np.array([ac(d) for d in range(lo, hi + 1)])
    i = int(np.argmax(v))
    if v[i] < 0.3 or i in (0, len(v) - 1):
        return 0.0, 0.0
    T = lo + i
    for div in (2, 3):
        d = int(round(T / div))
        if d >= 4 and max(ac(x) for x in range(d - 1, d + 2)) > 0.6 * v[i]:
            return 0.0, 0.0
    a, b, c = v[i - 1], v[i], v[i + 1]  # tepeyi parabolle incelt (alt piksel)
    den = a - 2 * b + c
    return T + (0.5 * (a - c) / den if den < 0 else 0.0), float(b)


PAGE_MM = 250.0  # 12 derivasyon ciktisinda izin kagittaki genisligi


def page_scale(gx: np.ndarray, gy: np.ndarray, trace_px: int, page_mm: float = PAGE_MM) -> tuple[float, float] | None:
    """Kendini duzeltme: ust kaynagin kare olcegi tutmadiginda olcegi sayfanin kendisinden yeniden bul.

    12 derivasyon ciktisinda iz kagitta ~250 mm genistir (25 mm/sn'de 10 sn, 50 mm/sn'de 5 sn). Buradan
    5 mm'lik karenin kac piksel olmasi gerektigi kestirilir ve izgara haritasinda O CEVREDE gercek bir periyot
    aranir. Olcegi veren olculen izgara periyodudur; sayfa genisligi yalnizca hangi katmanin arandigini secer.
    Izgara o cevrede periyodik degilse (sayfanin bir bolumu, serit kaydi, izgarasiz ekran) None doner ve
    olcum yine reddedilir. Doner: (mm/piksel x, mm/piksel y).

    Gercek oturum 2026-12-25: monitordeki tam sayfa EKG'de (iz ~900 piksel, 3,4 piksel/mm) ust kaynak
    10-11 piksel/mm buluyor, 10 okumanin 8'i "okunamadi" ile bitiyordu.
    """
    expect = trace_px * 5.0 / page_mm
    tx, vx = grid_period_near(gx, expect)
    ty, vy = grid_period_near(gy, tx or expect)
    if tx and ty and 0.8 < tx / ty < 1.25:
        return 5.0 / tx, 5.0 / ty
    if tx and vx >= 0.4 and not ty:
        return 5.0 / tx, 5.0 / tx
    if ty and vy >= 0.4 and not tx:
        return 5.0 / ty, 5.0 / ty
    return None


class _Wrapped:
    """nn.Module gibi davranan ince sarmalayici (ust kaynak .eval() cagiriyor)."""

    def __init__(self, fn) -> None:
        self.fn = fn

    def eval(self):
        return self

    def __call__(self, t):
        return self.fn(t)


def _source_dir() -> Path:
    return next((BASE / "src").glob("Open-ECG-Digitizer-*"))


class Digitizer:
    def __init__(self, device: str | None = None, resample: int | None = None) -> None:
        import torch
        import yaml

        from ..hardware import torch_device

        self.device = device or torch_device()
        # Olculdu (docs/BENCHMARK.md): 2600 px karolu fp16, 2000 px tek parcadan daha dogru
        self.resample = resample or int(os.environ.get("HV_ECG_RESAMPLE", 2600))
        src = _source_dir()
        if str(src) not in sys.path:
            sys.path.insert(0, str(src))
        from src.config.default import import_class_from_path  # noqa: F401  (ust kaynak paketi)
        from src.model.inference_wrapper import InferenceWrapper
        from yacs.config import CfgNode as CN

        cfg = yaml.safe_load((src / "src/config/inference_wrapper.yml").read_text(encoding="utf-8"))["MODEL"]["KWARGS"]
        c = cfg["config"]
        c["SEGMENTATION_MODEL"]["weight_path"] = str(BASE / "unet_weights_07072025.pt")
        c["LAYOUT_IDENTIFIER"].update(config_path=str(self._layouts(src)), unet_config_path=str(src / "src/config/lead_name_unet.yml"),
                                      unet_weight_path=str(BASE / "lead_name_unet_weights_07072025.pt"))
        torch.set_num_threads(max(1, (os.cpu_count() or 8) // 2))
        self.torch = torch
        self.model = InferenceWrapper(config=CN(c), device="cpu", resample_size=self.resample, rotate_on_resample=True,
                                      apply_dewarping=False)  # alt aglar zaten eval(); Dewarper .eval() ile bozuluyor
        # Aglar karolarla GPU'da, geometri de bellek yettikce GPU'da (bkz. run / _tiled)
        self.tile = int(os.environ.get("HV_ECG_TILE", 640))
        self._seg_device = self.device
        seg, names = self.model.segmentation_model, self.model.identifier.unet
        self._nets = (seg, names)
        self.model.segmentation_model = None  # nn.Module kaydini kaldir, yerine karolu islevi koy
        object.__setattr__(self.model, "segmentation_model", lambda t: self._tiled(seg, 4, t))
        # Ad agi yazi haritasinda calisir; yazi olmayan karolar "arka plan"dir (kanal 12), hesaplanmaz
        self.model.identifier.unet = _Wrapped(lambda t: self._tiled(names, 13, t, skip_empty=12))
        import yaml as _y

        self.layouts = _y.safe_load(self._layouts(src).read_text(encoding="utf-8"))

    @staticmethod
    def _layouts(src: Path) -> Path:
        """Tum duzenler + bilinen yazim hatasi duzeltmesi (standard_6x2_with_r1: V2 iki kez, V3 yok)."""
        import yaml

        out = BASE / "layouts.fixed.yml"
        d = yaml.safe_load((src / "src/config/lead_layouts_all.yml").read_text(encoding="utf-8"))
        for desc in d.values():
            flat = [x for r in desc["leads"] for x in (r if isinstance(r, list) else [r])]
            if flat.count("V2") == 2 and "V3" not in flat:
                seen = 0
                for r in desc["leads"]:
                    for i, x in enumerate(r):
                        if x == "V2":
                            seen += 1
                            if seen == 2:
                                r[i] = "V3"
        out.write_text(yaml.safe_dump(d, sort_keys=False), encoding="utf-8")
        return out

    def warm(self) -> None:
        """Agirliklari ve GPU baglamini sicak tut: bosta kalinca Windows bunlari diske atiyor, ilk analiz 3 kat yavasliyordu."""
        torch = self.torch
        self._seg_device = self.device
        with torch.inference_mode():
            for net, ch, cin in zip(self._nets, (4, 13), (3, 1)):  # cizgi agi RGB, ad agi tek kanal (yazi haritasi) alir
                self._tiled(net, ch, torch.rand(1, cin, self.tile, self.tile))

    # ------------------------------------------------------------
    def run(self, img: np.ndarray) -> Digital:
        t0 = time.perf_counter()
        torch = self.torch
        k = self.resample / max(img.shape[:2])
        if k < 1:  # tam boy fotografi GPU'ya tasimak yerine once kucult
            img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
        x = torch.from_numpy(cv2.cvtColor(img, cv2.COLOR_BGR2RGB).copy()).permute(2, 0, 1)[None]
        # (aglar, geometri): bellek yetmezse adim adim CPU'ya duser; sonuc ayni, sure uzar
        plans = [("cuda", "cuda"), ("cuda", "cpu"), ("cpu", "cpu")] if self.device == "cuda" else [("cpu", "cpu")]
        try:
            for i, (nets, geo) in enumerate(plans):
                try:
                    out, dev = self._infer(x, nets, geo), nets if nets == geo else f"{nets}+{geo}"
                    break
                except torch.cuda.OutOfMemoryError:
                    torch.cuda.empty_cache()
                    if i == len(plans) - 1:
                        raise
        finally:
            if self.device == "cuda":
                torch.cuda.empty_cache()  # LLM ile ayni karti paylasiyoruz
        return self._build(out, int((time.perf_counter() - t0) * 1000), dev)

    def _infer(self, x, nets: str, geometry: str):
        self._seg_device = nets
        self.model.device = self.model.identifier.device = geometry
        with self.torch.inference_mode():
            return self.model(x, None)

    def _tiled(self, net, channels: int, t, skip_empty: int | None = None):
        """Agi GPU'da ortusen karolarla calistir; sonuc `t` hangi aygittaysa orada birlesir.

        Tum goruntuyu tek seferde vermek 2000 pikselde 4 GB'i asiyor ve LLM'e yer birakmiyor.
        """
        torch = self.torch
        if self._seg_device != "cuda":
            return net.to("cpu")(t)
        net.to("cuda")
        T, O, dv = self.tile, 160, t.device
        _, _, H, W = t.shape
        H2, W2 = max(T, -(-H // 128) * 128), max(T, -(-W // 128) * 128)
        p = torch.nn.functional.pad(t, (0, W2 - W, 0, H2 - H), mode="replicate")
        r = torch.arange(T, device=dv)
        ramp = torch.clamp(torch.minimum(r + 1, T - r).float() / O, max=1.0)
        w = (ramp[:, None] * ramp[None, :]).clamp(min=1e-3)
        half = torch.float16 if dv.type == "cuda" else torch.float32  # 13 kanalli tam boy harita float32'de ~800 MB tutuyor
        acc, norm = torch.zeros(1, channels, H2, W2, device=dv, dtype=half), torch.zeros(1, 1, H2, W2, device=dv, dtype=half)
        w = w.to(half)
        starts = lambda n: sorted({min(i, n - T) for i in range(0, max(1, n - O), T - O)})  # noqa: E731
        for y in starts(H2):
            for z in starts(W2):
                if skip_empty is not None and float(p[:, :, y:y + T, z:z + T].max()) < 0.1:
                    acc[:, skip_empty, y:y + T, z:z + T] += 12 * w
                    norm[:, :, y:y + T, z:z + T] += w
                    continue
                with torch.autocast("cuda", dtype=torch.float16):
                    o = net(p[:, :, y:y + T, z:z + T].to("cuda"))
                acc[:, :, y:y + T, z:z + T] += o.to(dv, half) * w
                norm[:, :, y:y + T, z:z + T] += w
        out = acc.div_(norm)[:, :, :H, :W]
        return out if channels > 4 else out.float()
    def _build(self, out: dict, ms: int, device: str) -> Digital:
        raw = out["signal"]["raw_lines"].float().numpy()  # (satir, genislik) piksel, asagi dogru artar
        mmx, mmy = float(out["pixel_spacing_mm"]["x"]), float(out["pixel_spacing_mm"]["y"])
        grid = out["aligned"]["grid_prob"].squeeze().float().numpy()
        (mmx, okx), (mmy, oky) = verify_grid(grid.sum(0), mmx), verify_grid(grid.sum(1), mmy)
        al = out["aligned"]["image"][0].permute(1, 2, 0).float().numpy()
        aligned = cv2.cvtColor((np.clip(al, 0, 1) * 255).astype(np.uint8), cv2.COLOR_RGB2BGR)
        name, cost = out["layout_name"], float(out["signal"]["layout_matching_cost"])
        issues: list[str] = []
        suspect = bool(mmx and mmy and not 0.8 < mmx / mmy < 1.25)  # kare izgarada iki eksen ayni olmali
        if suspect:
            issues.append("grid_scale_uncertain")
        empty = dict(layout=name, layout_cost=cost, px_per_mm=(1 / mmx if mmx else 0, 1 / mmy if mmy else 0), aligned=aligned,
                     ms=ms, device=device, resample=self.resample)
        if raw.ndim != 2 or raw.shape[0] == 0 or not np.isfinite(raw).any():
            return Digital(np.zeros((0, 0)), [], coverage=0.0, issues=["no_trace"], **empty)

        # Ust kaynakla ayni satir birlestirme (ayni satirdaki kopuk parcalar)
        rows = self.model.identifier._merge_nonoverlapping_lines(out["signal"]["raw_lines"].float()).numpy()
        valid = np.isfinite(rows).sum(0) >= max(1, min(3, rows.shape[0]))
        if not valid.any():
            valid = np.isfinite(rows).any(0)
        a, b = int(np.argmax(valid)), int(len(valid) - np.argmax(valid[::-1]))
        rows = rows[:, a:b]
        # 12 derivasyon ciktilarinda iz ~250 mm genistir (25 mm/sn'de 10 sn, 50 mm/sn'de 5 sn). Cok disindaysa
        # izgara olcegi yanlis olabilir: kalp hizi iki kat hatali cikar, bu yuzden sayi uretilmez (pipeline).
        cols, wide = (self.layouts.get(name) or {}).get("layout", {}).get("cols", 1), rows.shape[1] * mmx
        if suspect or (not okx and not 200 <= wide <= 300) or (cols >= 4 and not 190 <= wide <= 320):
            fixed = page_scale(grid.sum(0), grid.sum(1), rows.shape[1])
            if fixed:  # olcek sayfanin kendi izgarasindan yeniden bulundu
                mmx, mmy = fixed
                issues[:] = [i for i in issues if i != "grid_scale_uncertain"] + ["grid_scale_corrected"]
                empty["px_per_mm"] = (1 / mmx, 1 / mmy)
            elif suspect and okx and 200 <= wide <= 300:
                # Iki eksen tutmuyor ama zaman ekseni iki bagimsiz kanitla dogru: izgara periyodu dogrulandi (okx)
                # ve iz genisligi sayfa genisligine uyuyor. Dikey olcek yataya esitlenir (genlik zaten ayrica
                # kazanc ister); kalp hizi ve sureler yatay olcekten gelir.
                mmy = mmx
                issues[:] = [i for i in issues if i != "grid_scale_uncertain"] + ["grid_scale_corrected"]
                empty["px_per_mm"] = (1 / mmx, 1 / mmy)
            elif not okx and cols >= 2 and cost <= 0.6 and rows.shape[1] >= 300:
                # Izgara HIC dogrulanamiyor (bulanik / silik ekran fotografi) ama derivasyon yerlesimi TANINDI
                # (cok sutunlu standart sayfa, yani sayfanin tamami kadrajda): iz genisligi 250 mm kabul edilir.
                # Bu bir VARSAYIMDIR; pipeline yalnizca yaklasik kalp hizi ve ritim duzeni verir. Yerlesim
                # taninmadiysa varsayim yapilmaz: buyutulmus yarim sayfada kalp hizi yari yariya yanlis cikar.
                mmx = mmy = PAGE_MM / rows.shape[1]
                issues[:] = [i for i in issues if i != "grid_scale_uncertain"] + ["scale_from_page_width"]
                empty["px_per_mm"] = (1 / mmx, 1 / mmy)
            elif not suspect:
                issues.append("grid_scale_uncertain")
        # piksel -> mV (10 mm/mV) ve saniye (25 mm/sn)
        mv = -(rows - np.nanmedian(rows, axis=1, keepdims=True)) * mmy / 10.0
        dur = rows.shape[1] * mmx / 25.0
        n = int(dur * FS)
        if n < FS:
            return Digital(np.zeros((0, 0)), [], coverage=0.0, issues=["too_short"], **empty)
        xs, xn = np.linspace(0, 1, rows.shape[1]), np.linspace(0, 1, n)
        res = np.full((rows.shape[0], n), np.nan, np.float32)
        for i, r in enumerate(mv):
            ok = np.isfinite(r)
            if ok.sum() < 10:
                continue
            v = np.interp(xn, xs[ok], r[ok])
            # Yalnizca cok kisa bosluklar (<= 20 ms) baglanir; digerleri NaN kalir
            gap = np.interp(xn, xs, self._far_from_valid(ok, max(1, int(0.02 * rows.shape[1] / dur)))) > 0.5
            v[gap] = np.nan
            res[i] = v
        segs = self._segments(name, res, str(out["signal"]["layout_is_flipped"]) == "True", issues)
        cov = float(np.isfinite(res).mean())
        if cost > 0.6 or name == "Unknown layout":
            issues.append("layout_uncertain")
        return Digital(res, segs, coverage=round(cov, 3), issues=issues, **empty)

    @staticmethod
    def _far_from_valid(ok: np.ndarray, tol: int) -> np.ndarray:
        """Gecersiz ve en yakin gecerli ornege `tol`dan uzak pikseller (1.0)."""
        k = np.ones(2 * tol + 1)
        near = np.convolve(ok.astype(float), k, mode="same") > 0
        return (~near).astype(float)

    def _segments(self, name: str, rows: np.ndarray, flipped: bool, issues: list[str]) -> list[Segment]:
        d, nrow, dur = self.layouts.get(name), rows.shape[0], rows.shape[1] / FS
        if d is None or flipped:
            issues.append("layout_unknown" if d is None else "upside_down")
            return []
        cols, rhythm = d["layout"]["cols"], list(d.get("rhythm_leads") or [])
        leads = [r if isinstance(r, list) else [r] for r in d["leads"]]
        if nrow != len(leads) + len(rhythm):
            issues.append("row_count_mismatch")  # satir kayip: derivasyon adlari guvenilir degil
            return []
        segs = []
        for r, row in enumerate(leads):
            for c, ld in enumerate(row):
                nm = ld.lstrip("-")
                if ld.startswith("-"):
                    rows[r, int(c * dur / cols * FS):int((c + 1) * dur / cols * FS)] *= -1
                if nm in LEADS:
                    segs.append(Segment(nm, r, c * dur / cols, (c + 1) * dur / cols))
        for i in range(len(rhythm)):
            r = len(leads) + i
            segs.append(Segment(self._rhythm_lead(rows, r, segs, len(rhythm)), r, 0.0, dur, True))
        return segs

    @staticmethod
    def _rhythm_lead(rows: np.ndarray, r: int, segs: list[Segment], count: int) -> str:
        """Ritim seridi hangi derivasyon? Ayni andaki segmentle ortusen en benzer derivasyon."""
        best, name = 0.85, "?"
        for s in segs:
            if s.rhythm:
                continue
            a, b = int(s.start * FS), int(s.end * FS)
            x, y = rows[r, a:b], rows[s.row, a:b]
            ok = np.isfinite(x) & np.isfinite(y)
            if ok.sum() < 300:
                continue
            x, y = x[ok] - x[ok].mean(), y[ok] - y[ok].mean()
            c = float((x * y).sum() / (np.sqrt((x**2).sum() * (y**2).sum()) + 1e-9))
            c += 0.03 if s.lead == "II" and count == 1 else 0.0
            if c > best:
                best, name = c, s.lead
        return name
