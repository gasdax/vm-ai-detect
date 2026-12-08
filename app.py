"""系统运维课程期末作业防 AI 作弊系统。

运行：python app.py
默认地址：http://127.0.0.1:5000
管理员：/admin/login    默认密码 admin123（首次登录后请在设置页修改）
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import secrets
import threading
import time
import webbrowser
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import wraps
from pathlib import Path

from flask import (
    Flask,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from werkzeug.security import check_password_hash, generate_password_hash

import analyzer
import db
import llm_client
import log_fetcher
import vm_identity

BASE_DIR = Path(__file__).resolve().parent
SAMPLE_DIR = BASE_DIR / "sample_logs"
SAMPLE_LOGS = {
    "ai_heavy": "是AI生成示例（全程1秒一条、零报错、复合命令）",
    "ai_light": "是AI生成示例（有快速段和复合命令，也有报错调试）",
    "ai_tool": "是AI生成示例（命令里调用了 AI 工具）",
    "ai_agent": "是AI生成示例（AI 代理直接操作虚拟机，学生没动手）",
    "human": "不是AI生成示例（间隔正常、有报错和重试）",
    "uncertain": "无法判定示例（只有命令、无时间戳无输出）",
}
TIME_LIMIT_SECONDS = 180
UPLOAD_DIR = db.DATA_DIR / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)
RESULT_EXTS = {".pdf", ".doc", ".docx", ".txt", ".md", ".png", ".jpg", ".jpeg", ".zip", ".rar", ".7z", ".log"}

app = Flask(__name__)
app.secret_key = db.FLASK_SECRET
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024
try:
    app.json.ensure_ascii = False
except Exception:
    pass
db.init_db()
app.jinja_env.globals["verdict_class"] = lambda v: {
    "是AI生成": "badge-heavy", "不是AI生成": "badge-human",
    "无法判定": "badge-light", "无法链接虚拟机": "badge-noconn", "疑似使用他人虚拟机": "badge-shared",
}.get(v or "", "badge-noconn")
app.jinja_env.globals["can_rejudge"] = lambda row: can_rejudge(row)
app.jinja_env.globals["verdict_tone"] = lambda v: {
    "是AI生成": "v-ai", "不是AI生成": "v-human",
    "无法判定": "v-unknown", "无法链接虚拟机": "v-noconn", "疑似使用他人虚拟机": "v-shared",
}.get(v or "", "v-noconn")

def system_feedback_of(row) -> str:
    """系统（规则/大模型）给出的反馈状态，不含老师复核；未完成的返回空字符串。"""
    if row["status"] != "done":
        return ""
    return analyzer.feedback_status(row["ai_level"], row["ai_mode"])


def teacher_feedback_of(row) -> str:
    """老师人工复核定下的反馈状态；没复核过返回空字符串。"""
    if row["status"] != "done" or "teacher_feedback" not in row.keys():
        return ""
    return row["teacher_feedback"] or ""


def feedback_of(row) -> str:
    """最终反馈状态：老师复核过以老师为准，否则用系统结论。"""
    return teacher_feedback_of(row) or system_feedback_of(row)


# 老师复核可以选的最终状态（「无法连接」没有采集记录，不能人工改判）
TEACHER_FEEDBACKS = (analyzer.FB_SELF, analyzer.FB_ASSIST, analyzer.FB_AUTO)

app.jinja_env.globals["feedback_of"] = feedback_of
app.jinja_env.globals["system_feedback_of"] = system_feedback_of
app.jinja_env.globals["teacher_feedback_of"] = teacher_feedback_of
app.jinja_env.globals["TEACHER_FEEDBACKS"] = TEACHER_FEEDBACKS
app.jinja_env.globals["feedback_class"] = lambda f: {
    analyzer.FB_AUTO: "badge-agent", analyzer.FB_ASSIST: "badge-heavy",
    analyzer.FB_SELF: "badge-human", analyzer.FB_REVIEW: "badge-light",
    analyzer.FB_NOCONN: "badge-noconn", analyzer.FB_SHARED: "badge-shared",
}.get(f or "", "badge-noconn")
app.jinja_env.globals["feedback_tone"] = lambda f: {
    analyzer.FB_AUTO: "v-ai", analyzer.FB_ASSIST: "v-ai", analyzer.FB_SELF: "v-human",
    analyzer.FB_REVIEW: "v-unknown", analyzer.FB_NOCONN: "v-noconn", analyzer.FB_SHARED: "v-shared",
}.get(f or "", "v-noconn")
executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="analysis")


def shared_vm_info(row) -> dict:
    """疑似使用他人虚拟机时，这台虚拟机的主人信息（只给老师看）；其他情况返回 {}。"""
    if row["ai_level"] != analyzer.VERDICT_SHARED or not row["metrics"]:
        return {}
    try:
        return (json.loads(row["metrics"]) or {}).get("shared_vm") or {}
    except ValueError:
        return {}


def shared_owner_text(row) -> str:
    info = shared_vm_info(row)
    if not info:
        return ""
    return "【虚拟机主人】%s %s（%s 首次用这台虚拟机检测；相同特征：%s）" % (
        info.get("owner_no", ""), info.get("owner_name", ""), info.get("owner_time", ""), info.get("matched", ""))


app.jinja_env.globals["shared_vm_info"] = shared_vm_info


def is_counted(row) -> bool:
    """这条提交是否计入检测次数（连接虚拟机失败、疑似使用他人虚拟机、系统异常不算）。"""
    return row["status"] in ("queued", "running", "done") and \
        (row["ai_level"] or "") not in (analyzer.VERDICT_NOCONN, analyzer.VERDICT_SHARED)


def attempt_numbers(rows) -> dict[int, int]:
    """每条计入次数的提交是该学生的第几次检测：{submission_id: n}。"""
    seen: dict[str, int] = {}
    result = {}
    for r in sorted(rows, key=lambda x: x["id"]):
        if is_counted(r):
            seen[r["student_no"]] = seen.get(r["student_no"], 0) + 1
            result[r["id"]] = seen[r["student_no"]]
    return result


# ---------------- 通用工具 ----------------

def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def admin_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not session.get("admin"):
            return redirect(url_for("admin_login", next=request.path))
        return view(*args, **kwargs)

    return wrapper


def get_submission(token: str | None = None, sid: int | None = None):
    with db.closing(db.connect()) as conn:
        if token:
            return conn.execute("SELECT * FROM submissions WHERE token=?", (token,)).fetchone()
        return conn.execute("SELECT * FROM submissions WHERE id=?", (sid,)).fetchone()


def get_appeal(submission_id: int):
    with db.closing(db.connect()) as conn:
        return conn.execute(
            "SELECT * FROM appeals WHERE submission_id=?", (submission_id,)
        ).fetchone()


def elapse_seconds(created_at: str) -> float:
    created = parse_time(created_at)
    return max(0.0, (datetime.now() - created).total_seconds()) if created else 0.0


# ---------------- 后台检测 ----------------

OUTPUT_DIR = BASE_DIR / "output"
OUTPUT_DIR.mkdir(exist_ok=True)
OUTPUT_CSV = OUTPUT_DIR / "检测结果汇总.csv"
_csv_lock = threading.Lock()


CSV_HEADER = ["完成时间", "学号", "姓名", "虚拟机", "反馈状态", "判定结果", "AI参与方式", "置信度",
              "判定理由", "实验结果文件", "详细依据"]
# 旧版 CSV 缺的列：(列名, 插在哪一列之前)，补空值保持新旧行对齐
CSV_ADDED_COLS = [("AI参与方式", "置信度"), ("反馈状态", "判定结果")]


def _migrate_csv() -> None:
    if not OUTPUT_CSV.exists():
        return
    with open(OUTPUT_CSV, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.reader(f))
    if not rows:
        return
    changed = False
    for col, before in CSV_ADDED_COLS:
        if col in rows[0] or before not in rows[0]:
            continue
        pos = rows[0].index(before)
        rows[0].insert(pos, col)
        for r in rows[1:]:
            if len(r) >= pos:
                r.insert(pos, "")
        changed = True
    if changed:
        with open(OUTPUT_CSV, "w", newline="", encoding="utf-8-sig") as f:
            csv.writer(f).writerows(rows)


def output_result(submission_id: int) -> None:
    """每完成一条检测，就把结果追加到 output/检测结果汇总.csv，并打印到控制台，方便老师直接查看。"""
    row = get_submission(sid=submission_id)
    if not row:
        return
    evidence = json.loads(row["evidence"]) if row["evidence"] else []
    line = [
        row["finished_at"] or now_str(), row["student_no"], row["student_name"],
        "%s:%s" % (row["host_ip"], row["ssh_port"]), feedback_of(row),
        row["ai_level"] or "", row["ai_mode"] or "",
        row["ai_score"] if row["ai_score"] is not None else "",
        row["verdict_reason"] or "", row["result_file_name"] or "",
        " | ".join(evidence + ([shared_owner_text(row)] if shared_owner_text(row) else []))
        if row["ai_level"] != analyzer.VERDICT_NOCONN else (row["log_error"] or ""),
    ]
    with _csv_lock:
        _migrate_csv()
        new = not OUTPUT_CSV.exists()
        with open(OUTPUT_CSV, "a", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            if new:
                w.writerow(CSV_HEADER)
            w.writerow(line)
    print("[检测完成] %s %s → %s（%s）" % (row["student_no"], row["student_name"], feedback_of(row), row["verdict_reason"] or ""), flush=True)


def _save_verdict(conn, submission_id, started, *, verdict, confidence=None, reason="",
                  log_text=None, log_error=None, evidence=None, dimensions=None,
                  metrics=None, mode="rule", model="", llm_error=None, ai_mode=""):
    conn.execute(
        """UPDATE submissions SET status='done', finished_at=?, duration_seconds=?,
           log_text=?, log_error=?, ai_level=?, ai_score=?, is_ai=?, verdict_reason=?,
           evidence=?, dimensions=?, metrics=?, analysis_mode=?, llm_model=?, llm_error=?, ai_mode=?
           WHERE id=?""",
        (
            now_str(), round(time.time() - started, 2), log_text, log_error,
            verdict, confidence, 1 if verdict == analyzer.VERDICT_AI else 0, reason,
            json.dumps(evidence or [], ensure_ascii=False),
            json.dumps(dimensions or [], ensure_ascii=False),
            json.dumps(metrics or {}, ensure_ascii=False),
            mode, model, llm_error, ai_mode or "", submission_id,
        ),
    )
    conn.commit()


STAGE_MIN_SECONDS = 1.2   # 每个阶段至少停留的时间，让学生能看清检测进度


def _set_stage(conn, submission_id: int, stage: str, since: float | None = None) -> float:
    """更新检测进度；since 为上一阶段开始时间，不足 STAGE_MIN_SECONDS 时稍等片刻。"""
    if since is not None:
        wait = STAGE_MIN_SECONDS - (time.time() - since)
        if wait > 0:
            time.sleep(wait)
    conn.execute("UPDATE submissions SET stage=? WHERE id=?", (stage, submission_id))
    conn.commit()
    return time.time()


def _previous_check_times(conn, row) -> list[float]:
    """本系统以前登录过这台虚拟机的时间（同 IP + 端口 + 账号），用来排除系统自己留下的 SSH 登录记录。"""
    times = []
    for r in conn.execute(
        "SELECT started_at FROM submissions WHERE id != ? AND log_source='ssh' AND host_ip=? "
        "AND ssh_port=? AND ssh_user=? AND started_at IS NOT NULL",
        (row["id"], row["host_ip"], row["ssh_port"], row["ssh_user"]),
    ):
        try:
            times.append(datetime.strptime(r["started_at"], "%Y-%m-%d %H:%M:%S").timestamp())
        except (TypeError, ValueError):
            pass
    return times


def _judge_and_save(conn, submission_id: int, started: float, log_text: str, vm_checked: bool,
                    t: float | None = None, note: str | None = None) -> None:
    """规则引擎 + 大模型复核，保存结论。t 为上一阶段开始时间（None 表示不做进度动画，用于老师重新判定）。"""
    # ---------- 第 2 步：规则引擎 ----------
    t = _set_stage(conn, submission_id, "rules", t)
    rule_result = analyzer.analyze_log(log_text, vm_checked=vm_checked)

    # ---------- 第 3 步：调用大模型复核 ----------
    t = _set_stage(conn, submission_id, "llm", t)
    settings = db.get_llm_settings()
    llm_error = None
    llm_result = None
    mode = "rule"
    if settings["enabled"]:
        try:
            llm_result = llm_client.analyze_with_llm(settings, log_text, rule_result)
            mode = "llm"
        except Exception as exc:
            llm_error = str(exc)

    verdict = rule_result["verdict"]
    confidence = rule_result["confidence"]
    reason = rule_result["reason"]
    evidence = ([note] if note else []) + list(rule_result["evidence"])
    ai_mode = rule_result["ai_mode"]
    agent_hit = ai_mode in (analyzer.MODE_AGENT, analyzer.MODE_PARTIAL)
    insufficient = rule_result["metrics"]["command_count"] < analyzer.MIN_COMMANDS \
        and not rule_result["metrics"]["ai_strong"] and not agent_hit
    if llm_result:
        llm_evidence = ["【大模型】" + e for e in llm_result["evidence"]]
        if insufficient:
            # 样本太少时不允许大模型给出确定结论
            evidence += llm_evidence + ["样本不足，最终结论保持「无法判定」"]
        elif llm_result["verdict"] == verdict:
            evidence += llm_evidence
            if llm_result.get("confidence") is not None and confidence is not None:
                confidence = round((confidence + llm_result["confidence"]) / 2)
        else:
            # 规则与大模型不一致：以证据更强的一方为准，均不确定时给“无法判定”
            evidence += llm_evidence
            evidence.append("规则引擎结论「%s」与大模型结论「%s」不一致" % (verdict, llm_result["verdict"]))
            if rule_result["metrics"]["ai_strong"] or agent_hit:
                pass  # 有 AI 工具 / AI 直接操作的直接证据，维持规则结论
            else:
                verdict, confidence = analyzer.VERDICT_UNKNOWN, None
                reason = "规则引擎与大模型结论不一致，需老师人工复核"
                if ai_mode == analyzer.MODE_PASTE:
                    ai_mode = analyzer.MODE_NONE
        if llm_result.get("summary"):
            evidence.append("【大模型总结】" + llm_result["summary"])

    _save_verdict(
        conn, submission_id, started, verdict=verdict, confidence=confidence,
        reason=reason, log_text=log_text, evidence=evidence,
        dimensions=rule_result["dimensions"], metrics=rule_result["metrics"],
        mode=mode, model=settings.get("model", "") if mode == "llm" else "",
        llm_error=llm_error, ai_mode=ai_mode,
    )


_vm_lock = threading.Lock()


def _check_shared_vm(conn, row, vm_ids: dict, started: float, log_text: str) -> bool:
    """记录这次检测的虚拟机身份；这台虚拟机已归属其他学号时，判为「疑似使用他人虚拟机」并返回 True。

    加锁保证两个学号同时用同一台虚拟机提交时，只有先登记的那个算主人。
    """
    if not vm_ids:
        return False
    with _vm_lock:
        prior = conn.execute(
            "SELECT id, student_no, student_name, created_at, ai_level, vm_ids FROM submissions "
            "WHERE id != ? AND vm_ids != '' AND status IN ('running','done') ORDER BY id",
            (row["id"],),
        ).fetchall()
        owner, keys = vm_identity.find_owner(prior, row["student_no"], vm_ids, analyzer.VERDICT_SHARED)
        conn.execute("UPDATE submissions SET vm_ids=? WHERE id=?",
                     (json.dumps(vm_ids, ensure_ascii=False), row["id"]))
        conn.commit()
    if owner is None:
        return False
    # 学生能看到 evidence，这里不写主人是谁；主人信息只放 metrics，老师在详情页看
    _save_verdict(
        conn, row["id"], started, verdict=analyzer.VERDICT_SHARED,
        reason=analyzer.SHARED_VM_MESSAGE, log_text=log_text,
        evidence=[analyzer.SHARED_VM_MESSAGE,
                  "这台虚拟机已被其他学号用于检测（相同特征：%s），本次未做 AI 检测，也不计入检测次数"
                  % vm_identity.describe(keys)],
        metrics={"shared_vm": {
            "owner_id": owner["id"], "owner_no": owner["student_no"],
            "owner_name": owner["student_name"], "owner_time": owner["created_at"],
            "matched": vm_identity.describe(keys),
        }},
    )
    return True


def run_analysis(submission_id: int) -> None:
    started = time.time()
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM submissions WHERE id=?", (submission_id,)).fetchone()
        if not row:
            return
        conn.execute(
            "UPDATE submissions SET status='running', started_at=?, stage='connect' WHERE id=?",
            (now_str(), submission_id),
        )
        conn.commit()
        t = time.time()

        # ---------- 第 1 步：进入虚拟机采集证据 ----------
        log_text = ""
        vm_checked = False
        try:
            if row["log_source"] == "demo":
                name = row["demo_log"]
                if name not in SAMPLE_LOGS:
                    raise ValueError("未知的示例日志")
                log_text = (SAMPLE_DIR / (name + ".log")).read_text(encoding="utf-8")
            elif row["log_source"] == "upload":
                log_text = row["uploaded_log"] or ""
            else:
                password = db.decrypt_text(row["ssh_password_enc"])
                log_text, vm_ids = log_fetcher.fetch_vm(
                    row["host_ip"], row["ssh_port"], row["ssh_user"], password,
                    self_times=_previous_check_times(conn, row),
                )
                vm_checked = True
                if _check_shared_vm(conn, row, vm_ids, started, log_text):
                    output_result(submission_id)
                    return
        except log_fetcher.FetchError as exc:
            if exc.vm_ids and _check_shared_vm(conn, row, exc.vm_ids, started, ""):
                output_result(submission_id)
                return
            if exc.kind == "connect":
                _save_verdict(conn, submission_id, started, verdict=analyzer.VERDICT_NOCONN,
                              reason=str(exc), log_error=str(exc),
                              evidence=["【连接虚拟机】失败：%s" % exc])
            else:
                _save_verdict(conn, submission_id, started, verdict=analyzer.VERDICT_UNKNOWN,
                              reason=str(exc), log_error=str(exc),
                              evidence=["【读取虚拟机】%s" % exc])
            output_result(submission_id)
            return

        if not log_text.strip():
            _save_verdict(conn, submission_id, started, verdict=analyzer.VERDICT_UNKNOWN,
                          reason="没有读取到任何日志内容", evidence=["没有读取到任何日志内容"])
            output_result(submission_id)
            return

        t = _set_stage(conn, submission_id, "collect", t)

        _judge_and_save(conn, submission_id, started, log_text, vm_checked, t)
        output_result(submission_id)
    except Exception as exc:
        try:
            conn.execute(
                "UPDATE submissions SET status='failed', finished_at=?, duration_seconds=?, log_error=? WHERE id=?",
                (now_str(), round(time.time() - started, 2), "系统异常：%s" % exc, submission_id),
            )
            conn.commit()
        except Exception:
            pass
    finally:
        conn.close()


def can_rejudge(row) -> bool:
    """有采集记录的已完成提交才能重新判定（连不上虚拟机的没有记录，只能让学生重新提交）。"""
    return row["status"] == "done" and bool((row["log_text"] or "").strip())


def rejudge(submission_id: int) -> None:
    """老师触发：用已保存的虚拟机采集记录，按最新规则（+ 大模型）重新判定，不再登录虚拟机。"""
    started = time.time()
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM submissions WHERE id=?", (submission_id,)).fetchone()
        if not row or not (row["log_text"] or "").strip():
            return
        if row["ai_level"] == analyzer.VERDICT_SHARED:
            owner = (json.loads(row["metrics"] or "{}") or {}).get("shared_vm") or {}
            note = "【老师放行】%s 老师确认这是本人的虚拟机（原判定：疑似使用 %s %s 的虚拟机），按规则做 AI 检测；" \
                   "之后本学号再用这台虚拟机提交不再拦截" % (
                       now_str(), owner.get("owner_no", "—"), owner.get("owner_name", ""))
        else:
            note = "【重新判定】%s 老师按最新规则重新判定（原结论：%s%s）" % (
                now_str(), row["ai_level"] or "—",
                "，AI 参与方式：%s" % row["ai_mode"] if row["ai_mode"] else "")
        conn.execute("UPDATE submissions SET status='running', stage='rules' WHERE id=?", (submission_id,))
        conn.commit()
        try:
            _judge_and_save(conn, submission_id, started, row["log_text"],
                            row["log_source"] == "ssh", None, note)
        except Exception as exc:
            # 失败时保留原结论
            conn.execute("UPDATE submissions SET status='done', stage='done', llm_error=? WHERE id=?",
                         ("重新判定失败：%s" % exc, submission_id))
            conn.commit()
            return
        output_result(submission_id)
    finally:
        conn.close()


# ---------------- 学生端 ----------------

@app.route("/")
def index():
    return render_template("index.html", samples=SAMPLE_LOGS, max_attempts=db.get_default_attempts())


@app.route("/submit", methods=["POST"])
def submit():
    student_no = (request.form.get("student_no") or "").strip()
    student_name = (request.form.get("student_name") or "").strip()
    host_ip = (request.form.get("host_ip") or "").strip()
    port_text = (request.form.get("ssh_port") or "22").strip()
    ssh_user = (request.form.get("ssh_user") or "").strip()
    ssh_password = request.form.get("ssh_password") or ""
    log_source = request.form.get("log_source") or "ssh"

    errors = []
    if not student_no:
        errors.append("请填写学号")
    if not student_name:
        errors.append("请填写姓名")
    if not host_ip:
        errors.append("请填写本地电脑 IP（10 网段开头）")
    elif log_source == "ssh" and not re.fullmatch(r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}", host_ip):
        errors.append("本地电脑 IP 必须是 10 网段（以 10. 开头），具体参考实验四第 4 小任务")
    try:
        ssh_port = int(port_text)
        if not (1 <= ssh_port <= 65535):
            raise ValueError
    except ValueError:
        ssh_port = 0
        errors.append("虚拟机远程登录端口必须是 1-65535 的数字")
    if log_source == "ssh":
        if not ssh_user:
            errors.append("请填写虚拟机登录账号")
        if not ssh_password:
            errors.append("请填写虚拟机登录密码")

    demo_log = ""
    uploaded_log = ""
    if log_source == "demo":
        demo_log = (request.form.get("demo_log") or "").strip()
        if demo_log not in SAMPLE_LOGS:
            errors.append("请选择一个示例日志")
    elif log_source == "upload":
        file = request.files.get("log_file")
        if file and file.filename:
            raw = file.read()
            if len(raw) > 3 * 1024 * 1024:
                errors.append("日志文件不能超过 3MB")
            else:
                uploaded_log = raw.decode("utf-8", errors="replace")
        else:
            uploaded_log = (request.form.get("log_text") or "").strip()
        if not uploaded_log:
            errors.append("请上传日志文件或粘贴日志内容")

    # 实验结果文件（必填）
    result_file = request.files.get("result_file")
    result_bytes, result_name = b"", ""
    if not result_file or not result_file.filename:
        errors.append("请上传实验结果文件（实验报告/截图/压缩包）")
    else:
        result_name = Path(result_file.filename).name[:120]
        ext = Path(result_name).suffix.lower()
        if ext not in RESULT_EXTS:
            errors.append("实验结果文件格式不支持，允许：" + " ".join(sorted(RESULT_EXTS)))
        else:
            result_bytes = result_file.read()
            if not result_bytes:
                errors.append("实验结果文件是空的")

    # 学生名单：导入了名单时，只有名单内学号 + 姓名一致的才能检测（提示里不透露名单上的姓名）
    if student_no and student_name:
        with db.closing(db.connect()) as conn:
            if db.roster_count(conn):
                member = db.roster_lookup(conn, student_no)
                if not member or db.normalize_name(member["student_name"]) != db.normalize_name(student_name):
                    errors.insert(0, "学号或姓名不在本课程学生名单中，不能检测。请检查学号、姓名是否填写正确（与教务名单一致）；确认无误仍提示的请联系老师。")

    if errors:
        for err in errors:
            flash(err, "error")
        return redirect(url_for("index"))

    # 检测次数：提交了检测算一次；连接虚拟机失败、系统异常不算。上一次还在检测中时不能再提交。
    with db.closing(db.connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")   # 加写锁，防止同一学生连点两次同时通过次数检查
        info = db.attempt_info(conn, student_no)
        if info["running"]:
            conn.rollback()
            flash("你上一次的检测还在进行中，请等它完成后再提交。", "error")
            return redirect(url_for("index"))
        if info["remaining"] <= 0:
            conn.rollback()
            flash("你的 %d 次检测机会已经用完，不能再提交；如有异议请在结果页提交申诉，或联系老师。" % info["limit"], "error")
            return redirect(url_for("index"))

        token = secrets.token_urlsafe(18)
        saved_rel = "%s_%s%s" % (re.sub(r"[^\w-]", "_", student_no), token[:8], Path(result_name).suffix.lower())
        (UPLOAD_DIR / saved_rel).write_bytes(result_bytes)
        cur = conn.execute(
            """INSERT INTO submissions
               (token, student_no, student_name, host_ip, ssh_port, ssh_user,
                ssh_password_enc, log_source, demo_log, uploaded_log, status, created_at,
                result_file_name, result_file_path)
               VALUES (?,?,?,?,?,?,?,?,?,?, 'queued', ?, ?, ?)""",
            (
                token,
                student_no,
                student_name,
                host_ip,
                ssh_port,
                ssh_user,
                db.encrypt_text(ssh_password),
                log_source,
                demo_log,
                uploaded_log,
                now_str(),
                result_name,
                saved_rel,
            ),
        )
        submission_id = cur.lastrowid
        conn.commit()

    executor.submit(run_analysis, submission_id)
    return redirect(url_for("result", token=token))


def _result_payload(row) -> dict:
    elapsed = elapse_seconds(row["created_at"])
    return {
        "status": row["status"],
        "feedback": feedback_of(row),
        "stage": row["stage"] or "connect",
        "elapsed": round(elapsed, 1),
        "remaining": max(0, TIME_LIMIT_SECONDS - int(elapsed)),
        "verdict": row["ai_level"],
        "confidence": row["ai_score"],
        "reason": row["verdict_reason"],
        "ai_mode": row["ai_mode"],
        "is_ai": bool(row["is_ai"]) if row["is_ai"] is not None else None,
        "evidence": json.loads(row["evidence"]) if row["evidence"] else [],
        "dimensions": json.loads(row["dimensions"]) if row["dimensions"] else [],
        "analysis_mode": row["analysis_mode"],
        "duration": row["duration_seconds"],
        "error": row["log_error"] if row["status"] == "failed" else None,
    }


@app.route("/result/<token>")
def result(token):
    row = get_submission(token=token)
    if not row:
        abort(404)
    appeal = get_appeal(row["id"])
    with db.closing(db.connect()) as conn:
        attempts = db.attempt_info(conn, row["student_no"])
        nth = conn.execute(
            "SELECT COUNT(*) FROM submissions WHERE student_no=? AND id<=? AND " + db.COUNTED_SQL,
            (row["student_no"], row["id"]),
        ).fetchone()[0] if is_counted(row) else None
        latest = conn.execute("SELECT MAX(id) FROM submissions WHERE student_no=?",
                              (row["student_no"],)).fetchone()[0]
    return render_template(
        "result.html",
        sub=row,
        appeal=appeal,
        data=_result_payload(row),
        limit=TIME_LIMIT_SECONDS,
        attempts=attempts,
        nth=nth,
        is_latest=(latest == row["id"]),
    )


@app.route("/api/result/<token>")
def api_result(token):
    row = get_submission(token=token)
    if not row:
        return jsonify({"error": "not found"}), 404
    return jsonify(_result_payload(row))


@app.route("/appeal/<token>", methods=["POST"])
def submit_appeal(token):
    row = get_submission(token=token)
    if not row:
        abort(404)
    if row["status"] != "done":
        flash("检测尚未完成，暂时不能提交申诉。", "error")
        return redirect(url_for("result", token=token))
    content = (request.form.get("content") or "").strip()
    if len(content) < 5:
        flash("申诉说明太短了，请写清楚你的理由。", "error")
        return redirect(url_for("result", token=token))
    if len(content) > 2000:
        content = content[:2000]
    with db.closing(db.connect()) as conn:
        exists = conn.execute(
            "SELECT id FROM appeals WHERE submission_id=?", (row["id"],)
        ).fetchone()
        if exists:
            flash("你已经提交过申诉，请等待老师复核。", "error")
        else:
            conn.execute(
                "INSERT INTO appeals(submission_id, content, created_at, status) VALUES(?,?,?,'pending')",
                (row["id"], content, now_str()),
            )
            conn.commit()
            flash("申诉已提交，老师会在后台人工复核。", "ok")
    return redirect(url_for("result", token=token))


# ---------------- 管理端 ----------------

@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        password = request.form.get("password") or ""
        settings = db.get_settings()
        if check_password_hash(settings.get("admin_password_hash", ""), password):
            session["admin"] = True
            session.permanent = False
            target = request.args.get("next") or url_for("admin_dashboard")
            if not target.startswith("/admin"):
                target = url_for("admin_dashboard")
            return redirect(target)
        flash("密码不正确。", "error")
    return render_template("admin_login.html")


@app.route("/admin/logout")
def admin_logout():
    session.pop("admin", None)
    return redirect(url_for("admin_login"))


@app.route("/admin")
@admin_required
def admin_dashboard():
    with db.closing(db.connect()) as conn:
        rows = conn.execute(
            """SELECT s.*, a.status AS appeal_status, a.teacher_score
               FROM submissions s LEFT JOIN appeals a ON a.submission_id=s.id
               ORDER BY s.id DESC"""
        ).fetchall()
    # 统计按学生算：每个学生只看最新一次提交
    latest: dict[str, int] = {}
    for r in rows:
        latest[r["student_no"]] = max(latest.get(r["student_no"], 0), r["id"])
    latest_ids = set(latest.values())
    stats = {"total": len(rows), "students": len(latest), "finished": 0, "appeals": 0,
             "auto": 0, "assist": 0, "self": 0, "review": 0, "noconn": 0, "shared": 0,
             "partial": 0, "suspect": 0}
    key = {
        analyzer.FB_AUTO: "auto", analyzer.FB_ASSIST: "assist", analyzer.FB_SELF: "self",
        analyzer.FB_REVIEW: "review", analyzer.FB_NOCONN: "noconn", analyzer.FB_SHARED: "shared",
    }
    for r in rows:
        if r["id"] in latest_ids and r["status"] == "done":
            stats["finished"] += 1
            stats[key[feedback_of(r)]] += 1
            if r["ai_mode"] == analyzer.MODE_PARTIAL:
                stats["partial"] += 1
            elif r["ai_mode"] == analyzer.MODE_SUSPECT:
                stats["suspect"] += 1
        if r["appeal_status"] == "pending":
            stats["appeals"] += 1
    with db.closing(db.connect()) as conn:
        quotas = {q["student_no"]: q["max_attempts"]
                  for q in conn.execute("SELECT student_no, max_attempts FROM student_quota")}
        roster_size = db.roster_count(conn)
    return render_template("admin_dashboard.html", rows=rows, stats=stats, latest_ids=latest_ids,
                           roster_size=roster_size,
                           nth=attempt_numbers(rows), quotas=quotas,
                           default_attempts=db.get_default_attempts())


@app.route("/admin/submission/<int:sid>")
@admin_required
def admin_submission(sid):
    row = get_submission(sid=sid)
    if not row:
        abort(404)
    appeal = get_appeal(sid)
    dimensions = json.loads(row["dimensions"]) if row["dimensions"] else []
    evidence = json.loads(row["evidence"]) if row["evidence"] else []
    metrics = json.loads(row["metrics"]) if row["metrics"] else {}
    with db.closing(db.connect()) as conn:
        attempts = db.attempt_info(conn, row["student_no"])
        history = conn.execute(
            "SELECT * FROM submissions WHERE student_no=? ORDER BY id", (row["student_no"],)
        ).fetchall()
        vm_ids = vm_identity.load(row["vm_ids"])
        same_vm = [
            r for r in conn.execute(
                "SELECT * FROM submissions WHERE student_no != ? AND vm_ids != '' ORDER BY id",
                (row["student_no"],))
            if vm_ids and vm_identity.is_same_vm(vm_ids, vm_identity.load(r["vm_ids"]))
        ]
    return render_template(
        "admin_detail.html",
        sub=row,
        appeal=appeal,
        dimensions=dimensions,
        evidence=evidence,
        metrics=metrics,
        attempts=attempts,
        history=history,
        nth=attempt_numbers(history),
        default_attempts=db.get_default_attempts(),
        vm_ids=vm_ids,
        same_vm=same_vm,
    )


# ---------------- 学生名单 ----------------

ROSTER_NO_RE = re.compile(r"^[A-Za-z0-9_-]{2,32}$")


def _cell_text(value) -> str:
    """Excel 单元格转文本：学号存成数字时去掉 .0，科学计数法也还原成整数。"""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return "".join(str(value).split()) if not isinstance(value, str) else value.strip()


def _table_rows(filename: str, raw: bytes, text: str) -> list[list[str]]:
    """把上传的 xlsx / csv / txt，或粘贴的文字，统一成二维文本表格。"""
    if filename.lower().endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        rows = [[_cell_text(v) for v in row] for row in ws.iter_rows(values_only=True)]
        wb.close()
        return rows
    if raw:
        for enc in ("utf-8-sig", "gbk"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
    rows = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        parts = re.split(r"\s*[,，\t;；]\s*", line) if re.search(r"[,，\t;；]", line) else line.split()
        rows.append([p.strip().strip('"') for p in parts])
    return rows


def parse_roster(rows: list[list[str]]) -> tuple[list[tuple[str, str, str]], list[str]]:
    """从表格里找出 (学号, 姓名, 班级)。有「学号」「姓名」表头就按表头取列，没有就当第 1 列学号、第 2 列姓名。"""
    no_col, name_col, cls_col, start = 0, 1, None, 0
    for i, row in enumerate(rows[:10]):
        cells = [c.replace(" ", "") for c in row]
        nos = [j for j, c in enumerate(cells) if c in ("学号", "学生学号", "学籍号")]
        names = [j for j, c in enumerate(cells) if c in ("姓名", "学生姓名", "名字")]
        if nos and names:
            no_col, name_col, start = nos[0], names[0], i + 1
            cls = [j for j, c in enumerate(cells) if c in ("班级", "行政班", "教学班", "专业班级")]
            cls_col = cls[0] if cls else None
            break
    found: dict[str, tuple[str, str, str]] = {}
    bad = []
    for row in rows[start:]:
        if len(row) <= max(no_col, name_col):
            if any(row):
                bad.append(" ".join(row))
            continue
        no, name = row[no_col].strip(), "".join(row[name_col].split())
        if not no and not name:
            continue
        if not ROSTER_NO_RE.fullmatch(no) or not name:
            bad.append(" ".join(c for c in row if c))
            continue
        cls = row[cls_col].strip() if cls_col is not None and len(row) > cls_col else ""
        found[no] = (no, name, cls)
    return list(found.values()), bad


@app.route("/admin/roster")
@admin_required
def admin_roster():
    with db.closing(db.connect()) as conn:
        roster = conn.execute("SELECT * FROM roster ORDER BY class_name, student_no").fetchall()
        subs = conn.execute("SELECT * FROM submissions ORDER BY id").fetchall()
    latest = {}
    for s in subs:
        latest[s["student_no"]] = s
    names = {r["student_no"]: r["student_name"] for r in roster}
    # 名单外的提交（导入名单前提交的，或学号/姓名对不上的），每个学号只列最新一次
    outside = [s for no, s in latest.items()
               if roster and (no not in names or db.normalize_name(names[no]) != db.normalize_name(s["student_name"]))]
    submitted = sum(1 for r in roster if r["student_no"] in latest)
    return render_template("admin_roster.html", roster=roster, latest=latest, outside=outside,
                           submitted=submitted)


@app.route("/admin/roster/import", methods=["POST"])
@admin_required
def admin_roster_import():
    file = request.files.get("roster_file")
    filename, raw = "", b""
    if file and file.filename:
        filename = file.filename
        raw = file.read()
        if len(raw) > 5 * 1024 * 1024:
            flash("名单文件不能超过 5MB。", "error")
            return redirect(url_for("admin_roster"))
        if not filename.lower().endswith((".xlsx", ".xlsm", ".csv", ".txt")):
            flash("名单文件只支持 .xlsx / .csv / .txt（旧版 .xls 请在 Excel 里另存为 .xlsx）。", "error")
            return redirect(url_for("admin_roster"))
    text = request.form.get("roster_text") or ""
    if not raw and not text.strip():
        flash("请上传名单文件，或把名单粘贴到文本框里。", "error")
        return redirect(url_for("admin_roster"))
    try:
        rows, bad = parse_roster(_table_rows(filename, raw, text))
    except Exception as exc:
        flash("名单文件读取失败：%s" % exc, "error")
        return redirect(url_for("admin_roster"))
    if not rows:
        flash("没有从名单里识别出学号和姓名。请确认有「学号」「姓名」两列（或第 1 列学号、第 2 列姓名）。", "error")
        return redirect(url_for("admin_roster"))
    append = request.form.get("mode") == "append"
    n = db.replace_roster(rows, append=append)
    msg = "已%s %d 名学生。" % ("追加/更新" if append else "导入名单，共", n)
    if bad:
        msg += "有 %d 行无法识别已跳过（如：%s）。" % (len(bad), "；".join(bad[:3])[:120])
    flash(msg, "ok")
    return redirect(url_for("admin_roster"))


@app.route("/admin/roster/clear", methods=["POST"])
@admin_required
def admin_roster_clear():
    db.replace_roster([], append=False)
    flash("已清空学生名单：现在任何学号都能提交检测。", "ok")
    return redirect(url_for("admin_roster"))


@app.route("/admin/roster/delete", methods=["POST"])
@admin_required
def admin_roster_delete():
    student_no = (request.form.get("student_no") or "").strip()
    with db.closing(db.connect()) as conn:
        conn.execute("DELETE FROM roster WHERE student_no=?", (student_no,))
        conn.commit()
    flash("已从名单中移除学号 %s。" % student_no, "ok")
    return redirect(url_for("admin_roster"))


@app.route("/admin/roster/template")
@admin_required
def admin_roster_template():
    wb = Workbook()
    ws = wb.active
    ws.title = "学生名单"
    ws.append(["学号", "姓名", "班级"])
    ws.append(["2023010101", "张三", "计算机2301"])
    ws.append(["2023010102", "李四", "计算机2301"])
    for col, width in zip("ABC", (16, 12, 16)):
        ws.column_dimensions[col].width = width
    for cell in ws["A"]:
        cell.number_format = "@"
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name="学生名单模板.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@app.route("/admin/student_attempts", methods=["POST"])
@admin_required
def admin_student_attempts():
    """单独设置某个学生的检测次数；留空恢复默认。"""
    student_no = (request.form.get("student_no") or "").strip()
    text = (request.form.get("max_attempts") or "").strip()
    back = request.form.get("back") or url_for("admin_dashboard")
    if not back.startswith("/admin"):
        back = url_for("admin_dashboard")
    if not student_no:
        flash("缺少学号。", "error")
        return redirect(back)
    if not text:
        db.set_student_attempts(student_no, None)
        flash("学号 %s 已恢复使用默认检测次数（%d 次）。" % (student_no, db.get_default_attempts()), "ok")
        return redirect(back)
    try:
        value = int(text)
        if not (1 <= value <= 99):
            raise ValueError
    except ValueError:
        flash("检测次数必须是 1-99 的整数。", "error")
        return redirect(back)
    db.set_student_attempts(student_no, value)
    flash("学号 %s 的检测次数已设为 %d 次。" % (student_no, value), "ok")
    return redirect(back)


@app.route("/admin/submission/<int:sid>/rejudge", methods=["POST"])
@admin_required
def admin_rejudge(sid):
    row = get_submission(sid=sid)
    if not row:
        abort(404)
    if not can_rejudge(row):
        flash("这条提交没有虚拟机采集记录（或还在检测中），无法重新判定；连不上虚拟机的请让学生重新提交。", "error")
    elif row["ai_level"] == analyzer.VERDICT_SHARED:
        executor.submit(rejudge, sid)
        flash("已放行：按本人的虚拟机做 AI 检测（不会再登录虚拟机），之后该学号再用这台虚拟机提交不再拦截。稍后刷新查看结果。", "ok")
    else:
        executor.submit(rejudge, sid)
        flash("已开始按最新规则重新判定（不会再登录虚拟机），通常几秒内完成，稍后刷新页面查看。", "ok")
    return redirect(url_for("admin_submission", sid=sid))


@app.route("/admin/rejudge", methods=["POST"])
@admin_required
def admin_rejudge_many():
    ids = sorted({int(x) for x in request.form.getlist("ids") if str(x).strip().isdigit()})
    if not ids:
        flash("请先勾选要重新判定的学生。", "error")
        return redirect(url_for("admin_dashboard"))
    ok, skipped, shared = 0, 0, 0
    for sid in ids:
        row = get_submission(sid=sid)
        if row and row["ai_level"] == analyzer.VERDICT_SHARED:
            shared += 1   # 疑似他人虚拟机要老师在详情页逐个确认放行，批量操作不放行
        elif row and can_rejudge(row):
            executor.submit(rejudge, sid)
            ok += 1
        else:
            skipped += 1
    msg = "已开始重新判定 %d 名学生，稍后刷新查看结果。" % ok
    if skipped:
        msg += "另有 %d 名没有采集记录（如连不上虚拟机）或还在检测中，已跳过。" % skipped
    if shared:
        msg += "%d 名疑似使用他人虚拟机，需在详情页逐个确认放行，已跳过。" % shared
    flash(msg, "ok" if ok else "error")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/submission/<int:sid>/teacher_review", methods=["POST"])
@admin_required
def admin_teacher_review(sid):
    """老师复核（含学生申诉）：给出最终反馈状态（覆盖系统结论）、复核意见，有申诉时同时记评分并标为已处理；
    teacher_feedback 为空表示撤销复核、恢复系统结论。"""
    row = get_submission(sid=sid)
    if not row:
        abort(404)
    back = url_for("admin_submission", sid=sid) + "#teacher-review"
    if row["status"] != "done" or system_feedback_of(row) == analyzer.FB_NOCONN:
        flash("这条提交没有完成检测（或连不上虚拟机），无法人工复核。", "error")
        return redirect(back)
    if system_feedback_of(row) == analyzer.FB_SHARED:
        flash("这条提交疑似使用他人虚拟机，没有做 AI 检测；确认是本人的虚拟机请先点「放行并检测」。", "error")
        return redirect(back)
    final = (request.form.get("teacher_feedback") or "").strip()
    note = (request.form.get("teacher_note") or "").strip()[:500]
    if final and final not in TEACHER_FEEDBACKS:
        flash("请选择最终结果。", "error")
        return redirect(back)
    appeal = get_appeal(sid)
    score = None
    score_text = (request.form.get("teacher_score") or "").strip()
    if final and appeal and score_text:
        try:
            score = int(score_text)
            if not (0 <= score <= 100):
                raise ValueError
        except ValueError:
            flash("老师最终评分必须是 0-100 的整数。", "error")
            return redirect(back)
    with db.closing(db.connect()) as conn:
        conn.execute(
            "UPDATE submissions SET teacher_feedback=?, teacher_note=?, teacher_reviewed_at=? WHERE id=?",
            (final, note if final else "", now_str() if final else "", sid),
        )
        if final and appeal:
            conn.execute(
                """UPDATE appeals SET status='reviewed', teacher_score=?, teacher_comment=?,
                   reviewed_at=? WHERE submission_id=?""",
                (score, note, now_str(), sid),
            )
        conn.commit()
    if final:
        flash("复核已保存，最终结果为「%s」，学生页面和总览已同步。" % final, "ok")
    else:
        flash("已撤销人工复核，恢复系统结论「%s」。" % system_feedback_of(row), "ok")
    return redirect(back)

def _export_rows(ids: list[int] | None = None):
    sql = """SELECT s.*, a.status AS appeal_status, a.teacher_score, a.teacher_comment
             FROM submissions s LEFT JOIN appeals a ON a.submission_id=s.id"""
    args: tuple = ()
    if ids:
        sql += " WHERE s.id IN (%s)" % ",".join("?" * len(ids))
        args = tuple(ids)
    sql += " ORDER BY s.student_no, s.id"
    with db.closing(db.connect()) as conn:
        return conn.execute(sql, args).fetchall()


@app.route("/admin/export.xlsx")
@admin_required
def admin_export():
    buf = io.BytesIO(build_summary_xlsx(_export_rows()))
    filename = "AI检测汇总_%s.xlsx" % datetime.now().strftime("%Y%m%d_%H%M")
    return send_file(
        buf,
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def _safe_name(text: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", (text or "").strip()).strip("_") or "未命名"


def render_report(row) -> str:
    """生成单个学生的检测报告（独立 HTML，可直接打印成 PDF）。"""
    appeal = get_appeal(row["id"])
    return render_template(
        "report.html",
        sub=row,
        appeal=appeal,
        tone=app.jinja_env.globals["feedback_tone"](feedback_of(row)),
        dimensions=json.loads(row["dimensions"]) if row["dimensions"] else [],
        evidence=json.loads(row["evidence"]) if row["evidence"] else [],
        generated_at=now_str(),
        result_file_in_zip=bool(row["result_file_path"]) and (UPLOAD_DIR / row["result_file_path"]).exists(),
    )


def build_export_zip(rows) -> bytes:
    """一个学生一个文件夹：检测报告.html、虚拟机采集记录.txt、实验结果原文件；根目录附汇总表。"""
    buf = io.BytesIO()
    used: set[str] = set()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("检测结果汇总.xlsx", build_summary_xlsx(rows))
        for r in rows:
            folder = "%s_%s" % (_safe_name(r["student_no"]), _safe_name(r["student_name"]))
            if folder in used:
                folder += "_提交%d" % r["id"]
            used.add(folder)
            zf.writestr(folder + "/检测报告.html", render_report(r))
            log = r["log_text"] or ("（没有采集到记录）" + ("\n原因：" + r["log_error"] if r["log_error"] else ""))
            zf.writestr(folder + "/虚拟机采集记录.txt", log)
            if r["result_file_path"]:
                src = (UPLOAD_DIR / r["result_file_path"]).resolve()
                if UPLOAD_DIR.resolve() in src.parents and src.exists():
                    zf.write(src, folder + "/实验结果_" + _safe_name(r["result_file_name"] or src.name))
    return buf.getvalue()


@app.route("/admin/export.zip", methods=["GET", "POST"])
@admin_required
def admin_export_zip():
    raw = request.values.getlist("ids") or (request.values.get("ids_csv") or "").split(",")
    ids = sorted({int(x) for x in raw if str(x).strip().isdigit()})
    rows = _export_rows(ids or None)
    if not rows:
        flash("没有可导出的提交记录。", "error")
        return redirect(url_for("admin_dashboard"))
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    if len(rows) == 1:
        name = "检测报告_%s_%s_%s.zip" % (_safe_name(rows[0]["student_no"]), _safe_name(rows[0]["student_name"]), stamp)
    elif ids:
        name = "检测报告_选中%d人_%s.zip" % (len(rows), stamp)
    else:
        name = "检测报告_全部%d人_%s.zip" % (len(rows), stamp)
    return send_file(io.BytesIO(build_export_zip(rows)), as_attachment=True,
                     download_name=name, mimetype="application/zip")


@app.route("/admin/submission/<int:sid>/report")
@admin_required
def admin_report(sid):
    row = _export_rows([sid])
    if not row:
        abort(404)
    return render_report(row[0])


def build_summary_xlsx(rows) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "AI检测汇总"
    headers = [
        "学号", "姓名", "第几次检测", "虚拟机", "反馈状态", "判定结果", "AI参与方式", "置信度", "判定理由",
        "详细依据", "实验结果文件", "提交时间", "检测用时(秒)", "申诉状态", "老师最终评分",
        "老师复核",
    ]
    nth = attempt_numbers(rows)
    ws.append(headers)
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="4472C4")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border

    fills = {
        analyzer.FB_ASSIST: "F8CBAD", analyzer.FB_SELF: "C6EFCE",
        analyzer.FB_REVIEW: "FFEB9C", analyzer.FB_NOCONN: "D9D9D9", analyzer.FB_SHARED: "D9C3E9",
    }
    for r in rows:
        if r["status"] == "done":
            verdict = r["ai_level"] or "-"
            evidence = "\n".join(json.loads(r["evidence"])) if r["evidence"] else ""
            if shared_owner_text(r):
                evidence += "\n" + shared_owner_text(r)
        elif r["status"] == "failed":
            verdict = "检测失败"
            evidence = r["log_error"] or ""
        else:
            verdict = "检测中"
            evidence = ""
        appeal_status = {"pending": "待复核", "reviewed": "已复核"}.get(
            r["appeal_status"], "无申诉"
        )
        fb = feedback_of(r) or verdict
        ws.append([
            r["student_no"], r["student_name"],
            ("第 %d 次" % nth[r["id"]]) if r["id"] in nth else "不计次数",
            "%s:%s" % (r["host_ip"], r["ssh_port"]), fb,
            verdict, (r["ai_mode"] or "-") if r["status"] == "done" else "-",
            r["ai_score"] if r["ai_score"] is not None else "-",
            r["verdict_reason"] or "", evidence, r["result_file_name"] or "",
            r["created_at"], r["duration_seconds"] or "-", appeal_status,
            r["teacher_score"] if r["teacher_score"] is not None else "-",
            ("已复核为「%s」（系统原结论：%s）%s" % (
                teacher_feedback_of(r), system_feedback_of(r),
                ("；" + r["teacher_note"]) if r["teacher_note"] else "",
            )) if teacher_feedback_of(r) else "-",
        ])
        c = ws.cell(row=ws.max_row, column=5)
        if fb == analyzer.FB_AUTO:
            c.fill = PatternFill("solid", fgColor="C00000")
            c.font = Font(bold=True, color="FFFFFF")
        elif fb in fills:
            c.fill = PatternFill("solid", fgColor=fills[fb])

    widths = [14, 10, 10, 20, 14, 12, 18, 8, 40, 80, 24, 20, 12, 10, 12, 36]
    for i, width in enumerate(widths):
        ws.column_dimensions[chr(65 + i)].width = width
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
            cell.border = border
    ws.freeze_panes = "A2"

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@app.route("/admin/settings", methods=["GET", "POST"])
@admin_required
def admin_settings():
    if request.method == "POST":
        provider = request.form.get("provider") or "deepseek"
        base_url = (request.form.get("base_url") or "").strip()
        model = (request.form.get("model") or "").strip()
        api_key = request.form.get("api_key")
        enabled = request.form.get("enabled") == "1"
        if provider in llm_client.PROVIDERS and llm_client.PROVIDERS[provider]["fixed_url"]:
            base_url = llm_client.PROVIDERS[provider]["base_url"]   # OpenCode 地址由系统固定
        if provider not in llm_client.PROVIDERS:
            flash("大模型来源只能是 DeepSeek、OpenCode 或本地部署。", "error")
        elif not base_url.startswith(("http://", "https://")):
            flash("接口地址必须以 http:// 或 https:// 开头。", "error")
        elif not model:
            flash("请填写模型名称。", "error")
        else:
            db.save_llm_settings(provider, base_url, model, api_key, enabled)
            flash("大模型配置已保存，检测逻辑和提示词保持不变。", "ok")
        return redirect(url_for("admin_settings"))

    settings = db.get_llm_settings()
    stored = db.get_settings()
    with db.closing(db.connect()) as conn:
        quotas = conn.execute("SELECT student_no, max_attempts FROM student_quota ORDER BY student_no").fetchall()
    return render_template(
        "admin_settings.html",
        settings=settings,
        has_key=bool(stored.get("llm_api_key")),
        prompt=llm_client.SYSTEM_PROMPT,
        providers=llm_client.PROVIDERS,
        max_attempts=db.get_default_attempts(),
        quotas=quotas,
    )


@app.route("/admin/settings/attempts", methods=["POST"])
@admin_required
def admin_settings_attempts():
    text = (request.form.get("max_attempts") or "").strip()
    try:
        value = int(text)
        if not (1 <= value <= 99):
            raise ValueError
    except ValueError:
        flash("默认检测次数必须是 1-99 的整数。", "error")
        return redirect(url_for("admin_settings"))
    db.set_settings({"max_attempts": value})
    flash("每个学生的默认检测次数已改为 %d 次（单独设置过的学生不受影响）。" % value, "ok")
    return redirect(url_for("admin_settings"))


@app.route("/admin/settings/test", methods=["POST"])
@admin_required
def admin_settings_test():
    payload = request.get_json(silent=True) or {}
    stored = db.get_llm_settings()
    settings = {
        "provider": payload.get("provider") or stored["provider"],
        "base_url": (payload.get("base_url") or stored["base_url"]).strip(),
        "model": (payload.get("model") or stored["model"]).strip(),
        "api_key": (payload.get("api_key") or "").strip() or stored["api_key"],
    }
    try:
        result = llm_client.test_connection(settings)
        return jsonify(result)
    except llm_client.LLMError as exc:
        return jsonify({"ok": False, "error": str(exc)})
    except Exception as exc:
        return jsonify({"ok": False, "error": "测试失败：%s" % exc})


@app.route("/admin/password", methods=["POST"])
@admin_required
def admin_password():
    current = request.form.get("current_password") or ""
    new = request.form.get("new_password") or ""
    confirm = request.form.get("confirm_password") or ""
    settings = db.get_settings()
    if not check_password_hash(settings.get("admin_password_hash", ""), current):
        flash("当前密码不正确。", "error")
    elif len(new) < 6:
        flash("新密码至少 6 位。", "error")
    elif new != confirm:
        flash("两次输入的新密码不一致。", "error")
    else:
        db.set_settings(
            {"admin_password_hash": generate_password_hash(new, method="pbkdf2:sha256")}
        )
        flash("管理员密码已修改。", "ok")
    return redirect(url_for("admin_settings"))


@app.route("/admin/seed_demo", methods=["POST"])
@admin_required
def admin_seed_demo():
    names = [
        ("DEMO2026001", "张三", "ai_heavy"),
        ("DEMO2026002", "李四", "ai_light"),
        ("DEMO2026003", "王五", "human"),
        ("DEMO2026004", "赵六", "ai_tool"),
        ("DEMO2026005", "孙七", "uncertain"),
        ("DEMO2026006", "周八", None),   # 模拟无法链接虚拟机
        ("DEMO2026007", "吴九", "ai_agent"),
    ]
    created = 0
    with db.closing(db.connect()) as conn:
        for student_no, name, sample in names:
            exists = conn.execute(
                "SELECT id FROM submissions WHERE student_no=?", (student_no,)
            ).fetchone()
            if exists:
                continue
            if sample:
                log_text = (SAMPLE_DIR / (sample + ".log")).read_text(encoding="utf-8")
                result = analyzer.analyze_log(log_text, vm_checked=(sample == "ai_agent"))
                log_error = None
            else:
                log_text = None
                log_error = "SSH 连接超时：请检查虚拟机 IP、端口是否正确，虚拟机是否开机、SSH 服务是否开启"
                result = {
                    "verdict": analyzer.VERDICT_NOCONN, "confidence": None, "reason": log_error,
                    "is_ai": False, "evidence": ["【连接虚拟机】失败：" + log_error],
                    "dimensions": [], "metrics": {},
                }
            token = secrets.token_urlsafe(18)
            conn.execute(
                """INSERT INTO submissions
                   (token, student_no, student_name, host_ip, ssh_port, ssh_user,
                    ssh_password_enc, log_source, demo_log, uploaded_log, status,
                    created_at, started_at, finished_at, duration_seconds, log_text, log_error,
                    ai_level, ai_score, is_ai, verdict_reason, evidence, dimensions, metrics,
                    analysis_mode, llm_model, result_file_name, ai_mode)
                   VALUES (?,?,?,?,?,?,?,?,?,?,'done',?,?,?,?,?,?,?,?,?,?,?,?,?,'rule','演示数据',?,?)""",
                (
                    token, student_no, name, "192.168.56.%d" % (10 + created), 22, "student",
                    "", "demo", sample or "", "", now_str(), now_str(), now_str(),
                    round(0.2 + created * 0.1, 2), log_text, log_error, result["verdict"],
                    result["confidence"], 1 if result["is_ai"] else 0, result["reason"],
                    json.dumps(result["evidence"], ensure_ascii=False),
                    json.dumps(result["dimensions"], ensure_ascii=False),
                    json.dumps(result["metrics"], ensure_ascii=False),
                    "（演示数据无文件）", result.get("ai_mode", ""),
                ),
            )
            created += 1
        # 给两条提交加演示申诉
        for no, content in [
            ("DEMO2026001", "老师，我确实是自己一步步做的，只是习惯把命令写在一起，请复核。"),
            ("DEMO2026002", "这条报错是我配置写错了，后来改好了，不是 AI 做的。"),
        ]:
            row = conn.execute(
                "SELECT id FROM submissions WHERE student_no=?", (no,)
            ).fetchone()
            if row:
                conn.execute(
                    "INSERT OR IGNORE INTO appeals(submission_id, content, created_at, status) "
                    "VALUES(?,?,?,'pending')",
                    (row["id"], content, now_str()),
                )
        conn.commit()
    flash("已生成 %d 条演示数据（已存在的学号会跳过）。" % created, "ok")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/submission/<int:sid>/result_file")
@admin_required
def admin_result_file(sid):
    row = get_submission(sid=sid)
    if not row or not row["result_file_path"]:
        abort(404)
    path = (UPLOAD_DIR / row["result_file_path"]).resolve()
    if UPLOAD_DIR.resolve() not in path.parents or not path.exists():
        abort(404)
    return send_file(path, as_attachment=True, download_name=row["result_file_name"] or path.name)


@app.route("/admin/output.csv")
@admin_required
def admin_output_csv():
    if not OUTPUT_CSV.exists():
        flash("还没有检测结果输出。", "error")
        return redirect(url_for("admin_dashboard"))
    return send_file(OUTPUT_CSV, as_attachment=True, download_name="检测结果汇总.csv")


@app.errorhandler(413)
def too_large(_):
    flash("上传内容太大，总大小不能超过 25MB（日志文件不超过 3MB）。", "error")
    return redirect(url_for("index"))


if __name__ == "__main__":
    db.init_db()
    port = int(os.environ.get("PORT", "5000"))
    print("=" * 56)
    print("实验 AI 代做检测系统已启动")
    print("检测结果同步输出到：%s" % OUTPUT_CSV)
    print("学生提交：http://127.0.0.1:%d/" % port)
    print("老师后台：http://127.0.0.1:%d/admin/login" % port)
    print("默认管理员密码：admin123（登录后请在设置页修改）")
    print("=" * 56)
    if os.environ.get("NO_BROWSER") != "1":
        threading.Timer(
            1.5, lambda: webbrowser.open("http://127.0.0.1:%d/" % port)
        ).start()
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
