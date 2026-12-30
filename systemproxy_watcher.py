import winreg
import time
import os
import sys
import re
import msvcrt
import ctypes
import queue
import threading
from typing import Optional

# ====== 配置区域 ======
# 内置默认代理池。实际生效列表优先取自 proxy_config.json
#（由操控台「代理配置」面板维护，变更永久生效）；配置缺失时回退到下面的内置值。
PROXY_POOL = [
    "127.0.0.1:7897",
    "127.0.0.1:20808",
    "127.0.0.1:10999",
    "127.0.0.1:9990",
    "127.0.0.1:8890",
]
DEFAULT_PROXY_INDEX = 0
BYPASS_LIST = (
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
CHECK_INTERVAL = 5  # 检测间隔（秒）
REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
CURRENT_PROXY_ROW = 2
STATUS_ROW = 5
PROXY_POOL_START_ROW = 8

# 外部配置覆盖：操控台写入的快捷指令与代理池存放在 proxy_config.json，
# 必须先于布局常量计算应用，行号才能与新代理池长度对齐。
POOL_SOURCE = "builtin"
INITIAL_MONITORING = True
_CUSTOM_BYPASS_RAW: Optional[str] = None
try:
    import proxy_config as _proxy_config
except Exception:
    _proxy_config = None

if _proxy_config is not None:
    try:
        _cfg = _proxy_config.load()
        if _cfg.get("proxy_pool"):
            PROXY_POOL = list(_cfg["proxy_pool"])
            POOL_SOURCE = "file" if _cfg.get("source") == "file" else "builtin"
        INITIAL_MONITORING = bool(_cfg.get("monitoring", True))
        if _cfg.get("bypass_source") == "file" and _cfg.get("bypass_list"):
            _CUSTOM_BYPASS_RAW = str(_cfg["bypass_list"])
    except Exception:
        POOL_SOURCE = "builtin"
        INITIAL_MONITORING = True
        _CUSTOM_BYPASS_RAW = None


def _inspect_bypass(raw: str) -> dict:
    """分析并清洗 Windows 代理例外列表（优先复用 proxy_config，缺失时回退轻量校验）。"""
    if _proxy_config is not None and hasattr(_proxy_config, "sanitize_bypass_list_detailed"):
        return _proxy_config.sanitize_bypass_list_detailed(raw)

    raw_str = "" if raw is None else str(raw)
    comma_fixed = "," in raw_str
    tokens = [t.strip() for t in re.split(r"[;,\s]+", raw_str) if t and t.strip()]
    cleaned: list[str] = []
    seen: set[str] = set()
    cidr_fixed: list[str] = []
    dropped: list[str] = []
    for tok in tokens:
        if "/" in tok:
            cidr_fixed.append(tok)
            continue
        if tok.lower() == "<local>":
            norm = "<local>"
        elif "<" in tok or ">" in tok:
            dropped.append(tok)
            continue
        else:
            norm = tok.lower()
        if norm.lower() not in seen:
            seen.add(norm.lower())
            cleaned.append(norm)
    value = ";".join(cleaned)
    return {
        "value": value,
        "items": cleaned,
        "cidr_fixed": cidr_fixed,
        "comma_fixed": comma_fixed,
        "dropped": dropped,
        "changed": value != raw_str.strip(),
    }


def _describe_bypass_issues(raw: Optional[str]) -> str:
    """提取原 ProxyOverride 中的格式异常原因，便于日志直观呈现。"""
    if not raw:
        return "例外列表为空"
    info = _inspect_bypass(raw)
    reasons: list[str] = []
    if info["cidr_fixed"]:
        sample = ", ".join(info["cidr_fixed"][:3])
        if len(info["cidr_fixed"]) > 3:
            sample += f" 等 {len(info['cidr_fixed'])} 项"
        reasons.append(f"CIDR/斜杠掩码: {sample}")
    if info["comma_fixed"]:
        reasons.append("非规范逗号分隔")
    if info["dropped"]:
        sample = ", ".join(info["dropped"][:2])
        reasons.append(f"无效项: {sample}")
    return "；".join(reasons)


_bypass_init = _inspect_bypass(_CUSTOM_BYPASS_RAW or BYPASS_LIST)
TARGET_BYPASS_LIST = _bypass_init["value"] or _inspect_bypass(BYPASS_LIST)["value"]
TARGET_BYPASS_ITEMS = [item for item in TARGET_BYPASS_LIST.split(";") if item]
_INIT_BYPASS_ISSUE = (
    _describe_bypass_issues(BYPASS_LIST)
    if (_CUSTOM_BYPASS_RAW is None and (_bypass_init["cidr_fixed"] or _bypass_init["comma_fixed"] or _bypass_init["dropped"]))
    else ""
)

# 清除代理的内部指令标识（与"选中的代理地址"区分）
PROXY_OFF = "__proxy_off__"
OFF_TOKENS = {"off", "0", "none", "disable", "取消", "关闭", "清除", "清除代理"}

LOG_START_ROW = PROXY_POOL_START_ROW + len(PROXY_POOL) + 2
MAX_LOG_LINES = 10

# 管道输入缓冲队列（用于支持在 GUI 或重定向模式下接收标准输入）
INPUT_QUEUE: queue.Queue[str] = queue.Queue()


def _stdin_listener():
    """后台监听 sys.stdin，用于管道或重定向环境下的输入"""
    while True:
        try:
            line = sys.stdin.readline()
            if not line:
                break
            INPUT_QUEUE.put(line.strip())
        except Exception:
            break
# ====== 配置结束 ======


def _query_reg_value(key, name: str):
    try:
        return winreg.QueryValueEx(key, name)[0]
    except (FileNotFoundError, OSError):
        return None


def read_registry() -> tuple[Optional[int], Optional[str], Optional[str]]:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH, 0, winreg.KEY_READ) as key:
            enabled = _query_reg_value(key, "ProxyEnable")
            server = _query_reg_value(key, "ProxyServer")
            bypass = _query_reg_value(key, "ProxyOverride")
            return enabled, server, bypass
    except (FileNotFoundError, OSError):
        return None, None, None


