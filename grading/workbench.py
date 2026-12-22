#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""爱问云「改作业」本地批改工作台 HTTP 服务。

功能：
1. 自动扫描本机 ai-yxt.exe 登录态，拉取近期作业框并按班级/类型分类；
2. 一键后台拉取指定作业框待批改原图、预处理拼图与质检（零 Token）；
3. 融合本地 .grading_work/<zuoyeId>/ 的 manifest / grading_plan / drafts / submit_audit；
4. 在网页看板中修改单题判定、旋转页面、微调印章、编辑评语/分数/跳过状态后，
   实时写回 grading_plan.json 并重建 info.plist.gz 与所见即所得预演图；
5. 支持单人一键正式提交与当前班绿灯学生一键批量提交（严格二次确认 + 锁保护 + 回读审计）；
6. 支持一键统计与清理历史作业缓存，避免占用过多硬盘空间。
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import shutil
import socket
import sys
import threading
import time
import traceback
import urllib.parse
import uuid
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


def _find_repo_root() -> Path:
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    for parent in HERE.parents:
        if (parent / 'net.py').is_file() and (parent / 'banshu_export.py').is_file():
            return parent
    return HERE.parent


REPO_ROOT = _find_repo_root()
WEB_DIR = HERE / 'web'
WORK_ROOT = REPO_ROOT / '.grading_work'

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from banshu_export import scan_token  # noqa: E402
from homework_export import (  # noqa: E402
    fetch_homeworks,
    homework_group,
    homework_title,
)
from net import ApiSession  # noqa: E402

import precision
import session_access
import ai_engine  # noqa: E402
import answer_store  # noqa: E402
import api_submit  # noqa: E402
import build_annotation  # noqa: E402
import fetch_and_prep  # noqa: E402
from concurrent.futures import ThreadPoolExecutor, as_completed, CancelledError  # noqa: E402

BASE_URL = 'https://www.aiwenyun.cn/'
ZUOYE_ID_RE = re.compile(r'^[0-9a-f]{24}$', re.IGNORECASE)

# 全局线程锁与后台任务状态
_DATA_LOCK = threading.RLock()
_TASKS_LOCK = threading.Lock()
_CANCEL = {}
_STAGES = ('read','grade','verify','review','save')
_TASKS: dict[str, dict[str, Any]] = {}
_SESSION_LOCK = threading.Lock()
_CACHED_TOKEN: str = ''
_CACHED_TOKEN_TS: float = 0.0
_SERVER_REF: ThreadingHTTPServer | None = None


_ROOT = WORK_ROOT
_VAULT = _ROOT / 'mobile.bin'
_ACCOUNT = {}
_PROFILE = uuid.uuid4().hex
_SWITCH = threading.RLock()


def _activate(account):
    global _ACCOUNT, WORK_ROOT, _PROFILE, _CACHED_TOKEN
    _ACCOUNT = account
    _CACHED_TOKEN = ''
    _PROFILE = uuid.uuid4().hex
    _TASKS.clear()
    WORK_ROOT = _ROOT / 'answer_library' / 'accounts' / account['key'] if account else _ROOT
    WORK_ROOT.mkdir(parents=True, exist_ok=True)
    ai_engine.WORK_ROOT = answer_store.WORK_ROOT = WORK_ROOT
    ai_engine.SETTINGS_PATH = WORK_ROOT / 'ai_settings.json'
    lib = WORK_ROOT / 'answer_library'
    answer_store.LIB_ROOT = lib
    answer_store.LIB_KEYS_DIR = lib / 'keys'
    answer_store.LIB_PDFS_DIR = lib / 'pdfs'
    answer_store.LIB_KEYS_INDEX = lib / 'keys_index.json'
    answer_store.LIB_PDFS_INDEX = lib / 'pdfs_index.json'


def _get_session(force_refresh=False):
    global _CACHED_TOKEN, _CACHED_TOKEN_TS
    with _SESSION_LOCK:
        if _ACCOUNT:
            if not _ACCOUNT.get('token'):
                raise ValueError('移动会话不可用，请手动重新登录')
            return session_access.GradingSession(BASE_URL, _ACCOUNT['token'], version=session_access.VERSION, timeout=20)
        if not _CACHED_TOKEN or force_refresh or time.time() - _CACHED_TOKEN_TS >= 1800:
            _CACHED_TOKEN = scan_token()
            _CACHED_TOKEN_TS = time.time()
        return session_access.GradingSession(BASE_URL, _CACHED_TOKEN, timeout=20)


def _with_session(fn):
    return fn(_get_session())


def _classify_kind(title: str) -> str:
    t = str(title or '')
    if '预习' in t:
        return '课前预习'
    if '巩固' in t:
        return '课后巩固'
    if '出门测' in t or '小测' in t or '测试' in t:
        return '课堂测验'
    return '其他作业'


