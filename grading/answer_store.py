#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""爱问云批改工作台：本地答案持久化库 + 答案 PDF 智能分板块自动提取模块。

核心能力：
1. 零 Token 解析多栏/单栏数学答案 PDF（基于 PyMuPDF），自动识别：
   - 独立板块（课前预习 / 课后巩固 / 课后作业 / 出门测 / 随堂测 / 课堂例题 / 知识清单）；
   - 分散型预习题（如极方数学讲义中无独立预习区，但题干标注「（预习）」的题目）；
   - 专题编号（如「专题十五」↔「专题15」「第15讲」），自动核对是否与当前作业框匹配防传错；
2. 本地答案库持久化（.grading_work/answer_library/）：
   - 按作业框落盘 .grading_work/<zuoyeId>/answer_key.json；
   - 同步沉淀到全局答案库 keys/（同专题同类型跨班级自动匹配复用，如 A 班存过，B/C 班零配置直接用）；
   - 缓存已上传过的完整答案 PDF 到 pdfs/（传一次《专题十五答案.pdf》，课前预习与课后巩固自动各取所需）。
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import shutil
import time
from pathlib import Path
from typing import Any

from PIL import Image

HERE = Path(__file__).resolve().parent


def _find_repo_root() -> Path:
    for parent in HERE.parents:
        if (parent / 'net.py').is_file() and (parent / 'banshu_export.py').is_file():
            return parent
    return HERE.parent


REPO_ROOT = _find_repo_root()
WORK_ROOT = REPO_ROOT / '.grading_work'
LIB_ROOT = WORK_ROOT / 'answer_library'
LIB_KEYS_DIR = LIB_ROOT / 'keys'
LIB_PDFS_DIR = LIB_ROOT / 'pdfs'
LIB_KEYS_INDEX = LIB_ROOT / 'keys_index.json'
LIB_PDFS_INDEX = LIB_ROOT / 'pdfs_index.json'


# ---------------------------------------------------------------- 专题号与作业类型规范化

_CN_DIGITS = {
    '零': 0, '〇': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4,
    '五': 5, '六': 6, '七': 7, '八': 8, '九': 9,
}


def _cn_to_int(s: str) -> int | None:
    s = str(s or '').strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if s == '十':
        return 10
    total = 0
    if '百' in s:
        a, s = s.split('百', 1)
        total += (_CN_DIGITS.get(a, 1) if a else 1) * 100
    if '十' in s:
        a, s = s.split('十', 1)
        total += (_CN_DIGITS.get(a, 1) if a else 1) * 10
    if s:
        if s in _CN_DIGITS:
            total += _CN_DIGITS[s]
        else:
            return None
    return total if total > 0 else None


def extract_topic_tag(text: str) -> str:
    """从作业标题或 PDF 文件名/首页中提取规范化专题标识（如 '专题15' / '第15讲' / '第3章'）。"""

    s = str(text or '')
    patterns = [
        (r'专题\s*([0-9]+|[一二三四五六七八九十百两]+)', '专题'),
        (r'第\s*([0-9]+|[一二三四五六七八九十百两]+)\s*讲', '专题'),
        (r'第\s*([0-9]+|[一二三四五六七八九十百两]+)\s*课', '第课'),
        (r'第\s*([0-9]+|[一二三四五六七八九十百两]+)\s*章', '第章'),
        (r'第\s*([0-9]+|[一二三四五六七八九十百两]+)\s*单元', '单元'),
    ]
    for pat, prefix in patterns:
        m = re.search(pat, s)
        if m:
            num = _cn_to_int(m.group(1))
            if num is not None:
                return f'{prefix}{num}'
    return ''


def classify_homework_kind(title: str, notes: list[str] | None = None) -> str:
    """识别作业类型：课前预习 | 课后巩固 | 课堂测验 | 其他作业。"""

    t = str(title or '')
    if '预习' in t:
        return '课前预习'
    if '巩固' in t or '课后' in t:
        return '课后巩固'
    if '出门测' in t or '小测' in t or '测试' in t or '检测' in t:
        return '课堂测验'
    n_txt = ' '.join(notes or [])
    if '预习' in n_txt:
        return '课前预习'
    if '巩固' in n_txt or '课后' in n_txt:
        return '课后巩固'
    if '出门测' in n_txt or '测试' in n_txt:
        return '课堂测验'
    return '其他作业'


def parse_page_range(spec: str, total_pages: int) -> list[int]:
    """解析页码范围字符串（如 '6-7'、'1,3,6-7'），空字符串表示全部页。"""

    s = str(spec or '').strip()
    if not s:
        return list(range(1, total_pages + 1))
    pages: list[int] = []
    seen: set[int] = set()
    for part in re.split(r'[,，\s]+', s):
        part = part.strip()
        if not part:
            continue
        if '-' in part:
            a, b = part.split('-', 1)
            if a.isdigit() and b.isdigit():
                lo, hi = max(1, int(a)), min(total_pages, int(b))
                for p in range(lo, hi + 1):
                    if p not in seen:
                        seen.add(p)
                        pages.append(p)
        elif part.isdigit():
            p = int(part)
            if 1 <= p <= total_pages and p not in seen:
                seen.add(p)
                pages.append(p)
    return pages or list(range(1, total_pages + 1))


