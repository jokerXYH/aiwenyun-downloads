#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""爱问云纯接口批注上传与正式提交脚本（脱离模拟鼠标，单份目标 1~3 秒）。

完整实现桌面端纯 HTTP 链路：
1. POST yxt/servlet/sts/getTeacherHomeworkUploadToken -> 获取隔离 temp/ 上传凭证
2. 阿里云 OSS PUT（纯标准库 HMAC-SHA1）：
   - rcmds/<fname>（仅变更页，x-oss-object-acl: public-read）
   - info.plist（gzip 往返校验后上传，Content-Type: application/json + Content-Encoding: gzip，私有 ACL）
3. POST yxt/servlet/zuoye/pigai/start -> 获取批改锁（不抢占他人批改）
4. POST yxt/servlet/zuoye/pigai（订正单走 zaipigai）-> 原子合并 temp/ 并更新成绩、评语、状态
5. POST yxt/servlet/zuoye/pigai/stop -> 释放批改锁并回读 zuoyesDetail 校验落库

内置三重安全模式：
- --mode dry-run   （默认）纯本地校验 gzip 与提交载荷，绝不发任何写请求；
- --mode stage-only 仅上传至隔离 temp/ 路径并回读验证，绝不调用 pigai 提交接口；
- --mode commit     正式提交（必须显式附加 --confirm-commit，默认拒绝覆写已批改作业）。
"""

from __future__ import annotations

import argparse
import base64
import email.utils
import gzip
import http.client
import hashlib
import hmac
import json
import mimetypes
import ssl
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import certifi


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
import precision
from session_access import GradingSession as ApiSession  # noqa: E402

BASE_URL = 'https://www.aiwenyun.cn/'
UPLOAD_TOKEN_EP = 'yxt/servlet/sts/getTeacherHomeworkUploadToken'
ZUOYES_DETAIL_EP = 'yxt/servlet/zuoye/zuoyesDetail'
LOCK_INFO_EP = 'yxt/servlet/zuoye/pigai/lockInfo'
START_PIGAI_EP = 'yxt/servlet/zuoye/pigai/start'
STOP_PIGAI_EP = 'yxt/servlet/zuoye/pigai/stop'
PIGAI_EP = 'yxt/servlet/zuoye/pigai'
ZAIPIGAI_EP = 'yxt/servlet/zuoye/zaipigai'


def _verify_local_gzip(plist_path: Path, gz_path: Path) -> tuple[bytes, bytes]:
    raw_bytes = plist_path.read_bytes()
    if gz_path.is_file():
        gz_bytes = gz_path.read_bytes()
    else:
        gz_bytes = gzip.compress(raw_bytes, compresslevel=3)
    if len(gz_bytes) < 2 or gz_bytes[0] != 0x1F or gz_bytes[1] != 0x8B:
        raise RuntimeError(f'{gz_path} 缺少 gzip 魔数头（0x1f 0x8b）')
    if gzip.decompress(gz_bytes) != raw_bytes:
        raise RuntimeError(f'{gz_path} 往返解压与 info.plist 不一致，已拦截上传')
    # 校验 JSON 可解析且含非空 cmds / rcmds
    parsed = json.loads(raw_bytes.decode('utf-8'))
    if not isinstance(parsed.get('cmds'), list) or not isinstance(parsed.get('rcmds'), list):
        raise RuntimeError('info.plist 缺少有效的 cmds/rcmds 数组，已拦截上传')
    return raw_bytes, gz_bytes


def _oss_put_v1(
    sts_info: dict[str, Any],
    rel_path: str,
    data: bytes,
    content_type: str,
    *,
    content_encoding: str = '',
    acl: str = '',
    ctx: ssl.SSLContext,
    timeout: float = 25.0,
) -> tuple[int, str]:
    bucket = str(sts_info['bucket'])
    region = str(sts_info['region'])
    domain = str(sts_info.get('domain') or 'aliyuncs.com')
    host = f'{bucket}.{region}.{domain}'
    upload_path = str(sts_info['uploadPath']).rstrip('/')
    obj_key = f'{upload_path}/{rel_path.lstrip("/")}'

    date_hdr = email.utils.formatdate(usegmt=True)
    oss_headers: dict[str, str] = {'x-oss-security-token': str(sts_info['stsToken'])}
    if acl:
        oss_headers['x-oss-object-acl'] = acl
    canon_oss = ''.join(f'{k}:{v}\n' for k, v in sorted(oss_headers.items()))
    canon_res = f'/{bucket}/{obj_key}'
    s2s = f'PUT\n\n{content_type}\n{date_hdr}\n{canon_oss}{canon_res}'
    sig = base64.b64encode(
        hmac.new(str(sts_info['accessKeySecret']).encode('utf-8'), s2s.encode('utf-8'), hashlib.sha1).digest()
    ).decode('ascii')

    headers: dict[str, str] = {
        'Date': date_hdr,
        'Content-Type': content_type,
        'Authorization': f'OSS {sts_info["accessKeyId"]}:{sig}',
        'User-Agent': 'Mozilla/5.0',
        **oss_headers,
    }
    if content_encoding:
        headers['Content-Encoding'] = content_encoding

    url = f'https://{host}/{urllib.parse.quote(obj_key)}'
    req = urllib.request.Request(url, data=data, headers=headers, method='PUT')
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return int(resp.status), obj_key


def _oss_get_v1(
    sts_info: dict[str, Any],
    obj_key: str,
    *,
    ctx: ssl.SSLContext,
    timeout: float = 15.0,
) -> tuple[int, bytes, str]:
    bucket = str(sts_info['bucket'])
    region = str(sts_info['region'])
    domain = str(sts_info.get('domain') or 'aliyuncs.com')
    host = f'{bucket}.{region}.{domain}'
    expires = str(int(time.time()) + 300)
    canon = f'/{bucket}/{obj_key}?security-token={sts_info["stsToken"]}'
    sig = base64.b64encode(
        hmac.new(str(sts_info['accessKeySecret']).encode('utf-8'),
                 f'GET\n\n\n{expires}\n{canon}'.encode('utf-8'), hashlib.sha1).digest()
    ).decode('ascii')
    qs = urllib.parse.urlencode({
        'OSSAccessKeyId': str(sts_info['accessKeyId']),
        'Expires': expires,
        'Signature': sig,
        'security-token': str(sts_info['stsToken']),
    })
    url = f'https://{host}/{urllib.parse.quote(obj_key)}?{qs}'
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return int(resp.status), resp.read(), str(resp.headers.get('Content-Encoding') or '')


def upload_draft_to_temp_oss(
    session: ApiSession,
    draft: dict[str, Any],
    *,
    verify_readback: bool = True,
) -> dict[str, Any]:
    """申请隔离 temp/ 凭证，依次上传 rcmds 图片（public-read）与 gzip info.plist（private）。"""

    plist_path = Path(draft['info_plist_path'])
    gz_path = Path(draft['info_plist_gz_path'])
    raw_bytes, gz_bytes = _verify_local_gzip(plist_path, gz_path)

    zsid = str(draft['zuoyesId'])
    fid = str(draft['fileId'])
    if not zsid or not fid:
        raise RuntimeError(f'草稿缺少 zuoyesId 或 fileId：{draft.get("studentName")}')

    tok_resp = session.post(UPLOAD_TOKEN_EP, {
        'optType': 0,
        'contentType': 0,
        'zuoyeId': zsid,
        'fileId': fid,
    })
    obj = tok_resp.get('obj') or {}
    sts = obj.get('stsToken') or {}
    upload_token = str(obj.get('uploadToken') or '')
    upload_path = str(sts.get('uploadPath') or '').rstrip('/')
    if not upload_token or not upload_path.startswith('temp/'):
        raise RuntimeError(f'上传凭证异常（uploadPath={upload_path!r}），已拒绝上传以保护正式目录')

    ctx = ssl.create_default_context(cafile=certifi.where())
    uploaded: list[dict[str, Any]] = []

    # 1. 先上传变更图片 rcmds/<fname>（public-read）
    for img_str in (draft.get('rcmds_files') or []):
        img_path = Path(img_str)
        if not img_path.is_file():
            raise RuntimeError(f'缺少待上传红笔/旋转图片：{img_path}')
        ctype = mimetypes.guess_type(img_path.name)[0] or 'image/jpeg'
        img_bytes = img_path.read_bytes()
        st, key = _oss_put_v1(sts, f'rcmds/{img_path.name}', img_bytes, ctype, acl='public-read', ctx=ctx)
        if st not in (200, 201):
            raise RuntimeError(f'上传 {img_path.name} 失败：HTTP {st}')
        uploaded.append({'rel': f'rcmds/{img_path.name}', 'bytes': len(img_bytes), 'http': st, 'acl': 'public-read'})

    # 2. 最后上传 gzip 后的 info.plist（private + Content-Encoding: gzip）
    st_p, key_p = _oss_put_v1(
        sts, 'info.plist', gz_bytes, 'application/json',
        content_encoding='gzip', ctx=ctx,
    )
    if st_p not in (200, 201):
        raise RuntimeError(f'上传 info.plist 失败：HTTP {st_p}')
    uploaded.append({'rel': 'info.plist', 'bytes': len(gz_bytes), 'http': st_p, 'encoding': 'gzip'})

    readback_ok = None
    if verify_readback:
        st_g, got_bytes, ce = _oss_get_v1(sts, key_p, ctx=ctx)
        dec = gzip.decompress(got_bytes) if got_bytes[:2] == b'\x1f\x8b' else got_bytes
        readback_ok = (st_g == 200 and dec == raw_bytes)
        if not readback_ok:
            raise RuntimeError(f'OSS 回读校验失败（HTTP {st_g}, ce={ce!r}），已中断提交')

    return {
        'location': upload_path,
        'uploadToken': upload_token,
        'uploaded': uploaded,
        'readback_ok': readback_ok,
    }


def _adapt_payload_for_status(base_payload: dict[str, Any], cur_status: int) -> tuple[str, dict[str, Any]]:
    """按学生当前作业状态决定走 pigai 还是 zaipigai，并对齐订正字段名。"""

    payload = dict(base_payload)
    if cur_status == 13:  # 已订正待再批
        payload['score_dz'] = payload.pop('score', -1)
        payload['grade_dz'] = payload.pop('grade', '-')
        payload['comment_dz'] = payload.pop('comment', '')
        payload['gradeRevScore'] = payload.pop('gradeScore', 0)
        return ZAIPIGAI_EP, payload
    return PIGAI_EP, payload


def process_one(
    session: ApiSession | None,
    draft: dict[str, Any],
    *,
    mode: str,
    allow_regrade: bool,
    ignore_lock: bool,
    audit_path: Path | None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    sname = str(draft.get('studentName') or '')
    zsid = str(draft.get('zuoyesId') or '')
    plist_path = Path(draft['info_plist_path'])
    gz_path = Path(draft['info_plist_gz_path'])

    # 本地必检：info.plist gzip 往返校验 + rcmds 文件存在性
    raw_bytes, gz_bytes = _verify_local_gzip(plist_path, gz_path)
    missing_imgs = [p for p in (draft.get('rcmds_files') or []) if not Path(p).is_file()]
    if missing_imgs:
        raise RuntimeError(f'{sname} 缺少本地 rcmds 图片：{missing_imgs}')

    base_payload = dict(draft['pigai_payload_template'])
    if mode == 'dry-run':
        return {
            'studentName': sname,
            'zuoyesId': zsid,
            'mode': 'dry-run',
            'local_verify': 'ok',
            'info_plist_bytes': len(raw_bytes),
            'info_plist_gz_bytes': len(gz_bytes),
            'rcmds_files': [Path(p).name for p in (draft.get('rcmds_files') or [])],
            'payload_preview': base_payload,
            'elapsed_s': round(time.perf_counter() - t0, 3),
        }

    assert session is not None
    if mode == 'stage-only':
        up = upload_draft_to_temp_oss(session, draft, verify_readback=True)
        return {
            'studentName': sname,
            'zuoyesId': zsid,
            'mode': 'stage-only',
            'temp_location': up['location'],
            'uploaded': up['uploaded'],
            'readback_ok': up['readback_ok'],
            'committed': False,
            'elapsed_s': round(time.perf_counter() - t0, 3),
        }

    # mode == 'commit'
    if not audit_path:
        raise ValueError('提交需要审计目录')
    precision.validate(draft, audit_path.parent)
    before_det = session.post(ZUOYES_DETAIL_EP, {'zuoyesId': zsid}).get('obj') or {}
    before_zy = before_det.get('zuoyes') or {}
    cur_status = int(before_zy.get('status') or 0)
    current = [str(f.get('_id')) for f in before_det.get('files', []) if int(f.get('genFrom') or 0) == 110]
    if (not current or current[-1] != str(draft['fileId']) or cur_status not in (11,12,13,14,99)
            or (draft.get('submission_time') and before_zy.get('tijiaoTime') and str(draft['submission_time']) != str(before_zy['tijiaoTime']))
            or str(before_zy.get('studentId',draft['studentId'])) != str(draft['studentId'])
            or str(before_zy.get('_id', zsid)) != str(zsid)):
        raise ValueError('线上学生、状态或原件已变化，请重新拉取')
    if cur_status in (11,13) and draft.get('status') and cur_status != int(draft['status']):
        raise ValueError('订正状态已变化，请重新拉取后复核')
    if cur_status in (12, 14, 99) and not allow_regrade:
        return {
            'studentName': sname,
            'zuoyesId': zsid,
            'mode': 'commit',
            'skipped': True,
            'reason': f'学生当前状态为 {cur_status}（已批改），未传 --allow-regrade 已保护跳过',
            'elapsed_s': round(time.perf_counter() - t0, 3),
        }

    # 先查 lockInfo（调用 startPiGai 前检查是否已被他人锁定；startPiGai 本身会返回当前持锁人即自己）
    lock = session.post(LOCK_INFO_EP, {'zuoyesId': zsid})
    if str(lock.get('code')) != '0' or 'obj' not in lock or not isinstance(lock['obj'], (dict,type(None))):
        raise ValueError('无法确认批改锁，暂停提交')
    if any((lock.get('obj') or {}).get(k) for k in ('pigaiUserName','pigaiUserId')):
        return dict(studentName=sname, zuoyesId=zsid, skipped=True, reason='正在被批改，请关闭批改窗口后重试')

    # 获取批改锁
    release_failed = False
    try:
        session.post(START_PIGAI_EP, {'zuoyesId': zsid})
        up = upload_draft_to_temp_oss(session, draft, verify_readback=True)
        endpoint, payload = _adapt_payload_for_status(base_payload, cur_status)
        payload['location'] = up['location']
        payload['uploadToken'] = up['uploadToken']
        payload['pigaiStartTime'] = int(time.time() * 1000)

        try:
            submit_resp = session.post(endpoint, payload)
        except (OSError, TimeoutError, http.client.HTTPException):
            submit_resp = {}
    finally:
        try:
            session.post(STOP_PIGAI_EP, {'zuoyesId': zsid})
        except Exception:
            # pigai 提交成功后服务端会自动释放批改锁，此时 pigai/stop 可能返回 code=7；
            # 通过只读 lockInfo 二次确认当前确已无锁，避免误报解锁失败中断提交。
            try:
                chk = session.post(LOCK_INFO_EP, {'zuoyesId': zsid})
                held = bool(any((chk.get('obj') or {}).get(k) for k in ('pigaiUserName', 'pigaiUserId')))
                release_failed = str(chk.get('code')) != '0' or held
            except Exception:
                release_failed = True

    # 立即只读回读验证落库状态
    after_det = session.post(ZUOYES_DETAIL_EP, {'zuoyesId': zsid}).get('obj') or {}
    after_zy = after_det.get('zuoyes') or {}
    suffix = '_dz' if cur_status == 13 else ''
    score = after_zy.get('score'+suffix, after_zy.get('score'))
    comment = after_zy.get('comment'+suffix, after_zy.get('comment'))
    verified = (int(after_zy.get('status') or 0) in ((14,99) if suffix and base_payload['revise'] else
                (99,) if base_payload['revise'] else (12,))
                and str(score) == str(base_payload['score'])
                and str(comment or '').strip() == str(base_payload['comment'] or '').strip()
                and str(submit_resp.get('code')) == '0')
    result = {
        'verified': verified, 'release_failed': release_failed, 'revision': draft['revision'],
        'studentName': sname,
        'zuoyesId': zsid,
        'mode': 'commit',
        'endpoint': endpoint,
        'code': submit_resp.get('code'),
        'reqId': submit_resp.get('reqId'),
        'status_before': cur_status,
        'status_after': after_zy.get('status'),
        'score_after': score,
        'comment_after': str(comment or '')[:80],
        'uploaded_files': len(up['uploaded']),
        'elapsed_s': round(time.perf_counter() - t0, 3),
    }
    if audit_path is not None:
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        with audit_path.open('a', encoding='utf-8') as fh:
            fh.write(json.dumps({**result, 'ts': int(time.time())}, ensure_ascii=False) + '\n')
    if not verified or release_failed:
        raise RuntimeError('提交结果或解锁未确认，请核对线上状态，避免重复提交')
    return result


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description='爱问云纯接口批注上传与正式提交（支持 dry-run / stage-only / commit）')
    p.add_argument('--drafts-index', required=True, help='build_annotation.py 生成的 drafts_index.json')
    p.add_argument('--student', default='', help='仅处理指定姓名/学号的学生（强烈建议首次 commit 先单人验证）')
    p.add_argument('--mode', choices=('dry-run', 'stage-only', 'commit'), default='dry-run',
                   help='执行模式：dry-run（默认本地校验）/ stage-only（仅上传隔离 temp 验证）/ commit（正式提交）')
    p.add_argument('--confirm-commit', action='store_true', help='正式提交二次确认开关（--mode commit 必填）')
    p.add_argument('--allow-regrade', action='store_true', help='允许重新提交已批改（status=12/14/99）的作业')
    p.add_argument('--ignore-lock', action='store_true', help='忽略批改锁占用提示（仅限确认是本人桌面端打开时使用）')
    p.add_argument('--force-skipped', action='store_true', help='强制包含 skip=true 的草稿')
    p.add_argument('--token', default='', help='可选登录态 token（默认只读扫描爱问云桌面客户端）')
    args = p.parse_args(argv)

    if args.mode == 'commit' and not args.confirm_commit:
        raise SystemExit('安全拦截：正式提交必须同时传入 --mode commit --confirm-commit')

    index_path = Path(args.drafts_index).resolve()
    index_obj = json.loads(index_path.read_text(encoding='utf-8'))
    drafts = index_obj.get('drafts') or []

    kw = (args.student or '').strip()
    if kw and sum(kw in (str(d.get('studentName')), str(d.get('studentId'))) for d in drafts) != 1:
        raise ValueError('学生匹配不唯一，请指定准确 ID')
    targets = []
    held_for_review = []
    for d in drafts:
        sname = str(d.get('studentName') or '')
        sid = str(d.get('studentId') or '')
        if kw and kw != sname and kw != sid:
            continue
        if d.get('skip') and not args.force_skipped:
            held_for_review.append({
                'studentName': sname,
                'zuoyesId': d.get('zuoyesId'),
                'hold_reason': d.get('hold_reason') or '已保存本地批注草稿，暂不正式提交（留给老师验证）',
                'draft_dir': d.get('draft_dir'),
            })
            continue
        targets.append(d)

    if not targets:
        if held_for_review:
            print(json.dumps({
                'mode': args.mode,
                'count': 0,
                'results': [],
                'skipped_for_review': held_for_review,
            }, ensure_ascii=False, indent=2))
            return 0
        raise SystemExit(f'未匹配到待处理草稿（student={kw!r}）')

    session = None
    if args.mode in ('stage-only', 'commit'):
        tok = (args.token or '').strip() or scan_token()
        session = ApiSession(BASE_URL, tok, timeout=20.0)

    audit_path = index_path.parent.parent / 'submit_audit.jsonl'
    results = []
    for d in targets:
        res = process_one(
            session, d, mode=args.mode,
            allow_regrade=args.allow_regrade,
            ignore_lock=args.ignore_lock,
            audit_path=audit_path if args.mode == 'commit' else None,
        )
        results.append(res)

    print(json.dumps({
        'mode': args.mode,
        'count': len(results),
        'results': results,
        'skipped_for_review': held_for_review,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
