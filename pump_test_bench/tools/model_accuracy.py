"""诊断模型的预测精度：用当前启用的 503 诊断模型诊断正常数据，比较供油流量1-2、回油流量1-2 的采集值与预测值。

用法（在仓库根目录）：
    python -m pump_test_bench.tools.model_accuracy 25标准台性能录取数据 试验数据保存 --out 预测偏差.csv

输出每个文件、每只流量计的采集值、预测值、偏差，并按数据目录打印偏差在 0.5% / 1% / 2% 以内的个数。
"""
import argparse
from pathlib import Path

import pandas as pd


def collect(dirs):
    from pump_test_bench.app.core.data_reader import read_table
    from pump_test_bench.app.diagnosis.engine import diagnose_frame
    rows = []
    for d in dirs:
        d = Path(d)
        for f in sorted(d.rglob("*.txt")) + sorted(d.rglob("*.xlsx")):
            try:
                _, df = read_table(f)
            except ValueError:
                continue
            body = diagnose_frame(df)
            for m in body.get("models") or []:
                for r in m.get("rows") or []:
                    if r.get("expected") and r.get("measured") is not None and r.get("unit") != "Hz":
                        rows.append({"数据目录": d.name, "文件": str(f.relative_to(d)), "信号": r["column"], "单位": r.get("unit", ""),
                                     "实测": r["measured"], "预期": r["expected"]})
    out = pd.DataFrame(rows)
    if not out.empty:
        out["偏差"] = out["实测"] - out["预期"]
        out["相对偏差%"] = (out["实测"] / out["预期"] - 1) * 100
    return out


def summary(df: pd.DataFrame) -> pd.DataFrame:
    a = df["相对偏差%"].abs()
    g = df.assign(_a=a).groupby(["数据目录", "信号"])["_a"]
    return pd.DataFrame({"个数": g.size(), "≤0.5%": g.apply(lambda s: int((s <= 0.5).sum())),
                         "≤1%": g.apply(lambda s: int((s <= 1).sum())), "≤2%": g.apply(lambda s: int((s <= 2).sum())),
                         "中位数%": g.median().round(2), "最大%": g.max().round(2)})


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="诊断模型在正常数据上的预测精度")
    p.add_argument("dirs", nargs="+", help="正常数据目录")
    p.add_argument("--out", type=Path, help="逐个文件、逐个信号的结果写到这个 CSV")
    args = p.parse_args(argv)
    df = collect(args.dirs)
    if df.empty:
        raise SystemExit("没有可比较的数据")
    if args.out:
        df.to_csv(args.out, index=False, encoding="utf-8-sig")
        print(f"已写出 {args.out}")
    print(summary(df).to_string())
    t = df
    print(f"\n合计 {len(t)} 个，偏差 ≤0.5% 的 {int((t['相对偏差%'].abs() <= 0.5).sum())} 个"
          f"（{(t['相对偏差%'].abs() <= 0.5).mean() * 100:.0f}%）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
