#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""爱问云拍照作业零 Token 拉取、预处理与质量门控脚本。

复用本仓库只读登录态与会话模块（token_windows / banshu_export / net），
一键拉取待批改学生的高清提交原图，并在本地完成：
1. 智能切桌边（减少无效像素，降低视觉模型 Token 消耗）；
2. 自动微倾斜纠偏（基于水平印刷线主导角度）；
3. 可选去阴影/淡字增强（保留红/蓝笔色彩，不做破坏性二值化）；
4. 可选空白讲义模板对齐（SIFT + RANSAC，检测页码、90°方向及页面覆盖率）；
5. 质量门控（模糊度、横拍预警、对照全班页数中位数识别疑似漏页）；
6. 导出低 Token 审阅图（可选 10x10 百分比参考网格、多页紧凑拼图）。

全程 100% 只读，不提交、不修改任何爱问云数据。
"""

from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import hmac
import io
import json
import math
import os
import re
import ssl
import statistics
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import certifi
import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps


def _find_repo_root() -> Path:
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / 'net.py').is_file() and (parent / 'banshu_export.py').is_file():
            return parent
    raise RuntimeError('未找到爱问云项目根目录（缺少 net.py / banshu_export.py）')


REPO_ROOT = _find_repo_root()
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from banshu_export import scan_token  # noqa: E402
from homework_export import (  # noqa: E402
    fetch_homeworks,
    fetch_scores,
    homework_group,
    homework_title,
    safe_filename,
)
from net import ApiSession  # noqa: E402

BASE_URL = 'https://www.aiwenyun.cn/'
STS_ENDPOINT = 'yxt/servlet/stsHelper/stsInfo'
OSS_PATH_ENDPOINT = 'yxt/servlet/file/getOssPath'
ZUOYE_DETAIL_ENDPOINT = 'yxt/servlet/zuoye/zuoyeDetail'
ZUOYE_STATUS_ENDPOINT = 'yxt/servlet/zuoye/status'
ZUOYES_DETAIL_ENDPOINT = 'yxt/servlet/zuoye/zuoyesDetail'
QUICK_COMMENT_ENDPOINT = 'homework/zuoye/getQuickComment'

IMG_EXTS = ('.jpg', '.jpeg', '.png', '.webp', '.bmp')


def fetch_quick_comments(session: ApiSession) -> list[dict[str, Any]]:
    """拉取教师已配置的快捷评语列表（只读）。"""

    try:
        resp = session.post(QUICK_COMMENT_ENDPOINT, {})
        items = (resp.get('obj') or {}).get('quickComment') or []
        return [
            {'id': it.get('id'), 'content': str(it.get('content') or '')}
            for it in items if isinstance(it, dict) and str(it.get('content') or '').strip()
        ]
    except Exception:
        return []


def _build_session(token: str | None = None, timeout: float = 20.0) -> ApiSession:
    tok = (token or '').strip() or scan_token()
    return ApiSession(BASE_URL, tok, timeout=timeout)


class OssReader:
    """使用爱问云只读 STS 临时凭证下载作业文件包（info.plist 与高清原图）。"""

    def __init__(self, session: ApiSession) -> None:
        self.session = session
        self._sts: dict[str, Any] | None = None
        self._ctx = ssl.create_default_context(cafile=certifi.where())

    def _get_sts(self) -> dict[str, Any]:
        now = int(time.time())
        if self._sts is None or int(self._sts.get('expire', 0)) - 120 <= now:
            resp = self.session.post(STS_ENDPOINT, {'id': 'homework'})
            self._sts = resp.get('obj') or {}
            if not self._sts.get('id') or not self._sts.get('secret'):
                raise RuntimeError('获取作业 OSS 只读凭证失败')
        return self._sts

    def fetch_bytes(self, oss_base_url: str, rel_key: str, timeout: float = 20.0) -> bytes:
        sts = self._get_sts()
        parsed = urllib.parse.urlparse(oss_base_url)
        bucket = (parsed.hostname or '').split('.')[0]
        obj_key = parsed.path.lstrip('/') + rel_key.lstrip('/')
        expires = str(int(time.time()) + 300)
        canonical = f'/{bucket}/{obj_key}?security-token={sts["token"]}'
        s2s = f'GET\n\n\n{expires}\n{canonical}'
        sig = base64.b64encode(
            hmac.new(sts['secret'].encode('utf-8'), s2s.encode('utf-8'), hashlib.sha1).digest()
        ).decode('ascii')
        qs = urllib.parse.urlencode({
            'OSSAccessKeyId': sts['id'],
            'Expires': expires,
            'Signature': sig,
            'security-token': sts['token'],
        })
        url = f'{parsed.scheme}://{parsed.hostname}/{urllib.parse.quote(obj_key)}?{qs}'
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=timeout, context=self._ctx) as resp:
            return resp.read()

    def fetch_plist(self, oss_base_url: str) -> dict[str, Any]:
        raw = self.fetch_bytes(oss_base_url, 'info.plist')
        try:
            text = gzip.decompress(raw).decode('utf-8', 'replace')
        except Exception:
            text = raw.decode('utf-8', 'replace')
        return json.loads(text)


# ---------------------------------------------------------------- 图像处理与质检

def _pil_to_bgr(img: Image.Image) -> np.ndarray:
    rgb = np.asarray(img.convert('RGB'))
    return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)


def _bgr_to_pil(bgr: np.ndarray) -> Image.Image:
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    return Image.fromarray(rgb)


def _smart_crop_desk(bgr: np.ndarray) -> tuple[np.ndarray, dict[str, Any]]:
    """安全裁剪四周深色/有色桌面边框，绝不因纸面台灯阴影误切底部或边角字迹。"""

    h, w = bgr.shape[:2]
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    s_ch = hsv[:, :, 1]
    v_ch = hsv[:, :, 2]

    # 仅将「明显暗且/或带桌面颜色饱和度」的像素视为非纸面；纸面即便有阴影通常仍满足低饱和或中等亮度
    paper_mask = (v_ch >= 115) & (s_ch <= 55)
    row_paper_ratio = paper_mask.mean(axis=1)
    col_paper_ratio = paper_mask.mean(axis=0)

    # 仅从四边向内修剪纸面像素占比 < 20% 的纯桌边条带
    y1 = 0
    while y1 < h - 1 and row_paper_ratio[y1] < 0.20:
        y1 += 1
    y2 = h
    while y2 > y1 + 1 and row_paper_ratio[y2 - 1] < 0.20:
        y2 -= 1
    x1 = 0
    while x1 < w - 1 and col_paper_ratio[x1] < 0.20:
        x1 += 1
    x2 = w
    while x2 > x1 + 1 and col_paper_ratio[x2 - 1] < 0.20:
        x2 -= 1

    cw, ch = x2 - x1, y2 - y1
    area_ratio = (cw * ch) / float(w * h)
    # 仅在确实修掉了明显桌边（剩余面积 45%~95%）时才裁剪，并保留 2% 安全留白
    if not (0.45 <= area_ratio <= 0.95):
        return bgr, {'cropped': False, 'paper_ratio': round(area_ratio, 3)}

    pad_x = int(w * 0.02)
    pad_y = int(h * 0.02)
    x1 = max(0, x1 - pad_x)
    y1 = max(0, y1 - pad_y)
    x2 = min(w, x2 + pad_x)
    y2 = min(h, y2 + pad_y)
    cropped = bgr[y1:y2, x1:x2]
    return cropped, {
        'cropped': True,
        'crop_box': [x1, y1, x2, y2],
        'paper_ratio': round(area_ratio, 3),
    }


def _estimate_skew_angle(bgr: np.ndarray) -> float:
    """用长水平边缘线段估计微小拍歪角度（-18° ~ +18°）。"""

    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]
    scale = min(1.0, 1000.0 / max(h, w))
    if scale < 1.0:
        gray = cv2.resize(gray, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)

    edges = cv2.Canny(gray, 60, 160, apertureSize=3)
    min_len = max(45, int(gray.shape[1] * 0.12))
    lines = cv2.HoughLinesP(
        edges, 1, np.pi / 180.0, threshold=60,
        minLineLength=min_len, maxLineGap=15,
    )
    if lines is None or len(lines) < 3:
        return 0.0

    angles = []
    for x1, y1, x2, y2 in np.asarray(lines).reshape(-1, 4):
        dx, dy = int(x2) - int(x1), int(y2) - int(y1)
        if abs(dx) < 20:
            continue
        ang = math.degrees(math.atan2(dy, dx))
        if -18.0 <= ang <= 18.0:
            angles.append(ang)

    if len(angles) < 3:
        return 0.0
    med = float(np.median(angles))
    mad = float(np.median(np.abs(np.array(angles) - med)))
    # 线段角度分歧过大说明是几何斜线而非纸页歪斜，放弃旋转
    if mad > 2.5 or abs(med) < 0.8:
        return 0.0
    return med


def _rotate_bound(bgr: np.ndarray, angle_deg: float) -> np.ndarray:
    if abs(angle_deg) < 0.1:
        return bgr
    h, w = bgr.shape[:2]
    cx, cy = w / 2.0, h / 2.0
    mat = cv2.getRotationMatrix2D((cx, cy), angle_deg, 1.0)
    cos_v = abs(mat[0, 0])
    sin_v = abs(mat[0, 1])
    nw = int(h * sin_v + w * cos_v)
    nh = int(h * cos_v + w * sin_v)
    mat[0, 2] += (nw / 2.0) - cx
    mat[1, 2] += (nh / 2.0) - cy
    return cv2.warpAffine(
        bgr, mat, (nw, nh),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=(245, 245, 245),
    )


def _enhance_handwriting(bgr: np.ndarray) -> np.ndarray:
    """温和去台灯阴影并提亮纸底，保留红/蓝手写色彩不二值化。"""

    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    # 大核背景估计，平滑消除局部阴影梯度
    k = max(31, (min(bgr.shape[:2]) // 18) | 1)
    bg = cv2.medianBlur(l_ch, min(k, 61))
    bg_f = np.maximum(bg.astype(np.float32), 1.0)
    norm_l = np.clip((l_ch.astype(np.float32) / bg_f) * 238.0, 0, 255).astype(np.uint8)
    clahe = cv2.createCLAHE(clipLimit=1.8, tileGridSize=(8, 8))
    enh_l = clahe.apply(norm_l)
    merged = cv2.merge([enh_l, a_ch, b_ch])
    return cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)


def _compute_quality(bgr: np.ndarray) -> dict[str, Any]:
    """计算清晰度、亮度、对比度与横拍风险。"""

    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape[:2]
    # 统一归一化到长边 1000 计算 Laplacian 方差，避免分辨率差异干扰阈值
    scale = 1000.0 / max(h, w)
    norm_g = cv2.resize(gray, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
    blur_score = float(cv2.Laplacian(norm_g, cv2.CV_64F).var())
    mean_luma = float(norm_g.mean())
    std_luma = float(norm_g.std())
    flags: list[str] = []
    if blur_score < 55.0:
        flags.append('blurry')
    if mean_luma < 110.0:
        flags.append('too_dark')
    if std_luma < 24.0:
        flags.append('low_contrast')
    if w > h * 1.15:
        flags.append('landscape_check')
    if min(w, h) < 420:
        flags.append('low_resolution')
    return {
        'width': w,
        'height': h,
        'blur_score': round(blur_score, 1),
        'brightness': round(mean_luma, 1),
        'contrast': round(std_luma, 1),
        'flags': flags,
    }


def _load_templates(template_dir: Path | None) -> list[dict[str, Any]]:
    """加载空白讲义模板（支持 PDF 或图片），提取 SIFT 特征用于配准与缺页检测。"""

    if not template_dir or not template_dir.exists():
        return []
    sift = cv2.SIFT_create(nfeatures=1500)
    pages: list[tuple[str, np.ndarray]] = []
    paths = [template_dir] if template_dir.is_file() else sorted(template_dir.iterdir())
    for p in paths:
        suf = p.suffix.lower()
        if suf == '.pdf':
            try:
                import fitz
                doc = fitz.open(str(p))
                for idx, page in enumerate(doc, 1):
                    pix = page.get_pixmap(dpi=150)
                    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                    bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR if pix.n == 3 else cv2.COLOR_RGBA2BGR)
                    pages.append((f'{p.stem}_p{idx}', bgr))
            except Exception:
                continue
        elif suf in IMG_EXTS:
            im = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
            if im is not None:
                pages.append((p.stem, im))

    result = []
    for name, bgr in pages:
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        kp, des = sift.detectAndCompute(gray, None)
        if des is not None and len(kp) >= 12:
            result.append({'name': name, 'shape': bgr.shape[:2], 'kp': kp, 'des': des})
    return result


def _match_template(bgr: np.ndarray, templates: list[dict[str, Any]]) -> dict[str, Any] | None:
    """将学生照片对齐到空白讲义模板，返回匹配页码、90°旋转角和纸面覆盖率。"""

    if not templates:
        return None
    sift = cv2.SIFT_create(nfeatures=1500)
    matcher = cv2.BFMatcher(cv2.NORM_L2)
    best: dict[str, Any] | None = None

    for rot_deg, rot_code in [(0, None), (90, cv2.ROTATE_90_CLOCKWISE),
                              (180, cv2.ROTATE_180), (270, cv2.ROTATE_90_COUNTERCLOCKWISE)]:
        cand = bgr if rot_code is None else cv2.rotate(bgr, rot_code)
        gray = cv2.cvtColor(cand, cv2.COLOR_BGR2GRAY)
        kp1, des1 = sift.detectAndCompute(gray, None)
        if des1 is None or len(kp1) < 12:
            continue
        for tpl in templates:
            matches = matcher.knnMatch(des1, tpl['des'], k=2)
            good = [pair[0] for pair in matches if len(pair) == 2 and pair[0].distance < 0.72 * pair[1].distance]
            if len(good) < 16:
                continue
            src_pts = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
            dst_pts = np.float32([tpl['kp'][m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
            H, mask = cv2.findHomography(src_pts, dst_pts, cv2.RANSAC, 5.0)
            if H is None or mask is None:
                continue
            inliers = int(mask.sum())
            if inliers < 14:
                continue
            if best is None or inliers > best['inliers']:
                th, tw = tpl['shape']
                sh, sw = cand.shape[:2]
                corners = np.float32([[0, 0], [sw, 0], [sw, sh], [0, sh]]).reshape(-1, 1, 2)
                proj = cv2.perspectiveTransform(corners, H).reshape(-1, 2)
                xs = np.clip(proj[:, 0], 0, tw)
                ys = np.clip(proj[:, 1], 0, th)
                cov_w = max(0.0, float(xs.max() - xs.min()) / tw)
                cov_h = max(0.0, float(ys.max() - ys.min()) / th)
                best = {
                    'template_page': tpl['name'],
                    'rotate_deg': rot_deg,
                    'inliers': inliers,
                    'coverage_ratio': round(cov_w * cov_h, 3),
                }
    return best


def _overlay_percent_grid(pil_img: Image.Image) -> Image.Image:
    """叠加极淡 10x10 百分比参考网格，帮助模型一次读图直接给出印章坐标 (x_pct, y_pct)。"""

    im = pil_img.convert('RGBA')
    overlay = Image.new('RGBA', im.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    w, h = im.size
    line_color = (0, 140, 220, 58)
    text_color = (0, 95, 175, 175)
    font = ImageFont.load_default()
    for pct in range(10, 100, 10):
        x = int(w * pct / 100)
        y = int(h * pct / 100)
        draw.line([(x, 0), (x, h)], fill=line_color, width=1)
        draw.line([(0, y), (w, y)], fill=line_color, width=1)
        draw.text((x + 2, 3), str(pct), fill=text_color, font=font)
        draw.text((3, y + 2), str(pct), fill=text_color, font=font)
    return Image.alpha_composite(im, overlay).convert('RGB')


def _resize_for_vlm(pil_img: Image.Image, max_edge: int) -> Image.Image:
    w, h = pil_img.size
    longest = max(w, h)
    if longest <= max_edge:
        return pil_img
    scale = max_edge / float(longest)
    return pil_img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)


def _stitch_pages(
    images: list[Image.Image],
    max_width: int = 1280,
    start_page: int = 1,
    total_pages: int | None = None,
) -> Image.Image:
    """将多页竖拼成一张带 P1/P2 分割条的紧凑审阅图（建议每张最多拼 2 页，防止长图变糊）。"""

    banner_h = 28
    tot = total_pages if total_pages is not None else len(images)
    resized: list[Image.Image] = []
    for im in images:
        if im.width > max_width:
            scale = max_width / float(im.width)
            im = im.resize((max_width, max(1, int(im.height * scale))), Image.LANCZOS)
        resized.append(im)
    total_w = max(im.width for im in resized)
    total_h = sum(im.height + banner_h for im in resized)
    canvas = Image.new('RGB', (total_w, total_h), (242, 245, 250))
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default()
    y = 0
    for offset, im in enumerate(resized):
        pno = start_page + offset
        draw.rectangle([(0, y), (total_w, y + banner_h)], fill=(45, 85, 165))
        draw.text((10, y + 7), f'PAGE {pno} / {tot}  ({im.width}x{im.height})', fill=(255, 255, 255), font=font)
        y += banner_h
        canvas.paste(im, (0, y))
        y += im.height
    return canvas


def _preprocess_one(
    raw_bytes: bytes,
    out_path: Path,
    *,
    max_edge: int,
    quality: int,
    crop_desk: bool,
    deskew: bool,
    enhance: str,
    add_grid: bool,
    templates: list[dict[str, Any]],
) -> tuple[Image.Image, dict[str, Any]]:
    pil = ImageOps.exif_transpose(Image.open(io.BytesIO(raw_bytes))).convert('RGB')
    orig_size = list(pil.size)
    bgr = _pil_to_bgr(pil)

    meta: dict[str, Any] = {'orig_size': orig_size}
    if crop_desk:
        bgr, crop_info = _smart_crop_desk(bgr)
        meta.update(crop_info)
    meta['post_crop_size'] = [int(bgr.shape[1]), int(bgr.shape[0])]

    tpl_match = _match_template(bgr, templates) if templates else None
    if tpl_match:
        meta['template_match'] = tpl_match
        rot = tpl_match['rotate_deg']
        if rot == 90:
            bgr = cv2.rotate(bgr, cv2.ROTATE_90_CLOCKWISE)
        elif rot == 180:
            bgr = cv2.rotate(bgr, cv2.ROTATE_180)
        elif rot == 270:
            bgr = cv2.rotate(bgr, cv2.ROTATE_90_COUNTERCLOCKWISE)
    meta['post_rot_size'] = [int(bgr.shape[1]), int(bgr.shape[0])]

    if deskew:
        ang = _estimate_skew_angle(bgr)
        meta['deskew_angle'] = round(ang, 2)
        if abs(ang) >= 0.8:
            bgr = _rotate_bound(bgr, ang)
    meta['post_deskew_size'] = [int(bgr.shape[1]), int(bgr.shape[0])]

    qinfo = _compute_quality(bgr)
    if tpl_match and tpl_match.get('coverage_ratio', 1.0) < 0.65:
        qinfo['flags'].append('partial_page_coverage')
    meta['quality'] = qinfo

    use_enhance = (enhance == 'always') or (
        enhance == 'auto' and ('too_dark' in qinfo['flags'] or 'low_contrast' in qinfo['flags'])
    )
    meta['enhanced'] = use_enhance
    hd = out_path.with_suffix('.hd.jpg')
    hd.parent.mkdir(parents=True, exist_ok=True)
    _bgr_to_pil(bgr).save(hd, quality=95)
    meta['hd_path'] = str(hd)
    if use_enhance:
        bgr = _enhance_handwriting(bgr)

    out_pil = _resize_for_vlm(_bgr_to_pil(bgr), max_edge=max_edge)
    if add_grid:
        out_pil = _overlay_percent_grid(out_pil)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_pil.save(out_path, format='JPEG', quality=quality, optimize=True)
    meta['prepped_size'] = list(out_pil.size)
    meta['prepped_bytes'] = out_path.stat().st_size
    return out_pil, meta


# ---------------------------------------------------------------- 子命令

def cmd_list(args: argparse.Namespace) -> int:
    session = getattr(args, 'session', None) or _build_session(args.token)
    now_ms = int(time.time() * 1000)
    from_ms = now_ms - int(args.days) * 86400 * 1000 if args.days > 0 else 0
    rows = fetch_homeworks(session, from_ms, now_ms, on_log=lambda _m: None)
    out = []
    kw = (args.keyword or '').strip().lower()
    for row in rows:
        title = homework_title(row)
        group = homework_group(row)
        if kw and kw not in title.lower() and kw not in group.lower():
            continue
        tijiao = int(row.get('tijiaoNum') or 0)
        pigai = int(row.get('pigaiNum') or 0)
        ungraded = max(0, tijiao - pigai)
        if not args.all and ungraded == 0:
            continue
        out.append({
            'zuoyeId': str(row.get('zuoyeId') or row.get('id') or ''),
            'groupId': row.get('groupId'),
            'groupName': group,
            'title': title,
            'ungraded': ungraded,
            'submitted': tijiao,
            'total': int(row.get('zuoyesNum') or 0),
        })
    print(json.dumps(out[: args.limit], ensure_ascii=False, indent=2))
    return 0


def _pull_student(
    session: ApiSession,
    oss: OssReader,
    row: dict[str, Any],
    student_name: str,
    out_dir: Path,
    args: argparse.Namespace,
    templates: list[dict[str, Any]],
) -> dict[str, Any]:
    zsid = str(row.get('_id') or row.get('zuoyesId') or '')
    sid = row.get('studentId')
    folder = safe_filename(f'{student_name}_{sid}_{zsid}', fallback=str(sid))
    raw_dir = out_dir / 'raw' / folder
    prep_dir = out_dir / 'prepped' / folder
    raw_dir.mkdir(parents=True, exist_ok=True)
    prep_dir.mkdir(parents=True, exist_ok=True)

    det = session.post(ZUOYES_DETAIL_ENDPOINT, {'zuoyesId': zsid}).get('obj') or {}
    all_files = det.get('files') or []
    assign_files = [f for f in all_files if int(f.get('genFrom') or 0) == 109]
    sub_files = [f for f in all_files if int(f.get('genFrom') or 0) == 110]
    pages: list[dict[str, Any]] = []
    prepped_pils: list[Image.Image] = []
    text_notes: list[str] = []
    assignment_notes: list[str] = []
    submission_file_id = ''
    submission_location = ''
    raw_plist_path = ''

    # 读取老师布置作业时的文本说明（genFrom == 109）
    for af in assign_files[:1]:
        afid = af.get('_id')
        if not afid:
            continue
        try:
            abase = (session.post(OSS_PATH_ENDPOINT, {'fileId': afid}).get('obj') or {}).get('path') or ''
            if abase:
                aplist = oss.fetch_plist(abase)
                for cmd in aplist.get('cmds') or []:
                    if isinstance(cmd, list) and len(cmd) >= 5 and cmd[1] == 202 and isinstance(cmd[4], str) and cmd[4].strip():
                        assignment_notes.append(cmd[4].strip())
        except Exception:
            pass

    # 若存在多次提交文件，仅取最后一份最新提交（防订正/重交场景与旧提交串包）
    active_sub_files = [sub_files[-1]] if sub_files else []
    for f in active_sub_files:
        fid = f.get('_id')
        if not fid:
            continue
        base_url = (session.post(OSS_PATH_ENDPOINT, {'fileId': fid}).get('obj') or {}).get('path') or ''
        if not base_url:
            continue
        plist = oss.fetch_plist(base_url)
        if not submission_file_id:
            submission_file_id = str(fid)
            submission_location = str(f.get('location') or '')
            plist_file = raw_dir / 'orig_info.plist.json'
            plist_file.write_text(json.dumps(plist, ensure_ascii=False, indent=2), encoding='utf-8')
            raw_plist_path = str(plist_file)
        for cmd in plist.get('cmds') or []:
            if not isinstance(cmd, list) or len(cmd) < 5:
                continue
            ctype = cmd[1]
            cmd_id = cmd[2]
            if ctype == 202 and isinstance(cmd[4], str) and cmd[4].strip():
                text_notes.append(cmd[4].strip())
            elif ctype == 201 and isinstance(cmd[4], list) and cmd[4]:
                fname = str(cmd[4][0])
                raw_bytes = oss.fetch_bytes(base_url, f'cmds/{fname}')
                page_idx = len(pages) + 1
                raw_path = raw_dir / f'p{page_idx}_{safe_filename(fname)}'
                raw_path.write_bytes(raw_bytes)
                prep_path = prep_dir / f'p{page_idx}.jpg'
                prep_pil, meta = _preprocess_one(
                    raw_bytes,
                    prep_path,
                    max_edge=args.max_edge,
                    quality=args.quality,
                    crop_desk=not args.no_crop,
                    deskew=not args.no_deskew,
                    enhance=args.enhance,
                    add_grid=args.grid,
                    templates=templates,
                )
                prepped_pils.append(prep_pil)
                pages.append({
                    'page': page_idx,
                    'cmd_id': cmd_id,
                    'orig_filename': fname,
                    'raw_path': str(raw_path),
                    'prepped_path': str(prep_path),
                    **meta,
                })

    stitched_path = ''
    stitched_paths: list[str] = []
    if args.stitch and len(prepped_pils) >= 2:
        chunk_sz = max(2, int(getattr(args, 'stitch_max_pages', 2) or 2))
        if len(prepped_pils) <= chunk_sz:
            stitched = _stitch_pages(prepped_pils, max_width=args.max_edge, start_page=1, total_pages=len(prepped_pils))
            sp = prep_dir / 'stitched.jpg'
            stitched.save(sp, format='JPEG', quality=args.quality, optimize=True)
            stitched_path = str(sp)
            stitched_paths.append(stitched_path)
        else:
            for part_idx, offset in enumerate(range(0, len(prepped_pils), chunk_sz), 1):
                chunk = prepped_pils[offset: offset + chunk_sz]
                if len(chunk) == 1:
                    stitched_paths.append(pages[offset]['prepped_path'])
                else:
                    stitched = _stitch_pages(
                        chunk, max_width=args.max_edge,
                        start_page=offset + 1, total_pages=len(prepped_pils),
                    )
                    sp = prep_dir / f'stitched_{part_idx}.jpg'
                    stitched.save(sp, format='JPEG', quality=args.quality, optimize=True)
                    stitched_paths.append(str(sp))
            stitched_path = stitched_paths[0] if stitched_paths else ''

    all_flags = sorted({fl for p in pages for fl in (p.get('quality') or {}).get('flags', [])})
    if not pages:
        all_flags.append('no_photos')

    return {
        'studentId': sid,
        'studentName': student_name or str(sid),
        'zuoyesId': zsid,
        'submission_file_id': submission_file_id,
        'submission_location': submission_location,
        'submission_files_count': len(sub_files),
        'raw_plist_path': raw_plist_path,
        'status': int(row.get('status') or 0),
        'tijiaoTime': row.get('tijiaoTime'),
        'photo_count': len(pages),
        'text_notes': text_notes,
        'assignment_notes': assignment_notes,
        'stitched_path': stitched_path,
        'stitched_paths': stitched_paths,
        'pages': pages,
        'flags': all_flags,
    }


def cmd_pull(args: argparse.Namespace) -> int:
    session = getattr(args, 'session', None) or _build_session(args.token)
    oss = OssReader(session)
    zid = args.zuoye_id.strip()

    detail = session.post(ZUOYE_DETAIL_ENDPOINT, {'zuoyeId': zid}).get('obj') or {}
    gid = detail.get('groupId')
    title = str(detail.get('title') or zid)
    if not gid:
        raise RuntimeError(f'无法获取作业 {zid} 的班级 groupId')

    score_data = fetch_scores(session, zid)
    name_map = {
        s.get('studentId'): str(s.get('studentName') or '')
        for s in (score_data.get('students') or [])
    }
    status_rows = session.post(ZUOYE_STATUS_ENDPOINT, {'zuoyeId': zid, 'groupId': gid}).get('obj') or []

    target_statuses = {11, 12, 13, 14, 99} if args.include_graded else ({11, 13} if args.include_revision else {11})
    selected = []
    stu_kw = (args.student or '').strip().lower()
    for row in status_rows:
        st = int(row.get('status') or 0)
        if st not in target_statuses:
            continue
        sname = name_map.get(row.get('studentId'), str(row.get('studentId')))
        if stu_kw and stu_kw not in sname.lower():
            continue
        selected.append((row, sname))

    # 按提交时间升序（和桌面端「按提交时间排序 / 去批改」默认顺序一致）
    ids = [str(row.get('studentId') or '') for row,_ in selected]
    if not all(ids) or len(ids) != len(set(ids)):
        raise ValueError('存在学生 ID 缺失或重复的提交，已暂停拉取')
    selected.sort(key=lambda pair: int(pair[0].get('tijiaoTime') or 0))
    if args.limit and args.limit > 0:
        selected = selected[: args.limit]

    out_dir = Path(args.out_dir).resolve() if args.out_dir else (REPO_ROOT / '.grading_work' / zid)
    out_dir.mkdir(parents=True, exist_ok=True)
    templates = _load_templates(Path(args.template_dir)) if args.template_dir else []

    students_out: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, min(6, args.workers))) as pool:
        futs = {
            pool.submit(_pull_student, session, oss, row, sname, out_dir, args, templates): idx
            for idx, (row, sname) in enumerate(selected)
        }
        ordered: dict[int, dict[str, Any]] = {}
        for fut in as_completed(futs):
            idx = futs[fut]
            ordered[idx] = fut.result()
        students_out = [ordered[i] for i in sorted(ordered)]

    # 结合全班提交页数中位数检测疑似漏页
    counts = [s['photo_count'] for s in students_out if s['photo_count'] > 0]
    median_pages = int(statistics.median(counts)) if counts else 0
    for s in students_out:
        if median_pages >= 2 and 0 < s['photo_count'] < median_pages:
            if 'possible_missing_pages' not in s['flags']:
                s['flags'].append('possible_missing_pages')

    quick_comments = fetch_quick_comments(session)
    assignment_notes: list[str] = []
    for s in students_out:
        for note in s.pop('assignment_notes', []) or []:
            if note and note not in assignment_notes:
                assignment_notes.append(note)

    manifest = {
        'zuoyeId': zid,
        'groupId': gid,
        'title': title,
        'assignment_notes': assignment_notes,
        'out_dir': str(out_dir),
        'pulled_at': int(time.time()),
        'student_count': len(students_out),
        'median_photo_count': median_pages,
        'quick_comments': quick_comments,
        'options': {
            'max_edge': args.max_edge,
            'grid': args.grid,
            'stitch': args.stitch,
            'stitch_max_pages': args.stitch_max_pages,
            'enhance': args.enhance,
            'templates_loaded': len(templates),
        },
        'students': students_out,
    }
    manifest_path = out_dir / 'manifest.json'
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')

    # 输出极简摘要（省 Token！）
    summary = {
        'manifest': str(manifest_path),
        'title': title,
        'assignment_notes': assignment_notes,
        'students': len(students_out),
        'median_pages': median_pages,
        'items': [
            {
                'idx': i + 1,
                'name': s['studentName'],
                'status': s['status'],
                'pages': s['photo_count'],
                'flags': s['flags'],
                'view': (
                    s['stitched_paths']
                    if len(s.get('stitched_paths') or []) > 1
                    else (s['stitched_path'] or [p['prepped_path'] for p in s['pages']])
                ),
            }
            for i, s in enumerate(students_out)
        ],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


def cmd_quick_comments(args: argparse.Namespace) -> int:
    session = getattr(args, 'session', None) or _build_session(args.token)
    print(json.dumps(fetch_quick_comments(session), ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description='爱问云拍照作业只读拉取与零 Token 图像预处理')
    p.add_argument('--token', default='', help='可选登录态 token（默认只读扫描爱问云桌面客户端）')
    sub = p.add_subparsers(dest='cmd', required=True)

    p_qc = sub.add_parser('quick-comments', help='拉取教师已保存的快捷评语')
    p_qc.set_defaults(func=cmd_quick_comments)

    p_list = sub.add_parser('list', help='列出近期待批改作业框')
    p_list.add_argument('--days', type=int, default=14, help='回溯天数（默认 14）')
    p_list.add_argument('--all', action='store_true', help='包含已批完的作业')
    p_list.add_argument('--keyword', default='', help='标题或班级名关键词过滤')
    p_list.add_argument('--limit', type=int, default=20, help='最多返回条数')
    p_list.set_defaults(func=cmd_list)

    p_pull = sub.add_parser('pull', help='拉取指定作业待批改原图并执行预处理与质检')
    p_pull.add_argument('--zuoye-id', required=True, help='作业框 zuoyeId')
    p_pull.add_argument('--out-dir', default='', help='输出目录（默认 .grading_work/<zuoyeId>）')
    p_pull.add_argument('--student', default='', help='只拉取姓名/学号包含该关键字的学生')
    p_pull.add_argument('--limit', type=int, default=0, help='最多拉取前 N 名学生（0=全部）')
    p_pull.add_argument('--include-graded', action='store_true', help='同时包含已批改学生')
    p_pull.add_argument('--include-revision', action='store_true', help='同时包含已订正待再批学生（status=13）')
    p_pull.add_argument('--max-edge', type=int, default=1280, help='审阅图长边上限（默认 1280 省 Token）')
    p_pull.add_argument('--quality', type=int, default=82, help='审阅图 JPEG 压缩质量（默认 82）')
    p_pull.add_argument('--grid', action='store_true', help='叠加淡色 10x10 百分比网格辅助读出印章坐标')
    p_pull.add_argument('--stitch', action='store_true', help='多页竖拼成紧凑审阅图（默认每张最多拼 2 页防模糊）')
    p_pull.add_argument('--stitch-max-pages', type=int, default=2, help='单张拼图最多包含页数（默认 2，防长图变糊）')
    p_pull.add_argument('--enhance', choices=('auto', 'always', 'off'), default='auto',
                        help='去阴影淡字增强策略（默认 auto：仅暗/低对比度图触发）')
    p_pull.add_argument('--no-crop', action='store_true', help='禁用自动切桌边')
    p_pull.add_argument('--no-deskew', action='store_true', help='禁用自动微倾斜纠偏')
    p_pull.add_argument('--template-dir', default='', help='可选空白讲义 PDF/图片目录，用于对齐与缺页覆盖率检测')
    p_pull.add_argument('--workers', type=int, default=4, help='并发拉取与处理线程数（默认 4）')
    p_pull.set_defaults(func=cmd_pull)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == '__main__':
    raise SystemExit(main())
