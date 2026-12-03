"""识别本次数据属于哪个被试件。

优先顺序：
1. 明确指定（创建任务时选择的被试件）；
2. 数据目录：文件所在目录（向上逐级，跳过“45-50摄氏度”“20261102数据（15-25摄氏度）”这类工况目录）
   与被试件档案登记的目录名、或被试件名称一致；
3. 试验台实时/自动诊断：工作台设置的“在台被试件”；
4. 只有数据、没有目录（如直接调用诊断函数）：按流量特性找最接近的已启用被试件（相差不超过 infer_tolerance）；
5. 目录名不对应任何档案：按目录名新建被试件（学习中）——由 learning.prepare() 在写入时完成。
"""
import math
import re
from pathlib import PurePath
from typing import Dict, List, Optional

import pandas as pd

from pump_test_bench.app.adaptive import models as md, store


def _is_condition(name: str, patterns: List[str]) -> bool:
    return any(re.search(p, name) for p in patterns)


def directory_name(task_path: Optional[str], file_name: Optional[str], acfg: Dict) -> Optional[str]:
    """文件所在的、能代表被试件的目录名。"""
    patterns = acfg["identification"]["condition_patterns"]
    chain: List[str] = []
    if file_name:
        chain += list(reversed(PurePath(file_name).parts[:-1]))
    if task_path:
        chain += list(reversed(PurePath(task_path).parts))
    for name in chain:
        name = name.strip()
        if not name or name in ("/", "\\") or re.match(r"^[A-Za-z]:\\?$", name):
            continue
        if not _is_condition(name, patterns):
            return name
    return None


def match_directory(name: str, specimens: List[Dict]) -> Optional[Dict]:
    for sp in specimens:
        if name in (sp.get("directories") or []) or name == sp["name"]:
            return sp
    return None


def by_signature(df: pd.DataFrame, acfg: Dict, specimens: List[Dict]) -> Optional[Dict]:
    """按流量特性推断：实测每转流量与各已启用被试件基准最接近、且相差在 infer_tolerance 以内的。"""
    from pump_test_bench.app.adaptive import samples as sm
    from pump_test_bench.app.diagnosis.config import load_config
    found = sm.extract(df, acfg, load_config())
    bench = store.active_model("bench")
    if not found or not bench:
        return None
    s = max(found, key=lambda x: x["duration"])
    if not s.get("speed") or s.get("temperature") is None or s.get("p1") is None:
        return None
    q = md.flow_reference(s["values"], s["flows"], s["temperature"], bench["model"]["meters"])
    best, best_dev = None, None
    for sp in specimens:
        if sp["state"] != "ready" or not sp.get("active_model"):
            continue
        m = store.get_model(sp["active_model"])
        if not m:
            continue
        dev = abs(math.log(q / md.specimen_flow(m["model"], s["speed"], s["temperature"], s["p1"])))
        if best_dev is None or dev < best_dev:
            best, best_dev = sp, dev
    if best is None or best_dev > float(acfg["identification"]["infer_tolerance"]):
        return None
    return {**best, "_deviation": math.exp(best_dev) - 1}


def identify(acfg: Dict, df: Optional[pd.DataFrame] = None, explicit: Optional[str] = None,
             task_path: Optional[str] = None, file_name: Optional[str] = None,
             mode: Optional[str] = None) -> Dict:
    """返回 {specimen: 档案或 None, source, text, directory}。不写数据库。"""
    specimens = store.list_specimens()
    if explicit:
        sp = next((s for s in specimens if s["id"] == explicit), None)
        if sp is None:
            raise ValueError(f"被试件不存在：{explicit}")
        return {"specimen": sp, "source": "explicit", "text": "创建任务时指定", "directory": None}
    directory = directory_name(task_path, file_name, acfg) if (task_path or file_name) else None
    if directory:
        sp = match_directory(directory, specimens)
        if sp:
            return {"specimen": sp, "source": "directory", "text": f"按数据目录“{directory}”识别", "directory": directory}
    if mode in ("auto", "realtime"):
        current = store.get_setting("current_specimen")
        sp = next((s for s in specimens if s["id"] == current), None) if current else None
        if sp:
            return {"specimen": sp, "source": "bench", "text": "工作台设置的在台被试件", "directory": directory}
    if directory:
        return {"specimen": None, "source": "new", "text": f"数据目录“{directory}”还没有对应的被试件档案",
                "directory": directory}
    if df is not None:
        sp = by_signature(df, acfg, specimens)
        if sp:
            return {"specimen": sp, "source": "signature",
                    "text": f"没有目录与型号信息，按流量特性推断为“{sp['name']}”（相差 {sp['_deviation'] * 100:.1f}%）",
                    "directory": None}
    return {"specimen": None, "source": "unknown", "text": "未指定被试件", "directory": None}