def format_page_spec(pages: list[int]) -> str:
    """将排序后的页码列表压缩为紧凑字符串，例如 [1, 2, 3, 6, 7] -> '1-3,6-7'。"""

    uniq = sorted({int(p) for p in pages if int(p) > 0})
    if not uniq:
        return ''
    ranges: list[str] = []
    start = prev = uniq[0]
    for p in uniq[1:]:
        if p == prev + 1:
            prev = p
        else:
            ranges.append(f'{start}-{prev}' if prev > start else str(start))
            start = prev = p
    ranges.append(f'{start}-{prev}' if prev > start else str(start))
    return ','.join(ranges)


# ---------------------------------------------------------------- PDF 智能分板块解析

_HEADER_FOOTER_RES = [
    re.compile(r'极方：.*?\d+\s*/\s*\d+'),
    re.compile(r'^\d+\s*/\s*\d+$'),
    re.compile(r'^第\s*\d+\s*页\s*(?:共\s*\d+\s*页)?$'),
    re.compile(r'^【极方数学】[^—\n]{0,40}$'),
]

_SECTION_HEADING_RE = re.compile(
    r'^(?:[◆◇■□●★☆▲▼]\s*)?'
    r'(?:第[一二三四五六七八九十\d]+部分[\s：:·]*|'
    r'[一二三四五六七八九十]+[、\.．]\s*|'
    r'Part\s*\d+[\s：:·]*)'
    r'(.+)$',
    re.IGNORECASE,
)

_DIRECT_SECTION_KEYWORDS = [
    ('课后巩固', ['课后巩固', '巩固区', '巩固练习', '课后作业', '课后练习', '课后训练', '课后提升']),
    ('课前预习', ['课前预习', '预习区', '预习自测', '预习检测', '课前导学', '预习作业']),
    ('课堂测验', ['出门测', '随堂测', '当堂检测', '课堂测验', '课后测', '小测验', '达标检测']),
    ('知识清单', ['知识清单', '知识梳理', '知识要点', '考点梳理', '概念梳理']),
    ('课堂精讲', ['精讲', '例题', '课堂练习', '性质与判定', '题型']),
]

_Q_START_INLINE_RE = re.compile(r'^(\d{1,2})\s*[\.．、]\s*(.*)$')
_Q_START_BARE_RE = re.compile(r'^(\d{1,2})\s*[\.．、]$')
_SUBHEAD_STOP_RE = re.compile(r'^(?:[◼⚫◆◇■●★]\s*$|题型[一二三四五六七八九十\d]+[：:]|Part[-\s]?\d+|模块[一二三四五六七八九十\d]+)')
_PREVIEW_TAG_RE = re.compile(r'[（(【\[]\s*预习\s*[）)】\]]')
_CLASS_TAG_RE = re.compile(r'[（(【\[]\s*课堂\s*[）)】\]]')


def _classify_section_kind(heading: str) -> str:
    h = str(heading or '').strip()
    for kind, kws in _DIRECT_SECTION_KEYWORDS:
        if any(kw in h for kw in kws):
            return kind
    return '其他板块'


def _is_running_header_footer(line: str, page_idx: int) -> bool:
    s = line.strip()
    if not s:
        return True
    # 首页标题保留，后续页重复出现的页眉跳过
    if page_idx > 1 and re.match(r'^【极方数学】', s):
        return True
    for rx in _HEADER_FOOTER_RES:
        if rx.search(s):
            if page_idx == 1 and s.startswith('【极方数学】') and '/' not in s:
                return False
            return True
    return False


def _detect_section_heading(line: str) -> tuple[str, str] | None:
    """若该行是大板块标题，返回 (section_title, section_kind)，否则返回 None。"""

    s = line.strip()
    if not s or len(s) > 42:
        return None
    # 排除解答正文与选择题选项
    if s.startswith(('【解答】', '解：', '证明：', '故选', '故答案为', '∵', '∴', '说明', 'A', 'B', 'C', 'D', '（', '(')):
        return None

    # 1. 带 ◆ / 第X部分 明确标记
    if s.startswith('◆') or re.match(r'^第[一二三四五六七八九十\d]+部分\b', s):
        clean = s.lstrip('◆◇■□●★☆ ').strip()
        return clean, _classify_section_kind(clean)

    # 2. 短标题直接命中核心板块名（如 "课后巩固区"、"出门测"、"课前预习"）
    if len(s) <= 22:
        for kind, kws in _DIRECT_SECTION_KEYWORDS[:4]:
            if any(kw in s for kw in kws) and not re.search(r'[，。；？！：]', s):
                clean = s.lstrip('◆◇■□●★☆▲▼一二三四五六七八九十、.． ').strip()
                return clean, kind

    # 3. 常规一级标题（一、xxx）仅当包含已知板块关键词时视为大板块
    m = _SECTION_HEADING_RE.match(s)
    if m and not s.startswith(('1.', '2.', '3.', '4.', '5.', '6.', '7.', '8.', '9.')):
        kind = _classify_section_kind(s)
        if kind != '其他板块':
            clean = s.lstrip('◆◇■□●★☆ ').strip()
            return clean, kind
    return None


