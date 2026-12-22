import difflib
import hashlib
import json
import math
import re
from pathlib import Path

from PIL import Image

VALID = ('correct', 'half', 'wrong')
_EMPTY_TOKENS = {'未作答', '空白', '未填', '未写', '无作答', '空', '无'}
_TRANS = str.maketrans({
    '＝': '=', '－': '-', '—': '-', '−': '-', '＋': '+', '×': '*', '÷': '/',
    '（': '(', '）': ')', '，': ',', '；': ';', '：': ':', '。': '.', '、': ',',
})


def _norm_reading(text, *, strip_punct=False):
    s = str(text or '').strip().translate(_TRANS)
    s = s.replace('//', '∥')
    s = re.sub(r'^(?:证明|解答|解)\s*[:：]?\s*', '', s)
    s = re.sub(r'\s+', '', s)
    if s in _EMPTY_TOKENS:
        return ''
    if strip_punct:
        s = re.sub(r'[,.;:!?。，；：！？、"\'‘’“”`~·]', '', s)
    return s.upper()


def _math_tokens(norm_text):
    return ''.join(re.findall(r'[A-Z0-9∥=+\-*/°∠△⊥]+', norm_text))


def _strip_empty_blanks(text):
    s = str(text or '').strip().translate(_TRANS)
    parts = [p.strip() for p in re.split(r'[,;]', s)]
    cleaned = ['' if p in _EMPTY_TOKENS else p for p in parts]
    return ','.join(cleaned)


def same_reading(actual, other, kind=''):
    """判断两次读图转录是否一致：忽略 // 与 ∥、全半角标点差异，对长证明题允许极细微 OCR 虚字差。"""
    a_raw, b_raw = str(actual or '').strip(), str(other or '').strip()
    if kind == '多空' or any(tok in a_raw or tok in b_raw for tok in ('未作答', '空白', '未填', '无作答')):
        a_raw, b_raw = _strip_empty_blanks(a_raw), _strip_empty_blanks(b_raw)
    na = _norm_reading(a_raw, strip_punct=True)
    nb = _norm_reading(b_raw, strip_punct=True)
    if na == nb:
        return True
    if not na or not nb:
        return False
    is_subjective = kind in ('解答', '证明', '作图') or (
        not kind and min(len(na), len(nb)) >= 14
        and not re.fullmatch(r'[A-Z0-9.,+\-*/=]+', na)
    )
    if not is_subjective:
        return False
    text_ratio = difflib.SequenceMatcher(None, na, nb).ratio()
    if text_ratio < 0.85:
        return False
    ma, mb = _math_tokens(na), _math_tokens(nb)
    if ma or mb:
        return difflib.SequenceMatcher(None, ma, mb).ratio() >= 0.90
    return True


def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def answer_version(root):
    p = root / 'answer_key.json'
    if not p.exists():
        return ''
    data = json.loads(p.read_text(encoding='utf8'))
    return digest([data.get('answer_text'), data.get('custom_instructions'),
                   [hashlib.sha256(Path(x).read_bytes()).hexdigest() for x in data.get('answer_images', [])]])


def rules(text):
    out = {}
    for line in text.splitlines():
        if '|' not in line:
            continue
        cols = [x.strip() for x in line.split('|')]
        if not re.fullmatch(r'\d+(?:\(\d+\))?', cols[0]):
            continue
        if len(cols) < 3 or not cols[2] or cols[1] not in ('选择','数值','多空','多解','有序','代数','解答','证明','作图') or cols[0] in out:
            raise ValueError('请检查题号、题型或答案：' + line[:50])
        out[cols[0]] = cols[1:]
    return out


def compare(row, actual):
    from math_verify import verify_pair
    kind, expected = row[:2]
    if kind in ('解答','证明','作图') or not actual:
        return None
    if kind == '选择':
        if not re.fullmatch('[A-Za-z]+', actual):
            return None
        return 'correct' if actual.upper() == expected.upper() else 'wrong'
    if kind == '多空':
        parts = lambda s: re.split('[,，;；]', s)
        a, b = parts(actual), parts(expected)
        if len(a) != len(b) or not all(x.strip() for x in a + b):
            return None
        checks = [verify_pair(x, y)['equivalent'] for x, y in zip(a,b)]
        if None in checks:
            return None
        errors = checks.count(False)
        return 'correct' if not errors else ('wrong' if errors * 2 >= len(a) else 'half')
    ok = verify_pair(actual, expected, unordered=kind == '多解')['equivalent']
    return None if ok is None else ('correct' if ok else 'wrong')


def issues(plan, student, expected):
    qs = plan.get('questions') or []
    stamps = plan.get('stamps') or []
    ids = [q.get('qid') for q in qs]
    marks = {st.get('qid'):st.get('mark') for st in stamps}
    errors = []
    if not ids or not all(ids) or len(set(ids)) != len(ids):
        errors.append('题号缺失或重复')
    if expected and set(ids) != set(expected):
        errors.append('与标准题单不符：' + '、'.join(sorted(set(ids) ^ set(expected))))
    if len(marks) != len(stamps) or set(ids) != set(marks):
        errors.append('缺章、多章或重复盖章')
    if any(q.get('verdict') not in VALID or marks.get(q.get('qid')) != q.get('verdict') for q in qs):
        errors.append('判定未确认或印章不符')
    pages = {p['page'] for p in student.get('pages', [])}
    seen = []
    for st in stamps:
        x, y = (float(st.get(k, -1)) for k in ('x_pct','y_pct'))
        p = st.get('page')
        if p not in pages or not (1 <= x <= 99 and 1 <= y <= 99):
            errors.append('印章页码或坐标越界')
        if any(p == n and math.hypot(x-a, y-b) < 3 for n,a,b in seen):
            errors.append('印章重叠')
        seen.append((p,x,y))
    return list(dict.fromkeys(errors))


