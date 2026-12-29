"""Regression tests for 720p green-screen matching without starting the game."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

from ok.feature.FeatureSet import FeatureSet
from src.patches import green_screen_mask_patch as green_patch


class TestGreenScreenMaskPatch(unittest.TestCase):
    def setUp(self):
        self.saved_one = FeatureSet.find_one_feature
        self.saved_find = FeatureSet.find_feature
        self.had_marker = '_green_mask_patched' in FeatureSet.__dict__
        self.saved_marker = FeatureSet.__dict__.get('_green_mask_patched')
        self.saved_installed = green_patch._PATCH_INSTALLED
        self.addCleanup(self.restore_patch)
        if self.had_marker:
            delattr(FeatureSet, '_green_mask_patched')
        green_patch._PATCH_INSTALLED = False
        green_patch.install_green_screen_mask_patch()
        self.enabled = patch.object(green_patch, 'low_resolution_mask_enabled', return_value=True)
        self.enabled_mock = self.enabled.start()
        self.addCleanup(self.enabled.stop)

        self.normal = np.full((8, 8, 3), (40, 80, 120), dtype=np.uint8)
        self.green = np.full((8, 8, 3), (0, 255, 0), dtype=np.uint8)
        self.green[2:6, 2:6] = (20, 40, 200)
        self.frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.features = FeatureSet.__new__(FeatureSet)
        self.features.width, self.features.height = 1280, 720
        self.features.default_threshold = 0.9
        self.features.default_horizontal_variance = 0
        self.features.default_vertical_variance = 0
        self.features.debug = False
        self.features.check_size = lambda mat: None
        self.features.ensure_feature = lambda name: None
        self.features.feature_dict = {
            name: SimpleNamespace(mat=template, mask=None, x=0, y=0, width=8, height=8,
                                  scaling=1, template_cache={})
            for name, template in [('normal', self.normal), ('green', self.green)]
        }
        self.calls = []

        def record_match(image, template, method, mask=None):
            self.calls.append((template, method, mask))
            return np.array([[0.99]], dtype=np.float32)

        self.matcher = patch.object(cv2, 'matchTemplate', side_effect=record_match)
        self.matcher.start()
        self.addCleanup(self.matcher.stop)

    def restore_patch(self):
        FeatureSet.find_one_feature = self.saved_one
        FeatureSet.find_feature = self.saved_find
        if self.had_marker:
            FeatureSet._green_mask_patched = self.saved_marker
        elif '_green_mask_patched' in FeatureSet.__dict__:
            delattr(FeatureSet, '_green_mask_patched')
        green_patch._PATCH_INSTALLED = self.saved_installed

    def assert_call(self, index, method, mask_expected):
        _, actual_method, mask = self.calls[index]
        self.assertEqual(actual_method, method)
        if mask_expected:
            self.assertIsNotNone(mask)
            np.testing.assert_array_equal(mask, np.where(self.green[:, :, 1] == 255, 0, 255).astype(np.uint8))
        else:
            self.assertIsNone(mask)

    def test_ordinary_and_green_720p_choose_methods_per_template(self):
        self.features.find_one_feature(self.frame, 'normal')
        self.features.find_one_feature(self.frame, 'green')
        self.assert_call(0, cv2.TM_CCOEFF_NORMED, False)
        self.assert_call(1, cv2.TM_CCORR_NORMED, True)

    def test_danger_and_login_never_enable_auto_green_mask(self):
        for name in ('danger_3_2k', 'danger_1', 'monthly_card', 'monthly_card2', 'logout',
                     'login_reward_icon', 'login_in', 'one_click_claim', 'check_in_close'):
            with self.subTest(name=name):
                self.features.feature_dict[name] = SimpleNamespace(
                    mat=self.green, mask=None, x=0, y=0, width=8, height=8,
                    scaling=1, template_cache={})
                self.features.find_one_feature(self.frame, name)
                self.assert_call(-1, cv2.TM_CCOEFF_NORMED, False)

    def test_real_ordinary_template_does_not_match_flat_scene(self):
        self.matcher.stop()
        template = np.arange(192, dtype=np.uint8).reshape((8, 8, 3)) // 3 + 80
        self.features.feature_dict['normal'].mat = template
        self.frame[:8, :8] = 128
        # The former unconditional CCORR switch incorrectly matches this
        # ordinary template against a flat unrelated region.
        wrong_score = cv2.matchTemplate(self.frame[:8, :8], template, cv2.TM_CCORR_NORMED)[0, 0]
        self.assertGreater(float(wrong_score), 0.8)
        matches = self.features.find_one_feature(self.frame, 'normal', threshold=0.8, limit=1)
        self.assertEqual([], matches)

    def test_real_green_template_matches_without_green_background(self):
        self.matcher.stop()
        self.frame[:8, :8] = (10, 20, 30)
        self.frame[2:6, 2:6] = self.green[2:6, 2:6]
        matches = self.features.find_one_feature(self.frame, 'green', threshold=0.99, limit=1)
        self.assertEqual(len(matches), 1)
        self.assertGreaterEqual(matches[0].confidence, 0.99)
        self.assertIsNone(self.features.feature_dict['green'].mask)

    def test_non_720p_keeps_original_path(self):
        for shape in ((720, 1281, 3), (900, 1600, 3), (1080, 1920, 3)):
            with self.subTest(shape=shape):
                self.features.find_one_feature(np.zeros(shape, np.uint8), 'green')
                self.assert_call(-1, cv2.TM_CCOEFF_NORMED, False)

    def test_caller_mask_and_method_are_preserved(self):
        custom_mask = np.full((8, 8), 127, np.uint8)
        self.features.find_one_feature(self.frame, 'green', mask_function=lambda _: custom_mask,
                                       match_method=cv2.TM_SQDIFF)
        self.assertEqual(self.calls[-1][1], cv2.TM_SQDIFF)
        self.assertIs(self.calls[-1][2], custom_mask)

    def test_custom_method_without_mask_is_preserved(self):
        self.features.find_one_feature(self.frame, 'green', match_method=cv2.TM_SQDIFF)
        self.assert_call(0, cv2.TM_SQDIFF, False)

    def test_positional_mask_and_method_are_preserved(self):
        custom_mask = np.full((8, 8), 127, np.uint8)
        self.features.find_one_feature(self.frame, 'green', 0, 0, 0, False, -1, -1,
                                       -1, -1, -1, -1, None, 0, 0, None, None,
                                       lambda _: custom_mask, cv2.TM_SQDIFF)
        self.assertEqual(self.calls[-1][1], cv2.TM_SQDIFF)
        self.assertIs(self.calls[-1][2], custom_mask)

    def test_processed_explicit_template_keeps_original_green_mask(self):
        for options in ({'use_gray_scale': True}, {'canny_lower': 30, 'canny_higher': 90}):
            with self.subTest(options=options):
                self.calls.clear()
                self.features.find_one_feature(self.frame, 'green', template=self.green, **options)
                self.assert_call(0, cv2.TM_CCORR_NORMED, True)
                self.assertEqual(self.calls[0][0].ndim, 2)

    def test_auto_mask_does_not_pollute_resized_feature_cache(self):
        feature = self.features.feature_dict['green']
        self.features.find_one_feature(self.frame, 'green', target_height=360)
        self.assertEqual(feature.template_cache, {})
        self.assertIsNone(feature.mask)
        custom_mask = np.full((8, 8), 127, np.uint8)
        self.features.find_one_feature(self.frame, 'green', target_height=360,
                                       mask_function=lambda _: custom_mask,
                                       match_method=cv2.TM_SQDIFF)
        self.assertEqual(self.calls[-1][1], cv2.TM_SQDIFF)
        np.testing.assert_array_equal(self.calls[-1][2], np.full((4, 4), 127, np.uint8))
        self.assertIs(feature.mask, custom_mask)

    def test_match_exception_does_not_repeat_frame_processor(self):
        for name in ('normal', 'green'):
            with self.subTest(name=name):
                calls = []
                def fail_once(image):
                    calls.append(image.shape)
                    raise cv2.error('processor failure')
                with self.assertRaises(cv2.error):
                    self.features.find_one_feature(self.frame, name, frame_processor=fail_once)
                self.assertEqual(len(calls), 1)

    def test_green_template_preserves_annotation_search_region(self):
        feature = self.features.feature_dict['green']
        feature.x, feature.y = 100, 100
        seen = []
        self.matcher.stop()
        def record_region(image, template, method, mask=None):
            seen.append(image.shape[:2])
            return np.array([[0.99]], dtype=np.float32)
        with patch.object(cv2, 'matchTemplate', side_effect=record_region):
            self.features.find_one_feature(self.frame, 'green', horizontal_variance=0.01,
                                           vertical_variance=0.01)
        self.assertEqual(seen, [(22, 34)])

    def test_existing_feature_mask_is_preserved(self):
        feature = self.features.feature_dict['green']
        custom_mask = np.full((8, 8), 127, np.uint8)
        feature.mask = custom_mask
        self.features.find_one_feature(self.frame, 'green')
        self.assertEqual(self.calls[-1][1], cv2.TM_CCOEFF_NORMED)
        self.assertIs(self.calls[-1][2], custom_mask)
        self.assertIs(feature.mask, custom_mask)

    def test_in_place_template_change_has_fresh_mask(self):
        template = self.green.copy()
        self.assertIsNot(green_patch.build_green_mask(template), green_patch._NO_MASK)
        template[:] = (40, 80, 120)
        self.assertIs(green_patch.build_green_mask(template), green_patch._NO_MASK)

    def test_switch_does_not_leak_feature_mask(self):
        feature = self.features.feature_dict['green']
        self.features.find_one_feature(self.frame, 'green')
        self.assert_call(0, cv2.TM_CCORR_NORMED, True)
        self.assertIsNone(feature.mask)
        self.enabled_mock.return_value = False
        self.features.find_one_feature(self.frame, 'green')
        self.assert_call(1, cv2.TM_CCOEFF_NORMED, False)
        self.assertIsNone(feature.mask)
        self.enabled_mock.return_value = True
        self.features.find_one_feature(self.frame, 'green')
        self.assert_call(2, cv2.TM_CCORR_NORMED, True)
        self.assertIsNone(feature.mask)

    def test_mixed_list_uses_each_templates_own_method(self):
        self.features.find_feature(self.frame, ['normal', 'green'])
        self.assert_call(0, cv2.TM_CCOEFF_NORMED, False)
        self.assert_call(1, cv2.TM_CCORR_NORMED, True)

    def test_list_explicit_template_and_caller_options(self):
        self.features.find_feature(self.frame, ['normal', 'green'], template=self.normal)
        self.assert_call(0, cv2.TM_CCOEFF_NORMED, False)
        self.assert_call(1, cv2.TM_CCOEFF_NORMED, False)
        self.calls.clear()
        self.features.find_feature(self.frame, ['normal', 'green'], template=self.green)
        self.assert_call(0, cv2.TM_CCORR_NORMED, True)
        self.assert_call(1, cv2.TM_CCORR_NORMED, True)
        self.calls.clear()
        custom_mask = np.full((8, 8), 127, np.uint8)
        self.features.find_feature(self.frame, ['normal', 'green'], template=self.green,
                                   mask_function=lambda _: custom_mask, match_method=cv2.TM_SQDIFF)
        for _, method, mask in self.calls:
            self.assertEqual(method, cv2.TM_SQDIFF)
            self.assertIs(mask, custom_mask)
        self.assertEqual(len(self.calls), 2)


if __name__ == '__main__':
    unittest.main()
