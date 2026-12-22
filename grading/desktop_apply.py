#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""爱问云桌面客户端（ai-yxt.exe）DPI 感知安全操控与回填工具。

针对实测桌面端特性设计：
1. 强制开启 Per-Monitor DPI Awareness，杜绝 150%/200% 高分屏下截图与点击坐标偏移；
2. 桌面端 Electron 关闭了 Windows UIA 辅助树，因此使用 PrintWindow 无遮挡截屏 + 窗口比例定位；
3. 内置安全护栏：
   - 操作前通过右下角蓝色「完成批改」按钮颜色校验确认确实在批改页面；
   - 默认不点击「完成批改」（--no-submit），需显式传入 --auto-submit 才执行最终提交；
   - 支持 --dry-run 只打印动作与坐标，不动鼠标键盘；
   - 中文评语走 Windows 剪贴板（CF_UNICODETEXT + Ctrl+V），稳定无输入法乱码。
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import sys
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

# 强制 Per-Monitor DPI 感知（必须在任何 GetWindowRect / SetCursorPos 之前）
if sys.platform == 'win32':
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

# 基于实测 1280x720 桌面客户端界面测得的控件中心比例（兼容窗口等比缩放）
UI_RATIOS: dict[str, tuple[float, float]] = {
    # 通用导航与入口
    'back': (0.0391, 0.0806),
    'annotate_open': (0.0516, 0.9458),
    'annotate_close': (0.0227, 0.0778),
    'prev_student': (0.6461, 0.9458),
    'next_student': (0.7109, 0.9458),
    # 批注模式左侧竖排工具栏
    'tool_undo': (0.0289, 0.2819),
    'tool_rotate': (0.0289, 0.3431),
    'tool_pen': (0.0289, 0.4042),
    'tool_text': (0.0289, 0.4639),
    'tool_eraser': (0.0289, 0.5250),
    'stamp_correct': (0.0289, 0.5861),
    'stamp_half': (0.0289, 0.6472),
    'stamp_wrong': (0.0289, 0.7083),
    'tool_tag': (0.0289, 0.7694),
    # 右侧评价栏
    'rating_努力': (0.7992, 0.3083),
    'rating_过关': (0.8531, 0.3083),
    'rating_不错': (0.9062, 0.3083),
    'rating_良好': (0.9602, 0.3083),
    'rating_优秀': (0.7992, 0.4056),
    'score_input': (0.8080, 0.5320),
    'comment_input': (0.8550, 0.6750),
    'checkbox_revision': (0.7844, 0.7580),
    'checkbox_auto_next': (0.7844, 0.8875),
    'submit_btn': (0.8766, 0.9389),
}

# 批注模式下中间图片可视区域比例（x1, y1, x2, y2）
CANVAS_BOX = (0.058, 0.130, 0.742, 0.960)


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ('biSize', wt.DWORD), ('biWidth', wt.LONG), ('biHeight', wt.LONG),
        ('biPlanes', wt.WORD), ('biBitCount', wt.WORD), ('biCompression', wt.DWORD),
        ('biSizeImage', wt.DWORD), ('biXPelsPerMeter', wt.LONG), ('biYPelsPerMeter', wt.LONG),
        ('biClrUsed', wt.DWORD), ('biClrImportant', wt.DWORD),
    ]


def find_aiwenyun_hwnd() -> int:
    user32 = ctypes.windll.user32
    hwnd = user32.FindWindowW('Chrome_WidgetWin_1', '爱问云')
    if hwnd:
        return int(hwnd)
    # 兜底遍历含「爱问云」标题的可见顶层窗口
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def _cb(hw: int, _lp: int) -> bool:
        if user32.IsWindowVisible(hw):
            n = user32.GetWindowTextLengthW(hw)
            if n > 0:
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hw, buf, n + 1)
                if '爱问云' in buf.value:
                    found.append(int(hw))
        return True

    user32.EnumWindows(_cb, 0)
    if not found:
        raise RuntimeError('未找到运行中的爱问云桌面客户端窗口，请先打开并登录爱问云桌面端')
    return found[0]


class _WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ('length', wt.UINT),
        ('flags', wt.UINT),
        ('showCmd', wt.UINT),
        ('ptMinPosition', wt.POINT),
        ('ptMaxPosition', wt.POINT),
        ('rcNormalPosition', wt.RECT),
    ]


