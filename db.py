"""数据库、配置和加密工具。"""
from __future__ import annotations

import os
import secrets
import sqlite3
from contextlib import closing
from pathlib import Path

from cryptography.fernet import Fernet
from werkzeug.security import generate_password_hash

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)
DB_PATH = DATA_DIR / "app.db"
FERNET_KEY_PATH = DATA_DIR / "fernet.key"
FLASK_SECRET_PATH = DATA_DIR / "flask_secret.key"


def _load_or_create(path: Path, factory) -> bytes:
    if not path.exists():
        path.write_bytes(factory())
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return path.read_bytes()


FERNET = Fernet(_load_or_create(FERNET_KEY_PATH, Fernet.generate_key))
FLASK_SECRET = _load_or_create(FLASK_SECRET_PATH, lambda: secrets.token_bytes(32))


def encrypt_text(text: str) -> str:
    if not text:
        return ""
    return FERNET.encrypt(text.encode("utf-8")).decode("ascii")


def decrypt_text(token: str) -> str:
    if not token:
        return ""
    try:
        return FERNET.decrypt(token.encode("ascii")).decode("utf-8")
    except Exception:
        return ""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token TEXT UNIQUE NOT NULL,
    student_no TEXT NOT NULL,
    student_name TEXT NOT NULL,
    host_ip TEXT NOT NULL,
    ssh_port INTEGER NOT NULL,
    ssh_user TEXT NOT NULL,
    ssh_password_enc TEXT NOT NULL DEFAULT '',
    log_source TEXT NOT NULL DEFAULT 'ssh',
    demo_log TEXT NOT NULL DEFAULT '',
    uploaded_log TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued',
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    duration_seconds REAL,
    log_text TEXT,
    log_error TEXT,
    ai_level TEXT,
    ai_score INTEGER,
    is_ai INTEGER,
    evidence TEXT,
    dimensions TEXT,
    metrics TEXT,
    analysis_mode TEXT,
    llm_model TEXT,
    llm_error TEXT
);

CREATE TABLE IF NOT EXISTS appeals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    submission_id INTEGER NOT NULL UNIQUE,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    teacher_score INTEGER,
    teacher_comment TEXT,
    reviewed_at TEXT,
    FOREIGN KEY (submission_id) REFERENCES submissions(id)
);

-- 学生名单：名单不为空时，只有名单内学号 + 姓名一致的学生才能提交检测
CREATE TABLE IF NOT EXISTS roster (
    student_no TEXT PRIMARY KEY,
    student_name TEXT NOT NULL,
    class_name TEXT NOT NULL DEFAULT ''
);

