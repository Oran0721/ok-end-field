"""從已確認的情報交流畫面偵測雙欄好友卡片邊界。"""

from __future__ import annotations

import cv2
import numpy as np


def _peaks(values, start, end, minimum):
    indices = [i for i in range(start, end) if values[i] >= minimum]
    groups = []
    for index in indices:
        if groups and index - groups[-1][-1] <= 2:
            groups[-1].append(index)
        else:
            groups.append([index])
    return [max(group, key=lambda i: values[i]) for group in groups]


def scrollbar_at_bottom(frame):
    """回傳右側捲軸是否到底；未辨識到捲軸時回傳 None。"""
    if frame is None or frame.ndim != 3 or frame.shape[0] <= 0 or frame.shape[1] <= 0:
        return None
    height, width = frame.shape[:2]
    if abs(width / height - 16 / 9) > 0.01:
        return None
    image = frame if (width, height) == (1280, 720) else cv2.resize(frame, (1280, 720))
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    bright = np.any(gray[200:520, 953:956] > 160, axis=1)
    positions = np.flatnonzero(bright) + 200
    runs = []
    for y in positions:
        if runs and y - runs[-1][-1] <= 2:
            runs[-1].append(int(y))
        else:
            runs.append([int(y)])
    runs = [run for run in runs if len(run) >= 8]
    if not runs:
        return None
    handle = max(runs, key=len)
    return handle[-1] >= 512


def detect_exchange_grid(frame):
    """回傳畫面偵測到的卡片框與邊線，無法確認則回傳空列表。

    先在已知交流視窗內以亮度梯度尋找兩欄邊界，再按每欄實際水平
    邊線配對卡片；頂部或底部被捲動裁切時，使用可視區邊緣補齊。
    """
    if frame is None or frame.ndim != 3 or frame.shape[0] <= 0 or frame.shape[1] <= 0:
        return []
    width, height = frame.shape[1], frame.shape[0]
    if abs(width / height - 16 / 9) > 0.01:
        return []
    image = frame if (width, height) == (1280, 720) else cv2.resize(frame, (1280, 720))
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.int16)
    vertical = (np.abs(gray[204:516, 1:] - gray[204:516, :-1]) > 12).mean(axis=0)
    # Search bands constrain the known dialog, not individual rows.
    bands = ((320, 345), (620, 642), (640, 663), (930, 953))
    boundaries = []
    for start, end in bands:
        x = start + int(np.argmax(vertical[start:end]))
        boundaries.append(x if vertical[x] >= 0.14 else None)
    columns = []
    for col in range(2):
        left, right = boundaries[col * 2:col * 2 + 2]
        if left is not None and right is not None and 280 <= right - left <= 325:
            columns.append((col, left, right))
    if not columns:
        return []
    if len(columns) == 2 and not 3 <= columns[1][1] - columns[0][2] <= 18:
        return []

    horizontal = np.abs(gray[1:, :] - gray[:-1, :])
    cards = []
    for col, left, right in columns:
        strength = (horizontal[:, left + 3:right - 2] > 12).mean(axis=1)
        edges = _peaks(strength, 198, 520, 0.75)
        if not edges:
            continue
        if 55 <= edges[0] - 198 <= 82:
            edges.insert(0, 198)
        if 55 <= 520 - edges[-1] <= 82:
            edges.append(520)
        for top, bottom in zip(edges, edges[1:]):
            if 55 <= bottom - top <= 82:
                cards.append({
                    "x1": round(left * width / 1280),
                    "y1": round((top + 1) * height / 720),
                    "x2": round((right + 1) * width / 1280),
                    "y2": round((bottom + 1) * height / 720),
                    "column": col,
                })
    return sorted(cards, key=lambda card: (card["y1"], card["column"]))
