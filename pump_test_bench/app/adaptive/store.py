"""被试件档案、样本库、模型版本的存储（与诊断任务同一个 SQLite 数据库）。

表：
- specimens           被试件档案：名称、型号、编号、对应的数据目录、固定的通道、状态（学习中 / 已启用）、
                      重新学习的时刻、当前启用的模型；
- adaptive_samples    样本库：每个稳定段一条（来源文件、诊断任务、质量、诊断结论、用户标记、是否排除）；
- adaptive_models     模型版本：标准实验台数据拟合模型（全台一份）与各被试件模型，状态 active / candidate / archived / rejected；
- adaptive_settings   在台被试件、版本号（每次写入加 1，诊断时按它缓存计算结果）、是否已导入随代码提供的数据；
- task_feedback       用户对诊断报告的反馈（确认故障 / 误报 / 正常）。

数据库还没有初始化时（如单独调用诊断函数、测试），读操作使用由随代码提供的
config/adaptive_default.json 生成的内存数据库，不会在磁盘上创建文件；写操作总是写到真实数据库。
"""
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Dict, Iterator, List, Optional

from pump_test_bench.app.adaptive.config import DEFAULT_STATE

SCHEMA = """
CREATE TABLE IF NOT EXISTS specimens (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    model_code   TEXT,
    serial       TEXT,
    note         TEXT,
    directories  TEXT NOT NULL DEFAULT '[]',
    channel_map  TEXT NOT NULL DEFAULT '{}',
    state        TEXT NOT NULL DEFAULT 'learning',
    created_at   INTEGER NOT NULL,
    updated_at   INTEGER NOT NULL,
    reset_at     INTEGER NOT NULL DEFAULT 0,
    active_model INTEGER,
    sim_model    TEXT
);
CREATE TABLE IF NOT EXISTS adaptive_samples (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    specimen_id  TEXT NOT NULL,
    task_id      TEXT,
    file         TEXT NOT NULL,
    digest       TEXT NOT NULL UNIQUE,
    created_at   INTEGER NOT NULL,
    data         TEXT NOT NULL,
    quality_ok   INTEGER NOT NULL,
    diag_result  TEXT,
    health       TEXT NOT NULL DEFAULT 'unknown',
    label        TEXT NOT NULL DEFAULT '',
    excluded     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_samples_specimen ON adaptive_samples (specimen_id, created_at);
CREATE INDEX IF NOT EXISTS idx_samples_task ON adaptive_samples (task_id);
CREATE TABLE IF NOT EXISTS adaptive_models (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    kind         TEXT NOT NULL,
    specimen_id  TEXT,
    version      INTEGER NOT NULL,
    status       TEXT NOT NULL,
    trigger      TEXT,
    created_at   INTEGER NOT NULL,
    activated_at INTEGER,
    summary      TEXT,
    notes        TEXT,
    model        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_models_kind ON adaptive_models (kind, specimen_id, status);
CREATE TABLE IF NOT EXISTS adaptive_settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS task_feedback (
    task_id     TEXT PRIMARY KEY,
    verdict     TEXT NOT NULL,
    note        TEXT,
    operator    TEXT,
    created_at  INTEGER NOT NULL
);
"""

STATES = ("learning", "ready")
MODEL_STATUSES = ("active", "candidate", "archived", "rejected")
LABELS = ("", "healthy", "fault")
_lock = threading.RLock()
_memory: Optional[sqlite3.Connection] = None
_prepared: set = set()


def now_ms() -> int:
    return int(time.time() * 1000)


def _db_path() -> Optional[Path]:
    """数据库路径；没有服务配置（离线工具、单独调用诊断函数）时返回 None，读操作使用随代码提供的默认状态。"""
    from shared.config import get_settings
    try:
        return get_settings().db_path
    except Exception:
        return None


# --------------------------------------------------------------------------- 连接与初始化
def _seed(conn: sqlite3.Connection, path: Path = DEFAULT_STATE) -> None:
    """导入随代码提供的被试件、样本与模型（只在第一次初始化时）。"""
    if conn.execute("SELECT value FROM adaptive_settings WHERE key='seeded'").fetchone():
        return
    if path.is_file():
        state = json.loads(path.read_text(encoding="utf-8"))
        import_state(conn, state)
    conn.execute("INSERT OR REPLACE INTO adaptive_settings (key, value) VALUES ('seeded', ?)", (str(now_ms()),))
    conn.execute("INSERT OR REPLACE INTO adaptive_settings (key, value) VALUES ('revision', '1')")