def _parse_pdf_structure(doc: Any) -> dict[str, Any]:
    """将 PyMuPDF Document 解析为结构化板块与题目清单。"""

    total_pages = len(doc)
    first_page_text = doc[0].get_text('text') if total_pages else ''
    doc_topic = extract_topic_tag(first_page_text)

    # 按页抽取清洗后的行流：(page_no, text)
    stream: list[tuple[int, str]] = []
    for pno in range(1, total_pages + 1):
        raw = doc[pno - 1].get_text('text') or ''
        for ln in raw.splitlines():
            s = ln.strip()
            if not s or _is_running_header_footer(s, pno):
                continue
            stream.append((pno, s))

    # 切分为大板块
    sections: list[dict[str, Any]] = []
    cur_sec: dict[str, Any] = {
        'index': 0,
        'title': '卷首说明',
        'kind': '卷首',
        'start_page': 1,
        'end_page': 1,
        'lines': [],
    }
    for pno, s in stream:
        hit = _detect_section_heading(s)
        if hit:
            if cur_sec['lines'] or cur_sec['kind'] != '卷首':
                sections.append(cur_sec)
            sec_title, sec_kind = hit
            cur_sec = {
                'index': len(sections),
                'title': sec_title,
                'kind': sec_kind,
                'start_page': pno,
                'end_page': pno,
                'lines': [],
            }
        else:
            cur_sec['end_page'] = pno
            cur_sec['lines'].append((pno, s))
    if cur_sec['lines'] or not sections:
        sections.append(cur_sec)

    # 在每个非知识清单板块内切分题目
    for sec in sections:
        questions: list[dict[str, Any]] = []
        if sec['kind'] in ('知识清单', '卷首'):
            sec['questions'] = questions
            sec['pages'] = sorted({p for p, _ in sec['lines']}) or [sec['start_page']]
            continue

        lines = sec['lines']
        i = 0
        cur_q: dict[str, Any] | None = None
        last_qnum = 0

        def _flush_q():
            nonlocal cur_q
            if cur_q is None:
                return
            full_txt = '\n'.join(cur_q['raw_lines']).strip()
            # 识别标签
            tag = ''
            head_sample = ' '.join(cur_q['raw_lines'][:3])
            if _PREVIEW_TAG_RE.search(head_sample):
                tag = '预习'
            elif _CLASS_TAG_RE.search(head_sample):
                tag = '课堂'
            # 提取最终答案提示（故选 / 故答案为 / 括弧内字母）
            ans_matches = re.findall(r'(?:故选[：:]\s*([^。．\n]+)|故答案为[：:]\s*([^。．]+))', full_txt)
            short_ans_parts = [re.sub(r'\s+', '', (a or b)).strip() for a, b in ans_matches if (a or b)]
            short_ans = '；'.join(short_ans_parts)
            if not short_ans:
                # 兜底：题干首句括号里的单字母选项
                m_opt = re.search(r'[（(]\s*([A-D])\s*[）)]', head_sample)
                if m_opt:
                    short_ans = m_opt.group(1)
                elif '【解答】' in full_txt:
                    sol_tail = full_txt.split('【解答】', 1)[1].strip().splitlines()
                    conclusions = [ln.strip() for ln in sol_tail if ln.strip().startswith('∴')]
                    if conclusions:
                        short_ans = conclusions[-1][:40]
                    else:
                        short_ans = '解答/证明题'
            cur_q['tag'] = tag
            cur_q['text'] = full_txt
            cur_q['short_answer'] = short_ans
            cur_q['pages'] = sorted(cur_q['page_set'])
            del cur_q['page_set']
            del cur_q['raw_lines']
            questions.append(cur_q)
            cur_q = None

        while i < len(lines):
            pno, s = lines[i]
            # 跳过纯装饰符 / 题型子标题（不纳入上一题结尾）
            if s in ('◼', '⚫', '◆', '●', '■'):
                i += 1
                continue
            if re.match(r'^(?:题型[一二三四五六七八九十\d]+[：:]|Part[-\s]?\d+\b)', s, re.I):
                _flush_q()
                i += 1
                continue

            # 判定是否新题起点：
            # 情况1：单独一行的 "3." 且下一行不是小问或纯数字
            m_bare = _Q_START_BARE_RE.match(s)
            m_inline = _Q_START_INLINE_RE.match(s) if not m_bare else None

            is_new_q = False
            qnum = 0
            first_content = ''

            if m_bare:
                cand_num = int(m_bare.group(1))
                # 校验递增合理性（防止解答里某行恰好写 "1." 误切，除非还没进入【解答】或号数紧跟）
                in_sol = cur_q is not None and any('【解答】' in x for x in cur_q['raw_lines'])
                if (last_qnum == 0 and cand_num == 1) or (cand_num == last_qnum + 1) or (in_sol and last_qnum < cand_num <= last_qnum + 3):
                    is_new_q = True
                    qnum = cand_num
                    # 合并紧随其后的首行文本
                    if i + 1 < len(lines):
                        next_pno, next_s = lines[i + 1]
                        first_content = f'{qnum}. {next_s}'
                        i += 1
                        pno_set = {pno, next_pno}
                    else:
                        first_content = f'{qnum}.'
                        pno_set = {pno}
                else:
                    pno_set = {pno}
            elif m_inline:
                cand_num = int(m_inline.group(1))
                rest = m_inline.group(2).strip()
                # 排除 "1.5" / "10.2" 等小数或解答内编号
                in_sol = cur_q is not None and any('【解答】' in x for x in cur_q['raw_lines'])
                looks_like_stem = bool(rest) and not rest[0].isdigit()
                if looks_like_stem and (
                    (last_qnum == 0 and cand_num == 1)
                    or (cand_num == last_qnum + 1 and (cur_q is None or in_sol or _PREVIEW_TAG_RE.search(rest) or _CLASS_TAG_RE.search(rest)))
                    or (in_sol and last_qnum < cand_num <= last_qnum + 2 and (len(rest) >= 4 or _PREVIEW_TAG_RE.search(rest) or _CLASS_TAG_RE.search(rest)))
                ):
                    is_new_q = True
                    qnum = cand_num
                    first_content = f'{qnum}. {rest}'
                    pno_set = {pno}
                else:
                    pno_set = {pno}
            else:
                pno_set = {pno}

            if is_new_q:
                _flush_q()
                last_qnum = qnum
                cur_q = {
                    'qid': str(qnum),
                    'section_title': sec['title'],
                    'section_kind': sec['kind'],
                    'page_set': set(pno_set),
                    'raw_lines': [first_content],
                }
            elif cur_q is not None:
                cur_q['page_set'].add(pno)
                cur_q['raw_lines'].append(s)

            i += 1

        _flush_q()
        sec['questions'] = questions
        q_pages = sorted({p for q in questions for p in q['pages']})
        sec['pages'] = q_pages or sorted({p for p, _ in sec['lines']}) or [sec['start_page']]

    return {
        'total_pages': total_pages,
        'doc_topic': doc_topic,
        'sections': sections,
    }


