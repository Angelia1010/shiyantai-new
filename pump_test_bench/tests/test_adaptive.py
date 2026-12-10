"""两层模型与被试件自主学习：回归引擎、通道自检、样本与质量门槛、识别、学习流程、接口。"""
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from pump_test_bench.app.adaptive import regression as rg, samples as sm
from pump_test_bench.app.adaptive.config import load_adaptive_config
from pump_test_bench.app.diagnosis.config import load_config

REPO = Path(__file__).resolve().parents[2]
A_DIR = REPO / "标准台性能录取数据"
B_DIR = REPO / "试验数据保存"


@lru_cache(maxsize=16)
def _read(path: Path) -> pd.DataFrame:
    from pump_test_bench.app.core.data_reader import read_table
    return read_table(path)[1]


def frame(path: Path) -> pd.DataFrame:
    return _read(path).copy()


@pytest.fixture()
def adaptive_env(env):
    """独立的数据库：初始化时导入随代码提供的被试件、样本与模型。"""
    from pump_test_bench.app.adaptive import store
    from pump_test_bench.app.db import tasks as repo
    store.reset_cache()
    repo.init_db()
    yield env
    store.reset_cache()


# ---------------------------------------------------------------- 回归引擎
def test_structure_selection_prefers_simplest_adequate_model():
    rng = np.random.default_rng(1)
    x = rng.uniform(-1, 1, 80)
    t = rng.uniform(15, 45, 80)
    y = 0.5 + 0.3 * x + 0.1 * x ** 2 + rng.normal(0, 0.01, 80)          # 与油温无关
    fit = rg.select_and_fit([["q"], ["q", "q2"], ["q", "q2", "t"], ["q", "q2", "t", "qt"]], {"q": x, "t": t}, y,
                            groups=np.floor(t / 5))
    assert fit.terms == ["q", "q2"]
    assert fit.sigma == pytest.approx(0.01, rel=0.4) and fit.sigma_loo <= fit.sigma * 1.2


def test_robust_fit_ignores_a_bad_sample():
    x = np.linspace(-1, 1, 30)
    y = 2 + x
    y[5] += 5.0                                                           # 一个坏样本
    fit = rg.select_and_fit([["q"]], {"q": x}, y, sample_ids=list(range(30)))
    assert rg.predict(fit.as_dict(), {"q": 0.5}) == pytest.approx(2.5, abs=0.02)
    assert 5 in fit.outliers


def test_outside_reports_extrapolation():
    fit = rg.select_and_fit([["n"]], {"n": np.linspace(1000, 3000, 20)}, np.linspace(0, 1, 20)).as_dict()
    assert not rg.outside(fit, {"n": 2000})
    (name, value, lo, hi, d), = rg.outside(fit, {"n": 4000})
    assert name == "n" and d == pytest.approx(0.5)


# ---------------------------------------------------------------- 只用 9 个诊断信号
def test_signal_without_readings_is_not_considered():
    """新被试件的数据中“供油流量1-2”全为 0：不参与诊断（不换用其他列），只按其余诊断信号判断。"""
    from pump_test_bench.app.diagnosis.engine import diagnose_frame
    body = diagnose_frame(frame(B_DIR / "N2000-P0.15.txt"), task_path=str(B_DIR), file_name="N2000-P0.15.txt")
    assert body["result"] == "normal"
    note = next(f for f in body["findings"] if f["title"] == "诊断信号没有读数")
    assert "供油流量1-2" in note["detail"]
    assert [m["column"] for m in body["loops"][0]["meters"]] == ["回油流量1-2"]
    used = {c for m in body["models"] for r in m["rows"] for c in [r["column"]]}
    assert used <= set(sm.diagnosis_columns(load_config())) | {"回油流量1-2 转速"}


def test_signal_dead_for_a_specimen_that_had_it_is_a_fault():
    """该被试件以前一直有这个信号，这次整个文件都没有读数：信号中断，按故障报出。"""
    from pump_test_bench.app.adaptive import store
    from pump_test_bench.app.diagnosis.engine import diagnose_frame
    a = next(s for s in store.list_specimens() if s["name"] == "标准台性能录取数据")
    df = frame(A_DIR / "标准台性能录取数据" / "36-38摄氏度" / "S4975-P0.15.txt")
    df["供油流量1-2"] = 0.0
    body = diagnose_frame(df, specimen=a["id"])
    assert body["result"] == "abnormal" and "供油流量1-2" in body["causes"][0]["name"]


