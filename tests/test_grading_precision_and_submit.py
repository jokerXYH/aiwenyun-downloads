import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
if str(REPO / 'grading') not in sys.path:
    sys.path.insert(0, str(REPO / 'grading'))

import ai_engine
import api_submit
import precision


class TestSameReading(unittest.TestCase):
    def test_parallel_and_punctuation_variants_match(self):
        a = '证明：∵EF∥DC(已知)，∴∠DCF+∠2=180°(两直线平行，同旁内角互补)，∵∠1+∠2=180°(同角的补角相等)，∴∠DCF=∠1，∴DH∥AC(内错角相等，两直线平行)'
        b = '证明：∵ EF//DC (已知) ∴ ∠DCF+∠2=180° (两直线平行，同旁内角互补) ∵ ∠1+∠2=180° (同角的补角相等) ∴ ∠DCF=∠1 ∴ DH//AC (内错角相等，两直线平行)'
        self.assertTrue(precision.same_reading(a, b, '证明'))
        self.assertTrue(precision.same_reading(a, b, ''))

    def test_long_proof_minor_ocr_char_diff_matches(self):
        a = '证明：∵C,P,D三点在同一直线上，∴∠APC+∠APD=180°，又∵∠BAP+∠APD=180°(已知)，∴∠BAP=∠APC'
        b = '证明：∵ C,P,D三点在同条线，∴ ∠APC+∠APD=180° 又∵ ∠BAP+∠APD=180° (已知) ∴ ∠BAP=∠APC'
        self.assertTrue(precision.same_reading(a, b, '证明'))
        self.assertTrue(precision.same_reading(a, b, ''))

    def test_choice_and_numeric_stay_strict(self):
        self.assertTrue(precision.same_reading('b', 'B', '选择'))
        self.assertFalse(precision.same_reading('B', 'D', '选择'))
        self.assertFalse(precision.same_reading('147°', '137°', '数值'))
        self.assertFalse(precision.same_reading('∠1=∠2', '∠1=∠3', ''))

    def test_multi_blank_empty_placeholders_match(self):
        a = 'EF, 同旁内角互补, 未作答, 未作答, 两直线平行内错角相等, 等量代换'
        b = 'EF, 同旁内角互补, , , 两直线平行，内错角相等, 等量代换'
        self.assertTrue(precision.same_reading(a, b, '多空'))
        c = 'EF, 同位角相等, , , 两直线平行，内错角相等, 等量代换'
        self.assertFalse(precision.same_reading(a, c, '多空'))


class TestReviewGatingAndParallel(unittest.TestCase):
    def test_clean_homework_skips_redundant_review(self):
        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / 'p1.jpg'
            from PIL import Image
            Image.new('RGB', (600, 800), (255, 255, 255)).save(img)

            manifest = {'title': '测试', 'assignment_notes': [], 'median_photo_count': 1}
            m_stu = {
                'studentId': 1, 'studentName': '测试生', 'flags': [],
                'stitched_paths': [str(img)],
                'pages': [{'page': 1, 'raw_path': str(img), 'prepped_path': str(img)}],
            }
            ans_key = {'answer_text': '1|选择|B\n2|证明|证略', 'answer_images': []}
            stages = []

            def fake_call(cfg, system, prompt, images, timeout):
                if 'readings' in prompt:
                    return {
                        'readings': [
                            {'qid': '1', 'answer': 'B', 'state': 'clear'},
                            {'qid': '2', 'answer': '∵ EF//DC (已知) ∴ DH//AC', 'state': 'clear'},
                        ]
                    }
                return {
                    'traffic_light': 'green', 'confidence': 'high', 'skip': False, 'hold_reason': '',
                    'grade': '-', 'needs_revision': False, 'comment': '',
                    'questions': [
                        {'qid': '1', 'verdict': 'correct', 'student_answer': 'B', 'note': 'ok'},
                        {'qid': '2', 'verdict': 'correct', 'student_answer': '证明：∵EF∥DC(已知)，∴DH∥AC', 'note': 'ok'},
                    ],
                    'stamps': [
                        {'qid': '1', 'page': 1, 'x_pct': 30, 'y_pct': 20, 'mark': 'correct'},
                        {'qid': '2', 'page': 1, 'x_pct': 60, 'y_pct': 60, 'mark': 'correct'},
                    ],
                    'page_transforms': [],
                }

            settings = {
                'provider': 'agy_cli', 'timeout_sec': 60, 'blind_read': True, 'accelerate': True,
                'agy_cli': {'model': 'gemini-4-neon-high'},
                'model_presets': {'agy_cli': [{'value': 'gemini-4-neon-high'}, {'value': 'gemini-4-neon-low'}]},
            }
            with mock.patch.object(ai_engine, '_call_agy_cli', side_effect=fake_call):
                plan = ai_engine.grade_one_student(
                    manifest, m_stu, ans_key, settings=settings,
                    report=lambda st, state, *a: stages.append((st, state)),
                )
            self.assertFalse(plan['skip'])
            self.assertEqual(plan['traffic_light'], 'green')
            self.assertEqual(plan['usage']['calls'], 2)
            self.assertIn(('review', 'skipped'), stages)


