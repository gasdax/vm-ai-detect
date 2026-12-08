"""通过 SSH 登录学生 Ubuntu 虚拟机，采集用于 AI 痕迹判定的证据。

采集内容（只读，不修改虚拟机任何文件）：
1. ~/.bash_history、~/.zsh_history         —— 学生在交互终端里敲过的命令
2. /var/log/auth.log                         —— sudo 记录（带时间和 TTY）、SSH 登录与会话起止
3. last（wtmp）                              —— 带终端（pts）的交互登录记录
4. /var/log/apt/history.log                  —— 系统实际装过/删过哪些软件、何时、谁发起
5. AI 工具与 AI 代理残留                     —— ~/.claude ~/.codex ~/.cursor-server、VS Code 远程扩展、正在运行的代理进程
6. 编辑器使用痕迹                            —— ~/.viminfo、nano 历史
7. 家目录下最近修改的脚本前若干行            —— 判断是否为 AI 生成脚本

其中 2~6 用来区分两类情况：
  · AI 给命令、学生复制到终端执行：命令会出现在 bash_history，sudo 的 TTY 是 pts/N
  · AI 直接操作虚拟机、学生不动手：AI 走非交互 SSH 或在虚拟机里以子进程执行命令，
    不进 bash_history，sudo 的 TTY=unknown，系统有变化（apt 装了软件）但命令历史里找不到
"""
from __future__ import annotations

import base64
import hashlib
import re
import socket
import time
from dataclasses import dataclass, field
from datetime import datetime

import paramiko


class FetchError(Exception):
    """kind = 'connect'：无法连接/登录虚拟机；kind = 'empty'：连上了但没有可分析的数据。"""

    def __init__(self, message: str, kind: str = "connect", vm_ids: dict | None = None):
        super().__init__(message)
        self.kind = kind
        self.vm_ids = vm_ids or {}   # 已连上时采集到的虚拟机身份（用于检查是否用了别人的虚拟机）


@dataclass
class VMEvidence:
    history: str = ""                       # 合并后的命令历史（analyzer 可直接解析）
    sudo_log: str = ""                      # 带时间戳的 sudo 命令（[时间] $ sudo 命令）
    ai_tools: list[str] = field(default_factory=list)   # 发现的 AI 工具痕迹
    mode_lines: list[str] = field(default_factory=list) # 操作方式证据（见 _mode_lines）
    scripts: str = ""                       # 最近修改的脚本片段
    hostname: str = ""
    vm_ids: dict = field(default_factory=dict)  # 虚拟机身份：machine_id / host_key / product_uuid / macs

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
        if self.mode_lines:
            parts.append("# ---- 操作方式证据 ----\n" + "\n".join(self.mode_lines))
        if self.scripts:
            parts.append("# ---- 最近修改的脚本片段 ----\n" + self.scripts)
        return "\n".join(parts).strip()