def crop(student, st, dest):
    pg = next((p for p in student['pages'] if p['page'] == st['page']), None)
    if not pg:
        return False
    src = next((pg[k] for k in ('hd_path','raw_path','prepped_path')
                if pg.get(k) and Path(pg[k]).is_file()), None)
    if not src:
        return False
    with Image.open(src) as im:
        w,h = im.size
        x,y = st['x_pct'], st['y_pct']
        xs,ys = (max(0,x-55), min(100,x+72)), (max(0,y-18), min(100,y+24))
        if src == pg.get('raw_path'):
            from build_annotation import _prepped_pct_to_raw_px
            u,v = zip(*(_prepped_pct_to_raw_px(a,b,pg,w,h) for a in xs for b in ys))
            piece = im.crop((int(min(u)),int(min(v)),int(max(u)),int(max(v))))
        else:
            piece = im.crop((int(w*xs[0]/100),int(h*ys[0]/100),int(w*xs[1]/100),int(h*ys[1]/100)))
        piece.thumbnail((1800,1300))
        piece.convert('RGB').save(dest, quality=94)
    return True


def seal(draft):
    files = [draft['info_plist_gz_path'], *draft['rcmds_files']]
    return digest([{k:v for k,v in draft.items() if k != 'revision'},
                   [hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in files]])


def validate(draft, root):
    if draft.get('skip') or draft.get('errors') or draft.get('revision') != seal(draft):
        raise ValueError('草稿未复核、文件已变化或版本过旧，请重新保存')
    if draft['answer_version'] != answer_version(root):
        raise ValueError('标准答案已更新，请重新批改')
    manifest = json.loads((root/'manifest.json').read_text(encoding='utf8'))
    match = [s for s in manifest['students'] if str(s['studentId']) == str(draft['studentId'])]
    if len(match) != 1 or match[0]['zuoyesId'] != draft['zuoyesId'] or match[0]['submission_file_id'] != draft['fileId']:
        raise ValueError('提交记录已变化，请重新拉取')
    plan = json.loads((root/'grading_plan.json').read_text(encoding='utf8'))
    rows = [s for s in plan['students'] if str(s.get('studentId')) == str(draft['studentId'])]
    if len(rows) != 1 or digest(rows[0]) != draft['plan_hash']:
        raise ValueError('批改计划已变化，请重新保存')


def page_gray(page):
    import numpy as np
    with Image.open(page.get('hd_path') or page['prepped_path']) as im:
        im.thumbnail((1350,1350))
        return np.asarray(im.convert('L'))


def align(plan, student, template):
    import cv2
    import numpy as np
    if not template or student['studentId'] == template.get('studentId'):
        return []
    sift = cv2.SIFT_create(nfeatures=1800)
    holds = []
    for pg in student['pages']:
        n = pg['page']
        pins = [p for p in template['pins'] if p['page'] == n]
        if not pins:
            continue
        ref = next((t for t in template['pages'] if t['page']==n), None)
        if not ref:
            continue
        a,b = page_gray(ref),page_gray(pg)
        ka,da = sift.detectAndCompute(a,None)
        kb,db = sift.detectAndCompute(b,None)
        if da is None or db is None:
            holds.append(f'第{n}页模板特征不足')
            continue
        pairs = cv2.BFMatcher().knnMatch(da,db,k=2)
        good = [p[0] for p in pairs if len(p)==2 and p[0].distance < .7*p[1].distance]
        if len(good) < 24:
            holds.append(f'第{n}页模板不符')
            continue
        src = np.float32([ka[m.queryIdx].pt for m in good])
        dst = np.float32([kb[m.trainIdx].pt for m in good])
        H, mask = cv2.findHomography(src,dst,cv2.RANSAC,4)
        if H is None or mask.sum() < max(20,len(good)*.55):
            holds.append(f'第{n}页模板对齐不可靠')
            continue
        for pin in pins:
            mark = next((st for st in plan['stamps'] if st['qid']==pin['qid']),None)
            if not mark:
                continue
            point = np.float32([[[pin['x_pct']*a.shape[1]/100,pin['y_pct']*a.shape[0]/100]]])
            x,y = cv2.perspectiveTransform(point,H)[0,0]
            xp,yp = float(x*100/b.shape[1]),float(y*100/b.shape[0])
            if n != mark['page'] or not (2<xp<98 and 2<yp<98) or math.hypot(mark['x_pct']-xp,mark['y_pct']-yp)>10:
                holds.append(pin['qid']+' 印章与模板不符')
                continue
            mark.update(x_pct=round(xp,1), y_pct=round(yp,1), aligned=True)
    return holds


def check_ink(plan, student):
    holds = []
    for pg in student.get('pages',[]):
        stamps = [st for st in plan['stamps'] if st['page']==pg['page']]
        if not stamps:
            continue
        gray = page_gray(pg)
        h,w = gray.shape
        radius = max(4,int(.026*w))
        for st in stamps:
            x,y = round(w*st['x_pct']/100),round(h*st['y_pct']/100)
            region = gray[max(0,y-radius):y+radius,max(0,x-radius):x+radius]
            if x<radius or y<radius or x+radius>=w or y+radius>=h or (region<150).mean()>.10:
                holds.append(st['qid']+' 印章靠边或可能遮字')
    return holds
