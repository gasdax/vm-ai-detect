"""AI 操作痕迹规则分析引擎（4 个维度 + 4 种最终结论）。

==================== 判定规则（老师/学生均可见） ====================
维度 D1 命令时间间隔极短
    需要 ≥6 条带时间戳的命令（来自带时间的 history、终端日志或 sudo 日志）。
    相邻命令间隔 ≤2 秒的次数 ≥3 次 → 命中。人工阅读、思考、敲键盘，连续多条命令 2 秒内完成几乎不可能，
    而“从 AI 对话框复制整段命令粘贴执行”会产生这种特征。
维度 D2 操作全程几乎无报错
    需要日志里有命令执行输出（≥5 行）。命令 ≥6 条且没有任何 error / failed / not found /
    permission denied 等报错 → 命中。真实学生部署软件几乎都会遇到拼写、权限、配置报错。
维度 D3 单条命令复合动作多
    一条命令里有 ≥3 个动作（用 && || ; | > 串联）记为复合命令。
    复合命令 ≥2 条，或占全部命令 ≥25% → 命中。课堂只教单动作命令，长串复合命令是 AI 回答的典型写法。
维度 D4 AI 工具 / AI 生成内容痕迹
    强证据（直接判为 AI 生成）：命令历史里调用过 AI 工具或 AI 接口（codex、claude、aider、sgpt、ollama run、
    curl api.openai.com / api.deepseek.com 等），或虚拟机内脚本带有明显 AI 生成特征
    （echo 输出里带 ✅🚀 等 emoji、“# Step 1:” 式分步注释+彩色日志函数等）。
    弱证据（计为 1 个命中）：虚拟机里装了 AI 命令行工具 / 有其配置目录 / pip 装了 openai 等 SDK，但没看到使用记录。

最终结论
    1. 无法链接虚拟机：SSH 连不上或账号密码错误（不进入分析）。
    2. 无法判定：连上了但没有命令记录；或有效命令 <5 条；或只命中 1 个维度（单一疑点不足以定性）；
       或 0 个命中但 D1/D2 都缺数据（只能看 D3，证据不足）。
    3. 是AI生成：D4 强证据；或 D1~D4 合计命中 ≥2 个。
    4. 不是AI生成：0 个命中，且 D1、D2 至少有一个有足够数据可以检验。
====================================================================
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

VERDICT_AI = "是AI生成"
VERDICT_HUMAN = "不是AI生成"
VERDICT_UNKNOWN = "无法判定"
VERDICT_NOCONN = "无法链接虚拟机"
VERDICTS = (VERDICT_AI, VERDICT_HUMAN, VERDICT_UNKNOWN, VERDICT_NOCONN)

MIN_COMMANDS = 5

TS_LINE = re.compile(
    r"^\s*\[?(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})\]?\s*(?:\$|#)?\s?(.*)$"
)
EPOCH_LINE = re.compile(r"^\s*#(\d{10})\s*$")
PROMPT_LINE = re.compile(r"^\s*\$\s+(.*)$")
SECTION_LINE = re.compile(r"^\s*=+\s*[A-Z_]+\s*=+\s*$")
BLOCK_HEADER = re.compile(r"^#\s*-{3,}\s*(.+?)\s*-{3,}\s*$")

ERROR_PATTERNS = [
    "command not found", "no such file or directory", "permission denied",
    "operation not permitted", "could not resolve", "connection refused",
    "connection timed out", "failed", "failure", "fatal",
    "traceback (most recent call last)", "exception", "error:",
    "e: unable to locate", "e: package", "dpkg: error", "nginx: [emerg]", "emerg",
    "cannot open", "unable to", "not found", "refused", "denied",
    "404 not found", "500 internal server error",
]

# D4：命令里直接使用 AI 工具 / AI 接口（强证据）
AI_CMD_PATTERNS = [
    (re.compile(r"(^|[\s;&|])(codex|claude|aider|sgpt|tgpt|chatgpt|gemini|cursor-agent)(\s|$)"), "调用 AI 命令行工具"),
    (re.compile(r"(^|[\s;&|])ollama\s+(run|pull)\b"), "使用 ollama 运行大模型"),
    (re.compile(r"(^|[\s;&|])gh\s+copilot\b"), "使用 GitHub Copilot CLI"),
    (re.compile(r"(^|[\s;&|])llm\s+(-m\s+\S+\s+)?[\"']"), "使用 llm 命令行提问"),
    (re.compile(r"api\.openai\.com|api\.deepseek\.com|api\.anthropic\.com|generativelanguage\.googleapis|dashscope\.aliyuncs|open\.bigmodel\.cn|api\.moonshot\.cn", re.I), "直接请求大模型 API"),
    (re.compile(r"pip3?\s+install\s+.*\b(openai|anthropic|shell-gpt|aider-chat|zhipuai|dashscope)\b"), "安装大模型 SDK/工具"),
    (re.compile(r"(npm|npx)\s+.*(@openai/codex|@anthropic-ai/claude-code|@google/gemini-cli)"), "安装 AI 编程助手"),
]
EMOJI = re.compile("[\u2705\u274c\u2728\u26a0\U0001F300-\U0001FAFF]")
SCRIPT_SIGNALS = [
    (re.compile(r"^\s*#\s*(Step|STEP|步骤)\s*\d+\s*[:：]", re.M), "“# Step N:” 式分步注释"),
    (re.compile(r"\\033\[[0-9;]+m|\\e\[[0-9;]+m"), "彩色输出转义码"),
    (re.compile(r"^\s*(log_info|log_success|log_error|print_status|info|success)\s*\(\)\s*\{", re.M), "封装的日志打印函数"),
    (re.compile(r"set -euo pipefail"), "set -euo pipefail 严格模式"),
    (re.compile(r"^\s*#\s*={5,}", re.M), "“# =====” 分隔注释块"),
]


@dataclass
class Command:
    text: str
    ts: Optional[float] = None
    outputs: list[str] = field(default_factory=list)


@dataclass
class ParsedLog:
    commands: list[Command]          # 主命令序列（history / 终端日志）
    sudo_commands: list[Command]     # sudo 日志里带时间戳的命令
    output_lines: int
    ai_tool_lines: list[str]
    script_text: str


def _to_ts(text: str) -> float:
    return datetime.strptime(text.replace("T", " "), "%Y-%m-%d %H:%M:%S").timestamp()


def _parse_terminal(lines: list[str]) -> tuple[list[Command], int]:
    """解析一段日志：带时间戳终端日志 / 带 $ 提示符日志 / bash、zsh history。"""
    commands: list[Command] = []
    current_ts: Optional[float] = None
    output_lines = 0
    has_prompt = any(PROMPT_LINE.match(l) or TS_LINE.match(l) for l in lines)
    for raw in lines:
        line = raw.rstrip("\n")
        if not line.strip() or SECTION_LINE.match(line):
            continue
        epoch = EPOCH_LINE.match(line)
        if epoch:
            current_ts = float(epoch.group(1))
            continue
        m = TS_LINE.match(line)
        if m and m.group(2).strip():
            current_ts = _to_ts(m.group(1))
            commands.append(Command(m.group(2).strip(), current_ts))
            continue
        p = PROMPT_LINE.match(line)
        if p:
            commands.append(Command(p.group(1).strip(), current_ts))
            continue
        if line.lstrip().startswith("#"):
            continue
        if has_prompt:
            output_lines += 1
            if commands:
                commands[-1].outputs.append(line.strip())
        else:
            commands.append(Command(line.strip(), current_ts))
            current_ts = None  # history 的 #epoch 只作用于紧随其后的一条命令
    return [c for c in commands if c.text.strip()], output_lines


def parse_log(text: str) -> ParsedLog:
    """按 '# ---- xxx ----' 分块：history / sudo 日志 / AI 工具痕迹 / 脚本片段 分开处理。"""
    blocks: dict[str, list[str]] = {"main": []}
    current = "main"
    for line in (text or "").splitlines():
        h = BLOCK_HEADER.match(line.strip())
        if h:
            title = h.group(1)
            if "sudo" in title:
                current = "sudo"
            elif "AI 工具" in title:
                current = "ai"
            elif "脚本" in title:
                current = "script"
            else:
                current = "main"
            blocks.setdefault(current, [])
            continue
        blocks.setdefault(current, []).append(line)

    commands, output_lines = _parse_terminal(blocks.get("main", []))
    sudo_cmds, _ = _parse_terminal(blocks.get("sudo", []))
    ai_lines = [l.split("AI_TOOL:", 1)[1].strip() for l in blocks.get("ai", []) if "AI_TOOL:" in l]
    return ParsedLog(commands, sudo_cmds, output_lines, ai_lines, "\n".join(blocks.get("script", [])))


def _action_count(cmd: str) -> int:
    count = 1
    count += cmd.count("&&") + cmd.count("||") + cmd.count(";")
    count += len(re.findall(r"(?<!\|)\|(?!\|)", cmd))
    count += len(re.findall(r"(?<![0-9])>>?", cmd))
    return count


def _error_lines(commands: list[Command]) -> list[str]:
    hits = []
    for cmd in commands:
        for line in cmd.outputs:
            low = line.lower()
            if any(p in low for p in ERROR_PATTERNS):
                hits.append(line.strip())
    return hits


def _fmt(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%m-%d %H:%M:%S")


def analyze_log(text: str, vm_checked: bool = False) -> dict:
    """vm_checked=True 表示日志来自 SSH 进入虚拟机采集（D4 的工具检查才算有数据）。"""
    parsed = parse_log(text)
    cmds = parsed.commands or parsed.sudo_commands
    n = len(cmds)

    # ---------- D1 命令时间间隔 ----------
    ts_cmds = [c for c in parsed.commands if c.ts is not None]
    ts_source = "命令历史"
    if len(ts_cmds) < 6 and len(parsed.sudo_commands) >= 6:
        ts_cmds = [c for c in parsed.sudo_commands if c.ts is not None]
        ts_source = "sudo 日志"
    ts_cmds.sort(key=lambda c: c.ts)
    pairs = [(a, b, b.ts - a.ts) for a, b in zip(ts_cmds, ts_cmds[1:]) if b.ts - a.ts >= 0]
    fast = [(a, b, d) for a, b, d in pairs if d <= 2.0]
    fast_ratio = len(fast) / len(pairs) if pairs else 0.0
    d1_avail = len(ts_cmds) >= 6
    d1_hit = d1_avail and len(fast) >= 3
    if not d1_avail:
        d1_detail = "带时间戳的命令不足 6 条，无法计算间隔（可在虚拟机执行 echo 'export HISTTIMEFORMAT=\"%F %T \"' >> ~/.bashrc）"
    else:
        d1_detail = "依据%s：%d 对相邻命令中 %d 对间隔 ≤2 秒（占 %.0f%%）" % (
            ts_source, len(pairs), len(fast), fast_ratio * 100)
        if fast:
            a, b, d = fast[0]
            d1_detail += "；例如 %s「%s」→ %s「%s」仅隔 %d 秒" % (
                _fmt(a.ts), a.text[:40], _fmt(b.ts), b.text[:40], d)
        else:
            d1_detail += "，节奏符合人工操作"

    # ---------- D2 全程无报错 ----------
    errors = _error_lines(parsed.commands)
    d2_avail = parsed.output_lines >= 5
    d2_hit = d2_avail and n >= 6 and not errors
    if not d2_avail:
        d2_detail = "日志只有命令、没有执行输出（bash_history 本身不记录输出），无法检验"
    elif d2_hit:
        d2_detail = "共 %d 条命令、%d 行输出，没有任何报错，复杂部署一次成功" % (n, parsed.output_lines)
    else:
        d2_detail = "发现 %d 处报错/失败输出，有调试纠错过程" % len(errors)
        if errors:
            d2_detail += "；例如：" + errors[0][:100]

    # ---------- D3 复合命令 ----------
    compounds = [c for c in cmds if _action_count(c.text) >= 3]
    compound_ratio = len(compounds) / n if n else 0.0
    d3_avail = n > 0
    d3_hit = len(compounds) >= 2 or (len(compounds) >= 1 and compound_ratio >= 0.25)
    d3_detail = "共 %d 条命令，其中 %d 条为 ≥3 个动作的复合命令（占 %.0f%%）" % (
        n, len(compounds), compound_ratio * 100)
    if compounds:
        d3_detail += "；例如：" + compounds[0].text[:120]

    # ---------- D4 AI 工具 / AI 内容痕迹 ----------
    strong, weak = [], []
    for c in parsed.commands + parsed.sudo_commands:
        for pat, label in AI_CMD_PATTERNS:
            if pat.search(c.text):
                strong.append("%s：%s" % (label, c.text[:100]))
                break
        if EMOJI.search(c.text) and re.search(r"\becho\b|\bprintf\b", c.text):
            strong.append("命令输出语句里带 emoji（AI 生成脚本常见写法）：%s" % c.text[:100])
    if parsed.script_text:
        files = re.split(r"^##### FILE: ", parsed.script_text, flags=re.M)
        for chunk in files:
            if not chunk.strip():
                continue
            fname = chunk.splitlines()[0].strip()
            body = "\n".join(chunk.splitlines()[1:])
            if EMOJI.search(body) and re.search(r"echo|print", body):
                strong.append("脚本 %s 的输出语句带 emoji，是 AI 生成脚本的典型特征" % fname)
                continue
            sig = [label for pat, label in SCRIPT_SIGNALS if pat.search(body)]
            if len(sig) >= 3:
                strong.append("脚本 %s 同时具有 %s 等 AI 生成特征" % (fname, "、".join(sig)))
            elif len(sig) == 2:
                weak.append("脚本 %s 有 %s" % (fname, "、".join(sig)))
    weak.extend("虚拟机中" + t for t in parsed.ai_tool_lines)
    strong = list(dict.fromkeys(strong))[:6]
    weak = list(dict.fromkeys(weak))[:6]
    d4_avail = vm_checked or n > 0
    d4_hit = bool(strong or weak)
    if strong:
        d4_detail = "发现直接证据：" + "；".join(strong)
    elif weak:
        d4_detail = "发现间接痕迹（未见使用记录）：" + "；".join(weak)
    else:
        d4_detail = "未发现 AI 工具调用、AI 接口请求或 AI 生成脚本特征" + (
            "（已进入虚拟机检查工具与脚本）" if vm_checked else "（仅检查了命令文本）")

    dimensions = [
        {"key": "interval", "name": "命令时间间隔极短", "hit": d1_hit, "high": d1_hit and fast_ratio >= 0.5, "available": d1_avail, "detail": d1_detail},
        {"key": "zero_error", "name": "操作全程几乎无报错", "hit": d2_hit, "high": d2_hit and n >= 10, "available": d2_avail, "detail": d2_detail},
        {"key": "compound", "name": "单条命令复合动作多", "hit": d3_hit, "high": len(compounds) >= 3, "available": d3_avail, "detail": d3_detail},
        {"key": "ai_trace", "name": "AI工具/AI生成内容痕迹", "hit": d4_hit, "high": bool(strong), "available": d4_avail, "detail": d4_detail},
    ]
    hits = [d for d in dimensions if d["hit"]]
    hit_count = len(hits)
    checkable_core = sum(1 for d in dimensions[:2] if d["available"])

    # ---------- 最终结论 ----------
    if n < MIN_COMMANDS and not strong:
        verdict, reason = VERDICT_UNKNOWN, "有效命令只有 %d 条（少于 %d 条），样本太少无法判定" % (n, MIN_COMMANDS)
    elif strong:
        verdict, reason = VERDICT_AI, "D4 发现使用 AI 的直接证据"
    elif hit_count >= 2:
        verdict, reason = VERDICT_AI, "命中 %d 个维度（%s），≥2 个即判定为 AI 生成" % (
            hit_count, "、".join(d["name"] for d in hits))
    elif hit_count == 1:
        verdict, reason = VERDICT_UNKNOWN, "只命中 1 个维度（%s），单一疑点不足以定性，建议老师人工复核" % hits[0]["name"]
    elif checkable_core == 0:
        verdict, reason = VERDICT_UNKNOWN, "4 个维度均未命中，但命令没有时间戳也没有执行输出（D1、D2 无法检验），证据不足"
    else:
        verdict, reason = VERDICT_HUMAN, "4 个维度均未命中，且有 %d 个关键维度（时间间隔/报错情况）有数据可检验" % checkable_core

    if verdict == VERDICT_AI:
        confidence = min(98, 60 + 10 * hit_count + (20 if strong else 0))
    elif verdict == VERDICT_HUMAN:
        confidence = min(90, 60 + 10 * (checkable_core + 1))
    else:
        confidence = None

    evidence = []
    for d in dimensions:
        mark = "命中" if d["hit"] else ("未命中" if d["available"] else "无法检验")
        evidence.append("【%s】%s：%s" % (d["name"], mark, d["detail"]))
    evidence.append("结论：%s。依据：%s" % (verdict, reason))

    return {
        "verdict": verdict,
        "reason": reason,
        "confidence": confidence,
        "is_ai": verdict == VERDICT_AI,
        "evidence": evidence,
        "dimensions": dimensions,
        "metrics": {
            "command_count": n,
            "timestamped_count": len(ts_cmds),
            "timestamp_source": ts_source if d1_avail else "",
            "output_lines": parsed.output_lines,
            "error_count": len(errors),
            "fast_pairs": len(fast),
            "fast_ratio": round(fast_ratio, 3),
            "compound_count": len(compounds),
            "compound_ratio": round(compound_ratio, 3),
            "ai_strong": len(strong),
            "ai_weak": len(weak),
            "hit_count": hit_count,
        },
        "summary": "命中 %d/4 个维度：%s" % (hit_count, "、".join(d["name"] for d in hits) or "无"),
    }
