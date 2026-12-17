"""ECGFounder'i KAGIT DUZENINDE (3x4 + II) kalibre et: girdi secimi + sinif basina esik.

Esik ve girdi PTB-XL'in cift kimliklerinde secilir, duyarlilik / ozgulluk tek kimliklerde raporlanir.
ECGFounder PTB-XL ile egitilmemistir (dis dogrulama).
"""

from __future__ import annotations

import ast
import csv
import json
import sys

import numpy as np
from eval_measure import DS, LEADS, load, montage

from healthvision.ecg import classify as C
from healthvision.ecg.measure import _band


def auc(y: np.ndarray, s: np.ndarray) -> float:
    from scipy.stats import rankdata

    r, n1 = rankdata(s), int(y.sum())
    n0 = len(y) - n1
    return float((r[y].sum() - n1 * (n1 + 1) / 2) / (n1 * n0)) if n1 and n0 else float("nan")


if __name__ == "__main__":
    ids = json.loads((DS / "ptbxl" / "picked.json").read_text())
    scp = {int(r["ecg_id"]): ast.literal_eval(r["scp_codes"]) for r in csv.DictReader(open(DS / "ptbxl" / "ptbxl_database.csv", encoding="utf-8"))}
    clf = C.Classifier(sys.argv[1] if len(sys.argv) > 1 else "cuda")
    cache = DS / "clf_probs.npz"
    if cache.exists():
        P = dict(np.load(cache))
    else:
        inp = {k: [] for k in ("full12", "naive", "beats", "rhythm")}
        for n, i in enumerate(ids):
            s = load(i)
            rows, segs = montage(s, False)
            inp["full12"].append(C._prep(_band(s, 0.5, 40)))
            naive = np.zeros((12, 5000), np.float32)
            for g in segs:
                if not g.rhythm:
                    naive[LEADS.index(g.lead), int(g.start * 500):int(g.end * 500)] = rows[g.row, int(g.start * 500):int(g.end * 500)]
            inp["naive"].append(C._prep(naive))
            b = C.beats_input(rows, segs)
            inp["beats"].append(b if b is not None else np.zeros((12, 5000), np.float32))
            inp["rhythm"].append(C.rhythm_input(rows, segs)[0])
        P = {k: np.concatenate([clf.predict(np.stack(v[j:j + 8])) for j in range(0, len(v), 8)]) for k, v in inp.items()}
        np.savez(cache, **P)
    ids_a = np.array(ids)
    tune, test = ids_a % 2 == 0, ids_a % 2 == 1
    out = {}
    print(f"{'sinif':6s} {'n':>4s} | AUC: tam12  naif  atim  ritim | secim  esik   duyarlilik ozgulluk (test)")
    for k, (_, _, codes, _) in C.FINDINGS.items():
        # PTB-XL'de ritim kodlarinin olasiligi 0 yazilir (= var); morfolojide >= 50 kesin say, 0-50 arasi haric tut
        y = np.array([any(c in scp[i] and (scp[i][c] >= 50 or scp[i][c] == 0) for c in codes) for i in ids])
        amb = np.array([any(c in scp[i] for c in codes) for i in ids]) & ~y
        sc = {m: np.array([clf.score(k, p) for p in P[m]]) for m in P}
        a = {m: auc(y[~amb], sc[m][~amb]) for m in sc}
        ta = {m: auc(y[tune & ~amb], sc[m][tune & ~amb]) for m in ("beats", "rhythm")}
        src = max(ta, key=ta.get)
        if C.FINDINGS[k][3] == "rhythm" and ta["beats"] - ta["rhythm"] < 0.03:
            src = "rhythm"  # ritim bulgusu, fark anlamli degilse kesintisiz seritten okunur
        neg, s = sc[src][tune & ~y & ~amb], sc[src]
        thr = float(np.quantile(neg, 0.97))  # ozgulluk oncelikli: yanlis alarm az olsun
        t = test & ~amb
        sens, spec = float((s[t & y] >= thr).mean()) if (t & y).any() else 0.0, float((s[t & ~y] < thr).mean())
        npos = int((t & y).sum())
        ok = npos >= 15 and a[src] >= 0.88 and sens >= 0.45 and spec >= 0.93
        out[k] = {"enabled": bool(ok), "source": src, "threshold": round(thr, 4), "auc": round(a[src], 3), "sens": round(sens, 3), "spec": round(spec, 3),
                  "test_pos": npos, "test_neg": int((t & ~y).sum())}
        print(f"{k:6s} {int(y.sum()):4d} | {a['full12']:.3f} {a['naive']:.3f} {a['beats']:.3f} {a['rhythm']:.3f} | {src:6s} {thr:.3f}  {sens:.2f}  {spec:.3f}  n+={npos}  {'ACIK' if ok else 'kapali'}")
    # Naif montajin sahte alarm orani: ayni esikle (tam 12 derivasyona gore) negatiflerde kac kez oter?
    for k in ("ASMI", "IMI", "LVH"):
        full, nv = np.array([clf.score(k, p) for p in P["full12"]]), np.array([clf.score(k, p) for p in P["naive"]])
        y = np.array([any(c in scp[i] for c in C.FINDINGS[k][2]) for i in ids])
        th = np.quantile(full[~y], 0.97)
        print(f"naif montaj yanlis alarm {k}: tam12 %3.0 -> naif %{100 * (nv[~y] >= th).mean():.1f}")
    C.THRESHOLDS.write_text(json.dumps(out, indent=1), encoding="utf-8")

    # Kural tabanli bulgular (ayni montaj, test yarisi)
    from healthvision.ecg.measure import measure
    from healthvision.ecg.pipeline import rule_findings

    R = {i: {f["key"] for f in rule_findings(measure(*montage(load(i), False)))} for i in ids_a[test]}
    for rule, codes in (("LONG_PR", ["1AVB"]), ("LONG_QTC", ["LNGQT"]), ("VOLT", ["LVH"]), ("TACHY", ["STACH"]), ("BRADY", ["SBRAD"]), ("IRREG", ["AFIB"]),
                        ("WIDE_QRS", ["CRBBB", "CLBBB", "IVCD"]), ("EARLY", ["PVC", "PAC", "BIGU"])):
        pos = [i for i in R if any(c in scp[i] for c in codes)]
        neg = [i for i in R if i not in set(pos)]
        print(f"kural {rule:9s} duyarlilik {np.mean([rule in R[i] for i in pos]):.2f} (n={len(pos)})  ozgulluk {np.mean([rule not in R[i] for i in neg]):.3f}")
    # "Normal" etiketli EKG'lerde ST uyarisi ne siklikta cikar?
    nrm = [i for i in R if scp[i].get("NORM", 0) >= 80]
    print("NORM EKG'de ST_UP yanlis alarm:", round(float(np.mean([any(k.startswith("ST_UP") for k in R[i]) for i in nrm])), 3), " ST_DOWN:",
          round(float(np.mean([any(k.startswith("ST_DOWN") for k in R[i]) for i in nrm])), 3), "n=", len(nrm))