def _format_extracted_answer_text(
    pdf_name: str,
    mode_label: str,
    questions: list[dict[str, Any]],
    pages: list[int],
    fallback_text: str = '',
) -> str:
    """将提取出的题目与解答整理成清晰、紧凑、适合 AI 批改与老师审阅的标准答案文本。"""

    page_spec = format_page_spec(pages)
    header = f'【自动提取自《{pdf_name}》· {mode_label}（第 {page_spec or "?"} 页，共 {len(questions)} 题）】'
    if not questions:
        return (header + '\n' + fallback_text.strip()).strip()

    qids_str = '、'.join(str(q['qid']) for q in questions)
    lines = [header, f'本次仅批改以下题号：{qids_str}（其余板块/课堂例题/出门测一律忽略不改）。', '']
    for q in questions:
        # 保留完整题干与【解答】，同时把过长连续空白折叠
        body = re.sub(r'[ \t]{2,}', ' ', q['text']).strip()
        lines.append(body)
        lines.append('')
    return '\n'.join(lines).strip()


def extract_answer_from_pdf_bytes(
    raw_pdf: bytes,
    pdf_name: str,
    target_kind: str = '',
    homework_title: str = '',
    homework_notes: list[str] | None = None,
) -> dict[str, Any]:
    """从答案 PDF 字节流中智能提取指定板块（课前预习 / 课后巩固 / 课堂测验 / 全部）的标准答案。"""

    import pymupdf

    doc = pymupdf.open(stream=raw_pdf, filetype='pdf')
    try:
        parsed = _parse_pdf_structure(doc)
        total_pages = parsed['total_pages']
        sections = parsed['sections']
        pdf_topic = extract_topic_tag(pdf_name) or parsed['doc_topic']
        hw_topic = extract_topic_tag(homework_title) or extract_topic_tag(' '.join(homework_notes or []))
        eff_kind = target_kind.strip() or classify_homework_kind(homework_title, homework_notes)

        # 收集可选板块摘要供前端展示切换按钮
        available_modes: list[dict[str, Any]] = []
        all_non_know_qs: list[dict[str, Any]] = []
        preview_tagged_qs: list[dict[str, Any]] = []

        for sec in sections:
            qs = sec.get('questions') or []
            if sec['kind'] not in ('知识清单', '卷首'):
                all_non_know_qs.extend(qs)
                preview_tagged_qs.extend([q for q in qs if q.get('tag') == '预习'])

        # 独立课前预习板块 vs 分散（预习）题
        dedicated_preview_secs = [s for s in sections if s['kind'] == '课前预习' and s.get('questions')]
        if dedicated_preview_secs:
            p_qs = [q for s in dedicated_preview_secs for q in s['questions']]
            p_pages = sorted({p for q in p_qs for p in q['pages']})
            available_modes.append({
                'kind': '课前预习',
                'label': f'课前预习（{len(p_qs)}题 · 第{format_page_spec(p_pages)}页）',
                'count': len(p_qs),
                'pages': format_page_spec(p_pages),
            })
        elif preview_tagged_qs:
            p_pages = sorted({p for q in preview_tagged_qs for p in q['pages']})
            available_modes.append({
                'kind': '课前预习',
                'label': f'课前预习（识别到 {len(preview_tagged_qs)} 道（预习）题 · 第{format_page_spec(p_pages)}页）',
                'count': len(preview_tagged_qs),
                'pages': format_page_spec(p_pages),
            })

        # 课后巩固板块
        consolidation_secs = [s for s in sections if s['kind'] == '课后巩固']
        if consolidation_secs:
            c_qs = [q for s in consolidation_secs for q in (s.get('questions') or [])]
            c_pages = sorted({p for s in consolidation_secs for p in (s.get('pages') or [])})
            available_modes.append({
                'kind': '课后巩固',
                'label': f'课后巩固（{len(c_qs)}题 · 第{format_page_spec(c_pages)}页）',
                'count': len(c_qs),
                'pages': format_page_spec(c_pages),
            })

        # 出门测 / 课堂测验板块
        quiz_secs = [s for s in sections if s['kind'] == '课堂测验']
        if quiz_secs:
            z_qs = [q for s in quiz_secs for q in (s.get('questions') or [])]
            z_pages = sorted({p for s in quiz_secs for p in (s.get('pages') or [])})
            available_modes.append({
                'kind': '课堂测验',
                'label': f'出门测/课堂测验（{len(z_qs)}题 · 第{format_page_spec(z_pages)}页）',
                'count': len(z_qs),
                'pages': format_page_spec(z_pages),
            })

        available_modes.append({
            'kind': '全部',
            'label': f'全部题目（共 {len(all_non_know_qs)} 题 · 1-{total_pages}页）',
            'count': len(all_non_know_qs),
            'pages': f'1-{total_pages}' if total_pages else '',
        })

        # 根据目标类型选定最终题目与页码
        chosen_qs: list[dict[str, Any]] = []
        chosen_pages: list[int] = []
        mode_label = eff_kind
        matched_auto = True
        fallback_text = ''

        if eff_kind == '课前预习':
            if dedicated_preview_secs:
                chosen_qs = [q for s in dedicated_preview_secs for q in s['questions']]
                chosen_pages = sorted({p for q in chosen_qs for p in q['pages']})
                mode_label = '课前预习区'
            elif preview_tagged_qs:
                chosen_qs = preview_tagged_qs
                chosen_pages = sorted({p for q in chosen_qs for p in q['pages']})
                mode_label = '课前预习（自动筛选全卷带「（预习）」标记题）'
            else:
                matched_auto = False
        elif eff_kind == '课后巩固':
            if consolidation_secs:
                chosen_qs = [q for s in consolidation_secs for q in (s.get('questions') or [])]
                chosen_pages = sorted({p for s in consolidation_secs for p in (s.get('pages') or [])})
                mode_label = consolidation_secs[0]['title'] or '课后巩固区'
                if not chosen_qs:
                    fallback_text = '\n'.join(ln for s in consolidation_secs for _, ln in s.get('lines') or [])
            else:
                matched_auto = False
        elif eff_kind == '课堂测验':
            if quiz_secs:
                chosen_qs = [q for s in quiz_secs for q in (s.get('questions') or [])]
                chosen_pages = sorted({p for s in quiz_secs for p in (s.get('pages') or [])})
                mode_label = quiz_secs[0]['title'] or '出门测'
                if not chosen_qs:
                    fallback_text = '\n'.join(ln for s in quiz_secs for _, ln in s.get('lines') or [])
            else:
                matched_auto = False
        else:
            chosen_qs = all_non_know_qs
            chosen_pages = list(range(1, total_pages + 1))
            mode_label = '全部题目'

        if not matched_auto:
            # 未命中特定板块时回退为全部并明确提示
            chosen_qs = all_non_know_qs
            chosen_pages = list(range(1, total_pages + 1))
            mode_label = f'未检测到「{eff_kind}」专属标记，已展开全部页面供核对'

        answer_text = _format_extracted_answer_text(pdf_name, mode_label, chosen_qs, chosen_pages, fallback_text)
        pdf_pages_spec = format_page_spec(chosen_pages)

        topic_warning = ''
        topic_match: bool | None = None
        if hw_topic and pdf_topic:
            topic_match = (hw_topic == pdf_topic)
            if not topic_match:
                topic_warning = f'注意：当前作业是「{hw_topic}」，但所选 PDF 识别为「{pdf_topic}」，请确认是否选错专题！'

        q_briefs = [
            {
                'qid': q['qid'],
                'tag': q.get('tag') or '',
                'pages': q.get('pages') or [],
                'short_answer': q.get('short_answer') or '',
                'preview': (q.get('text') or '').splitlines()[0][:68],
            }
            for q in chosen_qs
        ]

        return {
            'ok': True,
            'pdf_name': pdf_name,
            'total_pages': total_pages,
            'pdf_topic': pdf_topic,
            'hw_topic': hw_topic,
            'topic_match': topic_match,
            'topic_warning': topic_warning,
            'target_kind': eff_kind,
            'matched_auto': matched_auto,
            'mode_label': mode_label,
            'pdf_pages_spec': pdf_pages_spec,
            'question_count': len(chosen_qs),
            'questions': q_briefs,
            'answer_text': answer_text,
            'available_modes': available_modes,
        }
    finally:
        doc.close()


