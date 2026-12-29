import re
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ok import Box
from ok.task.task import OCR
from ok.task.TaskExecutor import TaskExecutor

from src.core.ocr_match import fallback_ocr_boxes, match_label
from src.patches import ocr_text_fix_patch
from src.tasks.onetime.BatchAddFriendsProfile import BatchAddFriendsProfileMixin, SENT_TOAST_TEXTS
from src.tasks.onetime.VisitorExchangeRemarkTask import exchange_confirmed


class OcrMatchTests(unittest.TestCase):
    def test_actual_misread_and_cer(self):
        hit = match_label('已发送好发申请', SENT_TOAST_TEXTS)
        self.assertEqual(hit.target, '已发送好友申请')
        self.assertEqual(hit.distance, 1)
        self.assertAlmostEqual(hit.cer, 1 / 7)
        self.assertEqual(match_label('已傳送好友申請', SENT_TOAST_TEXTS).distance, 0)

    def test_only_bounded_edits_and_whole_labels(self):
        for text in ('已发送好申请', '已發送好反申請', '已傳送好好友申請', '好友申请已发迭'):
            with self.subTest(text=text):
                self.assertEqual(match_label(text, SENT_TOAST_TEXTS).distance, 1)
        for text in ('已发布好发申请', '申请好友', '已发送好友申请失败', '未发送好友申请',
                     '好友申请未发送', '已收到好友申请', '已发送好友申请已满', '已发送好友申请2',
                     '发送好友申请', '没有发送好友申请', '已取消好友申请', '好友申請已拒絕', '好友申请已发送中'):
            with self.subTest(text=text):
                self.assertIsNone(match_label(text, SENT_TOAST_TEXTS))
        self.assertEqual(match_label('在会客厅参与情报交留', ('在会客室参与情报交流',)).distance, 2)
        self.assertIsNone(match_label('在会客厅参与情报交留', ('在会客室参与情报交流',), max_edits=1))

    def test_no_fuzzy_identity_numbers_or_short_actions(self):
        for text, target in [('取消', '确认'), ('换二批', '换一批'), ('用户名#9001', '用户名#9002'),
                             ('1000000004', '1000000003'), ('权限等级58', '权限等级59'),
                             ('移除好友', '添加好友'), ('好友列表未满', '好友列表已满'),
                             ('积分已消耗', '积分未消耗')]:
            self.assertIsNone(match_label(text, (target,)))
        self.assertIsNone(match_label('请输入好友的备柱名', ('请输入好友的备注名',), max_edits=0))

    def test_three_character_label_needs_separate_visual_anchor(self):
        aliases = ('会客室', '會客室')
        self.assertIsNone(match_label('会客至', aliases))
        self.assertEqual(match_label('会客至', aliases, anchored=True).distance, 1)
        self.assertIsNone(match_label('会客', aliases, anchored=True))
        self.assertIsNone(match_label('换二批', ('换一批',)))
        self.assertIsNone(match_label('确人', ('确认',), anchored=True))

    def test_literal_patterns_and_ambiguity(self):
        box = Box(8, 2, 60, 18, .97, '查看个入名片')
        for match in ('查看个人名片', re.compile('查看个人名片|查看個人名片'),
                      [re.compile('^(?:查看个人名片|查看個人名片)$')]):
            self.assertIs(fallback_ocr_boxes([box], match)[0], box)
        self.assertEqual(fallback_ocr_boxes([box], ['查看个人名片', '查看个大名片']), [])
        self.assertEqual(fallback_ocr_boxes([box, Box(9, 50, 60, 18, .91, '查看个入名片')], '查看个人名片'), [])
        for match in (None, re.compile(r'查看个人名片\d+'), re.compile('查看[个個]人名片'),
                      re.compile('查看个人名片(?!中)'), re.compile('^查看个人名片.*')):
            self.assertEqual(fallback_ocr_boxes([box], match), [])
        box.confidence = .55
        self.assertEqual(fallback_ocr_boxes([box], '查看个人名片'), [])

    def test_real_framework_filter_prioritizes_exact_and_retains_boxes(self):
        with (patch.object(ocr_text_fix_patch, '_PATCH_INSTALLED', False),
              patch.object(TaskExecutor, '__init__', TaskExecutor.__init__),
              patch.object(OCR, 'fix_match_regex', OCR.fix_match_regex),
              patch.object(OCR, '_ocr_boxes', OCR._ocr_boxes)):
            ocr_text_fix_patch.install_ocr_text_fix_patch()
            ocr = object.__new__(OCR)
            ocr._executor = SimpleNamespace(config={}, ocr_po_translation=None, text_fix={})
            target = re.compile('已发送好友申请|已發送好友申請')
            wrong = (((104, 11), None, (206, 33)), '已发送好发申请', .97955)
            exact = (((1, 2), None, (80, 24)), '已发送好友申请', .88)
            roi = Box(481, 98, 304, 46)
            hits, all_boxes = ocr._ocr_boxes(iter([wrong]), roi, target, 1, .75)
            self.assertIs(hits[0], all_boxes[0])
            self.assertEqual((hits[0].x, hits[0].y, hits[0].name), (585, 109, '已发送好发申请'))
            hits, all_boxes = ocr._ocr_boxes(iter([wrong, exact]), roi, target, 1, .75)
            self.assertEqual([b.name for b in hits], ['已发送好友申请'])
            self.assertEqual(len(all_boxes), 2)
            self.assertEqual(ocr._ocr_boxes([wrong], roi, target, 1, .99), ([], []))
            hits, all_boxes = ocr._ocr_boxes([wrong], roi, None, 1, .75)
            self.assertIs(hits, all_boxes)

    def test_standalone_add_handles_split_ocr(self):
        t = SimpleNamespace(_roi=lambda r: r, ocr=Mock())
        t.ocr.return_value = [Box(70, 0, 50, 22, .96, '好发申请'), Box(2, 0, 60, 22, .97, '已发送')]
        self.assertTrue(BatchAddFriendsProfileMixin.friend_request_sent(t))
        t.ocr.return_value[1].name = '未发送'
        self.assertFalse(BatchAddFriendsProfileMixin.friend_request_sent(t))

    def test_visitor_evidence_still_requires_icon_and_alignment(self):
        event = dict(validity='valid', aligned_exchange_text=True, icon_score=.95, activity_text=['在会客室参与情报交留'])
        self.assertTrue(exchange_confirmed(event))
        self.assertFalse(exchange_confirmed(dict(event, aligned_exchange_text=False)))
        self.assertFalse(exchange_confirmed(dict(event, icon_score=.79)))
        self.assertFalse(exchange_confirmed(dict(event, activity_text=['在会客室未参与情报交流'])))
