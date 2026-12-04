"""AI 操作痕迹规则分析引擎（5 个维度 + 4 种最终结论 + AI 参与方式）。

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
    弱证据（计为 1 个命中）：虚拟机里装了 AI 命令行工具 / 有其配置目录 / pip 装了 openai 等 SDK，但没看到使用记录；
    命令历史里有整段粘贴的「[200~ … ~」痕迹，或从 AI 回答里一起复制进来的 "# 1. …" 注释、"$ " 提示符、``` 标记。
维度 D5 AI 直接操作虚拟机
    AI 代理（Claude Code、Codex、Cursor/VS Code 远程智能体、Cline 等）是通过“ssh 虚拟机 命令”或在虚拟机里起子进程执行命令的，
    这些命令不会进 ~/.bash_history；在终端里敲/粘贴的 sudo 会记下终端号（pts/0），AI 代理执行的 sudo 没有终端号。
      强证据：sudo 记录里没有终端号的占一半以上；有 2 次以上软件安装在命令历史和终端 sudo 里都找不到；
              虚拟机里有 AI 代理的会话记录（~/.claude/projects、~/.codex/sessions）或代理进程正在运行；
              命令历史里启动过 claude / codex / aider / gemini 等会自己执行命令的 AI 代理。
      一般证据：≥3 条没有终端号的 sudo；1 次找不到来源的软件安装；命令历史几乎为空但系统有改动；
              装有 AI 智能体扩展的 VS Code/Cursor 远程服务；有 AI 代理的配置目录。
      仅作参考（不计分）：没有终端的 SSH 短会话（上传文件、VS Code 连接、本系统检测也会产生）、没用过编辑器。
    有 1 条强证据，或 2 条一般证据 → 命中，判定为「是AI生成」。
    只有 1 条一般证据 → 不定性，参与方式标为「疑似 AI 直接操作」，提醒老师重点看。

AI 参与方式（与结论一起给出，老师重点看前两种）
    · AI 直接操作（全程）：D5 命中，且学生自己几乎没有在终端里操作
    · 部分 AI 直接操作：D5 命中，但学生自己也在终端里做了不少操作
    · 疑似 AI 直接操作：D5 只有 1 条一般证据
    · AI 给命令·学生执行：结论为「是AI生成」，但命令都是学生在终端里敲/粘贴执行的
    · 未发现：其余情况

最终结论 + AI 参与方式）。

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
    弱证据（计为 1 个命中）：虚拟机里装了 AI 命令行工具 / 有其配置目录 / pip 装了 openai 等 SDK，但没看到使用记录；
    命令历史里有从 AI 对话里复制过来的残留（"$ " 提示符、``` 代码块标记、大段 # 注释）。
维度 D5 AI 直接操作虚拟机（学生没动手）
    AI 代理（Claude Code、Codex、Cursor/VS Code 远程智能体、Cline 等）是通过“非交互 SSH”或在虚拟机里起子进程执行命令的，
    这些命令不会进 ~/.bash_history，留下的是另一类痕迹：
      强证据：sudo 记录里 TTY=unknown 的占多数（命令不是在终端里敲的）；apt 装过的软件在命令历史里找不到对应命令；
              虚拟机里有 AI 代理的会话记录（~/.claude/projects、~/.codex/sessions）或代理进程正在运行；
              命令历史里启动过 claude / codex / aider / gemini 等会自己执行命令的 AI 代理。
      一般证据：大量没有终端的 SSH 短会话；命令历史几乎为空但系统有实际改动；装有 AI 智能体扩展的 VS Code/Cursor 远程服务；
              sudo 命令带 DEBIAN_FRONTEND=noninteractive、--no-pager、bash -c 等程序化写法。
    有 1 条强证据，或 2 条一般证据 → 命中，直接判定为「是AI生成」，参与方式记为「AI 直接操作」。

AI 参与方式（与结论一起给出，老师重点看第一种）
    · AI 直接操作（学生未动手）：D5 命中
    · AI 给命令·学生复制执行：结论为「是AI生成」但 D5 未命中（命令都是学生在终端里粘贴执行的）
    · 未发现：其余情况

最终结论
    1. 无法链接虚拟机：SSH 连不上或账号密码错误（不进入分析）。
    2. 无法判定：连上了但没有命令记录；或有效命令 <5 条；或只命中 1 个维度（单一疑点不足以定性）；
       或 0 个命中但 D1/D2 都缺数据（只能看 D3，证据不足）。
    3. 是AI生成：D5 命中；或 D4 强证据；或 D1~D4 合计命中 ≥2 个。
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

# AI 参与方式
MODE_AGENT = "AI 直接操作"      # AI 代理进入虚拟机执行，学生基本没动手
MODE_PARTIAL = "部分 AI 直接操作"  # 学生自己做了一部分，另一部分由 AI 代理直接执行
MODE_PASTE = "AI 给命令·学生执行"  # 学生把 AI 给的命令复制进终端
MODE_SUSPECT = "疑似 AI 直接操作"
MODE_NONE = "未发现"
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
    mode_lines: list[str] = field(default_factory=list)     # 操作方式证据（log_fetcher._mode_lines）
    comment_lines: list[str] = field(default_factory=list)  # 命令历史里顶层的注释 / "$ " / ``` 残留行
    paste_lines: list[str] = field(default_factory=list)    # 终端粘贴模式残留（[200~ ... ~）


def _to_ts(text: str) -> float:
    return datetime.strptime(text.replace("T", " "), "%Y-%m-%d %H:%M:%S").timestamp()


HEREDOC = re.compile(r"(?<!<)<<-?(?!<)\s*['\"]?([A-Za-z_]\w*)['\"]?")
PASTE_MARK = re.compile(r"\[20[01]~")


def _history_lines(lines: list[str], comments: list[str], pastes: list[str]) -> list[str]:
    """history 预处理：
    - heredoc（cat > f << EOF ... EOF）和跨行引号（python3 -c " ... "）里的内容不是命令，跳过；
    - 收集顶层的注释、"$ " 提示符、``` 代码块标记（从 AI 对话复制的残留）；
    - 收集 [200~ ... ~ 粘贴残留（终端粘贴模式失灵时，整段粘贴会留下这个标记）。"""
    out: list[str] = []

    def _find_end(start: int, test, limit: int) -> Optional[int]:
        """向后找结束行；找不到（学生打错了引号等）就不跳过，避免吞掉后面的历史。"""
        for j in range(start, min(len(lines), start + limit)):
            if test(lines[j].strip()):
                return j
        return None

    i = 0
    skip_to = -1
    while i < len(lines):
        raw = lines[i]
        i += 1
        if i - 1 <= skip_to:
            continue
        s = raw.strip()
        if not s or EPOCH_LINE.match(s) or SECTION_LINE.match(s):
            out.append(raw)
            continue
        if PASTE_MARK.search(s):
            pastes.append(s)
        if s.startswith("#"):
            if not s.startswith("# ----") and not s.startswith("# 虚拟机主机名") and not s.startswith("#!"):
                comments.append(s)
            continue
        if s.startswith("$ ") or s.startswith("```"):
            comments.append(s)
        out.append(raw)
        h = HEREDOC.search(s)
        if h:
            tag = h.group(1)
            end = _find_end(i, lambda x, tag=tag: re.match(r"^%s\b" % re.escape(tag), x) is not None, 300)
            if end is not None:
                skip_to = end
            continue
        for q in ('"', "'"):
            if s.count(q) % 2 == 1:
                end = _find_end(i, lambda x, q=q: x.count(q) % 2 == 1, 80)
                if end is not None:
                    skip_to = end
                break
    return out