def write_registry(enabled: int, server: str, bypass: str):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "ProxyEnable", 0, winreg.REG_DWORD, enabled)
        winreg.SetValueEx(key, "ProxyServer", 0, winreg.REG_SZ, server)
        winreg.SetValueEx(key, "ProxyOverride", 0, winreg.REG_SZ, bypass)


def notify_internet_settings():
    ctypes.windll.wininet.InternetSetOptionW(0, 39, 0, 0)
    ctypes.windll.wininet.InternetSetOptionW(0, 37, 0, 0)


def apply_proxy(proxy_server: str) -> str:
    _, _, old_bypass = read_registry()
    issue = _describe_bypass_issues(old_bypass) if (old_bypass and old_bypass != TARGET_BYPASS_LIST) else ""
    write_registry(1, proxy_server, TARGET_BYPASS_LIST)
    notify_internet_settings()
    ts = time.strftime("%H:%M:%S")
    if issue and "例外列表为空" not in issue:
        return f"[{ts}] 代理已应用 -> {proxy_server}（已同步纠正例外列表: {issue}）"
    return f"[{ts}] 代理已应用 -> {proxy_server}"


def clear_proxy() -> str:
    """关闭并清空当前用户系统代理，供"清除代理"选项使用。"""
    write_registry(0, "", "")
    notify_internet_settings()
    return f"[{time.strftime('%H:%M:%S')}] 系统代理已清除 · 守候保持关闭（输入序号/端口恢复）"


def persist_monitoring(enabled: bool):
    """把守候开关写入持久配置，使清除状态在重启后依然成立。"""
    if _proxy_config is None:
        return
    try:
        _proxy_config.set_monitoring(enabled)
    except Exception:
        pass


def check_and_fix(proxy_server: str) -> str | None:
    """校验并强制恢复目标状态（含代理开关、地址端口与 Windows 代理例外列表）。

    proxy_server 为空表示目标状态是"代理关闭"——同样每轮校验，
    被其它程序重新开启或写入异常例外列表时立即清除。
    """
    enabled, server, bypass = read_registry()
    server_str = server or ""
    bypass_str = bypass or ""
    ts = time.strftime("%H:%M:%S")

    if not proxy_server:
        if enabled == 0 and not server_str and not bypass_str:
            return None
        issue = _describe_bypass_issues(bypass_str) if bypass_str else ""
        write_registry(0, "", "")
        notify_internet_settings()
        if enabled != 0 or server_str:
            if issue:
                return f"[{ts}] 检测到代理被重新开启，已清除（并清理例外列表: {issue}）"
            return f"[{ts}] 检测到代理被重新开启，已再次清除"
        if issue:
            return f"[{ts}] 检测到异常代理例外列表（{issue}），已清空"
        return f"[{ts}] 检测到残留代理例外列表，已清空"

    server_mismatch = (enabled != 1 or server_str != proxy_server)
    bypass_mismatch = (bypass_str != TARGET_BYPASS_LIST)
    if not server_mismatch and not bypass_mismatch:
        return None

    issue = _describe_bypass_issues(bypass_str) if bypass_mismatch else ""
    write_registry(1, proxy_server, TARGET_BYPASS_LIST)
    notify_internet_settings()

    if server_mismatch and bypass_mismatch:
        detail = f"（已纠正例外列表: {issue}）" if issue else "（已同步例外列表）"
        return f"[{ts}] 代理与例外列表已修正 -> {proxy_server}{detail}"
    if server_mismatch:
        return f"[{ts}] 代理已修正 -> {proxy_server}"
    if issue:
        return f"[{ts}] Windows 代理例外列表已纠正（{issue}）"
    return f"[{ts}] Windows 代理例外列表已修正（恢复 {len(TARGET_BYPASS_ITEMS)} 项合规规则）"


