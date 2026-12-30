# -*- coding: utf-8 -*-
"""
NEXUS · 服务集成操控台
设计语言：与 testApp_gui 一致的浅色工业精密风
- 暖灰工作区、仪器面板、单一工业橙强调色；浅色 / 深色可切换
- 三组服务全部平铺，无选项卡、折叠面板或隐藏式二级菜单
- 相同层级的 8px 间距、统一按钮高度与清晰键盘焦点
- 运行、危险、中性操作使用不同视觉等级，日志集中反馈
- Canvas 矢量图标，离线零依赖
"""

import sys
import os
import json
import time
import math
import queue
import threading
import subprocess
import codecs
import ctypes
import tempfile
import atexit
import tkinter as tk
from tkinter import font as tkfont
from tkinter import messagebox
from typing import Optional, Callable
from terminal_buffer import VirtualTerminalBuffer
import proxy_config

# 脚本所在工作目录
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))

# 窗口 / 任务栏图标资源与独立的 AppUserModelID
ICON_PNG = os.path.join(SCRIPT_DIR, "computer_desk.png")
APP_USER_MODEL_ID = "Nexus.Field.Deck.1"

# 当前用户 Internet 设置注册表路径（清除代理时直接写入）
REG_INTERNET = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"

# 指令芯片尺寸：place 绝对定位，换行时按此计算行高与偏移
CHIP_H = 24
CHIP_GAP = 4
CHIP_SPACING = 5

# 浅色工业精密风双主题调色板：与 testApp_gui 共用视觉令牌
THEMES = {
    "light": {
        "bg_deepest":   "#F2F3EF",     # 暖灰工作区
        "bg_panel":     "#FBFCF9",     # 仪器面板
        "bg_raise":     "#F4F6F1",     # 控件抬升面
        "bg_inset":     "#20261F",     # 高对比运行日志
        "line_soft":    "#D8DDD4",     # 发丝分隔线
        "line_strong":  "#B8C1B4",     # 强调描边
        "text_hi":      "#20261F",     # 墨绿黑主文字
        "text_mid":     "#4E5A4C",     # 次级文字
        "text_lo":      "#606C5E",     # 说明文字
        "term_text":    "#E6EADF",     # 终端文字
        "signal":       "#B84A24",     # 工业橙强调
        "signal_hover": "#963B1C",
        "signal_pressed": "#7C3016",
        "signal_on_dark": "#853316",   # 浅底上的橙色文字
        "go":           "#276A4D",     # 运行状态绿
        "go_bg":        "#276A4D",     # 启动键底
        "go_hover":     "#1E563D",
        "danger":       "#A63B36",     # 危险状态
        "danger_bg":    "#A63B36",     # 停止键底
        "danger_hover": "#87302C",
        "info":         "#3B657A",     # 系统信息
        "warn":         "#8A5A1B",     # 注意状态
        "violet":       "#655478",     # 云服务标签
        "chip_bg":      "#F4F6F1",
        "chip_border":  "#D8DDD4",
        "chip_text":    "#4E5A4C",
    },
    "dark": {
        "bg_deepest":   "#111410",
        "bg_panel":     "#191D18",
        "bg_raise":     "#22281F",
        "bg_inset":     "#0D100C",
        "line_soft":    "#323A2F",
        "line_strong":  "#4A5645",
        "text_hi":      "#ECEFE7",
        "text_mid":     "#B2BAAC",
        "text_lo":      "#899381",
        "term_text":    "#DCE3D6",
        "signal":       "#D16A3C",
        "signal_hover": "#E07B4D",
        "signal_pressed": "#B0522A",
        "signal_on_dark": "#F0A17D",
        "go":           "#59B98B",
        "go_bg":        "#2F7D57",
        "go_hover":     "#2A7252",
        "danger":       "#E38A82",
        "danger_bg":    "#B94B45",
        "danger_hover": "#87302C",
        "info":         "#76B7D1",
        "warn":         "#D9A441",
        "violet":       "#C4B5FD",
        "chip_bg":      "#22281F",
        "chip_border":  "#323A2F",
        "chip_text":    "#B2BAAC",
    }
}

# 当前活动主题全局指针（默认浅色工业风）
THEME = THEMES["light"]


def hex_to_colorref(hex_str: str) -> int:
    """将十六进制颜色字符串转换为 Windows COLORREF (0x00BBGGRR)"""
    hex_str = hex_str.lstrip("#")
    r = int(hex_str[0:2], 16)
    g = int(hex_str[2:4], 16)
    b = int(hex_str[4:6], 16)
    return (b << 16) | (g << 8) | r


def apply_titlebar_theme(window: tk.Tk, is_dark: bool):
    """为 Windows 10/11 窗口设置匹配的暗黑或明亮标题栏"""
    if os.name != "nt":
        return
    try:
        window.update()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        if not hwnd:
            hwnd = window.winfo_id()

        val = ctypes.c_int(1 if is_dark else 0)
        for attr in (20, 19):
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(val), ctypes.sizeof(val)
            )

        theme_data = THEMES["dark" if is_dark else "light"]
        caption_color = ctypes.c_int(hex_to_colorref(theme_data["bg_panel"]))
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, 35, ctypes.byref(caption_color), ctypes.sizeof(caption_color)
        )

        text_color = ctypes.c_int(hex_to_colorref(theme_data["text_hi"]))
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, 36, ctypes.byref(text_color), ctypes.sizeof(text_color)
        )

        border_color = ctypes.c_int(hex_to_colorref(theme_data["line_soft"]))
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            hwnd, 34, ctypes.byref(border_color), ctypes.sizeof(border_color)
        )
    except Exception:
        pass


def set_app_user_model_id():
    """声明进程级 AppUserModelID，避免任务栏沿用 pythonw.exe 的默认图标分组"""
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def apply_window_icon(window: tk.Tk):
    """为窗口与任务栏设置 computer_desk.png 图标（多尺寸以适配任务栏/标题栏）"""
    if not os.path.exists(ICON_PNG):
        return
    try:
        images = []
        try:
            from PIL import Image, ImageTk
            with Image.open(ICON_PNG) as src:
                src = src.convert("RGBA")
                for size in (16, 24, 32, 48, 64, 128, 256):
                    images.append(ImageTk.PhotoImage(src.resize((size, size), Image.LANCZOS)))
        except Exception:
            images = [tk.PhotoImage(file=ICON_PNG)]

        window.iconphoto(True, *images)
        window._icon_refs = images

        if os.name == "nt":
            from PIL import Image
            fd, ico_path = tempfile.mkstemp(suffix=".ico", prefix="field_deck_")
            os.close(fd)
            with Image.open(ICON_PNG) as src:
                src = src.convert("RGBA")
                src.save(ico_path, format="ICO",
                         sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])

            window.update()
            load = ctypes.windll.user32.LoadImageW
            load.restype = ctypes.c_void_p
            load.argtypes = [
                ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                ctypes.c_int, ctypes.c_int, ctypes.c_uint,
            ]
            big = load(0, ico_path, 1, 0, 0, 0x00000010)
            small = load(0, ico_path, 1, 16, 16, 0x00000010) or big
            hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
            if hwnd:
                hwnd = ctypes.windll.user32.GetAncestor(hwnd, 2) or hwnd
                if big:
                    ctypes.windll.user32.SendMessageW(hwnd, 0x0080, 1, big)
                if small:
                    ctypes.windll.user32.SendMessageW(hwnd, 0x0080, 0, small)
                window._icon_handle = (big, small)

            def _cleanup_ico(path=ico_path):
                try:
                    os.remove(path)
                except OSError:
                    pass
            atexit.register(_cleanup_ico)
    except Exception:
        pass


def rounded_rect_points(w: float, h: float, r: float,
                        tl: bool = True, tr: bool = True,
                        br: bool = True, bl: bool = True) -> list[float]:
    """生成可选圆角的矩形多边形点列（圆弧离散采样，y 向下角度顺时针）"""
    pts: list[float] = []
    defs = [
        (tl, r, r, 180, 270, 0, 0),
        (tr, w - r, r, 270, 360, w, 0),
        (br, w - r, h - r, 0, 90, w, h),
        (bl, r, h - r, 90, 180, 0, h),
    ]
    for on, cx, cy, a0, a1, px, py in defs:
        if on and r > 0:
            steps = 6
            for i in range(steps + 1):
                a = math.radians(a0 + (a1 - a0) * i / steps)
                pts.extend([cx + r * math.cos(a), cy + r * math.sin(a)])
        else:
            pts.extend([px, py])
    return pts


def draw_icon(cv: tk.Canvas, name: str, cx: float, cy: float, size: float, color: str):
    """FIELD DECK 仪器风图标：启停类实心填充、工具类锐利线性（24 网格）"""
    s = size / 24.0
    w = max(1.0, round(size / 11.0))

    def X(v):
        return cx + (v - 12) * s

    def Y(v):
        return cy + (v - 12) * s

    def line(*pts):
        cv.create_line(*pts, fill=color, width=w, capstyle=tk.ROUND, joinstyle=tk.ROUND)

    def poly(*pts):
        cv.create_polygon(*pts, outline=color, fill="", width=w, joinstyle=tk.ROUND)

    def solid(*pts):
        cv.create_polygon(*pts, outline=color, fill=color, width=1, joinstyle=tk.ROUND)

    if name == "play":
        solid(X(8), Y(5.2), X(19), Y(12), X(8), Y(18.8))
    elif name == "play-all":
        solid(X(5.4), Y(5.6), X(12.8), Y(12), X(5.4), Y(18.4))
        solid(X(12.6), Y(5.6), X(20), Y(12), X(12.6), Y(18.4))
    elif name == "stop":
        pts = rounded_rect_points(10 * s, 10 * s, 2 * s)
        pts = [X(7) + p if i % 2 == 0 else Y(7) + p for i, p in enumerate(pts)]
        cv.create_polygon(pts, outline=color, fill=color, width=1, joinstyle=tk.ROUND)
    elif name == "stop-all":
        cv.create_oval(X(3.2), Y(3.2), X(20.8), Y(20.8), outline=color, width=w)
        pts = rounded_rect_points(7 * s, 7 * s, 1.5 * s)
        pts = [X(8.5) + p if i % 2 == 0 else Y(8.5) + p for i, p in enumerate(pts)]
        cv.create_polygon(pts, outline=color, fill=color, width=1, joinstyle=tk.ROUND)
    elif name == "restart":
        cv.create_arc(X(3.6), Y(3.6), X(20.4), Y(20.4), style="arc",
                      outline=color, width=w, start=50, extent=290)
        solid(X(20.9), Y(2.6), X(20.9), Y(10), X(14.2), Y(9.2))
    elif name == "restart-all":
        cv.create_arc(X(3.6), Y(3.6), X(20.4), Y(20.4), style="arc",
                      outline=color, width=w, start=140, extent=235)
        solid(X(3.1), Y(2.6), X(3.1), Y(10), X(9.8), Y(9.2))
        cv.create_arc(X(3.6), Y(3.6), X(20.4), Y(20.4), style="arc",
                      outline=color, width=w, start=320, extent=235)
        solid(X(20.9), Y(14), X(20.9), Y(21.4), X(14.2), Y(14.8))
    elif name == "copy":
        cv.create_rectangle(X(8.5), Y(8.5), X(20.5), Y(20.5), outline=color, width=w)
        line(X(15.5), Y(8.5), X(15.5), Y(5), X(14), Y(3.5), X(5), Y(3.5), X(3.5), Y(5),
             X(3.5), Y(15.5), X(8.5), Y(15.5))
    elif name == "clear":
        poly(X(4), Y(16.5), X(9.8), Y(10.7), X(14.5), Y(6), X(18.5), Y(6),
             X(21), Y(8.5), X(21), Y(12.5), X(13.2), Y(20.3), X(7), Y(20.3))
        line(X(11.5), Y(13.5), X(17.8), Y(7.2))
        line(X(4), Y(20.3), X(20.5), Y(20.3))
    elif name == "send":
        line(X(21), Y(3), X(11.2), Y(12.8))
        poly(X(21), Y(3), X(14.6), Y(21), X(11.2), Y(12.8), X(3), Y(9.4))
    elif name == "brand":
        line(X(3), Y(21), X(21), Y(21))
        line(X(6.2), Y(17.2), X(6.2), Y(12.6))
        line(X(12), Y(17.2), X(12), Y(8.2))
        line(X(17.8), Y(17.2), X(17.8), Y(3.8))
    elif name == "sun":
        cv.create_oval(X(8), Y(8), X(16), Y(16), outline=color, fill=color, width=1)
        line(X(12), Y(2), X(12), Y(5))
        line(X(12), Y(19), X(12), Y(22))
        line(X(2), Y(12), X(5), Y(12))
        line(X(19), Y(12), X(22), Y(12))
        line(X(4.9), Y(4.9), X(7.1), Y(7.1))
        line(X(16.9), Y(16.9), X(19.1), Y(19.1))
        line(X(4.9), Y(19.1), X(7.1), Y(16.9))
        line(X(16.9), Y(7.1), X(19.1), Y(4.9))
    elif name == "moon":
        cv.create_arc(X(3), Y(3), X(21), Y(21), start=70, extent=220, style="arc", outline=color, width=w)
        cv.create_arc(X(7.5), Y(4), X(20.5), Y(20), start=70, extent=220, style="arc", outline=color, width=w)
    elif name == "sliders":
        # 配置台图标：双轨推子
        line(X(2.6), Y(7), X(21.4), Y(7))
        line(X(2.6), Y(17), X(21.4), Y(17))
        cv.create_rectangle(X(6.6), Y(4.2), X(10.4), Y(9.8), outline=color, fill=color, width=1)
        cv.create_rectangle(X(13.6), Y(14.2), X(17.4), Y(19.8), outline=color, fill=color, width=1)