def _parse_terminal(lines: list[str], history_mode: bool = False,
                    comments: Optional[list[str]] = None,
                    pastes: Optional[list[str]] = None) -> tuple[list[Command], int]:
    """解析一段日志：带时间戳终端日志 / 带 $ 提示符日志 / bash、zsh history。
    history_mode=True 时每行都是命令（history 里粘贴进来的 "$ xxx" 也当命令，不当提示符）。"""
    commands: list[Command] = []
    current_ts: Optional[float] = None
    output_lines = 0
    has_prompt = (not history_mode) and any(PROMPT_LINE.match(l) or TS_LINE.match(l) for l in lines)
    if history_mode:
        lines = _history_lines(lines, comments if comments is not None else [],
                               pastes if pastes is not None else [])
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
        if p and not history_mode:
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
    history_mode = False
    for line in (text or "").splitlines():
        h = BLOCK_HEADER.match(line.strip())
        if h:
            title = h.group(1)
            if "sudo" in title:
                current = "sudo"
            elif "AI 工具" in title:
                current = "ai"
            elif "操作方式" in title:
                current = "mode"
            elif "脚本" in title:
                current = "script"
            else:
                current = "main"
                if "history" in title:
                    history_mode = True
            blocks.setdefault(current, [])
            continue
        blocks.setdefault(current, []).append(line)

    comments: list[str] = []
    pastes: list[str] = []
    commands, output_lines = _parse_terminal(blocks.get("main", []), history_mode, comments, pastes)
    sudo_cmds, _ = _parse_terminal(blocks.get("sudo", []))
    ai_lines = [l.split("AI_TOOL:", 1)[1].strip() for l in blocks.get("ai", []) if "AI_TOOL:" in l]
    mode_lines = [l.strip() for l in blocks.get("mode", []) if "|" in l]
    return ParsedLog(commands, sudo_cmds, output_lines, ai_lines, "\n".join(blocks.get("script", [])),
                     mode_lines, comments, pastes)


