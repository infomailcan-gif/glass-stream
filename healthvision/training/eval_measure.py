"""Olcum dogrulugu: PTB-XL sinyalleri, GE 12SL olcumlerine (PTB-XL+) karsi.

  python eval_measure.py            # tam 12 derivasyon x 10 sn  ve  3x4 + ritim montaji
"""

from __future__ import annotations

import csv
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "server"))
DS = HERE / "datasets"
LEADS = ["I", "II", "III", "aVR", "aVL", "aVF", "V1", "V2", "V3", "V4", "V5", "V6"]


def load(ecg_id: int) -> np.ndarray:
    f = DS / "ptbxl" / "records500" / f"{ecg_id // 1000 * 1000:05d}" / f"{ecg_id:05d}_hr.dat"
    return np.fromfile(f, np.int16).reshape(-1, 12).T / 1000.0


def montage(sig: np.ndarray, full: bool):
    """Baskidaki gorunum: 3 satir x 4 sutun (2,5 sn) + II ritim seridi."""
    from healthvision.ecg.digitizer import Segment

    if full:
        return sig, [Segment(l, i, 0.0, 10.0, True) for i, l in enumerate(LEADS)]
    g = [[0, 3, 6, 9], [1, 4, 7, 10], [2, 5, 8, 11]]
    rows = np.stack([np.concatenate([sig[l, c * 1250:(c + 1) * 1250] for c, l in enumerate(r)]) for r in g] + [sig[1]])
    segs = [Segment(LEADS[l], r, c * 2.5, (c + 1) * 2.5) for r, row in enumerate(g) for c, l in enumerate(row)]
    return rows, segs + [Segment("II", 3, 0.0, 10.0, True)]


def one(i: int) -> dict:
    from healthvision.ecg.measure import measure

    s, out = load(i), {"id": i}
    for k, full in (("full", True), ("mont", False)):
        m = measure(*montage(s, full))
        out[k] = {"hr": m.hr, "pr": m.pr_ms, "qrs": m.qrs_ms, "qt": m.qt_ms, "axis": m.axis_deg, "p": m.p_present, "cv": m.rr_cv, "q": m.quality,
                  "prem": m.premature}
    return out


def reference() -> dict[int, dict]:
    ref = {}
    f = lambda r, k: float(r[k]) if r[k] not in ("", "nan") else None  # noqa: E731
    for r in csv.DictReader(open(DS / "ptbxlplus" / "12sl_features.csv")):
        ref[int(float(r["ecg_id"]))] = {"hr": f(r, "HR_Ventr_Global"), "pr": f(r, "PR_Int_Global"), "qrs": f(r, "QRS_Dur_Global"), "qt": f(r, "QT_Int_Global"),
                                        "axis": f(r, "R_AxisFrontal_Global")}
    return ref


def report(rows: list[dict], ref: dict) -> dict:
    out = {}
    for k in ("full", "mont"):
        for p, tol in (("hr", 5), ("pr", 20), ("qrs", 15), ("qt", 30), ("axis", 20)):
            d, miss = [], 0
            for r in rows:
                t, g = ref.get(r["id"], {}).get(p), r[k][p]
                if t is None or (p == "pr" and t <= 0):
                    continue
                if g is None:
                    miss += 1
                    continue
                e = g - t
                d.append((e + 180) % 360 - 180 if p == "axis" else e)
            d = np.array(d)
            out[f"{k}.{p}"] = {"n": len(d), "yok": miss, "yanlilik": round(float(np.mean(d)), 1), "medyan_mutlak": round(float(np.median(np.abs(d))), 1),
                               "sd": round(float(np.std(d)), 1), f"icinde_{tol}": round(float(np.mean(np.abs(d) <= tol)), 3)}
    return out


if __name__ == "__main__":
    ids = json.loads((DS / "ptbxl" / "picked.json").read_text())
    with ProcessPoolExecutor(8) as ex:
        rows = list(ex.map(one, ids, chunksize=20))
    (DS / "eval_measure.json").write_text(json.dumps(rows))
    print("TEST yarisi (ayarda kullanilmayan tek kimlikler)")
    for k, v in report([r for r in rows if r["id"] % 2], reference()).items():
        print(f"{k:10s}", v)
