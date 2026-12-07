"""判定规则回归测试。运行：python tests/test_analyzer.py（也兼容 pytest）。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import analyzer  # noqa: E402

SAMPLES = ROOT / "sample_logs"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _run(path: Path, vm_checked: bool = False) -> dict:
    return analyzer.analyze_log(path.read_text(encoding="utf-8"), vm_checked=vm_checked)


def test_samples():
    expect = {
        "ai_heavy": (analyzer.VERDICT_AI, analyzer.MODE_PASTE),
        "ai_light": (analyzer.VERDICT_AI, analyzer.MODE_PASTE),
        "ai_tool": (analyzer.VERDICT_AI, analyzer.MODE_PASTE),
        "ai_agent": (analyzer.VERDICT_AI, analyzer.MODE_AGENT),
        "human": (analyzer.VERDICT_HUMAN, analyzer.MODE_NONE),
        "uncertain": (analyzer.VERDICT_UNKNOWN, analyzer.MODE_NONE),
    }
    for name, (verdict, mode) in expect.items():
        r = _run(SAMPLES / (name + ".log"), vm_checked=(name == "ai_agent"))
        assert (r["verdict"], r["ai_mode"]) == (verdict, mode), (name, r["verdict"], r["ai_mode"], r["reason"])


def test_real_student_not_full_agent():
    """真实记录：学生大量在终端里操作（粘贴 AI 给的命令），只有零星无终端 sudo。
    不能判成“AI 直接操作·学生没动手”；--no-pager / bash -c、上传文件的短 SSH 会话都不能当 AI 代理证据。"""
    r = _run(FIXTURES / "real_mixed_paste.log", vm_checked=True)
    assert r["verdict"] == analyzer.VERDICT_AI, r["reason"]
    assert r["ai_mode"] == analyzer.MODE_SUSPECT, r["ai_mode"]
    dims = {d["key"]: d for d in r["dimensions"]}
    assert not dims["agent"]["hit"]
    assert not dims["compound"]["hit"]          # 6% 的复合命令不算
    assert "[200~" in dims["ai_trace"]["detail"]  # 识别出整段粘贴痕迹
    assert "sudo pvs" not in dims["interval"]["detail"]  # 同一条 && 命令拆出的 sudo 不算间隔短


def test_partial_agent():
    """学生在终端里做了很多，但有一段大量无终端 sudo + 来源不明的安装 → 部分 AI 直接操作。"""
    lines = ["# ---- bash history ----"] + ["ls -l /etc/nginx %d" % i for i in range(30)]
    lines += ["# ---- 操作方式证据 ----"]
    lines += ["SUDO|2026-12-01 10:%02d:00|pts/0|systemctl status nginx" % i for i in range(10)]
    lines += ["SUDO|2026-12-01 11:%02d:00|unknown|apt-get install -y redis-server" % i for i in range(4)]
    lines += ["APT|2026-12-01 11:00:05|apt-get install -y redis-server|stu",
              "APT|2026-12-01 11:01:05|apt-get install -y mysql-server|stu"]
    r = analyzer.analyze_log("\n".join(lines), vm_checked=True)
    assert r["verdict"] == analyzer.VERDICT_AI
    assert r["ai_mode"] == analyzer.MODE_PARTIAL, (r["ai_mode"], r["reason"])


def test_heredoc_not_counted_as_commands():
    text = "\n".join([
        "# ---- bash history ----",
        "cat > a.conf << 'EOF'",
        "# 这是配置文件里的注释",
        "server { listen 80; }",
        "EOF",
        "python3 -c \"",
        "print(1)",
        "\"",
        "ls",
    ])
    p = analyzer.parse_log(text)
    assert [c.text for c in p.commands] == ["cat > a.conf << 'EOF'", "python3 -c \"", "ls"]
    assert p.comment_lines == []


def test_calling_llm_api_is_not_evidence():
    """实验本身可能是部署/调用大模型：curl 调 API、pip 装 SDK、ollama 跑模型都不算用 AI 代做的证据。"""
    text = "\n".join([
        "# ---- bash history ----",
        "pip3 install openai zhipuai",
        "ollama run qwen2:0.5b",
        'curl -sS --max-time 30 https://api.deepseek.com/models -H "Authorization: Bearer $KEY"',
        'curl -sS --max-time 120 https://api.deepseek.com/chat/completions -H "Authorization: Bearer $KEY" -d @req.json',
        "systemctl status nginx",
        "ls",
        "# ---- AI 工具痕迹 ----",
        "# AI_TOOL: pip 包 openai 1.40.0",
        "# AI_TOOL: 已安装命令 ollama (/usr/local/bin/ollama)",
    ])
    r = analyzer.analyze_log(text, vm_checked=True)
    d4 = {d["key"]: d for d in r["dimensions"]}["ai_trace"]
    assert not d4["hit"], d4["detail"]
    assert r["verdict"] != analyzer.VERDICT_AI


def test_unclosed_quote_does_not_swallow_history():
    text = "\n".join(["# ---- bash history ----", "echo \"hello", "ls", "pwd", "whoami"])
    p = analyzer.parse_log(text)
    assert [c.text for c in p.commands] == ["echo \"hello", "ls", "pwd", "whoami"]


def test_feedback_status():
    fb = analyzer.feedback_status
    assert fb(analyzer.VERDICT_NOCONN, "") == analyzer.FB_NOCONN
    assert fb(analyzer.VERDICT_AI, analyzer.MODE_AGENT) == analyzer.FB_AUTO
    assert fb(analyzer.VERDICT_AI, analyzer.MODE_PARTIAL) == analyzer.FB_AUTO
    assert fb(analyzer.VERDICT_AI, analyzer.MODE_PASTE) == analyzer.FB_ASSIST
    assert fb(analyzer.VERDICT_AI, analyzer.MODE_SUSPECT) == analyzer.FB_ASSIST
    assert fb(analyzer.VERDICT_HUMAN, analyzer.MODE_NONE) == analyzer.FB_SELF
    assert fb(analyzer.VERDICT_HUMAN, analyzer.MODE_SUSPECT) == analyzer.FB_REVIEW
    assert fb(analyzer.VERDICT_UNKNOWN, analyzer.MODE_NONE) == analyzer.FB_REVIEW
    # 示例日志归类
    expect = {"ai_agent": analyzer.FB_AUTO, "ai_heavy": analyzer.FB_ASSIST, "human": analyzer.FB_SELF}
    for name, want in expect.items():
        r = _run(SAMPLES / (name + ".log"), vm_checked=(name == "ai_agent"))
        assert fb(r["verdict"], r["ai_mode"]) == want, (name, r["verdict"], r["ai_mode"])


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
