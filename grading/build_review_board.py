#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""零 Token 生成红/黄/绿三级作业复核看板（单文件 HTML）。

根据 manifest.json（拉图质检清单）和 grading_plan.json（Codex 批改计划），
自动在学生照片预览副本上绘制计划盖章的红勾/半对/红叉，并生成可离线打开的
HTML 快审面板。老师只需 30 秒扫一眼红/黄灯卡片，即可导出最终确认计划。
"""

from __future__ import annotations

import argparse
import base64
import html
import io
import json
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont


VERDICT_COLORS = {
    'correct': (22, 163, 74),
    'half': (217, 119, 6),
    'wrong': (220, 38, 38),
    'missing': (185, 28, 28),
    'unclear': (147, 51, 234),
}

RATING_OPTIONS = ('-', '优秀', '良好', '不错', '过关', '努力')


def _encode_preview_file(img_path: Path, max_edge: int = 920) -> str:
    """将已渲染好的草稿预演图缩放并编码为 data URI。"""

    im = Image.open(img_path).convert('RGB')
    w, h = im.size
    if max(w, h) > max_edge:
        scale = max_edge / float(max(w, h))
        im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format='JPEG', quality=78, optimize=True)
    return 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')


def _draw_stamps_preview(img_path: Path, stamps: list[dict[str, Any]], max_edge: int = 920) -> str:
    """在图片副本上画出拟盖印章预览，返回 data:image/jpeg;base64 字符串。"""

    im = Image.open(img_path).convert('RGB')
    w, h = im.size
    if max(w, h) > max_edge:
        scale = max_edge / float(max(w, h))
        im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.LANCZOS)
        w, h = im.size

    draw = ImageDraw.Draw(im)
    r = max(14, int(min(w, h) * 0.026))
    lw = max(3, r // 5)
    font = ImageFont.load_default()

    for st in stamps:
        xp = float(st.get('x_pct', 50))
        yp = float(st.get('y_pct', 50))
        kind = str(st.get('mark') or st.get('verdict') or 'wrong').lower()
        qid = str(st.get('qid') or '')
        cx = int(w * xp / 100.0)
        cy = int(h * yp / 100.0)
        red = (232, 36, 46)
        if kind in ('correct', 'right', 'ok', 'check'):
            pts = [(cx - r, cy), (cx - r // 4, cy + r * 0.75), (cx + r * 1.1, cy - r * 0.85)]
            draw.line(pts, fill=red, width=lw, joint='curve')
        elif kind in ('half', 'partial'):
            pts = [(cx - r, cy), (cx - r // 4, cy + r * 0.75), (cx + r * 1.1, cy - r * 0.85)]
            draw.line(pts, fill=red, width=lw, joint='curve')
            draw.line([(cx + r * 0.1, cy + r * 0.4), (cx + r * 0.9, cy - r * 0.1)], fill=red, width=lw)
        else:
            draw.line([(cx - r, cy - r), (cx + r, cy + r)], fill=red, width=lw)
            draw.line([(cx - r, cy + r), (cx + r, cy - r)], fill=red, width=lw)
        if qid:
            draw.rectangle([(cx + r + 2, cy - 10), (cx + r + 30, cy + 8)], fill=(255, 255, 255))
            draw.text((cx + r + 5, cy - 7), f'Q{qid}', fill=red, font=font)

    buf = io.BytesIO()
    im.save(buf, format='JPEG', quality=78, optimize=True)
    return 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode('ascii')


def _classify_light(plan_item: dict[str, Any], manifest_stu: dict[str, Any] | None) -> str:
    light = str(plan_item.get('traffic_light') or '').lower()
    if light in ('red', 'yellow', 'green'):
        return light
    conf = str(plan_item.get('confidence') or 'high').lower()
    flags = set((manifest_stu or {}).get('flags') or [])
    if conf == 'photo_bad' or 'blurry' in flags or 'no_photos' in flags or 'possible_missing_pages' in flags:
        return 'red'
    if conf in ('low', 'medium'):
        return 'yellow'
    return 'green'


def build_html(
    manifest: dict[str, Any],
    plan: dict[str, Any],
    drafts_index: dict[str, Any] | None = None,
) -> str:
    stu_by_id = {str(s.get('studentId')): s for s in (manifest.get('students') or [])}
    draft_by_id = {
        str(d.get('studentId')): d for d in ((drafts_index or {}).get('drafts') or [])
    }
    groups: dict[str, list[dict[str, Any]]] = {'red': [], 'yellow': [], 'green': []}
    enriched_items: list[dict[str, Any]] = []

    for idx, item in enumerate(plan.get('students') or []):
        mstu = stu_by_id.get(str(item.get('studentId')))
        draft = draft_by_id.get(str(item.get('studentId')))
        if not mstu or not draft or draft.get('skip') or not draft.get('revision'):
            item = dict(item, skip=True, traffic_light='red' if item.get('traffic_light')=='red' else 'yellow',
                        hold_reason=(draft or {}).get('hold_reason') or item.get('hold_reason') or '请核对并保存草稿')
        light = _classify_light(item, mstu)
        stamps = item.get('stamps') or []
        previews: list[tuple[int, str]] = []
        # 优先使用 build_annotation.py 按官方 500 坐标系渲染的所见即所得预演图
        if draft and draft.get('preview_paths'):
            for pno_s, pv_s in sorted(draft['preview_paths'].items(), key=lambda kv: int(kv[0])):
                pv_path = Path(pv_s)
                if pv_path.is_file():
                    previews.append((int(pno_s), _encode_preview_file(pv_path)))
        elif mstu:
            for page_obj in mstu.get('pages') or []:
                pno = int(page_obj.get('page', 1))
                p_path = Path(page_obj.get('prepped_path') or page_obj.get('raw_path') or '')
                if p_path.is_file():
                    p_stamps = [s for s in stamps if int(s.get('page', 1)) == pno]
                    previews.append((pno, _draw_stamps_preview(p_path, p_stamps)))
        # 若已有草稿，默认展示自动计算分与拼接后的评语
        merged_item = dict(item)
        if draft:
            tpl = draft.get('pigai_payload_template') or {}
            if merged_item.get('score') in (None, '') and draft.get('final_score', -1) >= 0:
                merged_item['score'] = draft['final_score']
            if tpl.get('comment'):
                merged_item['comment'] = tpl['comment']
            if not merged_item.get('grade') and not merged_item.get('rating') and tpl.get('grade'):
                merged_item['grade'] = tpl['grade']
        entry = {
            'idx': idx,
            'light': light,
            'item': merged_item,
            'flags': (mstu or {}).get('flags') or [],
            'previews': previews,
        }
        groups[light].append(entry)
        enriched_items.append(entry)

    plan_json_escaped = json.dumps(plan, ensure_ascii=False).replace('</', '<\\/')
    title = html.escape(str(plan.get('title') or manifest.get('title') or '爱问云作业批改复核'))

    def render_card(entry: dict[str, Any]) -> str:
        it = entry['item']
        idx = entry['idx']
        light = entry['light']
        name = html.escape(str(it.get('studentName') or ''))
        score = it.get('score', '')
        rating = str(it.get('grade') or it.get('rating') or '-')
        if rating not in RATING_OPTIONS:
            rating = '-'
        comment = html.escape(str(it.get('comment') or ''))
        needs_rev = 'checked' if it.get('needs_revision') else ''
        is_skip = bool(it['skip']) if 'skip' in it else (light == 'red')
        hold_reason = str(it.get('hold_reason') or '').strip()
        flags_html = ''.join(f'<span class="tag">{html.escape(f)}</span>' for f in entry['flags'])
        if hold_reason:
            flags_html += f'<span class="tag tag-hold">留师验证：{html.escape(hold_reason)}</span>'
        q_rows = []
        verdict_opts = [('correct', '对 (correct)'), ('half', '半对 (half)'), ('wrong', '错 (wrong)'), ('missing', '漏交 (missing)')]
        for q_idx, q in enumerate(it.get('questions') or []):
            v = str(q.get('verdict') or 'wrong').lower()
            qid_str = str(q.get('qid', ''))
            opts_html = ''.join(
                f'<option value="{ov}" {"selected" if ov == v else ""}>{ol}</option>'
                for ov, ol in verdict_opts
            )
            if v not in {ov for ov, _ in verdict_opts}:
                opts_html += f'<option value="{html.escape(v)}" selected>{html.escape(v)}</option>'
            q_rows.append(
                f'<tr><td>{html.escape(qid_str)}</td>'
                f'<td class="v-{html.escape(v)}"><select class="f-qverdict" data-qidx="{q_idx}" data-qid="{html.escape(qid_str)}">{opts_html}</select></td>'
                f'<td>{html.escape(str(q.get("student_answer","")))}</td>'
                f'<td>{html.escape(str(q.get("note","")))}</td></tr>'
            )
        q_table = (
            '<table class="qtable"><thead><tr><th>题号</th><th>判定（改后自动同步印章）</th><th>识别作答</th><th>说明</th></tr></thead>'
            f'<tbody>{"".join(q_rows)}</tbody></table>'
        ) if q_rows else ''
        imgs_html = ''.join(
            f'<div class="imgbox"><div class="imgcap">第 {pno} 页（红印章为预演位置）</div>'
            f'<img src="{uri}" loading="lazy"/></div>'
            for pno, uri in entry['previews']
        ) or '<div class="empty">无本地图片预览</div>'
        rating_opts = ''.join(
            f'<option value="{r}" {"selected" if r == rating else ""}>{r}</option>'
            for r in RATING_OPTIONS
        )
        return f'''
        <article class="card light-{light}" data-idx="{idx}">
          <header class="card-head">
            <div><strong>{name}</strong> {flags_html}</div>
            <label class="skip-box"><input type="checkbox" class="f-skip" {"checked" if is_skip else ""}/> 仅保存批注草稿，暂不提交（留给老师验证）</label>
          </header>
          <div class="card-body">
            <div class="photos">{imgs_html}</div>
            <div class="panel">
              <div class="row">
                <label>评分：<input type="number" class="f-score" data-orig="{html.escape(str(score))}" min="0" max="100" value="{html.escape(str(score))}"/></label>
                <label>评优：<select class="f-rating">{rating_opts}</select></label>
                <label><input type="checkbox" class="f-rev" {needs_rev}/> 需要订正（默认不勾选）</label>
              </div>
              <label class="blk">评语：<textarea class="f-comment" rows="4">{comment}</textarea></label>
              {q_table}
            </div>
          </div>
        </article>'''

    sections_html = []
    meta = [
        ('red', f'🔴 红灯：漏交 / 提交错误 / 拍糊（{len(groups["red"])} 人，默认仅保存批注草稿留师验证）'),
        ('yellow', f'🟡 黄灯：已有红笔痕迹 / 字乱 / 存疑（{len(groups["yellow"])} 人，建议快审或留师验证）'),
        ('green', f'🟢 绿灯：高置信度（{len(groups["green"])} 人，可放行提交）'),
    ]
    for key, heading in meta:
        cards = ''.join(render_card(e) for e in groups[key]) or '<p class="none">无</p>'
        sections_html.append(f'<section><h2>{heading}</h2>{cards}</section>')

    return f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<title>{title} - 批改快审看板</title>
<style>
  body {{ font-family: "Microsoft YaHei", system-ui, sans-serif; margin: 0; background: #f3f5f9; color: #1f2937; }}
  .topbar {{ position: sticky; top: 0; z-index: 10; background: #1e3a8a; color: #fff; padding: 12px 20px; display: flex; justify-content: space-between; align-items: center; }}
  .topbar button {{ background: #22c55e; color: #fff; border: 0; border-radius: 6px; padding: 8px 16px; font-size: 14px; font-weight: 600; cursor: pointer; }}
  main {{ max-width: 1400px; margin: 16px auto; padding: 0 16px 60px; }}
  h2 {{ margin: 20px 0 10px; font-size: 17px; }}
  .card {{ background: #fff; border-radius: 10px; margin-bottom: 16px; box-shadow: 0 1px 4px rgba(0,0,0,.08); overflow: hidden; border-left: 6px solid #9ca3af; }}
  .light-red {{ border-left-color: #dc2626; }} .light-yellow {{ border-left-color: #d97706; }} .light-green {{ border-left-color: #16a34a; }}
  .card-head {{ background: #f8fafc; padding: 10px 16px; display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #e5e7eb; }}
  .tag {{ background: #fee2e2; color: #b91c1c; font-size: 12px; padding: 2px 7px; border-radius: 99px; margin-left: 6px; }}
  .tag-hold {{ background: #fef3c7; color: #92400e; }}
  .f-qverdict {{ padding: 2px 4px; font-size: 12px; }}
  .card-body {{ display: grid; grid-template-columns: 1.25fr 1fr; gap: 16px; padding: 14px 16px; }}
  .photos {{ display: flex; flex-direction: column; gap: 10px; }}
  .imgbox img {{ width: 100%; border: 1px solid #e5e7eb; border-radius: 6px; }}
  .imgcap {{ font-size: 12px; color: #64748b; margin-bottom: 4px; }}
  .row {{ display: flex; gap: 14px; align-items: center; flex-wrap: wrap; margin-bottom: 10px; }}
  .f-score {{ width: 70px; padding: 4px 6px; }}
  .blk {{ display: block; margin-bottom: 10px; }}
  .f-comment {{ width: 100%; box-sizing: border-box; margin-top: 4px; padding: 6px; font-family: inherit; }}
  .qtable {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
  .qtable th, .qtable td {{ border: 1px solid #e5e7eb; padding: 5px 7px; text-align: left; }}
  .qtable th {{ background: #f8fafc; }}
  .v-correct {{ color: #16a34a; font-weight: 600; }} .v-wrong, .v-missing {{ color: #dc2626; font-weight: 600; }} .v-half, .v-unclear {{ color: #d97706; font-weight: 600; }}
  .none {{ color: #6b7280; font-size: 14px; }}
</style>
</head>
<body>
<div class="topbar">
  <div><strong>{title}</strong> &nbsp;|&nbsp; 红灯 {len(groups["red"])} · 黄灯 {len(groups["yellow"])} · 绿灯 {len(groups["green"])}</div>
  <button id="btn-export">导出确认后的 confirmed_plan.json</button>
</div>
<main>{"".join(sections_html)}</main>
<script>
const BASE_PLAN = {plan_json_escaped};

function recalcOfficialScore(card) {{
  const selects = card.querySelectorAll('.f-qverdict');
  if (!selects.length) return;
  let c = 0, w = 0, h = 0;
  selects.forEach(sel => {{
    if (sel.value === 'correct') c++;
    else if (sel.value === 'half') h++;
    else w++;
  }});
  const tot = c + w + h;
  if (tot > 0) {{
    const sc = Math.floor(((c + 0.5 * h) / tot) * 100 + 0.5);
    const inp = card.querySelector('.f-score');
    inp.value = String(sc);
    inp.dataset.orig = String(sc);
  }}
}}

document.querySelectorAll('.f-qverdict').forEach(sel => {{
  sel.addEventListener('change', (ev) => {{
    const card = ev.target.closest('.card');
    recalcOfficialScore(card);
  }});
}});

document.getElementById('btn-export').addEventListener('click', () => {{
  const out = JSON.parse(JSON.stringify(BASE_PLAN));
  document.querySelectorAll('.card').forEach(card => {{
    const i = Number(card.dataset.idx);
    const s = out.students[i];
    if (!s) return;
    s.skip = card.querySelector('.f-skip').checked;
    const scEl = card.querySelector('.f-score');
    const sc = scEl.value;
    s.score = sc === '' ? null : Number(sc);
    // 仅当老师手动改写了总分（偏离自动算分）时开启 score_override，确保重跑第 3 步生效
    if (sc !== '' && sc !== (scEl.dataset.orig || '')) {{
      s.score_override = true;
    }}
    const selGrade = card.querySelector('.f-rating').value;
    s.grade = selGrade;
    s.rating = selGrade;
    s.needs_revision = card.querySelector('.f-rev').checked;
    s.comment = card.querySelector('.f-comment').value;
    // 同步单题判定与对应印章 mark
    const qVerdictById = {{}};
    card.querySelectorAll('.f-qverdict').forEach(sel => {{
      const qi = Number(sel.dataset.qidx);
      const qid = sel.dataset.qid;
      const nv = sel.value;
      if (Array.isArray(s.questions) && s.questions[qi]) {{
        s.questions[qi].verdict = nv;
      }}
      if (qid) qVerdictById[qid] = nv;
    }});
    if (Array.isArray(s.stamps)) {{
      s.stamps.forEach(st => {{
        const qid = String(st.qid || '');
        if (qid && qVerdictById[qid]) {{
          st.mark = (qVerdictById[qid] === 'correct' || qVerdictById[qid] === 'half') ? qVerdictById[qid] : 'wrong';
        }}
      }});
    }}
  }});
  const blob = new Blob([JSON.stringify(out, null, 2)], {{type: 'application/json'}});
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'confirmed_plan.json';
  a.click();
}});
</script>
</body>
</html>'''


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description='生成红/黄/绿三级批改复核看板 HTML')
    p.add_argument('--manifest', required=True, help='fetch_and_prep.py 生成的 manifest.json')
    p.add_argument('--plan', required=True, help='Codex 生成的 grading_plan.json')
    p.add_argument('--drafts-index', default='', help='可选 build_annotation.py 生成的 drafts_index.json（使用精确 500 坐标预演图）')
    p.add_argument('--out', default='', help='输出 HTML 路径（默认同目录 review_board.html）')
    args = p.parse_args(argv)

    manifest_path = Path(args.manifest).resolve()
    plan_path = Path(args.plan).resolve()
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    plan = json.loads(plan_path.read_text(encoding='utf-8'))
    drafts_index = None
    di_path = Path(args.drafts_index).resolve() if args.drafts_index else (manifest_path.parent / 'drafts' / 'drafts_index.json')
    if di_path.is_file():
        drafts_index = json.loads(di_path.read_text(encoding='utf-8'))
    out_path = Path(args.out).resolve() if args.out else (plan_path.parent / 'review_board.html')
    out_path.write_text(build_html(manifest, plan, drafts_index=drafts_index), encoding='utf-8')
    print(json.dumps({'review_board': str(out_path)}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
