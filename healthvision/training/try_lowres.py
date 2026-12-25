"""Dusuk cozunurluklu gozluk cekimlerinde sayisallastirma: buyutme katsayisinin etkisi.

Sunucudaki son EKG kayitlarinin orijinal goruntulerini alir (arsiv disina yazmaz), algilama kutusuna
kirpar ve farkli buyutme katsayilariyla sayisallastirir.
  python try_lowres.py [--scales 1 2 3 4]
"""

from __future__ import annotations

import argparse
import contextlib
import io
import sys
from pathlib import Path

import cv2
import httpx
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "server"))
from healthvision.ecg.digitizer import Digitizer  # noqa: E402
from healthvision.ecg.pipeline import analyze  # noqa: E402
from healthvision.imaging import crop  # noqa: E402

P = "http://127.0.0.1:8101"


def prep(img: np.ndarray, scale: float, sharpen: bool) -> np.ndarray:
    if scale != 1:
        img = cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    if sharpen:  # yumusak odak: hafif keskinlestirme (uretken degil)
        blur = cv2.GaussianBlur(img, (0, 0), 1.2 * max(1.0, scale / 2))
        img = cv2.addWeighted(img, 1.6, blur, -0.6, 0)
    return img


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--scales", type=float, nargs="+", default=[1, 2, 3, 4])
    ap.add_argument("--sharpen", action="store_true")
    a = ap.parse_args()
    c = httpx.Client(base_url=P, timeout=30)
    recs = [r for r in c.get("/api/records", params={"kind": "ecg", "limit": 12}).json()]
    dz = Digitizer()
    for r in recs:
        img = cv2.imdecode(np.frombuffer(c.get(f"/api/records/{r['id']}/files/original.jpg").content, np.uint8), cv2.IMREAD_COLOR)
        box = r.get("box")
        roi = crop(img, tuple(box), pad=0.04) if box else img
        print(f"\n== {r['id'][-8:]} {r['source']} {img.shape[1]}x{img.shape[0]} kirpinti {roi.shape[1]}x{roi.shape[0]} (sunucu: {r['status']})", flush=True)
        for s in a.scales:
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    d = dz.run(prep(roi, s, a.sharpen))
                    e = analyze(d, [], None, {"speed": 25, "gain": 10})
                m = e.get("measures") or {}
                print(f"   x{s:g}: satir {d.rows.shape[0] if d.rows.size else 0} kapsama {d.coverage} sure {d.seconds:.1f} sn yerlesim {d.layout} ({d.layout_cost:.2f}) "
                      f"px/mm {d.px_per_mm[0]:.1f} | {e['status']} hiz {m.get('hr')} atim {m.get('beats')} PR {m.get('pr_ms')} QRS {m.get('qrs_ms')} QT {m.get('qt_ms')} "
                      f"kalite {m.get('quality')} | {d.ms} ms | {','.join(e['issues'])}", flush=True)
            except Exception as ex:
                print(f"   x{s:g}: HATA {type(ex).__name__}: {str(ex)[:120]}", flush=True)