def draw_brand_mark(cv: tk.Canvas, size: int, bg_color: str, text_color: str):
    """与 testApp_gui 品牌块一致：圆角工业橙方块 + 单字母字标。"""
    cv.delete("all")
    pts = rounded_rect_points(size - 2, size - 2, 8)
    pts = [p + 1 for p in pts]
    cv.create_polygon(pts, fill=bg_color, outline="", joinstyle=tk.ROUND)
    cv.create_text(size / 2, size / 2, text="N",
                   fill=text_color, font=("Segoe UI", max(15, int(size * 0.52)), "bold"))


class ToolTip:
    """轻量 Tooltip（延迟弹出、随指针离开销毁，仪器面板样式）"""
    def __init__(self, widget: tk.Widget, text: str):
        self.widget = widget
        self.text = text
        self._win: Optional[tk.Toplevel] = None
        self._after_id: Optional[str] = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<Button-1>", self._hide, add="+")

    def _schedule(self, _event=None):
        self._cancel()
        self._after_id = self.widget.after(350, self._show)

    def _cancel(self):
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None

    def _show(self):
        if self._win is not None:
            return
        x = self.widget.winfo_rootx() + 8
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        win = tk.Toplevel(self.widget)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        lbl = tk.Label(
            win, text=self.text, font=("Segoe UI", 9),
            fg=THEME["text_hi"], bg=THEME["bg_raise"],
            padx=8, pady=4,
            highlightbackground=THEME["line_strong"], highlightthickness=1
        )
        lbl.pack()
        win.geometry(f"+{x}+{y}")
        self._win = win

    def _hide(self, _event=None):
        self._cancel()
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None


class DeckButton(tk.Canvas):
    """仪器按键：可选单侧圆角（支持分段键组）、悬停/点击反馈、实心或线性左图标"""
    def __init__(
        self,
        parent,
        text: str,
        command: Optional[Callable[[], None]] = None,
        bg_color: Optional[str] = None,
        hover_color: Optional[str] = None,
        text_color: Optional[str] = None,
        font_style=("Segoe UI", 10, "bold"),
        width: int = 78,
        height: int = 34,
        radius: int = 6,
        corner: str = "both",          # both / left / right / none
        border_color: Optional[str] = None,
        state: str = "normal",
        icon: Optional[str] = None,
        icon_size: int = 14,
        icon_gap: int = 5,
        pad_x: int = 10
    ):
        super().__init__(
            parent,
            width=width,
            height=height,
            bg=parent["bg"],
            highlightthickness=0,
            takefocus=1 if state == "normal" else 0,
            cursor="hand2" if state == "normal" else "arrow"
        )
        self.text = text
        self.command = command
        self.base_bg = bg_color or THEME["bg_raise"]
        self.hover_bg = hover_color or THEME["line_strong"]
        self.text_color = text_color or THEME["text_hi"]
        self.border_color = border_color or ""
        self.font_style = font_style
        self.w = width
        self.h = height
        self.radius = radius
        self.corner = corner
        self.state = state
        self.icon = icon
        self.icon_size = icon_size
        self.icon_gap = icon_gap
        self.pad_x = pad_x
        self._focused = False

        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_click)
        self.bind("<FocusIn>", self._on_focus_in)
        self.bind("<FocusOut>", self._on_focus_out)
        self.bind("<Return>", self._on_keyboard_activate)
        self.bind("<space>", self._on_keyboard_activate)

        self._render(self.base_bg)

    def _render(self, current_bg: str):
        self.delete("all")
        w, h, r = self.w, self.h, self.radius
        tl = tr = br = bl = True
        if self.corner == "left":
            tr = br = False
        elif self.corner == "right":
            tl = bl = False
        elif self.corner == "none":
            tl = tr = br = bl = False

        if self.state == "disabled":
            fill_c = THEME["bg_panel"]
            text_c = THEME["text_lo"]
            outline_c = THEME["line_soft"]
            self.configure(cursor="arrow")
        else:
            fill_c = current_bg
            text_c = self.text_color
            outline_c = self.border_color
            self.configure(cursor="hand2")

        outline_width = 1 if outline_c else 0
        if self._focused and self.state == "normal":
            outline_c = THEME["signal"]
            outline_width = 2

        pts = rounded_rect_points(w - 2, h - 2, r, tl, tr, br, bl)
        pts = [p + 1 for p in pts]
        self.create_polygon(pts, fill=fill_c, outline=outline_c,
                            width=outline_width, joinstyle=tk.ROUND)

        if self.icon and not self.text:
            draw_icon(self, self.icon, w / 2, h / 2, self.icon_size, text_c)
        elif self.icon:
            icon_cx = self.pad_x + self.icon_size / 2
            draw_icon(self, self.icon, icon_cx, h / 2, self.icon_size, text_c)
            text_x = self.pad_x + self.icon_size + self.icon_gap
            self.create_text(text_x, h // 2, text=self.text, fill=text_c,
                             font=self.font_style, anchor="w")
        else:
            self.create_text(w // 2, h // 2, text=self.text, fill=text_c, font=self.font_style)

    def update_style(self, bg_color: str, hover_color: str, text_color: str, border_color: str = "", icon: Optional[str] = None):
        self.base_bg = bg_color
        self.hover_bg = hover_color
        self.text_color = text_color
        self.border_color = border_color
        if icon is not None:
            self.icon = icon
        self.configure(bg=self.master["bg"])
        self._render(self.base_bg)

    def set_state(self, new_state: str):
        self.state = new_state
        self.configure(takefocus=1 if new_state == "normal" else 0)
        if new_state != "normal" and self._focused:
            self._focused = False
        self._render(self.base_bg)

    def _on_enter(self, event):
        if self.state == "normal":
            self._render(self.hover_bg)

    def _on_leave(self, event):
        if self.state == "normal":
            self._render(self.base_bg)

    def _on_click(self, event):
        if self.state == "normal":
            self.focus_set()
            if self.command:
                self.command()

    def _on_keyboard_activate(self, _event=None):
        self._on_click(None)
        return "break"

    def _on_focus_in(self, _event=None):
        if self.state == "normal":
            self._focused = True
            self._render(self.base_bg)

    def _on_focus_out(self, _event=None):
        if self._focused:
            self._focused = False
            self._render(self.base_bg)


class LedBadge(tk.Canvas):
    """LED 状态指示（发光圆点 + 等宽大写丝印文字）"""
    def __init__(self, parent, text: str = "待命", color: str = "#606C5E",
                 font_style=("Segoe UI", 8, "bold"), width: int = 108):
        super().__init__(parent, width=width, height=24, bg=parent["bg"], highlightthickness=0)
        self.text = text
        self.color = color
        self.font_style = font_style
        self._render()

    def update_status(self, text: str, color: str):
        self.text = text
        self.color = color
        self.configure(bg=self.master["bg"])
        self._render()

    def _render(self):
        self.delete("all")
        self.create_oval(1, 6, 15, 20, fill=self.color, outline="")
        self.create_oval(4, 9, 12, 17, fill="#FFFFFF", outline="")
        self.create_oval(5, 10, 11, 16, fill=self.color, outline="")
        self.create_text(21, 12, text=self.text, anchor="w",
                         fill=THEME["text_mid"], font=self.font_style)


class MiniLed(tk.Canvas):
    """导航条服务微型 LED（标签 + 灯点）"""
    def __init__(self, parent, label: str):
        super().__init__(parent, width=52, height=16, bg=parent["bg"], highlightthickness=0)
        self.label = label
        self.on = False
        self._render()

    def set_on(self, on: bool):
        if self.on != on:
            self.on = on
            self._render()

    def apply_theme(self):
        """主题切换时强制重绘，避免 Canvas 残留旧主题底色。"""
        self.configure(bg=self.master["bg"])
        self._render()

    def _render(self):
        self.delete("all")
        c = THEME["go"] if self.on else THEME["line_strong"]
        self.configure(bg=self.master["bg"])
        self.create_oval(1, 4, 9, 12, fill=c, outline="")
        self.create_text(14, 8, text=self.label, anchor="w",
                         fill=THEME["text_mid"] if self.on else THEME["text_lo"],
                         font=("Segoe UI", 8, "bold"))


def clear_system_proxy_registry() -> Optional[str]:
    """关闭并清空当前用户的系统代理（守候未运行时使用）。

    返回 None 表示成功，否则返回错误描述。守候脚本运行中不走这里，
    由脚本自身清除以便其 5s 校验持续保持关闭状态。
    """
    try:
        import winreg
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, REG_INTERNET, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, "ProxyEnable", 0, winreg.REG_DWORD, 0)
            winreg.SetValueEx(key, "ProxyServer", 0, winreg.REG_SZ, "")
            winreg.SetValueEx(key, "ProxyOverride", 0, winreg.REG_SZ, "")
        ctypes.windll.wininet.InternetSetOptionW(0, 39, 0, 0)
        ctypes.windll.wininet.InternetSetOptionW(0, 37, 0, 0)
        return None
    except OSError as exc:
        return str(exc)


def apply_system_proxy_registry(proxy: str) -> tuple[Optional[str], dict]:
    """直接设置当前用户的系统代理与 Windows 合规例外列表（守候未运行时使用）。

    返回 (error, info)。error 为 None 表示成功；不会启动守候进程。
    """
    norm = proxy_config.normalize_proxy(proxy)
    if not norm:
        return f"无效代理地址：{proxy}", {}

    bypass_str = proxy_config.load_bypass_list()
    bypass_items = [item for item in bypass_str.split(";") if item]
    old_bypass = ""
    try:
        import winreg
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, REG_INTERNET, 0, winreg.KEY_READ
            ) as rkey:
                old_bypass = winreg.QueryValueEx(rkey, "ProxyOverride")[0] or ""
        except OSError:
            old_bypass = ""

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, REG_INTERNET, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, "ProxyEnable", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(key, "ProxyServer", 0, winreg.REG_SZ, norm)
            winreg.SetValueEx(key, "ProxyOverride", 0, winreg.REG_SZ, bypass_str)
        ctypes.windll.wininet.InternetSetOptionW(0, 39, 0, 0)
        ctypes.windll.wininet.InternetSetOptionW(0, 37, 0, 0)
    except OSError as exc:
        return str(exc), {}

    old_info = proxy_config.sanitize_bypass_list_detailed(old_bypass) if old_bypass else {}
    return None, {
        "proxy": norm,
        "bypass_count": len(bypass_items),
        "had_cidr": bool(old_info.get("cidr_fixed")),
        "had_comma": bool(old_info.get("comma_fixed")),
    }


def sync_system_proxy_bypass_if_enabled() -> tuple[Optional[str], Optional[dict]]:
    """当系统代理当前处于开启状态时，把最新合规排除列表同步写入注册表。

    返回 (error, info)。若系统代理未启用（ProxyEnable != 1），返回 (None, None)。
    """
    bypass_str = proxy_config.load_bypass_list()
    bypass_items = [item for item in bypass_str.split(";") if item]
    try:
        import winreg
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, REG_INTERNET, 0, winreg.KEY_READ
        ) as rkey:
            try:
                enabled = winreg.QueryValueEx(rkey, "ProxyEnable")[0]
            except OSError:
                enabled = 0
            try:
                server = winreg.QueryValueEx(rkey, "ProxyServer")[0] or ""
            except OSError:
                server = ""
            try:
                old_bypass = winreg.QueryValueEx(rkey, "ProxyOverride")[0] or ""
            except OSError:
                old_bypass = ""

        if enabled != 1:
            return None, None
        if old_bypass == bypass_str:
            return None, {"updated": False, "count": len(bypass_items), "server": server}

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, REG_INTERNET, 0, winreg.KEY_SET_VALUE
        ) as wkey:
            winreg.SetValueEx(wkey, "ProxyOverride", 0, winreg.REG_SZ, bypass_str)
        ctypes.windll.wininet.InternetSetOptionW(0, 39, 0, 0)
        ctypes.windll.wininet.InternetSetOptionW(0, 37, 0, 0)
        return None, {"updated": True, "count": len(bypass_items), "server": server}
    except OSError as exc:
        return str(exc), None


