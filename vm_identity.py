"""虚拟机身份识别：防止多个学号用同一台虚拟机提交检测。

每次进入虚拟机检测时采集 4 个身份特征（见 log_fetcher._vm_ids）：
    product_uuid  BIOS UUID：VMware 给每台虚拟机生成，复制虚拟机时选“我已复制”会重新生成（只有 root 能读，可能读不到）
    machine_id    /etc/machine-id：安装 Ubuntu 时生成，克隆/复制虚拟机不会变
    host_key      SSH 主机密钥指纹：安装 openssh-server 时生成，克隆/复制虚拟机不会变
    macs          网卡 MAC 地址

判定规则：两次提交有 ≥2 个特征相同 → 视为同一台虚拟机（或它的复制品）。
一台虚拟机归属于第一个用它完成检测的学号；其他学号再用它提交，直接判为「疑似使用他人虚拟机」，不做 AI 检测。
老师在详情页点「重新判定」可以放行（确认确实是本人的虚拟机），放行后该学号再用这台虚拟机提交不再拦截。
"""
from __future__ import annotations

import json

KEY_LABELS = {
    "product_uuid": "BIOS UUID",
    "machine_id": "machine-id",
    "host_key": "SSH 主机密钥",
    "macs": "网卡 MAC",
}
MIN_MATCHES = 2


def load(text: str | None) -> dict:
    try:
        data = json.loads(text or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def matched_keys(a: dict, b: dict) -> list[str]:
    """两台虚拟机相同的身份特征（两边都有值才比较）。"""
    keys = []
    for k in KEY_LABELS:
        va, vb = a.get(k), b.get(k)
        if not va or not vb:
            continue
        if k == "macs":
            if set(va) & set(vb):
                keys.append(k)
        elif va == vb:
            keys.append(k)
    return keys


def is_same_vm(a: dict, b: dict) -> bool:
    return len(matched_keys(a, b)) >= MIN_MATCHES


def find_owner(prior_rows, student_no: str, ids: dict, shared_verdict: str):
    """在以前的提交里找这台虚拟机的主人。

    prior_rows：之前的提交（需含 id, student_no, student_name, created_at, ai_level, vm_ids），按 id 升序。
    返回 (owner_row, matched_keys)；这台虚拟机没人用过、主人就是本人、或老师已放行本人时返回 (None, [])。
    """
    if not ids or not any(ids.get(k) for k in KEY_LABELS):
        return None, []
    owner, owner_keys = None, []
    for r in prior_rows:
        keys = matched_keys(ids, load(r["vm_ids"]))
        if len(keys) < MIN_MATCHES:
            continue
        if r["student_no"] == student_no:
            # 本人以前用这台虚拟机正常检测过（本来就是主人，或老师已放行）
            if r["ai_level"] != shared_verdict:
                return None, []
            continue
        if owner is None and r["ai_level"] != shared_verdict:
            owner, owner_keys = r, keys
    return owner, owner_keys


def describe(keys: list[str]) -> str:
    return "、".join(KEY_LABELS[k] for k in keys)
