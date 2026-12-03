"""验证“换被试件”的完整流程：已知被试件 A 的台架与模型，新被试件 B 的数据逐个到来。

步骤（在临时数据库中进行，不影响正式数据）：
1. 用被试件 A 的正常数据建立标准实验台数据拟合模型与 A 的模型（只用 A：模拟“B 到来之前”的状态）；
2. 把 B 的数据按采集时间逐个走一遍服务里同样的流程（识别被试件 → 诊断 → 样本入库 → 自动建模）：
   统计学习期的误报、何时自动建立 B 的模型；
3. B 的模型启用后，在 B 的数据上注入典型故障，统计检出与定位；同时统计无故障时的误报；
   过程中标准实验台数据拟合模型的候选版本（加入了 B 的数据、流量范围更大）按操作人员确认处理。

用法：
    python -m pump_test_bench.tools.validate_adaptive --a 标准台性能录取数据 --b 试验数据保存
"""
import argparse
import os
import sys
import tempfile
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd


def _setup_db() -> Path:
    tmp = Path(tempfile.mkdtemp())
    os.environ["DB_PATH"] = str(tmp / "validate.db")
    os.environ.setdefault("SECRET_KEY", "validate")
    os.environ.setdefault("ADMIN_PASSWORD", "validate")
    from shared.config import get_settings
    get_settings.cache_clear()
    from pump_test_bench.app.adaptive import config as acfg_mod, store
    store._seed.__defaults__ = (tmp / "none.json",)   # 从空库开始
    store.reset_cache()
    return tmp


def _files(directory: Path):
    from pump_test_bench.app.core.data_reader import TABLE_SUFFIXES
    return sorted(p for p in directory.rglob("*") if p.is_file() and p.suffix.lower() in TABLE_SUFFIXES)


def _start_time(df: pd.DataFrame) -> float:
    from pump_test_bench.app.core.table_parser import parse_time
    t = parse_time(str(df["时间"].iloc[0])) if "时间" in df.columns and len(df) else None
    return t if t is not None else 0.0


def _decisive(body):
    return [c["name"] for c in body.get("causes") or [] if c["severity"] in ("warning", "abnormal")]


FAULTS = [   # （名称、注入函数、参数、首要原因应包含的文字、需要的诊断流量计）
    ("被试泵出力下降 4%", "pump_wear", {"ratio": 0.04}, "被试泵出力低于预期", "R"),
    ("被试泵出力下降 8%", "pump_wear", {"ratio": 0.08}, "被试泵出力低于预期", "R"),
    ("回油流量计偏低 3%", "k_factor", {"col": "R", "ratio": -0.03}, "回油流量", "R"),
    ("供油流量计偏高 3%", "k_factor", {"col": "S", "ratio": 0.03}, "供油流量", "SR"),
    ("供回油之间泄漏 3%", "leak", {"ratio": 0.03}, "泄漏", "SR"),
    ("两只流量计同时偏低 4%", "k_factor_many", {"names": "SR", "ratio": -0.04}, "两只流量计同时", "SR"),
    ("回油管路阻力增大 +0.012MPa", "return_resistance", {"dp": 0.012}, "回油管路阻力", "R"),
    ("P6 传感器零漂 −0.012MPa", "pressure_offset", {"col": "P6", "offset": -0.012}, "P6定压压力", "R"),
    ("回油温度传感器 +5℃", "temp_offset", {"col": "T_RETURN", "offset": 5.0}, "温升异常", "R"),
]