def append_log(logs: list[str], msg: str):
    logs.append(msg)
    if len(logs) > MAX_LOG_LINES:
        logs.pop(0)


def normalize_proxy(val: str) -> Optional[str]:
    val = val.strip()
    if not val:
        return None

    # 替换中文全角冒号
    val = val.replace("：", ":")

    # 1. 如果仅输入端口数字，如 "7890"，默认使用 127.0.0.1:端口
    if val.isdigit():
        port = int(val)
        if 1 <= port <= 65535:
            return f"127.0.0.1:{port}"
        return None

    # 2. 如果输入了完整代理地址（带协议前缀），去掉协议前缀
    for prefix in ("http://", "https://", "socks5://", "socks://", "socks="):
        if val.lower().startswith(prefix):
            val = val[len(prefix):]
            break
    val = val.rstrip("/")

    # 支持空格分隔，如 "127.0.0.1 7890"
    if " " in val:
        parts = [p for p in val.split() if p]
        if len(parts) == 2:
            val = f"{parts[0]}:{parts[1]}"

    # 校验 host:port
    if ":" in val:
        parts = val.rsplit(":", 1)
        host, port_str = parts[0].strip(), parts[1].strip()
        if host and port_str.isdigit():
            port = int(port_str)
            if 1 <= port <= 65535:
                return f"{host}:{port}"
    else:
        # 如果是完整的主机/域名地址（如 sssx.sdad）
        if "." in val or val.lower() == "localhost":
            return val

    return None


def read_proxy_choice(logs: list[str]) -> tuple[Optional[str], bool]:
    """读取用户按键输入或管道标准输入。
    返回值: (proxy_address | PROXY_OFF, should_update)
    """
    # 优先检查管道/标准输入队列
    while not INPUT_QUEUE.empty():
        text = INPUT_QUEUE.get_nowait()
        if not text:
            continue

        # 检查是否为清屏/清除指令
        if text.lower() in ("cls", "clear", "clean", "c"):
            logs.clear()
            render_static_screen()
            return None, True

        # 清除系统代理并暂停守候
        if text.lower() in OFF_TOKENS:
            return PROXY_OFF, True

        # 检查是否为固定预设代理编号（1 ~ len(PROXY_POOL)）
        if text.isdigit():
            num = int(text)
            if 1 <= num <= len(PROXY_POOL):
                return PROXY_POOL[num - 1], True

        # 如果不是固定选项，尝试解析为端口或完整代理地址
        norm = normalize_proxy(text)
        if norm:
            append_log(logs, f"[{time.strftime('%H:%M:%S')}] 切换代理: {norm}")
            return norm, True
        else:
            append_log(logs, f"[{time.strftime('%H:%M:%S')}] 无效代理格式: {text}")
            return None, True

    if not sys.stdin.isatty():
        return None, False

    if not msvcrt.kbhit():
        return None, False

    key = msvcrt.getwch()
    if key in ("\x00", "\xe0"):
        if msvcrt.kbhit():
            msvcrt.getwch()
        return None, False

    if key.lower() in ("c", "\x0c"):
        logs.clear()
        render_static_screen()
        return None, True

    # 按 0 清除系统代理
    if key == "0":
        return PROXY_OFF, True

    # 控制台按键单键判断：1 ~ len(PROXY_POOL)
    if key.isdigit():
        num = int(key)
        if 1 <= num <= len(PROXY_POOL):
            return PROXY_POOL[num - 1], True

    return None, False


def enable_virtual_terminal():
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.GetStdHandle(-11)
    mode = ctypes.c_uint()
    if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        return
    kernel32.SetConsoleMode(handle, mode.value | 0x0004)


def write_at(row: int, text: str = ""):
    sys.stdout.write(f"\033[{row};1H\033[2K{text}")