def _read_json_safe(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return None


def _read_audit_map(zuoye_dir: Path) -> dict[str, dict[str, Any]]:
    """读取 submit_audit.jsonl，返回 {zuoyesId: 最新成功提交记录}。"""

    audit_path = zuoye_dir / 'submit_audit.jsonl'
    out: dict[str, dict[str, Any]] = {}
    if not audit_path.is_file():
        return out
    try:
        for line in audit_path.read_text(encoding='utf-8').splitlines():
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            if str(rec.get('code')) == '0' and rec.get('verified', True) and rec.get('zuoyesId'):
                out[str(rec['zuoyesId'])] = rec
    except Exception:
        pass
    return out


def _dir_size_bytes(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for root, _dirs, files in os.walk(path):
        for fn in files:
            try:
                total += (Path(root) / fn).stat().st_size
            except OSError:
                pass
    return total


def _summarize_local_zuoye(zid: str) -> dict[str, Any]:
    zdir = WORK_ROOT / zid
    manifest = _read_json_safe(zdir / 'manifest.json')
    plan = _read_json_safe(zdir / 'grading_plan.json')
    drafts_index = _read_json_safe(zdir / 'drafts' / 'drafts_index.json')
    audit_map = _read_audit_map(zdir)

    pulled = manifest is not None
    has_plan = plan is not None and bool(plan.get('students'))
    has_drafts = drafts_index is not None and bool(drafts_index.get('drafts'))

    red = yellow = green = skipped = ready_to_submit = submitted = 0
    stu_by_id = {str(s.get('studentId')): s for s in ((manifest or {}).get('students') or [])}
    drafts = {str(d['studentId']):d for d in (drafts_index or {}).get('drafts',[])}

    if has_plan:
        for ps in plan.get('students') or []:
            ms = stu_by_id.get(str(ps.get('studentId')))
            zsid = str((ms or {}).get('zuoyesId') or '')
            light = str(ps.get('traffic_light') or 'green').lower()
            if light == 'red':
                red += 1
            elif light == 'yellow':
                yellow += 1
            else:
                green += 1
            is_sub = zsid in audit_map or int((ms or {}).get('status') or 0) in (12, 14, 99)
            if is_sub:
                submitted += 1
            elif str(ps.get('studentId')) not in drafts:
                continue
            elif drafts[str(ps['studentId'])].get('skip') or not drafts[str(ps['studentId'])].get('revision'):
                skipped += 1
            else:
                ready_to_submit += 1

    return {
        'pulled': pulled,
        'pulled_count': int((manifest or {}).get('student_count') or 0),
        'pulled_at': int((manifest or {}).get('pulled_at') or 0),
        'has_plan': has_plan,
        'has_drafts': has_drafts,
        'counts': {
            'red': red,
            'yellow': yellow,
            'green': green,
            'skipped': skipped,
            'ready': ready_to_submit,
            'submitted': submitted,
        },
        'title': str((manifest or {}).get('title') or (plan or {}).get('title') or ''),
        'assignment_notes': (manifest or {}).get('assignment_notes') or [],
    }


def _list_homeworks(days: int = 14, include_all: bool = False) -> dict[str, Any]:
    online_ok = True
    online_err = ''
    remote_rows: list[dict[str, Any]] = []
    try:
        def _fetch(sess: ApiSession):
            now_ms = int(time.time() * 1000)
            from_ms = now_ms - max(1, int(days)) * 86400 * 1000 if days > 0 else 0
            return fetch_homeworks(sess, from_ms, now_ms, on_log=lambda _m: None)

        remote_rows = _with_session(_fetch)
    except Exception as exc:
        online_ok = False
        online_err = str(exc)

    items_by_id: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    for row in remote_rows:
        zid = str(row.get('zuoyeId') or row.get('id') or '').strip()
        if not zid:
            continue
        title = homework_title(row)
        group = homework_group(row) or '未分组班级'
        tijiao = int(row.get('tijiaoNum') or 0)
        pigai = int(row.get('pigaiNum') or 0)
        ungraded = max(0, tijiao - pigai)
        local = _summarize_local_zuoye(zid)
        if not include_all and ungraded == 0 and not local['pulled']:
            continue
        items_by_id[zid] = {
            'zuoyeId': zid,
            'groupId': row.get('groupId'),
            'groupName': group,
            'title': title,
            'kind': _classify_kind(title),
            'ungraded': ungraded,
            'submitted_remote': tijiao,
            'graded_remote': pigai,
            'total_students': int(row.get('zuoyesNum') or 0),
            'createTime': int(row.get('createTime') or 0),
            'local': local,
        }
        order.append(zid)

    # 补充仅存在本地 .grading_work/<24位hex> 的作业（离线或早于 days 天时也能查看）
    if WORK_ROOT.is_dir():
        for child in sorted(WORK_ROOT.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if not child.is_dir() or not ZUOYE_ID_RE.match(child.name):
                continue
            zid = child.name
            if zid in items_by_id:
                continue
            local = _summarize_local_zuoye(zid)
            if not local['pulled'] and not local['has_plan']:
                continue
            title = local['title'] or zid
            items_by_id[zid] = {
                'zuoyeId': zid,
                'groupId': None,
                'groupName': '本地已缓存',
                'title': title,
                'kind': _classify_kind(title),
                'ungraded': max(0, local['pulled_count'] - local['counts']['submitted']),
                'submitted_remote': local['pulled_count'],
                'graded_remote': local['counts']['submitted'],
                'total_students': local['pulled_count'],
                'createTime': local['pulled_at'] * 1000,
                'local': local,
            }
            order.append(zid)

    items = [items_by_id[zid] for zid in order]
    groups = sorted({it['groupName'] for it in items})
    return {
        'online': online_ok,
        'online_error': online_err,
        'days': days,
        'groups': groups,
        'items': items,
        'work_root': str(WORK_ROOT),
    }


def _img_url(abs_path: str | Path) -> str:
    p = Path(abs_path)
    if not p.is_file():
        return ''
    try:
        rel = p.resolve().relative_to(WORK_ROOT.resolve())
    except ValueError:
        return ''
    mtime = int(p.stat().st_mtime * 1000)
    return f'/api/img?rel={urllib.parse.quote(rel.as_posix())}&v={mtime}'


def _default_plan_student(mstu: dict[str, Any]) -> dict[str, Any]:
    flags = set(mstu.get('flags') or [])
    is_red = bool({'possible_missing_pages', 'blurry', 'no_photos'} & flags)
    hold = ''
    if 'possible_missing_pages' in flags:
        hold = '疑似漏页（页数少于全班中位数）'
    elif 'blurry' in flags:
        hold = '照片模糊，请核查'
    elif 'no_photos' in flags:
        hold = '未检测到提交照片'
    return {
        'studentId': mstu.get('studentId'),
        'studentName': mstu.get('studentName'),
        'traffic_light': 'red' if is_red else 'yellow',
        'confidence': 'photo_bad' if is_red else 'low',
        'skip': is_red,
        'hold_reason': hold,
        'grade': '-',
        'needs_revision': False,
        'coord_space': 'prepped',
        'comment': '',
        'questions': [],
        'stamps': [],
        'pen_strokes': [],
        'page_transforms': [],
    }


def _get_homework_detail(zid: str) -> dict[str, Any]:
    zdir = WORK_ROOT / zid
    manifest = _read_json_safe(zdir / 'manifest.json')
    plan = _read_json_safe(zdir / 'grading_plan.json')
    drafts_index = _read_json_safe(zdir / 'drafts' / 'drafts_index.json')
    audit_map = _read_audit_map(zdir)

    if not manifest:
        return {
            'zuoyeId': zid,
            'pulled': False,
            'has_plan': False,
            'title': zid,
            'students': [],
            'quick_prefix': '本次作业的错题题号为：',
            'assignment_notes': [],
        }

    qcs = manifest.get('quick_comments') or []
    quick_prefix = str(qcs[0].get('content') or '本次作业的错题题号为：') if qcs and isinstance(qcs[0], dict) else '本次作业的错题题号为：'

    plan_by_id = {str(s.get('studentId')): s for s in ((plan or {}).get('students') or [])}
    draft_by_id = {str(d.get('studentId')): d for d in ((drafts_index or {}).get('drafts') or [])}

    students_out: list[dict[str, Any]] = []
    version = precision.answer_version(zdir)
    for mstu in manifest.get('students') or []:
        sid = str(mstu.get('studentId'))
        sname = str(mstu.get('studentName') or sid)
        zsid = str(mstu.get('zuoyesId') or '')
        pstu = plan_by_id.get(sid)
        has_stu_plan = bool(pstu and (pstu.get('questions') or pstu.get('stamps')))
        pstu_eff = dict(pstu) if pstu else _default_plan_student(mstu)
        draft = draft_by_id.get(sid)
        audit = audit_map.get(zsid)
        if int(mstu.get('status') or 0) == 13 and (audit or {}).get('status_before') != 13:
            audit = None
        invalid = ''
        if draft and (not draft.get('revision') or draft.get('fileId') != mstu.get('submission_file_id')
                      or draft.get('zuoyesId') != zsid or draft.get('answer_version') != version
                      or draft.get('plan_hash') != precision.digest(pstu)):
            invalid = '原件、答案或计划已变化，请重新核对并保存'

        pages_view: list[dict[str, Any]] = []
        pv_map = (draft or {}).get('preview_paths') or {}
        for p in mstu.get('pages') or []:
            pno = int(p.get('page', 1))
            pv_path = pv_map.get(str(pno)) or ''
            pages_view.append({
                'page': pno,
                'orig_size': p.get('orig_size'),
                'prepped_size': p.get('prepped_size'),
                'flags': (p.get('quality') or {}).get('flags') or [],
                'hd_url': _img_url(p.get('hd_path') or p.get('prepped_path') or ''),
                'preview_url': _img_url(pv_path) if pv_path else '',
                'prepped_url': _img_url(p.get('prepped_path') or ''),
                'raw_url': _img_url(p.get('raw_path') or ''),
            })

        tpl = (draft or {}).get('pigai_payload_template') or {}
        counts = (draft or {}).get('counts') or {'correct': 0, 'wrong': 0, 'half': 0}
        if not draft and pstu_eff.get('stamps'):
            c = w = h = 0
            for st in pstu_eff['stamps']:
                mt = build_annotation.parse_mark_type(st.get('mark') if 'mark' in st else st.get('verdict'))
                if mt == 0:
                    c += 1
                elif mt == 1:
                    w += 1
                else:
                    h += 1
            counts = {'correct': c, 'wrong': w, 'half': h}

        auto_score = build_annotation.calc_official_score(counts['correct'], counts['wrong'], counts['half'])
        final_score = (draft or {}).get('final_score')
        if final_score is None or final_score < 0:
            final_score = pstu_eff.get('score') if pstu_eff.get('score') not in (None, '') else (auto_score if auto_score >= 0 else None)

        final_comment = tpl.get('comment') or build_annotation.compose_comment(
            str(pstu_eff.get('comment') or ''),
            pstu_eff.get('questions') or [],
            pstu_eff.get('stamps') or [],
            quick_prefix,
            major_qid_only=True,
        ) if (has_stu_plan or pstu_eff.get('comment')) else ''

        students_out.append({
            'studentId': mstu.get('studentId'),
            'studentName': sname,
            'zuoyesId': zsid,
            'status': int(mstu.get('status') or 0),
            'photo_count': int(mstu.get('photo_count') or 0),
            'flags': mstu.get('flags') or [],
            'text_notes': mstu.get('text_notes') or [],
            'has_plan': has_stu_plan,
            'has_draft': draft is not None,
            'submitted': audit is not None or int(mstu.get('status') or 0) in (12,14,99),
            'submit_audit': audit,
            'traffic_light': 'yellow' if invalid else pstu_eff.get('traffic_light', 'yellow'),
            'skip': bool(invalid or not draft or draft.get('skip') or pstu_eff.get('skip')),
            'hold_reason': invalid or (draft or {}).get('hold_reason') or pstu_eff.get('hold_reason') or '',
            'confidence': pstu_eff.get('confidence', ''),
            'revision': (draft or {}).get('revision', ''),
            'answer_version': version,
            'source_file': mstu.get('submission_file_id'),
            'usage': pstu_eff.get('usage', {}),
            'grade': str(pstu_eff.get('grade') or pstu_eff.get('rating') or '-'),
            'needs_revision': bool(pstu_eff.get('needs_revision', False)),
            'score': final_score,
            'auto_score': auto_score if auto_score >= 0 else None,
            'score_override': bool(pstu_eff.get('score_override', False)),
            'counts': counts,
            'raw_comment': str(pstu_eff.get('comment') or ''),
            'final_comment': final_comment,
            'questions': pstu_eff.get('questions') or [],
            'stamps': pstu_eff.get('stamps') or [],
            'pen_strokes': pstu_eff.get('pen_strokes') or [],
            'page_transforms': pstu_eff.get('page_transforms') or [],
            'coord_space': str(pstu_eff.get('coord_space') or 'prepped'),
            'pages': pages_view,
        })

    ai_prompt = (
        f'请使用 aiwenyun-homework-grader 技能批改爱问云作业框【{manifest.get("title")}】（zuoyeId={zid}）。\n'
        '原图已通过本地看板拉取到 .grading_work 对应目录，本次标准答案如下（只改答案里列出的题）：\n'
        '1. （在这里粘贴标准答案或附上答案图片）\n'
        '请按已固化教学口径生成 grading_plan.json 与草稿，停在 dry-run，我在桌面「改作业」看板复核后提交。'
    )

    hw_title = str((plan or {}).get('title') or manifest.get('title') or zid)
    hw_notes = manifest.get('assignment_notes') or []
    answer_key = ai_engine.load_answer_key(zdir, title=hw_title, notes=hw_notes, auto_hydrate=False)
    answer_key['answer_image_urls'] = [u for u in (_img_url(p) for p in (answer_key.get('answer_images') or [])) if u]

    return {
        'zuoyeId': zid,
        'pulled': True,
        'has_plan': plan is not None and bool(plan.get('students')),
        'title': hw_title,
        'kind': answer_store.classify_homework_kind(hw_title, hw_notes),
        'topic': answer_store.extract_topic_tag(hw_title),
        'groupId': manifest.get('groupId'),
        'pulled_at': manifest.get('pulled_at'),
        'median_photo_count': manifest.get('median_photo_count'),
        'assignment_notes': hw_notes,
        'quick_prefix': quick_prefix,
        'ai_prompt': ai_prompt,
        'answer_key': answer_key,
        'students': students_out,
    }


def _save_student_and_rebuild(payload: dict[str, Any]) -> dict[str, Any]:
    """将网页修改的单个学生批改结果写入 grading_plan.json 并立即重建独立草稿与预演图。"""

    zid = str(payload.get('zuoyeId') or '').strip()
    stu_data = payload.get('student') or {}
    if not zid or not stu_data:
        raise ValueError('缺少 zuoyeId 或 student 数据')

    zdir = WORK_ROOT / zid
    manifest_path = zdir / 'manifest.json'
    if not manifest_path.is_file():
        raise RuntimeError('该作业尚未拉取原图，无法生成草稿')

    with _DATA_LOCK:
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        plan_path = zdir / 'grading_plan.json'
        if plan_path.is_file():
            plan = json.loads(plan_path.read_text(encoding='utf-8'))
        else:
            plan = {
                'zuoyeId': zid,
                'title': manifest.get('title') or zid,
                'students': [_default_plan_student(ms) for ms in (manifest.get('students') or [])],
            }

        sid = str(stu_data.get('studentId') or '')
        sname = str(stu_data.get('studentName') or '')
        m_stu = next(
            (s for s in (manifest.get('students') or []) if str(s.get('studentId')) == sid),
            None,
        )
        if not sid or sum(str(m.get('studentId')) == sid for m in manifest['students']) != 1:
            raise ValueError('学生 ID 缺失或重复')
        if not m_stu:
            raise RuntimeError(f'manifest 中未找到学生：{sname or sid}')

        if payload.get('reviewed'):
            if stu_data.get('source_file') != m_stu.get('submission_file_id') or stu_data.get('answer_version') != precision.answer_version(zdir):
                raise ValueError('原件或标准答案已变化，请刷新后重新核对')
            old = _read_json_safe(zdir / 'drafts' / 'drafts_index.json') or {}
            previous = next((d for d in old.get('drafts',[]) if str(d['studentId']) == sid), {})
            if (stu_data.get('revision','') != previous.get('revision','') or
                    stu_data.get('zuoyesId') != m_stu['zuoyesId']):
                raise ValueError('学生或草稿已变化，请刷新')
        # 更新或插入 plan.students
        students_list: list[dict[str, Any]] = plan.setdefault('students', [])
        idx = next(
            (i for i, s in enumerate(students_list) if str(s.get('studentId')) == sid),
            -1,
        )
        base = dict(students_list[idx]) if idx >= 0 else _default_plan_student(m_stu)
        before = {q['qid']:q.get('verdict') for q in base.get('questions',[])}

        for key in (
            'confidence', 'usage', 'traffic_light', 'skip', 'hold_reason', 'grade', 'needs_revision',
            'score', 'score_override', 'comment', 'questions', 'stamps',
            'pen_strokes', 'page_transforms', 'coord_space',
        ):
            if key in stu_data:
                base[key] = stu_data[key]
        base['answer_version'] = precision.answer_version(zdir)
        base['reviewed'] = bool(payload.get('reviewed') and not base.get('skip'))
        if base['reviewed']:
            base['hold_reason'] = ''
        if not payload.get('reviewed') and not stu_data.get('usage'):
            base.update(skip=True, traffic_light='yellow', hold_reason='外部结果需要老师确认')
        if 'usage' in stu_data and not payload.get('reviewed'):
            base['score_override'] = False
        # 同步 grade 与 rating
        g = str(base.get('grade') or '-').strip()
        if g not in build_annotation.VALID_GRADES:
            g = '-'
        base['grade'] = g
        base['rating'] = g

        # 若 stamps 与 questions 都存在，按 qid 同步 mark（避免只改题表忘改印章）
        q_verdict = {str(q.get('qid')): str(q.get('verdict') or 'wrong').lower() for q in (base.get('questions') or []) if q.get('qid')}
        for st in base.get('stamps') or []:
            qid = str(st.get('qid') or '')
            if qid in q_verdict and q_verdict[qid] in precision.VALID:
                v = q_verdict[qid]
                st['mark'] = 'correct' if v == 'correct' else ('half' if v == 'half' else 'wrong')

        if idx >= 0:
            students_list[idx] = base
        else:
            students_list.append(base)



        # 重建该学生草稿并刷新 drafts_index.json
        qcs = manifest.get('quick_comments') or []
        quick_prefix = str(qcs[0].get('content') or '') if qcs and isinstance(qcs[0], dict) else ''
        draft_root = zdir / 'drafts'
        draft_root.mkdir(parents=True, exist_ok=True)
        meta = build_annotation.build_student_draft(
            m_stu, base, draft_root, quick_prefix,
            allow_score_override=bool(base.get('score_override')),
            major_qid_only=True,
        )

        index_path = draft_root / 'drafts_index.json'
        existing = _read_json_safe(index_path) or {
            'zuoyeId': zid,
            'title': manifest.get('title'),
            'quick_prefix': quick_prefix,
            'drafts': [],
        }
        drafts_list: list[dict[str, Any]] = existing.get('drafts') or []
        d_idx = next(
            (i for i, d in enumerate(drafts_list) if str(d.get('studentId')) == sid),
            -1,
        )
        if d_idx >= 0:
            drafts_list[d_idx] = meta
        else:
            drafts_list.append(meta)
        if payload.get('reviewed'):
            changes = {q['qid']:[before[q['qid']],q['verdict']] for q in base['questions']
                       if q['qid'] in before and before[q['qid']] != q['verdict']}
            if changes:
                with (zdir/'corrections.jsonl').open('a',encoding='utf8') as fp:
                    fp.write(json.dumps(dict(ts=int(time.time()),studentId=sid,version=base['answer_version'],changes=changes))+'\n')
        existing['drafts'] = drafts_list
        existing['count'] = len(drafts_list)
        existing['quick_prefix'] = quick_prefix
        for dest, obj in ((plan_path,plan),(index_path,existing)):
            tmp = dest.with_suffix('.json.tmp')
            tmp.write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding='utf8')
            tmp.replace(dest)

    if payload.get('background'):
        return {'ok':True}
    detail = _get_homework_detail(zid)
    updated = next(
        (s for s in detail['students'] if str(s.get('studentId')) == sid),
        None,
    )
    return {'ok': True, 'student': updated}


def _submit_one_student(payload: dict[str, Any]) -> dict[str, Any]:
    """单人正式提交到爱问云（必须由前端二次确认后传入 confirm=true）。"""

    if payload.get('confirm') is not True:
        raise ValueError('安全拦截：正式提交需要显式二次确认')
    zid = str(payload.get('zuoyeId') or '').strip()
    sid = str(payload.get('studentId') or '')
    sname = str(payload.get('studentName') or '')
    allow_regrade = bool(payload.get('allow_regrade', False))
    ignore_lock = bool(payload.get('ignore_lock', False))

    zdir = WORK_ROOT / zid
    index_path = zdir / 'drafts' / 'drafts_index.json'
    if not index_path.is_file():
        raise RuntimeError('找不到草稿索引 drafts_index.json，请先保存草稿')
    idx_obj = json.loads(index_path.read_text(encoding='utf-8'))
    draft = next(
        (d for d in (idx_obj.get('drafts') or []) if str(d.get('studentId')) == sid),
        None,
    )
    if not sid or not draft:
        raise RuntimeError(f'找不到学生 {sname or sid} 的本地草稿，请先点击保存草稿')

    if not payload.get('revision') or payload.get('revision') != draft.get('revision'):
        raise ValueError('草稿版本已变化，请刷新后重新确认')
    audit_path = zdir / 'submit_audit.jsonl'

    def _do(sess: ApiSession):
        return api_submit.process_one(
            sess, draft,
            mode='commit',
            allow_regrade=allow_regrade,
            ignore_lock=ignore_lock,
            audit_path=audit_path,
        )

    res = _with_session(_do)
    return {'ok': True, 'result': res}


def _create_task(kind: str, label: str) -> str:
    tid = uuid.uuid4().hex[:12]
    with _TASKS_LOCK:
        _TASKS[tid] = {
            'id': tid,
            'kind': kind,
            'label': label,
            'status': 'running',
            'progress': 0,
            'total': 0,
            'message': '正在初始化...',
            'result': None,
            'error': '',
            'created_at': time.time(),
        }
    return tid


def _update_task(tid: str, **kwargs: Any) -> None:
    with _TASKS_LOCK:
        if tid in _TASKS:
            _TASKS[tid].update(kwargs)


def _stage(tid, student, step, state, model='', images=0):
    with _TASKS_LOCK:
        task = _TASKS[tid]
        sid = str(student['studentId'])
        row = task['active'].setdefault(sid, dict(name=student['studentName'], stages={}))
        prior = row['stages'].get(step, {})
        row['stages'][step] = dict(state=state, model=model or prior.get('model',''),
                                   images=images or prior.get('images',0),
                                   started=prior.get('started',time.time()),
                                   ended=time.time() if state != 'running' else None)


def _snapshot(tid):
    with _TASKS_LOCK:
        task = _TASKS.get(tid)
        if not task:
            return None
        out = json.loads(json.dumps(task))
    if out['kind'] == 'ai_grade':
        active = list(out.get('active',{}).values())
        units = sum(part['state'] in ('done','skipped','failed')
                    for row in active for part in row['stages'].values())
        out['percent'] = (100 if out['status']=='done' else
                          min(99,int(100*(out['progress']+units/len(_STAGES))/max(1,out['total']))))
        for row in active:
            for part in row['stages'].values():
                part['seconds'] = int((part['ended'] or time.time())-part['started'])
        out['active'] = active
        out['elapsed'] = int(out.get('ended',time.time())-out['created_at'])
    return out


def _start_pull_task(zid: str, include_revision: bool = False) -> str:
    tid = _create_task('pull', f'拉取作业 {zid}')

    def _run():
        try:
            _update_task(tid, message='正在复用当前会话并拉取高清原图...')
            argv = ['pull', '--zuoye-id', zid, '--grid', '--stitch']
            if include_revision:
                argv.append('--include-revision')
            parser = fetch_and_prep.build_parser()
            args = parser.parse_args(argv)
            args.session = _get_session()
            args.out_dir = str(WORK_ROOT / zid)
            # 复用现有主线拉图（捕获 stdout 避免污染服务日志）
            import io
            buf = io.StringIO()
            old_stdout = sys.stdout
            try:
                sys.stdout = buf
                rc = int(args.func(args))
            finally:
                sys.stdout = old_stdout
            if rc != 0:
                raise RuntimeError(f'拉取退出码非 0：{rc}')
            _update_task(
                tid,
                status='done',
                progress=100,
                total=100,
                message='拉取与预处理完成',
                result=_summarize_local_zuoye(zid),
            )
        except Exception as exc:
            _update_task(
                tid,
                status='error',
                error=str(exc),
                message=f'拉取失败：{exc}',
            )

    threading.Thread(target=_run, daemon=True).start()
    return tid


def _start_batch_submit_task(zid: str, confirmed, allow_regrade: bool = False, ignore_lock: bool = False) -> str:
    tid = _create_task('batch_submit', f'批量提交 {zid}')

    def _run():
        try:
            zdir = WORK_ROOT / zid
            index_path = zdir / 'drafts' / 'drafts_index.json'
            if not index_path.is_file():
                raise RuntimeError('找不到草稿索引，请先生成批注草稿')
            idx_obj = json.loads(index_path.read_text(encoding='utf-8'))
            audit_map = _read_audit_map(zdir)
            targets = []
            held = []
            for d in idx_obj.get('drafts') or []:
                zsid = str(d.get('zuoyesId') or '')
                if d.get('skip'):
                    held.append(d.get('studentName'))
                    continue
                if zsid in audit_map and not allow_regrade and not (d.get('status') == 13 and audit_map[zsid].get('status_before') != 13):
                    continue
                targets.append(d)

            targets = [d for d in targets if str(d['zuoyesId']) in confirmed]
            if not targets or len(targets) != len(confirmed):
                raise ValueError('批量名单已变化，请刷新后重新确认')
            for d in targets:
                if confirmed[str(d['zuoyesId'])] != d.get('revision'):
                    raise ValueError('批量草稿已变化，请刷新后重新确认')
                precision.validate(d, zdir)
            total = len(targets)
            _update_task(tid, total=total, progress=0, message=f'准备提交 {total} 名学生（跳过留师验证 {len(held)} 人）...')
            audit_path = zdir / 'submit_audit.jsonl'
            results = []
            errors = []

            for idx, d in enumerate(targets, 1):
                sname = str(d.get('studentName') or '')
                _update_task(tid, progress=idx - 1, message=f'正在提交 ({idx}/{total}) {sname}...')
                try:
                    def _do(sess: ApiSession, draft=d):
                        return api_submit.process_one(
                            sess, draft,
                            mode='commit',
                            allow_regrade=allow_regrade,
                            ignore_lock=ignore_lock,
                            audit_path=audit_path,
                        )

                    res = _with_session(_do)
                    results.append(res)
                except Exception as exc:
                    errors.append({'studentName': sname, 'error': str(exc)})
                    break
                _update_task(tid, progress=idx)

            _update_task(
                tid,
                status='done',
                progress=total,
                total=total,
                message=f'批量提交结束：处理 {len(results)} 人，异常 {len(errors)} 人，留师验证跳过 {len(held)} 人',
                result={'results': results, 'errors': errors, 'held': held, 'remaining': total-len(results)-len(errors)},
            )
        except Exception as exc:
            _update_task(tid, status='error', error=str(exc), message=f'批量提交失败：{exc}')

    threading.Thread(target=_run, daemon=True).start()
    return tid


def _start_ai_grade_task(body: dict[str, Any]) -> str:
    zid = str(body.get('zuoyeId') or '').strip()
    if not ZUOYE_ID_RE.match(zid):
        raise ValueError('无效的 zuoyeId')
    zdir = WORK_ROOT / zid
    manifest_path = zdir / 'manifest.json'
    if not manifest_path.is_file():
        raise RuntimeError('该作业尚未拉取原图，请先点击「拉取原图」')

    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    hw_title = str(manifest.get('title') or zid)
    hw_notes = manifest.get('assignment_notes') or []

    # 先持久化/复用标准答案（文字 + 图片/PDF 渲染，支持自动关联本地答案库）
    ans_text = str(body.get('answer_text') or '')
    if body.get('answer_confirmed') is not True or '待核对' in ans_text:
        raise ValueError('请先核对标准答案')
    precision.rules(ans_text)
    ans_files = body.get('answer_files') or []
    pdf_pages = str(body.get('pdf_pages') or '')
    src_pdf_id = str(body.get('source_pdf_id') or '').strip()
    src_pdf_name = str(body.get('source_pdf_name') or '').strip()
    custom_instructions = str(body.get('custom_instructions') or '').strip()
    save_to_lib = bool(body.get('save_to_library', True))
    current_key = ai_engine.load_answer_key(zdir, auto_hydrate=False)
    unchanged = (not ans_files and current_key and
                 all(str(current_key.get(field) or '').strip() == str(value).strip() for field,value in (
                     ('answer_text',ans_text),('source_pdf_id',src_pdf_id),
                     ('pdf_pages_spec',pdf_pages),('custom_instructions',custom_instructions))))
    if unchanged and (current_key.get('answer_text') or current_key.get('answer_images')):
        answer_key = current_key
    elif ans_text.strip() or ans_files or src_pdf_id or ('custom_instructions' in body):
        answer_key = ai_engine.prepare_answer_assets(
            zdir, ans_text, ans_files, pdf_pages,
            title=hw_title, notes=hw_notes,
            source_pdf_id=src_pdf_id, source_pdf_name=src_pdf_name,
            custom_instructions=custom_instructions,
            save_to_library=save_to_lib,
        )
    else:
        answer_key = ai_engine.load_answer_key(zdir, title=hw_title, notes=hw_notes, auto_hydrate=False)
    if not answer_key.get('answer_text') and not answer_key.get('answer_images'):
        raise ValueError('请先粘贴文字标准答案，或上传答案图片 / PDF 文件')

    provider_override = str(body.get('provider') or '').strip()
    if provider_override == 'gemini_cli':
        provider_override = 'agy_cli'
    model_override = str(body.get('model') or '').strip()
    only_unplanned = bool(body.get('only_unplanned', False))
    focus = str(body.get('focus') or '').strip()
    target_ids = {str(x) for x in (body.get('student_ids') or []) if str(x).strip()}

    if focus:
        rows = precision.rules(answer_key.get('answer_text') or '')
        if not target_ids or focus not in rows:
            raise ValueError('单题重批需要已保存的结构化题单和选中的学生')
        answer_key = dict(answer_key, answer_text='|'.join([focus,*rows[focus]]))
        custom_instructions = (answer_key.get('custom_instructions') or '') + ' 本次仅重批第'+focus+'题，仅输出这一题和一个印章。'
    tid = _create_task('ai_grade', hw_title)
    cancel = _CANCEL[tid] = threading.Event()
    _update_task(tid, zid=zid, active={}, message='准备答案与模型', focus=focus)

    def _run():
        try:
            cfg = ai_engine.load_settings(mask_keys=False)
            cfg['blind_read'] = body.get('blind_read', True)
            cfg['accelerate'] = body.get('accelerate',True) is True
            template = _read_json_safe(zdir / 'template.json')
            if template and template['version'] == precision.answer_version(zdir):
                cfg['template'] = template
            prov = provider_override or str(cfg.get('provider') or 'agy_cli')
            if prov == 'gemini_cli':
                prov = 'agy_cli'
            workers = max(1, min(4, int(cfg.get('concurrency') or 2)))
            if prov in ('codex_cli', 'agy_cli'):
                workers = min(workers, 2)

            eff_model = model_override or str((cfg.get(prov) or {}).get('model') or '')
            plan_path = zdir / 'grading_plan.json'
            existing_plan = _read_json_safe(plan_path) or {}
            existing_by_id = {
                str(s.get('studentId')): s for s in (existing_plan.get('students') or [])
                if s.get('questions') or s.get('stamps')
            }

            targets = []
            for ms in manifest.get('students') or []:
                sid = str(ms.get('studentId'))
                if target_ids and sid not in target_ids:
                    continue
                if only_unplanned and sid in existing_by_id:
                    continue
                targets.append(ms)

            total = len(targets)
            if total == 0:
                _update_task(tid, status='done', progress=1, total=1, message='没有需要 AI 批改的学生（如需重批请选择「全班重新批改」）', result={'graded': 0, 'errors': []})
                return

            cfg['parallel_read'] = cfg['accelerate'] and total==1 and workers>=2 and cfg['blind_read']
            _update_task(tid, total=total, progress=0, message='准备读图', provider=prov, model=eff_model,
                         parallel=cfg['parallel_read'], workers=min(total,workers))
            usage = []
            graded_names: list[str] = []
            errors: list[dict[str, str]] = []
            def _grade_one(m_stu: dict[str, Any]):
                if cancel.is_set():
                    raise CancelledError()
                def report(*args):
                    _stage(tid, m_stu, *args)
                res_stu = ai_engine.grade_one_student(
                    manifest, m_stu, answer_key,
                    settings=cfg, provider_override=prov, model_override=model_override,
                    custom_instructions=custom_instructions, report=report, cancel=cancel,
                )
                if cancel.is_set():
                    raise CancelledError()
                if focus:
                    previous = existing_by_id[str(m_stu['studentId'])]
                    replacement = [q for q in res_stu.get('questions',[]) if q['qid']==focus]
                    if len(replacement) != 1 or sum(q['qid']==focus for q in previous['questions']) != 1:
                        raise ValueError('题号不唯一，保留原草稿')
                    combined = dict(previous)
                    combined['questions'] = [replacement[0] if q['qid']==focus else q for q in previous['questions']]
                    combined.update(skip=True, traffic_light='yellow', confidence=res_stu.get('confidence'),
                                    usage=res_stu.get('usage',{}),
                                    hold_reason='第'+focus+'题已重批，请核对评语和整份答案。'+res_stu.get('hold_reason',''))
                    res_stu = combined
                report('save','running')
                with _DATA_LOCK:
                    if cancel.is_set():
                        raise CancelledError()
                    _save_student_and_rebuild({'zuoyeId': zid, 'student': res_stu, 'background':True})
                report('save','done')
                with _TASKS_LOCK:
                    steps = _TASKS[tid]['active'][str(m_stu['studentId'])]['stages']
                    seconds = {k:round(v['ended']-v['started'],1) for k,v in steps.items() if v['ended']}
                usage.append({**res_stu.get('usage', {}),'times':seconds})
                return str(m_stu.get('studentName') or m_stu.get('studentId'))

            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = {pool.submit(_grade_one, ms): ms for ms in targets}
                for fut in as_completed(futs):
                    student = futs[fut]
                    sname = str(student.get('studentName') or student['studentId'])
                    try:
                        fut.result()
                        graded_names.append(sname)
                    except CancelledError:
                        pass
                    except Exception as exc:
                        errors.append({'studentName':sname,'error':str(exc)[:300]})
                    with _TASKS_LOCK:
                        _TASKS[tid]['active'].pop(str(student['studentId']),None)
                        _TASKS[tid]['progress'] = len(graded_names)+len(errors)
                        _TASKS[tid]['saved'] = len(graded_names)
                        _TASKS[tid]['failed'] = len(errors)

            stopped = cancel.is_set() and len(graded_names)+len(errors)<total
            label = '已取消' if stopped else '批改完成'
            _update_task(tid, status='cancelled' if stopped else 'done', ended=time.time(),
                         message=f'{label} · 已保存 {len(graded_names)} 份，失败 {len(errors)} 份',
                         result=dict(usage=usage,provider=prov,graded=len(graded_names),students=graded_names,errors=errors))
        except Exception as exc:
            _update_task(tid, status='error', ended=time.time(), error=str(exc), message=f'AI 批改失败：{exc}')
        finally:
            _CANCEL.pop(tid,None)

    threading.Thread(target=_run, daemon=True).start()
    return tid


def _cache_stats() -> dict[str, Any]:
    entries = []
    total_bytes = 0
    if WORK_ROOT.is_dir():
        for child in sorted(WORK_ROOT.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
            if not child.is_dir() or child.name in ('_agy_tmp',):
                continue
            sz = _dir_size_bytes(child)
            total_bytes += sz
            if child.name == 'answer_library':
                entries.append({
                    'name': child.name,
                    'title': '📚 本地答案库（自动保护，清理时不删除）',
                    'is_standard_zuoye': False,
                    'is_protected': True,
                    'bytes': sz,
                    'mb': round(sz / (1024 * 1024), 2),
                    'mtime': int(child.stat().st_mtime),
                    'all_submitted': False,
                })
                continue
            is_std = bool(ZUOYE_ID_RE.match(child.name))
            summary = _summarize_local_zuoye(child.name) if is_std else None
            all_submitted = bool(
                summary
                and summary['pulled_count'] > 0
                and summary['counts']['submitted'] >= summary['pulled_count']
            )
            entries.append({
                'name': child.name,
                'title': (summary or {}).get('title') or child.name,
                'is_standard_zuoye': is_std,
                'is_protected': False,
                'bytes': sz,
                'mb': round(sz / (1024 * 1024), 2),
                'mtime': int(child.stat().st_mtime),
                'all_submitted': all_submitted,
            })
    return {
        'total_bytes': total_bytes,
        'total_mb': round(total_bytes / (1024 * 1024), 2),
        'entries': entries,
    }


def _cleanup_cache(mode: str = 'temp_and_done', keep_days: int = 14) -> dict[str, Any]:
    """清理旧缓存：temp_and_done（测试目录+已全班提交完的旧目录）或 older_than（超过 N 天）。永久保护本地答案库。"""

    removed = []
    freed = 0
    cutoff = time.time() - max(1, int(keep_days)) * 86400
    protected_dirs = {'answer_library', '_agy_tmp'}
    if WORK_ROOT.is_dir():
        for child in list(WORK_ROOT.iterdir()):
            should_del = False
            if child.is_file():
                if child.suffix.lower() in ('.png', '.jpg', '.tmp') and mode == 'temp_and_done':
                    should_del = True
            elif child.is_dir():
                if child.name in protected_dirs:
                    continue
                is_std = bool(ZUOYE_ID_RE.match(child.name))
                if mode == 'temp_and_done':
                    if not is_std:
                        should_del = True
                    else:
                        s = _summarize_local_zuoye(child.name)
                        if s['pulled_count'] > 0 and s['counts']['submitted'] >= s['pulled_count']:
                            should_del = True
                elif mode == 'older_than':
                    if child.stat().st_mtime < cutoff:
                        should_del = True
            if should_del:
                sz = _dir_size_bytes(child) if child.is_dir() else child.stat().st_size
                try:
                    if child.is_dir():
                        shutil.rmtree(child)
                    else:
                        child.unlink()
                    freed += sz
                    removed.append(child.name)
                except OSError:
                    pass
    return {
        'removed': removed,
        'freed_mb': round(freed / (1024 * 1024), 2),
        'stats': _cache_stats(),
    }


def _get_hw_meta_for_answer(zid: str) -> tuple[Path, str, list[str]]:
    zdir = WORK_ROOT / zid
    manifest = _read_json_safe(zdir / 'manifest.json') or {}
    plan = _read_json_safe(zdir / 'grading_plan.json') or {}
    title = str(manifest.get('title') or plan.get('title') or '').strip()
    notes = manifest.get('assignment_notes') or []
    return zdir, title, notes


# ---------------------------------------------------------------- HTTP 服务处理器

class WorkbenchHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, format: str, *args: Any) -> None:
        # 保持安静，避免无控制台模式下写 stderr 异常
        pass

    def _send_bytes(self, status: int, data: bytes, content_type: str, extra_headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, obj: Any, status: int = 200) -> None:
        raw = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self._send_bytes(status, raw, 'application/json; charset=utf-8')

    def _read_json_body(self) -> dict[str, Any]:
        n = int(self.headers.get('Content-Length') or 0)
        if n <= 0:
            return {}
        raw = self.rfile.read(min(n, 32 * 1024 * 1024))
        return json.loads(raw.decode('utf-8'))

    def _serve_file(self, path: Path) -> None:
        if not path.is_file():
            self._send_json({'error': '文件不存在'}, status=404)
            return
        ctype = mimetypes.guess_type(path.name)[0] or 'application/octet-stream'
        if ctype.startswith('text/') or ctype == 'application/javascript':
            ctype += '; charset=utf-8'
        self._send_bytes(200, path.read_bytes(), ctype)

    def _dispatch(self, method):
        host = self.headers.get('Host', '')
        if host not in (f'localhost:{self.server.server_port}', f'127.0.0.1:{self.server.server_port}') or self.headers.get('Origin', 'http://' + host) != 'http://' + host:
            self.send_error(403)
            return
        if self.path.startswith('/api/task/') and self.headers.get('X-Profile') == _PROFILE:
            method()
            return
        with _SWITCH:
            if self.command == 'POST' and self.headers.get('X-Profile') != _PROFILE:
                self.close_connection = True
                self._send_json({'error': '账号已切换，请刷新页面'}, status=409)
                return
            method()

    def do_GET(self):
        self._dispatch(self._get)

    def do_POST(self):
        self._dispatch(self._post)

    def _get(self):
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            if path in ('/', '/index.html'):
                self._serve_file(WEB_DIR / 'index.html')
                return
            if path.startswith('/static/'):
                rel = path[len('/static/'):].lstrip('/')
                target = (WEB_DIR / rel).resolve()
                if not target.is_relative_to(WEB_DIR.resolve()):
                    self._send_json({'error': '非法路径'}, status=403)
                    return
                self._serve_file(target)
                return
            if path == '/api/account':
                self._send_json(dict(profile=_PROFILE, mobile=bool(_ACCOUNT), label=_ACCOUNT.get('label', '复用电脑会话')))
                return
            if path == '/api/health':
                self._send_json({'ok': True, 'app': 'aiwenyun-grader-workbench', 'pid': os.getpid()})
                return
            if path == '/api/homeworks':
                days = int((qs.get('days') or ['14'])[0])
                inc_all = (qs.get('all') or ['0'])[0] in ('1', 'true', 'yes')
                self._send_json(_list_homeworks(days=days, include_all=inc_all))
                return
            if path.startswith('/api/homework/'):
                zid = urllib.parse.unquote(path[len('/api/homework/'):]).strip('/')
                if not ZUOYE_ID_RE.match(zid):
                    self._send_json({'error': '无效的 zuoyeId'}, status=400)
                    return
                self._send_json(_get_homework_detail(zid))
                return
            if path == '/api/task/current':
                current = next((key for key,t in list(_TASKS.items()) if t['kind']=='ai_grade' and t['status']=='running'),None)
                self._send_json({'task':_snapshot(current) if current else None})
                return
            if path.startswith('/api/task/'):
                tid = path[len('/api/task/'):].strip('/')
                t = _snapshot(tid)
                if not t:
                    self._send_json({'error': '任务不存在'}, status=404)
                    return
                self._send_json(t)
                return
            if path == '/api/img':
                rel = (qs.get('rel') or [''])[0]
                target = (WORK_ROOT / rel).resolve()
                if not target.is_relative_to(WORK_ROOT.resolve()) or 'accounts' in target.relative_to(WORK_ROOT.resolve()).parts or target.suffix.lower() not in ('.jpg', '.jpeg', '.png', '.webp', '.pdf') or not target.is_file():
                    self._send_json({'error': '图片不存在'}, status=404)
                    return
                self._serve_file(target)
                return
            if path == '/api/cache':
                self._send_json(_cache_stats())
                return
            if path == '/api/ai/settings':
                refresh = (qs.get('refresh') or ['0'])[0] in ('1', 'true', 'yes')
                self._send_json(ai_engine.load_settings(mask_keys=True, refresh_models=refresh))
                return
            if path == '/api/answers/library':
                zid = (qs.get('zuoyeId') or [''])[0].strip()
                out: dict[str, Any] = answer_store.list_library()
                if zid and ZUOYE_ID_RE.match(zid):
                    zdir, title, notes = _get_hw_meta_for_answer(zid)
                    out['match'] = answer_store.find_matching_library(title, notes)
                    out['current'] = ai_engine.load_answer_key(zdir, title=title, notes=notes, auto_hydrate=False)
                self._send_json(out)
                return

            self._send_json({'error': f'未找到路由：{path}'}, status=404)
        except Exception as exc:
            self._send_json({'error': str(exc), 'trace': traceback.format_exc()[-600:]}, status=500)

    def _post(self):
        try:
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            body = self._read_json_body()

            if path == '/api/task/cancel':
                tid = str(body.get('id') or '')
                signal = _CANCEL.get(tid)
                if signal:
                    signal.set()
                    _update_task(tid,cancelling=True)
                self._send_json({'ok':True})
                return
            if any(t['status'] == 'running' for t in _TASKS.values()):
                raise ValueError('当前任务进行中，请完成后再修改或提交')
            if path == '/api/account':
                account = {} if body.get('desktop') is True else session_access.mobile_login(_ROOT, body)
                if account and body.get('remember') is True:
                    session_access.vault(_VAULT, account)
                else:
                    _VAULT.unlink(missing_ok=True)
                _activate(account)
                self._send_json({'ok': True})
                return
            if path == '/api/pull':
                zid = str(body.get('zuoyeId') or '').strip()
                if not ZUOYE_ID_RE.match(zid):
                    self._send_json({'error': '无效的 zuoyeId'}, status=400)
                    return
                tid = _start_pull_task(zid, include_revision=bool(body.get('include_revision', False)))
                self._send_json({'ok': True, 'taskId': tid})
                return

            if path == '/api/student/save':
                self._send_json(_save_student_and_rebuild({**body, 'reviewed': True}))
                return

            if path == '/api/student/submit':
                self._send_json(_submit_one_student(body))
                return

            if path == '/api/batch_submit':
                if body.get('confirm') is not True:
                    self._send_json({'error': '安全拦截：批量提交必须二次确认'}, status=400)
                    return
                zid = str(body.get('zuoyeId') or '').strip()
                if not ZUOYE_ID_RE.match(zid):
                    self._send_json({'error': '无效的 zuoyeId'}, status=400)
                    return
                tid = _start_batch_submit_task(
                    zid, body.get('confirmed') or {},
                    allow_regrade=bool(body.get('allow_regrade', False)),
                    ignore_lock=bool(body.get('ignore_lock', False)),
                )
                self._send_json({'ok': True, 'taskId': tid})
                return

            if path == '/api/cleanup':
                mode = str(body.get('mode') or 'temp_and_done')
                keep_days = int(body.get('keep_days') or 14)
                self._send_json(_cleanup_cache(mode=mode, keep_days=keep_days))
                return

            if path == '/api/ai/settings':
                self._send_json(ai_engine.save_settings(body))
                return

            if path == '/api/ai/test':
                self._send_json(ai_engine.test_provider(body))
                return

            if path == '/api/ai/grade':
                tid = _start_ai_grade_task(body)
                self._send_json({'ok': True, 'taskId': tid})
                return

            if path == '/api/answers/parse_pdf':
                import base64
                zid = str(body.get('zuoyeId') or '').strip()
                hw_title = str(body.get('title') or '').strip()
                hw_notes: list[str] = []
                if zid and ZUOYE_ID_RE.match(zid):
                    _zdir, t_loc, n_loc = _get_hw_meta_for_answer(zid)
                    hw_title = hw_title or t_loc
                    hw_notes = n_loc

                target_kind = str(body.get('target_kind') or '').strip()
                pdf_id = str(body.get('pdf_id') or '').strip()
                pdf_name = str(body.get('pdf_name') or '答案.pdf').strip()
                save_pdf_lib = bool(body.get('save_pdf_to_library', True))

                if pdf_id:
                    pdf_rec, raw_pdf = answer_store.get_library_pdf(pdf_id)
                    pdf_name = pdf_rec.get('name') or pdf_name
                else:
                    b64 = str(body.get('data_base64') or '')
                    if ',' in b64:
                        b64 = b64.split(',', 1)[1]
                    if not b64:
                        raise ValueError('缺少 PDF 文件内容或 pdf_id')
                    raw_pdf = base64.b64decode(b64)
                    if save_pdf_lib:
                        pdf_rec = answer_store.save_pdf_to_library(raw_pdf, pdf_name)
                        pdf_id = pdf_rec['pdf_id']

                res = answer_store.extract_answer_from_pdf_bytes(
                    raw_pdf,
                    pdf_name=pdf_name,
                    target_kind=target_kind,
                    homework_title=hw_title,
                    homework_notes=hw_notes,
                )
                res['pdf_id'] = pdf_id
                self._send_json(res)
                return

            if path in ('/api/template', '/api/answers/structure'):
                zid = str(body.get('zuoyeId') or '')
                if not ZUOYE_ID_RE.fullmatch(zid):
                    raise ValueError('无效的作业')
                zdir = WORK_ROOT / zid
                if path == '/api/answers/structure':
                    key = ai_engine.load_answer_key(zdir, auto_hydrate=False)
                    text = str(body.get('text') or '').strip()
                    images = key.get('answer_images') or []
                    if not text and not images:
                        raise ValueError('请先保存答案图片或提供文字')
                    title = (_read_json_safe(zdir/'manifest.json') or {}).get('title') or ''
                    self._send_json({'text':ai_engine.structure_answer(text, images, title)})
                    return
                sid = str(body.get('studentId'))
                index = _read_json_safe(zdir/'drafts'/'drafts_index.json') or {}
                draft = next((d for d in index.get('drafts',[]) if str(d['studentId']) == sid), None)
                if not draft or draft.get('revision') != body.get('revision'):
                    raise ValueError('请先完成复核并保存')
                precision.validate(draft,zdir)
                student = next(st for st in _read_json_safe(zdir/'manifest.json')['students'] if str(st['studentId']) == sid)
                plan = next(st for st in _read_json_safe(zdir/'grading_plan.json')['students'] if str(st['studentId']) == sid)
                if plan.get('coord_space') != 'prepped':
                    raise ValueError('请选择预处理坐标的草稿')
                template = dict(studentId=student['studentId'],pages=student['pages'],pins=plan['stamps'], version=draft['answer_version'])
                (zdir/'template.json').write_text(json.dumps(template),encoding='utf8')
                self._send_json({'ok':True})
                return

            if path == '/api/answers/save':
                precision.rules(str(body.get('answer_text') or ''))
                zid = str(body.get('zuoyeId') or '').strip()
                if not ZUOYE_ID_RE.match(zid):
                    raise ValueError('无效的 zuoyeId')
                zdir, hw_title, hw_notes = _get_hw_meta_for_answer(zid)
                hw_title = str(body.get('title') or hw_title or zid).strip()
                saved = answer_store.save_homework_answer(
                    zdir,
                    title=hw_title,
                    notes=hw_notes,
                    answer_text=str(body.get('answer_text') or ''),
                    answer_files=body.get('answer_files') or None,
                    pdf_pages_spec=str(body.get('pdf_pages') or ''),
                    source_pdf_id=str(body.get('source_pdf_id') or '').strip(),
                    source_pdf_name=str(body.get('source_pdf_name') or '').strip(),
                    custom_instructions=body.get('custom_instructions') if 'custom_instructions' in body else None,
                    clear_images=bool(body.get('clear_images', False)),
                    save_to_library=bool(body.get('save_to_library', True)),
                )
                saved['answer_image_urls'] = [u for u in (_img_url(p) for p in (saved.get('answer_images') or [])) if u]
                self._send_json({'ok': True, 'answer_key': saved, 'library': answer_store.list_library()})
                return

            if path == '/api/answers/apply':
                zid = str(body.get('zuoyeId') or '').strip()
                if not ZUOYE_ID_RE.match(zid):
                    raise ValueError('无效的 zuoyeId')
                zdir, hw_title, hw_notes = _get_hw_meta_for_answer(zid)
                key_id = str(body.get('key_id') or '').strip()
                pdf_id = str(body.get('pdf_id') or '').strip()
                if key_id:
                    applied = answer_store.apply_library_key_to_homework(zdir, key_id)
                elif pdf_id:
                    pdf_rec, raw_pdf = answer_store.get_library_pdf(pdf_id)
                    target_kind = str(body.get('target_kind') or '').strip()
                    ext = answer_store.extract_answer_from_pdf_bytes(
                        raw_pdf,
                        pdf_name=pdf_rec.get('name') or '答案.pdf',
                        target_kind=target_kind,
                        homework_title=hw_title,
                        homework_notes=hw_notes,
                    )
                    applied = answer_store.save_homework_answer(
                        zdir,
                        title=hw_title,
                        notes=hw_notes,
                        answer_text=ext['answer_text'],
                        pdf_pages_spec=ext['pdf_pages_spec'],
                        source_pdf_id=pdf_id,
                        source_pdf_name=pdf_rec.get('name') or '',
                        save_to_library=True,
                    )
                    applied['extract_info'] = {
                        'mode_label': ext['mode_label'],
                        'question_count': ext['question_count'],
                        'topic_warning': ext['topic_warning'],
                    }
                else:
                    raise ValueError('请提供 key_id 或 pdf_id')
                applied['answer_image_urls'] = [u for u in (_img_url(p) for p in (applied.get('answer_images') or [])) if u]
                self._send_json({'ok': True, 'answer_key': applied})
                return

            if path == '/api/answers/delete':
                item_type = str(body.get('item_type') or '').strip()
                if item_type == 'homework':
                    zid = str(body.get('zuoyeId') or '').strip()
                    if not ZUOYE_ID_RE.match(zid):
                        raise ValueError('无效的 zuoyeId')
                    zdir = WORK_ROOT / zid
                    try:
                        (zdir / 'answer_key.json').unlink(missing_ok=True)
                    except OSError:
                        pass
                    shutil.rmtree(zdir / 'answer_assets', ignore_errors=True)
                    self._send_json({'ok': True})
                else:
                    item_id = str(body.get('item_id') or '').strip()
                    lib = answer_store.delete_library_item(item_type, item_id)
                    self._send_json({'ok': True, 'library': lib})
                return

            if path in ('/api/ai/webapp_prompt','/api/ai/import_json') and not ZUOYE_ID_RE.fullmatch(str(body.get('zuoyeId') or '')):
                raise ValueError('无效的作业 ID')
            if path == '/api/ai/webapp_prompt':
                zid = str(body.get('zuoyeId') or '').strip()
                zdir = WORK_ROOT / zid
                manifest = _read_json_safe(zdir / 'manifest.json')
                if not manifest:
                    raise RuntimeError('该作业尚未拉取原图')
                prompt_txt = ai_engine.build_webapp_prompt(
                    manifest,
                    answer_text=str(body.get('answer_text') or ''),
                    student_name=str(body.get('studentName') or ''),
                )
                self._send_json({'ok': True, 'prompt': prompt_txt, 'prepped_dir': str(zdir / 'prepped')})
                return

            if path == '/api/ai/import_json':
                zid = str(body.get('zuoyeId') or '').strip()
                zdir = WORK_ROOT / zid
                manifest = _read_json_safe(zdir / 'manifest.json')
                if not manifest:
                    raise RuntimeError('该作业尚未拉取原图')
                items = ai_engine.parse_external_json_import(
                    str(body.get('raw_json') or ''),
                    manifest,
                    default_student_id=str(body.get('default_student_id') or ''),
                )
                saved_names = []
                for stu_obj in items:
                    _save_student_and_rebuild({'zuoyeId': zid, 'student': stu_obj})
                    saved_names.append(stu_obj.get('studentName'))
                self._send_json({'ok': True, 'count': len(saved_names), 'students': saved_names})
                return

            if path == '/api/open_folder':
                zid = str(body.get('zuoyeId') or '').strip()
                if not ZUOYE_ID_RE.match(zid):
                    raise ValueError('无效的 zuoyeId')
                target = (WORK_ROOT / zid / 'prepped').resolve()
                if not target.is_dir():
                    target = (WORK_ROOT / zid).resolve()
                if target.is_dir() and sys.platform == 'win32':
                    os.startfile(str(target))  # type: ignore[attr-defined]
                self._send_json({'ok': True, 'path': str(target)})
                return

            if path == '/api/shutdown':
                self._send_json({'ok': True, 'message': '服务即将关闭'})

                def _bye():
                    time.sleep(0.35)
                    if _SERVER_REF is not None:
                        _SERVER_REF.shutdown()

                threading.Thread(target=_bye, daemon=True).start()
                return

            self._send_json({'error': f'未找到路由：{path}'}, status=404)
        except Exception as exc:
            self._send_json({'error': str(exc), 'trace': traceback.format_exc()[-600:]}, status=500)


def _find_free_port(preferred: int = 8765) -> int:
    for port in range(preferred, preferred + 30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(('127.0.0.1', port))
                return port
            except OSError:
                continue
    return preferred


def run_server(port: int = 18765, open_browser: bool = True) -> int:
    global _SERVER_REF
    WORK_ROOT.mkdir(parents=True, exist_ok=True)
    bind_port = _find_free_port(port)
    srv = ThreadingHTTPServer(('127.0.0.1', bind_port), WorkbenchHandler)
    _SERVER_REF = srv
    port_file = _ROOT / 'workbench.port'
    if getattr(sys, 'frozen', False):
        _activate({})
    if _VAULT.exists():
        try:
            _activate(session_access.vault(_VAULT))
        except Exception:
            _activate({'key': 'unavailable', 'label': '会话需重新登录'})
    port_file.write_text(str(bind_port), encoding='utf-8')
    url = f'http://127.0.0.1:{bind_port}/'
    if open_browser:
        threading.Timer(0.45, lambda: webbrowser.open(url)).start()
    print(json.dumps({'url': url, 'port': bind_port, 'work_root': str(WORK_ROOT)}, ensure_ascii=False), flush=True)
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        try:
            if port_file.read_text().strip() == str(bind_port):
                port_file.unlink(missing_ok=True)
        except OSError:
            pass
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description='爱问云「改作业」本地批改工作台服务')
    p.add_argument('--port', type=int, default=18765, help='监听端口（默认 18765）')
    p.add_argument('--no-browser', action='store_true', help='启动后不自动打开浏览器')
    args = p.parse_args(argv)
    return run_server(port=args.port, open_browser=not args.no_browser)


if __name__ == '__main__':
    raise SystemExit(main())