-- 老师给个别学生单独设置的检测次数（没有记录的学生用全局默认值）
CREATE TABLE IF NOT EXISTS student_quota (
    student_no TEXT PRIMARY KEY,
    max_attempts INTEGER NOT NULL
);
"""

DEFAULT_MAX_ATTEMPTS = 3

DEFAULT_SETTINGS = {
    "llm_enabled": "1",
    "llm_provider": "deepseek",
    "llm_base_url": "https://api.deepseek.com/v1",
    "llm_model": "deepseek-chat",
    "llm_api_key": "",
    "admin_password_hash": generate_password_hash("admin123", method="pbkdf2:sha256"),
    "max_attempts": str(DEFAULT_MAX_ATTEMPTS),   # 每个学生默认的检测次数
}


MIGRATIONS = {
    "result_file_name": "TEXT NOT NULL DEFAULT ''",   # 学生上传的实验结果原始文件名
    "result_file_path": "TEXT NOT NULL DEFAULT ''",   # 保存到 data/uploads 下的相对路径
    "verdict_reason": "TEXT",
    "stage": "TEXT NOT NULL DEFAULT ''",   # 检测进度：connect / collect / rules / llm / done
    "ai_mode": "TEXT NOT NULL DEFAULT ''",  # AI 参与方式：AI 直接操作 / AI 给命令·学生执行 / 疑似 AI 直接操作 / 未发现
    # 老师人工复核：最终反馈状态（空 = 沿用系统结论）、复核意见、复核时间；重新判定不会清掉
    "teacher_feedback": "TEXT NOT NULL DEFAULT ''",
    "teacher_note": "TEXT NOT NULL DEFAULT ''",
    "teacher_reviewed_at": "TEXT NOT NULL DEFAULT ''",
    # 虚拟机身份特征（JSON，见 vm_identity），用来发现多个学号共用一台虚拟机
    "vm_ids": "TEXT NOT NULL DEFAULT ''",
}


def init_db() -> None:
    with closing(connect()) as conn:
        conn.executescript(SCHEMA)
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(submissions)")}
        for col, ddl in MIGRATIONS.items():
            if col not in cols:
                conn.execute("ALTER TABLE submissions ADD COLUMN %s %s" % (col, ddl))
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)",
                (key, value),
            )
        conn.commit()


def get_settings() -> dict:
    with closing(connect()) as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    return {row["key"]: row["value"] for row in rows}


def set_settings(items: dict) -> None:
    with closing(connect()) as conn:
        for key, value in items.items():
            conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )
        conn.commit()


def get_default_attempts() -> int:
    try:
        return max(1, int(get_settings().get("max_attempts", DEFAULT_MAX_ATTEMPTS)))
    except ValueError:
        return DEFAULT_MAX_ATTEMPTS


# 计入检测次数的提交：已提交检测（排队/检测中/已完成），但连接虚拟机失败、疑似使用他人虚拟机的不算；系统异常（failed）也不算
NOCONN_VERDICT = "无法链接虚拟机"     # 与 analyzer.VERDICT_NOCONN 一致
SHARED_VERDICT = "疑似使用他人虚拟机"  # 与 analyzer.VERDICT_SHARED 一致
COUNTED_SQL = ("status IN ('queued','running','done') AND COALESCE(ai_level,'') NOT IN ('%s','%s')"
               % (NOCONN_VERDICT, SHARED_VERDICT))


def roster_count(conn) -> int:
    return conn.execute("SELECT COUNT(*) FROM roster").fetchone()[0]


def roster_lookup(conn, student_no: str):
    return conn.execute("SELECT * FROM roster WHERE student_no=?", (student_no,)).fetchone()


def normalize_name(name: str) -> str:
    """比较姓名时忽略空格（含全角空格）和姓名中间的点的写法差异。"""
    return "".join((name or "").split()).replace("·", "·").replace("•", "·").replace(".", "·")


def replace_roster(rows: list[tuple[str, str, str]], append: bool = False) -> int:
    """导入名单：rows 为 (学号, 姓名, 班级)。append=False 时先清空旧名单。返回写入条数。"""
    with closing(connect()) as conn:
        if not append:
            conn.execute("DELETE FROM roster")
        for no, name, cls in rows:
            conn.execute(
                "INSERT INTO roster(student_no, student_name, class_name) VALUES(?, ?, ?) "
                "ON CONFLICT(student_no) DO UPDATE SET student_name=excluded.student_name, "
                "class_name=excluded.class_name",
                (no, name, cls),
            )
        conn.commit()
    return len(rows)


def attempt_info(conn, student_no: str) -> dict:
    """学生的检测次数：limit 上限、used 已用、remaining 剩余、custom 是否单独设置过、running 是否有进行中的检测。"""
    row = conn.execute("SELECT max_attempts FROM student_quota WHERE student_no=?", (student_no,)).fetchone()
    custom = row is not None
    limit = row["max_attempts"] if custom else get_default_attempts()
    used = conn.execute("SELECT COUNT(*) FROM submissions WHERE student_no=? AND " + COUNTED_SQL,
                        (student_no,)).fetchone()[0]
    running = conn.execute("SELECT COUNT(*) FROM submissions WHERE student_no=? AND status IN ('queued','running')",
                           (student_no,)).fetchone()[0]
    return {"limit": limit, "used": used, "remaining": max(0, limit - used),
            "custom": custom, "running": running > 0}


def set_student_attempts(student_no: str, max_attempts: int | None) -> None:
    """单独设置某学生的检测次数；None 表示恢复使用全局默认值。"""
    with closing(connect()) as conn:
        if max_attempts is None:
            conn.execute("DELETE FROM student_quota WHERE student_no=?", (student_no,))
        else:
            conn.execute(
                "INSERT INTO student_quota(student_no, max_attempts) VALUES(?, ?) "
                "ON CONFLICT(student_no) DO UPDATE SET max_attempts=excluded.max_attempts",
                (student_no, max_attempts),
            )
        conn.commit()


def get_llm_settings() -> dict:
    s = get_settings()
    return {
        "enabled": s.get("llm_enabled", "1") == "1",
        "provider": s.get("llm_provider", "deepseek"),
        "base_url": s.get("llm_base_url", ""),
        "model": s.get("llm_model", ""),
        "api_key": decrypt_text(s.get("llm_api_key", "")),
    }


def save_llm_settings(provider: str, base_url: str, model: str, api_key: str | None,
                      enabled: bool) -> None:
    items = {
        "llm_provider": provider,
        "llm_base_url": base_url.strip(),
        "llm_model": model.strip(),
        "llm_enabled": "1" if enabled else "0",
    }
    if api_key is not None and api_key != "":
        items["llm_api_key"] = encrypt_text(api_key.strip())
    set_settings(items)
