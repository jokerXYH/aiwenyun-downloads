#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""零 Token 生成爱问云结构化批注草稿（info.plist / info.plist.gz / rcmds 红笔图 / 算分 / 快捷评语）。

基于桌面客户端实测协议实现：
- MARKING (206): [0, 206, id, img_cmd_id, mark_type(0对/1错/2半对), [x_plaso, y_plaso], [0, 0]]
  其中逻辑坐标系宽度恒为 500.0，左上角偏移 -10.0：
    x_plaso = x_px / img_w * 500.0 - 10.0
    y_plaso = y_px / img_w * 500.0 - 10.0
- UPDATEIMG (207): [0, 207, img_cmd_id, 0, [fname, fname], [0, 0], [0, 0]]
  当页面包含红笔划线（underline/circle/box/polyline）或旋转/镜像时，将结果烘焙进 rcmds/<fname>。
- COUNT (301): [0, 301, correct_num, wrong_num, half_num]
- GRADE (300): [0, 300, grade_str]（默认 "-"，可选 优秀/良好/不错/过关/努力）
- 官方自动算分公式（与 JS Math.round 一致）：
    score = floor(((correct + 0.5 * half) / total) * 100 + 0.5)

全程 100% 本地只读，不向爱问云上传或提交任何数据；所有独立草稿落盘在
.grading_work/<zuoyeId>/drafts/<学生>/，避免爱问云切换学生时丢失评分与评语。
"""

from __future__ import annotations

import argparse
import precision
import copy
import gzip
import json
import math
import re
import sys
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

PLASO_LOGICAL_WIDTH = 500.0
PLASO_STAMP_OFFSET = 10.0
# 与客户端实测红笔颜色 rgba(251, 40, 2, 1) 一致（BGR 格式）
PEN_COLOR_BGR = (2, 40, 251)
PEN_COLOR_RGB = (251, 40, 2)

MARK_TYPE_MAP = {
    '0': 0, 'correct': 0, 'right': 0, 'ok': 0, 'check': 0, 'tick': 0,
    '1': 1, 'wrong': 1, 'error': 1, 'cross': 1, 'x': 1,
    '2': 2, 'half': 2, 'partial': 2, 'half_right': 2, 'half_correct': 2,
}

VALID_GRADES = {'-', '努力', '过关', '不错', '良好', '优秀'}


def calc_official_score(correct: int, wrong: int, half: int) -> int:
    """爱问云官方算分公式（四舍五入，与客户端 JS Math.round 完全一致）。"""

    total = correct + wrong + half
    if total <= 0:
        return -1
    return int(math.floor(((correct + 0.5 * half) / float(total)) * 100.0 + 0.5))


def parse_mark_type(value: Any) -> int:
    key = str(value if value is not None else 'wrong').strip().lower()
    if key in MARK_TYPE_MAP:
        return MARK_TYPE_MAP[key]
    raise ValueError(f'无法识别的印章类型：{value!r}（支持 0/1/2 或 correct/wrong/half）')


def extract_major_qid(qid: str) -> str:
    """将小问题号（如 4(1)、4（2）、4-1、Q4(1)）归并为大题号（如 4）。"""

    s = str(qid or '').strip()
    if not s:
        return ''
    s = re.sub(r'^[Qq第]\s*', '', s)
    m = re.match(r'^(\d+)', s)
    if m:
        return m.group(1)
    # 非数字开头的题号（如 拓展1 / 一(1)），截断括号子问
    return re.split(r'[\(（\-_.]', s, maxsplit=1)[0].strip() or s


def format_comment_lines(text: str) -> str:
    """将多题挤在同一行的评语自动整理为「每道题独占一行」，提升阅读舒适度。"""

    raw = str(text or '').replace('\r\n', '\n').replace('\r', '\n').strip()
    if not raw:
        return ''
    # 把同一行里「；第X题」「。第X题」「;第X题」拆分为独立换行，同时规范「第X题」后用中文冒号
    out_lines: list[str] = []
    for line in raw.split('\n'):
        s = line.strip()
        if not s:
            continue
        # 仅在句末标点后紧跟「第X题」时切分换行，保留行内正常分号
        parts = re.split(r'[;；。]\s*(?=第\s*\d+\s*题)', s)
        for p in parts:
            p = p.strip()
            if not p:
                continue
            # 统一「第X题：」格式（若后面紧跟非冒号字符，自动补中文冒号）
            p = re.sub(r'^(第\s*\d+\s*题)\s*[:：]?\s*', r'\1：', p)
            out_lines.append(p)
    return '\n'.join(out_lines)


def compose_comment(
    raw_comment: str,
    questions: list[dict[str, Any]],
    stamps: list[dict[str, Any]],
    quick_prefix: str,
    *,
    major_qid_only: bool = True,
) -> str:
    """按教师快捷评语前缀自动拼接错题题号（含半对，默认归并大题号）并按题换行输出。"""

    base = format_comment_lines(raw_comment)
    prefix = (quick_prefix or '').strip()
    if not prefix:
        return base
    # 兼容老师手动微调了中英文冒号，防止重复拼前缀
    prefix_core = prefix.rstrip('：:')
    if base.startswith(prefix) or (prefix_core and base.startswith(prefix_core)):
        lines = base.split('\n', 1)
        if len(lines) == 2:
            return f'{lines[0].strip()}\n{format_comment_lines(lines[1])}'
        return lines[0].strip()

    # 收集错题与半对题号（优先从 questions 取，兜底从 stamps 取；半对 half 必须计入）
    wrong_qids: list[str] = []
    seen: set[str] = set()

    def _add_qid(raw_qid: str) -> None:
        q = extract_major_qid(raw_qid) if major_qid_only else str(raw_qid or '').strip()
        if q and q not in seen:
            seen.add(q)
            wrong_qids.append(q)

    for q in questions or []:
        verdict = str(q.get('verdict') or '').strip().lower()
        qid = str(q.get('qid') or '').strip()
        if qid and verdict in ('wrong', 'half', 'partial', 'error', '1', '2'):
            _add_qid(qid)
    if not wrong_qids:
        for st in stamps or []:
            try:
                mt = parse_mark_type(st.get('mark') if 'mark' in st else st.get('verdict'))
            except ValueError:
                continue
            qid = str(st.get('qid') or '').strip()
            if qid and mt in (1, 2):
                _add_qid(qid)

    head = prefix + (' '.join(wrong_qids) if wrong_qids else '无')
    if not base:
        return head
    return f'{head}\n{base}'


def _inv_rotate_bound_point(
    x_rot: float,
    y_rot: float,
    src_w: int,
    src_h: int,
    angle_deg: float,
) -> tuple[float, float]:
    """将 _rotate_bound(bgr, angle_deg) 后的像素坐标精确反算回旋转前像素坐标。"""

    if abs(angle_deg) < 0.8:
        return x_rot, y_rot
    cx, cy = src_w / 2.0, src_h / 2.0
    mat = cv2.getRotationMatrix2D((cx, cy), angle_deg, 1.0)
    cos_v = abs(mat[0, 0])
    sin_v = abs(mat[0, 1])
    nw = int(src_h * sin_v + src_w * cos_v)
    nh = int(src_h * cos_v + src_w * sin_v)
    mat[0, 2] += (nw / 2.0) - cx
    mat[1, 2] += (nh / 2.0) - cy
    inv_mat = cv2.invertAffineTransform(mat)
    px = float(inv_mat[0, 0] * x_rot + inv_mat[0, 1] * y_rot + inv_mat[0, 2])
    py = float(inv_mat[1, 0] * x_rot + inv_mat[1, 1] * y_rot + inv_mat[1, 2])
    return max(0.0, min(float(src_w), px)), max(0.0, min(float(src_h), py))


def _inv_rot90_point(
    x: float,
    y: float,
    pre_w: int,
    pre_h: int,
    rot_deg: int,
) -> tuple[float, float]:
    """将顺时针 90/180/270 度旋转后的像素点反算回旋转前坐标。"""

    deg = int(rot_deg) % 360
    if deg == 90:
        # 正向: (x', y') = (pre_h - y, x)
        return y, pre_h - x
    if deg == 180:
        return pre_w - x, pre_h - y
    if deg == 270:
        # 正向: (x', y') = (y, pre_w - x)
        return pre_w - y, x
    return x, y


def _prepped_pct_to_raw_px(
    x_pct: float,
    y_pct: float,
    page_meta: dict[str, Any],
    orig_w: int,
    orig_h: int,
    coord_space: str = 'prepped',
) -> tuple[float, float]:
    """将审阅图百分比坐标严格逆变换回原始高清图（未旋转前）的像素坐标。

    正向顺序：orig -> crop_box -> template_match.rotate_deg -> deskew(_rotate_bound) -> resize
    逆向顺序：pct -> post_deskew px -> 逆 deskew -> 逆 template_match -> 逆 crop_box -> orig px
    """

    xp = max(0.0, min(100.0, float(x_pct))) / 100.0
    yp = max(0.0, min(100.0, float(y_pct))) / 100.0
    if coord_space == 'raw':
        return xp * orig_w, yp * orig_h

    # 1. 计算各阶段尺寸（兼容旧版 manifest 无 post_*_size 字段的情况）
    crop_box = page_meta.get('crop_box') if page_meta.get('cropped') else None
    if isinstance(crop_box, list) and len(crop_box) == 4:
        x1, y1, x2, y2 = [float(v) for v in crop_box]
        crop_w, crop_h = max(1, int(round(x2 - x1))), max(1, int(round(y2 - y1)))
    else:
        x1, y1 = 0.0, 0.0
        crop_w, crop_h = orig_w, orig_h

    if isinstance(page_meta.get('post_crop_size'), list) and len(page_meta['post_crop_size']) == 2:
        crop_w, crop_h = int(page_meta['post_crop_size'][0]), int(page_meta['post_crop_size'][1])

    tpl_rot = int((page_meta.get('template_match') or {}).get('rotate_deg') or 0) % 360
    if isinstance(page_meta.get('post_rot_size'), list) and len(page_meta['post_rot_size']) == 2:
        rot_w, rot_h = int(page_meta['post_rot_size'][0]), int(page_meta['post_rot_size'][1])
    elif tpl_rot in (90, 270):
        rot_w, rot_h = crop_h, crop_w
    else:
        rot_w, rot_h = crop_w, crop_h

    deskew_ang = float(page_meta.get('deskew_angle') or 0.0)
    if isinstance(page_meta.get('post_deskew_size'), list) and len(page_meta['post_deskew_size']) == 2:
        desk_w, desk_h = int(page_meta['post_deskew_size'][0]), int(page_meta['post_deskew_size'][1])
    elif isinstance(page_meta.get('quality'), dict) and page_meta['quality'].get('width') and page_meta['quality'].get('height'):
        desk_w, desk_h = int(page_meta['quality']['width']), int(page_meta['quality']['height'])
    elif abs(deskew_ang) >= 0.8:
        mat = cv2.getRotationMatrix2D((rot_w / 2.0, rot_h / 2.0), deskew_ang, 1.0)
        cos_v, sin_v = abs(mat[0, 0]), abs(mat[0, 1])
        desk_w, desk_h = int(rot_h * sin_v + rot_w * cos_v), int(rot_h * cos_v + rot_w * sin_v)
    else:
        desk_w, desk_h = rot_w, rot_h

    # 2. 按逆序还原坐标
    px = xp * desk_w
    py = yp * desk_h
    if abs(deskew_ang) >= 0.8:
        px, py = _inv_rotate_bound_point(px, py, rot_w, rot_h, deskew_ang)
    if tpl_rot:
        px, py = _inv_rot90_point(px, py, crop_w, crop_h, tpl_rot)
    px += x1
    py += y1
    return max(0.0, min(float(orig_w), px)), max(0.0, min(float(orig_h), py))


def _transform_point(
    x: float,
    y: float,
    w: int,
    h: int,
    rotate_deg: int,
    mirror: str,
) -> tuple[float, float, int, int]:
    """将原图像素点同步应用顺时针旋转（0/90/180/270）与镜像变换。"""

    deg = int(rotate_deg) % 360
    nx, ny, nw, nh = x, y, w, h
    if deg == 90:
        nx, ny, nw, nh = h - y, x, h, w
    elif deg == 180:
        nx, ny, nw, nh = w - x, h - y, w, h
    elif deg == 270:
        nx, ny, nw, nh = y, w - x, h, w

    m = (mirror or '').strip().lower()
    if m in ('h', 'horizontal', 'x'):
        nx = nw - nx
    elif m in ('v', 'vertical', 'y'):
        ny = nh - ny
    return max(0.0, min(float(nw), nx)), max(0.0, min(float(nh), ny)), nw, nh


def _apply_image_transform(bgr: np.ndarray, rotate_deg: int, mirror: str) -> np.ndarray:
    deg = int(rotate_deg) % 360
    out = bgr
    if deg == 90:
        out = cv2.rotate(out, cv2.ROTATE_90_CLOCKWISE)
    elif deg == 180:
        out = cv2.rotate(out, cv2.ROTATE_180)
    elif deg == 270:
        out = cv2.rotate(out, cv2.ROTATE_90_COUNTERCLOCKWISE)
    m = (mirror or '').strip().lower()
    if m in ('h', 'horizontal', 'x'):
        out = cv2.flip(out, 1)
    elif m in ('v', 'vertical', 'y'):
        out = cv2.flip(out, 0)
    return out


def _draw_pen_strokes(
    bgr: np.ndarray,
    strokes: list[dict[str, Any]],
    page_meta: dict[str, Any],
    orig_w: int,
    orig_h: int,
    rotate_deg: int,
    mirror: str,
    default_coord_space: str,
) -> tuple[np.ndarray, int]:
    """在图像上绘制抗锯齿红笔划线（underline / circle / box / polyline）。"""

    out = bgr.copy()
    h, w = out.shape[:2]
    base_thick = max(2, int(round(w / 280.0)))
    line_count = 0

    def pt_px(xp: float, yp: float, cspace: str) -> tuple[int, int]:
        rx, ry = _prepped_pct_to_raw_px(xp, yp, page_meta, orig_w, orig_h, cspace)
        tx, ty, _, _ = _transform_point(rx, ry, orig_w, orig_h, rotate_deg, mirror)
        return int(round(tx)), int(round(ty))

    for st in strokes:
        stype = str(st.get('type') or 'underline').strip().lower()
        cspace = str(st.get('coord_space') or default_coord_space)
        thick = max(2, int(st.get('thickness') or base_thick))
        if stype == 'underline':
            p1 = pt_px(st['x1_pct'], st['y1_pct'], cspace)
            p2 = pt_px(st['x2_pct'], st['y2_pct'], cspace)
            cv2.line(out, p1, p2, PEN_COLOR_BGR, thickness=thick, lineType=cv2.LINE_AA)
            line_count += 1
        elif stype == 'box':
            p1 = pt_px(st['x1_pct'], st['y1_pct'], cspace)
            p2 = pt_px(st['x2_pct'], st['y2_pct'], cspace)
            cv2.rectangle(out, p1, p2, PEN_COLOR_BGR, thickness=thick, lineType=cv2.LINE_AA)
            line_count += 1
        elif stype == 'circle':
            cx, cy = pt_px(st['x_pct'], st['y_pct'], cspace)
            rx = max(8, int(round(float(st.get('rx_pct', 5.0)) / 100.0 * w)))
            ry = max(8, int(round(float(st.get('ry_pct', st.get('rx_pct', 5.0))) / 100.0 * h)))
            cv2.ellipse(out, (cx, cy), (rx, ry), 0, 0, 360, PEN_COLOR_BGR, thickness=thick, lineType=cv2.LINE_AA)
            line_count += 1
        elif stype == 'polyline':
            raw_pts = st.get('points') or []
            pts = [pt_px(p[0], p[1], cspace) for p in raw_pts if isinstance(p, (list, tuple)) and len(p) >= 2]
            if len(pts) >= 2:
                arr = np.array(pts, dtype=np.int32).reshape((-1, 1, 2))
                cv2.polylines(out, [arr], isClosed=False, color=PEN_COLOR_BGR, thickness=thick, lineType=cv2.LINE_AA)
                line_count += 1
    return out, line_count


def _render_wysiwyg_preview(
    bgr: np.ndarray,
    page_rcmds: list[list[Any]],
    out_path: Path,
    max_edge: int = 1100,
) -> None:
    """严格按官方 500 逻辑坐标系把印章画在最终底图上，产出所见即所得预演图。"""

    pil = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
    w, h = pil.size
    scale = 1.0
    if max(w, h) > max_edge:
        scale = max_edge / float(max(w, h))
        pil = pil.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
    dw, dh = pil.size
    draw = ImageDraw.Draw(pil)
    r = max(14, int(dw * 0.028))
    lw = max(3, r // 4)
    font = ImageFont.load_default()

    for rc in page_rcmds:
        mtype = int(rc[4])
        xp, yp = float(rc[5][0]), float(rc[5][1])
        # 与客户端渲染完全一致：中心在 (xp + 10) / 500 * dw
        cx = int(round((xp + PLASO_STAMP_OFFSET) / PLASO_LOGICAL_WIDTH * dw))
        cy = int(round((yp + PLASO_STAMP_OFFSET) / PLASO_LOGICAL_WIDTH * dw))
        if mtype == 0:
            pts = [(cx - r, cy), (cx - r // 4, cy + int(r * 0.75)), (cx + int(r * 1.1), cy - int(r * 0.85))]
            draw.line(pts, fill=PEN_COLOR_RGB, width=lw, joint='curve')
        elif mtype == 2:
            pts = [(cx - r, cy), (cx - r // 4, cy + int(r * 0.75)), (cx + int(r * 1.1), cy - int(r * 0.85))]
            draw.line(pts, fill=PEN_COLOR_RGB, width=lw, joint='curve')
            draw.line([(cx + int(r * 0.1), cy + int(r * 0.4)), (cx + int(r * 0.9), cy - int(r * 0.1))],
                      fill=PEN_COLOR_RGB, width=lw)
        else:
            draw.line([(cx - r, cy - r), (cx + r, cy + r)], fill=PEN_COLOR_RGB, width=lw)
            draw.line([(cx - r, cy + r), (cx + r, cy - r)], fill=PEN_COLOR_RGB, width=lw)
        tag = {0: 'OK', 1: 'X', 2: '1/2'}.get(mtype, '?')
        draw.text((cx + r + 3, max(0, cy - 6)), tag, fill=(180, 20, 20), font=font)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    pil.save(out_path, format='JPEG', quality=84, optimize=True)


def _gzip_and_verify(json_bytes: bytes) -> bytes:
    """按客户端要求进行 gzip(level=3) 压缩并执行 0x1f 0x8b 头与往返解压校验。"""

    gz = gzip.compress(json_bytes, compresslevel=3)
    if len(gz) < 2 or gz[0] != 0x1F or gz[1] != 0x8B:
        raise RuntimeError('info.plist gzip 魔数校验失败')
    if gzip.decompress(gz) != json_bytes:
        raise RuntimeError('info.plist gzip 往返解压内容不一致')
    return gz


def build_student_draft(
    manifest_stu: dict[str, Any],
    plan_stu: dict[str, Any],
    draft_root: Path,
    quick_prefix: str,
    allow_score_override: bool = False,
    major_qid_only: bool = True,
) -> dict[str, Any]:
    """为单个学生生成独立草稿目录（info.plist / info.plist.gz / rcmds / submit_payload / 预览图）。"""

    sname = str(manifest_stu.get('studentName') or plan_stu.get('studentName') or manifest_stu.get('studentId'))
    folder_name = precision.digest([manifest_stu.get('studentId'),manifest_stu.get('zuoyesId')])[:24]
    draft_dir = draft_root / folder_name
    rcmds_dir = draft_dir / 'rcmds'
    draft_dir.mkdir(parents=True, exist_ok=True)

    # 1. 加载学生原始提交的 info.plist（字节级保留原始 cmds！）
    raw_plist_path = Path(str(manifest_stu.get('raw_plist_path') or ''))
    if raw_plist_path.is_file():
        orig_plist = json.loads(raw_plist_path.read_text(encoding='utf-8'))
        orig_cmds = copy.deepcopy(orig_plist.get('cmds') or [])
    else:
        # 兼容旧版 manifest（无 orig_info.plist.json 时按 pages 构造最小 cmds）
        orig_cmds = []
        for p in manifest_stu.get('pages') or []:
            fname = str(p.get('orig_filename') or Path(p['raw_path']).name)
            orig_cmds.append([0, 201, int(p['cmd_id']), 0, [fname, fname], [0, 0], [0, 0]])

    pages_by_no = {int(p['page']): p for p in (manifest_stu.get('pages') or [])}
    transforms_by_page = {
        int(t['page']): t for t in (plan_stu.get('page_transforms') or []) if isinstance(t, dict) and 'page' in t
    }
    strokes_by_page: dict[int, list[dict[str, Any]]] = {}
    for st in (plan_stu.get('pen_strokes') or []):
        if isinstance(st, dict):
            strokes_by_page.setdefault(int(st.get('page', 1)), []).append(st)

    default_coord_space = str(plan_stu.get('coord_space') or 'prepped').strip().lower()

    # 2. 处理每一页原图（旋转 / 镜像 / 红笔划线 -> 烘焙进 rcmds/<fname>）
    final_page_images: dict[int, np.ndarray] = {}
    final_page_dims: dict[int, tuple[int, int, int, int, int, str]] = {}
    update_img_cmds: list[list[Any]] = []
    rcmds_files: list[str] = []
    total_line_num = 0

    for pno, pmeta in sorted(pages_by_no.items()):
        raw_path = Path(pmeta['raw_path'])
        pil_raw = ImageOps.exif_transpose(Image.open(raw_path)).convert('RGB')
        orig_w, orig_h = pil_raw.size
        bgr = cv2.cvtColor(np.asarray(pil_raw), cv2.COLOR_RGB2BGR)

        tf = transforms_by_page.get(pno) or {}
        rot_deg = int(tf.get('rotate_deg', 0)) % 360
        mirror = str(tf.get('mirror') or '')
        page_strokes = strokes_by_page.get(pno) or []

        if rot_deg or mirror:
            bgr = _apply_image_transform(bgr, rot_deg, mirror)
        if page_strokes:
            bgr, drawn = _draw_pen_strokes(
                bgr, page_strokes, pmeta, orig_w, orig_h, rot_deg, mirror, default_coord_space,
            )
            total_line_num += drawn

        fh, fw = bgr.shape[:2]
        final_page_images[pno] = bgr
        final_page_dims[pno] = (orig_w, orig_h, fw, fh, rot_deg, mirror)

        if rot_deg or mirror or page_strokes:
            fname = str(pmeta.get('orig_filename') or raw_path.name)
            rcmds_dir.mkdir(parents=True, exist_ok=True)
            out_img = rcmds_dir / fname
            Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)).save(
                out_img, format='JPEG', quality=90, optimize=True,
            )
            rcmds_files.append(str(out_img))
            update_img_cmds.append([0, 207, int(pmeta['cmd_id']), 0, [fname, fname], [0, 0], [0, 0]])

    # 3. 转换所有 MARKING (206) 印章到官方 500 逻辑坐标系
    stamp_cmds: list[list[Any]] = []
    stamps_by_page: dict[int, list[list[Any]]] = {}
    correct_num = 0
    wrong_num = 0
    half_num = 0
    next_id = 200001

    for st in (plan_stu.get('stamps') or []):
        pno = int(st.get('page', 1))
        if pno not in pages_by_no:
            continue
        pmeta = pages_by_no[pno]
        orig_w, orig_h, fw, fh, rot_deg, mirror = final_page_dims[pno]
        cspace = str(st.get('coord_space') or default_coord_space)
        rx, ry = _prepped_pct_to_raw_px(float(st.get('x_pct', 50)), float(st.get('y_pct', 50)),
                                        pmeta, orig_w, orig_h, cspace)
        tx, ty, _, _ = _transform_point(rx, ry, orig_w, orig_h, rot_deg, mirror)
        x_plaso = max(0.0, tx / float(fw) * PLASO_LOGICAL_WIDTH - PLASO_STAMP_OFFSET)
        y_plaso = max(0.0, ty / float(fw) * PLASO_LOGICAL_WIDTH - PLASO_STAMP_OFFSET)
        mtype = parse_mark_type(st.get('mark') if 'mark' in st else st.get('verdict'))
        if mtype == 0:
            correct_num += 1
        elif mtype == 1:
            wrong_num += 1
        else:
            half_num += 1

        cmd = [0, 206, next_id, int(pmeta['cmd_id']), mtype, [round(x_plaso, 6), round(y_plaso, 6)], [0, 0]]
        next_id += 1
        stamp_cmds.append(cmd)
        stamps_by_page.setdefault(pno, []).append(cmd)

    # 4. 自动算分 + 快捷评语拼接
    auto_score = calc_official_score(correct_num, wrong_num, half_num)
    if (allow_score_override or plan_stu.get('score_override')) and plan_stu.get('score') not in (None, ''):
        final_score = int(round(float(plan_stu['score'])))
    elif auto_score >= 0:
        final_score = auto_score
    elif plan_stu.get('score') not in (None, ''):
        final_score = int(round(float(plan_stu['score'])))
    else:
        final_score = -1

    raw_grade = plan_stu.get('grade')
    raw_rating = plan_stu.get('rating')
    # 若仅 rating 有有效非空改动且 grade 为默认 "-"，以显式指定的评优为准
    if raw_grade not in (None, '', '-') and str(raw_grade).strip() in VALID_GRADES:
        grade = str(raw_grade).strip()
    elif raw_rating not in (None, '') and str(raw_rating).strip() in VALID_GRADES:
        grade = str(raw_rating).strip()
    else:
        grade = '-'

    final_comment = compose_comment(
        str(plan_stu.get('comment') or ''),
        plan_stu.get('questions') or [],
        plan_stu.get('stamps') or [],
        quick_prefix,
        major_qid_only=major_qid_only,
    )

    # 5. 组装完整 rcmds 与 info.plist
    rcmds: list[list[Any]] = []
    if stamp_cmds:
        rcmds.append(stamp_cmds[0])
        rcmds.append([0, 301, correct_num, wrong_num, half_num])
        rcmds.extend(stamp_cmds[1:])
    else:
        rcmds.append([0, 301, correct_num, wrong_num, half_num])
    rcmds.extend(update_img_cmds)
    rcmds.append([0, 300, grade])

    info_plist = {
        'cmds': orig_cmds,
        'rcmds': rcmds,
        'duration': 0,
        'device': 'pc',
        'version': 8.1,
        'module': 'rcmds',
        'commentInfo': {
            'currentGrade': grade,
            'currentScore': final_score,
            'currentComment': final_comment,
            'currentImage': [],
            'gradeScore': 0,
            'templateInfos': [],
        },
    }

    plist_bytes = json.dumps(info_plist, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    gz_bytes = _gzip_and_verify(plist_bytes)
    plist_path = draft_dir / 'info.plist'
    gz_path = draft_dir / 'info.plist.gz'
    plist_path.write_bytes(plist_bytes)
    gz_path.write_bytes(gz_bytes)

    # 6. 渲染所见即所得预演图
    preview_paths: dict[str, str] = {}
    for pno, bgr in sorted(final_page_images.items()):
        pv = draft_dir / f'preview_p{pno}.jpg'
        _render_wysiwyg_preview(bgr, stamps_by_page.get(pno) or [], pv)
        preview_paths[str(pno)] = str(pv)

    # 7. 保存完整提交载荷草稿（不含一次性 location 与 uploadToken）
    # 实测关键细节：爱问云接口的 revise 字段实为 noRevise（true=不需要订正->status 99，false=需要订正->status 12）；
    # 半对数量在 pigai 载荷中字段名为 halfNum（后端统计表返回为 halfCorrectNum）。
    need_revise = bool(plan_stu.get('needs_revision', False))
    peer_public = bool(plan_stu.get('peer_public', False))
    root = draft_root.parent
    key_path = root / 'answer_key.json'
    answer = json.loads(key_path.read_text(encoding='utf8')) if key_path.exists() else {}
    expected = precision.rules(answer.get('answer_text') or '')
    errors = precision.issues(plan_stu, manifest_stu, expected)
    version = precision.answer_version(root)
    if plan_stu.get('answer_version', version) != version:
        errors.append('标准答案已更新')
    if auto_score != final_score:
        errors.append('分数与印章统计不一致')
    if plan_stu.get('traffic_light') != 'green' or plan_stu.get('skip'):
        errors.append(plan_stu.get('hold_reason') or '待人工确认')
    if not expected and not plan_stu.get('reviewed'):
        errors.append('缺少结构化题单，需核对题目范围')
    submit_meta = {
        'plan_hash': precision.digest(plan_stu),
        'submission_time': manifest_stu.get('tijiaoTime'),
        'status': manifest_stu.get('status'),
        'answer_version': version,
        'errors': errors,
        'studentId': manifest_stu.get('studentId'),
        'studentName': sname,
        'zuoyesId': manifest_stu.get('zuoyesId'),
        'fileId': manifest_stu.get('submission_file_id'),
        'skip': bool(errors),
        'hold_reason': '；'.join(errors),
        'draft_dir': str(draft_dir),
        'info_plist_path': str(plist_path),
        'info_plist_gz_path': str(gz_path),
        'info_plist_gz_bytes': len(gz_bytes),
        'rcmds_files': rcmds_files,
        'preview_paths': preview_paths,
        'counts': {'correct': correct_num, 'wrong': wrong_num, 'half': half_num},
        'auto_score': auto_score,
        'final_score': final_score,
        'pigai_payload_template': {
            'zuoyesId': manifest_stu.get('zuoyesId'),
            'duration': 0,
            'type': 5,
            'errNum': wrong_num,
            'correctNum': correct_num,
            'halfNum': half_num,
            'bitStatus': 0,
            'fileId': manifest_stu.get('submission_file_id'),
            'refFiles': '[]',
            'grade': grade,
            'score': final_score,
            'comment': final_comment,
            'gradeScore': 0,
            'revise': not need_revise,
            'peerPublic': peer_public,
            'cmdStatistics': {
                'lineNum': total_line_num,
                'textNum': 0,
                'tickNum': correct_num,
                'crossNum': wrong_num,
                'halfNum': half_num,
                'tagNum': 0,
                'audioNum': 0,
                'videoNum': 0,
                'wkNum': 0,
                'rubberNum': 0,
                'wordsNum': 0,
            },
        },
        'built_at': int(time.time()),
    }
    submit_meta["revision"] = precision.seal(submit_meta)
    (draft_dir / 'submit_payload.json').write_text(
        json.dumps(submit_meta, ensure_ascii=False, indent=2), encoding='utf-8',
    )
    return submit_meta


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description='生成爱问云结构化批注独立草稿（info.plist / 红笔图 / 自动算分）')
    p.add_argument('--manifest', required=True, help='fetch_and_prep.py 产出的 manifest.json')
    p.add_argument('--plan', required=True, help='Codex 生成的 grading_plan.json 或 confirmed_plan.json')
    p.add_argument('--out-dir', default='', help='草稿输出根目录（默认 <manifest同目录>/drafts）')
    p.add_argument('--quick-prefix', default='', help='快捷评语前缀（默认自动读取 manifest.quick_comments[0]）')
    p.add_argument('--no-quick-prefix', action='store_true', help='不自动拼接快捷评语错题号前缀')
    p.add_argument('--student', default='', help='仅生成指定姓名/学号学生的草稿')
    p.add_argument('--include-skipped', action='store_true', help='兼容旧参数（现已默认包含 skip=true 学生以保存批注草稿）')
    p.add_argument('--exclude-skipped', action='store_true', help='不为 skip=true 的学生生成本地批注草稿')
    p.add_argument('--keep-sub-qid', action='store_true', help='快捷评语错题号保留小问号（默认归并大题号，如 4(1)->4）')
    p.add_argument('--allow-score-override', action='store_true', help='允许 plan.score 覆盖官方印章算分')
    args = p.parse_args(argv)

    manifest_path = Path(args.manifest).resolve()
    plan_path = Path(args.plan).resolve()
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    plan = json.loads(plan_path.read_text(encoding='utf-8'))

    draft_root = Path(args.out_dir).resolve() if args.out_dir else (manifest_path.parent / 'drafts')
    draft_root.mkdir(parents=True, exist_ok=True)

    if args.no_quick_prefix:
        quick_prefix = ''
    elif args.quick_prefix:
        quick_prefix = args.quick_prefix
    else:
        qcs = manifest.get('quick_comments') or []
        quick_prefix = str(qcs[0].get('content') or '') if qcs and isinstance(qcs[0], dict) else ''

    m_by_id = {str(s.get('studentId')): s for s in (manifest.get('students') or [])}
    kw = (args.student or '').strip()

    built: list[dict[str, Any]] = []
    for p_stu in (plan.get('students') or []):
        sname = str(p_stu.get('studentName') or '')
        sid = str(p_stu.get('studentId') or '')
        if kw and kw not in sname and kw != sid:
            continue
        if p_stu.get('skip') and args.exclude_skipped:
            continue
        m_stu = m_by_id.get(sid)
        if not m_stu:
            raise RuntimeError(f'manifest 中找不到学生 {sname or sid}，无法继承原始 cmds')
        meta = build_student_draft(
            m_stu, p_stu, draft_root, quick_prefix,
            allow_score_override=args.allow_score_override,
            major_qid_only=not args.keep_sub_qid,
        )
        built.append(meta)

    index_path = draft_root / 'drafts_index.json'
    index_obj = {
        'zuoyeId': manifest.get('zuoyeId'),
        'title': manifest.get('title'),
        'quick_prefix': quick_prefix,
        'count': len(built),
        'drafts': built,
    }
    index_path.write_text(json.dumps(index_obj, ensure_ascii=False, indent=2), encoding='utf-8')

    summary = {
        'drafts_index': str(index_path),
        'count': len(built),
        'items': [
            {
                'studentName': b['studentName'],
                'skip': b['skip'],
                'hold_reason': b.get('hold_reason') or '',
                'counts': b['counts'],
                'score': b['final_score'],
                'grade': b['pigai_payload_template']['grade'],
                'rcmds_imgs': len(b['rcmds_files']),
                'plist_gz_bytes': b['info_plist_gz_bytes'],
                'comment_preview': b['pigai_payload_template']['comment'][:80],
            }
            for b in built
        ],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
