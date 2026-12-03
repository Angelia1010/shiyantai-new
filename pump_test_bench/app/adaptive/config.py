"""两层模型与自主学习的配置（pump_test_bench/config/adaptive.json）。按修改时间缓存。"""
import json
import os
import threading
from pathlib import Path
from typing import Dict, Tuple

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
DEFAULT_CONFIG = CONFIG_DIR / "adaptive.json"
DEFAULT_STATE = CONFIG_DIR / "adaptive_default.json"   # 随代码提供的被试件、样本与模型（首次启动时导入数据库）
_lock = threading.Lock()
_cache: Dict[str, Tuple[float, Dict]] = {}


def config_path() -> Path:
    value = os.environ.get("ADAPTIVE_CONFIG", "").strip()
    return Path(value) if value else DEFAULT_CONFIG


def load_adaptive_config() -> Dict:
    path = config_path()
    mtime = path.stat().st_mtime
    with _lock:
        cached = _cache.get(str(path))
        if cached and cached[0] == mtime:
            return cached[1]
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"自主学习配置文件格式错误：{path}（{exc}）") from None
    with _lock:
        _cache[str(path)] = (mtime, cfg)
    return cfg
