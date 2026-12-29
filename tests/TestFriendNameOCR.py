import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np
from ok import TaskDisabledException
from src.tasks.onetime import friend_name_ocr


class FriendNameOCRTests(unittest.TestCase):
    def task(self):
        return SimpleNamespace(
            executor=SimpleNamespace(_ocr_lib_lock=threading.Lock(), _ocr_lib={},
                                     config={'ocr': {'default': {'lib': 'onnxocr'}}}),
            _owner=None, _zoom_words=Mock(return_value=['fallback']), _audit=Mock(), ocr=Mock(return_value=['v6']))

    def test_registers_local_v6_once_without_changing_default(self):
        task = self.task()
        engine = object()
        with patch.object(friend_name_ocr, '_new_model', return_value=engine) as create:
            self.assertEqual(friend_name_ocr.read(task, (1, 2, 3, 4), 2), ['v6'])
            self.assertEqual(friend_name_ocr.read(task, (1, 2, 3, 4), 3), ['v6'])
        create.assert_called_once()
        self.assertIs(task.executor._ocr_lib[friend_name_ocr.ENGINE], engine)
        self.assertEqual(task.executor.config['ocr']['default'], {'lib': 'onnxocr'})
        self.assertEqual(task.ocr.call_args.kwargs['lib'], friend_name_ocr.ENGINE)
        image = task.ocr.call_args.kwargs['frame_processor'](np.zeros((4, 3, 3), dtype='uint8'))
        self.assertEqual(image.shape, (12, 9, 3))

    def test_missing_model_falls_back_once_and_cancellation_propagates(self):
        task = self.task()
        with patch.object(friend_name_ocr, '_new_model', side_effect=FileNotFoundError('missing')) as create:
            self.assertEqual(friend_name_ocr.read(task, (1, 2, 3, 4), 2), ['fallback'])
            self.assertEqual(friend_name_ocr.read(task, (1, 2, 3, 4), 2), ['fallback'])
        create.assert_called_once()
        task = self.task()
        task.ocr.side_effect = TaskDisabledException()
        with patch.object(friend_name_ocr, '_new_model', return_value=object()):
            with self.assertRaises(TaskDisabledException):
                friend_name_ocr.read(task, (1, 2, 3, 4), 2)
        task._zoom_words.assert_not_called()


if __name__ == '__main__':
    unittest.main()
