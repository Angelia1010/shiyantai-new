"""训练 503 标准试验台诊断模型。

用法（在仓库根目录）：
    python -m pump_test_bench.tools.train_503                 # 用 config/model_503.json 中 training.dirs 的三份数据
    python -m pump_test_bench.tools.train_503 目录1 目录2 …   # 用指定的数据目录
    加 --default：写成随代码提供的默认模型（config/model_503_default.json）；否则保存为新版本（系统数据目录）。
"""
import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def main(argv=None) -> int:
    from pump_test_bench.app.diagnosis import model503 as m5
    p = argparse.ArgumentParser(description="训练 503 标准试验台诊断模型")
    p.add_argument("dirs", nargs="*", type=Path, help="训练数据目录（默认为配置中的三份数据）")
    p.add_argument("--default", action="store_true", help="写成随代码提供的默认模型")
    args = p.parse_args(argv)
    cfg = m5.load_cfg()
    dirs = args.dirs or [REPO_ROOT / d for d in cfg["training"]["dirs"]]
    for d in dirs:
        if not Path(d).is_dir():
            raise SystemExit(f"没有找到数据目录：{d}")
    model = m5.train(dirs, progress=lambda i, n: print(f"\r读取数据 {i}/{n}", end="", file=sys.stderr))
    print(file=sys.stderr)
    st = model["data_stats"]
    print(f"数据文件 {st['files']} 个：重复 {st['duplicates']} 个（内容相同，只算一次），读不出 {st['unreadable']} 个，"
          f"不合格 {st['rejected']} 个 {st['reasons'] or ''}；合格样本 {model['samples']} 个")
    for col, m in model["outputs"].items():
        print(f"{col}：结构 {' + '.join(m['terms'])}，交叉验证误差 {m['sigma'] * 100:.2f}%，"
              f"逐个样本留出误差 {m['sigma_loo'] * 100:.2f}%")
    if args.default:
        model["version"] = 0
        model["data_dirs"] = [Path(d).name if Path(d).is_absolute() and REPO_ROOT in Path(d).parents else str(d)
                              for d in model["data_dirs"]]
        m5.DEFAULT_MODEL.write_text(json.dumps(model, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"已写出 {m5.DEFAULT_MODEL}")
    else:
        m5.save(model)
        print(f"已保存为 v{model['version']} 并启用")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
