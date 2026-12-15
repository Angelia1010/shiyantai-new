"""诊断（标准试验台诊断模型）：在真实的正常数据上注入故障，检验检出、定位与原因。"""
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from pump_test_bench.app.diagnosis import faults
from pump_test_bench.app.diagnosis.baseline import load_baseline
from pump_test_bench.app.diagnosis.config import load_config
from pump_test_bench.app.diagnosis.engine import diagnose_frame
from pump_test_bench.tools import generate_fault_data as gen

HEALTHY = Path(__file__).resolve().parents[2] / "标准台性能录取数据" / "标准台性能录取数据"
REAL = HEALTHY / "36-38摄氏度" / "S4975-P0.15.txt"
S, R = gen.SUPPLY, gen.RETURN
COLUMNS = gen.FLOWS + [gen.MASS, gen.P1, gen.P5, gen.P6, gen.P9, gen.T_SUPPLY, gen.T_RETURN]
GEAR = "齿轮流量计"


@lru_cache(maxsize=8)
def _read(path: Path) -> pd.DataFrame:
    from pump_test_bench.app.core.data_reader import read_table
    return read_table(path)[1]


def healthy_frame(file: str = "36-38摄氏度/S4975-P0.15.txt", seed: int = 0) -> pd.DataFrame:
    """一个真实的正常数据文件（副本）。"""
    return _read(HEALTHY / file).copy()


def _real():
    return healthy_frame()


def _inject(df, fn, prof="const", at=0.4, **kw):
    """按 tools/generate_fault_data 的故障模型注入。"""
    t = np.arange(len(df)) / 100
    cols = {c: pd.to_numeric(df[c]).to_numpy(dtype=float) for c in COLUMNS}
    out = df.copy()
    for c, v in fn(cols, gen.profile(prof, t, at), np.random.default_rng(0), **kw).items():
        out[c] = np.round(v, 3)
    return out


def diagnose(df, **kw):
    return diagnose_frame(df, baseline=load_baseline(), **kw)


def decisive(body):
    return [f for f in body["findings"] if f["severity"] in ("warning", "abnormal")]


def names(body):
    return [c["name"] for c in body["causes"]]


# ---------------------------------------------------------------- 正常数据
def test_healthy_file_is_normal():
    body = diagnose(_real())
    assert body["result"] == "normal", decisive(body)
    assert body["segment"]["found"] and body["segment"]["duration_s"] > 25
    assert body["condition"]["电传"] == 2000 and body["condition"]["P1"] == pytest.approx(0.15, abs=0.005)
    rows = {r["column"]: r for r in body["models"][0]["rows"]}
    assert set(rows) == {S, R} and all(abs(r["residual"]) < 0.01 for r in rows.values())
    assert body["models_used"][0]["model"].startswith("标准试验台诊断模型")
    # 没有燃油密度列：按 回油质量流量 ÷ 齿轮流量计 计算，并在报告中注明
    assert any(f["title"] == "油液密度按质量流量计算" for f in body["findings"])


def test_all_healthy_files_are_normal():
    from pump_test_bench.tests.conftest import REPO_ROOT
    results = {}
    for f in sorted((REPO_ROOT / "25标准台性能录取数据").rglob("S*.txt"))[::4]:
        results[f.name] = diagnose(_read(f).copy())["result"]
    assert set(results.values()) == {"normal"}, results


def test_report_curves_for_result_page():
    """结果页画图用的信号曲线：两只流量计有预测值与正常范围；注入故障的流量计跑出范围。"""
    body = diagnose(_real())
    curves = body["curves"]
    n = len(curves["time"])
    assert 30 <= n <= 300 and curves["segment"] is not None
    by_key = {s["key"]: s for s in curves["signals"]}
    assert {"supply_flow", "return_flow", "gear_flow", "return_mass_flow", "outlet_pressure"} <= set(by_key)
    for key in ("supply_flow", "return_flow"):
        s = by_key[key]
        assert len(s["values"]) == len(s["expected"]) == len(s["band_low"]) == n
        inside = [lo <= v <= hi for v, lo, hi in zip(s["values"], s["band_low"], s["band_high"]) if None not in (v, lo, hi)]
        assert sum(inside) / len(inside) > 0.9, key
    assert "expected" not in by_key["gear_flow"]   # 输入信号没有预测值
    bad = {s["key"]: s for s in diagnose(_inject(_real(), gen.k_factor, col=R, ratio=-0.05))["curves"]["signals"]}
    assert bad["return_flow"]["values"][-1] < bad["return_flow"]["band_low"][-1]


