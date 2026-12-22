#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一键生成「改作业.exe」并部署到 Windows 桌面（独立于附属集成工具，不碰 build.bat 与根目录 dist）。"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
ICON_PATH = HERE / 'grader.ico'
DIST_DIR = HERE / 'dist'
BUILD_TMP = HERE / 'build_tmp'


def make_icon(out_path: Path) -> None:
    """绘制高辨识度「书墨蓝底 + 纸页 + 朱砂红勾」多尺寸 ICO 图标。"""

    size = 256
    img = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # 圆角书墨蓝底板
    d.rounded_rectangle([(12, 12), (244, 244)], radius=48, fill=(30, 58, 95, 255))
    # 居中白色作业纸页
    d.rounded_rectangle([(52, 42), (204, 214)], radius=16, fill=(252, 251, 247, 255))
    # 淡灰横线模拟作业行
    for y in (82, 114, 146, 178):
        d.line([(74, y), (182, y)], fill=(216, 212, 202, 255), width=6)
    # 醒目朱砂红批改大勾
    check_pts = [(74, 134), (114, 174), (196, 86)]
    d.line(check_pts, fill=(220, 38, 38, 255), width=22, joint='curve')
    img.save(
        out_path,
        format='ICO',
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )


def main() -> int:
    make_icon(ICON_PATH)
    cmd = [
        sys.executable, '-m', 'PyInstaller',
        '--noconfirm',
        '--clean',
        '--onefile',
        '--noconsole',
        '--name', '改作业',
        '--icon', str(ICON_PATH),
        '--distpath', str(DIST_DIR),
        '--workpath', str(BUILD_TMP),
        '--specpath', str(BUILD_TMP),
        str(HERE / 'launcher.py'),
    ]
    subprocess.run(cmd, check=True)
    exe_src = DIST_DIR / '改作业.exe'
    if not exe_src.is_file():
        raise RuntimeError(f'打包产物不存在：{exe_src}')

    desktop = Path.home() / 'Desktop'
    desktop_dst = desktop / '改作业.exe'
    shutil.copy2(exe_src, desktop_dst)
    shutil.rmtree(BUILD_TMP, ignore_errors=True)
    print(f'OK: {desktop_dst} ({desktop_dst.stat().st_size / (1024 * 1024):.2f} MB)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
