#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""doe.py — 实验设计官（RD-01）

为什么需要它：配方优化的钱和时间都花在"跑了不该跑的组、漏了该跑的组"上。
先设计再动手，比跑完再补一组便宜一个数量级。

子命令：
    bbd       3 因素 Box-Behnken（12 边中点 + N 中心点）
    full      全因子 2^k（k≤5）
    ccd       中心复合设计（可旋转，k≤4）
    table     把任意 runs.csv 打成 markdown 表

用法示例：
    python3 doe.py bbd --f "水胶比:0.32,0.36,0.40" --f "碱掺量%:4,6,8" --f "养护温度C:20,40,60" \
        --center 3 --out runs.csv

输出：runs.csv（含随机化后的执行顺序）＋ 设计说明（可解释给合作者/学生）
"""
import argparse
import csv
import itertools
import random
import sys


def _parse_factors(items):
    out = []
    for it in items:
        name, _, levels = it.rpartition(":")
        lv = [x.strip() for x in levels.split(",") if x.strip() != ""]
        if not name or len(lv) < 2:
            raise SystemExit(f'因素格式错："{it}"，应写成 名称:低,中,高')
        try:
            lv = [float(x) for x in lv]
        except ValueError:
            pass
        out.append((name, lv))
    return out


def bbd(factors, center=3):
    """Box-Behnken：3 因素专用，12 个边中点 + center 个中心点。"""
    if len(factors) != 3:
        raise SystemExit("bbd 只支持 3 个因素（这是它的定义，别硬凑）")
    (n1, v1), (n2, v2), (n3, v3) = factors
    lo = [v[0] for v in (v1, v2, v3)]
    mid = [v[1] if len(v) == 3 else (v[0] + v[-1]) / 2 for v in (v1, v2, v3)]
    hi = [v[-1] for v in (v1, v2, v3)]
    runs = []
    # 三对因素在边中点，第三个因素取中心
    for i, j, k in [(0, 1, 2), (0, 2, 1), (1, 2, 0)]:
        for si, sj in [(-1, -1), (-1, 1), (1, -1), (1, 1)]:
            row = list(mid)
            row[i] = hi[i] if si > 0 else lo[i]
            row[j] = hi[j] if sj > 0 else lo[j]
            row[k] = mid[k]
            runs.append(row)
    for _ in range(center):
        runs.append(list(mid))
    return runs, {"设计": "Box-Behnken", "因素数": 3, "试验数": len(runs),
                  "中心点": center, "可估计": "3 个主效应 + 3 个二阶交互 + 3 个二次项"}


def full(factors):
    if len(factors) > 5:
        raise SystemExit("全因子最多 5 因素（32 组）；再多改用部分因子")
    lv = [[v[0], v[-1]] for _, v in factors]
    runs = [list(c) for c in itertools.product(*lv)]
    return runs, {"设计": "全因子 2^k", "因素数": len(factors), "试验数": len(runs),
                  "可估计": "全部主效应与全部交互（含高阶）"}


def ccd(factors, center=5, alpha=None):
    """中心复合（可旋转）：2^k 角点 + 2k 轴点 + 中心点。"""
    k = len(factors)
    if k > 4:
        raise SystemExit("ccd 最多 4 因素")
    lo = [v[0] for _, v in factors]
    mid = [v[1] if len(v) == 3 else (v[0] + v[-1]) / 2 for _, v in factors]
    hi = [v[-1] for _, v in factors]
    a = alpha if alpha is not None else round((2 ** k) ** 0.25, 3)
    runs = []
    for signs in itertools.product([-1, 1], repeat=k):
        runs.append([mid[i] + signs[i] * (hi[i] - mid[i]) for i in range(k)])
    for i in range(k):
        for s in (-a, a):
            row = list(mid)
            row[i] = mid[i] + s * (hi[i] - mid[i])
            runs.append([round(x, 6) for x in row])
    for _ in range(center):
        runs.append(list(mid))
    return runs, {"设计": f"中心复合 CCD（α={a}）", "因素数": k, "试验数": len(runs),
                  "中心点": center, "可估计": "主效应 + 交互 + 二次项（可旋转）"}


def emit(factors, runs, meta, out, seed, shuffle):
    names = [n for n, _ in factors]
    order = list(range(len(runs)))
    if shuffle:
        random.Random(seed).shuffle(order)
    rows = []
    for seq, idx in enumerate(order, 1):
        rows.append([seq] + [runs[idx][j] for j in range(len(names))] + [""])
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["执行顺序"] + names + ["实测结果（跑完填）"])
        w.writerows(rows)
    print(f"\n{meta['设计']}｜{meta['因素数']} 因素｜{meta['试验数']} 组"
          f"（含 {meta.get('中心点', 0)} 个中心点）")
    print(f"可估计：{meta['可估计']}")
    if shuffle:
        print(f"已随机化执行顺序（seed={seed}）——随机化是为了把批次与设备漂移变成随机误差，不是可估计项")
    print()
    hdr = ["#"] + names
    print(" | ".join(hdr))
    print(" | ".join(["---"] * len(hdr)))
    for r in rows:
        print(" | ".join(str(x) for x in r[: len(hdr)]))
    print(f"\n已写入 {out}（最后一列留空，跑完填实测值）")
    print("提醒：中心点是用来估纯误差的，别省；省了就没法判断模型是否失拟。")


def main():
    ap = argparse.ArgumentParser(description="实验设计官（DOE）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, f in (("bbd", bbd), ("full", full), ("ccd", ccd)):
        p = sub.add_parser(name)
        p.add_argument("--f", action="append", required=True, help="名称:低,中,高")
        p.add_argument("--center", type=int, default=3)
        p.add_argument("--out", default="runs.csv")
        p.add_argument("--seed", type=int, default=42)
        p.add_argument("--no-shuffle", action="store_true")
        p.set_defaults(func=f)
    a = ap.parse_args()
    factors = _parse_factors(a.f)
    runs, meta = a.func(factors, center=a.center) if a.cmd != "full" else a.func(factors)
    emit(factors, runs, meta, a.out, a.seed, not a.no_shuffle)


if __name__ == "__main__":
    main()
