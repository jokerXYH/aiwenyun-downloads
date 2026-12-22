#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""零 Token 本地数学等价性验算脚本（基于 SymPy）。

用途：避免大模型在分数/小数、根式化简、多项式展开、方程解集等题型上发生算术幻觉。
支持：
  python math_verify.py --student "0.5" --expected "1/2"
  python math_verify.py --student "(x-1)(x+2)" --expected "x^2+x-2"
  python math_verify.py --batch pairs.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import sympy as sp
from sympy.parsing.sympy_parser import (
    convert_xor,
    implicit_multiplication_application,
    parse_expr,
    standard_transformations,
    rationalize,
)

TRANSFORMS = standard_transformations + (
    implicit_multiplication_application,
    convert_xor,
    rationalize,
)

_LATEX_FRAC_RE = re.compile(r'\\d?frac\s*\{([^{}]+)\}\s*\{([^{}]+)\}')
_LATEX_SQRT_RE = re.compile(r'\\sqrt\s*\{([^{}]+)\}')
_SUPERSCRIPTS = str.maketrans({'²': '**2', '³': '**3', '⁴': '**4', '¹': '**1'})


def normalize_math(text: str) -> str:
    """将常见手写转写 / 中文标点 / 简易 LaTeX 规范化为可被 SymPy 解析的表达式。"""

    s = str(text or '').strip()
    s = s.replace('$', '').replace('\\left', '').replace('\\right', '')
    s = s.replace('×', '*').replace('·', '*').replace('÷', '/')
    s = s.replace('−', '-').replace('－', '-').replace('—', '-')
    s = s.replace('（', '(').replace('）', ')').replace('，', ',')
    s = s.replace('π', 'pi').replace('\\pi', 'pi')
    s = s.replace('°', '').replace('度', '')
    s = s.translate(_SUPERSCRIPTS)
    # 展开嵌套层数较浅的 \frac{a}{b} 与 \sqrt{x}
    for _ in range(4):
        ns = _LATEX_FRAC_RE.sub(r'((\1)/(\2))', s)
        ns = _LATEX_SQRT_RE.sub(r'sqrt(\1)', ns)
        if ns == s:
            break
        s = ns
    s = re.sub(r'\\cdot|\\times', '*', s)
    s = re.sub(r'\\div', '/', s)
    s = re.sub(r'\s+', '', s)
    return s


def _parse_single(expr_text: str) -> sp.Expr:
    norm = normalize_math(expr_text).replace('**','^')
    if not norm:
        raise ValueError('空表达式')
    if (len(norm) > 96 or not re.fullmatch(r'[a-zA-Z0-9()+*/.^-]+', norm)
            or re.search(r'[A-Za-z]{2}', norm.replace('sqrt','').replace('pi',''))
            or re.search(r'\.(?!\d)|\d{17}|\*\*|[eE]\d', norm)
            or (norm.count('^') and (norm.count('^') > 3 or re.search(r'\^(?![0-9](?:$|[+*/)-]))', norm)))):
        raise ValueError('复杂表达式需人工复核')
    return parse_expr(norm, transformations=TRANSFORMS, evaluate=True,
                      global_dict={'__builtins__': {}, 'Symbol':sp.Symbol, 'Integer':sp.Integer,
                                   'Float':sp.Float, 'Rational':sp.Rational, 'sqrt':sp.sqrt, 'pi':sp.pi})


def _split_multi(text: str) -> list[str]:
    """拆分多解（如 `x=1或x=-2`、`1, -2`、`1；-2`）。"""

    s = normalize_math(text)
    parts = [p.strip() for p in re.split(r'或|;|；|,', s) if p.strip()]
    return parts if len(parts) > 1 else [s]


