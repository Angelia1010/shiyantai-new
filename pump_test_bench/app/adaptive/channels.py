"""诊断信号的通道自检：主通道没有读数时自动改用候选通道。

试验台换被试件或改接线后，同一个物理量可能改由另一个采集通道记录（如供油流量由“供油流量1-2”改为
“供油流量1-1”，原通道全程为 0）。按原配置诊断会把每个文件都报成“流量计读数卡死”。

规则（config/adaptive.json 的 channels）：
- 通道“没有读数”= 文件中没有这一列，或全程没有一个读数超过 dead_level，或全程恒定不变；
  中途掉零（断线故障）不算没有读数，仍按原通道诊断，由单信号自检报出；
- 被试件档案中固定了通道（channel_map）且该通道有读数时用它；
- 否则主通道有读数就用主通道，没有时用第一个有读数的候选通道，并在报告中注明。
返回改好列名的诊断配置副本，后面的诊断流程不需要知道换过通道。
"""
import copy
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

DEAD_LEVEL = {"flow": 1.0, "pressure": 0.002, "temperature": 0.5, "speed": 5.0}


def alive(df: pd.DataFrame, column: str, kind: str = "flow") -> bool:
    if column not in df.columns:
        return False
    v = pd.to_numeric(df[column], errors="coerce").dropna().to_numpy(dtype=float)
    if len(v) == 0 or np.ptp(v) == 0:
        return False
    return bool(np.any(np.abs(v) > DEAD_LEVEL.get(kind, 0.0)))


def _rekey(mapping: Optional[Dict], old: str, new: str) -> None:
    if isinstance(mapping, dict) and old in mapping and new not in mapping:
        mapping[new] = copy.deepcopy(mapping[old])


def resolve(df: pd.DataFrame, cfg: Dict, acfg: Dict, pinned: Optional[Dict[str, str]] = None
            ) -> Tuple[Dict, List[Dict], Dict[str, str]]:
    """返回 (诊断配置副本, 说明 [{key, label, from, to, reason}], 实际使用的通道 {信号角色: 列})。"""
    pinned = pinned or {}
    channels = {k: v for k, v in (acfg.get("channels") or {}).items() if not k.startswith("_")}
    out = copy.deepcopy(cfg)
    notes: List[Dict] = []
    used: Dict[str, str] = {}
    for item in out.get("signals") or []:
        key = item["key"]
        candidates = list(channels.get(key) or [])
        if not candidates:
            continue
        primary = item["column"]
        if primary not in candidates:
            candidates.insert(0, primary)
        kind = item.get("kind", "flow")
        choice, reason = primary, ""
        want = pinned.get(key)
        if want and want != primary and alive(df, want, kind):
            choice, reason = want, "被试件档案中指定"
        elif not alive(df, primary, kind):
            alt = next((c for c in candidates if c != primary and alive(df, c, kind)), None)
            if alt:
                choice = alt
                reason = "数据中没有该列" if primary not in df.columns else "全程没有读数"
        used[key] = choice
        if choice == primary:
            continue
        notes.append({"key": key, "label": item.get("label", primary), "from": primary, "to": choice, "reason": reason})
        item["column"], item["label"] = choice, choice
        iso = out.get("isolation") or {}
        _rekey(iso.get("sigma"), primary, choice)
        meters = (out.get("turbine") or {}).get("meters")
        # 只有按流量换算转速（hz_from）的配置对另一只表同样适用；带专用转速测点的不复制
        if isinstance(meters, dict) and primary in meters and "hz_from" in meters[primary]:
            _rekey(meters, primary, choice)
    return out, notes, used


ROLE_NAME = {"supply_flow": "供油流量", "return_flow": "回油流量"}


def note_text(note: Dict) -> str:
    return f"{note['from']} {note['reason']}，{ROLE_NAME.get(note['key'], note['label'])}改用 {note['to']}"