# ---------------------------------------------------------------- PDF 渲染与本地持久化

def render_pdf_pages_to_dir(raw_pdf: bytes, out_dir: Path, pdf_pages_spec: str = '', prefix: str = 'ans_pdf') -> list[str]:
    """将 PDF 指定页渲染为清晰 JPEG 图片落盘，返回文件路径列表。"""

    import pymupdf

    out_dir.mkdir(parents=True, exist_ok=True)
    saved: list[str] = []
    doc = pymupdf.open(stream=raw_pdf, filetype='pdf')
    try:
        chosen = parse_page_range(pdf_pages_spec, len(doc))
        for pno in chosen:
            page = doc[pno - 1]
            pix = page.get_pixmap(dpi=160)
            im = Image.frombytes('RGB' if pix.n == 3 else 'RGBA', [pix.width, pix.height], pix.samples).convert('RGB')
            if max(im.size) > 1600:
                sc = 1600.0 / max(im.size)
                im = im.resize((int(im.width * sc), int(im.height * sc)), Image.LANCZOS)
            out_p = out_dir / f'{prefix}_p{pno}.jpg'
            im.save(out_p, format='JPEG', quality=86, optimize=True)
            saved.append(str(out_p))
    finally:
        doc.close()
    return saved


def _read_index(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _write_index(path: Path, items: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding='utf-8')


def save_pdf_to_library(raw_pdf: bytes, pdf_name: str) -> dict[str, Any]:
    """将上传过的答案 PDF 存入本地全局答案库（按内容 sha256 去重）。"""

    LIB_PDFS_DIR.mkdir(parents=True, exist_ok=True)
    sha = hashlib.sha256(raw_pdf).hexdigest()[:16]
    pdf_id = f'pdf_{sha}'
    pdf_path = LIB_PDFS_DIR / f'{pdf_id}.pdf'
    if not pdf_path.is_file():
        pdf_path.write_bytes(raw_pdf)

    # 快速提取元信息
    parsed = extract_answer_from_pdf_bytes(raw_pdf, pdf_name, target_kind='全部')
    rec = {
        'pdf_id': pdf_id,
        'name': pdf_name,
        'path': str(pdf_path),
        'topic': parsed.get('pdf_topic') or '',
        'total_pages': parsed.get('total_pages') or 0,
        'available_modes': parsed.get('available_modes') or [],
        'size_kb': round(len(raw_pdf) / 1024, 1),
        'updated_at': int(time.time()),
    }
    items = [x for x in _read_index(LIB_PDFS_INDEX) if x.get('pdf_id') != pdf_id]
    items.insert(0, rec)
    _write_index(LIB_PDFS_INDEX, items)
    return rec


def get_library_pdf(pdf_id: str) -> tuple[dict[str, Any], bytes]:
    items = _read_index(LIB_PDFS_INDEX)
    rec = next((x for x in items if x.get('pdf_id') == pdf_id), None)
    if not rec:
        raise FileNotFoundError(f'本地答案库中未找到 PDF：{pdf_id}')
    p = Path(rec.get('path') or '')
    if not p.is_file():
        raise FileNotFoundError(f'PDF 文件已丢失：{p}')
    return rec, p.read_bytes()


def save_key_to_library(
    title: str,
    kind: str,
    answer_text: str,
    image_paths: list[str],
    pdf_pages_spec: str = '',
    source_pdf_id: str = '',
    source_pdf_name: str = '',
) -> dict[str, Any]:
    """将一份标准答案存入本地全局答案库，供同专题/同标题其他班级自动复用。"""

    topic = extract_topic_tag(title) or extract_topic_tag(source_pdf_name)
    norm_kind = kind or classify_homework_kind(title)
    slug_seed = f'{topic}|{norm_kind}|{title.strip()}' if topic else title.strip()
    key_id = 'key_' + hashlib.sha1(slug_seed.encode('utf-8')).hexdigest()[:12]

    key_dir = LIB_KEYS_DIR / key_id
    assets_dir = key_dir / 'assets'
    assets_dir.mkdir(parents=True, exist_ok=True)

    # 复制答案参考图到库目录（避免清理某个作业缓存时删掉库图片）
    src_paths = [Path(p).resolve() for p in (image_paths or []) if Path(p).is_file()]
    if src_paths:
        # 仅当源图不在当前 assets_dir 时才重写
        if not all(sp.parent == assets_dir.resolve() for sp in src_paths):
            for old in assets_dir.glob('*'):
                try:
                    old.unlink()
                except OSError:
                    pass
            saved_imgs: list[str] = []
            for idx, sp in enumerate(src_paths, 1):
                dst = assets_dir / f'lib_{idx}{sp.suffix.lower() or ".jpg"}'
                shutil.copy2(sp, dst)
                saved_imgs.append(str(dst))
        else:
            saved_imgs = [str(sp) for sp in src_paths]
    else:
        saved_imgs = [str(p) for p in sorted(assets_dir.glob('*.jpg'))]

    rec = {
        'key_id': key_id,
        'title': title.strip() or (f'【{norm_kind}】{topic}' if topic else key_id),
        'topic': topic,
        'kind': norm_kind,
        'answer_text': str(answer_text or '').strip(),
        'answer_images': saved_imgs,
        'image_count': len(saved_imgs),
        'pdf_pages_spec': str(pdf_pages_spec or '').strip(),
        'source_pdf_id': source_pdf_id,
        'source_pdf_name': source_pdf_name,
        'updated_at': int(time.time()),
    }
    (key_dir / 'key.json').write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding='utf-8')

    items = [x for x in _read_index(LIB_KEYS_INDEX) if x.get('key_id') != key_id]
    items.insert(0, {
        'key_id': key_id,
        'title': rec['title'],
        'topic': rec['topic'],
        'kind': rec['kind'],
        'image_count': rec['image_count'],
        'pdf_pages_spec': rec['pdf_pages_spec'],
        'source_pdf_id': source_pdf_id,
        'source_pdf_name': source_pdf_name,
        'text_preview': rec['answer_text'][:120],
        'updated_at': rec['updated_at'],
    })
    _write_index(LIB_KEYS_INDEX, items)
    return rec


