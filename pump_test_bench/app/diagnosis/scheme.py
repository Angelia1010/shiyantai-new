"""诊断方案：诊断时用哪些模型、怎样参与结论。用户在“诊断模型”页保存默认方案，自动诊断页可以临时修改（只影响本次）。

按“判断什么”分三组：

- bench（标准实验台数据拟合模型）：流量计、压力测点、管路、泄漏。
    model = data          数据学习的标准实验台数据拟合模型（两层模型的台架层，与被试件无关）；
            sim:<模型 id>  单一模型（仿真模型页中的系统模型，如按电传转速的“标准台系统仿真模型”、AMESim 系统模型）：
                          由它给出全部预期值，被试泵判断也以它为准（与上一版相同的方式）；
            auto          有标准实验台数据拟合模型时用它，否则用 bench.json 的 model（单一模型）。
- specimen（被试泵判断）：被试泵出力、温升。只在 bench 用标准实验台数据拟合模型时有效。
    model = auto          该被试件的数据基准 → 被试件档案中指定的仿真模型 → 不判断，按顺序取第一个可用的；
            data          该被试件的数据基准（还在学习时不判断）；
            sim:<模型 id>  仿真模型（如 AMESim）给出的流量，用该被试件的健康样本标定后使用；
            none          不判断。
- auxiliary（辅助检查）：turbine = 涡轮流量计二级诊断（decisive / reference / off）。

每组 mode：decisive 参与结论 / reference 仅作参考（只显示，不影响结论）/ off 关闭；sigma_warn、sigma_alarm：
阈值 = max(bench.json 的工程阈值, 倍数 × 正常离散)。compare：作为“仅作参考”的对比模型（报告中并排显示它们的预期值）。

明确指定的模型本次不可用时（服务没开、被试件还在学习）不自动换用别的，该项“未判断”并写明原因；只有 auto 会按顺序换用。
"""
import copy
from typing import Dict, List, Optional

MODES = ("decisive", "reference", "off")
GROUPS = ("bench", "specimen")
DEFAULT: Dict = {
    "bench": {"model": "auto", "mode": "decisive", "sigma_warn": 4.0, "sigma_alarm": 7.0, "compare": []},
    "specimen": {"model": "auto", "mode": "decisive", "sigma_warn": 4.0, "sigma_alarm": 7.0, "compare": []},
    "auxiliary": {"turbine": "decisive", "turbine_model": "auto"},
}
GROUP_TEXT = {"bench": "标准实验台数据拟合模型", "specimen": "被试泵判断"}


def _check_model(group: str, value) -> str:
    v = str(value or "auto").strip()
    allowed = ("auto", "data") + (("none",) if group == "specimen" else ())
    if v in allowed or (v.startswith("sim:") and len(v) > 4):
        return v
    if group == "specimen" and v.startswith("specimen:") and len(v) > 9:
        return v
    raise ValueError(f"{GROUP_TEXT[group]}的模型只能是 {'、'.join(allowed)}、sim:<模型 id> 或 specimen:<被试件 id>")


def pinned_specimen(sch: Dict) -> Optional[str]:
    """被试泵判断选了某个被试件的数据基准（specimen:<id>）时，本次就按这个被试件诊断。"""
    v = ((sch or {}).get("specimen") or {}).get("model") or ""
    return v[9:] if v.startswith("specimen:") else None


