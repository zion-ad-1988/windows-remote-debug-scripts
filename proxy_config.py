# -*- coding: utf-8 -*-
"""
NEXUS · 代理配置持久层
======================
全局单一数据源，供 gui_launcher.py（窗口快捷指令）与 systemproxy_watcher.py
（预设代理池）共同读写。

配置文件持久化在 %LOCALAPPDATA%\\NexusFieldDeck\\proxy_config.json，
因此所有变更在脚本重启、操控台重开乃至重新部署后依然生效：

    {
      "version": 1,
      "quick_actions": ["127.0.0.1:20808", ...],   # 操控台指令芯片
      "proxy_pool":    ["127.0.0.1:20808", ...],   # 守候脚本预设代理池
      "monitoring":    true,                       # false = 已清除代理并暂停守候
      "updated_at":    "2026-11-10 11:40:00"
    }

文件缺失或损坏时回退到本模块内置的默认值，保证脚本始终可用。
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import time
from typing import Any, Optional

APP_DIR_NAME = "NexusFieldDeck"
CONFIG_FILENAME = "proxy_config.json"
CONFIG_VERSION = 1

# 操控台指令芯片的出厂默认值（与历史硬编码保持一致）
DEFAULT_QUICK_ACTIONS = [
    "127.0.0.1:20808",
    "127.0.0.1:9990",
    "127.0.0.1:8890",
    "127.0.0.1:10889",
    "127.0.0.1:7897",
]

# 守候脚本预设代理池的出厂默认值（序号 1 为默认代理）
DEFAULT_PROXY_POOL = [
    "127.0.0.1:7897",
    "127.0.0.1:20808",
    "127.0.0.1:10999",
    "127.0.0.1:9990",
    "127.0.0.1:8890",
]

# 单侧配置项上限（与按键编号展示、界面高度相匹配）
MAX_ENTRIES = 12

# 守候开关默认值：true = 持续校验并强制代理生效
DEFAULT_MONITORING = True

# Windows 代理例外列表出厂默认值（严格使用分号分隔，仅含域名、*.x.com、IP、通配段与 <local>）
DEFAULT_BYPASS_LIST = (
    "*.s2api.top;s2api.top;api.100022.xyz;*.100022.xyz;api.280181.xyz;"
    "picpi.top;*.picpi.top;us.picpi.top;api.picpi.top;cn.picpi.top;"
    "*.processon.com;*.wps.cn;*.trae.cn;*.kdocs.cn;*.1kcode.com;"
    "*.snowballbi.com;copilot.tencent.com;galileotelemetry.tencent.com;"
    "*.shimo.im;*.bing.com;*.bing.cn;ai.i1988.top;cost.i1988.top;"
    "ddns.i1988.top;ddnsgo.i1988.top;*.microsoft.com;*.live.com;"
    "*.microsoftonline.com;*.windows.net;localhost;127.*;192.168.*;10.*;"
    "172.16.*;172.17.*;172.18.*;172.19.*;172.20.*;172.21.*;172.22.*;172.23.*;"
    "172.24.*;172.25.*;172.26.*;172.27.*;172.28.*;172.29.*;172.30.*;172.31.*;"
    "<local>"
)

_PROTOCOL_PREFIXES = ("http://", "https://", "socks5://", "socks://", "socks=")
_LOCAL_HOSTS = ("127.0.0.1", "localhost")
_BYPASS_ILLEGAL_CHARS = set("\\?#@\"',;")


def config_dir() -> str:
    """配置目录：优先用户级 LOCALAPPDATA，缺失时回退到脚本目录。"""
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        base = os.path.join(os.path.expanduser("~"), "AppData", "Local")
    if not base:
        return os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, APP_DIR_NAME)


def config_path() -> str:
    return os.path.join(config_dir(), CONFIG_FILENAME)


def normalize_proxy(value: Any) -> Optional[str]:
    """把用户输入规范化为 host:port（或裸域名），非法输入返回 None。

    接受形式：7890 / 127.0.0.1:7890 / 127.0.0.1 7890 /
              http://127.0.0.1:7890/ / socks5://proxy.local:1080
    """
    if value is None:
        return None
    val = str(value).strip().replace("：", ":")
    if not val:
        return None

    if val.isdigit():
        port = int(val)
        return f"127.0.0.1:{port}" if 1 <= port <= 65535 else None

    lowered = val.lower()
    for prefix in _PROTOCOL_PREFIXES:
        if lowered.startswith(prefix):
            val = val[len(prefix):]
            break
    val = val.strip().rstrip("/")

    if " " in val:
        parts = [p for p in val.split() if p]
        if len(parts) == 2:
            val = f"{parts[0]}:{parts[1]}"

    if ":" in val:
        host, _, port_str = val.rpartition(":")
        host, port_str = host.strip(), port_str.strip()
        if host and port_str.isdigit():
            port = int(port_str)
            if 1 <= port <= 65535:
                return f"{host}:{port}"
        return None

    if "." in val or val.lower() == "localhost":
        return val
    return None


def chip_label(proxy: str) -> str:
    """芯片显示名：本机回环地址只显示端口，其余保留完整地址。"""
    host, sep, port = proxy.rpartition(":")
    if sep and port.isdigit() and host.strip().lower() in _LOCAL_HOSTS:
        return port
    return proxy


def _clean_list(values: Any, fallback: list[str]) -> list[str]:
    """规范化、去重并剔除非法项；结果为空时使用 fallback。"""
    if not isinstance(values, list):
        return list(fallback)

    cleaned: list[str] = []
    for raw in values:
        norm = normalize_proxy(raw)
        if norm and norm not in cleaned:
            cleaned.append(norm)
        if len(cleaned) >= MAX_ENTRIES:
            break
    return cleaned or list(fallback)


def _expand_cidr_for_windows(token: str) -> tuple[bool, list[str]]:
    """把 CIDR / 斜杠掩码写法转换为 Windows ProxyOverride 支持的通配段或 IP。"""
    if "/" not in token:
        return False, []

    candidate = token
    left, _, right = token.partition("/")
    left_parts = left.split(".")
    if (
        left
        and 1 <= len(left_parts) < 4
        and all(p.isdigit() and 0 <= int(p) <= 255 for p in left_parts)
    ):
        candidate = ".".join(left_parts + ["0"] * (4 - len(left_parts))) + "/" + right

    try:
        net = ipaddress.ip_network(candidate, strict=False)
    except ValueError:
        return True, []

    if isinstance(net, ipaddress.IPv6Network):
        return True, []

    prefix = net.prefixlen
    b = net.network_address.packed
    if prefix == 32:
        return True, [str(net.network_address)]
    if 28 <= prefix <= 31:
        return True, [str(ip) for ip in net]
    if prefix == 24:
        return True, [f"{b[0]}.{b[1]}.{b[2]}.*"]
    if 18 <= prefix <= 23:
        return True, [
            f"{sub.network_address.packed[0]}.{sub.network_address.packed[1]}.{sub.network_address.packed[2]}.*"
            for sub in net.subnets(new_prefix=24)
        ]
    if prefix == 16:
        return True, [f"{b[0]}.{b[1]}.*"]
    if 10 <= prefix <= 15:
        return True, [
            f"{sub.network_address.packed[0]}.{sub.network_address.packed[1]}.*"
            for sub in net.subnets(new_prefix=16)
        ]
    if prefix == 8:
        return True, [f"{b[0]}.*"]
    return True, []


def _normalize_bypass_token(raw_token: str) -> tuple[str, list[str]]:
    """校验并规范化单条 Windows 代理例外项。返回 (kind, items)。"""
    token = raw_token.strip()
    if not token:
        return "drop", []

    if token.lower().startswith(("http://", "https://")):
        token = token.split("://", 1)[1]
        if not token:
            return "drop", []

    if token.lower() == "<local>":
        return "ok", ["<local>"]
    if "<" in token or ">" in token:
        return "drop", []

    is_cidr, cidr_items = _expand_cidr_for_windows(token)
    if is_cidr:
        return "cidr", cidr_items

    if any(ch in _BYPASS_ILLEGAL_CHARS or ch.isspace() for ch in token):
        return "drop", []

    if token.startswith("["):
        if "]" not in token:
            return "drop", []
        inner, _, rest = token[1:].partition("]")
        try:
            ip6 = ipaddress.IPv6Address(inner)
        except ValueError:
            return "drop", []
        if rest == "":
            return "ok", [f"[{ip6}]"]
        if rest.startswith(":") and rest[1:].isdigit() and 1 <= int(rest[1:]) <= 65535:
            return "ok", [f"[{ip6}]:{int(rest[1:])}"]
        return "drop", []

    if token.count(":") > 1:
        return "drop", []

    if ":" in token:
        host, _, port_str = token.rpartition(":")
        if not (host and port_str.isdigit() and 1 <= int(port_str) <= 65535):
            return "drop", []
        port_suffix = f":{int(port_str)}"
    else:
        host, port_suffix = token, ""

    try:
        ip4 = ipaddress.IPv4Address(host)
        return "ok", [f"{ip4}{port_suffix}"]
    except ValueError:
        pass

    parts = host.split(".")
    if "*" in parts and not port_suffix and all(p == "*" or p.isdigit() for p in parts):
        star_idx = parts.index("*")
        if 1 <= star_idx <= 3 and len(parts) <= 4:
            head_parts, tail_parts = parts[:star_idx], parts[star_idx:]
            if all(0 <= int(p) <= 255 for p in head_parts) and all(p == "*" for p in tail_parts):
                return "ok", [".".join(str(int(p)) for p in head_parts) + ".*"]
        return "drop", []

    if host.startswith("."):
        rest_dot = host[1:]
        if "." not in rest_dot:
            return "drop", []
        host = "*." + rest_dot

    if host.startswith("*."):
        prefix, rest = "*.", host[2:]
    else:
        prefix, rest = "", host

    if not rest or "*" in rest or rest.startswith(".") or rest.endswith(".") or ".." in rest:
        return "drop", []

    labels = rest.split(".")
    if all(lbl.isdigit() for lbl in labels):
        return "drop", []

    for lbl in labels:
        if not lbl or lbl.startswith("-") or lbl.endswith("-"):
            return "drop", []
        if not all(ch.isalnum() or ch in "-_" for ch in lbl):
            return "drop", []

    return "ok", [f"{prefix}{rest.lower()}{port_suffix}"]


def sanitize_bypass_list_detailed(raw: Any) -> dict:
    """将代理例外列表清洗为 Windows ProxyOverride 合法格式（分号分隔，无 CIDR）。"""
    if isinstance(raw, list):
        raw_str = ";".join(str(x) for x in raw if x is not None)
    else:
        raw_str = "" if raw is None else str(raw)

    comma_fixed = "," in raw_str
    tokens = [t.strip() for t in re.split(r"[;,\s]+", raw_str) if t and t.strip()]

    cleaned: list[str] = []
    seen: set[str] = set()
    cidr_fixed: list[str] = []
    cidr_converted: list[tuple[str, list[str]]] = []
    dropped: list[str] = []
    rejected: list[str] = []

    for tok in tokens:
        kind, items = _normalize_bypass_token(tok)
        if kind == "cidr":
            cidr_fixed.append(tok)
            if items:
                cidr_converted.append((tok, list(items)))
            else:
                rejected.append(tok)
                continue
        elif kind == "drop":
            dropped.append(tok)
            rejected.append(tok)
            continue

        for item in items:
            key = item.lower()
            if key not in seen:
                seen.add(key)
                cleaned.append(item)

    value = ";".join(cleaned)
    return {
        "value": value,
        "items": cleaned,
        "cidr_fixed": cidr_fixed,
        "cidr_converted": cidr_converted,
        "comma_fixed": comma_fixed,
        "dropped": dropped,
        "rejected": rejected,
        "changed": value != raw_str.strip(),
    }


def sanitize_bypass_list(raw: Any) -> str:
    """返回清洗后的 Windows ProxyOverride 字符串。"""
    return sanitize_bypass_list_detailed(raw)["value"]


def _read_payload() -> Optional[dict]:
    path = config_path()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def load() -> dict:
    """读取生效配置。返回 quick_actions / proxy_pool / bypass_list / source / path。"""
    default_bypass = sanitize_bypass_list(DEFAULT_BYPASS_LIST)
    payload = _read_payload()
    if payload is None:
        return {
            "quick_actions": list(DEFAULT_QUICK_ACTIONS),
            "proxy_pool": list(DEFAULT_PROXY_POOL),
            "monitoring": DEFAULT_MONITORING,
            "bypass_list": default_bypass,
            "bypass_source": "default",
            "source": "default",
            "path": config_path(),
        }

    raw_bypass = payload.get("bypass_list")
    custom_bypass = sanitize_bypass_list(raw_bypass) if raw_bypass else ""
    return {
        "quick_actions": _clean_list(payload.get("quick_actions"), DEFAULT_QUICK_ACTIONS),
        "proxy_pool": _clean_list(payload.get("proxy_pool"), DEFAULT_PROXY_POOL),
        "monitoring": bool(payload.get("monitoring", DEFAULT_MONITORING)),
        "bypass_list": custom_bypass or default_bypass,
        "bypass_source": "file" if custom_bypass else "default",
        "source": "file",
        "path": config_path(),
    }


def load_proxy_pool() -> list[str]:
    """守候脚本使用：返回生效的预设代理池（永不为空）。"""
    return load()["proxy_pool"]


def load_bypass_list() -> str:
    """返回符合 Windows 规范的代理例外列表。"""
    return load()["bypass_list"]


def save(quick_actions: list[str], proxy_pool: list[str],
         monitoring: Optional[bool] = None,
         bypass_list: Optional[Any] = None) -> dict:
    """原子写入配置文件并返回落盘内容。

    代理池必须至少保留一项；monitoring 传 None 表示沿用当前值
    （配置台改代理时不改变"是否守候"的状态）。
    """
    quick = _clean_list(quick_actions, [])
    pool = _clean_list(proxy_pool, [])
    if not pool:
        raise ValueError("脚本代理池至少需要保留 1 项")

    existing = _read_payload() or {}
    if monitoring is None:
        monitoring = bool(existing.get("monitoring", DEFAULT_MONITORING))

    default_bypass = sanitize_bypass_list(DEFAULT_BYPASS_LIST)
    if bypass_list is not None:
        sanitized_bypass = sanitize_bypass_list(bypass_list)
        if not sanitized_bypass:
            raise ValueError("代理排除列表至少需要保留 1 项")
        if sanitized_bypass == default_bypass:
            sanitized_bypass = ""
    elif existing.get("bypass_list"):
        sanitized_bypass = sanitize_bypass_list(existing.get("bypass_list"))
        if sanitized_bypass == default_bypass:
            sanitized_bypass = ""
    else:
        sanitized_bypass = ""

    path = config_path()
    payload = {
        "version": CONFIG_VERSION,
        "quick_actions": quick,
        "proxy_pool": pool,
        "monitoring": bool(monitoring),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    if sanitized_bypass:
        payload["bypass_list"] = sanitized_bypass

    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp_path, path)

    payload["path"] = path
    payload["source"] = "file"
    if not sanitized_bypass:
        payload["bypass_list"] = sanitize_bypass_list(DEFAULT_BYPASS_LIST)
        payload["bypass_source"] = "default"
    else:
        payload["bypass_source"] = "file"
    return payload


def set_monitoring(enabled: bool) -> bool:
    """记录守候开关状态（清除代理 / 选定代理时由守候脚本调用）。"""
    cfg = load()
    payload = save(cfg["quick_actions"], cfg["proxy_pool"], monitoring=enabled)
    return bool(payload["monitoring"])


def reset() -> bool:
    """删除用户覆盖配置，回落到内置默认值。"""
    path = config_path()
    try:
        if os.path.exists(path):
            os.remove(path)
            return True
    except OSError:
        pass
    return False