def load_library_key(key_id: str) -> dict[str, Any] | None:
    p = LIB_KEYS_DIR / key_id / 'key.json'
    if not p.is_file():
        return None
    try:
        rec = json.loads(p.read_text(encoding='utf-8'))
        rec['answer_images'] = [x for x in (rec.get('answer_images') or []) if Path(x).is_file()]
        rec['image_count'] = len(rec['answer_images'])
        return rec
    except Exception:
        return None


def list_library() -> dict[str, Any]:
    """列出本地全局答案库中的所有已存答案与已存 PDF。"""

    keys: list[dict[str, Any]] = []
    for item in _read_index(LIB_KEYS_INDEX):
        kid = item.get('key_id')
        if kid and (LIB_KEYS_DIR / kid / 'key.json').is_file():
            keys.append(item)
    pdfs: list[dict[str, Any]] = []
    for item in _read_index(LIB_PDFS_INDEX):
        if Path(item.get('path') or '').is_file():
            pdfs.append(item)
    return {'keys': keys, 'pdfs': pdfs}


def delete_library_item(item_type: str, item_id: str) -> dict[str, Any]:
    if item_type == 'key':
        items = [x for x in _read_index(LIB_KEYS_INDEX) if x.get('key_id') != item_id]
        _write_index(LIB_KEYS_INDEX, items)
        shutil.rmtree(LIB_KEYS_DIR / item_id, ignore_errors=True)
    elif item_type == 'pdf':
        items = _read_index(LIB_PDFS_INDEX)
        kept = []
        for x in items:
            if x.get('pdf_id') == item_id:
                try:
                    Path(x.get('path') or '').unlink(missing_ok=True)
                except OSError:
                    pass
            else:
                kept.append(x)
        _write_index(LIB_PDFS_INDEX, kept)
    else:
        raise ValueError(f'未知删除类型：{item_type}')
    return list_library()


