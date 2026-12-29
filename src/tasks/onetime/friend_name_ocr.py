"""Use the locally installed MaaEnd OCRv6 models for friend-name crops."""
import logging
from pathlib import Path

import cv2
from ok import Box, TaskDisabledException

from src.combat_720p.bundle_info import VERSION, installation_root

ENGINE = 'friend_flow_name_v6'
logger = logging.getLogger(__name__)


def _new_model():
    from onnxocr.onnx_paddleocr import ONNXPaddleOcr

    project = Path(__file__).resolve().parents[3]
    model = installation_root(project) / VERSION / 'resource' / 'model' / 'ocr'
    paths = [model / 'det.onnx', model / 'rec.onnx', model / 'keys.txt']
    if not all(path.is_file() for path in paths):
        raise FileNotFoundError('本地 OCRv6 模型或字典缺失')
    return ONNXPaddleOcr(use_angle_cls=False, use_openvino=True, use_npu=True, logger=logger,
                         det_model_dir=str(paths[0]), rec_model_dir=str(paths[1]),
                         rec_char_dict_path=str(paths[2]))


def _ensure_engine(task):
    executor = task.executor
    # The framework's named-library API can use an already constructed ONNX
    # engine, but its stock factory does not forward custom model paths.
    with executor._ocr_lib_lock:
        if ENGINE not in executor._ocr_lib:
            engine = _new_model()
            executor._ocr_lib[ENGINE] = engine
        executor.config['ocr'][ENGINE] = {'lib': 'onnxocr'}
    return ENGINE


def read(task, roi, scale, strip=None):
    if getattr(task, '_name_v6_unavailable', False):
        return task._zoom_words(roi, scale, strip) if strip is not None else task._zoom_words(roi, scale)
    try:
        engine = _ensure_engine(task)
        return task.ocr(box=Box(*roi), log=False, lib=engine,
                        frame_processor=lambda image: cv2.resize(
                            strip if strip is not None else image, None, fx=scale, fy=scale,
                            interpolation=cv2.INTER_CUBIC))
    except TaskDisabledException:
        raise
    except Exception as exc:
        logger.warning('昵称 OCRv6 初始化或识别失败，改用原识别器：%s', exc)
        task._name_v6_unavailable = True
        if getattr(task, '_owner', None):
            task._audit('name_ocr_fallback', reason=type(exc).__name__)
        return task._zoom_words(roi, scale, strip) if strip is not None else task._zoom_words(roi, scale)
