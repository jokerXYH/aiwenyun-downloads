#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""桌面「改作业.exe」无黑框极速启动器（仅使用 Python 标准库）。

双击运行流程：
1. 探测本地 8765~8780 是否已有「改作业」工作台服务运行；若有则直接打开浏览器复用；
2. 否则静默拉起后台工作台服务 grading/workbench.py，等待服务就绪后自动打开默认浏览器；
3. 异常时通过 Windows 原生弹窗给出清晰中文提示。
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

DEFAULT_PROJECT_DIR = r'D:\小程序\爱问云'
DEFAULT_PYTHON_EXE = r'C:\Users\35954\AppData\Local\Programs\Python\Python312\pythonw.exe'
PORT_START = 18765
PORT_END = 18780
_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _msgbox(title: str, text: str, icon: int = 0x10) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(0, str(text), str(title), icon)
    except Exception:
        pass


def _is_port_open(port: int, timeout: float = 0.08) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        return s.connect_ex(('127.0.0.1', port)) == 0


def _check_health(port: int, timeout: float = 0.45) -> bool:
    if not _is_port_open(port):
        return False
    url = f'http://127.0.0.1:{port}/api/health'
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'GraderLauncher/1.0'})
        with _DIRECT_OPENER.open(req, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            data = json.loads(resp.read().decode('utf-8', 'replace'))
            return bool(data.get('ok') and data.get('app') == 'aiwenyun-grader-workbench')
    except Exception:
        return False


def _find_running_port(proj_dir: Path | None = None) -> int | None:
    # 优先读取状态文件里的端口，0.01s 命中
    if proj_dir is not None:
        pf = proj_dir / '.grading_work' / 'workbench.port'
        if pf.is_file():
            try:
                p = int(pf.read_text(encoding='utf-8').strip())
                if _check_health(p):
                    return p
            except Exception:
                pass
    for port in range(PORT_START, PORT_END + 1):
        if _check_health(port):
            return port
    return None


def _find_free_port() -> int:
    for port in range(PORT_START, PORT_END + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(('127.0.0.1', port))
                return port
            except OSError:
                continue
    return PORT_START


def _resolve_project_and_script() -> tuple[Path, Path]:
    candidates = [
        Path(DEFAULT_PROJECT_DIR),
        Path(sys.executable).resolve().parent,
        Path(sys.executable).resolve().parent.parent,
        Path(__file__).resolve().parent.parent,
    ]
    rel_scripts = [
        Path('grading') / 'workbench.py',
        Path('.agents') / 'skills' / 'aiwenyun-homework-grader' / 'scripts' / 'workbench.py',
        Path('scripts') / 'workbench.py',
    ]
    for p in candidates:
        for rel in rel_scripts:
            if (p / rel).is_file():
                return p, p / rel
    raise RuntimeError(f'未找到批改工作台脚本（预期路径：{DEFAULT_PROJECT_DIR}\\grading\\workbench.py）')


def _resolve_python_exe() -> str:
    candidates = [
        DEFAULT_PYTHON_EXE,
        DEFAULT_PYTHON_EXE.replace('pythonw.exe', 'python.exe'),
        shutil.which('pythonw') or '',
        shutil.which('python') or '',
    ]
    for c in candidates:
        if c and Path(c).is_file() and 'WindowsApps' not in c:
            return c
    for c in candidates:
        if c and Path(c).is_file():
            return c
    raise RuntimeError('未找到本机 Python 3 环境，请确认 Python 已正确安装')


def main() -> int:
    try:
        proj_dir, script = _resolve_project_and_script()
        # 1. 若本地工作台已在运行，直接打开浏览器复用，不重复起多进程
        running = _find_running_port(proj_dir)
        if running is not None:
            webbrowser.open(f'http://127.0.0.1:{running}/')
            return 0

        py_exe = _resolve_python_exe()
        port = _find_free_port()

        creation_flags = 0
        if sys.platform == 'win32':
            creation_flags = 0x08000000 | 0x00000008  # CREATE_NO_WINDOW | DETACHED_PROCESS

        log_dir = proj_dir / '.grading_work'
        log_dir.mkdir(parents=True, exist_ok=True)
        err_log = log_dir / 'workbench_launch.log'

        with err_log.open('wb') as lf:
            proc = subprocess.Popen(
                [py_exe, str(script), '--port', str(port), '--no-browser'],
                cwd=str(proj_dir),
                stdout=lf,
                stderr=lf,
                stdin=subprocess.DEVNULL,
                creationflags=creation_flags,
                close_fds=True,
            )

        # 2. 等待服务就绪（最多 10 秒）
        deadline = time.monotonic() + 10.0
        ready = False
        while time.monotonic() < deadline:
            if _check_health(port, timeout=0.45):
                ready = True
                break
            if proc.poll() is not None:
                break
            time.sleep(0.2)

        if not ready:
            detail = ''
            try:
                detail = err_log.read_text(encoding='utf-8', errors='replace')[-600:]
            except Exception:
                pass
            raise RuntimeError(f'工作台服务启动超时或提前退出（端口 {port}）。\n\n{detail}')

        webbrowser.open(f'http://127.0.0.1:{port}/')
        return 0
    except Exception as exc:
        _msgbox('改作业 启动失败', str(exc))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
