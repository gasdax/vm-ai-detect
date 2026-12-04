"""通过 SSH 登录学生 Ubuntu 虚拟机，采集用于 AI 痕迹判定的证据。

采集内容（只读，不修改虚拟机任何文件）：
1. ~/.bash_history、~/.zsh_history            —— 学生执行过的命令
2. /var/log/auth.log 里的 sudo 记录            —— 自带时间戳，bash_history 没有时间戳时用来算命令间隔
3. AI 工具痕迹：常见 AI 命令行工具/配置目录、pip 里的 AI SDK、浏览器以外的 AI 客户端
4. 家目录下最近修改的 .sh/.py/.conf 脚本前若干行 —— 判断是否为大段粘贴的 AI 生成脚本
"""
from __future__ import annotations

import re
import socket
from dataclasses import dataclass, field

import paramiko


class FetchError(Exception):
    """kind = 'connect'：无法连接/登录虚拟机；kind = 'empty'：连上了但没有可分析的数据。"""

    def __init__(self, message: str, kind: str = "connect"):
        super().__init__(message)
        self.kind = kind


@dataclass
class VMEvidence:
    history: str = ""                       # 合并后的命令历史（analyzer 可直接解析）
    sudo_log: str = ""                      # 带时间戳的 sudo 命令（已转成 [时间] $ 命令 格式）
    ai_tools: list[str] = field(default_factory=list)   # 发现的 AI 工具痕迹
    scripts: str = ""                       # 最近修改的脚本片段
    hostname: str = ""

    def to_text(self) -> str:
        parts = []
        if self.hostname:
            parts.append("# 虚拟机主机名：" + self.hostname)
        if self.history:
            parts.append(self.history)
        if self.sudo_log:
            parts.append("# ---- sudo 日志（来自 /var/log/auth.log，带时间戳）----\n" + self.sudo_log)
        if self.ai_tools:
            parts.append("# ---- AI 工具痕迹 ----\n" + "\n".join("# AI_TOOL: " + t for t in self.ai_tools))
        if self.scripts:
            parts.append("# ---- 最近修改的脚本片段 ----\n" + self.scripts)
        return "\n".join(parts).strip()


REMOTE_SCRIPT = r"""
printf '%s\n' '===HOSTNAME==='
hostname 2>/dev/null
printf '%s\n' '===BASH_HISTORY==='
cat "$HOME/.bash_history" 2>/dev/null
printf '%s\n' '===ZSH_HISTORY==='
cat "$HOME/.zsh_history" 2>/dev/null
printf '%s\n' '===AI_TOOLS==='
for p in .codex .claude .aider.conf.yml .aider.chat.history.md .config/github-copilot .continue .cursor .gemini .ollama .config/shell_gpt .config/sgpt .chatgpt .config/openai .tgpt; do
  [ -e "$HOME/$p" ] && echo "存在配置/目录 ~/$p"
done
for c in codex claude aider sgpt tgpt chatgpt ollama gemini copilot gh-copilot llm cursor; do
  command -v "$c" >/dev/null 2>&1 && echo "已安装命令 $c ($(command -v $c))"
done
(pip list 2>/dev/null; pip3 list 2>/dev/null) | grep -iE '^(openai|anthropic|langchain|zhipuai|dashscope|shell-gpt|aider-chat|llm) ' | sort -u | sed 's/^/pip 包 /'
printf '%s\n' '===SCRIPTS==='
find "$HOME" -maxdepth 3 -type f \( -name '*.sh' -o -name '*.py' -o -name '*.conf' -o -name '*.yml' -o -name '*.yaml' \) \
  -not -path '*/.*' -mtime -60 2>/dev/null | head -n 8 | while read f; do
  echo "##### FILE: $f"
  head -n 40 "$f" 2>/dev/null
done
"""

# auth.log 需要 adm 组或 sudo；用学生提供的密码 sudo -S 读取，读不到就跳过
SUDO_LOG_SCRIPT = r"""
( cat /var/log/auth.log /var/log/auth.log.1 2>/dev/null || sudo -S -p '' cat /var/log/auth.log /var/log/auth.log.1 2>/dev/null ) \
  | grep -a ' sudo: ' | grep -a 'COMMAND=' | tail -n 400
"""

AUTH_LINE = re.compile(
    r"^(?:(?P<iso>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\S*|(?P<mon>[A-Z][a-z]{2})\s+(?P<day>\d{1,2})\s+(?P<hms>\d{2}:\d{2}:\d{2}))"
    r".*?sudo:\s+(?P<user>\S+)\s*:.*?COMMAND=(?P<cmd>.*)$"
)
MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}


def _convert_zsh(block: str) -> str:
    """zsh 扩展历史 : 1699999999:0;command -> #1699999999 换行 command"""
    out = []
    for line in block.splitlines():
        m = re.match(r"^:\s*(\d{10}):\d+;(.*)$", line)
        if m:
            out.append("#" + m.group(1))
            out.append(m.group(2))
        elif line.strip():
            out.append(line)
    return "\n".join(out)