def import_state(conn: sqlite3.Connection, state: Dict) -> None:
    for row in state.get("specimens", []):
        cols = list(row.keys())
        conn.execute(f"INSERT OR REPLACE INTO specimens ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                     [row[c] for c in cols])
    for row in state.get("samples", []):
        cols = list(row.keys())
        conn.execute(f"INSERT OR REPLACE INTO adaptive_samples ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                     [row[c] for c in cols])
    for row in state.get("models", []):
        cols = list(row.keys())
        conn.execute(f"INSERT OR REPLACE INTO adaptive_models ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                     [row[c] for c in cols])
    for key, value in (state.get("settings") or {}).items():
        conn.execute("INSERT OR REPLACE INTO adaptive_settings (key, value) VALUES (?, ?)", (key, value))


def export_state(conn: sqlite3.Connection) -> Dict:
    def rows(sql: str) -> List[Dict]:
        cur = conn.execute(sql)
        names = [d[0] for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]
    return {"specimens": rows("SELECT * FROM specimens ORDER BY created_at"),
            "samples": rows("SELECT * FROM adaptive_samples ORDER BY id"),
            "models": rows("SELECT * FROM adaptive_models ORDER BY id"),
            "settings": {}}


def _initialized(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
        try:
            row = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='adaptive_settings'").fetchone()
            if not row:
                return False
            return conn.execute("SELECT 1 FROM adaptive_settings WHERE key='seeded'").fetchone() is not None
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(specimens)").fetchall()}
    if "sim_model" not in cols:   # 旧数据库：被试件档案增加“仿真模型”（作为被试泵参照）
        conn.execute("ALTER TABLE specimens ADD COLUMN sim_model TEXT")
    _seed(conn)


def _memory_conn() -> sqlite3.Connection:
    global _memory
    with _lock:
        if _memory is None:
            conn = sqlite3.connect(":memory:", check_same_thread=False)
            conn.row_factory = sqlite3.Row
            init_schema(conn)
            conn.execute("UPDATE adaptive_settings SET value='default' WHERE key='revision'")
            conn.commit()
            _memory = conn
        return _memory


@contextmanager
def connect(write: bool = False) -> Iterator[sqlite3.Connection]:
    path = _db_path()
    if path is None and write:
        raise RuntimeError("没有服务配置（.env 中的 DB_PATH 等），无法写入被试件与模型数据")
    if not write and (path is None or (str(path) not in _prepared and not _initialized(path))):
        with _lock:
            yield _memory_conn()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    try:
        if str(path) not in _prepared:
            init_schema(conn)
            conn.commit()
            _prepared.add(str(path))
        yield conn
        if write:
            conn.execute("UPDATE adaptive_settings SET value = CAST(COALESCE(value, '0') AS INTEGER) + 1 "
                         "WHERE key='revision'")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    """服务启动时调用：建表并导入随代码提供的数据。"""
    with connect(write=True):
        pass


def reset_cache() -> None:
    """测试用：清除内存数据库与已初始化记录。"""
    global _memory
    with _lock:
        _memory = None
        _prepared.clear()


# --------------------------------------------------------------------------- 设置
def get_setting(key: str, default: Optional[str] = None) -> Optional[str]:
    with connect() as conn:
        row = conn.execute("SELECT value FROM adaptive_settings WHERE key=?", (key,)).fetchone()
    return row[0] if row and row[0] is not None else default


def set_setting(key: str, value: Optional[str]) -> None:
    with connect(write=True) as conn:
        conn.execute("INSERT OR REPLACE INTO adaptive_settings (key, value) VALUES (?, ?)", (key, value))


def revision() -> str:
    return f"{_db_path()}:{get_setting('revision', '0')}"


# --------------------------------------------------------------------------- 被试件
def _specimen(row: sqlite3.Row) -> Dict:
    d = dict(row)
    d["directories"] = json.loads(d.get("directories") or "[]")
    d["channel_map"] = json.loads(d.get("channel_map") or "{}")
    return d


def list_specimens() -> List[Dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM specimens ORDER BY created_at").fetchall()
    return [_specimen(r) for r in rows]


def get_specimen(specimen_id: str) -> Optional[Dict]:
    with connect() as conn:
        row = conn.execute("SELECT * FROM specimens WHERE id=?", (specimen_id,)).fetchone()
    return _specimen(row) if row else None


def create_specimen(specimen_id: str, name: str, model_code: str = "", serial: str = "", note: str = "",
                    directories: Optional[List[str]] = None, channel_map: Optional[Dict] = None) -> Dict:
    t = now_ms()
    with connect(write=True) as conn:
        conn.execute("INSERT INTO specimens (id, name, model_code, serial, note, directories, channel_map, state, "
                     "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (specimen_id, name, model_code, serial, note, json.dumps(directories or [], ensure_ascii=False),
                      json.dumps(channel_map or {}, ensure_ascii=False), "learning", t, t))
    return get_specimen(specimen_id)


def update_specimen(specimen_id: str, **fields) -> Dict:
    allowed = {"name", "model_code", "serial", "note", "directories", "channel_map", "state", "reset_at", "active_model",
               "sim_model"}
    sets, params = [], []
    for k, v in fields.items():
        if k not in allowed:
            raise ValueError(f"不能修改字段 {k}")
        if k in ("directories", "channel_map"):
            v = json.dumps(v, ensure_ascii=False)
        sets.append(f"{k}=?")
        params.append(v)
    if not sets:
        return get_specimen(specimen_id)
    with connect(write=True) as conn:
        conn.execute(f"UPDATE specimens SET {', '.join(sets)}, updated_at=? WHERE id=?", params + [now_ms(), specimen_id])
    return get_specimen(specimen_id)


def delete_specimen(specimen_id: str) -> None:
    with connect(write=True) as conn:
        conn.execute("DELETE FROM adaptive_samples WHERE specimen_id=?", (specimen_id,))
        conn.execute("DELETE FROM adaptive_models WHERE kind='specimen' AND specimen_id=?", (specimen_id,))
        conn.execute("DELETE FROM specimens WHERE id=?", (specimen_id,))


# --------------------------------------------------------------------------- 样本
def _sample(row: sqlite3.Row) -> Dict:
    d = dict(row)
    data = json.loads(d.pop("data"))
    d.update(data)
    d["quality_ok"] = bool(d["quality_ok"])
    d["excluded"] = bool(d["excluded"])
    return d


def trainable(sample: Dict) -> bool:
    """能否参与训练：质量合格、没被排除，并且是健康数据（用户标记优先，其次是诊断结论）。"""
    if not sample["quality_ok"] or sample["excluded"]:
        return False
    if sample.get("label"):
        return sample["label"] == "healthy"
    return sample.get("health") == "healthy"


def upsert_sample(specimen_id: str, file: str, sample: Dict, task_id: Optional[str] = None,
                  diag_result: Optional[str] = None, health: str = "unknown", label: str = "") -> int:
    """同一被试件、同一文件、同一时间段的样本只保留一条（重复诊断时更新诊断结论，保留用户标记）。"""
    digest = f"{specimen_id}|{file}|{sample['segment'][0]:.1f}"
    data = json.dumps(sample, ensure_ascii=False)
    with connect(write=True) as conn:
        row = conn.execute("SELECT id, label FROM adaptive_samples WHERE digest=?", (digest,)).fetchone()
        if row:
            conn.execute("UPDATE adaptive_samples SET task_id=COALESCE(?, task_id), data=?, quality_ok=?, "
                         "diag_result=COALESCE(?, diag_result), health=?, label=? WHERE id=?",
                         (task_id, data, int(sample["quality"]["ok"]), diag_result, health,
                          label or row["label"], row["id"]))
            return int(row["id"])
        cur = conn.execute("INSERT INTO adaptive_samples (specimen_id, task_id, file, digest, created_at, data, "
                           "quality_ok, diag_result, health, label) VALUES (?,?,?,?,?,?,?,?,?,?)",
                           (specimen_id, task_id, file, digest, now_ms(), data, int(sample["quality"]["ok"]),
                            diag_result, health, label))
        return int(cur.lastrowid)


def list_samples(specimen_id: Optional[str] = None, since: Optional[int] = None,
                 only_trainable: bool = False) -> List[Dict]:
    where, params = [], []
    if specimen_id:
        where.append("specimen_id=?")
        params.append(specimen_id)
    if since:
        where.append("created_at>=?")
        params.append(since)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    with connect() as conn:
        rows = conn.execute(f"SELECT * FROM adaptive_samples {clause} ORDER BY id", params).fetchall()
    out = [_sample(r) for r in rows]
    return [s for s in out if trainable(s)] if only_trainable else out


def update_sample(sample_id: int, excluded: Optional[bool] = None, label: Optional[str] = None) -> None:
    sets, params = [], []
    if excluded is not None:
        sets.append("excluded=?")
        params.append(int(bool(excluded)))
    if label is not None:
        if label not in LABELS:
            raise ValueError("label 只能是 healthy、fault 或空")
        sets.append("label=?")
        params.append(label)
    if not sets:
        return
    with connect(write=True) as conn:
        conn.execute(f"UPDATE adaptive_samples SET {', '.join(sets)} WHERE id=?", params + [sample_id])


def label_task_samples(task_id: str, label: str) -> int:
    with connect(write=True) as conn:
        return conn.execute("UPDATE adaptive_samples SET label=? WHERE task_id=?", (label, task_id)).rowcount


# --------------------------------------------------------------------------- 模型版本
def _model(row: sqlite3.Row, with_model: bool = True) -> Dict:
    d = dict(row)
    d["summary"] = json.loads(d["summary"]) if d.get("summary") else None
    d["notes"] = json.loads(d["notes"]) if d.get("notes") else []
    if with_model:
        d["model"] = json.loads(d["model"])
    else:
        d.pop("model", None)
    return d


def add_model(kind: str, model: Dict, summary: Dict, notes: List[str], status: str, trigger: str,
              specimen_id: Optional[str] = None) -> Dict:
    if status not in MODEL_STATUSES:
        raise ValueError(f"status 只能是 {', '.join(MODEL_STATUSES)}")
    with connect(write=True) as conn:
        v = conn.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM adaptive_models WHERE kind=? AND "
                         "COALESCE(specimen_id, '')=?", (kind, specimen_id or "")).fetchone()[0]
        if status == "candidate":  # 同时只保留一个待确认的候选版本
            conn.execute("UPDATE adaptive_models SET status='rejected' WHERE kind=? AND COALESCE(specimen_id, '')=? "
                         "AND status='candidate'", (kind, specimen_id or ""))
        cur = conn.execute("INSERT INTO adaptive_models (kind, specimen_id, version, status, trigger, created_at, "
                           "summary, notes, model) VALUES (?,?,?,?,?,?,?,?,?)",
                           (kind, specimen_id, v, "candidate" if status == "active" else status, trigger, now_ms(),
                            json.dumps(summary, ensure_ascii=False), json.dumps(notes, ensure_ascii=False),
                            json.dumps(model, ensure_ascii=False)))
        model_id = int(cur.lastrowid)
    if status == "active":
        activate_model(model_id)
    return get_model(model_id)


def get_model(model_id: int, with_model: bool = True) -> Optional[Dict]:
    with connect() as conn:
        row = conn.execute("SELECT * FROM adaptive_models WHERE id=?", (model_id,)).fetchone()
    return _model(row, with_model) if row else None


def active_model(kind: str, specimen_id: Optional[str] = None) -> Optional[Dict]:
    with connect() as conn:
        row = conn.execute("SELECT * FROM adaptive_models WHERE kind=? AND COALESCE(specimen_id, '')=? AND "
                           "status='active' ORDER BY activated_at DESC LIMIT 1", (kind, specimen_id or "")).fetchone()
    return _model(row) if row else None


def list_models(kind: str, specimen_id: Optional[str] = None) -> List[Dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM adaptive_models WHERE kind=? AND COALESCE(specimen_id, '')=? "
                            "ORDER BY version DESC", (kind, specimen_id or "")).fetchall()
    return [_model(r, with_model=False) for r in rows]


def activate_model(model_id: int) -> Dict:
    """启用某个版本（候选版本确认、或回滚到旧版本）：同类原来启用的版本改为 archived。"""
    m = get_model(model_id, with_model=False)
    if not m:
        raise ValueError(f"模型版本不存在：{model_id}")
    with connect(write=True) as conn:
        conn.execute("UPDATE adaptive_models SET status='archived' WHERE kind=? AND COALESCE(specimen_id, '')=? "
                     "AND status='active'", (m["kind"], m["specimen_id"] or ""))
        conn.execute("UPDATE adaptive_models SET status='active', activated_at=? WHERE id=?", (now_ms(), model_id))
        if m["kind"] == "specimen":
            conn.execute("UPDATE specimens SET state='ready', active_model=?, updated_at=? WHERE id=?",
                         (model_id, now_ms(), m["specimen_id"]))
    return get_model(model_id, with_model=False)


def reject_model(model_id: int) -> None:
    with connect(write=True) as conn:
        conn.execute("UPDATE adaptive_models SET status='rejected' WHERE id=? AND status='candidate'", (model_id,))


# --------------------------------------------------------------------------- 反馈
def set_feedback(task_id: str, verdict: str, note: str, operator: str) -> Dict:
    with connect(write=True) as conn:
        conn.execute("INSERT OR REPLACE INTO task_feedback (task_id, verdict, note, operator, created_at) "
                     "VALUES (?,?,?,?,?)", (task_id, verdict, note, operator, now_ms()))
    return get_feedback(task_id)


def get_feedback(task_id: str) -> Optional[Dict]:
    with connect() as conn:
        row = conn.execute("SELECT * FROM task_feedback WHERE task_id=?", (task_id,)).fetchone()
    return dict(row) if row else None


def list_feedback(verdict: Optional[str] = None) -> List[Dict]:
    with connect() as conn:
        if verdict:
            rows = conn.execute("SELECT * FROM task_feedback WHERE verdict=? ORDER BY created_at", (verdict,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM task_feedback ORDER BY created_at").fetchall()
    return [dict(r) for r in rows]