def _inject(df: pd.DataFrame, fn_name: str, kw: dict, supply: str, ret: str) -> pd.DataFrame:
    from pump_test_bench.tools import generate_fault_data as gen
    fn = getattr(gen, fn_name)
    kw = dict(kw)
    names = {"R": ret, "S": supply, "P6": gen.P6, "P5": gen.P5, "T_RETURN": gen.T_RETURN, "T_SUPPLY": gen.T_SUPPLY}
    if "col" in kw:
        kw["col"] = names[kw["col"]]
    if "names" in kw:
        kw["names"] = [names[k] for k in kw["names"]]
    old = (gen.SUPPLY, gen.RETURN, list(gen.FLOWS))
    gen.SUPPLY, gen.RETURN, gen.FLOWS[:] = supply, ret, [supply, ret]
    try:
        cols_needed = [supply, ret, gen.MASS, gen.P1, gen.P5, gen.P6, gen.P9, gen.T_SUPPLY, gen.T_RETURN]
        cols = {c: pd.to_numeric(df[c], errors="coerce").to_numpy(dtype=float) for c in cols_needed if c in df.columns}
        t = np.arange(len(df)) / 100
        out = df.copy()
        for c, v in fn(cols, gen.profile("const", t, 0.0), np.random.default_rng(0), **kw).items():
            out[c] = np.round(v, 3)
        return out
    finally:
        gen.SUPPLY, gen.RETURN = old[0], old[1]
        gen.FLOWS[:] = old[2]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--a", required=True, help="已知被试件 A 的正常数据目录")
    ap.add_argument("--b", required=True, help="新被试件 B 的数据目录")
    ap.add_argument("--faults", action="store_true", help="同时做故障注入统计（较慢）")
    ap.add_argument("--every", type=int, default=2, help="故障注入每隔几个文件做一次（默认 2，1 = 全部文件）")
    args = ap.parse_args(argv)
    _setup_db()
    from pump_test_bench.app.adaptive import learning, store
    from pump_test_bench.app.core.data_reader import read_table
    from pump_test_bench.app.diagnosis.engine import diagnose_frame
    from pump_test_bench.app.diagnosis.runner import diagnose_and_learn
    from pump_test_bench.app.db import tasks as repo
    repo.init_db()

    # 1) 只有 A
    a_dir, b_dir = Path(args.a), Path(args.b)
    sp_a = store.create_specimen("sp_a", a_dir.name, directories=[a_dir.name])
    r = learning.import_files(sp_a["id"], _files(a_dir), trusted=True, build=False)
    learning.build_bench_model("import")
    learning.maybe_build_specimen(sp_a["id"])
    bench = store.active_model("bench")
    print(f"1) 只用 {a_dir.name} 建立：标准实验台数据拟合模型 v{bench['version']}（{bench['model']['samples']} 条样本，"
          f"流量 {bench['model']['ranges']['flow'][0]:.0f}–{bench['model']['ranges']['flow'][1]:.0f} L/h），"
          f"{a_dir.name} 状态 {store.get_specimen('sp_a')['state']}")

    # 2) B 的数据逐个到来
    frames = []
    for path in _files(b_dir):
        try:
            _, df = read_table(path)
        except ValueError:
            continue
        frames.append((_start_time(df), path, df))
    frames.sort(key=lambda x: x[0])
    print(f"\n2) {b_dir.name} 的 {len(frames)} 个文件按采集时间逐个诊断（目录名没有档案 → 自动建档、学习）：")
    learning_results, ready_at = Counter(), None
    learning_findings = Counter()
    for i, (_, path, df) in enumerate(frames, 1):
        task = {"task_id": f"t{i}", "path": str(path.parent), "file_name": path.name, "mode": "file"}
        body = diagnose_and_learn(task, df)
        sp = (body.get("specimen") or {}).get("specimen") or {}
        phase = "学习期" if (body.get("specimen") or {}).get("specimen_model") is None else "已启用"
        if phase == "学习期":
            learning_results[body["result"]] += 1
            for c in _decisive(body):
                learning_findings[c] += 1
        for e in (body.get("learning") or {}).get("events", []):
            print(f"   第 {i} 个文件（{path.name}）后：{e}")
            if "标准实验台数据拟合模型候选版本" in e:   # 模拟操作人员在页面上确认标准实验台数据拟合模型的新版本
                cand = next(m for m in store.list_models("bench") if m["status"] == "candidate")
                store.activate_model(cand["id"])
                print(f"      （操作人员确认，标准实验台数据拟合模型 v{cand['version']} 启用）")
            if "已自动建立并启用" in e and ready_at is None:
                ready_at = i
    print(f"   学习期诊断结论：{dict(learning_results)}；预警/异常原因：{dict(learning_findings) or '无'}")
    sp_b = next(s for s in store.list_specimens() if s["name"] == b_dir.name)
    print(f"   {b_dir.name} 状态：{sp_b['state']}" + (f"（第 {ready_at} 个文件后启用）" if ready_at else ""))

    def evaluate(title: str):
        print(f"\n{title}")
        clean, hits, clean_causes, skipped = Counter(), {}, Counter(), set()
        for k, (_, path, df) in enumerate(frames):
            body = diagnose_frame(df, specimen=sp_b["id"])
            clean[body["result"]] += 1
            for c in _decisive(body):
                clean_causes[c] += 1
            if body["result"] in ("inconclusive",) or k % args.every or not args.faults:
                continue
            # 只用 9 个诊断信号：某只诊断流量计全程没有读数时，不参与诊断，需要它的故障不适用
            meters = {m["group"]: m["column"] for m in body["loops"][0]["meters"]} if body["loops"] else {}
            have = ("S" if "供油" in meters else "") + ("R" if "回油" in meters else "")
            supply, ret = meters.get("供油", "供油流量1-2"), meters.get("回油", "回油流量1-2")
            for name, fn, kw, expect, needs in FAULTS:
                if not set(needs) <= set(have):
                    skipped.add(name)
                    continue
                fb = diagnose_frame(_inject(df, fn, kw, supply, ret), specimen=sp_b["id"])
                causes = _decisive(fb)
                h = hits.setdefault(name, Counter())
                h["n"] += 1
                h["detected"] += bool(causes)
                ok = bool(causes) and expect in causes[0]
                h["located"] += ok
                if causes and not ok:
                    h["首要原因：" + causes[0]] += 1
        print(f"   无故障：{dict(clean)}；预警/异常原因：{dict(clean_causes) or '无'}")
        for name, h in hits.items():
            wrong = sorted(((v, key[5:]) for key, v in h.items() if key.startswith("首要原因：")), reverse=True)[:2]
            print(f"   {name}：检出 {h['detected']}/{h['n']}，首要原因正确 {h['located']}/{h['n']}"
                  + (f"（其余首要原因：{'、'.join(f'{c} {v}' for v, c in wrong)}）" if wrong else ""))
        for name in sorted(skipped - set(hits)):
            print(f"   {name}：不适用（该被试件的数据中只有一只诊断流量计有读数）")

    bench = store.active_model("bench")
    evaluate(f"3) {b_dir.name} 模型启用后（标准实验台数据拟合模型 v{bench['version']}，{bench['model']['samples']} 条样本，"
             f"流量 {bench['model']['ranges']['flow'][0]:.0f}–{bench['model']['ranges']['flow'][1]:.0f} L/h）：")
    return 0


if __name__ == "__main__":
    sys.exit(main())