def test_samples_only_use_diagnosis_signals():
    found = sm.extract(frame(B_DIR / "N2000-P0.15.txt"), load_adaptive_config(), load_config(), [0.1, 0.15, 0.25])
    allowed = set(sm.diagnosis_columns(load_config())) | set(sm.auxiliary_columns(load_config()))
    assert set(found[0]["values"]) <= allowed
    assert found[0]["flows"] == ["回油流量1-2"] and "供油流量1-2" not in found[0]["signals"]


# ---------------------------------------------------------------- 样本与质量门槛
def test_samples_and_quality_gates():
    acfg, cfg = load_adaptive_config(), load_config()
    good = sm.extract(frame(B_DIR / "N2000-P0.15.txt"), acfg, cfg, [0.1, 0.15, 0.25])
    assert len(good) == 1 and good[0]["quality"]["ok"]
    assert good[0]["flows"] == ["回油流量1-2"] and good[0]["speed"] == pytest.approx(2009, abs=2)
    drifting = sm.extract(frame(B_DIR / "N1500-P0.25-T35.txt"), acfg, cfg, [0.1, 0.15, 0.25])
    short = sm.extract(frame(B_DIR / "N1000-P0.1-T25.txt"), acfg, cfg, [0.1, 0.15, 0.25])
    assert not short                                          # 1.8 秒的文件：没有稳定段
    assert all(not s["quality"]["ok"] for s in drifting) or all(s["temperature_drift"] <= 3 for s in drifting)


def test_two_operating_points_in_one_file_give_two_samples():
    a = frame(A_DIR / "标准台性能录取数据" / "36-38摄氏度" / "S1295-P0.15.txt")
    b = frame(A_DIR / "标准台性能录取数据" / "36-38摄氏度" / "S9980-P0.15.txt")
    both = pd.concat([a, b], ignore_index=True)
    found = sm.extract(both, load_adaptive_config(), load_config(), [0.1, 0.15, 0.25])
    assert len(found) == 2 and sorted(round(s["speed"], -2) for s in found) == [1000, 3000]


# ---------------------------------------------------------------- 识别
def test_directory_name_skips_condition_folders():
    from pump_test_bench.app.adaptive.identify import directory_name
    acfg = load_adaptive_config()
    assert directory_name("/data", "标准台性能录取数据/45-50摄氏度/S1295-P0.10.txt", acfg) == "标准台性能录取数据"
    assert directory_name("/x/试验数据保存", "N1000-P0.1.txt", acfg) == "试验数据保存"
    assert directory_name("/x/被试件3/20261102数据（15-25摄氏度）", "a.txt", acfg) == "被试件3"


# ---------------------------------------------------------------- 诊断（随代码提供的默认状态）
def test_new_specimen_data_is_normal_with_its_own_baseline():
    from pump_test_bench.app.diagnosis.engine import diagnose_frame
    for name in ("N2000-P0.15.txt", "N2500-P0.15-T35.txt", "N3000-P0.25.txt"):
        body = diagnose_frame(frame(B_DIR / name), task_path=str(B_DIR), file_name=name)
        layer = body["specimen"]
        assert body["result"] == "normal", (name, body["summary"])
        assert layer["specimen"]["name"] == "试验数据保存" and layer["flow_reference"]["anchor"] == "specimen"
        assert body["models_used"][1]["group"] == "被试泵判断" and body["models_used"][1]["mode"] == "参与结论"


def test_pump_wear_on_new_specimen_is_measured_against_its_own_baseline():
    from pump_test_bench.app.diagnosis.engine import diagnose_frame
    from pump_test_bench.tools.validate_adaptive import _inject
    df = _inject(frame(B_DIR / "N2000-P0.15.txt"), "pump_wear", {"ratio": 0.08}, "供油流量1-2", "回油流量1-2")
    body = diagnose_frame(df, task_path=str(B_DIR), file_name="N2000-P0.15.txt")
    assert body["result"] in ("warning", "abnormal") and body["causes"][0]["name"] == "被试泵出力低于预期"
    assert body["loops"][0]["isolation"]["level"] == pytest.approx(-0.08, abs=0.02)


