"""执行一次诊断并保存报告（任务服务的接口和文件服务的自动诊断共用）。"""
import logging
import time
from pathlib import Path
from typing import Dict, List, Optional

from pump_test_bench.app.core.data_reader import read_table
from pump_test_bench.app.core.report import build_report, render_docx
from pump_test_bench.app.db import tasks as repo
from pump_test_bench.app.diagnosis import model503
from pump_test_bench.app.diagnosis import settings as diag_settings
from pump_test_bench.app.diagnosis.baseline import load_baseline
from pump_test_bench.app.diagnosis.config import load_config
from pump_test_bench.app.diagnosis.engine import diagnose_frame
from pump_test_bench.app.diagnosis.history import DEFAULTS as HISTORY_DEFAULTS, analyze_history, apply_history

logger = logging.getLogger(__name__)


def run_task_diagnosis(task: Dict, path: Path, operator: str, density: Optional[float] = None,
                       models: Optional[Dict] = None, scheme: Optional[Dict] = None) -> Dict:
    """诊断任务对应的文件，保存报告并返回；失败时把任务标记为 Failed 再抛出。

    density：当前燃油 20 ℃ 密度（kg/m³）；不传时用前端“诊断设置”里保存的值，仍没有则用健康基准的密度模型。
    models：单一模型的诊断方式（仿真模型页，旧版）{模型 id: {mode, ...}}；
    scheme：本次临时调整的诊断方案（diagnosis/scheme.py，用哪些模型、怎样参与结论），不传用保存的方案。
    """
    try:
        if density is None:
            density = diag_settings.fuel_density_20()
        _, df = read_table(path)
        body = diagnose_and_learn(task, df, density, models, scheme=scheme)
        _attach_history(task, body)
        report = build_report(task, body, operator=operator)
        repo.save_report(task["task_id"], report, render_docx(report))
        return report
    except ValueError as exc:
        repo.mark_failed(task["task_id"], str(exc))
        raise
    except Exception:
        logger.exception("诊断任务 %s 失败", task["task_id"])
        repo.mark_failed(task["task_id"], "诊断过程出现内部错误，请查看服务日志")
        raise


def diagnose_and_learn(task: Dict, df, density: Optional[float] = None, models: Optional[Dict] = None,
                       learn: bool = True, scheme: Optional[Dict] = None) -> Dict:
    """诊断一份数据（503 标准试验台诊断模型）。结论为正常的数据自动收集，供“诊断模型”页重新训练时选用；
    模型本身只在训练时更新，诊断时不改变。"""
    body = diagnose_frame(df, density, load_baseline(), scheme=scheme)
    if learn:
        try:
            src = "/".join(x for x in (str(task.get("path") or "").replace("\\", "/").rstrip("/").split("/")[-1],
                                       task.get("file_name") or "") if x)
            model503.collect(df, body, src or str(task.get("task_id", "")))
        except Exception:
            logger.warning("收集诊断正常的数据失败", exc_info=True)
    return body


# 历史分为两类分别统计：试验台实时数据（自动诊断、实时诊断）与手动选择的文件（可能是旧数据或故障注入数据）
_LIVE_MODES = ("auto", "realtime")


def same_source(mode: str):
    return _LIVE_MODES if mode in _LIVE_MODES else (mode,)


def past_reports(task: Dict, days: float, specimen_id: Optional[str] = None) -> List[Dict]:
    """同类来源、同一被试件、时间窗内的历次报告（同一文件多次诊断只取最近一次），按时间从早到晚。
    被试泵出力只和该被试件自己的历史比；流量计等台架指标也按被试件分开（不同被试件的工况不同）。"""
    since = int((time.time() - days * 86400) * 1000)
    modes = same_source(task.get("mode", ""))
    latest: Dict[str, Dict] = {}
    for item in repo.list_reports(since=since, limit=300, exclude=task["task_id"]):
        if specimen_id and item.get("specimen_id") != specimen_id:
            continue
        if item["mode"] in modes and item["file_name"] != task.get("file_name"):
            latest[item["file_name"]] = item
    return [i["report"] for i in sorted(latest.values(), key=lambda i: i["updated_at"])]


def _attach_history(task: Dict, body: Dict) -> None:
    """长期漂移、质量流量计零点/标定拆分。失败不影响本次诊断。"""
    try:
        cfg = load_config()
        days = {**HISTORY_DEFAULTS, **cfg.get("history", {})}["window_days"]
        specimen_id = ((body.get("specimen") or {}).get("specimen") or {}).get("id")
        hist = analyze_history(body, past_reports(task, days, specimen_id), cfg)
    except Exception:
        logger.exception("历史趋势分析失败（不影响本次诊断）")
        return
    if hist:
        apply_history(body, hist)
