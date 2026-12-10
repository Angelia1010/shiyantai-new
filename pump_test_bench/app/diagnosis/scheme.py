"""诊断方案：诊断时用哪个版本的 503 诊断模型、怎样参与结论。

在“自动诊断”页配置：保存的方案用于实时监控与之后的诊断，不保存只对本次选择的文件生效。

    model.version = "active"  当前启用的版本（“诊断模型”页中启用的版本）；
                    <数字>     指定版本。
    model.mode    = decisive 参与结论 / reference 仅作参考（只显示，不影响结论）/ off 关闭（只做信号自检）。
    model.sigma_warn、sigma_alarm：阈值 = max(工程阈值, 倍数 × 正常离散)。
"""
import copy
from typing import Dict, Optional

MODES = ("decisive", "reference", "off")
DEFAULT: Dict = {"model": {"version": "active", "mode": "decisive", "sigma_warn": 4.0, "sigma_alarm": 7.0}}


def check(value) -> Dict:
    """校验用户提交的方案（可以只给出部分项）。"""
    if value in (None, ""):
        return {}
    if not isinstance(value, dict):
        raise ValueError("诊断方案格式错误")
    spec = value.get("model")
    if spec is None:
        return {}
    if not isinstance(spec, dict):
        raise ValueError("诊断模型的设置格式错误")
    item: Dict = {}
    if "version" in spec:
        v = spec["version"]
        if v != "active":
            try:
                v = int(v)
            except (TypeError, ValueError):
                raise ValueError("诊断模型版本只能是 active 或版本号") from None
        item["version"] = v
    if "mode" in spec:
        if spec["mode"] not in MODES:
            raise ValueError("诊断模型的方式只能是 decisive、reference 或 off")
        item["mode"] = spec["mode"]
    for key in ("sigma_warn", "sigma_alarm"):
        if spec.get(key) in (None, ""):
            continue
        try:
            v = float(spec[key])
        except (TypeError, ValueError):
            raise ValueError(f"诊断模型的 {key} 必须是数字") from None
        if not 1 <= v <= 20:
            raise ValueError("倍数应在 1 到 20 之间")
        item[key] = v
    return {"model": item}


def merge(base: Dict, override: Optional[Dict]) -> Dict:
    out = copy.deepcopy(base)
    for k, v in ((override or {}).get("model") or {}).items():
        out.setdefault("model", {})[k] = v
    return out


def saved() -> Dict:
    from pump_test_bench.app.diagnosis.settings import load_settings
    try:
        raw = load_settings().get("scheme") or {}
        return check({"model": raw["model"]}) if isinstance(raw, dict) and "model" in raw else {}
    except Exception:
        return {}


def effective(override: Optional[Dict] = None, saved_scheme: Optional[Dict] = None) -> Dict:
    """默认 ← 保存的方案 ← 本次临时调整。"""
    return merge(merge(DEFAULT, saved() if saved_scheme is None else saved_scheme), check(override))