def find_matching_library(title: str, notes: list[str] | None = None) -> dict[str, Any]:
    """根据当前作业标题与说明，在本地答案库与 PDF 库中寻找最佳自动匹配。"""

    topic = extract_topic_tag(title) or extract_topic_tag(' '.join(notes or []))
    kind = classify_homework_kind(title, notes)
    lib = list_library()

    matched_key = None
    # 1. 优先精确标题匹配
    for k in lib['keys']:
        if k.get('title', '').strip() == title.strip():
            matched_key = load_library_key(k['key_id'])
            if matched_key:
                break
    # 2. 次选：同专题 + 同类型匹配（例如不同班级的「课后巩固 专题十五」）
    if not matched_key and topic:
        for k in lib['keys']:
            if k.get('topic') == topic and k.get('kind') == kind:
                matched_key = load_library_key(k['key_id'])
                if matched_key:
                    break

    matched_pdf = None
    if topic:
        for p in lib['pdfs']:
            if p.get('topic') == topic:
                matched_pdf = p
                break

    return {
        'topic': topic,
        'kind': kind,
        'matched_key': matched_key,
        'matched_pdf': matched_pdf,
    }


def save_homework_answer(
    zuoye_dir: Path,
    *,
    title: str = '',
    notes: list[str] | None = None,
    answer_text: str = '',
    answer_files: list[dict[str, Any]] | None = None,
    pdf_pages_spec: str = '',
    source_pdf_id: str = '',
    source_pdf_name: str = '',
    custom_instructions: str | None = None,
    clear_images: bool = False,
    save_to_library: bool = True,
) -> dict[str, Any]:
    """保存某个作业框的标准答案到本地，并可选同步沉淀到全局答案库。"""

    zuoye_dir.mkdir(parents=True, exist_ok=True)
    assets_dir = zuoye_dir / 'answer_assets'
    assets_dir.mkdir(parents=True, exist_ok=True)
    saved_images: list[str] = []

    if clear_images:
        for old in assets_dir.glob('*'):
            try:
                old.unlink()
            except OSError:
                pass

    if answer_files:
        for old in assets_dir.glob('*'):
            try:
                old.unlink()
            except OSError:
                pass
        for idx, af in enumerate(answer_files, 1):
            fname = str(af.get('name') or f'ans_{idx}.jpg')
            b64 = str(af.get('data_base64') or '')
            if ',' in b64:
                b64 = b64.split(',', 1)[1]
            if not b64:
                continue
            raw = base64.b64decode(b64)
            suf = Path(fname).suffix.lower()
            if suf == '.pdf':
                # 自动将完整 PDF 也沉淀进全局答案库，后续同专题其他作业无需重传
                pdf_rec = save_pdf_to_library(raw, fname)
                source_pdf_id = pdf_rec['pdf_id']
                source_pdf_name = fname
                saved_images.extend(render_pdf_pages_to_dir(raw, assets_dir, pdf_pages_spec, prefix=f'ans_{idx}'))
            else:
                im = Image.open(io.BytesIO(raw)).convert('RGB')
                if max(im.size) > 1600:
                    sc = 1600.0 / max(im.size)
                    im = im.resize((int(im.width * sc), int(im.height * sc)), Image.LANCZOS)
                out_p = assets_dir / f'ans_{idx}.jpg'
                im.save(out_p, format='JPEG', quality=86, optimize=True)
                saved_images.append(str(out_p))
    elif source_pdf_id and not clear_images:
        # 使用本地答案库中已存 PDF 重新按指定页码渲染
        pdf_rec, raw_pdf = get_library_pdf(source_pdf_id)
        source_pdf_name = source_pdf_name or pdf_rec.get('name') or ''
        for old in assets_dir.glob('*'):
            try:
                old.unlink()
            except OSError:
                pass
        saved_images = render_pdf_pages_to_dir(raw_pdf, assets_dir, pdf_pages_spec, prefix='ans_libpdf')
    elif not clear_images:
        # 复用已有图片
        saved_images = [str(p) for p in sorted(assets_dir.glob('*.jpg'))]

    prev_custom = ''
    prev_path = zuoye_dir / 'answer_key.json'
    if prev_path.is_file():
        try:
            prev_custom = str(json.loads(prev_path.read_text(encoding='utf-8')).get('custom_instructions') or '')
        except Exception:
            prev_custom = ''
    eff_custom = prev_custom if custom_instructions is None else str(custom_instructions).strip()

    kind = classify_homework_kind(title, notes)
    topic = extract_topic_tag(title) or extract_topic_tag(source_pdf_name)
    key_obj: dict[str, Any] = {
        'title': title,
        'topic': topic,
        'kind': kind,
        'answer_text': str(answer_text or '').strip(),
        'answer_images': saved_images,
        'pdf_pages_spec': str(pdf_pages_spec or '').strip(),
        'source_pdf_id': source_pdf_id,
        'source_pdf_name': source_pdf_name,
        'custom_instructions': eff_custom,
        'updated_at': int(time.time()),
    }
    (zuoye_dir / 'answer_key.json').write_text(json.dumps(key_obj, ensure_ascii=False, indent=2), encoding='utf-8')

    if save_to_library and (key_obj['answer_text'] or key_obj['answer_images']):
        lib_rec = save_key_to_library(
            title=title or zuoye_dir.name,
            kind=kind,
            answer_text=key_obj['answer_text'],
            image_paths=saved_images,
            pdf_pages_spec=key_obj['pdf_pages_spec'],
            source_pdf_id=source_pdf_id,
            source_pdf_name=source_pdf_name,
        )
        key_obj['library_key_id'] = lib_rec['key_id']
        (zuoye_dir / 'answer_key.json').write_text(json.dumps(key_obj, ensure_ascii=False, indent=2), encoding='utf-8')

    return key_obj


