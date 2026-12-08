"""共用虚拟机识别、学生名单导入的测试。运行：python tests/test_vm_roster.py（也兼容 pytest）。"""
from __future__ import annotations

import json
import secrets
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import analyzer  # noqa: E402
import app as webapp  # noqa: E402
import db  # noqa: E402
import log_fetcher  # noqa: E402
import vm_identity  # noqa: E402

VM_A = {"machine_id": "aaa", "host_key": "ssh-ed25519 SHA256:A", "product_uuid": "uuid-a",
        "macs": ["00:0c:29:00:00:0a"], "hostname": "ubuntu"}
# 把 A 复制了一份、选了「我已复制」：BIOS UUID 和 MAC 变了，machine-id 和 SSH 主机密钥不变
VM_A_COPY = dict(VM_A, product_uuid="uuid-a2", macs=["00:0c:29:00:00:a2"])
VM_B = {"machine_id": "bbb", "host_key": "ssh-ed25519 SHA256:B", "product_uuid": "uuid-b",
        "macs": ["00:0c:29:00:00:0b"], "hostname": "ubuntu"}


def test_vm_ids_parse():
    ids = log_fetcher._vm_ids("MACHINE_ID|abc\nMAC|ens33|00:0C:29:AA:BB:CC\nROOT_FS|1234",
                              "564D1234-ABCD-1234-ABCD-1234567890AB\n", "ssh-ed25519 SHA256:x", "h")
    assert ids["machine_id"] == "abc"
    assert ids["product_uuid"] == "564d1234-abcd-1234-abcd-1234567890ab"
    assert ids["macs"] == ["00:0c:29:aa:bb:cc"]
    # sudo 读不到 BIOS UUID 时为空
    assert not log_fetcher._vm_ids("", "sudo: a password is required", "", "h")["product_uuid"]


def test_same_vm():
    assert vm_identity.is_same_vm(VM_A, VM_A)
    assert vm_identity.is_same_vm(VM_A, VM_A_COPY)          # 复制的虚拟机仍算同一台
    assert not vm_identity.is_same_vm(VM_A, VM_B)
    # 只有 1 项相同（例如两台虚拟机碰巧用了同一个模板的 SSH 主机密钥）不算
    assert not vm_identity.is_same_vm(VM_A, dict(VM_B, host_key=VM_A["host_key"]))
    assert not vm_identity.is_same_vm(VM_A, {})


def _mem_conn():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(db.SCHEMA)
    for col, ddl in db.MIGRATIONS.items():
        conn.execute("ALTER TABLE submissions ADD COLUMN %s %s" % (col, ddl))
    return conn


def _add(conn, no, name):
    cur = conn.execute(
        "INSERT INTO submissions(token, student_no, student_name, host_ip, ssh_port, ssh_user, status, created_at) "
        "VALUES(?,?,?,?,?,?, 'running', '2026-12-07 10:00:00')",
        (secrets.token_hex(8), no, name, "10.0.0.1", 22, "u"))
    conn.commit()
    return conn.execute("SELECT * FROM submissions WHERE id=?", (cur.lastrowid,)).fetchone()


def _row(conn, rid):
    return conn.execute("SELECT * FROM submissions WHERE id=?", (rid,)).fetchone()


def test_shared_vm_flow():
    conn = _mem_conn()
    a1 = _add(conn, "S001", "张三")
    assert not webapp._check_shared_vm(conn, a1, VM_A, time.time(), "log")   # 第一个用的是主人
    b1 = _add(conn, "S002", "李四")
    assert webapp._check_shared_vm(conn, b1, VM_A_COPY, time.time(), "log")  # 别人用复制品 → 拦截
    r = _row(conn, b1["id"])
    assert r["ai_level"] == analyzer.VERDICT_SHARED
    assert r["verdict_reason"] == "怀疑使用他人虚拟机检测，请使用自己的设备"
    assert analyzer.feedback_status(r["ai_level"], r["ai_mode"]) == analyzer.FB_SHARED
    assert not webapp.is_counted(r)                                         # 不计检测次数
    # 学生能看到的 evidence 里不出现主人的学号、姓名；老师看的 metrics 里有
    ev = " ".join(json.loads(r["evidence"]))
    assert "S001" not in ev and "张三" not in ev
    assert webapp.shared_vm_info(r)["owner_no"] == "S001"
    # 主人自己再提交：不拦截
    a2 = _add(conn, "S001", "张三")
    assert not webapp._check_shared_vm(conn, a2, VM_A, time.time(), "log")
    # 李四用自己的虚拟机：不拦截
    b2 = _add(conn, "S002", "李四")
    assert not webapp._check_shared_vm(conn, b2, VM_B, time.time(), "log")
    # 老师放行（重新判定后不再是 SHARED）→ 李四之后再用 A 不拦截
    conn.execute("UPDATE submissions SET ai_level=? WHERE id=?", (analyzer.VERDICT_HUMAN, b1["id"]))
    conn.commit()
    b3 = _add(conn, "S002", "李四")
    assert not webapp._check_shared_vm(conn, b3, VM_A, time.time(), "log")
    # 第三个人用 A：仍然拦截，主人是最早的张三
    c1 = _add(conn, "S003", "王五")
    assert webapp._check_shared_vm(conn, c1, VM_A, time.time(), "log")
    assert webapp.shared_vm_info(_row(conn, c1["id"]))["owner_no"] == "S001"
    # 没采集到身份特征时不拦截
    d1 = _add(conn, "S004", "赵六")
    assert not webapp._check_shared_vm(conn, d1, {}, time.time(), "log")


def test_counted_sql():
    conn = _mem_conn()
    for verdict in (analyzer.VERDICT_AI, analyzer.VERDICT_NOCONN, analyzer.VERDICT_SHARED, analyzer.VERDICT_HUMAN):
        r = _add(conn, "S009", "x")
        conn.execute("UPDATE submissions SET status='done', ai_level=? WHERE id=?", (verdict, r["id"]))
    conn.commit()
    used = conn.execute("SELECT COUNT(*) FROM submissions WHERE student_no=? AND " + db.COUNTED_SQL,
                        ("S009",)).fetchone()[0]
    assert used == 2


def test_parse_roster():
    # 有表头、列顺序不同、学号是 Excel 数字
    rows = [["序号", "姓名", "学号", "班级"], ["1", "张 三", "2023010101", "计算机2301"],
            ["2", "李四", "2023010102", ""], ["", "", "", ""], ["3", "王五", "备注", ""]]
    got, bad = webapp.parse_roster(rows)
    assert ("2023010101", "张三", "计算机2301") in got and len(got) == 2
    assert len(bad) == 1
    # 没表头：第 1 列学号、第 2 列姓名；粘贴的文字
    got, bad = webapp.parse_roster(webapp._table_rows("", b"", "2023010101 张三\n2023010102,李四,计算机2301\n"))
    assert [g[:2] for g in got] == [("2023010101", "张三"), ("2023010102", "李四")]
    assert webapp._cell_text(2023010101.0) == "2023010101"
    # GBK 编码的 csv
    got, _ = webapp.parse_roster(webapp._table_rows("a.csv", "学号,姓名\n2023010103,赵六\n".encode("gbk"), ""))
    assert got == [("2023010103", "赵六", "")]
    assert db.normalize_name(" 张 三 ") == db.normalize_name("张三")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
