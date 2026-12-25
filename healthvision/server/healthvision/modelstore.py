"""Model Management Service: indirme, butunluk denetimi ve envanter.

Yalnizca standart kutuphane kullanir; bagimliliklar kurulmadan once de calisir:
    python modelstore.py download            # varsayilan set
    python modelstore.py download llm stt    # secili modeller
    python modelstore.py status

Butunluk: Hugging Face LFS dosyalarinda sunucunun bildirdigi SHA-256, digerlerinde manifestteki
sabit ozet kullanilir. Ozet tutmazsa dosya silinir ve model "hazir degil" kalir.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MODELS = Path(os.environ.get("HV_MODELS", ROOT / "models"))
UA = {"User-Agent": "healthvision-setup/0.1"}
HF = "https://huggingface.co/{repo}/resolve/main/{file}"

# Sabitlenen commit'ler (dal basi degisse de ayni kod iner)
_OED = "345f44e3f94769be6c7eef43d30ec71a887d5fca"  # Open-ECG-Digitizer v1.9.4
_EF = "04edac702b61c91face519774ddcc0cd712fef23"  # ECGFounder
_RF = "7c9cea2284cecc50e267abefce711a0eb6d72b6e"  # RhythmFormer
_BS = "0e6c391c26ed66519340c8b9e85689f827518a42"  # BigSmall
_CP = "032a1e4fa9f3bafa505ba999b8d3db1173c820ec"  # CliffPhys

# hedef: MODELS/<ad>/...   url: dogrudan adres   hf: (repo, dosya)
MANIFEST: dict[str, dict] = {
    "llama-cpp": {
        "task": "LLM calisma zamani (Vulkan)", "license": "MIT", "default": True,
        "files": [{"url": "https://github.com/ggml-org/llama.cpp/releases/download/b13418/llama-b13418-bin-win-vulkan-x64.zip",
                   "to": "llama-b13418.zip", "unzip": "bin"}],
    },
    "llm": {
        "task": "Turkce aciklama ve soru-cevap (Gemma 4 E4B QAT)", "license": "Apache-2.0", "default": True,
        "files": [{"hf": ("unsloth/gemma-4-E4B-it-qat-GGUF", "gemma-4-E4B-it-qat-UD-Q4_K_XL.gguf"), "to": "model.gguf"}],
    },
    "stt": {
        "task": "Turkce konusma tanima (ufakzeka-kulak)", "license": "Apache-2.0", "default": True,
        "files": [{"hf": ("ufakai/ufakzeka-kulak", f"sherpa-onnx-tdt/{n}"), "to": n}
                  for n in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt")],
    },
    "tessdata": {
        "task": "Ikinci OCR motoru (sayisal capraz dogrulama)", "license": "Apache-2.0", "default": True,
        "files": [{"url": "https://raw.githubusercontent.com/tesseract-ocr/tessdata_best/main/tur.traineddata",
                   "to": "tur.traineddata"}],
    },
    "ecg-digitizer": {
        "task": "EKG fotografi -> sinyal (Open-ECG-Digitizer 1.9.4)", "license": "CC-BY-SA-4.0", "default": True,
        "files": [
            {"url": f"https://github.com/Ahus-AIM/Open-ECG-Digitizer/archive/{_OED}.zip", "to": "source.zip", "unzip": "src"},
            *({"url": f"https://media.githubusercontent.com/media/Ahus-AIM/Open-ECG-Digitizer/{_OED}/weights/{n}", "to": n}
              for n in ("unet_weights_07072025.pt", "lead_name_unet_weights_07072025.pt")),
        ],
    },
    "ecg-classifier": {
        "task": "EKG siniflandirma (ECGFounder, 150 etiket)", "license": "MIT", "default": True,
        "files": [
            {"hf": ("PKUDigitalHealth/ECGFounder", "12_lead_ECGFounder.pth"), "to": "12_lead.pth"},
            {"hf": ("PKUDigitalHealth/ECGFounder", "1_lead_ECGFounder.pth"), "to": "1_lead.pth"},
            *({"url": f"https://raw.githubusercontent.com/PKUDigitalHealth/ECGFounder/{_EF}/{n}", "to": n}
              for n in ("net1d.py", "tasks.txt", "LICENSE")),
        ],
    },
    # ---------------------------------------------------------------- Vizit modu (kamera ile nabiz / solunum, hasta takibi)
    "visit-track": {
        "task": "Vizit: kisi / ekran algilama, yuz ve govde noktalari", "license": "AGPL-3.0 (YOLO26n), Apache-2.0 (MediaPipe)", "default": True,
        "files": [
            {"url": "https://github.com/ultralytics/assets/releases/download/v8.4.0/yolo26n.onnx", "to": "yolo26n.onnx",
             "sha256": "2e947b787d9e787b93a16772a5f55b1d4d8c4d86f53146149c5d6a642442d6f7"},
            {"url": "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task", "to": "face_landmarker.task"},
            {"url": "https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task",
             "to": "pose_landmarker_lite.task"},
        ],
    },
    "visit-rhythmformer": {
        "task": "Vizit: nabiz dogrulama (RhythmFormer)", "license": "MIT", "default": True,
        "files": [{"url": f"https://raw.githubusercontent.com/zizheng-guo/RhythmFormer/{_RF}/{p}", "to": p.rsplit("/", 1)[-1]}
                  for p in ("LICENSE.txt", "neural_methods/model/RhythmFormer.py", "neural_methods/model/base/rrsda.py", "neural_methods/model/base/video_bra.py",
                            "PreTrainedModels/PURE_cross_RhythmFormer.pth", "PreTrainedModels/UBFC_cross_RhythmFormer.pth",
                            "PreTrainedModels/MMPD_intra_RhythmFormer.pth")],
    },
    "visit-bigsmall": {
        "task": "Vizit: solunum ve nabiz (BigSmall)", "license": "MIT", "default": True,
        "files": [{"url": f"https://raw.githubusercontent.com/girishvn/BigSmall/{_BS}/{p}", "to": p.rsplit("/", 1)[-1]}
                  for p in ("LICENSE", "code/neural_methods/model/BigSmall_models.py", "code/pretrained_models/BP4D_BigSmall_Multitask_Clip3_Split1_Epoch4.pth")],
    },
    "visit-cliffphys": {
        "task": "Vizit: solunum (CliffPhys, optik akis girdili)", "license": "GPL-3.0", "default": True,
        "files": [{"url": f"https://raw.githubusercontent.com/phuselab/CliffPhys/{_CP}/{p}", "to": t} for p, t in (
            ("LICENSE", "LICENSE"), ("clifford.py", "clifford.py"), ("methods.py", "methods.py"), ("utils.py", "utils.py"), ("motion/motion.py", "motion.py"),
            ("weights/CliffPhys30/PT-scamps_XYZ_FT-cohface_XYZ/Best_epoch.pth", "CliffPhys30.pth"))],
    },
    "visit-raft": {
        "task": "Vizit: optik akis (RAFT-Small, torchvision)", "license": "BSD-3-Clause", "default": True,
        # torchvision dosya adindaki ek, SHA-256'nin ilk 8 hanesidir (01064c6d)
        "files": [{"url": "https://download.pytorch.org/models/raft_small_C_T_V2-01064c6d.pth", "to": "raft_small_C_T_V2-01064c6d.pth"}],
    },
}


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while chunk := f.read(1 << 22):
            h.update(chunk)
    return h.hexdigest()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # noqa: ANN002, ANN003
        return None


def _hf_sha(url: str) -> str | None:
    """HF, LFS dosyasinin SHA-256'sini yonlendirme yanitindaki X-Linked-ETag'de verir."""
    req = urllib.request.Request(url, headers=UA, method="HEAD")
    try:
        r = urllib.request.build_opener(_NoRedirect).open(req, timeout=30)
    except urllib.error.HTTPError as e:
        r = e
    tag = (r.headers.get("X-Linked-ETag") or "").strip('"')
    return tag if len(tag) == 64 else None


def _fetch(url: str, dest: Path, log) -> None:
    part = dest.with_suffix(dest.suffix + ".part")
    for attempt in range(6):
        have = part.stat().st_size if part.exists() else 0
        req = urllib.request.Request(url, headers={**UA, **({"Range": f"bytes={have}-"} if have else {})})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                if have and r.status != 206:
                    have = 0
                total = have + int(r.headers.get("Content-Length") or 0)
                t, done = time.time(), have
                with open(part, "ab" if have else "wb") as f:
                    while chunk := r.read(1 << 20):
                        f.write(chunk)
                        done += len(chunk)
                        if time.time() - t > 10:
                            t = time.time()
                            log(f"  {dest.name}: {done / 1e6:.0f}/{total / 1e6:.0f} MB")
            if total and part.stat().st_size < total:
                raise OSError("eksik indirme")
            part.replace(dest)
            return
        except urllib.error.HTTPError as e:
            if e.code == 416:  # parca zaten tam
                part.replace(dest)
                return
            if e.code in (401, 403, 404):
                raise
            log(f"  yeniden deneniyor ({attempt + 1}): {e}")
        except OSError as e:
            log(f"  yeniden deneniyor ({attempt + 1}): {e}")
        time.sleep(3 * (attempt + 1))
    raise OSError(f"indirilemedi: {url}")


def install(name: str, log=print) -> bool:
    spec = MANIFEST[name]
    d = MODELS / name
    d.mkdir(parents=True, exist_ok=True)
    meta_f = d / "manifest.json"
    meta = json.loads(meta_f.read_text()) if meta_f.exists() else {"files": {}}
    for f in spec["files"]:
        dest = d / f["to"]
        if dest.exists() and f["to"] in meta["files"]:
            continue
        url = f.get("url") or HF.format(repo=f["hf"][0], file=f["hf"][1])
        log(f"[{name}] {f['to']} <- {url}")
        want = f.get("sha256") or (_hf_sha(url) if "hf" in f else None)
        _fetch(url, dest, log)
        got = _sha256(dest)
        if want and got != want:
            dest.unlink()
            log(f"[{name}] HATA: ozet uyusmuyor, dosya silindi")
            return False
        if f.get("unzip"):
            with zipfile.ZipFile(dest) as z:
                base = (d / f["unzip"]).resolve()
                for m in z.namelist():
                    if base not in (base / m).resolve().parents and (base / m).resolve() != base:
                        raise ValueError("zip icinde gecersiz yol")
                z.extractall(base)
        meta["files"][f["to"]] = {"url": url, "sha256": got, "verified": bool(want), "bytes": dest.stat().st_size}
        meta_f.write_text(json.dumps(meta, indent=1))
    log(f"[{name}] hazir")
    return True


def ready(name: str) -> bool:
    d = MODELS / name
    return name in MANIFEST and all((d / f["to"]).exists() for f in MANIFEST[name]["files"])


def status() -> list[dict]:
    out = []
    for n, s in MANIFEST.items():
        d = MODELS / n
        size = sum(p.stat().st_size for p in d.rglob("*") if p.is_file()) if d.exists() else 0
        out.append({"name": n, "task": s["task"], "license": s["license"], "ready": ready(n), "mb": round(size / 1e6)})
    return out


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["download"]:
        names = args[1:] or [n for n, s in MANIFEST.items() if s.get("default")]
        ok = True
        for n in names:
            try:
                ok &= install(n, lambda m: print(m, flush=True))
            except Exception as e:  # bir model inmezse digerleri devam etsin
                print(f"[{n}] HATA: {e}", flush=True)
                ok = False
        sys.exit(0 if ok else 1)
    print(json.dumps(status(), indent=1, ensure_ascii=False))