def apply_library_key_to_homework(zuoye_dir: Path, key_id: str) -> dict[str, Any]:
    """把全局答案库的一条答案直接复制应用到当前作业框。"""

    rec = load_library_key(key_id)
    if not rec:
        raise FileNotFoundError(f'本地答案库中未找到答案：{key_id}')
    assets_dir = zuoye_dir / 'answer_assets'
    assets_dir.mkdir(parents=True, exist_ok=True)
    for old in assets_dir.glob('*'):
        try:
            old.unlink()
        except OSError:
            pass
    copied: list[str] = []
    for idx, img_p in enumerate(rec.get('answer_images') or [], 1):
        sp = Path(img_p)
        if sp.is_file():
            dst = assets_dir / f'ans_apply_{idx}{sp.suffix.lower() or ".jpg"}'
            shutil.copy2(sp, dst)
            copied.append(str(dst))

    key_obj = {
        'title': rec.get('title') or '',
        'topic': rec.get('topic') or '',
        'kind': rec.get('kind') or '',
        'answer_text': rec.get('answer_text') or '',
        'answer_images': copied,
        'pdf_pages_spec': rec.get('pdf_pages_spec') or '',
        'source_pdf_id': rec.get('source_pdf_id') or '',
        'source_pdf_name': rec.get('source_pdf_name') or '',
        'library_key_id': key_id,
        'updated_at': int(time.time()),
    }
    (zuoye_dir / 'answer_key.json').write_text(json.dumps(key_obj, ensure_ascii=False, indent=2), encoding='utf-8')
    return key_obj


def load_homework_answer(zuoye_dir: Path, title: str = '', notes: list[str] | None = None, auto_hydrate: bool = True) -> dict[str, Any]:
    """读取当前作业框答案；若本框尚未保存且开启 auto_hydrate，自动在本地答案库/PDF 库匹配复用。"""

    p = zuoye_dir / 'answer_key.json'
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding='utf-8'))
            data['answer_images'] = [x for x in (data.get('answer_images') or []) if Path(x).is_file()]
            if data.get('answer_text') or data.get('answer_images'):
                data.setdefault('source', 'local')
                return data
        except Exception:
            pass

    empty = {
        'answer_text': '',
        'answer_images': [],
        'pdf_pages_spec': '',
        'source_pdf_id': '',
        'source_pdf_name': '',
        'source': 'none',
    }
    if not auto_hydrate or not title:
        return empty

    match = find_matching_library(title, notes)
    if match.get('matched_key'):
        mk = match['matched_key']
        return {
            'title': mk.get('title') or title,
            'topic': mk.get('topic') or match['topic'],
            'kind': mk.get('kind') or match['kind'],
            'answer_text': mk.get('answer_text') or '',
            'answer_images': mk.get('answer_images') or [],
            'pdf_pages_spec': mk.get('pdf_pages_spec') or '',
            'source_pdf_id': mk.get('source_pdf_id') or '',
            'source_pdf_name': mk.get('source_pdf_name') or '',
            'library_key_id': mk.get('key_id') or '',
            'source': 'library_auto',
            'source_label': f'已自动匹配本地答案库：{mk.get("title")}',
        }

    if match.get('matched_pdf'):
        mp = match['matched_pdf']
        empty['suggested_pdf'] = mp
        empty['source'] = 'pdf_suggested'
        empty['source_label'] = f'本地答案库已有同专题 PDF：《{mp.get("name")}》，可一键自动提取「{match["kind"]}」答案'
    return empty