def _convert_sudo(block: str, username: str) -> str:
    """auth.log 的 sudo 行 -> [YYYY-MM-DD HH:MM:SS] $ sudo 命令"""
    from datetime import datetime

    year = datetime.now().year
    out = []
    for line in block.splitlines():
        m = AUTH_LINE.match(line.strip())
        if not m or m.group("user") != username:
            continue
        if m.group("iso"):
            ts = m.group("iso").replace("T", " ")
        else:
            ts = "%04d-%02d-%02d %s" % (year, MONTHS.get(m.group("mon"), 1), int(m.group("day")), m.group("hms"))
        cmd = m.group("cmd").strip()
        cmd = re.sub(r"^/usr/s?bin/|^/s?bin/", "", cmd)
        out.append("[%s] $ sudo %s" % (ts, cmd))
    return "\n".join(out)


def _sections(text: str) -> dict:
    result = {}
    name = None
    buf = []
    for line in text.splitlines():
        m = re.match(r"^===([A-Z_]+)===$", line.strip())
        if m:
            if name:
                result[name] = "\n".join(buf).strip()
            name = m.group(1)
            buf = []
        elif name:
            buf.append(line)
    if name:
        result[name] = "\n".join(buf).strip()
    return result


def _connect(host: str, port: int, username: str, password: str, timeout: int) -> paramiko.SSHClient:
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    try:
        client.connect(
            hostname=host, port=int(port), username=username, password=password,
            timeout=timeout, banner_timeout=timeout, auth_timeout=timeout,
            allow_agent=False, look_for_keys=False,
        )
    except paramiko.AuthenticationException:
        raise FetchError("SSH 登录失败：虚拟机账号或密码不正确") from None
    except paramiko.BadHostKeyException:
        raise FetchError("SSH 主机密钥校验失败") from None
    except (socket.timeout, TimeoutError):
        raise FetchError("SSH 连接超时：请检查虚拟机 IP、端口是否正确，虚拟机是否开机、SSH 服务是否开启") from None
    except socket.gaierror:
        raise FetchError("IP/主机名无法解析：%s" % host) from None
    except Exception as exc:
        message = str(exc)
        if "Unable to connect" in message or "refused" in message.lower() or "10061" in message:
            message = "无法连接虚拟机端口（连接被拒绝），可能虚拟机未开机、IP/端口不对，或 SSH 服务未启动"
        raise FetchError("SSH 连接失败：%s" % message) from None
    return client


def _run(client: paramiko.SSHClient, script: str, timeout: int, stdin_text: str | None = None) -> str:
    stdin, stdout, _ = client.exec_command(script, timeout=timeout)
    if stdin_text is not None:
        try:
            stdin.write(stdin_text + "\n")
            stdin.flush()
            stdin.channel.shutdown_write()
        except Exception:
            pass
    return stdout.read().decode("utf-8", errors="replace")


def collect_vm_evidence(host: str, port: int, username: str, password: str,
                        timeout: int = 15) -> VMEvidence:
    client = _connect(host, port, username, password, timeout)
    try:
        try:
            raw = _run(client, REMOTE_SCRIPT, timeout=timeout * 2)
        except Exception as exc:
            raise FetchError("已连上虚拟机，但执行采集命令失败：%s" % exc, kind="empty") from None
        try:
            sudo_raw = _run(client, SUDO_LOG_SCRIPT, timeout=timeout, stdin_text=password)
        except Exception:
            sudo_raw = ""
    finally:
        client.close()

    parts = _sections(raw)
    ev = VMEvidence(hostname=parts.get("HOSTNAME", "").strip())
    chunks = []
    bash = parts.get("BASH_HISTORY", "")
    zsh = _convert_zsh(parts.get("ZSH_HISTORY", ""))
    if bash:
        chunks.append("# ---- bash history ----\n" + bash)
    if zsh:
        chunks.append("# ---- zsh history ----\n" + zsh)
    ev.history = "\n".join(chunks).strip()
    ev.sudo_log = _convert_sudo(sudo_raw, username)
    ev.ai_tools = [l.strip() for l in parts.get("AI_TOOLS", "").splitlines() if l.strip()]
    ev.scripts = parts.get("SCRIPTS", "")[:8000]

    if not ev.history and not ev.sudo_log:
        raise FetchError(
            "已连上虚拟机，但没有读到任何命令记录（~/.bash_history、~/.zsh_history、sudo 日志都为空）。"
            "可能是实验命令还没执行、终端没正常退出导致历史未写盘，或历史被清空。",
            kind="empty",
        )
    return ev


def fetch_vm_log(host: str, port: int, username: str, password: str, timeout: int = 15) -> str:
    """兼容旧接口：返回合并后的文本。"""
    return collect_vm_evidence(host, port, username, password, timeout).to_text()