def test_unknown_specimen_is_diagnosed_on_bench_layer_only():
    """没有被试件信息：只按标准实验台数据拟合模型诊断，不判断被试泵出力（流量差 30% 也不报出力问题）。"""
    from pump_test_bench.app.diagnosis.engine import diagnose_frame
    df = frame(B_DIR / "N3000-P0.15.txt")
    body = diagnose_frame(df, task_path="/somewhere/新来的被试件", file_name="N3000-P0.15.txt")
    assert body["specimen"]["specimen"] is None and body["specimen"]["flow_reference"]["anchor"] == "none"
    assert body["result"] == "normal"
    assert any(f["title"] == "未指定被试件" for f in body["findings"])


def test_wrong_specimen_is_flagged():
    from pump_test_bench.app.adaptive import store
    from pump_test_bench.app.diagnosis.engine import diagnose_frame
    a = next(s for s in store.list_specimens() if s["name"] == "标准台性能录取数据")
    body = diagnose_frame(frame(B_DIR / "N3000-P0.15.txt"), specimen=a["id"])
    assert any(f["title"] == "流量特性与所选被试件明显不符" for f in body["findings"])


# ---------------------------------------------------------------- 诊断方案：用户选择模型
def test_scheme_selects_models_and_comparisons():
    from pump_test_bench.app.diagnosis.engine import diagnose_frame
    from pump_test_bench.tools.validate_adaptive import _inject
    df = _inject(frame(B_DIR / "N2000-P0.15.txt"), "pump_wear", {"ratio": 0.08}, "供油流量1-2", "回油流量1-2")
    kw = dict(task_path=str(B_DIR), file_name="N2000-P0.15.txt")
    # 被试泵判断“仅作参考”：出力下降只作为注意，不影响结论
    ref = diagnose_frame(df, scheme={"specimen": {"mode": "reference"}}, **kw)
    assert ref["result"] == "normal" and any(f.get("reference_only") for f in ref["findings"])
    # 不判断被试泵：只用标准实验台数据拟合模型
    none = diagnose_frame(df, scheme={"specimen": {"model": "none"}}, **kw)
    assert none["models_used"][1]["mode"] == "未判断" and none["specimen"]["flow_reference"]["anchor"] == "none"
    # 单一模型（上一版的标准台系统仿真模型）+ 数据模型作对比
    single = diagnose_frame(frame(A_DIR / "标准台性能录取数据" / "36-38摄氏度" / "S4975-P0.15.txt"),
                            scheme={"bench": {"model": "sim:bench", "compare": ["data"]}})
    assert single["models_used"][0]["model"].startswith("单一模型")
    assert [m["mode"] for m in single["models"]][:2] == ["decisive", "reference"]
    # 指定的模型不可用：不换用别的，写明原因
    missing = diagnose_frame(df, scheme={"specimen": {"model": "sim:没有这个模型"}}, **kw)
    assert missing["models_used"][1]["mode"] == "未判断" and "没有这个模型" in missing["models_used"][1]["note"]


def test_specimen_reference_from_simulation_model_is_calibrated():
    """仿真模型作被试泵参照：用该被试件的健康样本标定后使用（这里用上一版的标准台系统仿真模型代替 AMESim）。"""
    from pump_test_bench.app.diagnosis.engine import diagnose_frame
    body = diagnose_frame(frame(B_DIR / "N2000-P0.15.txt"), scheme={"specimen": {"model": "sim:bench"}},
                          task_path=str(B_DIR), file_name="N2000-P0.15.txt")
    ref = body["specimen"]["reference"]
    assert ref["kind"] == "sim" and ref["calibrated"] > 10 and abs(ref["offset"]) > 0.05   # 新被试件流量比老被试件大得多
    assert body["result"] == "normal"