def is_window_minimized(hwnd: int) -> bool:
    return bool(ctypes.windll.user32.IsIconic(hwnd))


def get_window_rect(hwnd: int) -> tuple[int, int, int, int]:
    user32 = ctypes.windll.user32
    if user32.IsIconic(hwnd):
        wp = _WINDOWPLACEMENT()
        wp.length = ctypes.sizeof(_WINDOWPLACEMENT)
        if user32.GetWindowPlacement(hwnd, ctypes.byref(wp)):
            r = wp.rcNormalPosition
            return r.left, r.top, r.right, r.bottom
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def focus_window(hwnd: int) -> None:
    user32 = ctypes.windll.user32
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)
    user32.SwitchToThisWindow(hwnd, True)
    time.sleep(0.35)


def capture_window(hwnd: int) -> Image.Image:
    """使用 PrintWindow(PW_RENDERFULLCONTENT) 截取窗口，不受其它窗口遮挡影响。"""

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    left, top, right, bottom = get_window_rect(hwnd)
    w, h = right - left, bottom - top
    if w <= 10 or h <= 10:
        raise RuntimeError(f'爱问云窗口尺寸异常: {(w, h)}（可能处于最小化状态）')
    hdc_win = user32.GetWindowDC(hwnd)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_win)
    hbmp = gdi32.CreateCompatibleBitmap(hdc_win, w, h)
    gdi32.SelectObject(hdc_mem, hbmp)
    try:
        user32.PrintWindow(hwnd, hdc_mem, 2)
        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf, ctypes.byref(bmi), 0)
        return Image.frombuffer('RGB', (w, h), buf, 'raw', 'BGRX', 0, 1).copy()
    finally:
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(hwnd, hdc_win)


def _is_grading_screen(img: Image.Image) -> bool:
    """检查右下角是否存在爱问云蓝色「完成批改」按钮，防止在错误页面误点。"""

    arr = np.asarray(img.convert('RGB'))
    h, w = arr.shape[:2]
    rx, ry = UI_RATIOS['submit_btn']
    cx, cy = int(w * rx), int(h * ry)
    patch = arr[max(0, cy - 12):min(h, cy + 12), max(0, cx - 30):min(w, cx + 30)]
    if patch.size == 0:
        return False
    r, g, b = float(patch[:, :, 0].mean()), float(patch[:, :, 1].mean()), float(patch[:, :, 2].mean())
    # 实测「完成批改」蓝按钮约 RGB(68, 120, 236)
    return bool((b > 180) and (b - r > 90) and (g < 175))


def _is_annotate_mode(img: Image.Image) -> bool:
    """检查左侧批注工具栏是否处于展开状态（检测画笔/印章图标区域存在深色像素）。"""

    arr = np.asarray(img.convert('RGB'))
    h, w = arr.shape[:2]
    x1, x2 = int(w * 0.015), int(w * 0.045)
    y1, y2 = int(h * 0.55), int(h * 0.74)
    strip = arr[y1:y2, x1:x2]
    if strip.size == 0:
        return False
    gray = strip.mean(axis=2)
    dark_ratio = float((gray < 180).mean())
    return bool(dark_ratio > 0.015)


def _is_checkbox_checked(img: Image.Image, ratio_key: str) -> bool:
    """检测指定复选框是否为蓝底勾选状态。"""

    arr = np.asarray(img.convert('RGB'))
    h, w = arr.shape[:2]
    rx, ry = UI_RATIOS[ratio_key]
    cx, cy = int(w * rx), int(h * ry)
    patch = arr[max(0, cy - 8):min(h, cy + 8), max(0, cx - 8):min(w, cx + 8)]
    if patch.size == 0:
        return False
    blue_pixels = (patch[:, :, 2] > 180) & (patch[:, :, 0] < 110)
    return bool(float(blue_pixels.mean()) > 0.20)


def _to_screen_xy(rect: tuple[int, int, int, int], rx: float, ry: float) -> tuple[int, int]:
    l, t, r, b = rect
    return l + int((r - l) * rx), t + int((b - t) * ry)


