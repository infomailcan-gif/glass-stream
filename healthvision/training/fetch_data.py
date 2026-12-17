"""Egitim / test verisini indir (yalnizca yerel kullanim; depoya girmez).

  python fetch_data.py list                 # ECG-Image-Database dosya listesini onbellege al
  python fetch_data.py ecgdb --d0 80 --d2 80
  python fetch_data.py ptbxl --n 1200       # PTB-XL 500 Hz kayitlari + etiketler
  python fetch_data.py ptbxlplus            # 12SL olcumleri (PR/QRS/QT yer gercegi)
  python fetch_data.py coco                 # arka plan / negatif goruntuler (val2017)

Lisanslar: ECG-Image-Database CC BY-ND 4.0 (degistirilmis goruntu DAGITILMAZ), PTB-XL ve PTB-XL+
CC BY 4.0, COCO goruntuleri Flickr kosullari. Hepsi anonim arastirma verisidir.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import random
import re
import sys
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server" / "healthvision"))
from modelstore import UA, _fetch  # noqa: E402

HERE = Path(__file__).resolve().parent / "datasets"
KAG = "https://www.kaggle.com/api/v1/datasets/{}/physionet/ecg-image-database"


def get(url: str, dest: Path) -> bool:
    if dest.exists() and dest.stat().st_size > 0:
        return True
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        _fetch(url, dest, lambda m: None)
        return True
    except Exception as e:
        print("atlandi:", dest.name, e, flush=True)
        return False


def many(jobs: list[tuple[str, Path]], workers: int = 6) -> int:
    t0, ok = time.time(), 0
    with cf.ThreadPoolExecutor(workers) as ex:
        for i, r in enumerate(ex.map(lambda j: get(*j), jobs), 1):
            ok += r
            if i % 100 == 0:
                print(f"  {i}/{len(jobs)} ({time.time() - t0:.0f} sn)", flush=True)
    return ok


def listing() -> list[dict]:
    f = HERE / "ecgdb_files.json"
    if f.exists():
        return json.loads(f.read_text())
    HERE.mkdir(parents=True, exist_ok=True)
    out, tok = [], ""
    while True:
        u = KAG.format("list") + "?pageSize=1000" + (f"&pageToken={urllib.parse.quote(tok)}" if tok else "")
        with urllib.request.urlopen(urllib.request.Request(u, headers=UA), timeout=60) as r:
            d = json.load(r)
        out += [{"name": x["name"], "bytes": x["totalBytes"]} for x in d["datasetFiles"]]
        tok = d.get("nextPageToken") or ""
        if not tok or not d["datasetFiles"]:
            break
    f.write_text(json.dumps(out))
    return out


def ecgdb(n0: int, n2: int, per: int) -> None:
    files = listing()
    recs: dict[str, list[dict]] = {}
    for x in files:
        p = x["name"].split("/")
        if len(p) == 3:
            recs.setdefault(p[1], []).append(x)
    rng, jobs = random.Random(7), []
    for pre, n in (("D0", n0), ("D2", n2)):
        ids = sorted(k for k in recs if k.startswith(pre))
        for rid in rng.sample(ids, min(n, len(ids))):
            imgs = [x for x in recs[rid] if re.search(r"\.(jpe?g|png)$", x["name"], re.I)]
            keep = [x for x in recs[rid] if re.search(r"\.(dat|hea)$", x["name"])] + rng.sample(imgs, min(per, len(imgs)))
            jobs += [(KAG.format("download") + "/" + urllib.parse.quote(x["name"], safe=""), HERE / "ecgdb" / x["name"]) for x in keep]
    print(len(jobs), "dosya")
    print("tamam:", many(jobs))


def ptbxl(n: int) -> None:
    import csv

    base, d = "https://physionet.org/files/ptb-xl/1.0.3/", HERE / "ptbxl"
    for f in ("ptbxl_database.csv", "scp_statements.csv"):
        get(base + f, d / f)
    rows = list(csv.DictReader(open(d / "ptbxl_database.csv", encoding="utf-8")))
    rng = random.Random(11)
    # Nadir ritimler de yeterince olsun: her ilgili SCP kodundan en az ~60 kayit
    want, picked = ["AFIB", "AFLT", "1AVB", "CRBBB", "CLBBB", "PVC", "PAC", "STACH", "SBRAD", "LVH", "IMI", "AMI", "ASMI", "2AVB", "3AVB", "LNGQT", "STD_", "STE_"], set()
    for code in want:
        ids = [r["ecg_id"] for r in rows if f"'{code}'" in r["scp_codes"]]
        picked |= set(rng.sample(ids, min(60, len(ids))))
    rest = [r["ecg_id"] for r in rows if r["ecg_id"] not in picked]
    picked |= set(rng.sample(rest, max(0, n - len(picked))))
    by = {r["ecg_id"]: r["filename_hr"] for r in rows}
    jobs = [(base + by[i] + e, d / (by[i] + e)) for i in sorted(picked, key=int) for e in (".hea", ".dat")]
    print(len(picked), "kayit")
    print("tamam:", many(jobs, 4))
    (d / "picked.json").write_text(json.dumps(sorted(map(int, picked))))


def ptbxlplus() -> None:
    b = "https://physionet.org/files/ptb-xl-plus/1.0.1/features/"
    print(many([(b + f, HERE / "ptbxlplus" / f) for f in ("12sl_features.csv", "feature_description.csv")], 2))


def coco() -> None:
    z = HERE / "val2017.zip"
    if get("http://images.cocodataset.org/zips/val2017.zip", z) and not (HERE / "coco" / "val2017").exists():
        with zipfile.ZipFile(z) as f:
            f.extractall(HERE / "coco")
    print("coco:", len(list((HERE / "coco" / "val2017").glob("*.jpg"))))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["list", "ecgdb", "ptbxl", "ptbxlplus", "coco"])
    ap.add_argument("--d0", type=int, default=80)
    ap.add_argument("--d2", type=int, default=80)
    ap.add_argument("--per", type=int, default=6)
    ap.add_argument("--n", type=int, default=1200)
    a = ap.parse_args()
    if a.what == "list":
        from collections import Counter

        fs = listing()
        print(len(fs), Counter(re.sub(r"^(D\d)/.*?(_p?\d+)?(\.\w+)$", r"\1 \2\3", x["name"]) for x in fs).most_common(60))
    else:
        {"ecgdb": lambda: ecgdb(a.d0, a.d2, a.per), "ptbxl": lambda: ptbxl(a.n), "ptbxlplus": ptbxlplus, "coco": coco}[a.what]()