class ServicePanel(tk.Frame):
    """服务操控面板（丝印编号 + 模块标签 + 启停键组 + 指令芯片 + 终端缓冲区）"""
    def __init__(
        self,
        parent,
        index: str,
        title: str,
        subtitle: str,
        tag: str,
        tag_color: str,
        script_name: str,
        cmd_list: list[str],
        allow_input: bool = False,
        quick_actions: Optional[list[tuple[str, str | Callable[[], None]]]] = None,
        fixed_actions: Optional[list[tuple[str, str | Callable[[], None]]]] = None,
        quick_tooltip: str = "点击下发指令到服务终端",
        config_command: Optional[Callable[[], None]] = None,
        max_buffer_rows: int = 35,
        watchdog_seconds: int = 0,
        on_status_change: Optional[Callable[[], None]] = None
    ):
        super().__init__(
            parent,
            bg=THEME["bg_panel"],
            highlightbackground=THEME["line_soft"],
            highlightthickness=1,
            padx=14,
            pady=14
        )
        self.index = index
        self.title = title
        self.subtitle = subtitle
        self.tag = tag
        self.tag_color = tag_color
        self.script_name = script_name
        self.cmd_list = cmd_list
        self.allow_input = allow_input
        self.quick_actions = quick_actions or []
        self.fixed_actions = fixed_actions or []
        self.quick_tooltip = quick_tooltip
        self.config_command = config_command
        self.on_status_change = on_status_change

        self.term_buffer = VirtualTerminalBuffer(max_rows=max_buffer_rows, cols=120)
        self.process: Optional[subprocess.Popen] = None
        self.output_queue: queue.Queue = queue.Queue()
        self.is_running = False
        self._closing = False
        self._last_rendered_text = ""
        self.chips: list[DeckButton] = []

        # 静默看门狗：进程存活但长时间无任何输出即判定无响应，自动重建
        self.watchdog_seconds = watchdog_seconds
        self._last_output_ts = time.monotonic()
        self._restart_stamps: list[float] = []
        self._watchdog_retry = 0

        self._build_header()
        self._build_toolbar()
        self._build_terminal()
        if self.allow_input:
            self._build_input_box()

        self.term_buffer.feed(f"就绪 · {self.script_name} 尚未启动\n")
        self._render_screen()
        self._check_output_loop()

    def _build_header(self):
        self.head = tk.Frame(self, bg=THEME["bg_panel"])
        self.head.pack(fill=tk.X, side=tk.TOP, pady=(0, 10))

        self.left_box = tk.Frame(self.head, bg=THEME["bg_panel"])
        self.left_box.pack(side=tk.LEFT, fill=tk.Y)

        self.row1 = tk.Frame(self.left_box, bg=THEME["bg_panel"])
        self.row1.pack(anchor=tk.W)

        self.idx_lbl = tk.Label(
            self.row1, text=self.index, font=("Consolas", 10, "bold"),
            fg=THEME["bg_panel"], bg=THEME["signal"], padx=6, pady=2
        )
        self.idx_lbl.pack(side=tk.LEFT, padx=(0, 9), pady=1)

        self.tag_lbl = tk.Label(
            self.row1, text=f" {self.tag} ", font=("Segoe UI", 8, "bold"),
            fg=self.tag_color, bg=THEME["bg_raise"], padx=5, pady=2
        )
        self.tag_lbl.pack(side=tk.LEFT, padx=(0, 8))

        self.lbl_title = tk.Label(
            self.row1, text=self.title, font=("Segoe UI", 13, "bold"),
            fg=THEME["text_hi"], bg=THEME["bg_panel"]
        )
        self.lbl_title.pack(side=tk.LEFT)

        self.lbl_sub = tk.Label(
            self.left_box, text=self.subtitle, font=("Segoe UI", 9),
            fg=THEME["text_lo"], bg=THEME["bg_panel"]
        )
        self.lbl_sub.pack(anchor=tk.W, pady=(4, 0))

        self.badge = LedBadge(self.head, text="待命", color=THEME["text_lo"])
        self.badge.pack(side=tk.RIGHT, padx=(0, 2))

        self.rule = tk.Frame(self, bg=THEME["line_soft"], height=1)
        self.rule.pack(fill=tk.X, side=tk.TOP, pady=(0, 10))
        self.tick = tk.Frame(self.rule, bg=THEME["signal"], width=28, height=1)
        self.tick.pack(side=tk.LEFT)
        self.line = tk.Frame(self.rule, bg=THEME["line_soft"], height=1)
        self.line.pack(side=tk.LEFT, fill=tk.X, expand=True)

    def _build_toolbar(self):
        self.toolbar = tk.Frame(self, bg=THEME["bg_panel"])
        self.toolbar.pack(fill=tk.X, side=tk.TOP, pady=(0, 8))

        self.btn_start = DeckButton(
            self.toolbar, "启动", command=self.start_process,
            bg_color=THEME["go_bg"], hover_color=THEME["go_hover"], text_color="#FFFFFF",
            width=78, height=34, radius=6, icon="play", icon_size=14
        )
        self.btn_start.pack(side=tk.LEFT, padx=(0, 6))
        ToolTip(self.btn_start, f"启动 {self.title}")

        self.btn_stop = DeckButton(
            self.toolbar, "停止", command=self.stop_process,
            bg_color=THEME["danger_bg"], hover_color=THEME["danger_hover"], text_color="#FFFFFF",
            width=78, height=34, radius=6, state="disabled", icon="stop", icon_size=14
        )
        self.btn_stop.pack(side=tk.LEFT, padx=(0, 6))
        ToolTip(self.btn_stop, f"停止 {self.title}")

        self.btn_restart = DeckButton(
            self.toolbar, "重启", command=self.restart_process,
            bg_color=THEME["bg_raise"], hover_color=THEME["line_strong"],
            text_color=THEME["signal_on_dark"], border_color=THEME["line_strong"],
            width=78, height=34, radius=6, state="disabled", icon="restart", icon_size=14
        )
        self.btn_restart.pack(side=tk.LEFT, padx=(0, 6))
        ToolTip(self.btn_restart, f"重启 {self.title}")

        self.btn_clear = DeckButton(
            self.toolbar, "", command=self.clear_log,
            bg_color=THEME["bg_raise"], hover_color=THEME["line_strong"],
            text_color=THEME["text_mid"],
            width=28, height=28, radius=6, icon="clear", icon_size=13
        )
        self.btn_clear.pack(side=tk.RIGHT, padx=(5, 0), pady=2)
        ToolTip(self.btn_clear, "清空终端缓冲区")

        self.btn_copy = DeckButton(
            self.toolbar, "", command=self.copy_log,
            bg_color=THEME["bg_raise"], hover_color=THEME["line_strong"],
            text_color=THEME["text_mid"],
            width=28, height=28, radius=6, icon="copy", icon_size=13
        )
        self.btn_copy.pack(side=tk.RIGHT, pady=2)
        ToolTip(self.btn_copy, "复制终端输出")

        if self.config_command:
            self.btn_config = DeckButton(
                self.toolbar, "", command=self.config_command,
                bg_color=THEME["bg_raise"], hover_color=THEME["line_strong"],
                text_color=THEME["text_mid"], border_color=THEME["line_soft"],
                width=28, height=28, radius=6, icon="sliders", icon_size=13
            )
            self.btn_config.pack(side=tk.RIGHT, padx=(5, 0), pady=2)
            ToolTip(self.btn_config, "代理配置 · 快捷指令、代理池与排除列表")

        if self.quick_actions or self.fixed_actions:
            self._build_chip_bar()

    def _build_chip_bar(self, before: Optional[tk.Widget] = None):
        """构建指令芯片条；before 用于运行时重建时插回终端区之前。

        芯片按可用宽度自动分行，宽度不足时换行而不是溢出面板边界。
        """
        self.chip_bar = tk.Frame(self, bg=THEME["bg_panel"])
        pack_opts = {"fill": tk.X, "side": tk.TOP, "pady": (0, 8)}
        if before is not None:
            pack_opts["before"] = before
        self.chip_bar.pack(**pack_opts)

        self.cmd_tag = tk.Label(
            self.chip_bar, text="CMD", font=("Segoe UI", 8, "bold"),
            fg=THEME["text_lo"], bg=THEME["bg_panel"]
        )
        self._chip_layout_sig = None
        self._chip_reflow_job = None
        # 芯片用 place 绝对定位，容器高度需自行控制
        self.chip_bar.pack_propagate(False)
        self.chip_bar.configure(height=CHIP_H)
        self.chip_bar.bind("<Configure>", self._on_chip_bar_configure, add="+")
        self._spawn_chips()

    def _on_chip_bar_configure(self, _event=None):
        """宽度变化后延迟重排，避免拖动窗口时频繁重建行。"""
        if getattr(self, "_chip_reflow_job", None):
            try:
                self.after_cancel(self._chip_reflow_job)
            except Exception:
                pass
        try:
            self._chip_reflow_job = self.after(60, self._reflow_chips)
        except tk.TclError:
            self._chip_reflow_job = None

    def _reflow_chips(self, force: bool = False):
        """把芯片按当前可用宽度分行摆放，保证全部可见。

        使用 place 绝对定位而非嵌套 Frame：Tk 的 pack(in_=...) 只改变几何管理容器，
        不改变父窗口，后创建的行 Frame 会以 Z 序盖住芯片。
        """
        self._chip_reflow_job = None
        if getattr(self, "_closing", False) or not self.chips:
            return
        if not (hasattr(self, "chip_bar") and self.chip_bar.winfo_exists()):
            return

        avail = self.chip_bar.winfo_width()
        if avail <= 20:
            # 首帧尚未完成布局：先按单行放置，待 Configure 事件再分行
            avail = 100000

        cmd_w = self.cmd_tag.winfo_reqwidth() + 7
        groups: list[list[tk.Widget]] = []
        cur: list[tk.Widget] = []
        used = cmd_w
        for chip in self.chips:
            gap = getattr(chip, "gap_left", CHIP_SPACING) if cur else 0
            need = gap + chip.w + CHIP_SPACING
            if cur and used + need > avail:
                groups.append(cur)
                cur, used = [], 0
                need = chip.w + CHIP_SPACING
            cur.append(chip)
            used += need
        if cur:
            groups.append(cur)

        sig = (avail, tuple(len(g) for g in groups))
        if not force and sig == self._chip_layout_sig:
            return
        self._chip_layout_sig = sig

        rows = len(groups)
        height = rows * CHIP_H + (rows - 1) * CHIP_GAP
        self.chip_bar.configure(height=height)

        y = 0
        for index, group in enumerate(groups):
            x = 0
            if index == 0:
                self.cmd_tag.place(x=0, y=y + 2)
                x = cmd_w
            for pos, chip in enumerate(group):
                if pos:
                    x += getattr(chip, "gap_left", CHIP_SPACING)
                chip.place(x=x, y=y, width=chip.w, height=CHIP_H)
                x += chip.w + CHIP_SPACING
            y += CHIP_H + CHIP_GAP

    def _spawn_chips(self):
        """按当前 quick_actions / fixed_actions 重建芯片按钮（保留 CMD 标签）。"""
        for child in list(self.chip_bar.winfo_children()):
            if child is not getattr(self, "cmd_tag", None):
                child.destroy()
        self.chips.clear()

        for label, act in self.quick_actions:
            if callable(act):
                cmd = act
            else:
                cmd = lambda v=act: self.send_input(v)
            b = DeckButton(
                self.chip_bar, label, command=cmd,
                bg_color=THEME["chip_bg"], hover_color=THEME["line_strong"],
                text_color=THEME["chip_text"], border_color=THEME["chip_border"],
                font_style=("Consolas", 9, "bold"),
                width=max(52, len(label) * 9 + 14), height=24, radius=4
            )
            b.gap_left = 0
            b.is_fixed = False
            ToolTip(b, self.quick_tooltip)
            self.chips.append(b)

        # 固定动作芯片：与可配置指令区分，使用警示色描边
        for label, act in self.fixed_actions:
            if callable(act):
                cmd = act
            else:
                cmd = lambda v=act: self.send_input(v)
            b = DeckButton(
                self.chip_bar, label, command=cmd,
                bg_color=THEME["bg_raise"], hover_color=THEME["line_strong"],
                text_color=THEME["danger"], border_color=THEME["danger"],
                font_style=("Segoe UI", 9, "bold"),
                width=max(60, len(label) * 13 + 14), height=24, radius=4
            )
            b.gap_left = 10
            b.is_fixed = True
            ToolTip(b, "清除系统代理，守候将保持关闭状态")
            self.chips.append(b)

        self._reflow_chips(force=True)

    def set_quick_actions(self, actions: list[tuple[str, str | Callable[[], None]]]):
        """运行时替换指令芯片组（代理配置变更后调用）。"""
        self.quick_actions = list(actions or [])
        alive = hasattr(self, "chip_bar") and self.chip_bar.winfo_exists()

        if not self.quick_actions and not self.fixed_actions:
            if alive:
                self.chip_bar.destroy()
            self.chips.clear()
            return

        if alive:
            self._spawn_chips()
        else:
            self._build_chip_bar(before=self.term_wrap)

    def _build_terminal(self):
        self.term_wrap = tk.Frame(
            self,
            bg=THEME["bg_inset"],
            highlightbackground=THEME["line_soft"],
            highlightthickness=1
        )
        self.term_wrap.pack(fill=tk.BOTH, expand=True, side=tk.TOP)

        self.term_head = tk.Frame(self.term_wrap, bg=THEME["bg_inset"], padx=10, pady=5)
        self.term_head.pack(fill=tk.X, side=tk.TOP)
        self.term_prompt = tk.Label(
            self.term_head, text="▍", font=("Segoe UI", 9, "bold"),
            fg=THEME["signal"], bg=THEME["bg_inset"]
        )
        self.term_prompt.pack(side=tk.LEFT)
        self.term_script_lbl = tk.Label(
            self.term_head, text="LOG  " + self.script_name, font=("Consolas", 9),
            fg=THEME["text_lo"], bg=THEME["bg_inset"]
        )
        self.term_script_lbl.pack(side=tk.LEFT, padx=(1, 0))

        self.head_sep = tk.Frame(self.term_wrap, bg=THEME["line_soft"], height=1)
        self.head_sep.pack(fill=tk.X, side=tk.TOP)

        font_family = "Cascadia Code" if "Cascadia Code" in tkfont.families() else "Consolas"
        self.log_text = tk.Text(
            self.term_wrap,
            wrap=tk.CHAR,
            bg=THEME["bg_inset"],
            fg=THEME["term_text"],
            insertbackground=THEME["signal"],
            selectbackground=THEME["signal"],
            selectforeground=THEME["bg_panel"],
            font=(font_family, 10),
            relief=tk.FLAT,
            padx=12,
            pady=10,
            state=tk.DISABLED
        )
        self.scrollbar = tk.Scrollbar(
            self.term_wrap,
            orient=tk.VERTICAL,
            command=self.log_text.yview,
            bg=THEME["bg_inset"],
            troughcolor=THEME["bg_inset"],
            relief=tk.FLAT,
            width=9
        )
        self.log_text.configure(yscrollcommand=self.scrollbar.set)

        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

    def _build_input_box(self):
        self.box_frame = tk.Frame(self, bg=THEME["bg_panel"])
        self.box_frame.pack(fill=tk.X, side=tk.BOTTOM, pady=(8, 0))

        self.entry_var = tk.StringVar()
        self.entry_wrap = tk.Frame(
            self.box_frame,
            bg=THEME["bg_inset"],
            highlightbackground=THEME["line_soft"],
            highlightthickness=1,
            padx=8,
            pady=2
        )
        self.entry_wrap.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))

        self.prompt_icon = tk.Label(
            self.entry_wrap, text="▍", font=("Segoe UI", 10, "bold"),
            fg=THEME["signal"], bg=THEME["bg_inset"]
        )
        self.prompt_icon.pack(side=tk.LEFT, padx=(0, 5))

        self.entry_input = tk.Entry(
            self.entry_wrap,
            textvariable=self.entry_var,
            bg=THEME["bg_inset"],
            fg=THEME["term_text"],
            insertbackground=THEME["signal"],
            selectbackground=THEME["signal"],
            selectforeground=THEME["bg_panel"],
            relief=tk.FLAT,
            font=("Consolas", 10)
        )
        self.entry_input.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.entry_input.bind("<Return>", lambda e: self._on_submit())

        self.btn_send = DeckButton(
            self.box_frame, "发送", command=self._on_submit,
            bg_color=THEME["signal"], hover_color=THEME["signal_hover"],
            text_color=THEME["bg_panel"],
            width=72, height=32, radius=6, icon="send", icon_size=13
        )
        self.btn_send.pack(side=tk.RIGHT)
        ToolTip(self.btn_send, "发送指令到服务 stdin")

    def apply_theme(self):
        """随全局主题动态更新本面板各层控件"""
        self.configure(bg=THEME["bg_panel"], highlightbackground=THEME["line_soft"])
        self.head.configure(bg=THEME["bg_panel"])
        self.left_box.configure(bg=THEME["bg_panel"])
        self.row1.configure(bg=THEME["bg_panel"])
        self.idx_lbl.configure(bg=THEME["signal"], fg=THEME["bg_panel"])
        self.tag_lbl.configure(bg=THEME["bg_raise"], fg=self.tag_color)
        self.lbl_title.configure(bg=THEME["bg_panel"], fg=THEME["text_hi"])
        self.lbl_sub.configure(bg=THEME["bg_panel"], fg=THEME["text_lo"])
        self.badge.update_status(self.badge.text, self.badge.color)
        self.rule.configure(bg=THEME["line_soft"])
        self.tick.configure(bg=THEME["signal"])
        self.line.configure(bg=THEME["line_soft"])
        self.toolbar.configure(bg=THEME["bg_panel"])

        self.btn_start.update_style(THEME["go_bg"], THEME["go_hover"], "#FFFFFF")
        self.btn_stop.update_style(THEME["danger_bg"], THEME["danger_hover"], "#FFFFFF")
        self.btn_restart.update_style(THEME["bg_raise"], THEME["line_strong"], THEME["signal_on_dark"], border_color=THEME["line_strong"])
        self.btn_clear.update_style(THEME["bg_raise"], THEME["line_strong"], THEME["text_mid"])
        self.btn_copy.update_style(THEME["bg_raise"], THEME["line_strong"], THEME["text_mid"])
        if self.config_command:
            self.btn_config.update_style(
                THEME["bg_raise"], THEME["line_strong"], THEME["text_mid"],
                border_color=THEME["line_soft"]
            )

        if getattr(self, "chip_bar", None) is not None and self.chip_bar.winfo_exists():
            self.chip_bar.configure(bg=THEME["bg_panel"])
            self.cmd_tag.configure(bg=THEME["bg_panel"], fg=THEME["text_lo"])
            for c in self.chips:
                if getattr(c, "is_fixed", False):
                    c.update_style(THEME["bg_raise"], THEME["line_strong"],
                                   THEME["danger"], border_color=THEME["danger"])
                else:
                    c.update_style(THEME["chip_bg"], THEME["line_strong"], THEME["chip_text"], border_color=THEME["chip_border"])

        self.term_wrap.configure(bg=THEME["bg_inset"], highlightbackground=THEME["line_soft"])
        self.term_head.configure(bg=THEME["bg_inset"])
        self.term_prompt.configure(bg=THEME["bg_inset"], fg=THEME["signal"])
        self.term_script_lbl.configure(bg=THEME["bg_inset"], fg=THEME["text_lo"])
        self.head_sep.configure(bg=THEME["line_soft"])
        self.log_text.configure(
            bg=THEME["bg_inset"], fg=THEME["term_text"],
            insertbackground=THEME["signal"],
            selectbackground=THEME["signal"], selectforeground=THEME["bg_panel"]
        )
        self.scrollbar.configure(bg=THEME["bg_inset"], troughcolor=THEME["bg_inset"])

        if self.allow_input:
            self.box_frame.configure(bg=THEME["bg_panel"])
            self.entry_wrap.configure(bg=THEME["bg_inset"], highlightbackground=THEME["line_soft"])
            self.prompt_icon.configure(bg=THEME["bg_inset"], fg=THEME["signal"])
            self.entry_input.configure(
                bg=THEME["bg_inset"], fg=THEME["term_text"],
                insertbackground=THEME["signal"],
                selectbackground=THEME["signal"], selectforeground=THEME["bg_panel"]
            )
            self.btn_send.update_style(THEME["signal"], THEME["signal_hover"], THEME["bg_panel"])

    def _render_screen(self):
        new_text = self.term_buffer.get_display_text()
        if new_text == self._last_rendered_text:
            return
        self.log_text.configure(state=tk.NORMAL)
        _paint_terminal(self.log_text, self._last_rendered_text, new_text)
        self._last_rendered_text = new_text
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)

    def clear_log(self):
        self.term_buffer.clear()
        self._last_rendered_text = ""
        self.log_text.configure(state=tk.NORMAL)
        self.log_text.delete("1.0", tk.END)
        self.log_text.configure(state=tk.DISABLED)
        if self.is_running and self.process and self.process.stdin and self.allow_input:
            try:
                self.process.stdin.write(b"cls\n")
                self.process.stdin.flush()
            except Exception:
                pass

    def copy_log(self):
        text = self.term_buffer.get_display_text()
        if text:
            self.clipboard_clear()
            self.clipboard_append(text)
            self.term_buffer.feed("› [deck] 终端输出已复制到剪贴板\n")
            self._render_screen()

    def append_log(self, text: str):
        """由外部（操控台）向本面板终端追加一行反馈。"""
        self.term_buffer.feed(text)
        self._render_screen()

    def start_process(self):
        if self.is_running:
            return

        target_file = os.path.join(SCRIPT_DIR, self.script_name)
        if not os.path.exists(target_file):
            self.term_buffer.feed(f"[Error] 未找到脚本: {target_file}\n")
            self._render_screen()
            self.badge.update_status("缺失", THEME["danger"])
            if self.on_status_change:
                self.on_status_change()
            return

        self.term_buffer.feed(f"› 载入任务模块: {self.title}\n")
        self._render_screen()
        self.badge.update_status("运行中", THEME["go"])
        self.btn_start.set_state("disabled")
        self.btn_stop.set_state("normal")
        self.btn_restart.set_state("normal")
        self.is_running = True
        self._last_output_ts = time.monotonic()
        if self.on_status_change:
            self.on_status_change()

        child_env = os.environ.copy()
        child_env["PYTHONUNBUFFERED"] = "1"
        child_env["PYTHONIOENCODING"] = "utf-8"

        try:
            startupinfo = None
            creationflags = 0
            if os.name == "nt":
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = 0
                creationflags = (
                    subprocess.CREATE_NEW_PROCESS_GROUP
                    | subprocess.CREATE_NO_WINDOW
                )

            self.process = subprocess.Popen(
                self.cmd_list,
                cwd=SCRIPT_DIR,
                env=child_env,
                stdin=subprocess.PIPE if self.allow_input else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                startupinfo=startupinfo,
                creationflags=creationflags,
                bufsize=0
            )
            _remember_session_pid(self.process.pid)
        except Exception as err:
            self.term_buffer.feed(f"[Fail] 启动异常: {err}\n")
            self._render_screen()
            self._on_process_ended(-1)
            return

        threading.Thread(target=self._reader_thread, args=(self.process,), daemon=True).start()

    def _reader_thread(self, proc: subprocess.Popen):
        decoder = _PipeDecoder()

        while True:
            try:
                chunk = proc.stdout.read(1024)
                if not chunk:
                    break
                self._last_output_ts = time.monotonic()
                text = decoder.decode(chunk)
                if text:
                    self.output_queue.put(text)
            except Exception:
                break

        try:
            rem = decoder.finish()
            if rem:
                self.output_queue.put(rem)
        except Exception:
            pass

        exit_code = proc.wait()
        self.output_queue.put(("__PROCESS_EXIT__", exit_code, proc))

    def _check_output_loop(self):
        updated = False
        try:
            while not self.output_queue.empty():
                item = self.output_queue.get_nowait()
                if isinstance(item, tuple) and item[0] == "__PROCESS_EXIT__":
                    proc_ref = item[2] if len(item) > 2 else None
                    self._on_process_ended(item[1], proc_ref)
                else:
                    self.term_buffer.feed(str(item))
                    updated = True
        except Exception:
            pass

        if updated:
            self._render_screen()

        self._check_watchdog()

        if not self._closing:
            self.after(50, self._check_output_loop)

    def _check_watchdog(self):
        """进程仍存活却长时间零输出 → 判定无响应，终止并自动重建。"""
        if not self.watchdog_seconds or not self.is_running:
            return

        silent = time.monotonic() - self._last_output_ts
        if silent <= self.watchdog_seconds:
            return

        now = time.monotonic()
        self._restart_stamps = [t for t in self._restart_stamps if now - t < 3600]
        self._last_output_ts = now

        self.term_buffer.feed(
            f"\n[看门狗] {int(silent)} 秒无任何输出，判定进程无响应，正在重建\n"
        )
        self._render_screen()

        if len(self._restart_stamps) >= 5:
            self.term_buffer.feed("[看门狗] 一小时内自愈次数已达上限，需人工排查原因\n")
            self._render_screen()
            self.stop_process()
            return

        self._restart_stamps.append(now)
        self.stop_process()
        self.after(1500, self._restart_after_watchdog)

    def _restart_after_watchdog(self):
        if self._closing:
            return
        if self.is_running:
            # 终止信号尚未生效：有限次重试，仍失败则放弃旧句柄直接重建
            self._watchdog_retry += 1
            if self._watchdog_retry <= 4:
                self.stop_process()
                self.after(800, self._restart_after_watchdog)
                return
            self.term_buffer.feed("[看门狗] 旧进程无法结束，丢弃句柄后强制重建\n")
            self._on_process_ended(-1, self.process)
        self._watchdog_retry = 0
        self.term_buffer.feed("[看门狗] 已重新拉起服务\n")
        self._render_screen()
        self.start_process()

    def _on_process_ended(self, exit_code: int, proc=None):
        if proc is not None:
            _forget_session_pid(getattr(proc, "pid", 0))
            if self.process is not None and self.process is not proc:
                # 旧进程迟到的退出通知，当前已有新会话，忽略
                return
        self.is_running = False
        self.process = None
        self.badge.update_status("已停止", THEME["danger"])
        self.btn_start.set_state("normal")
        self.btn_stop.set_state("disabled")
        self.btn_restart.set_state("disabled")
        self.term_buffer.feed(f"\n› 进程已停止 (返回码: {exit_code})\n")
        self._render_screen()
        if self.on_status_change:
            self.on_status_change()

    def send_input(self, text: str):
        if not self.is_running or not self.process or not self.process.stdin:
            self.term_buffer.feed("[提示] 服务未运行\n")
            self._render_screen()
            return

        clean_text = text.strip()
        if clean_text.lower() in ("cls", "clear"):
            self.clear_log()
            return

        try:
            payload = f"{clean_text}\n".encode("utf-8")
            self.process.stdin.write(payload)
            self.process.stdin.flush()
        except Exception as exc:
            self.term_buffer.feed(f"[发送错误] {exc}\n")
            self._render_screen()

    def _on_submit(self):
        val = self.entry_var.get().strip()
        if val:
            self.send_input(val)
            self.entry_var.set("")

    def stop_process(self):
        if not self.is_running or not self.process:
            return
        self.term_buffer.feed("› 正在终止进程树...\n")
        self._render_screen()
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(self.process.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            else:
                self.process.terminate()
        except Exception as exc:
            self.term_buffer.feed(f"[停止异常] {exc}\n")
            self._render_screen()

    def restart_process(self):
        self.stop_process()
        self.after(600, self.start_process)

    def shutdown(self):
        self._closing = True
        if self.is_running and self.process:
            try:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/F", "/T", "/PID", str(self.process.pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                else:
                    self.process.terminate()
            except Exception:
                pass


class _PipeDecoder:
    """按块解码子进程输出：UTF-8 优先，失败的那一块回退 GBK，不锁死后续流。"""

    def __init__(self) -> None:
        self._utf8 = codecs.getincrementaldecoder("utf-8")()

    def decode(self, chunk: bytes) -> str:
        pending = self._utf8.getstate()[0]
        try:
            return self._utf8.decode(chunk, False)
        except UnicodeDecodeError:
            self._utf8.reset()
            return (pending + chunk).decode("gbk", "replace")

    def finish(self) -> str:
        pending = self._utf8.getstate()[0]
        try:
            return self._utf8.decode(b"", True)
        except UnicodeDecodeError:
            self._utf8.reset()
            return pending.decode("gbk", "replace")


def _split_kept_lines(text: str) -> list[str]:
    if not text:
        return []
    return text.split("\n")


def _paint_terminal(widget, previous: str, current: str) -> None:
    """只改脏行。屏幕文本仍是 VirtualTerminalBuffer 的结果，不另解析 ANSI。"""
    old_lines = _split_kept_lines(previous)
    new_lines = _split_kept_lines(current)
    shared = min(len(old_lines), len(new_lines))
    for index in range(shared):
        if old_lines[index] == new_lines[index]:
            continue
        line = index + 1
        widget.delete(f"{line}.0", f"{line}.end")
        widget.insert(f"{line}.0", new_lines[index])
    if len(old_lines) > len(new_lines):
        widget.delete(f"{len(new_lines) + 1}.0", "end")
    elif len(new_lines) > len(old_lines):
        extra = "\n".join(new_lines[len(old_lines):])
        prefix = "\n" if old_lines else ""
        widget.insert("end", prefix + extra)


def _bluetooth_command(is_admin: bool) -> list[str]:
    call = "& './bluetooth.ps1'"
    if is_admin:
        call += " -Elevated"
    return [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; " + call,
    ]


def _windowless_launch(
    pyw: str,
    pyw_args: str,
    executable: str,
    script_dir: str,
    sibling_exists: bool,
) -> tuple[str, list[str]]:
    """bat 已选定的无窗口解释器。PYW 为空时，才从 python.exe 旁路找 pythonw.exe。"""
    chosen = (pyw or "").strip().strip('"')
    args = (pyw_args or "").split()
    if chosen:
        if not os.path.isabs(chosen) and ("\\" in chosen or "/" in chosen):
            chosen = os.path.abspath(os.path.join(script_dir, chosen))
        return chosen, args
    exe = executable
    if exe.lower().endswith("python.exe") and sibling_exists:
        exe = os.path.join(os.path.dirname(exe), "pythonw.exe")
    return exe, []


def _elevation_launched(rc: int) -> bool:
    # >32 才是已拉起。取消 UAC 时常见 5，也可能是 1223（ERROR_CANCELLED）。
    return rc > 32 and rc != 1223


def _argv0(command_line: str) -> str:
    text = (command_line or "").strip()
    if not text:
        return ""
    if text[0] == '"':
        end = text.find('"', 1)
        return text[1:end] if end > 1 else ""
    return text.split(None, 1)[0]


def _path_is_under(path: str, root: str) -> bool:
    if not path or not root:
        return False
    path_n = os.path.normcase(os.path.abspath(path))
    root_n = os.path.normcase(os.path.abspath(root))
    if not root_n.endswith(os.sep):
        root_n += os.sep
    return path_n.startswith(root_n)


def _orphan_chromedriver_here(name: str, image: str, command_line: str, root: str) -> bool:
    if (name or "").lower() != "chromedriver.exe":
        return False
    resolved = image or _argv0(command_line)
    return _path_is_under(resolved, root)


def _should_stop_orphan_driver(
    name: str, image: str, command_line: str, parent_alive: bool, root: str
) -> bool:
    if parent_alive:
        return False
    return _orphan_chromedriver_here(name, image, command_line, root)


_session_pids: set[int] = set()


def _remember_session_pid(pid: int) -> None:
    if pid:
        _session_pids.add(int(pid))


def _forget_session_pid(pid: int) -> None:
    _session_pids.discard(int(pid or 0))


def _taskkill_tree(pid: int) -> None:
    if os.name != "nt" or not pid or pid == os.getpid():
        return
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=15,
        )
    except Exception:
        pass