REMOTE_SCRIPT = r"""
printf '\n%s\n' '===HOSTNAME==='
hostname 2>/dev/null
printf '\n%s\n' '===MACHINE==='
echo "MACHINE_ID|$(cat /etc/machine-id 2>/dev/null)"
for i in /sys/class/net/*; do n=$(basename "$i"); [ -e "$i/device" ] || continue; echo "MAC|$n|$(cat "$i/address" 2>/dev/null)"; done
echo "ROOT_FS|$(findmnt -no UUID / 2>/dev/null)"
printf '\n%s\n' '===BASH_HISTORY==='
cat "$HOME/.bash_history" 2>/dev/null
printf '\n%s\n' '===ZSH_HISTORY==='
cat "$HOME/.zsh_history" 2>/dev/null
printf '\n%s\n' '===AI_TOOLS==='
for p in .aider.conf.yml .aider.chat.history.md .config/github-copilot .chatgpt .config/openai .config/shell_gpt .config/sgpt .tgpt .ollama; do
  [ -e "$HOME/$p" ] && echo "存在配置/目录 ~/$p"
done
for c in codex claude aider sgpt tgpt chatgpt ollama gemini copilot gh-copilot llm cursor; do
  command -v "$c" >/dev/null 2>&1 && echo "已安装命令 $c ($(command -v $c))"
done
(pip list 2>/dev/null; pip3 list 2>/dev/null) | grep -iE '^(openai|anthropic|langchain|zhipuai|dashscope|shell-gpt|aider-chat|llm) ' | sort -u | sed 's/^/pip 包 /'
printf '\n%s\n' '===NOW==='
date +%s
printf '\n%s\n' '===AGENT==='
for d in .claude .codex .cursor-server .vscode-server .gemini .aider .continue .cline .windsurf-server; do
  [ -e "$HOME/$d" ] && echo "AGENT_DIR|~/$d|$(stat -c %Y "$HOME/$d" 2>/dev/null)"
done
n=$(find "$HOME/.claude/projects" "$HOME/.codex/sessions" "$HOME/.gemini/tmp" -type f \( -name '*.jsonl' -o -name '*.json' \) 2>/dev/null | wc -l)
[ "$n" -gt 0 ] && echo "AGENT_TRANSCRIPTS|$n|$(find "$HOME/.claude/projects" "$HOME/.codex/sessions" "$HOME/.gemini/tmp" -type f -printf '%T@\n' 2>/dev/null | sort -n | tail -1 | cut -d. -f1)"
ls "$HOME/.vscode-server/extensions" "$HOME/.cursor-server/extensions" "$HOME/.windsurf-server/extensions" 2>/dev/null \
  | grep -iE 'copilot|claude|cline|roo-cline|continue|codex|chatgpt|gemini|cursor|windsurf|codeium' | sed 's/^/AGENT_EXT|/'
ps -eo etimes=,args= 2>/dev/null | grep -iE 'claude|codex|aider|copilot|cline|gemini|cursor-server|windsurf' | grep -v grep \
  | head -n 10 | sed 's/^ */AGENT_PROC|/'
[ -s "$HOME/.viminfo" ] && echo "EDITOR|vim|$(stat -c %Y "$HOME/.viminfo")"
for f in "$HOME/.local/share/nano/search_history" "$HOME/.nano/search_history" "$HOME/.local/share/nano/filepos_history"; do
  [ -e "$f" ] && echo "EDITOR|nano|$(stat -c %Y "$f")"
done
printf '\n%s\n' '===APT==='
zcat /var/log/apt/history.log.1.gz 2>/dev/null | tail -n 3000
cat /var/log/apt/history.log 2>/dev/null
printf '\n%s\n' '===LAST==='
last -F -w -i 2>/dev/null | head -n 300
printf '\n%s\n' '===SCRIPTS==='
find "$HOME" -maxdepth 3 -type f \( -name '*.sh' -o -name '*.py' -o -name '*.conf' -o -name '*.yml' -o -name '*.yaml' \) \
  -not -path '*/.*' -mtime -60 2>/dev/null | head -n 8 | while read f; do
  echo "##### FILE: $f"
  head -n 40 "$f" 2>/dev/null
done
"""

# BIOS UUID（VMware 每台虚拟机不同）只有 root 能读；读不到就只用 machine-id、SSH 主机密钥和网卡 MAC
UUID_SCRIPT = r"""
cat /sys/class/dmi/id/product_uuid 2>/dev/null || sudo -S -p '' cat /sys/class/dmi/id/product_uuid 2>/dev/null
"""

# auth.log 需要 adm 组或 sudo；用学生提供的密码 sudo -S 读取，读不到就跳过
AUTH_LOG_SCRIPT = r"""
( cat /var/log/auth.log.1 /var/log/auth.log 2>/dev/null || sudo -S -p '' cat /var/log/auth.log.1 /var/log/auth.log 2>/dev/null ) \
  | grep -aE ' sudo(\[[0-9]+\])?: .*COMMAND=| sshd\[[0-9]+\]: (Accepted |pam_unix\(sshd:session\): session (opened|closed))' | tail -n 4000
"""

MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}
TS_HEAD = re.compile(
    r"^(?:(?P<iso>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\S*|(?P<mon>[A-Z][a-z]{2})\s+(?P<day>\d{1,2})\s+(?P<hms>\d{2}:\d{2}:\d{2}))"
)
SUDO_LINE = re.compile(r"sudo(?:\[\d+\])?:\s+(?P<user>\S+)\s*:.*?COMMAND=(?P<cmd>.*)$")
SUDO_TTY = re.compile(r"TTY=(?P<tty>[^ ;]+)")
SSHD_LINE = re.compile(r"sshd\[(?P<pid>\d+)\]:\s+(?P<msg>.*)$")
LAST_LINE = re.compile(
    r"^(?P<user>\S+)\s+(?P<tty>pts/\d+|tty\d+|:\d+)\s+(?P<ip>\S+)\s+\w{3}\s+(?P<mon>\w{3})\s+(?P<day>\d{1,2})\s+"
    r"(?P<hms>\d{2}:\d{2}:\d{2})\s+(?P<year>\d{4})"
)
OUR_WINDOW_SECONDS = 600   # 采集前 10 分钟内的登录/sudo 视为本系统自己的检测动作，不计入


def _auth_ts(line: str) -> str | None:
    m = TS_HEAD.match(line.strip())
    if not m:
        return None
    if m.group("iso"):
        return m.group("iso").replace("T", " ")
    return "%04d-%02d-%02d %s" % (datetime.now().year, MONTHS.get(m.group("mon"), 1),
                                  int(m.group("day")), m.group("hms"))


def _epoch(ts: str) -> float:
    return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").timestamp()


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


def _sections(text: str) -> dict:
    result = {}
    name = None
    buf = []
    for line in text.splitlines():
        # 上一段最后一行没有换行时，标记会粘在行尾（如 "tail -n 30 x.log===ZSH_HISTORY==="）
        m = re.match(r"^(.*?)===([A-Z_]+)===$", line.strip())
        if m:
            if m.group(1) and name:
                buf.append(m.group(1))
            if name:
                result[name] = "\n".join(buf).strip()
            name = m.group(2)
            buf = []
        elif name:
            buf.append(line)
    if name:
        result[name] = "\n".join(buf).strip()
    return result


SELF_TOLERANCE = 120   # 与本系统历次检测时间相差 2 分钟内的登录视为系统自己的检测


def _is_self(ts: str, cutoff: float | None, self_times: list[float]) -> bool:
    e = _epoch(ts)
    if cutoff is not None and e >= cutoff:
        return True
    return any(abs(e - t) <= SELF_TOLERANCE for t in self_times)


def _parse_auth(auth_raw: str, username: str, cutoff: float | None, self_times: list[float] | None = None):
    """返回 (sudo 终端格式行, 操作方式证据行)。self_times：本系统以往检测这台虚拟机的时间（已换算成虚拟机时钟）。"""
    sudo_lines, mode = [], []
    opened: dict[str, str] = {}
    self_times = self_times or []
    for line in auth_raw.splitlines():
        ts = _auth_ts(line)
        if not ts:
            continue
        mine = _is_self(ts, cutoff, self_times)
        s = SUDO_LINE.search(line)
        if s and "COMMAND=" in line:
            if mine or s.group("user") != username:
                continue
            cmd = re.sub(r"^/usr/s?bin/|^/s?bin/", "", s.group("cmd").strip())
            if "/var/log/auth.log" in cmd or "/sys/class/dmi/id/product_uuid" in cmd:   # 本系统自己的读取
                continue
            tty = SUDO_TTY.search(line)
            sudo_lines.append("[%s] $ sudo %s" % (ts, cmd))
            mode.append("SUDO|%s|%s|%s" % (ts, tty.group("tty") if tty else "?", cmd))
            continue
        d = SSHD_LINE.search(line)
        if not d or mine:
            continue
        pid, msg = d.group("pid"), d.group("msg")
        if msg.startswith("Accepted ") and (" for %s " % username) in msg:
            ip = re.search(r" from (\S+)", msg)
            mode.append("SSH_LOGIN|%s|%s" % (ts, ip.group(1) if ip else ""))
        elif ("session opened for user %s" % username) in msg:
            opened[pid] = ts
        elif ("session closed for user %s" % username) in msg and pid in opened \
                and not _is_self(opened[pid], cutoff, self_times):
            start = opened.pop(pid)
            mode.append("SSH_SESSION|%s|%d" % (start, max(0, int(_epoch(ts) - _epoch(start)))))
    return sudo_lines, mode