# ---------------------------------------------------------------- 学习流程（独立数据库）
def test_learning_flow_creates_specimen_and_builds_model(adaptive_env, tmp_path):
    """新目录的数据逐个诊断：按目录名自动建档 → 学习期只诊断台架部分 → 覆盖达标后自动建立并启用。"""
    from pump_test_bench.app.adaptive import learning, store
    from pump_test_bench.app.diagnosis.runner import diagnose_and_learn
    names = sorted(p.name for p in B_DIR.glob("*.txt"))
    events, results = [], []
    for name in names:
        task = {"task_id": None, "path": str(tmp_path / "被试件X"), "file_name": name, "mode": "file"}
        body = diagnose_and_learn(task, frame(B_DIR / name))
        results.append(body["result"])
        events += (body.get("learning") or {}).get("events", [])
    sp = next(s for s in store.list_specimens() if s["name"] == "被试件X")
    assert sp["directories"] == ["被试件X"]
    # 其余是数据本身的情况：P1 偏离设定档位 3 个、只有 1.8 秒的文件、回油流量1-2 读数毛刺、加热中回油比供油冷
    assert results.count("normal") >= len(results) - 7
    cov = learning.coverage(learning.specimen_samples(sp), load_adaptive_config())
    models = store.list_models("specimen", sp["id"])
    assert sp["state"] == "ready", (events, cov["missing"], cov["bands"], [(m["status"], m["notes"]) for m in models])
    assert any("已自动建立并启用" in e for e in events)
    # 维修后重新学习：原模型归档，回到学习中
    learning.reset_specimen(sp["id"])
    sp = store.get_specimen(sp["id"])
    assert sp["state"] == "learning" and not store.active_model("specimen", sp["id"])
    assert any(m["status"] == "archived" for m in store.list_models("specimen", sp["id"]))


def test_bench_candidate_needs_confirmation(adaptive_env):
    from pump_test_bench.app.adaptive import learning, store
    before = store.active_model("bench")
    row, _ = learning.build_bench_model("manual")
    assert row["status"] == "candidate" and store.active_model("bench")["id"] == before["id"]
    assert row["summary"]["comparison"]["outputs"]
    store.activate_model(row["id"])
    assert store.active_model("bench")["id"] == row["id"]
    store.activate_model(before["id"])                         # 回滚
    assert store.active_model("bench")["id"] == before["id"]


# ---------------------------------------------------------------- 接口
def test_adaptive_api(adaptive_env, token):
    from pump_test_bench.app.services.task_service import app
    client = app.test_client()
    h = {"X-Token": token}
    st = client.get("/adaptive/status", headers=h).get_json()
    assert st["bench"]["version"] >= 1 and {s["name"] for s in st["specimens"]} >= {"标准台性能录取数据", "试验数据保存"}
    r = client.post("/adaptive/specimens", headers=h, json={"name": "CB-01", "model_code": "CB", "directories": ["cb01"]})
    assert r.status_code == 201
    sid = r.get_json()["id"]
    dup = client.post("/adaptive/specimens", headers=h, json={"name": "CB-02", "directories": ["cb01"]})
    assert dup.status_code == 400 and "已对应" in dup.get_json()["error"]
    assert client.put(f"/adaptive/specimens/{sid}", headers=h, json={"sim_model": "bench"}).get_json()["sim_model"] == "bench"
    bad = client.put(f"/adaptive/specimens/{sid}", headers=h, json={"sim_model": "turbine_large"})
    assert bad.status_code == 400            # 涡轮流量计仿真模型没有诊断流量输出，不能作为被试泵参照
    sch = client.get("/diagnosis/scheme", headers=h).get_json()
    assert sch["scheme"]["bench"]["model"] == "auto" and any(o["value"] == "sim:bench" for o in sch["options"]["bench"])
    saved = client.put("/diagnosis/scheme", headers=h, json={"specimen": {"mode": "reference", "compare": ["sim:bench"]}})
    assert saved.get_json()["scheme"]["specimen"]["mode"] == "reference"
    assert client.put("/diagnosis/scheme", headers=h, json={"bench": {"mode": "maybe"}}).status_code == 400
    assert client.put("/adaptive/current", headers=h, json={"specimen_id": sid}).get_json()["current_specimen"] == sid
    detail = client.get(f"/adaptive/specimens/{sid}", headers=h).get_json()
    assert detail["state"] == "learning" and detail["coverage"]["missing"]
    ready = next(s for s in st["specimens"] if s["state"] == "ready")
    assert client.get(f"/adaptive/specimens/{ready['id']}", headers=h).get_json()["curves"]["lines"]
    assert client.get("/adaptive/specimens/nope", headers=h).status_code == 404
    assert client.delete(f"/adaptive/specimens/{sid}", headers=h).status_code == 200