class TestApiSubmitUnlockFallback(unittest.TestCase):
    def _make_draft(self, root: Path):
        (root / 'answer_key.json').write_text(json.dumps({'answer_text': '1|选择|B', 'answer_images': []}), encoding='utf-8')
        manifest = {'students': [{'studentId': 1, 'zuoyesId': 'z1', 'submission_file_id': 'f1', 'tijiaoTime': 100}]}
        (root / 'manifest.json').write_text(json.dumps(manifest), encoding='utf-8')
        plan_stu = {'studentId': 1, 'studentName': '张三'}
        (root / 'grading_plan.json').write_text(json.dumps({'students': [plan_stu]}), encoding='utf-8')
        plist = root / 'info.plist'
        gz = root / 'info.plist.gz'
        raw = json.dumps({'cmds': [], 'rcmds': []}).encode('utf-8')
        plist.write_bytes(raw)
        gz.write_bytes(gzip.compress(raw))
        draft = {
            'studentId': 1, 'studentName': '张三', 'zuoyesId': 'z1', 'fileId': 'f1',
            'submission_time': 100, 'status': 11,
            'answer_version': precision.answer_version(root),
            'plan_hash': precision.digest(plan_stu),
            'skip': False, 'errors': [],
            'info_plist_path': str(plist), 'info_plist_gz_path': str(gz), 'rcmds_files': [],
            'pigai_payload_template': {'zuoyesId': 'z1', 'score': 100, 'comment': '本次作业的错题题号为：无', 'revise': True},
        }
        draft['revision'] = precision.seal(draft)
        return draft

    def test_stop_code7_confirmed_unlocked_by_lockinfo(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            draft = self._make_draft(root)
            calls = []

            class FakeSession:
                def post(self, ep, payload):
                    calls.append(ep)
                    if ep == api_submit.ZUOYES_DETAIL_EP:
                        after = api_submit.PIGAI_EP in calls
                        return {'code': 0, 'obj': {
                            'zuoyes': {'_id': 'z1', 'studentId': 1, 'tijiaoTime': 100,
                                       'status': 99 if after else 11, 'score': 100,
                                       'comment': '本次作业的错题题号为：无'},
                            'files': [{'_id': 'f1', 'genFrom': 110}],
                        }}
                    if ep == api_submit.LOCK_INFO_EP:
                        return {'code': 0, 'obj': {}}
                    if ep == api_submit.START_PIGAI_EP:
                        return {'code': 0, 'obj': {}}
                    if ep == api_submit.PIGAI_EP:
                        return {'code': 0, 'reqId': 'r1'}
                    if ep == api_submit.STOP_PIGAI_EP:
                        raise RuntimeError('接口返回 code=7：')
                    raise AssertionError(ep)

            with mock.patch.object(api_submit, 'upload_draft_to_temp_oss',
                                   return_value={'location': 'temp/x', 'uploadToken': 'tok', 'uploaded': [{}]}):
                res = api_submit.process_one(
                    FakeSession(), draft, mode='commit', allow_regrade=False,
                    ignore_lock=False, audit_path=root / 'submit_audit.jsonl',
                )
            self.assertTrue(res['verified'])
            self.assertFalse(res['release_failed'])
            self.assertEqual(calls.count(api_submit.LOCK_INFO_EP), 2)

    def test_stop_failed_and_still_locked_raises(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            draft = self._make_draft(root)
            lock_calls = {'n': 0}

            class FakeSession:
                def post(self, ep, payload):
                    if ep == api_submit.ZUOYES_DETAIL_EP:
                        return {'code': 0, 'obj': {
                            'zuoyes': {'_id': 'z1', 'studentId': 1, 'tijiaoTime': 100,
                                       'status': 99, 'score': 100,
                                       'comment': '本次作业的错题题号为：无'},
                            'files': [{'_id': 'f1', 'genFrom': 110}],
                        }}
                    if ep == api_submit.LOCK_INFO_EP:
                        lock_calls['n'] += 1
                        if lock_calls['n'] == 1:
                            return {'code': 0, 'obj': {}}
                        return {'code': 0, 'obj': {'pigaiUserId': 999}}
                    if ep in (api_submit.START_PIGAI_EP, api_submit.PIGAI_EP):
                        return {'code': 0, 'reqId': 'r1'}
                    if ep == api_submit.STOP_PIGAI_EP:
                        raise RuntimeError('timeout')
                    raise AssertionError(ep)

            with mock.patch.object(api_submit, 'upload_draft_to_temp_oss',
                                   return_value={'location': 'temp/x', 'uploadToken': 'tok', 'uploaded': [{}]}):
                with self.assertRaises(RuntimeError):
                    api_submit.process_one(
                        FakeSession(), draft, mode='commit', allow_regrade=True,
                        ignore_lock=False, audit_path=root / 'submit_audit.jsonl',
                    )


if __name__ == '__main__':
    unittest.main()
