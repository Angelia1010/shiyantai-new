"""导入已有的正常数据、建立两层模型（标准实验台数据拟合模型 + 各被试件模型）。

用法：
    # 把目录作为某个被试件的正常数据导入当前数据库（服务的 DB_PATH），并自动建模
    python -m pump_test_bench.tools.adaptive_build --specimen 标准台性能录取数据=标准台性能录取数据 --trusted

    # 重新生成随代码提供的默认状态（config/adaptive_default.json）：两个被试件的样本与模型
    python -m pump_test_bench.tools.adaptive_build --default \\
        --specimen 标准台性能录取数据=标准台性能录取数据 --specimen 试验数据保存=试验数据保存

--specimen 名称=目录：名称同时登记为该被试件对应的数据目录名（以后这个目录里的数据自动识别为该被试件）。
--trusted：确认这些都是正常数据，直接作为健康样本；不加时逐个诊断，诊断正常的才作为健康样本
（需要已有标准实验台数据拟合模型）。
"""
import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path


def _files(directory: Path):
    from pump_test_bench.app.core.data_reader import TABLE_SUFFIXES
    return sorted(p for p in directory.rglob("*") if p.is_file() and p.suffix.lower() in TABLE_SUFFIXES)


def _specimen_id(name: str) -> str:
    return "sp_" + hashlib.md5(name.encode("utf-8")).hexdigest()[:8]


def run(pairs, trusted: bool, activate: bool = False) -> None:
    """先导入全部被试件的数据，再建标准实验台数据拟合模型（用全部被试件），最后建各被试件模型。
    activate：标准实验台数据拟合模型已存在时新版本直接启用（生成默认状态时）；否则作为候选版本等确认。"""
    from pump_test_bench.app.adaptive import learning, store
    from pump_test_bench.app.diagnosis.engine import diagnose_frame
    store.init_db()
    for name, directory in pairs:
        sp = next((s for s in store.list_specimens() if s["name"] == name), None)
        if sp is None:
            sp = store.create_specimen(_specimen_id(name), name, directories=[name], note=f"由 {directory} 导入")
        files = _files(directory)
        print(f"[{name}] 导入 {len(files)} 个文件 …")
        r = learning.import_files(sp["id"], files, trusted,
                                  diagnose=lambda df, sid: diagnose_frame(df, specimen=sid), build=False)
        print(f"  样本 {r['samples']} 条；跳过 {len(r['skipped'])} 个文件")
        for s in r["skipped"]:
            print("   -", s)
        for e in r["events"]:
            print("  *", e)
    row, notes = learning.build_bench_model("import")
    if row is None:
        print("标准实验台数据拟合模型未建立：", "；".join(notes))
    elif row["status"] == "candidate":
        if activate:
            store.activate_model(row["id"])
            print(f"标准实验台数据拟合模型 v{row['version']} 已启用")
        else:
            print(f"标准实验台数据拟合模型候选版本 v{row['version']} 已建立，请在“诊断模型”中对比后确认")
    else:
        print(f"标准实验台数据拟合模型 v{row['version']} 已建立并启用")
    # 标准实验台数据拟合模型建好以后，学习中的被试件再检查一次（标准实验台数据拟合模型是被试件模型的前提）
    for sp in store.list_specimens():
        for e in learning.maybe_build_specimen(sp["id"]):
            print("  *", e)
    bench = store.active_model("bench")
    if bench:
        print(f"标准实验台数据拟合模型 v{bench['version']}：样本 {bench['model']['samples']} 条，被试件 {bench['model']['specimens']}")
        for o in bench["summary"]["outputs"]:
            unit = "%" if o["relative"] else " MPa"
            k = 100 if o["relative"] else 1
            print(f"  {o['column']}：{o['structure']}，误差 {o['error'] * k:.3g}{unit}，安装偏差离散 {o['tau'] * k:.3g}{unit}")
    for sp in store.list_specimens():
        m = store.active_model("specimen", sp["id"])
        cov = learning.coverage(learning.specimen_samples(sp), learning.load_adaptive_config())
        if m:
            f = m["summary"]["flow"]
            print(f"被试件 {sp['name']}：{sp['state']}，v{m['version']}，每转流量 {f['structure']}，误差 {f['error'] * 100:.2f}%"
                  + (f"；温升误差 {m['summary']['rise']['error']:.2f} ℃（{'启用' if m['summary']['rise']['enabled'] else '不启用'}）"
                     if m["summary"].get("rise") else ""))
        else:
            print(f"被试件 {sp['name']}：{sp['state']}，还缺 {'；'.join(cov['missing']) or '—'}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--specimen", action="append", default=[], help="名称=数据目录，可重复")
    ap.add_argument("--trusted", action="store_true", help="这些都是正常数据，直接作为健康样本")
    ap.add_argument("--default", action="store_true", help="在临时数据库中建立，并写入 config/adaptive_default.json")
    args = ap.parse_args(argv)
    pairs = []
    for item in args.specimen:
        if "=" not in item:
            ap.error("--specimen 的格式是 名称=目录")
        name, directory = item.split("=", 1)
        if not Path(directory).is_dir():
            ap.error(f"目录不存在：{directory}")
        pairs.append((name.strip(), Path(directory)))
    if not pairs:
        ap.error("至少给出一个 --specimen")
    if args.default:
        tmp = Path(tempfile.mkdtemp()) / "adaptive.db"
        os.environ["DB_PATH"] = str(tmp)
        os.environ.setdefault("SECRET_KEY", "adaptive-build")
        os.environ.setdefault("ADMIN_PASSWORD", "adaptive-build")
        from shared.config import get_settings
        get_settings.cache_clear()
        from pump_test_bench.app.adaptive import config as acfg_mod, store
        default = acfg_mod.DEFAULT_STATE
        acfg_mod.DEFAULT_STATE = Path(tmp.parent / "none.json")   # 从空库开始
        store._seed.__defaults__ = (acfg_mod.DEFAULT_STATE,)
        run(pairs, trusted=True, activate=True)
        with store.connect() as conn:
            state = store.export_state(conn)
        default.write_text(json.dumps(state, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(f"已写入 {default}（{default.stat().st_size // 1024} KB）")
    else:
        run(pairs, args.trusted)
    return 0


if __name__ == "__main__":
    sys.exit(main())