# ---------------------------------------------------------------- 流量计
@pytest.mark.parametrize("col,ratio,result,name", [
    (S, -0.02, "warning", "供油流量1-2 计量偏差（偏低）"),
    (S, 0.04, "abnormal", "供油流量1-2 计量偏差（偏高）"),
    (R, 0.04, "abnormal", "回油流量1-2 计量偏差（偏高）"),
])
def test_one_meter_bias_is_located(col, ratio, result, name):
    body = diagnose(_inject(_real(), gen.k_factor, col=col, ratio=ratio))
    assert body["result"] == result and names(body) == [name]
    assert "与预测一致" in body["causes"][0]["explanation"]


def test_reference_or_both_meters():
    """两只表同向偏离预测：参照流量计（齿轮流量计）偏差或两只表同时偏差。"""
    gear = _real()
    gear[GEAR] = pd.to_numeric(gear[GEAR]) * 1.03
    assert names(diagnose(gear)) == ["参照流量计偏差或两只流量计同时偏低"]
    both = diagnose(_inject(_real(), gen.k_factor_many, names=[S, R], ratio=0.04))
    assert names(both) == ["参照流量计偏差或两只流量计同时偏高"]


def test_mid_test_step_is_reported():
    body = diagnose(_inject(_real(), gen.k_factor, "step", 0.5, col=R, ratio=-0.05))
    assert body["result"] in ("warning", "abnormal") and R in body["causes"][0]["name"]


def test_scheme_mode_and_versions():
    bad = _inject(_real(), gen.k_factor, col=S, ratio=0.04)
    ref = diagnose(bad, scheme={"model": {"mode": "reference"}})
    assert ref["result"] == "normal" and any(f.get("reference_only") for f in ref["findings"])
    off = diagnose(bad, scheme={"model": {"mode": "off"}})
    assert off["result"] == "normal" and off["models_used"][0]["mode"] == "关闭"
    missing = diagnose(_real(), scheme={"model": {"version": 99}})
    assert missing["result"] == "inconclusive" and "v99 不存在" in missing["models_used"][0]["note"]
    loose = diagnose(_inject(_real(), gen.k_factor, col=S, ratio=-0.02), scheme={"model": {"sigma_warn": 20, "sigma_alarm": 20}})
    assert loose["result"] == "normal"


def test_sensor_faults_are_excluded_from_comparison():
    frozen = diagnose(_inject(_real(), gen.freeze, "step", col=R))
    assert names(frozen) == ["回油流量1-2 流量计读数冻结"]
    dropout = diagnose(_inject(_real(), gen.drop_zero, "step", 0.5, col=S))
    assert names(dropout) == ["供油流量1-2 流量计信号中断"] and dropout["segment"]["duration_s"] > 25
    broken = diagnose(_inject(_real(), gen.temp_open, "step", 0.3, col=gen.T_SUPPLY))
    assert names(broken)[0] == "供油温度1-2 温度传感器故障"


def test_noise_and_spikes_are_warnings():
    noisy = diagnose(_inject(_real(), gen.emi_noise, col=R, ratio=0.04))
    assert noisy["result"] == "warning" and names(noisy) == ["回油流量1-2 读数波动过大"]
    spiky = diagnose(_inject(_real(), gen.pulse_loss, col=S, ratio=0.01))
    assert spiky["result"] == "warning" and names(spiky) == ["供油流量1-2 读数毛刺"]