def _parse_last(last_raw: str, username: str, cutoff: float | None) -> list[str]:
    out = []
    for line in last_raw.splitlines():
        m = LAST_LINE.match(line.strip())
        if not m or m.group("user") != username or not m.group("tty").startswith("pts/"):
            continue
        ts = "%s-%02d-%02d %s" % (m.group("year"), MONTHS.get(m.group("mon"), 1), int(m.group("day")), m.group("hms"))
        if cutoff is not None and _epoch(ts) >= cutoff:
            continue
        out.append("TTY_LOGIN|%s|%s|%s" % (ts, m.group("tty"), m.group("ip")))
    return out


def _parse_apt(apt_raw: str) -> list[str]:
    out = []
    for block in re.split(r"\n\s*\n", apt_raw or ""):
        start = re.search(r"Start-Date:\s*(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}:\d{2})", block)
        cmd = re.search(r"Commandline:\s*(.+)", block)
        who = re.search(r"Requested-By:\s*(\S+)", block)
        if start and cmd and re.search(r"\b(install|remove|purge|reinstall)\b", cmd.group(1)):
            out.append("APT|%s %s|%s|%s" % (start.group(1), start.group(2), cmd.group(1).strip(),
                                           who.group(1) if who else ""))
    return out[-200:]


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
        raise FetchError("SSH 连接超时：请检查本地电脑 IP 和映射端口是否正确（参考实验四第 4 小任务），虚拟机是否开机、SSH 服务是否开启") from None
    except socket.gaierror:
        raise FetchError("IP/主机名无法解析：%s" % host) from None
    except Exception as exc:
        message = str(exc)
        if "Unable to connect" in message or "refused" in message.lower() or "10061" in message:
            message = "无法连接（连接被拒绝），可能虚拟机未开机、端口映射没配好或端口填错，或 SSH 服务未启动"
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
                        timeout: int = 15, self_times: list[float] | None = None) -> VMEvidence:
    """self_times：本系统以前检测这台虚拟机的时间（服务器 epoch），用来排除系统自己留下的登录记录。"""
    local_now = time.time()
    client = _connect(host, port, username, password, timeout)
    try:
        try:
            raw = _run(client, REMOTE_SCRIPT, timeout=timeout * 2)
        except Exception as exc:
            raise FetchError("已连上虚拟机，但执行采集命令失败：%s" % exc, kind="empty") from None
        try:
            auth_raw = _run(client, AUTH_LOG_SCRIPT, timeout=timeout, stdin_text=password)
        except Exception:
            auth_raw = ""
        try:
            uuid_raw = _run(client, UUID_SCRIPT, timeout=timeout, stdin_text=password)
        except Exception:
            uuid_raw = ""
        host_key = _host_key_fingerprint(client)
    finally:
        client.close()

    parts = _sections(raw)
    try:
        now = float(parts.get("NOW", "").strip() or 0)
    except ValueError:
        now = 0.0
    cutoff = now - OUR_WINDOW_SECONDS if now else None
    # 虚拟机时钟可能和服务器不一致：按本次的时差把历次检测时间换算到虚拟机时钟
    offset = (now - local_now) if now else 0.0
    vm_self_times = [t + offset for t in (self_times or [])]

    ev = VMEvidence(hostname=parts.get("HOSTNAME", "").strip())
    ev.vm_ids = _vm_ids(parts.get("MACHINE", ""), uuid_raw, host_key, ev.hostname)
    chunks = []
    bash = parts.get("BASH_HISTORY", "")
    zsh = _convert_zsh(parts.get("ZSH_HISTORY", ""))
    if bash:
        chunks.append("# ---- bash history ----\n" + bash)
    if zsh:
        chunks.append("# ---- zsh history ----\n" + zsh)
    ev.history = "\n".join(chunks).strip()

    sudo_lines, mode = _parse_auth(auth_raw, username, cutoff, vm_self_times)
    ev.sudo_log = "\n".join(sudo_lines)
    mode += _parse_last(parts.get("LAST", ""), username, cutoff)
    mode += _parse_apt(parts.get("APT", ""))
    mode += [l.strip() for l in parts.get("AGENT", "").splitlines() if "|" in l]
    if not auth_raw.strip():
        mode.append("NOTE|auth_log_unreadable")
    ev.mode_lines = mode
    ev.ai_tools = [l.strip() for l in parts.get("AI_TOOLS", "").splitlines() if l.strip()]
    ev.scripts = parts.get("SCRIPTS", "")[:8000]

    has_changes = any(l.startswith("APT|") for l in mode)
    if not ev.history and not ev.sudo_log and not has_changes:
        raise FetchError(
            "已连上虚拟机，但没有读到任何命令记录（命令历史、sudo 日志、软件安装记录都为空）。"
            "可能是实验还没做、终端没正常退出导致历史未写盘，或历史被清空。",
            kind="empty", vm_ids=ev.vm_ids,
        )
    return ev