def render_static_screen():
    # 直接发送 ANSI 清屏序列，避免后台运行时创建 cmd 窗口。
    pool_src = "配置" if POOL_SOURCE == "file" else "内置"
    bypass_src = "配置" if _CUSTOM_BYPASS_RAW else "内置"
    sys.stdout.write("\x1b[2J\x1b[H")
    sys.stdout.write(
        f"系统代理监控已启动 (间隔 {CHECK_INTERVAL}s | 代理池: {pool_src} | 例外: {len(TARGET_BYPASS_ITEMS)} 项[{bypass_src}])\n"
    )
    sys.stdout.write("\n")
    sys.stdout.write("按 Ctrl+C 停止 · 输入 0 / off 清除代理\n")
    sys.stdout.write(f"{'-' * 50}\n")
    sys.stdout.write("\n")
    sys.stdout.write(
        f"预设代理池（按序号 1~{len(PROXY_POOL)} 切换，或直接输入端口/完整地址）:\n"
    )
    # 为预设代理池保留行
    for _ in PROXY_POOL:
        sys.stdout.write("\n")
    sys.stdout.write(f"{'-' * 50}\n")
    sys.stdout.flush()


def render_dynamic_screen(current_proxy: str, remaining: int, logs: list[str]):
    if current_proxy:
        write_at(CURRENT_PROXY_ROW, f"当前代理: {current_proxy}")
        write_at(
            STATUS_ROW,
            f"下次检测: {remaining}s  |  例外: 守护中({len(TARGET_BYPASS_ITEMS)}项)  |  日志: {len(logs)} 条",
        )
    else:
        write_at(CURRENT_PROXY_ROW, "当前代理: 已清除 (守候保持关闭)")
        write_at(
            STATUS_ROW,
            f"下次校验: {remaining}s  |  例外: 清理守候  |  日志: {len(logs)} 条",
        )

    for index, proxy_server in enumerate(PROXY_POOL, start=1):
        current_mark = "  <- 当前" if (current_proxy and proxy_server == current_proxy) else ""
        write_at(PROXY_POOL_START_ROW + index - 1, f"  {index}. {proxy_server}{current_mark}")

    for offset in range(MAX_LOG_LINES):
        line = logs[offset] if offset < len(logs) else ""
        write_at(LOG_START_ROW + offset, line)

    # 清除日志区下方可能残留的多余行
    for extra in range(LOG_START_ROW + MAX_LOG_LINES, LOG_START_ROW + MAX_LOG_LINES + 10):
        write_at(extra, "")

    write_at(LOG_START_ROW + MAX_LOG_LINES, "")
    sys.stdout.flush()


def render_screen(current_proxy: str, remaining: int, logs: list[str]):
    render_dynamic_screen(current_proxy, remaining, logs)


def main():
    enable_virtual_terminal()
    # 启动后台 stdin 监听线程（仅在非控制台 tty 管道环境下监听，避免与 msvcrt 冲突）
    if not sys.stdin.isatty():
        t = threading.Thread(target=_stdin_listener, daemon=True)
        t.start()

    logs: list[str] = []
    # 空字符串表示目标状态为"代理关闭"，同样由 5s 校验持续保持
    if INITIAL_MONITORING and PROXY_POOL:
        current_proxy = PROXY_POOL[DEFAULT_PROXY_INDEX]
    else:
        current_proxy = ""

    render_static_screen()
    if _INIT_BYPASS_ISSUE:
        append_log(
            logs,
            f"[{time.strftime('%H:%M:%S')}] 已清洗配置中的非规范例外规则（{_INIT_BYPASS_ISSUE}）",
        )
    if not current_proxy:
        append_log(logs, clear_proxy())
    else:
        startup_msg = check_and_fix(current_proxy)
        if startup_msg:
            append_log(logs, startup_msg)
        else:
            append_log(
                logs,
                f"[{time.strftime('%H:%M:%S')}] 启动校验正常 -> {current_proxy}（例外列表 {len(TARGET_BYPASS_ITEMS)} 项合规）",
            )
    render_screen(current_proxy, CHECK_INTERVAL, logs)

    while True:
        try:
            remaining = CHECK_INTERVAL
            while remaining > 0:
                render_screen(current_proxy, remaining, logs)
                next_tick = time.monotonic() + 1
                while time.monotonic() < next_tick:
                    new_proxy, triggered = read_proxy_choice(logs)
                    if triggered:
                        if new_proxy == PROXY_OFF:
                            current_proxy = ""
                            append_log(logs, clear_proxy())
                            persist_monitoring(False)
                        elif new_proxy:
                            current_proxy = new_proxy
                            append_log(logs, apply_proxy(current_proxy))
                            persist_monitoring(True)
                        render_screen(current_proxy, remaining, logs)
                    time.sleep(0.05)
                remaining -= 1

            msg = check_and_fix(current_proxy)
            if msg:
                append_log(logs, msg)
                render_screen(current_proxy, remaining, logs)
            else:
                render_screen(current_proxy, remaining, logs)
        except KeyboardInterrupt:
            sys.stdout.write("\n已停止\n")
            break


if __name__ == "__main__":
    main()
