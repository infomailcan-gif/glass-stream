"""EKG siniflandirma (ECGFounder, MIT).

3x4 kagitta derivasyonlar farkli anlara aittir; montaji dogrudan 12 derivasyonlu modele vermek
sahte bulgu uretir. Bunun yerine iki girdi kurulur:
  * rhythm : 10 sn'lik ritim seridi -> tek derivasyonlu model (AF, flutter, ekstrasistol, hiz)
  * beats  : hizalanmis medyan atimlar, gercek RR ile 10 sn'ye dosenir -> 12 derivasyonlu model
             (dal blogu, hipertrofi, infarkt deseni gibi morfoloji)
Hangi bulgunun hangi girdiden okunacagi ve esigi, PTB-XL montajinda olculerek secildi
(training/calibrate_classifier.py -> thresholds.json). Esigi dogrulanamayan sinif RAPORLANMAZ.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import numpy as np

from ..config import MODELS
from .measure import FS, POST, PRE, _band, _fill, detect_beats, median_beats

LEADS = ["I", "II", "III", "aVR", "aVL", "aVF", "V1", "V2", "V3", "V4", "V5", "V6"]
BASE = MODELS / "ecg-classifier"
THRESHOLDS = Path(__file__).with_name("thresholds.json")

# anahtar -> (Turkce ad, ECGFounder etiketleri [en yuksek alinir], PTB-XL SCP kodlari, grup)
FINDINGS: dict[str, tuple[str, list[str], list[str], str]] = {
    "AF": ("Atriyal fibrilasyon ile uyumlu ritim", ["ATRIAL FIBRILLATION"], ["AFIB"], "rhythm"),
    "AFL": ("Atriyal flutter ile uyumlu ritim", ["ATRIAL FLUTTER"], ["AFLT"], "rhythm"),
    "PVC": ("Ventriküler erken atım (PVC) olasılığı", ["PREMATURE VENTRICULAR COMPLEXES"], ["PVC"], "rhythm"),
    "PAC": ("Atriyal erken atım (PAC) olasılığı", ["PREMATURE ATRIAL COMPLEXES", "PREMATURE SUPRAVENTRICULAR COMPLEXES"], ["PAC"], "rhythm"),
    "AVB1": ("Birinci derece AV blok ile uyumlu bulgu", ["WITH 1ST DEGREE AV BLOCK", "WITH PROLONGED AV CONDUCTION"], ["1AVB"], "conduction"),
    "AVB23": ("İleri derece AV blok olasılığı", ["WITH COMPLETE HEART BLOCK", "WITH 2ND DEGREE AV BLOCK MOBITZ I", "WITH 2:1 AV CONDUCTION",
                                             "WITH AV DISSOCIATION"], ["2AVB", "3AVB"], "conduction"),
    "RBBB": ("Sağ dal bloğu ile uyumlu bulgu", ["RIGHT BUNDLE BRANCH BLOCK"], ["CRBBB"], "conduction"),
    "LBBB": ("Sol dal bloğu ile uyumlu bulgu", ["LEFT BUNDLE BRANCH BLOCK"], ["CLBBB"], "conduction"),
    "LAFB": ("Sol ön fasiküler blok ile uyumlu bulgu", ["LEFT ANTERIOR FASCICULAR BLOCK"], ["LAFB"], "conduction"),
    "LVH": ("Sol ventrikül hipertrofisi ile uyumlu bulgu", ["LEFT VENTRICULAR HYPERTROPHY", "VOLTAGE CRITERIA FOR LEFT VENTRICULAR HYPERTROPHY"],
            ["LVH"], "morphology"),
    "IMI": ("İnferior infarkt deseni olasılığı", ["INFERIOR INFARCT"], ["IMI"], "morphology"),
    "ASMI": ("Anteroseptal infarkt deseni olasılığı", ["ANTEROSEPTAL INFARCT", "SEPTAL INFARCT", "ANTERIOR INFARCT"], ["ASMI", "AMI"], "morphology"),
    "LQT": ("QT uzaması ile uyumlu bulgu", ["PROLONGED QT"], ["LNGQT"], "morphology"),
}


def _prep(x: np.ndarray) -> np.ndarray:
    x = np.nan_to_num(x).astype(np.float32)
    return (x - x.mean()) / (x.std() + 1e-8)


def rhythm_input(rows: np.ndarray, segments) -> tuple[np.ndarray, str] | None:
    """En uzun kesintisiz satir (>= 8 sn) -> (1, 5000)."""
    c = [s for s in segments if s.end - s.start >= 8.0 and np.isfinite(rows[s.row]).mean() > 0.9]
    if not c:
        return None
    s = sorted(c, key=lambda s: (s.lead != "II", s.lead != "I"))[0]
    x = _fill(rows[s.row, int(s.start * FS):int(s.end * FS)])
    x = _band(x - np.median(x), 0.5, 40)
    if len(x) < 5000:
        x = np.pad(x, (0, 5000 - len(x)), mode="wrap")
    return _prep(x[:5000])[None], s.lead


def beats_input(rows: np.ndarray, segments) -> np.ndarray | None:
    """12 derivasyonun medyan atimlari, hepsi AYNI R anina hizali, 10 sn'ye dosenmis -> (12, 5000)."""
    from .measure import _fill_missed, _refine

    beats, env = detect_beats(rows, segments)
    beats = _fill_missed(env, _refine(rows, beats, env))
    if len(beats) < 3:
        return None
    med = median_beats(rows, segments, beats, set())
    if len(med) < 12:
        return None  # eksik derivasyonla 12 derivasyon yorumu YAPILMAZ
    rr = int(np.clip(np.median(np.diff(beats)), 0.35 * FS, 2.0 * FS))
    a = PRE - int(min(PRE, 0.38 * min(rr, PRE + POST)))
    L = min(rr, PRE + POST - a)
    out = np.zeros((12, 5000 + rr), np.float32)
    for i, ld in enumerate(LEADS):
        m = _fill(med[ld][0][a:a + L])
        m = m - np.linspace(m[:5].mean(), m[-5:].mean(), L)  # doseme dikisinde basamak kalmasin
        cyc = np.concatenate([m, np.zeros(rr - L)]) if rr > L else m[:rr]
        out[i] = np.tile(cyc, out.shape[1] // rr + 1)[: out.shape[1]]
    return _prep(out[:, :5000])


class Classifier:
    def __init__(self, device: str = "cpu") -> None:
        import torch

        self.torch, self.device = torch, device
        self.labels = [ln.strip() for ln in (BASE / "tasks.txt").read_text(encoding="utf-8").splitlines() if ln.strip()]
        spec = importlib.util.spec_from_file_location("hv_net1d", BASE / "net1d.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["hv_net1d"] = mod
        spec.loader.exec_module(mod)
        self.nets = {ch: self._load(mod, BASE / f, ch) for ch, f in ((12, "12_lead.pth"), (1, "1_lead.pth"))}
        self.thr = json.loads(THRESHOLDS.read_text(encoding="utf-8")) if THRESHOLDS.exists() else {}
        self.index = {k: [self.labels.index(x) for x in v[1]] for k, v in FINDINGS.items()}

    def _load(self, mod, path: Path, ch: int):
        torch = self.torch
        # Dosya numpy skalerleri iceriyor; pickle'i serbest birakmak yerine yalnizca bu tiplere izin ver
        safe = [np.dtype, np.dtypes.Float64DType, np.dtypes.Float32DType, np.dtypes.Int64DType]
        try:
            safe.append(np._core.multiarray.scalar)
        except AttributeError:
            safe.append(np.core.multiarray.scalar)
        with torch.serialization.safe_globals([*safe, (safe[-1], "numpy.core.multiarray.scalar")]):
            ck = torch.load(path, map_location="cpu", weights_only=True)
        net = mod.Net1D(in_channels=ch, base_filters=64, ratio=1, filter_list=[64, 160, 160, 400, 400, 1024, 1024], m_blocks_list=[2, 2, 2, 3, 3, 4, 4],
                        kernel_size=16, stride=2, groups_width=16, verbose=False, use_bn=False, use_do=False, n_classes=150)
        net.load_state_dict(ck["state_dict"])
        return net.eval().to(self.device)

    def predict(self, x: np.ndarray) -> np.ndarray:
        """(kanal, 5000) veya (N, kanal, 5000) -> 150 olasilik"""
        torch = self.torch
        b = x if x.ndim == 3 else x[None]
        with torch.no_grad():
            p = torch.sigmoid(self.nets[b.shape[1]](torch.from_numpy(np.ascontiguousarray(b)).float().to(self.device))).cpu().numpy()
        return p if x.ndim == 3 else p[0]

    def score(self, key: str, p: np.ndarray) -> float:
        return float(max(p[i] for i in self.index[key]))

    def run(self, rows: np.ndarray, segments) -> dict:
        """Esigi gecen bulgular + kullanilan girdi. Esik dosyasinda `enabled` olmayan sinif hic donmez."""
        src: dict[str, np.ndarray] = {}
        r = rhythm_input(rows, segments)
        if r:
            src["rhythm"] = self.predict(r[0])
        b = beats_input(rows, segments)
        if b is not None:
            src["beats"] = self.predict(b)
        out, evaluated = [], []
        for k, t in self.thr.items():
            if not t.get("enabled") or t["source"] not in src:
                continue
            s = self.score(k, src[t["source"]])
            evaluated.append(k)
            if s >= t["threshold"]:
                out.append({"key": k, "name": FINDINGS[k][0], "score": round(s, 3), "threshold": t["threshold"], "source": t["source"],
                            "group": FINDINGS[k][3], "test_sensitivity": t["sens"], "test_specificity": t["spec"]})
        return {"findings": sorted(out, key=lambda f: -(f["score"] - f["threshold"]) / (1 - f["threshold"] + 1e-6)), "evaluated": evaluated,
                "inputs": sorted(src), "rhythm_lead": r[1] if r else None}
