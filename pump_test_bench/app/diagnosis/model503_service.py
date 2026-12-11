"""503 诊断模型的页面接口：模型信息与版本、后台训练、启用版本、诊断方案的可选项。"""
import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from pump_test_bench.app.diagnosis import model503 as m5
from pump_test_bench.app.diagnosis import scheme as scheme_mod

logger = logging.getLogger(__name__)
_lock = threading.Lock()
_job: Dict = {}


def _summary(m: Dict, active: Optional[int]) -> Dict:
    errs = {c: o.get("sigma") for c, o in (m.get("outputs") or {}).items()}
    return {"version": int(m.get("version", 0)), "created": m.get("created"), "samples": m.get("samples"),
            "builtin": bool(m.get("builtin")), "active": int(m.get("version", 0)) == active,
            "data_dirs": m.get("data_dirs") or [], "errors": errs, "comparison": m.get("comparison")}


def status() -> Dict:
    active = m5.active_model()
    av = int(active.get("version", 0)) if active else None
    with _lock:
        job = dict(_job)
    return {"model": m5.describe(active), "versions": [_summary(m, av) for m in m5.versions()],
            "job": job or None, "default_dirs": m5.load_cfg()["training"]["dirs"],
            "collected": m5.collected_summary()}


def _pct(v) -> str:
    return "—" if v is None else f"{v * 100:.2f}%"


def _run(dirs: List[Path], user: str, include_collected: bool = False) -> None:
    def progress(i: int, n: int) -> None:
        with _lock:
            _job.update(done=i, total=n, message=f"读取数据 {i}/{n}")
    try:
        model = m5.train(dirs, progress, include_collected=include_collected)
        model["trained_by"] = user
        cmp_ = model.get("comparison")
        activate = not cmp_ or cmp_["better"]
        m5.save(model, activate=activate)
        if cmp_:
            detail = "；".join(f"{r['column']} {_pct(r['new'])}（v{cmp_['against']} {_pct(r['old'])}）" for r in cmp_["rows"])
        else:
            detail = ""
        if activate:
            msg = f"已训练 v{model['version']} 并启用（合格样本 {model['samples']} 个）"
        else:
            msg = (f"已训练 v{model['version']}（合格样本 {model['samples']} 个），误差没有比当前启用的 v{cmp_['against']} 小，"
                   f"未启用；确认需要时可在版本列表中启用")
        if detail:
            msg += f"。误差：{detail}"
        with _lock:
            _job.update(state="done", version=model["version"], activated=activate, message=msg)
        logger.info("用户 %s 训练 503 诊断模型 v%s：%s", user, model["version"], [str(d) for d in dirs])
    except Exception as exc:
        logger.exception("训练 503 诊断模型失败")
        with _lock:
            _job.update(state="failed", message=str(exc))


def start_train(dirs: List[Path], user: str, include_collected: bool = False) -> Dict:
    if not dirs and not include_collected:
        raise ValueError("请选择训练数据目录")
    with _lock:
        if _job.get("state") == "running":
            raise RuntimeError("正在训练，请等待完成")
        _job.clear()
        _job.update(state="running", started=datetime.now().strftime("%Y-%m-%d %H:%M:%S"), done=0, total=0,
                    message="准备读取数据", dirs=[str(d) for d in dirs])
    threading.Thread(target=_run, args=(dirs, user, include_collected), daemon=True).start()
    return dict(_job)


def resolve_training_dir(directory: str) -> Path:
    """训练数据目录：完整路径（不在已登记的数据目录内时自动登记），或数据目录 / 程序目录下的文件夹名。"""
    from shared.config import REPO_ROOT
    from shared.paths import PathNotAllowed, allowed_roots, register_data_dir
    text = str(directory or "").strip().strip('"')
    if not text:
        raise PathNotAllowed("请填写训练数据目录")
    path = Path(text).expanduser()
    if path.is_absolute():
        if not path.is_dir():
            raise PathNotAllowed(f"目录不存在或无法访问：{text}")
        return register_data_dir(str(path))
    for root in list(allowed_roots()) + [REPO_ROOT]:
        cand = (root / path).resolve()
        if cand.is_dir():
            return cand
    raise PathNotAllowed(f"找不到目录：{text}（请填写完整路径，如 D:\\试验数据\\正常数据）")


def check_dir(directory: str) -> Dict:
    path = resolve_training_dir(directory)
    n = len(m5._files([path]))
    if not n:
        raise ValueError(f"目录中没有数据文件（.txt / .xlsx）：{path}")
    return {"path": str(path), "files": n}


def clear_collected() -> Dict:
    return {"cleared": m5.clear_collected()}


def activate(version: int) -> Dict:
    return _summary(m5.activate(version), int(version))


def scheme_options() -> Dict:
    active = m5.active_model()
    name = m5.load_cfg()["name"]
    vs = m5.versions()
    opts = [{"value": "active", "label": f"当前启用的版本（v{active.get('version', 0)}）" if active else "当前启用的版本",
             "available": bool(active)}]
    for m in vs:
        opts.append({"value": int(m.get("version", 0)),
                     "label": f"v{m.get('version', 0)}（{m.get('created', '')[:10]}）", "available": True})
    return {"scheme": scheme_mod.effective(saved_scheme=scheme_mod.saved()), "default": scheme_mod.DEFAULT,
            "name": name, "options": {"version": opts},
            "modes": {"decisive": "参与结论", "reference": "仅作参考", "off": "关闭"}}