def _click_xy(x: int, y: int, delay: float = 0.25) -> None:
    user32 = ctypes.windll.user32
    user32.SetCursorPos(x, y)
    time.sleep(0.06)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.04)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    time.sleep(delay)


def _scroll_xy(x: int, y: int, clicks: int, delay: float = 0.25) -> None:
    user32 = ctypes.windll.user32
    user32.SetCursorPos(x, y)
    time.sleep(0.05)
    step = 120 if clicks > 0 else -120
    for _ in range(abs(clicks)):
        user32.mouse_event(0x0800, 0, 0, step, 0)
        time.sleep(0.025)
    time.sleep(delay)


def _set_clipboard_text(text: str) -> None:
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    CF_UNICODETEXT = 13
    GMEM_MOVEABLE = 0x0002
    data = (text + '\x00').encode('utf-16-le')
    user32.OpenClipboard(0)
    try:
        user32.EmptyClipboard()
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        ptr = kernel32.GlobalLock(hmem)
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(hmem)
        user32.SetClipboardData(CF_UNICODETEXT, hmem)
    finally:
        user32.CloseClipboard()


def _send_ctrl_key(vk_code: int) -> None:
    user32 = ctypes.windll.user32
    VK_CONTROL = 0x11
    KEYEVENTF_KEYUP = 0x0002
    user32.keybd_event(VK_CONTROL, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(vk_code, 0, 0, 0)
    time.sleep(0.03)
    user32.keybd_event(vk_code, 0, KEYEVENTF_KEYUP, 0)
    time.sleep(0.03)
    user32.keybd_event(VK_CONTROL, 0, KEYEVENTF_KEYUP, 0)
    time.sleep(0.12)


def _paste_text(x: int, y: int, text: str, delay: float = 0.25) -> None:
    _set_clipboard_text(text)
    _click_xy(x, y, delay=0.12)
    _send_ctrl_key(ord('A'))
    _send_ctrl_key(ord('V'))
    time.sleep(delay)


def _add_grid(img: Image.Image) -> Image.Image:
    im = img.convert('RGBA')
    ov = Image.new('RGBA', im.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(ov)
    w, h = im.size
    font = ImageFont.load_default()
    for p in range(10, 100, 10):
        x, y = int(w * p / 100), int(h * p / 100)
        draw.line([(x, 0), (x, h)], fill=(0, 150, 220, 75), width=1)
        draw.line([(0, y), (w, y)], fill=(0, 150, 220, 75), width=1)
        draw.text((x + 2, 3), f'{p}%', fill=(0, 90, 170, 210), font=font)
        draw.text((3, y + 2), f'{p}%', fill=(0, 90, 170, 210), font=font)
    return Image.alpha_composite(im, ov).convert('RGB')


# ---------------------------------------------------------------- 子命令

def cmd_status(_args: argparse.Namespace) -> int:
    hwnd = find_aiwenyun_hwnd()
    minimized = is_window_minimized(hwnd)
    rect = get_window_rect(hwnd)
    img = None if minimized else capture_window(hwnd)
    info = {
        'hwnd': hwnd,
        'minimized': minimized,
        'rect': list(rect),
        'size': [rect[2] - rect[0], rect[3] - rect[1]],
        'is_grading_screen': _is_grading_screen(img) if img is not None else False,
        'is_annotate_mode': _is_annotate_mode(img) if img is not None else False,
    }
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


def cmd_snap(args: argparse.Namespace) -> int:
    hwnd = find_aiwenyun_hwnd()
    if args.focus:
        focus_window(hwnd)
    img = capture_window(hwnd)
    if args.max_edge and max(img.size) > args.max_edge:
        s = args.max_edge / float(max(img.size))
        img = img.resize((int(img.width * s), int(img.height * s)), Image.LANCZOS)
    if args.grid:
        img = _add_grid(img)
    out = Path(args.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out)
    print(json.dumps({
        'saved': str(out),
        'size': list(img.size),
        'is_grading_screen': _is_grading_screen(img),
        'is_annotate_mode': _is_annotate_mode(img),
    }, ensure_ascii=False))
    return 0


def cmd_click(args: argparse.Namespace) -> int:
    hwnd = find_aiwenyun_hwnd()
    focus_window(hwnd)
    rect = get_window_rect(hwnd)
    x, y = _to_screen_xy(rect, args.rx, args.ry)
    if args.dry_run:
        print(json.dumps({'dry_run': True, 'action': 'click', 'screen_xy': [x, y]}))
        return 0
    _click_xy(x, y, delay=args.delay)
    print(json.dumps({'clicked': [x, y]}))
    return 0


def cmd_scroll(args: argparse.Namespace) -> int:
    hwnd = find_aiwenyun_hwnd()
    focus_window(hwnd)
    rect = get_window_rect(hwnd)
    x, y = _to_screen_xy(rect, args.rx, args.ry)
    if args.dry_run:
        print(json.dumps({'dry_run': True, 'action': 'scroll', 'screen_xy': [x, y], 'clicks': args.clicks}))
        return 0
    _scroll_xy(x, y, args.clicks, delay=args.delay)
    print(json.dumps({'scrolled': args.clicks, 'at': [x, y]}))
    return 0


def cmd_review_step(args: argparse.Namespace) -> int:
    ref = Image.open(args.ref).convert('RGB')
    hwnd = find_aiwenyun_hwnd()
    focus_window(hwnd)
    rect = get_window_rect(hwnd)
    user = ctypes.windll.user32

    def guard():
        if user.GetForegroundWindow() != hwnd or get_window_rect(hwnd) != rect:
            raise RuntimeError('窗口已切换或移动，请重新截图')

    def snap():
        guard()
        img = capture_window(hwnd)
        if ref.size != (1280, 720) or int(img.height * 1280 / img.width) != 720 or not _is_annotate_mode(img):
            raise RuntimeError('仅适用于实测的 1280×720 比例批注页，请检查截图')
        return img.resize(ref.size, Image.LANCZOS).convert('RGB')

    def click(x, y):
        guard()
        _click_xy(*_to_screen_xy(rect, x / 1280, y / 720), delay=0.16)

    def name(img):
        strip = np.asarray(img.convert('L'))[35:68, 455:700]
        rows = np.flatnonzero((strip < 125).any(axis=1))
        if not len(rows):
            raise RuntimeError('未检测到学生姓名')
        return strip[rows[0]:rows[0]+14].astype(int)

    def check(img, stamp=None, old=None):
        checks = [('姓名', np.max(np.abs(name(img) - name(ref))) <= 3)]
        for label, box in [('画布', (105, 115, 780, 680)), ('评分和评语', (985, 300, 1250, 515)), ('菜单', (940, 532, 1130, 570))]:
            if stamp and label == '评分和评语':
                box = (985, 350, 1250, 515)
            before, after = ref.crop(box), img.crop(box)
            if stamp and label == '画布':
                for x, y in ([stamp, old] if old else [stamp]):
                    for crop in (before, after):
                        crop.paste(0, (x-105-34, y-115-45, x-105+42, y-115+41))
            checks.append((label, before.tobytes() == after.tobytes()))
        for label, ok in checks:
            if not ok:
                img.save(Path(args.out).with_suffix('.blocked.png'))
                raise RuntimeError(f'{label}变化，已保留拦截截图，请复核后继续')

    img = snap()
    check(img)
    gray = np.asarray(ref.convert('L'))
    menu = (gray[539:560, 940:1090] < 150).sum() > 480
    prefix = (gray[393:410, 1004:1155] < 150).sum() > 480
    if menu != args.prefix or (args.prefix or args.quick) and prefix:
        raise RuntimeError('快捷菜单或评语状态异常，请重新核对')
    if args.note and not args.append:
        raise ValueError('分行提示需与 --append 一起使用')
    if args.line:
        if any(not (118 <= x < x2 <= 755 and 130 <= y <= 660 and 130 <= y2 <= 660)
               for x, y, x2, y2 in args.line):
            raise ValueError('请从左向右标注画布内部的错处')
        def pen_active(img):
            rgb = np.asarray(img.crop((24, 279, 53, 303)), dtype=int)
            return (rgb[:, :, 2] - rgb[:, :, 0] > 100).sum() > 18
        if not pen_active(ref):
            click(38, 291)
        img = snap()
        check(img)
        for x, y, x2, y2 in args.line:
            if not pen_active(img):
                raise RuntimeError('请先选中红笔')
            user.SetCursorPos(*_to_screen_xy(rect, x / 1280, y / 720))
            time.sleep(0.12)
            guard()
            user.mouse_event(2, 0, 0, 0, 0)
            try:
                for i in range(1, 25):
                    guard()
                    user.SetCursorPos(*_to_screen_xy(rect, (x + (x2-x)*i/24) / 1280, (y + (y2-y)*i/24) / 720))
                    time.sleep(0.012)
            finally:
                user.mouse_event(4, 0, 0, 0, 0)
            time.sleep(0.6)
            img = snap()
            for box in [(455, 35, 700, 55), (105, 115, 780, min(y, y2)-8), (105, max(y, y2)+8, 780, 680)]:
                if img.crop(box).tobytes() != ref.crop(box).tobytes():
                    raise RuntimeError('画面变化，请核对已画红线')
            ref = img
    elif args.mark:
        tools = {'correct': 422, 'half': 466, 'wrong': 510}
        marks = [(tools[k], int(x), int(y)) for k, x, y in args.mark]
        if any(not (118 <= x <= 755 and 130 <= y <= 660) for _, x, y in marks):
            raise ValueError('请先滚动使落点位于画布内部')
        def selected(img, ty):
            rgb = np.asarray(img.crop((24, ty-12, 53, ty+12)), dtype=int)
            return (rgb[:, :, 2] - rgb[:, :, 0] > 100).sum() >= 18
        def red(img, x, y):
            rgb = np.asarray(img.crop((x-15, y-15, x+28, y+28)), dtype=int)
            return ((rgb[:,:,0] > 205) & (rgb[:,:,1] < 105)).sum()
        previous = None
        for ty, x, y in marks:
            if not selected(img, ty):
                click(38, ty)
                img = snap()
                check(img, previous)
                if not selected(img, ty):
                    raise RuntimeError('印章工具未选中')
            ref = img
            if red(ref, x, y) > 65:
                raise RuntimeError('落点已有红色标记，请检查是否重复')
            click(x, y)
            img = snap()
            if red(img, x, y) < 80:
                time.sleep(0.3)
                img = snap()
            if red(img, x, y) < 80:
                img.save(args.out)
                raise RuntimeError('未确认新印章，请复核截图，勿直接重试')
            check(img, (x, y), previous)
            previous = (x, y)
            ref = img
    elif args.quick:
        click(1200, 508)
    elif args.prefix:
        click(1045, 550)
    else:
        if args.append and min(args.append) < 1:
            raise ValueError('题号必须是正整数')
        if not prefix or gray[394:411, 1156:1247].min() < 180:
            raise RuntimeError('请核对快捷评语是否已填入且没有题号')
        click(1190, 402)
        digits = ' '.join(map(str, sorted(set(args.append or []))))
        for vk in [35, *map(ord, digits)]:
            guard()
            user.keybd_event(vk, 0, 0, 0)
            user.keybd_event(vk, 0, 2, 0)
            time.sleep(0.06)
        if args.all_correct or args.note:
            guard()
            class UnicodeInput(ctypes.Structure):
                _fields_ = [('vk', wt.WORD), ('scan', wt.WORD),
                            ('flags', wt.DWORD), ('time', wt.DWORD), ('extra', ctypes.c_size_t)]
            class Payload(ctypes.Union):
                _fields_ = [('key', UnicodeInput), ('mouse', wt.DWORD * (8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6))]
            class Input(ctypes.Structure):
                _fields_ = [('type', wt.DWORD), ('data', Payload)]
            for line in args.note or ['无']:
                guard()
                if args.note:
                    user.keybd_event(16, 0, 0, 0)
                    user.keybd_event(13, 0, 0, 0)
                    user.keybd_event(13, 0, 2, 0)
                    user.keybd_event(16, 0, 2, 0)
                    time.sleep(0.08)
                units = memoryview(line.encode('utf-16-le')).cast('H')
                events = (Input * (2 * len(units)))()
                for i, code in enumerate(units):
                    for j in range(2):
                        event = events[2*i+j]
                        event.type = 1
                        event.data.key.scan, event.data.key.flags = code, 4+2*j
                guard()
                if user.SendInput(len(events), events, ctypes.sizeof(Input)) != len(events):
                    raise RuntimeError('输入不完整，请核对评语')
                time.sleep(0.15)
    time.sleep(0.2)
    snap().save(args.out)
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    plan = json.loads(Path(args.plan).read_text(encoding='utf-8'))
    students = plan.get('students') or []
    kw = (args.student or '').strip()
    target = None
    if kw:
        for s in students:
            if kw in str(s.get('studentName') or '') or kw == str(s.get('studentId') or ''):
                target = s
                break
    elif students:
        target = next((s for s in students if not s.get('skip')), None)
    if not target:
        raise RuntimeError(f'未在批改计划中找到目标学生（过滤条件：{kw or "首个未跳过学生"}）')
    if target.get('skip') and not args.force:
        print(json.dumps({'skipped': target.get('studentName'), 'reason': 'plan.skip=true'}, ensure_ascii=False))
        return 0

    hwnd = find_aiwenyun_hwnd()
    if not args.dry_run:
        focus_window(hwnd)
    minimized = is_window_minimized(hwnd)
    rect = get_window_rect(hwnd)
    img = None if minimized else capture_window(hwnd)
    if not args.dry_run and (img is None or not _is_grading_screen(img)):
        raise RuntimeError('当前爱问云窗口未停留在学生批改页面（未检测到右下角「完成批改」按钮），已中止操作以防误点')

    actions: list[dict[str, Any]] = []
    delay = args.step_delay

    def do_click(label: str, rx: float, ry: float, wait: float | None = None) -> None:
        sx, sy = _to_screen_xy(rect, rx, ry)
        actions.append({'action': 'click', 'label': label, 'ratio': [round(rx, 4), round(ry, 4)], 'xy': [sx, sy]})
        if not args.dry_run:
            _click_xy(sx, sy, delay=delay if wait is None else wait)

    def do_paste(label: str, rx: float, ry: float, text: str) -> None:
        sx, sy = _to_screen_xy(rect, rx, ry)
        actions.append({'action': 'paste', 'label': label, 'xy': [sx, sy], 'text': text})
        if not args.dry_run:
            _paste_text(sx, sy, text, delay=delay)

    # 1. 可选印章（仅当显式开启 --with-stamps 且存在当前页印章）
    stamps = target.get('stamps') or []
    if args.with_stamps and stamps:
        if img is not None and not _is_annotate_mode(img):
            do_click('enter_annotate', *UI_RATIOS['annotate_open'], wait=1.0)
        # 按印章类型分组，减少切换工具栏次数
        cur_tool = ''
        cx1, cy1, cx2, cy2 = CANVAS_BOX
        for st in stamps:
            if int(st.get('page', 1)) != int(args.stamp_page):
                continue
            kind = str(st.get('mark') or st.get('verdict') or 'wrong').lower()
            tool_key = (
                'stamp_correct' if kind in ('correct', 'right', 'ok')
                else 'stamp_half' if kind in ('half', 'partial')
                else 'stamp_wrong'
            )
            if tool_key != cur_tool:
                do_click(tool_key, *UI_RATIOS[tool_key], wait=0.2)
                cur_tool = tool_key
            px = cx1 + (cx2 - cx1) * (float(st.get('x_pct', 50)) / 100.0)
            py = cy1 + (cy2 - cy1) * (float(st.get('y_pct', 50)) / 100.0)
            do_click(f'stamp_Q{st.get("qid","")}_{kind}', px, py, wait=0.22)

    # 2. 评优徽章
    rating = str(target.get('rating') or '').strip()
    rating_key = f'rating_{rating}'
    if rating_key in UI_RATIOS:
        do_click(rating_key, *UI_RATIOS[rating_key])

    # 3. 评分（0~100）
    score = target.get('score')
    if score is not None and str(score) != '':
        do_paste('score_input', *UI_RATIOS['score_input'], str(int(round(float(score)))))

    # 4. 评语（通过剪贴板安全粘贴中文）
    comment = str(target.get('comment') or '').strip()
    if comment:
        do_paste('comment_input', *UI_RATIOS['comment_input'], comment)

    # 5. 需要订正复选框（按当前像素状态按需切换）
    want_rev = bool(target.get('needs_revision', False))
    cur_rev = _is_checkbox_checked(img, 'checkbox_revision') if img is not None else False
    if want_rev != cur_rev:
        do_click('toggle_needs_revision', *UI_RATIOS['checkbox_revision'])

    # 6. 最终提交（默认关闭，只有显式传入 --auto-submit 才点「完成批改」）
    submitted = False
    if args.auto_submit:
        do_click('submit_complete', *UI_RATIOS['submit_btn'], wait=1.0)
        submitted = True

    print(json.dumps({
        'student': target.get('studentName'),
        'dry_run': args.dry_run,
        'submitted': submitted,
        'actions_count': len(actions),
        'actions': actions,
    }, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description='爱问云桌面端（ai-yxt.exe）DPI 感知操控与安全回填')
    sub = p.add_subparsers(dest='cmd', required=True)

    p_st = sub.add_parser('status', help='检测爱问云窗口状态及当前是否在批改页')
    p_st.set_defaults(func=cmd_status)

    step = sub.add_parser('review-step', help='按已核对的批注截图操作一次并截图，不提交')
    step.add_argument('--ref', required=True)
    step.add_argument('--out', required=True)
    op = step.add_mutually_exclusive_group(required=True)
    op.add_argument('--mark', nargs=3, action='append', metavar=('KIND', 'X', 'Y'))
    op.add_argument('--quick', action='store_true')
    op.add_argument('--prefix', action='store_true')
    op.add_argument('--append', nargs='+', type=int)
    op.add_argument('--all-correct', action='store_true')
    op.add_argument('--line', nargs=4, action='append', type=int, metavar=('X', 'Y', 'X2', 'Y2'))
    step.add_argument('--note', action='append', help='追加一行老师提示，可重复')
    step.set_defaults(func=cmd_review_step)

    p_sn = sub.add_parser('snap', help='截取爱问云桌面窗口（支持低分辨率+网格省 Token）')
    p_sn.add_argument('--out', required=True, help='输出 PNG/JPG 路径')
    p_sn.add_argument('--max-edge', type=int, default=1280, help='导出最大边长（默认 1280）')
    p_sn.add_argument('--grid', action='store_true', help='叠加 10% 坐标参考网格')
    p_sn.add_argument('--focus', action='store_true', help='截屏前激活窗口到前台')
    p_sn.set_defaults(func=cmd_snap)

    p_ck = sub.add_parser('click', help='按窗口比例坐标点击（自动适配 DPI）')
    p_ck.add_argument('--rx', type=float, required=True, help='横向比例 0.0~1.0')
    p_ck.add_argument('--ry', type=float, required=True, help='纵向比例 0.0~1.0')
    p_ck.add_argument('--delay', type=float, default=0.3)
    p_ck.add_argument('--dry-run', action='store_true')
    p_ck.set_defaults(func=cmd_click)

    p_sc = sub.add_parser('scroll', help='在窗口指定比例位置滚动鼠标滚轮')
    p_sc.add_argument('--rx', type=float, default=0.40)
    p_sc.add_argument('--ry', type=float, default=0.50)
    p_sc.add_argument('--clicks', type=int, required=True, help='负数向下滚，正数向上滚')
    p_sc.add_argument('--delay', type=float, default=0.3)
    p_sc.add_argument('--dry-run', action='store_true')
    p_sc.set_defaults(func=cmd_scroll)

    p_ap = sub.add_parser('apply', help='按 grading_plan.json 回填当前正在批改的学生（默认不点提交）')
    p_ap.add_argument('--plan', required=True, help='grading_plan.json 或 confirmed_plan.json')
    p_ap.add_argument('--student', default='', help='指定学生姓名或学号（默认取计划中首个未跳过项）')
    p_ap.add_argument('--with-stamps', action='store_true', help='同时在批注画布盖红勾/半对/红叉印章')
    p_ap.add_argument('--stamp-page', type=int, default=1, help='本次盖章对应页码（默认第 1 页）')
    p_ap.add_argument('--auto-submit', action='store_true', help='填完后自动点击「完成批改」（默认不自动提交）')
    p_ap.add_argument('--force', action='store_true', help='强制处理 skip=true 的学生')
    p_ap.add_argument('--dry-run', action='store_true', help='演练模式：只打印动作坐标，不动鼠标键盘')
    p_ap.add_argument('--step-delay', type=float, default=0.28, help='每步操作间隔秒数')
    p_ap.set_defaults(func=cmd_apply)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == '__main__':
    raise SystemExit(main())