# ---------------------------------------------------------------- 无法判定
def test_no_flow_is_inconclusive_and_missing_columns_are_errors():
    df = _real()
    for col in ("供油流量1-1", "供油流量1-2", "回油流量1-1", "回油流量1-2", GEAR, gen.MASS):
        df[col] = 0.0
    body = diagnose(df)
    assert body["result"] == "inconclusive" and body["summary"] == "无法判定：没有流量"
    with pytest.raises(ValueError, match="流量计列"):
        diagnose(_real().drop(columns=[S, R]))


def test_missing_reference_is_inconclusive():
    body = diagnose(_real().drop(columns=[GEAR]))
    assert body["result"] == "inconclusive"
    assert any("缺少输入" in f["detail"] for f in body["findings"])


def test_no_steady_segment_is_inconclusive():
    """工况来回调整（流量每 3 秒在 ±3% 之间切换）：找不到稳定段，没有明确故障 → 无法判定。"""
    df = _real()
    t = np.arange(len(df)) / 100
    k = np.where((t // 3) % 2 == 0, 1.03, 0.97)
    for c in gen.FLOWS + [gen.MASS, GEAR]:
        df[c] = pd.to_numeric(df[c]) * k
    body = diagnose(df)
    assert not body["segment"]["found"]
    assert body["result"] == "inconclusive" and body["summary"] == "无法判定：没有稳定工况"


# ---------------------------------------------------------------- 训练
def test_training_counts_identical_files_once(tmp_path):
    """内容相同的数据文件只算一次；带燃油密度列的那份优先；结构按交叉验证选择。"""
    from pump_test_bench.app.diagnosis import model503 as m5
    from pump_test_bench.tests.conftest import REPO_ROOT
    a = REPO_ROOT / "标准台性能录取数据" / "标准台性能录取数据" / "36-38摄氏度"
    c = REPO_ROOT / "25标准台性能录取数据" / "36-38摄氏度"
    model = m5.train([a, c])
    st = model["data_stats"]
    assert st["files"] == 30 and st["duplicates"] == 15 and model["samples"] == 15
    assert not model["density_derived"] and all(f.startswith("36-38摄氏度/") for f in model["sample_files"])
    for col, m in model["outputs"].items():
        assert m["terms"][0] == "q" and m["sigma"] < 0.01, col
    info = m5.describe(model)
    assert [o["column"] for o in info["outputs"]] == [S, R] and len(info["inputs"]) == 9


def test_default_model_accuracy():
    from pump_test_bench.app.diagnosis import model503 as m5
    m = json_copy(m5.versions()[-1])
    assert m["builtin"] and m["samples"] >= 50
    assert m["outputs"][S]["sigma"] < 0.005 and m["outputs"][R]["sigma"] < 0.01


# ---------------------------------------------------------------- 历史与扩展
def test_consistent_long_term_drift_becomes_warning():
    from pump_test_bench.app.diagnosis.history import analyze_history, apply_history
    cfg = load_config()
    reports = [diagnose(faults.drift(_real(), S, -0.0013 * i), cfg=cfg) for i in range(12)]
    current = reports[-1]
    assert current["result"] == "normal"
    hist = analyze_history(current, reports[:-1], cfg)
    assert [(f["category"], f["severity"], f["target"]) for f in hist["findings"]] == [("drift", "warning", S)]
    apply_history(current, hist)
    assert current["result"] == "warning" and "长期漂移" in current["causes"][0]["name"]


def test_diagnosis_plugins_extend_without_engine_changes():
    """扩展插件：分析器的发现参与结论与原因；推理器（如大模型智能体）给出独立意见；插件出错不影响诊断。"""
    from pump_test_bench.app.core.report import build_report, render_docx
    from pump_test_bench.app.diagnosis import plugins
    from pump_test_bench.app.diagnosis.checks import WARNING, finding

    class VibrationCheck(plugins.Analyzer):
        name, label = "test_vibration", "振动检查（测试）"

        def analyze(self, ctx):
            means = ctx.segment_means()
            assert "电传实际转速" in means  # 插件能拿到稳定段数据
            return [finding("vibration", WARNING, "振动偏大", "振动传感器1-1 偏大（测试）", "振动传感器1-1", "振动传感器1-1")]

    class Agent(plugins.Reasoner):
        name, label = "test_agent", "智能体（测试）"

        def review(self, report, ctx):
            return {"title": "综合判断", "summary": f"规则结论：{report['summary']}", "suggestions": ["复查振动"]}

    class Broken(plugins.Reasoner):
        name, label = "test_broken", "出错的插件"

        def review(self, report, ctx):
            raise RuntimeError("服务不可用")

    for p in (VibrationCheck(), Agent(), Broken()):
        (plugins.register_analyzer if isinstance(p, plugins.Analyzer) else plugins.register_reasoner)(p)
    try:
        body = diagnose_frame(_real())
        assert body["result"] == "warning"
        assert any(c["name"].startswith("振动传感器1-1") for c in body["causes"])
        reviews = {r["name"]: r for r in body["reviews"]}
        assert reviews["test_agent"]["status"] == "done" and reviews["test_agent"]["summary"].startswith("规则结论：预警")
        assert reviews["test_broken"]["status"] == "error" and "服务不可用" in reviews["test_broken"]["error"]
        report = build_report({"task_id": "t", "file_name": "a.txt", "mode": "manual"}, body, operator="tester")
        assert render_docx(report)
    finally:
        for n in ("test_vibration", "test_agent", "test_broken"):
            plugins.unregister(n)
    assert "reviews" not in diagnose_frame(_real())


def test_baseline_estimates_noise_levels():
    from pump_test_bench.app.diagnosis.baseline import build_baseline
    files = sorted((HEALTHY / "36-38摄氏度").glob("*.txt"))
    baseline, _ = build_baseline(files)
    sigma = baseline["isolation"]["sigma"]
    assert set(sigma) == {S, R, gen.P5, gen.P6, "实际流量"} and all(0 < v < 0.03 for v in sigma.values())
    assert set(baseline["turbine"]) == {S, R} and baseline["pair"]["std"] < 0.01


# ---------------------------------------------------------------- 仿真模型与扩展


def test_amesim_model_adapter_with_fake_client():
    """AMESim 适配：按配置设置参数、运行、取末段稳态均值（用假客户端，不需要 AMESim）。"""
    from pump_test_bench.app.simulation.config import load_model_cfg
    from pump_test_bench.app.simulation.models import AmesimModel

    class Fake:
        def __init__(self):
            self.calls = []

        def __getattr__(self, name):
            def call(*args):
                self.calls.append((name,) + args)
                if name == "get_simulation_results":
                    rows = [{"时间(s)": t, **{k: (100.0 if t >= 15 else 0.0) for k in args[0]}} for t in range(21)]
                    return {"data": rows}
                return {}
            return call

    cfg = json_copy(load_model_cfg("bench"))
    cfg["amesim"]["model_file"] = "pump.ame"
    cfg["amesim"]["variables"] = {"系统流量": "qout@pump01"}
    cfg["amesim"]["parameters"] = [p for p in cfg["amesim"]["parameters"] if "待填写" not in str(p)]
    fake = Fake()
    out = AmesimModel(cfg, fake).run({"电传转速": 1980, "进口压力": 0.15, "油温": 36})
    assert out == {"系统流量": 100.0}  # 末 5 秒稳态
    names = [c[0] for c in fake.calls]
    assert names[:2] == ["init_api", "open_model"] and "run_simulation" in names
    assert ("set_comp_parameter", "ordiam@flowcontrol01", "7") in fake.calls  # 1980 rpm → 2000 档
    assert any(c[0] == "write_input_data" and c[1][0] == 1980 for c in fake.calls)


def json_copy(d):
    import json
    return json.loads(json.dumps(d))


def test_builtin_formula_fits_coefficients_from_data():
    """后端配置的内置公式：系数可由正常数据拟合（如涡轮流量计 K 系数）。"""
    from pump_test_bench.app.simulation.calibration import collect_samples
    from pump_test_bench.app.simulation.config import validate_model
    from pump_test_bench.app.simulation.surrogate import fit_model
    from pump_test_bench.tests.conftest import REPO_ROOT
    cfg = validate_model({
        "id": "turb_k", "name": "涡轮（K 拟合）", "engine": {"type": "surrogate"},
        "active_if": [{"column": "回油流量1-1", "min": 20}],
        "inputs": [{"name": "m", "column": "回油质量流量2", "scale": 1 / 3600, "unit": "kg/s"},
                   {"name": "rho", "derived": "density", "temperature_column": "回油温度1-1", "unit": "kg/m³"}],
        "outputs": [{"name": "f", "unit": "Hz", "kind": "flow", "columns": ["回油流量1-1转速", "回油流量1-2转速"],
                     "method": "formula", "formula": {"expression": "(m * 3600 / rho * 1000 - q0) / K", "coefficients": {
                         "q0": {"value": 0, "fit": False}, "K": {"value": 0.3, "fit": True}}}}],
    })
    files = sorted((REPO_ROOT / "标准台性能录取数据" / "标准台性能录取数据" / "36-38摄氏度").glob("*.txt"))
    out = fit_model(collect_samples(files, cfg), cfg)["outputs"]["f"]
    assert out["coefficients"]["K"] == pytest.approx(0.3049, rel=0.01)
    assert out["assessment"]["cv_error"] < 0.005
    with pytest.raises(ValueError, match="系数表"):
        validate_model({**cfg, "outputs": [{**cfg["outputs"][0], "formula": {"expression": "a * m"}}]})


def test_model503_collects_normal_data(env):
    """诊断正常的数据自动收集（按内容去重）；有故障的不收；训练时可加入，并与启用版本对比。"""
    from pump_test_bench.app.core.data_reader import read_table
    from pump_test_bench.app.diagnosis import model503 as m5
    from pump_test_bench.app.diagnosis.runner import diagnose_and_learn
    from pump_test_bench.tests.conftest import REPO_ROOT
    files = sorted((REPO_ROOT / "25标准台性能录取数据").rglob("S*.txt"))
    task = {"task_id": "1", "path": "data/25", "file_name": files[0].name}
    _, df = read_table(files[0])
    assert diagnose_and_learn(task, df)["result"] == "normal"
    diagnose_and_learn(task, df)
    assert m5.collected_summary()["count"] == 1
    bad = df.copy()
    bad["供油流量1-2"] = pd.to_numeric(bad["供油流量1-2"], errors="coerce") * 1.04
    assert diagnose_and_learn(task, bad)["result"] != "normal"
    assert m5.collected_summary()["count"] == 1
    for f in files[1:40:3]:
        _, d = read_table(f)
        diagnose_and_learn({"task_id": "2", "path": "x", "file_name": f.name}, d)
    n = m5.collected_summary()["count"]
    assert n >= 12
    model = m5.train([], include_collected=True)
    assert model["samples"] == n and model["data_stats"]["collected"] == n
    cmp_ = model["comparison"]
    assert cmp_["against"] == 0 and len(cmp_["rows"]) == 2 and all(r["old"] for r in cmp_["rows"])
    assert m5.clear_collected() == n and m5.collected_summary()["count"] == 0


def test_model503_details():
    """模型详情：权重表（常数 + 各项）与各输入的影响；温度与流量有交互时给出小流量 / 大流量的影响。"""
    from pump_test_bench.app.diagnosis import model503 as m5
    d = {o["column"]: o["details"] for o in m5.describe()["outputs"]}
    sup = d["供油流量1-2"]
    assert [w["term"] for w in sup["weights"]][:2] == ["常数", "齿轮流量计"]
    assert len(sup["weights"]) == 5 and "粘温耦合" in sup["weights"][-1]["meaning"]
    temp = next(i for i in sup["influence"] if i["column"] == "供油温度1-2")
    assert temp["used"] and temp["effect_low_flow"] > temp["effect"] > temp["effect_high_flow"] > 0
    assert sum(i["used"] for i in sup["influence"]) == 2 and len(sup["influence"]) == 9
    ret = d["回油流量1-2"]
    assert len(ret["weights"]) == 2 and [i["column"] for i in ret["influence"] if i["used"]] == ["齿轮流量计"]
