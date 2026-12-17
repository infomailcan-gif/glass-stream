"""LLM'in GPU'ya konacak katman sayisini GERCEK sistemde (EKG iscisi VRAM kullanirken) olc.

  python tune_llm.py 30 24 16
Sunucu kapali olmalidir; her deneme icin acilip kapatilir.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
P = "http://127.0.0.1:8101"


def vram() -> str:
    return subprocess.run(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader"], capture_output=True, text=True).stdout.strip()


if __name__ == "__main__":
    img = sorted((HERE / "datasets" / "ecgdb" / "D2").rglob("*_p01.jpg"))[7].read_bytes()
    for n in sys.argv[1:]:
        env = {**os.environ, "HV_LLM_GPU_LAYERS": n, "PYTHONPATH": str(ROOT / "server"), "PYTHONIOENCODING": "utf-8"}
        pr = subprocess.Popen([sys.executable, "-W", "ignore", "-m", "healthvision.app"], env=env, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            c = httpx.Client(base_url=P, timeout=120)
            for _ in range(200):
                time.sleep(1)
                try:
                    s = c.get("/api/health").json()["services"]
                    if s["conversation"]["ready"] and s["ecg_analysis"]["ready"]:
                        break
                except httpx.HTTPError:
                    pass
            out = []
            rid = c.post("/api/upload?kind=ecg", content=img).json()["capture"]
            for _ in range(60):
                time.sleep(1)
                r = c.get(f"/api/records/{rid}")
                if r.status_code == 200:
                    break
            e = r.json()
            for q in ("Bu EKG sonucunu açıkla", "QRS süresi kaç?"):
                d = c.post("/api/ask", json={"text": q, "record": rid}).json()["events"][-1]
                out.append(f"{d.get('first_ms')}/{d.get('total_ms')} ms")
            log = (ROOT / "data" / "logs" / "llm.log").read_text(errors="replace").splitlines()
            rate = [ln.split("(")[1] for ln in log if "  eval time" in ln][-2:]
            print(f"katman {n}: EKG {e['analysis_ms']} ms ({e['ecg']['digitizer_device']}) | ilk cumle/toplam {out} | {rate} | VRAM {vram()}", flush=True)
            c.delete(f"/api/records/{rid}")
        finally:
            subprocess.run(["taskkill", "/PID", str(pr.pid), "/T", "/F"], capture_output=True)
            time.sleep(4)
