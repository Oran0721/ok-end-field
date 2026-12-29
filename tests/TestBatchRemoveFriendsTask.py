import unittest
import json
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ok.util.config import Config
from src.tasks.onetime.FriendExchangeRemarkTask import FriendExchangeRemarkTask, game_day
from src.tasks.onetime.BatchRemoveFriendsTask import (
    BatchRemoveFriendsTask, editor_matches, joined_neighbours, offline_day, recorded_anchor, removal_limit,
)
from src.tasks.onetime import numbered_remarks as numbered


class BatchRemoveTests(unittest.TestCase):
    def fake(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = Mock(spec=BatchRemoveFriendsTask)
        t._guard_removal = BatchRemoveFriendsTask._guard_removal.__get__(t)
        t.screen_width, t.screen_height = 1280, 720
        t.LIMIT, t.PREVIEW = 'limit', 'preview'
        t.config = {'limit': 15, 'preview': True}
        t._owner = {'account_key':'account-A','account_tail':'0001'}
        t._audit_path = Path(self.tmp.name)/'friend_remove'/'0001'/'account-A'/'run.jsonl'
        t._audit_path.parent.mkdir(parents=True)
        t._count_friends.return_value = 87
        t._stable_list_count.return_value = 87
        t._remove_one.side_effect = lambda row, count: count - 1
        t._scan.return_value = ('anchor',[dict(key='甲#1000',uid='1000000001'),dict(key='乙#2000',uid='1000000002')])
        return t

    def test_single_setting_and_legacy_config_loading(self):
        for locale in ('zh_CN', 'zh_TW'):
            t = object.__new__(BatchRemoveFriendsTask)
            t._app = SimpleNamespace(locale=SimpleNamespace(name=lambda: locale))
            with patch.object(FriendExchangeRemarkTask, '__init__', return_value=None):
                t.__init__()
            self.assertEqual(t.default_config[t.LIMIT], 15)
            self.assertEqual(t.config_type[t.LIMIT], {'min': 0, 'max': 100})
            self.assertNotIn('保留好友数', t.config_type)
            self.assertIn('空位', t.config_description[t.LIMIT])
            # Invoke the framework's config hydration on an in-memory copy only.
            legacy = {'保留好友数': 99, '单次最多删除': 10, '仅预览': False}
            config = Config.__new__(Config)
            config.validator = None
            self.assertTrue(config.verify_config(legacy, t.default_config))
            self.assertNotIn('保留好友数', config)
            self.assertEqual(config[t.LIMIT], 10)
            self.assertIs(config[t.PREVIEW], False)
            self.assertIs(config[numbered.ENABLED], False)

    def test_legacy_keep_field_never_overrides_the_chosen_limit(self):
        t = self.fake()
        t.config.update({'保留好友数': 99, 'limit': 10})
        t._count_friends.return_value = 92
        plan = BatchRemoveFriendsTask._run_batch(t)
        self.assertEqual((plan['keep'], plan['limit']), (90, 2))
        t.config['limit'] = 8
        t.config['preview'] = False
        BatchRemoveFriendsTask._run_batch(t)
        t._remove_one.assert_not_called()

    def test_preview_and_execution(self):
        t = self.fake()
        plan = BatchRemoveFriendsTask._run_batch(t)
        t._remove_one.assert_not_called()
        self.assertEqual(plan['limit'],2)
        t.config['preview'] = False
        t._scan.side_effect = [('anchor',[dict(key=k, blank=True)]) for k in plan['keys']]
        t._stable_list_count.side_effect = [87,86,85]
        BatchRemoveFriendsTask._run_batch(t)
        self.assertEqual([x.args for x in t._remove_one.call_args_list],[(dict(key=k,blank=True,uid=plan['uids'][k]),87-i) for i,k in enumerate(plan['keys'])])

    def test_prior_exchange_protection(self):
        t = self.fake()
        plan = BatchRemoveFriendsTask._run_batch(t)
        t.config['preview'] = False
        path = Path(self.tmp.name)/'visitor_exchange_remark'/'0001'/'account-A'/'history.jsonl'
        path.parent.mkdir(parents=True)
        path.write_text('\n'.join(json.dumps(dict(account_key='account-A',event='visitor_record',validity='valid',
                         profile=dict(identity_matches_list=True,uid=uid))) for uid in plan['uids'].values()), encoding='utf8')
        BatchRemoveFriendsTask._run_batch(t)
        t._remove_one.assert_not_called()

    def test_remark_history_protects_the_name_even_if_hint_matches_another_candidate(self):
        t = self.fake()
        plan = BatchRemoveFriendsTask._run_batch(t)
        first, second = plan['keys']
        path = Path(self.tmp.name)/'visitor_exchange_remark'/'0001'/'account-A'/'history.jsonl'
        path.parent.mkdir(parents=True)
        profile = dict(identity=first, identity_matches_list=True, uid_ocr_hint=plan['uids'][second])
        path.write_text(json.dumps(dict(**t._owner, event='visitor_record', validity='valid', profile=profile)),
                        encoding='utf8')
        t.config['preview'] = False
        t._scan.return_value = ('anchor', [dict(key=second, blank=True)])
        t._stable_list_count.side_effect = [87, 86]
        BatchRemoveFriendsTask._run_batch(t)
        self.assertEqual(t._protect_keys, {first})
        self.assertNotIn(plan['uids'][second], t._protected)
        t._remove_one.assert_called_once_with(dict(key=second, blank=True, uid=plan['uids'][second]), 87)

    def test_wrong_account_missing_fresh_blank_evidence_or_legacy_plan(self):
        t = self.fake()
        plan = BatchRemoveFriendsTask._run_batch(t)
        t.config['preview'] = False
        for change in [dict(account_key='account-B'),dict(count=90),dict(uids={}),dict(anchor=plan['keys'][0])]:
            (t._audit_path.parent/'preview.json').write_text(json.dumps({**plan,**change}),encoding='utf8')
            with self.assertRaises(RuntimeError):
                BatchRemoveFriendsTask._run_batch(t)
        t._remove_one.assert_not_called()

    def test_count_change_rechecks_only_previous_uids_under_current_limit(self):
        t = self.fake()
        t._count_friends.return_value = 100
        plan = BatchRemoveFriendsTask._run_batch(t)
        t.config['preview'] = False
        t._count_friends.return_value = 97
        t._stable_list_count.side_effect = [98, 97]
        first = plan['keys'][0]
        t._scan.reset_mock()
        fresh = dict(key=first, uid=plan['uids'][first], blank=True)
        t._scan.side_effect = [('anchor', [fresh]), ('anchor', [])]
        BatchRemoveFriendsTask._run_batch(t)
        self.assertEqual(t._scan.call_args_list[0].args, (1, 'anchor', set(plan['keys'])))
        t._remove_one.assert_called_once_with(fresh, 98)
        t._audit.assert_any_call('count_rebased', previous=97, current=98, removed=0, limit=13)
        self.assertEqual(json.loads((t._audit_path.parent/'preview.json').read_text(encoding='utf8')), plan)

    def test_recheck_rejects_unseen_person_changed_uid_or_different_anchor(self):
        for key, uid, anchor in [('新#1111','1000000001','anchor'), ('甲#1000','1000000099','anchor'),
                                 ('甲#1000','1000000001','another')]:
            t = self.fake()
            BatchRemoveFriendsTask._run_batch(t)
            t.config['preview'] = False
            t._scan.return_value = (anchor, [dict(key=key, uid=uid, blank=True)])
            with self.assertRaises(RuntimeError):
                BatchRemoveFriendsTask._run_batch(t)
            t._remove_one.assert_not_called()

    def test_live_arrival_refreshes_only_after_fully_verified_plan_and_excludes_previous_uid(self):
        t = self.fake()
        t.config['limit'] = 25
        t._run_batch = BatchRemoveFriendsTask._run_batch.__get__(t)
        t._count_friends.return_value = 76
        t._stable_list_count.side_effect = [76, 76, 76, 75]
        logs = []
        candidates = [dict(key=f'好友#{i:04d}', uid=str(1000000000+i), blank=True) for i in (1, 2)]

        def begin(directory):
            t._audit_path = t._audit_path.with_name(f'0001_20261227_160000_{len(logs):08x}.jsonl')
            logs.append(t._audit_path)

        def record(event, **fields):
            with t._audit_path.open('a', encoding='utf8') as stream:
                print(json.dumps(dict(**t._owner, event=event, time=datetime.now().isoformat(), **fields)), file=stream)

        def scan(limit, *args, **kwargs):
            self.assertEqual(limit, 1)
            i = t._remove_one.call_count
            if i:
                self.assertIn(candidates[0]['uid'], t._protected)
                self.assertIn(candidates[0]['key'], t._protect_keys)
            row = candidates[i]
            if kwargs.get('verify'):
                record('anchor', row=dict(key='anchor', status='1天前在线'))
                record('candidate_checked', key=row['key'], uid=row['uid'], verified=True)
            else:
                self.assertTrue(kwargs['pinned'])
                self.assertEqual(args[1], {row['key']})
            return 'anchor', [row]

        t._begin_account_log.side_effect = begin
        t._audit.side_effect = record
        t._scan.side_effect = scan
        # Exercise the real batch loop without the desktop topmost monitor.
        from inspect import unwrap
        run = unwrap(BatchRemoveFriendsTask.run)
        run(t)
        t.config['preview'] = False
        run(t)
        self.assertEqual([c.args[0] for c in t._remove_one.call_args_list], candidates)
        self.assertEqual(len(logs), 4)
        self.assertFalse(t.config['preview'])
        self.assertEqual(t._audit.call_args.kwargs['remaining'], 75)

    def test_numbered_candidates_do_not_bypass_a_missing_blank(self):
        t = self.fake()
        t.config.update({numbered.ENABLED: True, numbered.TODAY: 19})
        t._scan.return_value = ('anchor', [dict(key='甲#0001', uid='1000000001', blank=True),
                                          dict(key='乙#0002', uid='1000000002', expected_mark='X24', blank=False)])
        BatchRemoveFriendsTask._run_batch(t)
        t.config['preview'] = False
        t._scan.reset_mock()
        t._scan.return_value = ('anchor', [])
        with patch('src.tasks.onetime.BatchRemoveFriendsTask.recorded_anchor', return_value=True):
            BatchRemoveFriendsTask._run_batch(t)
        t._scan.assert_called_once_with(1, 'anchor', {'甲#0001'}, pinned=True)
        t._guard_supplement.assert_not_called()
        t._remove_one.assert_not_called()

    def test_unverified_blank_blocks_numbered_fallback_even_with_full_coverage(self):
        t = self.fake()
        t.config.update({numbered.ENABLED: True, numbered.TODAY: 19, 'limit': 99})
        t._count_friends.return_value = 3
        t._scan = BatchRemoveFriendsTask._scan.__get__(t)
        t._sort_label.return_value = '添加好友时间升序'
        t._page.return_value = [dict(key='界#0000', status='1天前在线', blank=True),
                                dict(key='乙#0002', status='在线', blank=False, yellow=True, label='X24(乙#0002)'),
                                dict(key='甲#0001', status='在线', blank=True)]
        t._verified_removal_uid.return_value = None
        plan = BatchRemoveFriendsTask._run_batch(t)
        self.assertEqual(t._preview_coverage, 3)
        self.assertFalse(plan['keys'])
        t._supplement_candidates.assert_not_called()

    def test_live_count_changes_and_preview_scope(self):
        for readings, n in [([99, *range(98, 85, -1), 85, 85], 14), ([100]*16, 15), ([85, 85], 0)]:
            t = self.fake()
            t._count_friends.return_value = 100
            rows = [dict(key=f'人#{i:04}', uid=str(1000000000+i), blank=True) for i in range(15)]
            t._scan.return_value = ('anchor', rows)
            BatchRemoveFriendsTask._run_batch(t)
            t.config['preview'] = False
            t._count_friends.return_value = 98
            t._stable_list_count.side_effect = readings
            t._scan.side_effect = [('anchor', [r]) for r in rows]
            BatchRemoveFriendsTask._run_batch(t)
            self.assertEqual(t._remove_one.call_count, n)
            self.assertEqual([c.args[1] for c in t._remove_one.call_args_list], readings[:n])

    def test_pin_requires_same_day_original_preview_evidence(self):
        t = self.fake()
        now = datetime(2026, 12, 26, 23, 45)
        plan = BatchRemoveFriendsTask._run_batch(t)
        plan['source'] = '0001_20261226_120000_00000001.jsonl'
        events = [dict(event='start', preview=True, count=87, time=now.isoformat()),
                  dict(event='anchor', row=dict(key='anchor', status='1天3小时前在线')),
                  *(dict(event='candidate_checked', key=k, uid=u, verified=True) for k,u in plan['uids'].items()),
                  dict(event='preview', anchor='anchor', keys=plan['keys'])]
        path = t._audit_path.parent / plan['source']
        path.write_text('\n'.join(json.dumps(dict(**e, **t._owner)) for e in events), encoding='utf8')
        self.assertTrue(recorded_anchor(plan, path.parent, now))
        self.assertFalse(recorded_anchor(plan, path.parent, now+timedelta(days=1)))
        self.assertFalse(recorded_anchor(dict(plan, account_key='other'), path.parent, now))
        self.assertFalse(recorded_anchor(dict(plan, anchor='other'), path.parent, now))
        plan['uids'][plan['keys'][0]] = '1000000009'
        self.assertFalse(recorded_anchor(plan, path.parent, now))

    def test_preview_expires_at_four_even_for_unmarked_friends(self):
        t = self.fake()
        with patch('src.tasks.onetime.BatchRemoveFriendsTask.datetime', wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 12, 27, 3, 59, 59)
            plan = BatchRemoveFriendsTask._run_batch(t)
            t.config['preview'] = False
            t._scan.reset_mock()
            clock.now.return_value = datetime(2026, 12, 27, 4)
            for old in (plan, {k: v for k, v in plan.items() if k != 'game_day'}):
                (t._audit_path.parent / 'preview.json').write_text(json.dumps(old), encoding='utf8')
                with self.assertRaisesRegex(RuntimeError, '重新預覽'):
                    BatchRemoveFriendsTask._run_batch(t)
            t._scan.assert_not_called()
            t._remove_one.assert_not_called()

    def test_before_four_uses_the_game_day_before_midnight(self):
        t = self.fake()
        with patch('src.tasks.onetime.BatchRemoveFriendsTask.datetime', wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 12, 26, 23, 59)
            plan = BatchRemoveFriendsTask._run_batch(t)
            self.assertEqual(plan['game_day'], '2026-12-26')
            clock.now.return_value = datetime(2026, 12, 27, 3, 59)
            t.config['preview'] = False
            t._scan.side_effect = [('anchor', [dict(key=k, blank=True)]) for k in plan['keys']]
            t._stable_list_count.side_effect = [87, 86, 85]
            BatchRemoveFriendsTask._run_batch(t)
            self.assertEqual(t._remove_one.call_count, 2)

    def test_day_change_at_removal_dialog_does_not_click_confirm(self):
        t, row = self.dialog()
        t._day = game_day(datetime(2026, 12, 27, 3, 59))
        with patch('src.tasks.onetime.BatchRemoveFriendsTask.datetime', wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 12, 27, 4)
            with self.assertRaisesRegex(RuntimeError, '重新預覽'):
                BatchRemoveFriendsTask._remove_one(t, row, 87)
        self.assertFalse(any(c.args == ('confirm',) for c in t.click.call_args_list))

    def test_missing_profile_identity_sample_is_not_an_identity_or_an_error(self):
        t = object.__new__(BatchRemoveFriendsTask)
        t._last_identity_samples = [{'identity': None}, {}]
        t.ocr = Mock(return_value=[])
        with patch.object(FriendExchangeRemarkTask, '_profile_name', return_value=None):
            self.assertIsNone(t._profile_name(['甲#1234']))
        t.ocr.assert_called_once()

    def test_profile_tag_digit_needs_two_exact_crops_without_conflicting_identity(self):
        expected = '好友甲乙丙#1234'
        short = '好友甲乙丙#124'
        for original, wide, narrow, confidence, accepted in [
                (short, expected + '徽章', expected, .96, True),
                (short, expected, expected.replace('#', '＃'), .96, True),
                (short, expected + '5', expected, .96, False),
                (short, expected, short, .96, False),
                (short, expected, expected, .89, False),
                ('好友甲乙丙#1294', expected, expected, .96, False)]:
            with self.subTest(original=original, wide=wide, narrow=narrow, confidence=confidence):
                t = object.__new__(BatchRemoveFriendsTask)
                t._last_identity_samples = [dict(identity=original)]
                t.ocr = Mock(side_effect=[[SimpleNamespace(name=wide, confidence=.89)],
                                          [SimpleNamespace(name=narrow, confidence=confidence)]])
                with patch.object(FriendExchangeRemarkTask, '_profile_name', return_value=original):
                    name = t._profile_name([expected])
                self.assertEqual(name, expected if accepted else original)
                if len(original) == len(expected):
                    t.ocr.assert_not_called()

    def test_profile_requires_two_consecutive_matching_frames(self):
        key = '甲#1000'
        good, transient = '1000000001', '1000000091'
        for values, expected in [([transient, good, good], (key, good)),
                                 ([good, None, good, transient], (None, None)),
                                 (['100000001'] * 4, (None, None))]:
            t = self.fake()
            readings = iter(values)
            def identify(keys):
                uid = next(readings)
                t._last_uid_samples = [dict(uid=uid, scale=n) for n in (2, 3, 4)]
                return key, uid
            t._profile_identity.side_effect = identify
            self.assertEqual(BatchRemoveFriendsTask._wait_profile_identity(t, [key]), expected)
            self.assertEqual(t.next_frame.call_count, len(values))

    def test_menu_open_retry_only_when_profile_stats_are_visible(self):
        for profile, label, calls in [(True, '权限等阶', 2), (True, '探索等級', 2),
                                      (True, '修改备注', 1), (False, '权限等阶', 1)]:
            t = object.__new__(BatchRemoveFriendsTask)
            t._in_profile = Mock(return_value=profile)
            t._words = Mock(return_value=label)
            t.sleep = Mock()
            t.next_frame = Mock()
            t._audit = Mock()
            t._check_owner = Mock()
            t.click = Mock()
            with patch.object(FriendExchangeRemarkTask, '_remark_menu_item', return_value=False) as opener:
                self.assertFalse(t._remark_menu_item())
                self.assertEqual(opener.call_count, calls)
            t.click.assert_not_called()

    def test_unconfirmed_remark_uid_skips_only_when_menu_is_known(self):
        for known in (True, False):
            t, row = self.dialog()
            t._in_profile.return_value = True
            t._open_editor.return_value = False
            if known:
                self.assertIsNone(BatchRemoveFriendsTask._verified_removal_uid(t, row))
                t._audit.assert_called_with('candidate_checked', key=row['key'], uid=row['uid'],
                                            verified=False, expected_mark=None)
                t.send_key.assert_called_once_with('esc')
                t.click.assert_called_once_with(1232, 26, down_time=.1, after_sleep=.9)
            else:
                t.ocr.return_value = []
                with self.assertRaisesRegex(RuntimeError, '唯讀'):
                    BatchRemoveFriendsTask._verified_removal_uid(t, row)
                t.click.assert_not_called()
                t.send_key.assert_not_called()
            t._remove_one.assert_not_called()

    def test_two_fresh_counts_must_agree(self):
        t = self.fake()
        t._on_friend_page.return_value = True
        t._count_friends.side_effect = [98, RuntimeError(), 99, 99]
        self.assertEqual(BatchRemoveFriendsTask._stable_list_count(t), 99)
        self.assertEqual(t.next_frame.call_count, 4)

    def test_standalone_preview_then_execution_uses_exact_numbered_plan_and_original_order(self):
        original = ['甲#0001', '丙#0003', '戊#0005', '乙#0002']
        for change, expected in [({}, original), ({numbered.ENABLED: False}, original[:1]),
                                 ({numbered.TODAY: 18}, original[:1]), ('prefix', original[:1] + original[2:])]:
            t = self.fake()
            t.config.update({numbered.ENABLED: True, numbered.TODAY: 19, numbered.GAP: 3, 'limit': 96})
            t._count_friends.return_value = 8
            t._stable_list_count.return_value = 8
            t._audit_path = t._audit_path.with_name('0001_20261226_120000_00000001.jsonl')
            def log(event, **fields):
                entry = dict(**t._owner, event=event, time=datetime.now().isoformat(), **fields)
                with t._audit_path.open('a', encoding='utf8') as f:
                    f.write(json.dumps(entry)+'\n')
            t._audit.side_effect = log
            t._sort_label.return_value = '添加好友时间升序'
            t._by_added.return_value = True
            t._scan = BatchRemoveFriendsTask._scan.__get__(t)
            t._supplement_candidates = BatchRemoveFriendsTask._supplement_candidates.__get__(t)
            t._guard_supplement = BatchRemoveFriendsTask._guard_supplement.__get__(t)
            def row(k, mark=None, status='在线'):
                return dict(key=k,status=status,blank=not mark,yellow=bool(mark),label=f'{mark}（{k}）' if mark else k)
            roster = [row('新#9999','Y33'), row('界#0000',status='1天前在线'), row('乙#0002','z22'),
                      row('甲#0001'), row('丙#0003','x28'), row('丁#0004','y21'), row('戊#0005','Y27'),
                      row('其他#0006','W38')]
            t._page.return_value = roster
            def check(r):
                uid = '100000'+r['key'][-4:]
                log('candidate_checked', key=r['key'], uid=uid, verified=True, expected_mark=r.get('expected_mark'))
                return uid
            t._verified_removal_uid.side_effect = check
            plan = BatchRemoveFriendsTask._run_batch(t)
            self.assertEqual(plan['keys'], original)
            self.assertEqual(plan['numbered_marks'], {'丙#0003': 'X28', '戊#0005': 'Y27', '乙#0002': 'Z22'})
            t._remove_one.assert_not_called()
            self.assertTrue(recorded_anchor(plan, t._audit_path.parent, datetime.now()))
            # Changing only the prefix must invalidate the approval, even at equal age.
            if change == 'prefix':
                roster[4] = row('丙#0003', 'Y28')
            else:
                t.config.update(change)
            roster[1]['status'] = '在线'
            roster.insert(0, row('头#9998', 'X40'))
            t._audit_path = t._audit_path.with_name('execute.jsonl')
            t.config['preview'] = False
            t._stable_list_count.side_effect = lambda: len(roster) - t._remove_one.call_count
            BatchRemoveFriendsTask._run_batch(t)
            self.assertEqual([c.args[0]['key'] for c in t._remove_one.call_args_list], expected)
            self.assertEqual(t._audit.call_args.kwargs['remaining'], len(roster) - len(expected))

    def test_preview_expands_for_head_insert_and_keeps_blank_priority(self):
        t = self.fake()
        t.config.update({numbered.ENABLED: True, numbered.TODAY: 19, 'limit': 96})
        t._count_friends.side_effect = [5, 7]
        t._stable_list_count.return_value = 7
        t._scan = BatchRemoveFriendsTask._scan.__get__(t)
        t._sort_label.return_value = '添加好友时间升序'
        t._by_added.return_value = True
        rows = [dict(key=f'人#{i:04}', status='1天前在线' if i == 0 else '在线', blank=i > 1)
                for i in range(5)]
        rows[1].update(yellow=True, label='Y29（人#0001）')
        t._page.return_value = rows
        t._verified_removal_uid.side_effect = lambda r: '100000' + r['key'][-4:]
        plan = BatchRemoveFriendsTask._run_batch(t)
        self.assertEqual(plan['keys'], ['人#0002', '人#0003', '人#0004'])
        self.assertEqual((plan['count'], plan['limit'], plan['numbered_marks']), (7, 3, {}))
        t._supplement_candidates.assert_not_called()
        t._remove_one.assert_not_called()

    def test_stalled_partial_scan_does_not_select_a_local_maximum(self):
        t = self.fake()
        t.config.update({numbered.ENABLED: True, numbered.TODAY: 19})
        t._scan = BatchRemoveFriendsTask._scan.__get__(t)
        t._sort_label.return_value = '添加好友时间升序'
        t._by_added.return_value = True
        t._page.return_value = [dict(key='界#0001', status='1天前在线', blank=True),
                                dict(key='甲#0002', status='在线', label='Y24(甲#0002)', blank=False, yellow=True)]
        plan = BatchRemoveFriendsTask._run_batch(t)
        self.assertEqual(t._numbered_pool, {'甲#0002': 'Y24'})
        self.assertEqual(plan['keys'], [])
        t._supplement_candidates.assert_not_called()
        t._remove_one.assert_not_called()

    def test_disabled_or_full_target_skips_unused_supplement_and_history(self):
        for maximum, count, preview in [(0, 100, False), (0, 100, True), (15, 85, False), (15, 84, True)]:
            with self.subTest(maximum=maximum, count=count, preview=preview):
                t = self.fake()
                t.config.update({'limit': maximum, 'preview': preview, numbered.ENABLED: True, numbered.TODAY: -1})
                t._count_friends.return_value = count
                with patch('src.tasks.onetime.BatchRemoveFriendsTask.supplement_rule') as supplement, \
                     patch('src.tasks.onetime.BatchRemoveFriendsTask.known_participants') as history:
                    plan = BatchRemoveFriendsTask._run_batch(t)
                supplement.assert_not_called()
                history.assert_not_called()
                t._sort_newest.assert_not_called()
                t._scan.assert_not_called()
                t._remove_one.assert_not_called()
                if preview:
                    self.assertEqual((plan['keys'], plan['limit']), ([], 0))
                elif maximum == 0:
                    t.enter_friend_page.assert_not_called()

    def test_initial_arrival_reopens_one_slot_and_only_uses_an_approved_identity(self):
        t = self.fake()
        t._count_friends.side_effect = [85, 86, 86]
        t._stable_list_count.return_value = 86
        plan = BatchRemoveFriendsTask._run_batch(t)
        self.assertEqual((plan['count'], plan['limit'], plan['keys']), (86, 1, ['甲#1000']))
        t._remove_one.assert_not_called()
        t.config['preview'] = False
        t._count_friends.side_effect = [85, 86]
        t._stable_list_count.side_effect = [86, 86, 85]
        t._scan.return_value = ('anchor', [dict(key='甲#1000', blank=True)])
        BatchRemoveFriendsTask._run_batch(t)
        t._remove_one.assert_called_once_with(dict(key='甲#1000', blank=True, uid=plan['uids']['甲#1000']), 86)

    def test_no_deletions_needed_skips_missing_preview(self):
        t = self.fake()
        t.config['preview'] = False
        t._count_friends.return_value = 85
        BatchRemoveFriendsTask._run_batch(t)
        t._scan.assert_not_called()
        t._remove_one.assert_not_called()

    def dialog(self):
        t = self.fake()
        t._day = game_day(datetime.now())
        t.config['preview'] = False
        row = dict(key='甲#1000',blank=True,uid='1000000001')
        t._page.return_value = [row]
        t._wait_profile_identity.return_value = (row['key'],row['uid'])
        t._last_uid_samples = [dict(scale=n,uid=row['uid']) for n in (2,3,4)]
        t._read_editor.return_value = ''
        t._count_friends.side_effect = [87,86]
        t._in_profile.return_value = False
        t.ocr.return_value = [SimpleNamespace(name=name,x=192,y=y,width=56,height=19,confidence=.99) for name,y in [('修改备注',345),('移除好友',377)]]
        t._words.return_value = '是否移除好友甲#1000'
        t._confirm_button.return_value = 'confirm'
        return t,row

    def test_colour_guard_ignores_badges_and_rejects_even_weak_yellow_on_name(self):
        import numpy as np
        t = self.fake()
        t._number_rule = None
        t._skip_badges = True
        t._words.return_value = '甲#1000'
        with patch('src.tasks.onetime.BatchRemoveFriendsTask.vision.friend_centers', return_value=[160]):
            for pixels, blank, yellow in [(0, True, False), (1, False, False), (6, False, True)]:
                t.frame = np.zeros((720, 1280, 3), dtype=np.uint8)
                t.frame[125:136, 211:240] = (0, 204, 243)  # rank decoration outside the label
                t.frame[125, 141:141 + pixels] = (0, 204, 243)
                t._words.reset_mock()
                row, = BatchRemoveFriendsTask._page(t)
                self.assertEqual((row['blank'], row['yellow']), (blank, yellow))
                self.assertEqual(t._words.call_count, 1)  # no login badge OCR after boundary

    def test_list_dialog_separate_lines_require_two_full_name_reads(self):
        for second, score, ok in [('Alpha＃1234', .97, True), ('Alpha#1235', .99, False),
                                  ('Alpha#1234', .89, False), ('ExtraAlpha#1234', .99, False)]:
            t = self.fake()
            t._words.return_value = '是否确认移除该好友'
            t.ocr.side_effect = [[SimpleNamespace(name='Alpha#1234', confidence=.99, x=530)],
                                 [SimpleNamespace(name=second, confidence=score, x=530)]]
            self.assertEqual(BatchRemoveFriendsTask._list_dialog_matches(t, 'Alpha#1234'), ok)
            self.assertEqual(t.next_frame.call_count, 2)
            t.click.assert_not_called()

    def test_audited_empty_remark_uses_avatar_menu_without_profile(self):
        for reason in ('ok', 'yellow', 'protected', 'wrong_target', 'duplicate_action', 'wrong_day'):
            with self.subTest(reason=reason):
                t, row = self.dialog()
                row.update(x=90, y=350, yellow=reason == 'yellow')
                t._menu_approved = {row['key']: row['uid']}
                t._protected = {row['uid']} if reason == 'protected' else set()
                t._protect_keys = set()
                t._open_list_removal = BatchRemoveFriendsTask._open_list_removal.__get__(t)
                if reason == 'wrong_day':
                    t._day -= timedelta(days=1)
                if reason == 'wrong_target':
                    t._words.return_value = '是否确认移除该好友甲#1001'
                if reason == 'duplicate_action':
                    t.ocr.return_value *= 2
                if reason == 'ok':
                    self.assertEqual(BatchRemoveFriendsTask._remove_one(t, row, 87), 86)
                    self.assertEqual(t.click.call_args_list[0].args, (90, 350))
                else:
                    with self.assertRaises(RuntimeError):
                        BatchRemoveFriendsTask._remove_one(t, row, 87)
                self.assertEqual(sum(c.args == ('confirm',) for c in t.click.call_args_list), int(reason == 'ok'))
                t._open_card.assert_not_called()
                t._open_editor.assert_not_called()

    def test_mock_dialog(self):
        t,row = self.dialog()
        BatchRemoveFriendsTask._remove_one(t,row,87)
        self.assertEqual(t.click.call_args.args,('confirm',))
        self.assertEqual(t._audit.call_args.args,('removed',))

    def test_limit_changed_while_reading_the_list_stops_execution(self):
        t = self.fake()
        plan = BatchRemoveFriendsTask._run_batch(t)
        t.config['preview'] = False
        t._scan.return_value = ('anchor', [dict(key=plan['keys'][0], blank=True)])

        def change_limit():
            t.config['limit'] = 20
            return 87

        t._stable_list_count.side_effect = change_limit
        with self.assertRaisesRegex(RuntimeError, '設定已變動'):
            BatchRemoveFriendsTask._run_batch(t)
        t._remove_one.assert_not_called()

    def test_standalone_removal_stops_when_preview_setting_is_missing(self):
        t, row = self.dialog()
        del t.config['preview']
        with self.assertRaisesRegex(RuntimeError, '移除模式'):
            BatchRemoveFriendsTask._remove_one(t, row, 87)
        self.assertFalse(any(c.args == ('confirm',) for c in t.click.call_args_list))

    def test_changing_the_only_limit_before_confirmation_stops_the_click(self):
        t, row = self.dialog()

        def change_limit():
            t.config['limit'] = 20
            return 'confirm'
        t._confirm_button.side_effect = change_limit
        with self.assertRaisesRegex(RuntimeError, '單次移除數量'):
            BatchRemoveFriendsTask._remove_one(t, row, 87)
        self.assertFalse(any(c.args == ('confirm',) for c in t.click.call_args_list))

    def test_abort_before_confirm(self):
        for reason in ('uid','remark','dialog','menu','count'):
            t,row = self.dialog()
            if reason=='uid':row['uid']='9999999999'
            if reason=='remark':t._read_editor.return_value='z19'
            if reason=='dialog':t._words.return_value='是否移除好友乙#2000'
            if reason=='menu':t.ocr.return_value=[]
            if reason=='count':t._count_friends.side_effect=[86]
            with self.assertRaises(RuntimeError):
                BatchRemoveFriendsTask._remove_one(t,row,87)
            self.assertFalse(any(c.args==('confirm',) for c in t.click.call_args_list))

    def test_joined_neighbours_requires_a_real_one_row_gap_closure(self):
        def rows(names):
            return [dict(key=k,y=150+i*104) for i,k in enumerate(names)]
        before = rows('甲乙丙丁')
        self.assertTrue(joined_neighbours(before, rows('新甲丙丁'), '乙'))
        self.assertFalse(joined_neighbours(before, rows('新甲乙丙'), '乙'))
        self.assertFalse(joined_neighbours(before, rows('新丙甲丁'), '乙'))
        self.assertFalse(joined_neighbours(before, rows('乙丙丁'), '甲'))
        self.assertFalse(joined_neighbours(before, before[:1]+before[2:], '乙'))

    def test_neighbour_check_after_list_reset_is_read_only_and_needs_two_frames(self):
        def rows(keys):
            return [dict(key=k, y=150+i*104) for i,k in enumerate(keys)]
        for first, second, accepted in [('acde', 'acde', True), ('acde', 'abcd', False),
                                        ('abcd', 'abcd', False), ('wxyz', 'wxyz', False)]:
            t = self.fake()
            t._page.side_effect = [rows('wxyz'), rows(first), rows(second)]
            self.assertEqual(BatchRemoveFriendsTask._recheck_neighbours(t, rows('abcd'), 'b'), accepted)
            t.click.assert_not_called()
            t._remove_one.assert_not_called()
            t.scroll_relative.assert_called_once_with(.55, .55, -1)

    def test_editor_requires_two_matching_mark_frames(self):
        row = dict(key='甲#1000', label='z24（甲#1000）', blank=False, yellow=True, expected_mark='Z24')
        for texts, ok in [(('z24','Z24'), True), (('z24','z25'),False), (('y24','z24'),False),
                          (('z2A','Z24'),False), (('z24备注','z24'),False), ((None, None),False)]:
            t = self.fake()
            t._in_editor.return_value = True
            t._read_editor.side_effect = texts
            self.assertEqual(editor_matches(t,row), ok)
            if ok:
                self.assertEqual(t.next_frame.call_count,2)

    def test_profile_path_rechecks_mark_and_confirms_only_in_execution(self):
        for mode in ('ok','changed','preview','wrong_uid'):
            t, row = self.dialog()
            t.config['preview'] = mode == 'preview'
            row.update(label='Z27(甲#1000)', blank=False, yellow=True, expected_mark='Z27')
            t._in_editor.return_value = True
            t._read_editor.side_effect = ['Z27','Z27' if mode != 'changed' else 'Z28']
            if mode == 'wrong_uid':
                row['uid'] = '1000000042'
            if mode == 'ok':
                self.assertEqual(BatchRemoveFriendsTask._remove_one(t,row,87),86)
                self.assertEqual(sum(c.args == ('confirm',) for c in t.click.call_args_list), 1)
                self.assertEqual(t._guard_supplement.call_count, 2)
            else:
                with self.assertRaises(RuntimeError):
                    BatchRemoveFriendsTask._remove_one(t,row,87)
                self.assertFalse(any(c.args == ('confirm',) for c in t.click.call_args_list))

    def test_confirmation_requires_full_identity_even_with_a_numbered_label(self):
        for text, valid in [('是否确认移除该好友x27（甲#1000）', True), ('是否確認移除該好友甲＃1000', True),
                            ('是否移除好友其他甲#1000', False), ('是否移除好友X27', False),
                            ('是否移除好友Y27（甲#1000）', False), ('是否移除好友X28（甲#1000）', False),
                            ('是否移除好友甲#10000', False), ('是否移除好友甲#1000乙#1000', False)]:
            with self.subTest(text=text):
                t, row = self.dialog()
                row.update(label='x27（甲#1000）', blank=False, yellow=True, expected_mark='X27')
                t._in_editor.return_value = True
                t._read_editor.side_effect = ['X27', 'x27']
                t._words.return_value = text
                if valid:
                    self.assertEqual(BatchRemoveFriendsTask._remove_one(t, row, 87), 86)
                else:
                    with self.assertRaisesRegex(RuntimeError, '確認框'):
                        BatchRemoveFriendsTask._remove_one(t, row, 87)
                self.assertEqual(sum(c.args == ('confirm',) for c in t.click.call_args_list), int(valid))

    def test_limit(self):
        for total, maximum, expected in [(100, 15, 15), (93, 15, 8), (85, 15, 0), (75, 15, 0),
                                         (90, 2, 0), (100, 0, 0), (93, 10, 3), (100, 100, 100)]:
            self.assertEqual(removal_limit(total, maximum), expected)
        self.assertEqual(removal_limit(80, 25, removed=25), 5)
        self.assertEqual(removal_limit(79, 25, removed=25), 4)
        self.assertEqual(removal_limit(75, 25, removed=30), 0)
        self.assertEqual(removal_limit(74, 25, removed=0), 0)
        for total, maximum, removed in [(100, -1, 0), (101, 15, 0), (100, 101, 0), (99, True, 0),
                                         (100, 15, True), (90, 15, -1)]:
            with self.assertRaises(ValueError):
                removal_limit(total, maximum, removed=removed)

    def test_live_vacancies_determine_the_gap_even_after_more_than_one_batch(self):
        for slots in range(101):
            for count in range(101):
                for used in (0, slots, slots+1, 120):
                    expected = max(0, slots - (100 - count))
                    self.assertEqual(removal_limit(count, slots, removed=used), expected, (count, slots, used))

    def test_anchor(self):
        for s in ['1天0小时前在线','2天前在线','1天7小時前在線']:
            self.assertTrue(offline_day(s))
        for s in ['','1小时前在线','23小时59分钟前在线','在线','0天0小时前在线','好友签名1天前在线']:
            self.assertFalse(offline_day(s))

    def test_single_notch_retries_a_disconnected_frame_without_scrolling_again(self):
        for reconnect in (True, False):
            t = self.fake()
            t._protect_keys = set()
            t._sort_label.return_value = '添加好友时间升序'
            first = dict(key='anchor', status='1天前在线', blank=False)
            shared = dict(key='shared', status='在线', blank=False)
            candidate = dict(key='candidate', status='在线', blank=True)
            t._page.side_effect = [[first, shared], [candidate], [shared, candidate] if reconnect else [candidate]]
            if reconnect:
                self.assertEqual(BatchRemoveFriendsTask._scan(t, 1, 'anchor', {'candidate'}, pinned=True),
                                 ('anchor', [candidate]))
                self.assertEqual(t._batch_neighbors, {'shared'})
            else:
                with self.assertRaisesRegex(RuntimeError, '跳頁'):
                    BatchRemoveFriendsTask._scan(t, 1, 'anchor', {'candidate'}, pinned=True)
            t.scroll_relative.assert_called_once_with(.55, .55, -1)
            t._remove_one.assert_not_called()

    def test_order(self):
        t = object.__new__(BatchRemoveFriendsTask)
        t._protect_keys = set()
        t._sort_label = Mock(return_value='添加好友时间升序')
        for name in ('_sort_newest','scroll_relative','sleep','_audit','click','next_frame','_guard_sort'):
            setattr(t,name,Mock())
        def row(name,day=False,marked=False):
            return dict(key=name,status='1天0小时前在线' if day else '在线',blank=not marked)
        a,b,c,d,e = row('new'),row('anchor',True),row('old',marked=True),row('candidate'),row('other')
        t._page = Mock(side_effect=[[a,b,c],[b,c,d,e]])
        self.assertEqual(t._scan(1),('anchor',[d]))
        t._page = Mock(return_value=[a,c,d,e])
        self.assertEqual(t._scan(1),(None,[]))
        t._page = Mock(return_value=[b,c,d,e])
        self.assertEqual(t._scan(1,'anchor',{'other'}),('anchor',[e]))