def check(value, partial: bool = True) -> Dict:
    """校验用户提交的方案（可以只给出部分项）。"""
    if value in (None, ""):
        return {}
    if not isinstance(value, dict):
        raise ValueError("诊断方案格式错误")
    out: Dict = {}
    for group in GROUPS:
        spec = value.get(group)
        if spec is None:
            continue
        if not isinstance(spec, dict):
            raise ValueError(f"{GROUP_TEXT[group]}的设置格式错误")
        item: Dict = {}
        if "model" in spec:
            item["model"] = _check_model(group, spec["model"])
        if "mode" in spec:
            if spec["mode"] not in MODES:
                raise ValueError(f"{GROUP_TEXT[group]}的方式只能是 decisive、reference 或 off")
            item["mode"] = spec["mode"]
        for key in ("sigma_warn", "sigma_alarm"):
            if spec.get(key) in (None, ""):
                continue
            try:
                v = float(spec[key])
            except (TypeError, ValueError):
                raise ValueError(f"{GROUP_TEXT[group]}的 {key} 必须是数字") from None
            if not 1 <= v <= 20:
                raise ValueError(f"{GROUP_TEXT[group]}的倍数应在 1 到 20 之间")
            item[key] = v
        if "sigma_warn" in item and "sigma_alarm" in item and item["sigma_alarm"] < item["sigma_warn"]:
            raise ValueError(f"{GROUP_TEXT[group]}的异常倍数不能小于预警倍数")
        if "compare" in spec:
            comp = spec["compare"] or []
            if not isinstance(comp, list):
                raise ValueError(f"{GROUP_TEXT[group]}的对比模型必须是数组")
            item["compare"] = [_check_model(group, c) for c in comp if c not in ("auto", "none")]
        out[group] = item
    aux = value.get("auxiliary")
    if aux is not None:
        if not isinstance(aux, dict):
            raise ValueError("辅助检查的设置格式错误")
        out["auxiliary"] = {}
        if "turbine" in aux:
            if aux["turbine"] not in MODES:
                raise ValueError("涡轮流量计复核只能是 decisive、reference 或 off")
            out["auxiliary"]["turbine"] = aux["turbine"]
        if "turbine_model" in aux:
            v = str(aux["turbine_model"] or "auto").strip()
            if v != "auto" and not (v.startswith("sim:") and len(v) > 4):
                raise ValueError("涡轮流量计复核的模型只能是 auto 或 sim:<模型 id>")
            out["auxiliary"]["turbine_model"] = v
    return out


def merge(base: Dict, override: Optional[Dict]) -> Dict:
    out = copy.deepcopy(base)
    for group, spec in (override or {}).items():
        out.setdefault(group, {}).update(copy.deepcopy(spec))
    return out


def saved() -> Dict:
    """保存的方案；还没保存过时，从上一版的诊断方案迁移（“标准台系统仿真模型”的方式 → 标准实验台数据拟合模型的方式）。"""
    from pump_test_bench.app.diagnosis.settings import load_settings
    try:
        data = load_settings()
    except Exception:  # 没有服务配置（离线工具、测试）时用默认方案
        return {}
    if data.get("scheme"):
        return data["scheme"]
    legacy = (data.get("models") or {}).get("bench") or {}
    return {"bench": {"mode": legacy["mode"]}} if legacy.get("mode") in MODES else {}


def effective(override: Optional[Dict] = None, saved_scheme: Optional[Dict] = None) -> Dict:
    """生效的方案：默认 ← 保存的 ← 本次临时设置。"""
    out = merge(merge(DEFAULT, saved() if saved_scheme is None else saved_scheme), check(override))
    spec = out["specimen"]
    if spec.get("model") == "data":   # 旧选项“该被试件的数据基准”：与“自动”一样先用识别到的被试件的数据基准
        spec["model"] = "auto"
    spec["compare"] = [c for c in spec.get("compare") or [] if c != "data"]
    return out


def turbine_model(sch: Dict) -> Optional[str]:
    v = ((sch or {}).get("auxiliary") or {}).get("turbine_model") or "auto"
    return v[4:] if v.startswith("sim:") else None


def describe(choice: str, names: Dict[str, str]) -> str:
    if choice == "auto":
        return "自动"
    if choice == "data":
        return "数据模型"
    if choice == "none":
        return "不判断"
    if choice.startswith("sim:"):
        mid = choice[4:]
        return names.get(mid, mid)
    return choice