def test_task_with_specimen_and_feedback(adaptive_env, token):
    import shutil
    from pump_test_bench.app.services.task_service import app
    from pump_test_bench.app.adaptive import store
    client = app.test_client()
    h = {"X-Token": token}
    folder = adaptive_env / "试验数据保存"
    folder.mkdir()
    shutil.copy(B_DIR / "N2000-P0.15.txt", folder / "N2000-P0.15.txt")
    task = client.post("/tasks", headers=h, json={"path": str(adaptive_env), "file_name": "试验数据保存/N2000-P0.15.txt"}).get_json()
    report = client.post(f"/tasks/{task['task_id']}/diagnose", headers=h).get_json()
    assert report["result"] == "normal" and report["specimen"]["specimen"]["name"] == "试验数据保存"
    assert report["learning"]["samples"]
    listed = client.get("/tasks", headers=h).get_json()["items"][0]
    assert listed["specimen_id"] == report["specimen"]["specimen"]["id"]
    fb = client.post(f"/tasks/{task['task_id']}/feedback", headers=h, json={"verdict": "confirmed"}).get_json()
    assert fb["samples"] >= 1 and fb["verdict_text"] == "确认故障"
    assert all(s["label"] == "fault" for s in store.list_samples() if s.get("task_id") == task["task_id"])
    assert client.get(f"/tasks/{task['task_id']}/feedback", headers=h).get_json()["verdict"] == "confirmed"
    hist = client.get(f"/diagnosis/history?source=all&specimen_id={listed['specimen_id']}", headers=h).get_json()
    assert hist["items"] and hist["items"][0]["specimen"] == listed["specimen_id"]


def test_scheme_can_pin_a_specimen_baseline():
    """诊断方案中被试泵判断可以直接选某个被试件的数据基准：本次按这个被试件诊断（不按目录识别）。"""
    from pump_test_bench.app.adaptive import service, store
    from pump_test_bench.app.diagnosis.engine import diagnose_frame
    opts = service.scheme_options()["options"]["specimen"]
    b = next(s for s in store.list_specimens() if s["name"] == "试验数据保存")
    pinned = next(o for o in opts if o["value"] == f"specimen:{b['id']}")
    assert pinned["available"] and pinned["label"] == b["name"]   # 与“诊断模型”页的名称一致
    sims = {o["label"] for o in service.scheme_options()["options"]["auxiliary"]}
    assert "涡轮流量计仿真模型（大流量管路）" in sims and "涡轮流量计仿真模型（小流量管路）" in sims
    df = frame(B_DIR / "N2000-P0.15.txt")
    body = diagnose_frame(df, scheme={"specimen": {"model": f"specimen:{b['id']}"}})   # 没有目录信息
    assert body["result"] == "normal"
    assert body["specimen"]["specimen"]["id"] == b["id"] and body["specimen"]["identification"]["text"] == "诊断方案指定"



def test_scheme_selects_turbine_model():
    """辅助检查可以选用哪个涡轮流量计仿真模型；健康基准是用另一个模型标定的，就不用它的固有偏差。"""
    from pump_test_bench.app.diagnosis import turbine_check
    from pump_test_bench.app.diagnosis.engine import diagnose_frame
    df = frame(A_DIR / "标准台性能录取数据" / "36-38摄氏度" / "S4975-P0.15.txt")
    body = diagnose_frame(df, scheme={"auxiliary": {"turbine_model": "sim:turbine_small"}})
    used = next(m for m in body["models_used"] if m["group"] == "辅助检查")
    assert used["model"] == "涡轮流量计仿真模型（小流量管路）"
    # 健康基准用大流量管路模型标定：换成小流量管路模型时不用这份固有偏差
    seg = df.iloc[: len(df) // 2]
    cfg = {"turbine": {"model": "turbine_small", "calibrated_model": "turbine_large", "meters": {}}}
    tc = turbine_check.check(seg, cfg, "回油流量1-2", [], None, {"turbine_model": "turbine_large",
                             "turbine": {"回油流量1-2": {"coef": [0.1], "ranges": {}, "std": 0.01}}}, 40.0)
    assert not tc.available
