import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock

from src.tasks.onetime.FriendExchangeRemarkTask import FriendExchangeRemarkTask, confirmed_visits, game_day
from src.tasks.onetime.VisitorExchangeRemarkTask import VisitorExchangeRemarkTask


class TestFriendExchangeRemark(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 26, 15)
        self.name = '好友#1234'
        self.uid = '1234567890'
        self.samples = [{'uid': self.uid, 'scale': s} for s in (2, 3)]
        self.owner = FriendExchangeRemarkTask._owner_fields('1000000123')
        self.event = dict(**self.owner, event='visitor_record', tab='today', time=self.now.isoformat(), keys=[self.name],
                          validity='valid', icon_score=.97, aligned_exchange_text=True,
                          activity_text=['在会客室参与情报交流'], profile=dict(identity=self.name, uid=self.uid,
                          identity_matches_list=True, uid_ocr_samples=self.samples))

    def visits(self, *events, tabs=('today',)):
        with TemporaryDirectory() as temp:
            folder = Path(temp) / 'visitor_exchange_audit' / self.owner['account_tail'] / self.owner['account_key']
            folder.mkdir(parents=True)
            (folder / 'run.jsonl').write_text('\n'.join(map(json.dumps, events)), encoding='utf8')
            return confirmed_visits(Path(temp), self.now, tabs, self.owner)

    def test_avatar_menu_crop_uses_panel_at_bottom_and_falls_back_on_other_rows(self):
        import numpy as np
        from src.tasks.onetime.FriendExchangeRemarkTask import avatar_menu_box
        frame = np.full((720, 1280, 3), 127, dtype=np.uint8)
        frame[441:651, 137:381] = 41
        frame[485:487, 137:381] = 55
        box = avatar_menu_box(frame, 556)
        self.assertEqual((box.x, box.y, box.width, box.height), (136, 440, 245, 212))
        self.assertEqual(avatar_menu_box(frame, 260).height, 584)

    def test_owner_isolation(self):
        other = FriendExchangeRemarkTask._owner_fields('2000000123')
        self.assertEqual(other['account_tail'], '0123')
        self.assertFalse(self.visits(dict(self.event, **other)))
        self.assertFalse(self.visits({k:v for k,v in self.event.items() if k not in self.owner}))

    def test_owner_change_and_path(self):
        t = object.__new__(FriendExchangeRemarkTask)
        t.log_info = MagicMock()
        t._owner_uid = MagicMock(side_effect=['1000000123', '2000000123'])
        with TemporaryDirectory() as temp:
            t._begin_account_log(Path(temp))
            t._audit('run_start')
            self.assertTrue(t._audit_path.name.startswith('0123_'))
            data = t._audit_path.read_text(encoding='utf8')
            self.assertTrue(data.startswith('{"account_tail":"0123"'))
            self.assertNotIn('1000000123', data)
            with self.assertRaises(RuntimeError):
                t._check_owner()

    def test_uid_notes_only_describe_existing_observations(self):
        task = object.__new__(FriendExchangeRemarkTask)
        task._owner = self.owner
        task.log_info = MagicMock()
        task.ocr = MagicMock(side_effect=AssertionError('logging must not request OCR'))
        profile = dict(identity=self.name, uid_ocr_hint=self.uid + '1', remark_status='already_target')
        with TemporaryDirectory() as folder:
            task._audit_path = Path(folder) / 'audit.jsonl'
            task._audit('visitor_record', profile=profile)
            task._audit('visitor_record', profile=dict(profile, uid_ocr_hint=None, remark_status='saved_verified'))
            task._audit('visitor_record', action='already_target')
            task._audit('visitor_record', profile=dict(self.event['profile'],
                        uid_ocr_samples=self.samples + [dict(scale=4, uid=self.uid + '1')]))
            lines = task._audit_path.read_text(encoding='utf8').splitlines()
        existing, saved, skipped, audit = map(json.loads, lines)
        self.assertIn('仅供排查', existing['uid_note'])
        self.assertNotIn('备注回读', existing['uid_note'])
        self.assertIn('没有可用', saved['uid_note'])
        self.assertIn('备注回读', saved['uid_note'])
        self.assertIn('不同读数', audit['uid_note'])
        self.assertNotIn('uid_note', skipped)
        self.assertNotIn('uid_note', profile)
        self.assertEqual(existing['profile'], profile)
        self.assertEqual([c.args[0] for c in task.log_info.call_args_list], ['交流驗證 ' + line for line in lines])

    def test_valid_and_date_scope(self):
        self.assertEqual(self.visits(self.event), {self.name})
        yesterday = dict(self.event, tab='yesterday')
        self.assertFalse(self.visits(yesterday))
        self.assertTrue(self.visits(yesterday, tabs=('today', 'yesterday')))
        self.assertFalse(self.visits(dict(self.event, time=(self.now - timedelta(days=1)).isoformat())))

    def test_reject_unverified(self):
        for fields in [dict(validity='unknown'), dict(icon_score=.79), dict(error='failed'),
                       dict(icon_score=.99, aligned_exchange_text=False), dict(activity_text=[]),
                       dict(activity_text=['助力制造舱']), dict(activity_text=['情报交流']),
                       dict(profile={}), dict(keys=['other']), dict(validity='invalid'),
                       dict(profile=dict(self.event['profile'], identity_matches_list=False))]:
            with self.subTest(fields=fields):
                self.assertFalse(self.visits(dict(self.event, **fields)))

    def test_activity_uses_name_and_tag_regardless_of_uid_samples(self):
        for extra in ({}, {'uid_ocr_hint': None}, {'uid_ocr_hint': '12345678901'},
                      {'uid': '9876543210', 'uid_ocr_samples': self.samples}):
            p = dict(identity=self.name, identity_matches_list=True, **extra)
            self.assertEqual(self.visits(dict(self.event, profile=p)), {self.name})
            self.assertEqual(self.visits(self.event, dict(self.event, profile=p)), {self.name})
        for key in ('好友', '好友#12345'):
            p = dict(identity=key, identity_matches_list=True)
            self.assertFalse(self.visits(dict(self.event, profile=p, keys=[key])))

    def test_shared_writer(self):
        for method in ('_load_remark_targets', '_remark_open_profile', '_selected_tabs'):
            self.assertIs(getattr(FriendExchangeRemarkTask, method), getattr(VisitorExchangeRemarkTask, method))

    def test_no_icon_shortcut(self):
        t = object.__new__(FriendExchangeRemarkTask)
        t._audit = MagicMock()
        t._open_card = MagicMock()
        t._handle_row(dict(key=self.name, has_remark=False), False, {}, set())
        t._open_card.assert_not_called()

    def test_undated_or_ambiguous_roster_does_not_open_editor(self):
        t = object.__new__(FriendExchangeRemarkTask)
        t._undated = set()
        t._open_card = MagicMock()
        t._audit = MagicMock()
        seen = set()
        t._handle_row(dict(key=self.name, has_remark=True), True, set(), seen)
        t._handle_row(dict(key='甲#1234', candidate_keys=['甲#1234', '乙#1234']), True, {'甲#1234'}, seen)
        self.assertEqual(t._undated, {self.name, '甲#1234'})
        self.assertEqual(seen, t._undated)
        t._open_card.assert_not_called()

    def test_real_writer_both_routes(self):
        for progress in (False, True):
            for old, new in [('', 'z19'), ('z20', 'y19'), ('y21', 'y19'), ('z19', None), ('y19', None)]:
                t = object.__new__(FriendExchangeRemarkTask)
                t._day = game_day(datetime.now())
                t._remark_targets = {'add':'z19', 'update':'y19'}
                t._profile_name = MagicMock(return_value=self.name)
                t._remark_uid_hint = MagicMock(return_value=None)
                for method in ('_check_owner','_open_card','_return_list','_audit','_open_remark_editor','_in_profile','_in_editor','next_frame',
                               '_wait_for','_confirm_button','click','send_key_down','send_key_up','send_key',
                               'input_text','sleep'):
                    setattr(t, method, MagicMock())
                t._read_editor = MagicMock(side_effect=[old, new, new])
                seen = set()
                for _ in range(2):
                    t._handle_row(dict(key=self.name, has_remark=bool(old)), progress, {self.name}, seen)
                t._open_card.assert_called_once()
                if new:
                    t.input_text.assert_called_once_with(new)
                    self.assertEqual(t._open_remark_editor.call_count, 2)
                    self.assertEqual(t._read_editor.call_count, 3)
                else:
                    t.input_text.assert_not_called()