# ---------------- D5：AI 直接操作虚拟机 ----------------
AGENT_CLI = re.compile(r"(^|[\s;&|])(claude|codex|aider|gemini|cursor-agent|opencode|goose)(\s|$)")
AGENT_EXT = re.compile(r"claude|cline|roo-cline|copilot-chat|codex|chatgpt|continue|gemini|windsurf|codeium", re.I)
EDIT_CMD = re.compile(r"(^|[\s;&|])(vim?|nano|gedit|emacs)\s")


def _pkg_tokens(cmdline: str) -> list[str]:
    m = re.search(r"\b(?:install|remove|purge|reinstall)\b(.*)", cmdline)
    if not m:
        return []
    return [t.split("=")[0] for t in m.group(1).split() if t and not t.startswith("-")]


def _ts_epoch(ts: str) -> Optional[float]:
    try:
        return _to_ts(ts.strip())
    except (ValueError, AttributeError):
        return None


def _hm(e: float) -> str:
    return datetime.fromtimestamp(e).strftime("%m-%d %H:%M")


NO_TTY = ("unknown", "?", "")


def detect_agent(parsed: ParsedLog) -> dict:
    """判断是否由 AI 代理直接操作虚拟机。

    核心依据：在终端里敲/粘贴的 sudo 会记下终端号（pts/0），AI 代理通过 "ssh 虚拟机 命令" 或子进程
    执行的 sudo 没有终端（TTY=unknown 或缺失）。没有 sudo 的短 SSH 会话（上传文件、VS Code 连接、
    本系统检测）只作参考，不单独定性。

    返回 strong/medium/weak 证据、hit（是否命中 D5）、scope（full 全程 / partial 部分 / ""）。"""
    strong, medium, weak = [], [], []
    lines = parsed.mode_lines
    hist_cmds = [c.text for c in parsed.commands]
    sudo = [s for s in (l.split("|", 3) for l in lines if l.startswith("SUDO|")) if len(s) == 4]
    logins = [l.split("|") for l in lines if l.startswith("SSH_LOGIN|")]
    sessions = [l.split("|") for l in lines if l.startswith("SSH_SESSION|")]
    tty_logins = [l.split("|") for l in lines if l.startswith("TTY_LOGIN|")]
    apts = [a for a in (l.split("|", 3) for l in lines if l.startswith("APT|")) if len(a) >= 3]
    agent_dirs = [l.split("|") for l in lines if l.startswith("AGENT_DIR|")]
    transcripts = [l.split("|") for l in lines if l.startswith("AGENT_TRANSCRIPTS|")]
    exts = [l.split("|", 1)[1] for l in lines if l.startswith("AGENT_EXT|")]
    procs = [l.split("|", 1)[1] for l in lines if l.startswith("AGENT_PROC|")]
    editors = [l for l in lines if l.startswith("EDITOR|")]

    tty_sudo = [s for s in sudo if s[2] not in NO_TTY]
    notty_sudo = [s for s in sudo if s[2] in NO_TTY]
    notty_ratio = len(notty_sudo) / len(sudo) if sudo else 0.0

    # 1) 没有终端的 sudo：AI 代理直接执行命令的核心证据
    if notty_sudo:
        es = sorted(e for e in (_ts_epoch(s[1]) for s in notty_sudo) if e is not None)
        span = "（%s ~ %s）" % (_hm(es[0]), _hm(es[-1])) if es else ""
        examples = "、".join("「sudo %s」" % s[3][:40] for s in notty_sudo[:3])
        desc = "有 %d 条 sudo 命令不是在终端里执行的（没有终端号）%s，例如 %s" % (len(notty_sudo), span, examples)
        if len(notty_sudo) >= 3 and notty_ratio >= 0.5:
            strong.append("sudo 记录共 %d 条，其中 %d 条没有终端号（占 %.0f%%），大部分操作不是在终端里完成的；例如 %s"
                          % (len(sudo), len(notty_sudo), notty_ratio * 100, examples))
        elif len(notty_sudo) >= 3:
            medium.append(desc)
        else:
            weak.append(desc)

    # 2) 软件安装在命令历史/终端 sudo 里都找不到（只看 auth.log 覆盖的时间段，更早的历史可能已被覆盖）
    auth_epochs = [e for e in (_ts_epoch(x[1]) for x in sudo + logins) if e is not None]
    auth_start = min(auth_epochs) if auth_epochs else None
    interactive = hist_cmds + [s[3] for s in tty_sudo]
    unmatched = []
    for a in apts:
        e = _ts_epoch(a[1])
        if auth_start is None or e is None or e < auth_start:
            continue
        pkgs = _pkg_tokens(a[2])
        if pkgs and not any(any(p in c for p in pkgs) for c in interactive):
            unmatched.append(a)
    if unmatched:
        desc = "；".join("%s「%s」" % (u[1], u[2][:50]) for u in unmatched[:3])
        if len(unmatched) >= 2:
            strong.append("有 %d 次软件安装在命令历史和终端 sudo 记录里都找不到（不是在终端里执行的）：%s" % (len(unmatched), desc))
        else:
            medium.append("有 1 次软件安装在命令历史和终端 sudo 记录里都找不到：%s" % desc)

    # 3) 命令历史几乎为空，但系统有实际改动
    if len(hist_cmds) < MIN_COMMANDS and not tty_sudo and (apts or len(sudo) >= 5):
        medium.append("命令历史只有 %d 条、也没有终端 sudo，但系统里有 %d 次软件安装、%d 条 sudo 操作"
                      % (len(hist_cmds), len(apts), len(sudo)))

    # 4) AI 代理残留
    if transcripts:
        strong.append("虚拟机里有 AI 代理的会话记录文件 %s 个（~/.claude/projects、~/.codex/sessions 等）" % transcripts[0][1])
    if procs:
        strong.append("虚拟机里正在运行 AI 代理进程：%s" % procs[0][:90])
    agent_cli_used = [c for c in hist_cmds if AGENT_CLI.search(c)]
    if agent_cli_used:
        strong.append("命令历史里启动过会自己执行命令的 AI 代理：「%s」" % agent_cli_used[0][:60])
    agent_ext = [e for e in exts if AGENT_EXT.search(e)]
    if agent_ext:
        medium.append("VS Code / Cursor 远程服务里装有 AI 智能体扩展：%s" % "、".join(agent_ext[:3]))
    agent_named = [d[1] for d in agent_dirs if d[1] in ("~/.claude", "~/.codex", "~/.gemini", "~/.aider", "~/.cline")]
    if agent_named and not transcripts:
        medium.append("虚拟机里有 AI 代理的配置目录：%s" % "、".join(agent_named))
    if any(d[1] in ("~/.vscode-server", "~/.cursor-server", "~/.windsurf-server") for d in agent_dirs) and not agent_ext:
        weak.append("用过 VS Code/Cursor 远程连接（本身不算 AI，仅作参考）")

    # 5) 没有终端的 SSH 会话：上传文件、VS Code、本系统检测也会产生，只作参考
    tty_epochs = [e for e in (_ts_epoch(t[1]) for t in tty_logins) if e is not None]
    notty_logins = [l for l in logins if (lambda e: e is not None and not any(abs(e - t) <= 3 for t in tty_epochs))(_ts_epoch(l[1]))]
    short = [s for s in sessions if len(s) > 2 and s[2].isdigit() and int(s[2]) <= 5]
    if len(notty_logins) >= 5:
        weak.append("有 %d 次没有终端的 SSH 登录（其中 %d 个会话在 5 秒内结束）。上传文件、VS Code 远程连接、本系统检测都会产生这种记录，仅作参考"
                    % (len(notty_logins), len(short)))

    # 6) 从没用过编辑器
    if sudo and not editors and not any(EDIT_CMD.search(c + " ") for c in interactive):
        weak.append("没有任何 vim/nano 等编辑器的使用痕迹")

    hit = bool(strong) or len(medium) >= 2
    # 学生自己在终端里做了大量操作 → 只是“部分 AI 直接操作”
    interactive_work = len(tty_sudo) >= 5 or len(hist_cmds) >= 20
    if not hit:
        scope = ""
    elif interactive_work and notty_ratio < 0.5:
        scope = "partial"
    else:
        scope = "full"
    return {"strong": strong, "medium": medium, "weak": weak, "hit": hit, "scope": scope,
            "available": bool(lines), "unreadable_auth": "NOTE|auth_log_unreadable" in lines,
            "tty_sudo": len(tty_sudo), "notty_sudo": len(notty_sudo)}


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
    # 同一条复合命令（如 sudo pvs && sudo vgs && sudo lvs）在 sudo 日志里会拆成同一秒的多条，不算“间隔短”
    compound_hist = [c.text for c in parsed.commands if "&&" in c.text or ";" in c.text]

    def _same_command(a: Command, b: Command) -> bool:
        if ts_source != "sudo 日志" or b.ts - a.ts > 1:
            return False
        return any(a.text in h and b.text in h for h in compound_hist)

    pairs = [(a, b, b.ts - a.ts) for a, b in zip(ts_cmds, ts_cmds[1:])
             if b.ts - a.ts >= 0 and not _same_command(a, b)]
    fast = [(a, b, d) for a, b, d in pairs if d <= 2.0]
    fast_ratio = len(fast) / len(pairs) if pairs else 0.0
    d1_avail = len(ts_cmds) >= 6
    d1_hit = d1_avail and len(fast) >= 3 and (fast_ratio >= 0.15 or len(pairs) < 20)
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
    # 按比例判定：命令很多时，零星几条长命令（课件里也常见）不算
    d3_hit = (len(compounds) >= 2 and compound_ratio >= 0.10) or (len(compounds) >= 1 and compound_ratio >= 0.25)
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
    paste = parsed.comment_lines
    if parsed.paste_lines:
        weak.append("命令历史里有 %d 处整段粘贴留下的「[200~ … ~」痕迹，例如「%s」"
                    % (len(parsed.paste_lines), parsed.paste_lines[0][:60]))
    if len(paste) >= 3:
        weak.append("命令历史里有 %d 行像是从 AI 回答里一起复制进来的注释/提示符（\"# 1. …\"、\"$ \"、```），例如「%s」"
                    % (len(paste), paste[0][:60]))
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

    # ---------- D5 AI 直接操作虚拟机 ----------
    agent = detect_agent(parsed)
    d5_hit = agent["hit"]
    if not agent["available"]:
        d5_detail = "没有操作方式记录（手动上传/演示日志，或采集时未读到系统日志），无法检验"
    elif d5_hit:
        scope_txt = "全程" if agent["scope"] == "full" else "部分操作（学生自己也在终端里做了 %d 条 sudo 操作）" % agent["tty_sudo"]
        d5_detail = "%s由 AI 代理直接执行：" % scope_txt + "；".join((agent["strong"] + agent["medium"])[:4])
    elif agent["medium"]:
        d5_detail = "有可疑迹象但不足以定性：" + "；".join(agent["medium"][:3])
    else:
        d5_detail = "未见 AI 代理直接操作：sudo 共 %d 条带终端号（在终端里执行）、%d 条没有终端号" % (
            agent["tty_sudo"], agent["notty_sudo"])
        if agent["weak"]:
            d5_detail += "；参考：" + "；".join(agent["weak"][:2])
    if agent["unreadable_auth"]:
        d5_detail += "（注意：学生账号无法读取 /var/log/auth.log，部分证据缺失）"
    dimensions.append({"key": "agent", "name": "AI 直接操作虚拟机", "hit": d5_hit,
                       "high": bool(agent["strong"]), "available": agent["available"], "detail": d5_detail})

    hits = [d for d in dimensions if d["hit"]]
    hit_count = len(hits)
    checkable_core = sum(1 for d in dimensions[:2] if d["available"])

    # ---------- 最终结论 ----------
    if d5_hit and agent["scope"] == "full":
        verdict = VERDICT_AI
        reason = "AI 直接操作虚拟机，学生没有动手：" + ((agent["strong"] or agent["medium"])[0])
    elif d5_hit:
        verdict = VERDICT_AI
        reason = "部分操作由 AI 代理直接完成（学生自己也做了一部分）：" + ((agent["strong"] or agent["medium"])[0])
    elif n < MIN_COMMANDS and not strong:
        verdict, reason = VERDICT_UNKNOWN, "有效命令只有 %d 条（少于 %d 条），样本太少无法判定" % (n, MIN_COMMANDS)
    elif strong:
        verdict, reason = VERDICT_AI, "D4 发现使用 AI 的直接证据"
    elif hit_count >= 2:
        verdict, reason = VERDICT_AI, "命中 %d 个维度（%s），≥2 个即判定为 AI 生成" % (
            hit_count, "、".join(d["name"] for d in hits))
    elif hit_count == 1:
        verdict, reason = VERDICT_UNKNOWN, "只命中 1 个维度（%s），单一疑点不足以定性，建议老师人工复核" % hits[0]["name"]
    elif checkable_core == 0:
        verdict, reason = VERDICT_UNKNOWN, "5 个维度均未命中，但命令没有时间戳也没有执行输出（D1、D2 无法检验），证据不足"
    else:
        verdict, reason = VERDICT_HUMAN, "5 个维度均未命中，且有 %d 个关键维度（时间间隔/报错情况）有数据可检验" % checkable_core

    # AI 参与方式
    if d5_hit:
        ai_mode = MODE_AGENT if agent["scope"] == "full" else MODE_PARTIAL
    elif agent["medium"]:
        ai_mode = MODE_SUSPECT
        reason += "；另外：%s，疑似有一段由 AI 代理直接操作，建议老师重点看" % agent["medium"][0]
    elif verdict == VERDICT_AI:
        ai_mode = MODE_PASTE
    else:
        ai_mode = MODE_NONE
    mode_signals = agent["strong"] + agent["medium"] + agent["weak"]

    if verdict == VERDICT_AI and d5_hit and agent["scope"] == "partial":
        confidence = min(95, 70 + 8 * len(agent["strong"]) + 4 * len(agent["medium"]))
    elif verdict == VERDICT_AI and d5_hit:
        confidence = min(98, 75 + 8 * len(agent["strong"]) + 4 * len(agent["medium"]))
    elif verdict == VERDICT_AI:
        confidence = min(98, 60 + 10 * hit_count + (20 if strong else 0))
    elif verdict == VERDICT_HUMAN:
        confidence = min(90, 60 + 10 * (checkable_core + 1))
    else:
        confidence = None

    evidence = []
    for d in dimensions:
        mark = "命中" if d["hit"] else ("未命中" if d["available"] else "无法检验")
        evidence.append("【%s】%s：%s" % (d["name"], mark, d["detail"]))
    for s in agent["weak"]:
        evidence.append("【操作方式·参考】%s" % s)
    evidence.append("AI 参与方式：%s" % ai_mode)
    evidence.append("结论：%s。依据：%s" % (verdict, reason))

    return {
        "verdict": verdict,
        "reason": reason,
        "confidence": confidence,
        "is_ai": verdict == VERDICT_AI,
        "ai_mode": ai_mode,
        "mode_signals": mode_signals,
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
        "summary": "命中 %d/5 个维度：%s" % (hit_count, "、".join(d["name"] for d in hits) or "无"),
    }