def _pid_alive(pid: int) -> bool:
    if pid <= 0 or os.name != "nt":
        return False
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259
    except Exception:
        return False


def _ps_stdout(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    return data.decode("utf-8-sig", "replace")


def _parse_process_json(raw: str) -> list[dict]:
    raw = (raw or "").strip()
    if not raw:
        return []
    data = json.loads(raw)
    if isinstance(data, dict):
        return [data]
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    return []


def _list_chromedrivers() -> list[dict]:
    script = (
        "$p = @(Get-CimInstance Win32_Process -Filter \"Name='chromedriver.exe'\" "
        "| Select-Object ProcessId,ParentProcessId,ExecutablePath,CommandLine); "
        "ConvertTo-Json -InputObject $p -Compress"
    )
    out = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
        timeout=25,
    )
    return _parse_process_json(_ps_stdout(out.stdout or b""))


def clean_lingering_script_processes() -> None:
    """结束本操控台拉起的进程树，并清掉本目录下父进程已不在的 chromedriver。

    ponytail: 不按脚本名扫全机。Chrome 仍由 vpscodex 的 Job 回收。
    """
    if os.name != "nt":
        return
    for pid in list(_session_pids):
        _taskkill_tree(pid)
    try:
        for proc in _list_chromedrivers():
            image = proc.get("ExecutablePath") or ""
            command = proc.get("CommandLine") or ""
            parent = int(proc.get("ParentProcessId") or 0)
            pid = int(proc.get("ProcessId") or 0)
            if _should_stop_orphan_driver(
                "chromedriver.exe", image, command, _pid_alive(parent), SCRIPT_DIR
            ):
                _taskkill_tree(pid)
    except Exception:
        pass