def _host_key_fingerprint(client: paramiko.SSHClient) -> str:
    """SSH 主机密钥指纹（与 ssh-keygen -lf 显示的 SHA256 一致）。每台装好的 Ubuntu 首次启动时随机生成。"""
    try:
        key = client.get_transport().get_remote_server_key()
        digest = base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")
        return "%s SHA256:%s" % (key.get_name(), digest)
    except Exception:
        return ""


def _vm_ids(machine_raw: str, uuid_raw: str, host_key: str, hostname: str) -> dict:
    ids: dict = {"machine_id": "", "host_key": host_key, "product_uuid": "", "macs": [],
                 "root_fs": "", "hostname": hostname}
    for line in (machine_raw or "").splitlines():
        parts = line.strip().split("|")
        if parts[0] == "MACHINE_ID" and len(parts) > 1:
            ids["machine_id"] = parts[1].strip()
        elif parts[0] == "MAC" and len(parts) > 2 and parts[2].strip() not in ("", "00:00:00:00:00:00"):
            ids["macs"].append(parts[2].strip().lower())
        elif parts[0] == "ROOT_FS" and len(parts) > 1:
            ids["root_fs"] = parts[1].strip()
    m = re.search(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", uuid_raw or "")
    if m:
        ids["product_uuid"] = m.group(0).lower()
    ids["macs"] = sorted(set(ids["macs"]))
    return ids


def fetch_vm(host: str, port: int, username: str, password: str, timeout: int = 15,
             self_times: list[float] | None = None) -> tuple[str, dict]:
    """返回 (合并后的采集文本, 虚拟机身份信息)。"""
    ev = collect_vm_evidence(host, port, username, password, timeout, self_times)
    return ev.to_text(), ev.vm_ids


def fetch_vm_log(host: str, port: int, username: str, password: str, timeout: int = 15,
                 self_times: list[float] | None = None) -> str:
    """返回合并后的文本，交给 analyzer 解析。"""
    return collect_vm_evidence(host, port, username, password, timeout, self_times).to_text()
