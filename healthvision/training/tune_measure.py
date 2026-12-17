"""Dalga siniri esiklerini PTB-XL'in cift kimliklerinde ayarla, tek kimliklerde dogrula."""

from __future__ import annotations

import itertools
import json
from concurrent.futures import ProcessPoolExecutor

import numpy as np
from eval_measure import DS, load, montage, one, reference, report


def trial(a):
    i, grid = a
    from healthvision.ecg import measure as M

    s, out = load(i), []
    for g in grid:
        M.TH.update(g)
        m = M.measure(*montage(s, False))
        out.append((m.pr_ms, m.qrs_ms, m.qt_ms))
    return i, out


if __name__ == "__main__":
    ids = json.loads((DS / "ptbxl" / "picked.json").read_text())
    tune, ref = [i for i in ids if i % 2 == 0], reference()
    grid = [dict(on=a, off=b, t_pct=c, p=p, t_add=0.0) for a, b, c, p in itertools.product((0.03, 0.045, 0.06), (0.03, 0.05, 0.07), (70, 90), (0.2, 0.28))]
    with ProcessPoolExecutor(9) as ex:
        res = list(ex.map(trial, [(i, grid) for i in tune], chunksize=8))
    best = []
    for k, g in enumerate(grid):
        e = [[], [], []]
        for i, o in res:
            for j, p in enumerate(("pr", "qrs", "qt")):
                t, v = ref[i][p], o[k][j]
                if t and v:
                    e[j].append(v - t)
        best.append((g, [(round(float(np.median(x)), 1), round(float(np.median(np.abs(np.array(x) - np.median(x)))), 1), len(x)) for x in e],
                     float(np.median(np.abs(e[0])) + np.median(np.abs(e[1])) + np.median(np.abs(np.array(e[2]) - np.median(e[2]))))))
    for g, e, sc in sorted(best, key=lambda t: t[2])[:8]:
        print(round(sc, 1), g, "PR/QRS/QT (yanlilik, MAD, n):", e)