def _expr_equiv(a_str: str, b_str: str) -> tuple[bool, str]:
    a_norm = normalize_math(a_str)
    b_norm = normalize_math(b_str)
    if not a_norm or not b_norm:
        return False, '空表达式'
    if a_norm == b_norm:
        return True, '字面一致'

    # 选择题单字母（A/B/C/D）直接比对
    if re.fullmatch(r'[A-Da-d]', a_norm) and re.fullmatch(r'[A-Da-d]', b_norm):
        ok = a_norm.upper() == b_norm.upper()
        return ok, '选择题字母比对'

    # 方程等价（含单个 `=`）
    if a_norm.count('=') == 1 and b_norm.count('=') == 1:
        al, ar = a_norm.split('=')
        bl, br = b_norm.split('=')
        ea = sp.simplify(_parse_single(al) - _parse_single(ar))
        eb = sp.simplify(_parse_single(bl) - _parse_single(br))
        if ea == 0 and eb == 0:
            return True, '恒等式一致'
        if eb != 0:
            ratio = sp.simplify(ea / eb)
            if ratio.is_number and ratio != 0:
                return True, f'方程等价（比例系数 {ratio}）'
        return False, f'方程不等价: ({ea}) vs ({eb})'

    ea = _parse_single(a_norm)
    eb = _parse_single(b_norm)
    diff = sp.simplify(sp.expand(ea - eb))
    if diff == 0:
        return True, '代数严格等价'
    return False, f'不等价（差值 {diff}）'


def verify_pair(student: str, expected: str, *, unordered=False) -> dict[str, Any]:
    """验证单道题学生答案与标准答案是否数学等价。"""

    try:
        if any(u in student for u in ('°','度')) != any(u in expected for u in ('°','度')):
            return dict(equivalent=None, reason='角度单位不同')
        s_parts = _split_multi(student)
        e_parts = _split_multi(expected)
        if any(re.search(r'/(?:\([^)]*[a-zA-Z]|[a-zA-Z])|sqrt\([^)]*[a-zA-Z]', x) for x in s_parts+e_parts):
            return dict(equivalent=None, reason='需核对定义域')
        if len(s_parts) != len(e_parts):
            return dict(equivalent=None, reason='答案数量不同')
        if len(s_parts) > 1 and not unordered:
            return dict(equivalent=all(_expr_equiv(a,b)[0] for a,b in zip(s_parts,e_parts)), reason='逐项按顺序比对')
        if len(s_parts) > 1:
            used = [False] * len(e_parts)
            for sp_item in s_parts:
                matched = False
                for idx, ep_item in enumerate(e_parts):
                    if not used[idx]:
                        ok, _ = _expr_equiv(sp_item, ep_item)
                        if ok:
                            used[idx] = True
                            matched = True
                            break
                if not matched:
                    return {
                        'equivalent': False,
                        'student': student,
                        'expected': expected,
                        'reason': f'多解未完全匹配：{sp_item}',
                    }
            return {
                'equivalent': True,
                'student': student,
                'expected': expected,
                'reason': '多解集合等价',
            }
        ok, reason = _expr_equiv(student, expected)
        return {
            'equivalent': ok,
            'student': student,
            'expected': expected,
            'reason': reason,
        }
    except Exception as exc:
        return {
            'equivalent': None,
            'student': student,
            'expected': expected,
            'reason': f'无法自动符号解析（请由模型/人工复核）: {exc}',
        }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description='零 Token 本地 SymPy 数学等价验算')
    p.add_argument('--student', help='学生答案表达式')
    p.add_argument('--expected', help='标准答案表达式')
    p.add_argument('--batch', help='批量校验 JSON 文件路径（元素含 qid/student/expected）')
    args = p.parse_args(argv)

    if args.batch:
        items = json.loads(Path(args.batch).read_text(encoding='utf-8'))
        results = []
        for item in items:
            res = verify_pair(str(item.get('student', '')), str(item.get('expected', '')))
            if 'qid' in item:
                res['qid'] = item['qid']
            results.append(res)
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 0

    if args.student is None or args.expected is None:
        p.error('请提供 --student 与 --expected，或使用 --batch <file.json>')
    res = verify_pair(args.student, args.expected)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