class ProxyConfigDialog(tk.Toplevel):
    """代理配置台：维护窗口快捷指令、守候脚本代理池与 Windows 代理排除列表。

    三处变更统一写入 %LOCALAPPDATA%\\NexusFieldDeck\\proxy_config.json，
    守候脚本与直写注册表均加载该文件，因此跨重启永久生效。
    """

    QUICK_AREA_H = 112   # 约 3 行可视
    POOL_AREA_H = 136    # 约 4 行可视

    def __init__(self, master: tk.Tk, on_apply: Callable[[dict], None]):
        super().__init__(master)
        self.withdraw()
        self.title("代理配置 · PROXY CONFIG")
        self.configure(bg=THEME["bg_deepest"])
        self.resizable(True, True)
        self.minsize(880, 500)
        self.transient(master)

        self._on_apply = on_apply
        self._quick_rows: list[dict] = []
        self._pool_rows: list[dict] = []

        self._build()
        self._populate(proxy_config.load())

        self.protocol("WM_DELETE_WINDOW", self._close)
        self.bind("<Escape>", lambda _e: self._close())

        self.update_idletasks()
        self._center_on(master)
        self.deiconify()
        self.grab_set()

    # ---------- 构建 ----------
    def _build(self):
        root = tk.Frame(self, bg=THEME["bg_deepest"], padx=20, pady=16)
        root.pack(fill=tk.BOTH, expand=True)

        head = tk.Frame(root, bg=THEME["bg_deepest"])
        head.pack(fill=tk.X)
        tk.Label(
            head, text="代理配置台", font=("Segoe UI", 15, "bold"),
            fg=THEME["text_hi"], bg=THEME["bg_deepest"]
        ).pack(side=tk.LEFT)
        tk.Label(
            head, text="PROXY CONFIG", font=("Consolas", 9, "bold"),
            fg=THEME["text_lo"], bg=THEME["bg_deepest"]
        ).pack(side=tk.LEFT, padx=(10, 0), pady=(4, 0))

        tk.Label(
            root,
            text="统一维护操控台指令芯片、守候脚本代理池与 Windows 代理排除列表 · 变更写入 proxy_config.json 后永久生效",
            font=("Segoe UI", 9), fg=THEME["text_lo"], bg=THEME["bg_deepest"]
        ).pack(anchor=tk.W, pady=(6, 10))

        rule = tk.Frame(root, bg=THEME["line_soft"], height=1)
        rule.pack(fill=tk.X, pady=(0, 12))

        body = tk.Frame(root, bg=THEME["bg_deepest"])
        body.pack(fill=tk.BOTH, expand=True, pady=(0, 10))
        body.grid_columnconfigure(0, weight=1, uniform="cfg_col", minsize=430)
        body.grid_columnconfigure(1, weight=1, uniform="cfg_col", minsize=420)
        body.grid_rowconfigure(0, weight=1)

        left_col = tk.Frame(body, bg=THEME["bg_deepest"])
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 12))

        self._build_section(
            left_col, "01", "窗口快捷指令", "QUICK ACTIONS",
            "显示为面板上的 CMD 芯片", self.QUICK_AREA_H, "quick", expand=False
        )
        self._build_section(
            left_col, "02", "脚本代理池", "PROXY_POOL",
            "序号 1 为默认代理 · 终端按 1~N 切换", self.POOL_AREA_H, "pool", expand=True
        )

        right_col = tk.Frame(body, bg=THEME["bg_deepest"])
        right_col.grid(row=0, column=1, sticky="nsew")
        self._build_bypass_section(right_col)

        self.status_lbl = tk.Label(
            root, text="", font=("Segoe UI", 9, "bold"), anchor=tk.W,
            fg=THEME["text_mid"], bg=THEME["bg_deepest"]
        )
        self.status_lbl.pack(fill=tk.X, pady=(0, 12))

        foot = tk.Frame(root, bg=THEME["bg_deepest"])
        foot.pack(fill=tk.X)

        tk.Label(
            foot, text=proxy_config.config_path(), font=("Consolas", 8),
            fg=THEME["text_lo"], bg=THEME["bg_deepest"], anchor=tk.W
        ).pack(side=tk.LEFT)

        DeckButton(
            foot, "应用并生效", command=self._apply,
            bg_color=THEME["signal"], hover_color=THEME["signal_hover"],
            text_color="#FFFFFF", width=112, height=32, radius=6
        ).pack(side=tk.RIGHT, padx=(6, 0))

        DeckButton(
            foot, "恢复默认", command=self._reset_defaults,
            bg_color=THEME["bg_raise"], hover_color=THEME["line_strong"],
            text_color=THEME["signal_on_dark"], border_color=THEME["line_soft"],
            width=88, height=32, radius=6
        ).pack(side=tk.RIGHT, padx=(6, 0))

        DeckButton(
            foot, "取消", command=self._close,
            bg_color=THEME["bg_raise"], hover_color=THEME["line_strong"],
            text_color=THEME["text_mid"], border_color=THEME["line_soft"],
            width=76, height=32, radius=6
        ).pack(side=tk.RIGHT)

    def _build_section(self, parent, index: str, title: str, tag: str,
                       note: str, height: int, section_key: str, expand: bool = False):
        card = tk.Frame(
            parent, bg=THEME["bg_panel"],
            highlightbackground=THEME["line_soft"], highlightthickness=1,
            padx=14, pady=12
        )
        card.pack(
            fill=tk.BOTH if expand else tk.X,
            expand=expand,
            pady=(0, 10) if not expand else (0, 0),
        )

        head = tk.Frame(card, bg=THEME["bg_panel"])
        head.pack(fill=tk.X, pady=(0, 8))
        tk.Label(
            head, text=index, font=("Consolas", 10, "bold"),
            fg=THEME["bg_panel"], bg=THEME["signal"], padx=6, pady=1
        ).pack(side=tk.LEFT, padx=(0, 8))
        tk.Label(
            head, text=title, font=("Segoe UI", 11, "bold"),
            fg=THEME["text_hi"], bg=THEME["bg_panel"]
        ).pack(side=tk.LEFT)
        tk.Label(
            head, text=tag, font=("Consolas", 8, "bold"),
            fg=THEME["info"], bg=THEME["bg_raise"], padx=5, pady=2
        ).pack(side=tk.LEFT, padx=(10, 0))
        tk.Label(
            head, text=note, font=("Segoe UI", 8),
            fg=THEME["text_lo"], bg=THEME["bg_panel"]
        ).pack(side=tk.RIGHT, pady=(2, 0))

        wrap, canvas, inner = self._scroll_area(card, height)
        wrap.pack(fill=tk.BOTH if expand else tk.X, expand=expand)

        footer = tk.Frame(card, bg=THEME["bg_panel"])
        footer.pack(fill=tk.X, pady=(8, 0))

        btn_add = DeckButton(
            footer, "新增", command=lambda: self._add_row(section_key, "", focus=True),
            bg_color=THEME["bg_raise"], hover_color=THEME["line_strong"],
            text_color=THEME["text_hi"], border_color=THEME["line_soft"],
            font_style=("Segoe UI", 9, "bold"),
            width=62, height=26, radius=5, icon="play", icon_size=9, pad_x=8
        )
        btn_add.pack(side=tk.LEFT)
        ToolTip(btn_add, "追加一行配置")

        tk.Label(
            footer, text="支持 端口 / host:port / http://host:port", font=("Segoe UI", 8),
            fg=THEME["text_lo"], bg=THEME["bg_panel"]
        ).pack(side=tk.LEFT, padx=(10, 0))

        if section_key == "quick":
            self._quick_canvas, self._quick_inner = canvas, inner
            self._quick_scroll = wrap
        else:
            self._pool_canvas, self._pool_inner = canvas, inner
            self._pool_scroll = wrap

    def _build_bypass_section(self, parent):
        card = tk.Frame(
            parent, bg=THEME["bg_panel"],
            highlightbackground=THEME["line_soft"], highlightthickness=1,
            padx=14, pady=12
        )
        card.pack(fill=tk.BOTH, expand=True)

        head = tk.Frame(card, bg=THEME["bg_panel"])
        head.pack(fill=tk.X, pady=(0, 8))
        tk.Label(
            head, text="03", font=("Consolas", 10, "bold"),
            fg=THEME["bg_panel"], bg=THEME["signal"], padx=6, pady=1
        ).pack(side=tk.LEFT, padx=(0, 8))
        tk.Label(
            head, text="代理排除列表", font=("Segoe UI", 11, "bold"),
            fg=THEME["text_hi"], bg=THEME["bg_panel"]
        ).pack(side=tk.LEFT)
        tk.Label(
            head, text="BYPASS_LIST", font=("Consolas", 8, "bold"),
            fg=THEME["info"], bg=THEME["bg_raise"], padx=5, pady=2
        ).pack(side=tk.LEFT, padx=(10, 0))
        self._bypass_count_lbl = tk.Label(
            head, text="共 0 项", font=("Segoe UI", 8, "bold"),
            fg=THEME["text_lo"], bg=THEME["bg_panel"]
        )
        self._bypass_count_lbl.pack(side=tk.RIGHT, pady=(2, 0))

        wrap = tk.Frame(
            card, bg=THEME["bg_inset"],
            highlightbackground=THEME["line_soft"], highlightthickness=1,
            padx=6, pady=6
        )
        wrap.pack(fill=tk.BOTH, expand=True)
        self._bypass_wrap = wrap

        text = tk.Text(
            wrap,
            width=42,
            height=15,
            wrap=tk.WORD,
            bg=THEME["bg_inset"],
            fg=THEME["term_text"],
            insertbackground=THEME["signal"],
            selectbackground=THEME["signal"],
            selectforeground=THEME["bg_inset"],
            relief=tk.FLAT,
            font=("Consolas", 10),
            undo=True,
        )
        bar = tk.Scrollbar(
            wrap, orient=tk.VERTICAL, command=text.yview, width=9,
            bg=THEME["bg_panel"], troughcolor=THEME["bg_inset"], relief=tk.FLAT
        )
        text.configure(yscrollcommand=bar.set)
        text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        bar.pack(side=tk.RIGHT, fill=tk.Y, padx=(4, 0))

        text.bind("<KeyRelease>", self._on_bypass_edited)
        text.bind("<Control-Return>", lambda _e: (self._apply(), "break")[1])
        self._bypass_text = text

        footer = tk.Frame(card, bg=THEME["bg_panel"])
        footer.pack(fill=tk.X, pady=(8, 0))

        btn_fmt = DeckButton(
            footer, "规范化", command=self._format_bypass,
            bg_color=THEME["bg_raise"], hover_color=THEME["line_strong"],
            text_color=THEME["text_hi"], border_color=THEME["line_soft"],
            font_style=("Segoe UI", 9, "bold"),
            width=70, height=26, radius=5
        )
        btn_fmt.pack(side=tk.LEFT)
        ToolTip(btn_fmt, "自动将 CIDR/逗号分隔转为 Windows 规范格式，每行一项并去重")

        tk.Label(
            footer, text="每行一项（或 ; / , 分隔）· 支持 域名 / *.x.com / IP / 10.* / <local>",
            font=("Segoe UI", 8), fg=THEME["text_lo"], bg=THEME["bg_panel"]
        ).pack(side=tk.LEFT, padx=(10, 0))

    def _scroll_area(self, parent, height: int):
        wrap = tk.Frame(
            parent, bg=THEME["bg_panel"],
            highlightbackground=THEME["line_soft"], highlightthickness=1
        )
        canvas = tk.Canvas(wrap, bg=THEME["bg_panel"], highlightthickness=0,
                           bd=0, height=height)
        bar = tk.Scrollbar(
            wrap, orient=tk.VERTICAL, command=canvas.yview, width=9,
            bg=THEME["bg_panel"], troughcolor=THEME["bg_panel"], relief=tk.FLAT
        )
        inner = tk.Frame(canvas, bg=THEME["bg_panel"])
        canvas.configure(yscrollcommand=bar.set)
        window = canvas.create_window((0, 0), window=inner, anchor="nw")

        def _sync(_event=None):
            canvas.configure(scrollregion=canvas.bbox("all"))
            canvas.itemconfigure(window, width=max(1, canvas.winfo_width()))

        inner.bind("<Configure>", _sync)
        canvas.bind("<Configure>", _sync)

        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(1, 0), pady=1)
        bar.pack(side=tk.RIGHT, fill=tk.Y, pady=1, padx=(0, 1))

        tk.Frame(inner, bg=THEME["bg_panel"], height=5).pack(fill=tk.X)
        return wrap, canvas, inner

    # ---------- 行编辑 ----------
    def _rows_of(self, section: str) -> list[dict]:
        return self._quick_rows if section == "quick" else self._pool_rows

    def _canvas_of(self, section: str) -> tk.Canvas:
        return self._quick_canvas if section == "quick" else self._pool_canvas

    def _add_row(self, section: str, value: str = "", focus: bool = False):
        rows = self._rows_of(section)
        inner = self._quick_inner if section == "quick" else self._pool_inner

        if len(rows) >= proxy_config.MAX_ENTRIES:
            self._set_status(
                f"已达上限 {proxy_config.MAX_ENTRIES} 项，如需新增请先删除现有项", "error"
            )
            return None

        row = tk.Frame(inner, bg=THEME["bg_panel"])
        row.pack(fill=tk.X, padx=8, pady=(0, 6))

        seq_lbl = tk.Label(
            row, text="01", width=3, anchor=tk.W, font=("Consolas", 9, "bold"),
            fg=THEME["text_lo"], bg=THEME["bg_panel"]
        )
        seq_lbl.pack(side=tk.LEFT, padx=(0, 6))

        wrap = tk.Frame(
            row, bg=THEME["bg_inset"],
            highlightbackground=THEME["line_soft"], highlightthickness=1,
            padx=6, pady=1
        )
        wrap.pack(side=tk.LEFT, fill=tk.X, expand=True)

        var = tk.StringVar(value=value)
        entry = tk.Entry(
            wrap, textvariable=var,
            bg=THEME["bg_inset"], fg=THEME["term_text"],
            insertbackground=THEME["signal"],
            selectbackground=THEME["signal"], selectforeground=THEME["bg_inset"],
            relief=tk.FLAT, font=("Consolas", 10)
        )
        entry.pack(fill=tk.X, expand=True)
        entry.bind("<KeyRelease>",
                   lambda _e, w=wrap: w.configure(highlightbackground=THEME["line_soft"]))
        entry.bind("<Return>", lambda _e: self._apply())

        info: dict = {"row": row, "var": var, "wrap": wrap, "entry": entry, "seq": seq_lbl}

        btn_del = DeckButton(
            row, "×", command=lambda: self._remove_row(section, info),
            bg_color=THEME["bg_panel"], hover_color=THEME["line_strong"],
            text_color=THEME["danger"], border_color=THEME["line_soft"],
            font_style=("Segoe UI", 11, "bold"),
            width=26, height=24, radius=4
        )
        btn_del.pack(side=tk.LEFT, padx=(6, 0))
        ToolTip(btn_del, "删除该项")

        rows.append(info)
        self._renumber(section)

        canvas = self._canvas_of(section)
        for widget in (row, seq_lbl, wrap, entry, btn_del):
            widget.bind("<MouseWheel>", lambda e, c=canvas: self._on_wheel(e, c))
        if section == "quick":
            self._quick_scroll.bind("<MouseWheel>", lambda e, c=canvas: self._on_wheel(e, c))
        else:
            self._pool_scroll.bind("<MouseWheel>", lambda e, c=canvas: self._on_wheel(e, c))

        if focus:
            entry.focus_set()
            canvas.yview_moveto(1.0)
        return info

    def _remove_row(self, section: str, info: dict, silent: bool = False):
        rows = self._rows_of(section)
        if info not in rows:
            return
        rows.remove(info)
        info["row"].destroy()
        self._renumber(section)
        if not silent:
            self._set_status("已移除 1 项，点击「应用并生效」写入配置", "idle")

    def _renumber(self, section: str):
        for idx, info in enumerate(self._rows_of(section), start=1):
            info["seq"].configure(text=f"{idx:02d}" if section == "quick" else str(idx))

    def _on_wheel(self, event, canvas: tk.Canvas):
        canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    # ---------- 排除列表辅助 ----------
    def _on_bypass_edited(self, _event=None):
        self._bypass_wrap.configure(highlightbackground=THEME["line_soft"])
        self._refresh_bypass_count()

    def _refresh_bypass_count(self):
        raw = self._bypass_text.get("1.0", "end-1c")
        info = proxy_config.sanitize_bypass_list_detailed(raw)
        count = len(info["items"])
        rejected = len(info["rejected"])
        if rejected:
            self._bypass_count_lbl.configure(
                text=f"有效 {count} 项 · 异常 {rejected} 项", fg=THEME["danger"]
            )
        else:
            self._bypass_count_lbl.configure(
                text=f"共 {count} 项", fg=THEME["text_lo"]
            )

    def _set_bypass_editor(self, items: list[str]):
        self._bypass_text.delete("1.0", tk.END)
        self._bypass_text.insert("1.0", "\n".join(items))
        self._bypass_text.see("1.0")
        self._bypass_wrap.configure(highlightbackground=THEME["line_soft"])
        self._refresh_bypass_count()

    def _format_bypass(self):
        raw = self._bypass_text.get("1.0", "end-1c")
        info = proxy_config.sanitize_bypass_list_detailed(raw)
        items = info["items"]
        if not items:
            self._bypass_wrap.configure(highlightbackground=THEME["danger"])
            self._set_status("排除列表为空或无有效规则，无法规范化", "error")
            return

        self._set_bypass_editor(items)
        notes: list[str] = []
        if info["cidr_converted"]:
            notes.append(f"转换 CIDR {len(info['cidr_converted'])} 项")
        if info["comma_fixed"]:
            notes.append("拆分逗号分隔")
        if info["rejected"]:
            sample = ", ".join(info["rejected"][:3])
            if len(info["rejected"]) > 3:
                sample += f" 等 {len(info['rejected'])} 项"
            notes.append(f"已移除不兼容项：{sample}")
        detail = f"（{'，'.join(notes)}）" if notes else "（格式已规范）"
        self._set_status(f"排除列表已规范化为 {len(items)} 项{detail}，点击「应用并生效」保存", "ok")

    # ---------- 数据 ----------
    def _populate(self, cfg: dict):
        for info in self._quick_rows + self._pool_rows:
            info["row"].destroy()
        self._quick_rows.clear()
        self._pool_rows.clear()

        for value in cfg.get("quick_actions", []):
            self._add_row("quick", value)
        for value in cfg.get("proxy_pool", []):
            self._add_row("pool", value)

        bypass_raw = cfg.get("bypass_list") or proxy_config.DEFAULT_BYPASS_LIST
        bypass_items = proxy_config.sanitize_bypass_list_detailed(bypass_raw)["items"]
        self._set_bypass_editor(bypass_items)

        source = "配置文件" if cfg.get("source") == "file" else "内置默认"
        bypass_src = "自定义" if cfg.get("bypass_source") == "file" else "内置默认"
        self._set_status(
            f"当前生效 · 快捷指令 {len(cfg.get('quick_actions', []))} 项 / "
            f"代理池 {len(cfg.get('proxy_pool', []))} 项 / "
            f"排除列表 {len(bypass_items)} 项（{source} · 排除：{bypass_src}）",
            "idle"
        )

    def _validate(self, section: str, label: str, required: bool) -> tuple[list[str], Optional[str]]:
        rows = self._rows_of(section)
        cleaned: list[str] = []

        for idx, info in enumerate(rows):
            raw = info["var"].get().strip()
            wrap = info["wrap"]
            if not raw:
                if required:
                    wrap.configure(highlightbackground=THEME["danger"])
                    info["entry"].focus_set()
                    return [], f"{label} 第 {idx + 1} 项为空，请填写或删除该行"
                continue

            norm = proxy_config.normalize_proxy(raw)
            if not norm:
                wrap.configure(highlightbackground=THEME["danger"])
                info["entry"].focus_set()
                return [], f"{label} 第 {idx + 1} 项格式无效：{raw}"
            if norm in cleaned:
                wrap.configure(highlightbackground=THEME["danger"])
                info["entry"].focus_set()
                return [], f"{label} 第 {idx + 1} 项与已有项重复：{norm}"
            cleaned.append(norm)

        if required and not cleaned:
            return [], f"{label} 至少需要保留 1 项"
        return cleaned, None

    def _validate_bypass(self) -> tuple[str, list[str], Optional[str]]:
        raw = self._bypass_text.get("1.0", "end-1c")
        info = proxy_config.sanitize_bypass_list_detailed(raw)
        if info["rejected"]:
            self._bypass_wrap.configure(highlightbackground=THEME["danger"])
            self._bypass_text.focus_set()
            sample = ", ".join(info["rejected"][:4])
            if len(info["rejected"]) > 4:
                sample += f" 等 {len(info['rejected'])} 项"
            return "", [], f"排除列表包含 Windows 不支持写法：{sample}（请修改或先点「规范化」清理）"
        if not info["items"]:
            self._bypass_wrap.configure(highlightbackground=THEME["danger"])
            self._bypass_text.focus_set()
            return "", [], "代理排除列表至少需要保留 1 项（可点「恢复默认」）"
        return info["value"], info["items"], None

    def _apply(self):
        # 快捷指令允许留空占位，应用前自动剪除空行
        for info in list(self._quick_rows):
            if not info["var"].get().strip():
                self._remove_row("quick", info, silent=True)

        quick, err = self._validate("quick", "窗口快捷指令", required=False)
        if err:
            self._set_status(err, "error")
            return

        pool, err = self._validate("pool", "脚本代理池", required=True)
        if err:
            self._set_status(err, "error")
            return

        bypass, bypass_items, err = self._validate_bypass()
        if err:
            self._set_status(err, "error")
            return

        try:
            payload = proxy_config.save(quick, pool, bypass_list=bypass)
        except (OSError, ValueError) as exc:
            self._set_status(f"写入配置失败：{exc}", "error")
            return

        # 回填规范化结果，让用户看到最终落盘形态
        for info, value in zip(self._quick_rows, quick):
            info["var"].set(value)
        for info, value in zip(self._pool_rows, pool):
            info["var"].set(value)
        self._set_bypass_editor(bypass_items)

        try:
            self._on_apply(payload)
        except Exception as exc:
            self._set_status(f"配置已写入，但应用失败：{exc}", "error")
            return

        self.grab_release()
        self.destroy()

    def _reset_defaults(self):
        self._populate({
            "quick_actions": list(proxy_config.DEFAULT_QUICK_ACTIONS),
            "proxy_pool": list(proxy_config.DEFAULT_PROXY_POOL),
            "bypass_list": proxy_config.sanitize_bypass_list(proxy_config.DEFAULT_BYPASS_LIST),
            "bypass_source": "default",
            "source": "default",
        })
        self._set_status("已载入内置默认值（含排除列表），点击「应用并生效」写回配置", "idle")

    def _set_status(self, text: str, kind: str = "idle"):
        color = {
            "ok": THEME["go"],
            "error": THEME["danger"],
            "idle": THEME["text_mid"],
        }.get(kind, THEME["text_mid"])
        prefix = "● " if kind != "idle" else "· "
        self.status_lbl.configure(text=prefix + text, fg=color)

    def _center_on(self, master: tk.Tk):
        sw = max(640, self.winfo_screenwidth() - 40)
        sh = max(480, self.winfo_screenheight() - 80)
        w = min(sw, max(880, self.winfo_reqwidth()))
        h = min(sh, max(500, self.winfo_reqheight()))
        try:
            px, py = master.winfo_rootx(), master.winfo_rooty()
            pw, ph = master.winfo_width(), master.winfo_height()
        except Exception:
            px = py = 0
            pw, ph = 1440, 900
        x = max(0, min(sw - w, px + (pw - w) // 2))
        y = max(0, min(sh - h, py + (ph - h) // 2))
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _close(self):
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()


class FieldDeckApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.current_theme_name = "light"
        global THEME
        THEME = THEMES[self.current_theme_name]

        self.title("Nexus · 服务集成操控台")
        self.geometry("1440x900")
        self.minsize(1280, 820)
        self.configure(bg=THEME["bg_deepest"])

        apply_window_icon(self)
        apply_titlebar_theme(self, is_dark=False)

        self._build_command_bar()
        self._build_status_bar()
        self._build_main_grid()
        self.protocol("WM_DELETE_WINDOW", self.on_close)

        self.update_services_summary()
        self.after(300, self.start_all)
        self._start_clock_timer()

    def _build_command_bar(self):
        self.nav = tk.Frame(self, bg=THEME["bg_panel"], padx=20, pady=10)
        self.nav.pack(fill=tk.X, side=tk.TOP)

        # 品牌区：工业橙字标 + 双行产品名
        self.brand_frame = tk.Frame(self.nav, bg=THEME["bg_panel"])
        self.brand_frame.pack(side=tk.LEFT)

        self.brand_cv = tk.Canvas(self.brand_frame, width=36, height=36,
                                  bg=THEME["bg_panel"], highlightthickness=0)
        draw_brand_mark(self.brand_cv, 36, THEME["signal"], THEME["bg_panel"])
        self.brand_cv.pack(side=tk.LEFT, padx=(0, 11))

        self.brand_text = tk.Frame(self.brand_frame, bg=THEME["bg_panel"])
        self.brand_text.pack(side=tk.LEFT)
        self.title_lbl = tk.Label(
            self.brand_text, text="Nexus",
            font=("Segoe UI", 20, "bold"), anchor=tk.W,
            fg=THEME["text_hi"], bg=THEME["bg_panel"]
        )
        self.title_lbl.pack(anchor=tk.W)
        self.brand_sub = tk.Label(
            self.brand_text, text="SERVICE CONTROL WORKSPACE",
            font=("Segoe UI", 8, "bold"), anchor=tk.W,
            fg=THEME["text_lo"], bg=THEME["bg_panel"]
        )
        self.brand_sub.pack(anchor=tk.W)

        self.badge_sub = tk.Label(
            self.brand_frame, text=" LOCAL / SERVICE ",
            font=("Consolas", 8, "bold"),
            fg=THEME["chip_text"], bg=THEME["chip_bg"],
            padx=6, pady=3,
            highlightbackground=THEME["chip_border"], highlightthickness=1
        )
        self.badge_sub.pack(side=tk.LEFT, padx=(16, 0), pady=2)

        self.brand_sep = tk.Frame(self.nav, bg=THEME["line_soft"], width=1, height=28)
        self.brand_sep.pack(side=tk.LEFT, padx=(18, 0))

        # 中部：服务 LED 组 + 汇总
        self.mid = tk.Frame(self.nav, bg=THEME["bg_panel"])
        self.mid.pack(side=tk.LEFT, padx=(18, 0))

        self.led_vps = MiniLed(self.mid, "VPS")
        self.led_vps.pack(side=tk.LEFT, padx=(0, 4))
        self.led_proxy = MiniLed(self.mid, "PROXY")
        self.led_proxy.pack(side=tk.LEFT, padx=(0, 4))
        self.led_bt = MiniLed(self.mid, "BT")
        self.led_bt.pack(side=tk.LEFT, padx=(0, 12))

        self.summary_badge = tk.Label(
            self.mid, text="正在初始化…",
            font=("Segoe UI", 9, "bold"),
            fg=THEME["text_lo"], bg=THEME["bg_panel"]
        )
        self.summary_badge.pack(side=tk.LEFT)

        # 右侧：皮肤切换按钮 + 分段式全局控制键组
        self.ctrl = tk.Frame(self.nav, bg=THEME["bg_panel"])
        self.ctrl.pack(side=tk.RIGHT)

        # 主题切换与分段式全局控制键组
        self.btn_theme = DeckButton(
            self.ctrl, "深色模式", command=self.toggle_theme,
            bg_color=THEME["bg_raise"], hover_color=THEME["line_strong"],
            text_color=THEME["text_hi"], border_color=THEME["line_soft"],
            width=100, height=34, radius=6, corner="both",
            icon="moon", icon_size=14, pad_x=10
        )
        self.btn_theme.pack(side=tk.LEFT, padx=(0, 12))
        ToolTip(self.btn_theme, "切换浅色 / 深色主题")

        self.btn_all_start = DeckButton(
            self.ctrl, "全部启动", command=self.start_all,
            bg_color=THEME["go_bg"], hover_color=THEME["go_hover"], text_color="#FFFFFF",
            width=102, height=34, radius=6, corner="left",
            icon="play-all", icon_size=15, pad_x=11
        )
        self.btn_all_start.pack(side=tk.LEFT)
        ToolTip(self.btn_all_start, "依次启动全部服务")

        self.btn_all_restart = DeckButton(
            self.ctrl, "全量重启", command=self.restart_all,
            bg_color=THEME["bg_raise"], hover_color=THEME["line_strong"],
            text_color=THEME["signal_on_dark"], border_color=THEME["line_strong"],
            width=102, height=34, radius=6, corner="none",
            icon="restart-all", icon_size=15, pad_x=11
        )
        self.btn_all_restart.pack(side=tk.LEFT, padx=(1, 0))
        ToolTip(self.btn_all_restart, "重启全部服务")

        self.btn_all_stop = DeckButton(
            self.ctrl, "全部停止", command=self.stop_all,
            bg_color=THEME["danger_bg"], hover_color=THEME["danger_hover"], text_color="#FFFFFF",
            width=102, height=34, radius=6, corner="right",
            icon="stop-all", icon_size=15, pad_x=11
        )
        self.btn_all_stop.pack(side=tk.LEFT, padx=(1, 0))
        ToolTip(self.btn_all_stop, "终止全部运行中的服务")

        self.sep = tk.Frame(self, bg=THEME["line_soft"], height=1)
        self.sep.pack(fill=tk.X, side=tk.TOP)

    def _build_main_grid(self):
        self.content_frame = tk.Frame(self, bg=THEME["bg_deepest"], padx=20, pady=16)
        self.content_frame.pack(fill=tk.BOTH, expand=True)

        self.content_frame.grid_columnconfigure(0, weight=1, uniform="panels")
        self.content_frame.grid_columnconfigure(1, weight=1, uniform="panels")
        self.content_frame.grid_columnconfigure(2, weight=1, uniform="panels")
        self.content_frame.grid_rowconfigure(0, weight=1)

        vps_actions = [
            ("唤醒 [1]", "1"),
            ("休眠 [2]", "2"),
            ("关机 [3]", "3"),
            ("远程桌面 [4]", "4"),
        ]
        self.panel_vps = ServicePanel(
            self.content_frame,
            index="01",
            title="VPS 云节点控制",
            subtitle="vpscodex.py · SELENIUM DRIVER",
            tag="CLOUD",
            tag_color=THEME["violet"],
            script_name="vpscodex.py",
            cmd_list=[sys.executable, "-u", "vpscodex.py"],
            allow_input=True,
            quick_actions=vps_actions,
            max_buffer_rows=40,
            # vpscodex 每秒都有轮询输出；静默超过 300 秒即为无响应
            watchdog_seconds=300,
            on_status_change=self.update_services_summary
        )
        self.panel_vps.grid(row=0, column=0, sticky="nsew", padx=6)

        # 代理快捷指令与脚本代理池统一由持久化配置驱动（配置台可增删改）
        proxy_cfg = proxy_config.load()
        proxy_actions = self._build_proxy_actions(proxy_cfg["quick_actions"])
        self.panel_proxy = ServicePanel(
            self.content_frame,
            index="02",
            title="系统代理守候",
            subtitle="systemproxy_watcher.py · WININET",
            tag="PROXY",
            tag_color=THEME["info"],
            script_name="systemproxy_watcher.py",
            cmd_list=[sys.executable, "-u", "systemproxy_watcher.py"],
            allow_input=True,
            quick_actions=proxy_actions,
            fixed_actions=[("清除代理", self.clear_proxy)],
            quick_tooltip="点击切换系统代理（守候未运行时直接设置但不守护）",
            config_command=self.open_proxy_config,
            max_buffer_rows=32,
            on_status_change=self.update_services_summary
        )
        self.panel_proxy.grid(row=0, column=1, sticky="nsew", padx=6)

        self.panel_bt = ServicePanel(
            self.content_frame,
            index="03",
            title="蓝牙连接保活",
            subtitle="bluetooth.ps1 · PNP POWER",
            tag="SYSTEM",
            tag_color=THEME["go"],
            script_name="bluetooth.ps1",
            cmd_list=_bluetooth_command(self._is_admin),
            allow_input=False,
            max_buffer_rows=32,
            on_status_change=self.update_services_summary
        )
        self.panel_bt.grid(row=0, column=2, sticky="nsew", padx=6)

        self.panels = [self.panel_vps, self.panel_proxy, self.panel_bt]

    def _build_status_bar(self):
        self.sep_status = tk.Frame(self, bg=THEME["line_soft"], height=1)
        self.sep_status.pack(fill=tk.X, side=tk.BOTTOM)

        self.status_bar = tk.Frame(self, bg=THEME["bg_panel"], padx=20, pady=8)
        self.status_bar.pack(fill=tk.X, side=tk.BOTTOM)

        is_admin = False
        try:
            is_admin = (ctypes.windll.shell32.IsUserAnAdmin() != 0) if os.name == "nt" else True
        except Exception:
            pass
        self._is_admin = is_admin

        self.priv_led = tk.Canvas(self.status_bar, width=10, height=10, bg=THEME["bg_panel"], highlightthickness=0)
        self.priv_led.create_oval(1, 1, 9, 9, fill=THEME["go"] if is_admin else THEME["warn"], outline="")
        self.priv_led.pack(side=tk.LEFT, padx=(0, 6), pady=2)

        self.lbl_priv = tk.Label(
            self.status_bar,
            text="管理员权限" if is_admin else "标准用户",
            font=("Segoe UI", 9, "bold"),
            fg=THEME["go"] if is_admin else THEME["warn"],
            bg=THEME["bg_panel"]
        )
        self.lbl_priv.pack(side=tk.LEFT, padx=(0, 18))

        self.lbl_count = tk.Label(
            self.status_bar, text="服务 0/3 在线",
            font=("Segoe UI", 9, "bold"),
            fg=THEME["text_mid"], bg=THEME["bg_panel"]
        )
        self.lbl_count.pack(side=tk.LEFT, padx=(0, 18))

        self.lbl_hint = tk.Label(
            self.status_bar,
            text="Tab 切换按钮 · Enter 激活 · 所有服务常驻显示",
            font=("Segoe UI", 9),
            fg=THEME["text_lo"], bg=THEME["bg_panel"]
        )
        self.lbl_hint.pack(side=tk.LEFT)

        self.lbl_clock = tk.Label(
            self.status_bar, text=time.strftime("%Y-%m-%d %H:%M:%S"),
            font=("Consolas", 10, "bold"),
            fg=THEME["text_mid"], bg=THEME["bg_panel"]
        )
        self.lbl_clock.pack(side=tk.RIGHT)

    def _start_clock_timer(self):
        if hasattr(self, "lbl_clock") and self.lbl_clock.winfo_exists():
            self.lbl_clock.configure(text=time.strftime("%Y-%m-%d %H:%M:%S"))
            self.after(1000, self._start_clock_timer)

    def toggle_theme(self):
        """在暗色模式与明亮模式之间平滑切换"""
        self.current_theme_name = "light" if self.current_theme_name == "dark" else "dark"
        global THEME
        THEME = THEMES[self.current_theme_name]

        # 1. 窗口及外层容器背景
        self.configure(bg=THEME["bg_deepest"])
        self.nav.configure(bg=THEME["bg_panel"])
        self.brand_frame.configure(bg=THEME["bg_panel"])
        self.brand_cv.configure(bg=THEME["bg_panel"])
        draw_brand_mark(self.brand_cv, 36, THEME["signal"], THEME["bg_panel"])

        self.brand_text.configure(bg=THEME["bg_panel"])
        self.title_lbl.configure(bg=THEME["bg_panel"], fg=THEME["text_hi"])
        self.brand_sub.configure(bg=THEME["bg_panel"], fg=THEME["text_lo"])
        self.badge_sub.configure(
            bg=THEME["chip_bg"], fg=THEME["chip_text"],
            highlightbackground=THEME["chip_border"]
        )
        self.brand_sep.configure(bg=THEME["line_soft"])
        self.mid.configure(bg=THEME["bg_panel"])
        self.led_vps.apply_theme()
        self.led_proxy.apply_theme()
        self.led_bt.apply_theme()
        self.summary_badge.configure(bg=THEME["bg_panel"])
        self.ctrl.configure(bg=THEME["bg_panel"])
        self.sep.configure(bg=THEME["line_soft"])

        # 2. 皮肤切换按键状态与文案
        if self.current_theme_name == "dark":
            self.btn_theme.text = "浅色模式"
            self.btn_theme.update_style(
                THEME["bg_raise"], THEME["line_strong"], THEME["text_hi"],
                border_color=THEME["line_soft"], icon="sun"
            )
        else:
            self.btn_theme.text = "深色模式"
            self.btn_theme.update_style(
                THEME["bg_raise"], THEME["line_strong"], THEME["text_hi"],
                border_color=THEME["line_soft"], icon="moon"
            )

        # 3. 全局启停键组
        self.btn_all_start.update_style(THEME["go_bg"], THEME["go_hover"], "#FFFFFF")
        self.btn_all_restart.update_style(THEME["bg_raise"], THEME["line_strong"], THEME["signal_on_dark"], border_color=THEME["line_strong"])
        self.btn_all_stop.update_style(THEME["danger_bg"], THEME["danger_hover"], "#FFFFFF")

        # 4. 中间网格容器与 3 个服务面板
        self.content_frame.configure(bg=THEME["bg_deepest"])
        for p in self.panels:
            p.apply_theme()

        # 5. 底部状态栏
        self.sep_status.configure(bg=THEME["line_soft"])
        self.status_bar.configure(bg=THEME["bg_panel"])
        self.priv_led.configure(bg=THEME["bg_panel"])
        self.priv_led.itemconfigure(1, fill=THEME["go"] if self._is_admin else THEME["warn"])
        self.lbl_priv.configure(
            bg=THEME["bg_panel"],
            fg=THEME["go"] if self._is_admin else THEME["warn"]
        )
        self.lbl_count.configure(bg=THEME["bg_panel"], fg=THEME["text_mid"])
        self.lbl_hint.configure(bg=THEME["bg_panel"], fg=THEME["text_lo"])
        self.lbl_clock.configure(bg=THEME["bg_panel"], fg=THEME["text_mid"])

        # 6. Windows 原生标题栏沉浸色联动
        apply_titlebar_theme(self, is_dark=(self.current_theme_name == "dark"))

        # 7. 更新服务指示
        self.update_services_summary()

    def update_services_summary(self):
        if not hasattr(self, "panels"):
            return
        running_cnt = sum(1 for p in self.panels if p.is_running)
        total_cnt = len(self.panels)

        if hasattr(self, "led_vps"):
            self.led_vps.set_on(self.panel_vps.is_running)
            self.led_proxy.set_on(self.panel_proxy.is_running)
            self.led_bt.set_on(self.panel_bt.is_running)

        if hasattr(self, "lbl_count") and self.lbl_count.winfo_exists():
            self.lbl_count.configure(text=f"服务 {running_cnt}/{total_cnt} 在线")

        if running_cnt == total_cnt:
            self.summary_badge.configure(
                text=f"全部服务正常  {running_cnt}/{total_cnt}",
                fg=THEME["go"]
            )
        elif running_cnt > 0:
            self.summary_badge.configure(
                text=f"部分服务运行  {running_cnt}/{total_cnt}",
                fg=THEME["warn"]
            )
        else:
            self.summary_badge.configure(
                text=f"待命  0/{total_cnt}",
                fg=THEME["text_lo"]
            )

    def start_all(self):
        for p in self.panels:
            p.start_process()
        self.update_services_summary()

    def stop_all(self):
        running = [p for p in self.panels if p.is_running]
        if running:
            if not messagebox.askokcancel(
                "确认操作",
                f"{len(running)} 个服务将被终止，确认全部停止？",
                icon="warning"
            ):
                return
        for p in self.panels:
            p.stop_process()
        self.update_services_summary()

    def restart_all(self):
        for p in self.panels:
            p.restart_process()
        self.update_services_summary()

    def _build_proxy_actions(self, items: list[str]) -> list[tuple[str, Callable[[], None]]]:
        """构建代理端口芯片列表：运行时发指令给守候，未运行时直写注册表且不启动守候。"""
        return [
            (proxy_config.chip_label(p), lambda v=p: self.apply_proxy_chip(v))
            for p in items
        ]

    def apply_proxy_chip(self, proxy: str):
        """点击端口芯片设置系统代理。

        守候运行中交由脚本切换并持续守护；
        守候未运行时直接设置系统代理与合规例外列表，但不启动守候。
        """
        if self.panel_proxy.is_running:
            self.panel_proxy.send_input(proxy)
            return

        err, info = apply_system_proxy_registry(proxy)
        if err:
            self.panel_proxy.append_log(f"› 设置系统代理失败：{err}\n")
            return

        try:
            proxy_config.set_monitoring(True)
        except Exception:
            pass

        extra = (
            "，并纠正原例外列表 CIDR/分隔符异常"
            if (info.get("had_cidr") or info.get("had_comma"))
            else ""
        )
        self.panel_proxy.append_log(
            f"› 系统代理已设置为 {info['proxy']}（守候未运行，不持续守护；"
            f"已应用例外列表 {info['bypass_count']} 项{extra}）\n"
        )

    def open_proxy_config(self):
        """打开代理配置台（模态）：编辑快捷指令、脚本代理池与代理排除列表。"""
        ProxyConfigDialog(self, on_apply=self.apply_proxy_config)

    def clear_proxy(self):
        """清除系统代理。

        守候运行中交由脚本处理——脚本会把"关闭"当作目标状态，每 5s 校验一次，
        被其它程序重新开启时再次清除；服务未运行时由操控台直接重置注册表。
        """
        if self.panel_proxy.is_running:
            self.panel_proxy.send_input("off")
            return

        err = clear_system_proxy_registry()
        if err:
            self.panel_proxy.append_log(f"› 清除系统代理失败：{err}\n")
            return

        try:
            proxy_config.set_monitoring(False)
        except Exception:
            pass

        self.panel_proxy.append_log(
            "› 系统代理已清除（服务未运行，当前无持续校验；下次启动守候将保持关闭）\n"
        )

    def apply_proxy_config(self, cfg: dict):
        """配置写入后刷新芯片组；守候脚本在运行中则按新配置重启，否则若代理启用则同步例外列表。"""
        quick = cfg.get("quick_actions") or []
        pool = cfg.get("proxy_pool") or []
        bypass_items = [x for x in (cfg.get("bypass_list") or "").split(";") if x]

        self.panel_proxy.set_quick_actions(self._build_proxy_actions(quick))
        self.panel_proxy.append_log(
            f"› 代理配置已更新并持久化 · 快捷指令 {len(quick)} 项 / 代理池 {len(pool)} 项 / 排除列表 {len(bypass_items)} 项\n"
        )
        self.panel_proxy.append_log(
            f"› 配置文件: {cfg.get('path', proxy_config.config_path())}\n"
        )

        if self.panel_proxy.is_running:
            self.panel_proxy.append_log("› 守候脚本按新配置重启\n")
            self.panel_proxy.restart_process()
        else:
            err, info = sync_system_proxy_bypass_if_enabled()
            if err:
                self.panel_proxy.append_log(f"› 同步 Windows 排除列表失败：{err}\n")
            elif info and info.get("updated"):
                self.panel_proxy.append_log(
                    f"› 当前系统代理已启用，已同步更新 Windows 排除列表（{info['count']} 项）\n"
                )
            else:
                self.panel_proxy.append_log("› 下次启动守候脚本或点击端口设置时按新配置加载\n")

    def on_close(self):
        if any(p.is_running for p in self.panels):
            if not messagebox.askokcancel("确认退出", "后台服务正在持续运行中，是否全部终止并退出操控台？"):
                return
        for p in self.panels:
            p.shutdown()
        clean_lingering_script_processes()
        self.destroy()


def check_and_elevate_admin() -> bool:
    """当前进程是否继续打开界面。

    已是管理员，或 UAC 被拒绝 / 没拉起时返回 True。
    只有提权后的进程已经拉起时返回 False，调用方退出。
    """
    if os.name != "nt":
        return True
    try:
        if ctypes.windll.shell32.IsUserAnAdmin() != 0:
            return True
    except Exception:
        pass

    exe = sys.executable
    sibling_exists = False
    if exe.lower().endswith("python.exe"):
        sibling_exists = os.path.isfile(os.path.join(os.path.dirname(exe), "pythonw.exe"))
    exe, args = _windowless_launch(
        os.environ.get("PYW", ""),
        os.environ.get("PYW_ARGS", ""),
        exe,
        SCRIPT_DIR,
        sibling_exists,
    )
    params = subprocess.list2cmdline([*args, os.path.abspath(__file__)])
    try:
        shell = ctypes.windll.shell32.ShellExecuteW
        shell.restype = ctypes.c_void_p
        launched = shell(None, "runas", exe, params, SCRIPT_DIR, 1) or 0
    except Exception:
        return True
    if _elevation_launched(int(launched)):
        return False
    return True


def _self_check() -> None:
    dec = _PipeDecoder()
    raw = "中".encode()
    assert dec.decode(raw[:2]) == ""
    assert dec.decode(raw[2:]) == "中"

    dec = _PipeDecoder()
    assert dec.decode("中".encode("gbk")) == "中"
    assert dec.decode("文".encode()) == "文"

    dec = _PipeDecoder()
    assert dec.decode(b"\xe4\xb8") == ""
    assert dec.finish() == b"\xe4\xb8".decode("gbk")
    assert dec.decode("文".encode()) == "文"

    assert _elevation_launched(42) and _elevation_launched(33)
    assert not _elevation_launched(32)
    assert not _elevation_launched(5)
    assert not _elevation_launched(1223)
    assert not _elevation_launched(0)

    exe, args = _windowless_launch(
        r".venv\Scripts\pythonw.exe", "", r"C:\Python312\python.exe", r"C:\app", False
    )
    assert exe == os.path.abspath(r"C:\app\.venv\Scripts\pythonw.exe") and args == []
    exe, args = _windowless_launch("pyw.exe", "-3", r"C:\Python312\python.exe", r"C:\app", True)
    assert (exe, args) == ("pyw.exe", ["-3"])
    exe, args = _windowless_launch('"pyw.exe"', "-3", r"C:\Python312\python.exe", r"C:\app", False)
    assert (exe, args) == ("pyw.exe", ["-3"])
    exe, args = _windowless_launch("", "", r"C:\Python312\python.exe", r"C:\app", True)
    assert exe == r"C:\Python312\pythonw.exe" and args == []
    exe, args = _windowless_launch("", "", r"C:\Python312\python.exe", r"C:\app", False)
    assert exe == r"C:\Python312\python.exe" and args == []

    root = r"C:\Users\Administrator\Desktop"
    here = root + r"\chromedriver.exe"
    assert _should_stop_orphan_driver("chromedriver.exe", here, "", False, root)
    assert not _should_stop_orphan_driver("chromedriver.exe", here, "", True, root)
    assert not _should_stop_orphan_driver(
        "chromedriver.exe", r"C:\other\chromedriver.exe", r"C:\other\vpscodex.py", False, root
    )
    assert not _should_stop_orphan_driver(
        "python.exe", r"C:\other\python.exe", r'"C:\other\vpscodex.py"', False, root
    )
    assert not _should_stop_orphan_driver(
        "chrome.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        "vpscodex-chrome-9",
        False,
        root,
    )
    assert not _should_stop_orphan_driver(
        "chromedriver.exe", root + r"-extra\chromedriver.exe", "", False, root
    )
    quoted = '"' + root + r'\vendor\chromedriver.exe" --port=9'
    assert _should_stop_orphan_driver("chromedriver.exe", "", quoted, False, root)
    assert not _should_stop_orphan_driver(
        "chromedriver.exe", r"C:\other\chromedriver.exe", quoted, False, root
    )

    assert _parse_process_json("") == []
    assert _parse_process_json('{"ProcessId": 3}')[0]["ProcessId"] == 3
    assert len(_parse_process_json('[{"ProcessId": 1}, {"ProcessId": 2}]')) == 2

    root_tk = tk.Tk()
    root_tk.withdraw()
    widget = tk.Text(root_tk)
    try:
        _paint_terminal(widget, "", "hello")
        assert widget.get("1.0", "end-1c") == "hello"
        _paint_terminal(widget, "hello", "hello\nworld")
        assert widget.get("1.0", "end-1c") == "hello\nworld"
        _paint_terminal(widget, "hello\nworld", "hello\nthere")
        assert widget.get("1.0", "end-1c") == "hello\nthere"
        _paint_terminal(widget, "hello\nthere", "hello")
        assert widget.get("1.0", "end-1c") == "hello"
        _paint_terminal(widget, "hello", "")
        assert widget.get("1.0", "end-1c") == ""
        _paint_terminal(widget, "", "a\n\nb")
        assert widget.get("1.0", "end-1c") == "a\n\nb"
        _paint_terminal(widget, "a\n\nb", "a\nx\nb")
        assert widget.get("1.0", "end-1c") == "a\nx\nb"
    finally:
        root_tk.destroy()


def main():
    if not check_and_elevate_admin():
        sys.exit(0)

    set_app_user_model_id()
    clean_lingering_script_processes()

    app = FieldDeckApp()
    app.mainloop()


if __name__ == "__main__":
    main()
