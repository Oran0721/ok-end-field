"""图像定位仅用于 1280×720 的好友全流程。身份与写操作仍需单独核对。"""
import re
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np


def _gray(frame):
    return cv2.cvtColor(frame[:, :, :3], cv2.COLOR_BGR2GRAY)


def _components(mask):
    return cv2.connectedComponentsWithStats(mask.astype(np.uint8))[2][1:].tolist()


def reception_label_box(frame):
    # Only the reception card has a purple 22px sofa next to its label.
    hsv = cv2.cvtColor(frame[457:537, 50:1200, :3], cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (122, 70, 145), (142, 225, 255))
    icons = [(x + 50, y + 457, w) for x, y, w, h, area in _components(mask)
             if 19 <= w <= 25 and 19 <= h <= 25 and 240 <= area <= 430]
    if len(icons) == 1:
        x, y, w = icons[0]
        return x + w, y - 3, 71, 28
    return None


def friend_centers(frame):
    # Use the left card margin, away from text, portraits and animated decoration.
    dark = frame[103:630, 38:44, :3].mean(axis=(1, 2)) < 160
    edges = np.flatnonzero(np.diff(np.r_[False, dark, False].astype(int))) + 103
    return [round((a + b) / 2) for a, b in edges.reshape(-1, 2).tolist() if 90 <= b - a <= 101]


def row_views(frame, centers):
    # An avatar alone can repeat. Compare the support lineup alongside it, omitting
    # mutable names, timestamps and remarks. Keep a margin for subpixel scrolling.
    return [(y, _gray(np.hstack((frame[y-34:y+34, 55:127], frame[y-34:y+34, 873:1092]))))
            for y in centers if 34 <= y < frame.shape[0] - 34]


def visual_overlap(before, after):
    """Estimate scroll distance from the portraits, including cards clipped by the footer."""
    for count in range(min(len(before), len(after)), 0, -1):
        shifts = []
        for (a, old), (b, new) in zip(before[-count:], after[:count]):
            if old.std() < 8 or new.std() < 8:
                break
            scores = cv2.matchTemplate(new, old[6:-6], cv2.TM_CCOEFF_NORMED)
            _, confidence, _, (_, offset) = cv2.minMaxLoc(scores)
            if confidence < (.96 if count == 1 else .91):
                break
            shifts.append(a + 6 - b - offset)
        else:
            if min(shifts) >= -3 and max(shifts) - min(shifts) <= 3:
                return count
    return 0


def friend_overlap(before, after):
    """Retry fractional card shifts on the friends list, with multiple independent rows."""
    overlap = visual_overlap(before, after)
    if overlap or min(len(before), len(after)) < 3:
        return overlap
    matches = []
    for count in range(3, min(len(before), len(after)) + 1):
        shifts = []
        for (a, old), (b, new) in zip(before[-count:], after[:count]):
            if min(old.std(), new.std()) < 8:
                break
            raw = cv2.matchTemplate(new, old[6:-6], cv2.TM_CCOEFF_NORMED)
            x = cv2.GaussianBlur(old, (1, 5), 1.)
            y = cv2.GaussianBlur(new, (1, 5), 1.)
            scores = cv2.matchTemplate(y, x[6:-6], cv2.TM_CCOEFF_NORMED)
            _, score, _, (_, offset) = cv2.minMaxLoc(scores)
            if score < .96 or raw[offset, 0] < .85:
                break
            shifts.append(a + 6 - b - offset)
        else:
            if min(shifts) >= -3 and max(shifts) - min(shifts) <= 3:
                matches.append(count)
    return matches[0] if len(matches) == 1 else 0


def visitor_identity_overlap(previous, current):
    """Match at least two unique full identities in order with consistent scroll."""
    def identity(key):
        if key and key.startswith('skip:'):
            match = re.fullmatch(r'skip:[^()（）]+[(（]([^()（）#]+#[0-9]{4})[)）]', key)
            return match.group(1) if match else ''
        return key or ''

    for count in range(min(len(previous), len(current)), 1, -1):
        old, new = previous[-count:], current[:count]
        old_keys, new_keys = [identity(item[1]) for item in old], [identity(item[1]) for item in new]
        if (old_keys != new_keys or len(set(old_keys)) != count or
                any(not re.fullmatch(r'[^#]+#[0-9]{4}', key or '') for key in old_keys)):
            continue
        shifts = [a[0] - b[0] for a, b in zip(old, new)]
        if min(shifts) >= -3 and max(shifts) - min(shifts) <= 4 and max(shifts) <= 250:
            return count
    return 0


def status_box(frame, center):
    # The dark pill is 19px tall. Leave out the colored online indicator on the left.
    top = center + 11
    strip = _gray(frame[top:top+27, 133:355])
    # A dark portrait outline can join the left edge at threshold 38. At
    # 32 the outline separates while the pill keeps its full height and width.
    for threshold in (38, 32):
        pills = [(133 + x + 15, top + y - 1, w - 18, h + 2)
                 for x, y, w, h, area in _components(strip < threshold)
                 if 1 <= x <= 8 and 48 <= w <= 196 and 16 <= h <= 22 and area > .45 * w * h]
        if len(pills) == 1:
            return pills[0]
    return None


@lru_cache(maxsize=12)
def _templates(name, count=1):
    # Each strip holds alternative renderings at native 720p scale.
    path = Path(__file__).resolve().parents[3] / 'assets' / 'templates' / 'friend_flow' / (name + '.png')
    sheet = cv2.imread(str(path), cv2.IMREAD_UNCHANGED) if path.is_file() else None
    if sheet is None or sheet.shape[1] % count:
        return ()
    return tuple(np.hsplit(sheet, count))


def _anchor(image, templates, minimum):
    """Return a unique template position. Adjacent pixels can describe the same peak."""
    if not templates or any(a < b for a, b in zip(image.shape[:2], templates[0].shape[:2])):
        return None
    scores = np.maximum.reduce([cv2.matchTemplate(image, t, cv2.TM_CCOEFF_NORMED) for t in templates])
    _, score, _, (x, y) = cv2.minMaxLoc(scores)
    if score < minimum:
        return None
    scores[max(0, y-2):y+3, max(0, x-2):x+3] = -1
    if scores.max() >= minimum:
        return None
    return x, y


def ui_anchor(frame, name, region, minimum=.94):
    """Match a full label or icon only in its own 720p slot."""
    if not isinstance(frame, np.ndarray) or frame.shape[:2] != (720, 1280):
        return None
    x, y, w, h = region
    match = _anchor(frame[y:y+h, x:x+w, :3], _templates(name), minimum)
    if match:
        return x + match[0], y + match[1]
    return None


def profile_menu_box(frame):
    # A small yellow ring is followed by a full line of text. The same
    # menu is present on two screens, so the caller must check the tab too.
    origin = ui_anchor(frame, 'visitor_menu', (134, 102, 120, 520), .91)
    if origin:
        x, y = origin
        ring = frame[y:y+12, x:x+12, :3]
        if cv2.countNonZero(cv2.inRange(ring, (0, 140, 180), (90, 255, 255))) >= 16:
            return x + 5, y + 17, 94, 23
    return None


def removal_name_box(frame, title):
    """Find the complete grey name on the white confirmation dialog at 720p."""
    if (not isinstance(frame, np.ndarray) or frame.shape[:2] != (720, 1280) or
            abs(title.x + title.width / 2 - 640) > 12 or abs(title.y + title.height / 2 - 345) > 6):
        return None
    # The question and the nickname have unrelated widths. Inspect the whole
    # line, retaining even isolated strokes outside the question's edges.
    gray = _gray(frame[360:390, 425:855])
    if gray.mean() < 235 or cv2.countNonZero(cv2.inRange(gray, 100, 230)) < 200:
        return None
    ys, xs = np.nonzero(gray < 225)
    if not len(xs):
        return None
    left, right = int(xs.min()), int(xs.max()) + 1
    if (not 40 <= right - left <= 390 or abs(left + right - 430) > 10 or
            not 4 <= ys.min() <= 12 or not 18 <= ys.max() <= 26):
        return None
    return 425 + left - 10, 361, right - left + 20, 28


def editor_text_box(frame):
    """Locate the short typed text inside the centred white remark field."""
    if not isinstance(frame, np.ndarray) or frame.shape[:2] != (720, 1280):
        return None
    gray = _gray(frame[345:391, 400:880])
    fields = [(x, y, w, h) for x, y, w, h, area in _components(gray < 245)
              if 5 <= x <= 11 and 4 <= y <= 10 and 459 <= w <= 471 and 30 <= h <= 36 and area > 13000]
    if len(fields) != 1:
        return None
    x, y, w, h = fields[0]
    # Use every dark pixel, including isolated prefix strokes. Never discard
    # small components to make an unexpected field match a configured value.
    ys, xs = np.nonzero(gray[y:y+h, x:x+w] < 201)
    if not len(xs):
        return None
    left, right = int(xs.min()), int(xs.max()) + 1
    if not (5 <= right-left <= 96 and abs(left+right-w) <= 7 and
            7 <= ys.min() <= 14 and 19 <= ys.max() <= 26):
        return None
    return 400 + x + left - 8, 345 + y + 3, right - left + 16, h - 6


def _anchored_name(frame, x, y, width, height):
    # A gap inside a nickname, kana or a separator can be wider than the
    # space before the badge. First locate the # strokes and their baseline.
    if not isinstance(frame, np.ndarray) or frame.shape[:2] != (720, 1280):
        return None
    band = frame[y:y+height, x:x+width, :3]
    if band.shape[:2] != (height, width):
        return None
    ink = name_contrast(band)[:, :, 0]
    marker = _anchor(ink, _templates('name_hash', 3), .86)
    if not marker:
        return None
    start, top = marker
    line = ink[top:top+14]
    if start < 12 or start + 46 > width or line[:, start:start+11].max() < 35:
        return None
    # Rank artwork has a fixed central sword. Only look for it beyond the
    # tag, on the same line. Its position does not determine the digit count.
    cy = top + 7
    if not 11 <= cy <= height - 11:
        return None
    signal = max(19, float(np.percentile(line[:, start:start+11], 90)) * .42)
    digits = line[:, start+11:start+44] > signal
    # Reject a stray hash with an empty suffix or just a couple of digits.
    if (digits.sum(axis=0) > 1).sum() < 17 or digits[:, -10:].sum() < 12:
        return None
    area = band[cy-11:cy+12, start+53:start+112]
    badge = _anchor(area, _templates('rank_centers', 7), .70)
    if badge:
        end = start + 53 + badge[0] + 10 - 19
    else:
        # Unranked cards have no icon. Require clear space *after* the digits.
        columns = (line[:, start:] > signal).any(axis=0)
        end = next((start + n + 2 for n in range(43, 80)
                    if n+9 <= len(columns) and not columns[n:n+9].any()), None)
    if end is None or not 45 <= end - start <= 82:
        return None
    return x, y + cy - 12, end, 24


def exchange_name_box(frame, card):
    # The name starts 80px inside its card. Keep six pixels of padding away
    # from the portrait, including when the first card clips the viewport.
    if not card or not all(k in card for k in ('x1', 'y1', 'x2', 'y2')):
        return None
    x, y = card['x1'] + 74, card['y1']
    width = card['x2'] - x
    if not 200 <= width <= 251 or not 198 <= y <= 465 or card['y2'] - y < 55:
        return None
    return _anchored_name(frame, x, y, width, 36)


def profile_title_box(frame):
    # The two observed profile layouts centre the tag on y=164 or y=172.
    return _anchored_name(frame, 293, 151, 298, 34)


def name_box(frame, center, left=137):
    if left == 137 and (anchored := _anchored_name(frame, 135, center - 41, 360, 26)):
        return anchored
    # Fallback for labels without a reliable # marker, including remarks.
    top = center - 40
    band = frame[top+4:top+22, left:left+367, :3]
    if left == 297:
        # Some profile backgrounds are brighter than the lettering on dark cards.
        ink = cv2.morphologyEx(_gray(band), cv2.MORPH_TOPHAT, np.ones((5, 5), np.uint8)) > 30
        gap = 5
    else:
        ink = (band[:, :, 1] > 140) & (band[:, :, 2] > 150)
        gap = 6
    columns = np.flatnonzero(ink.any(axis=0))
    if not len(columns) or columns[0] > 10:
        return None
    gaps = np.flatnonzero((np.diff(columns) >= gap) & (columns[:-1] >= 38))
    end = int(columns[gaps[0] if len(gaps) else -1]) + 1
    if not 39 <= end <= 355:
        return None
    return left - 2, top, end + 4, 24


def isolated_separator(frame, roi):
    """Find a free-standing stroke that can disappear when OCR rescales a line."""
    x, y, w, h = roi
    if h != 24 or w < 64:
        return None
    ink = name_contrast(frame[y:y+h, x:x+w])[:, :, 0]
    mask = ink > max(25, np.percentile(ink, 90) * .42)
    for a, b, c, d, area in _components(mask):
        if not (10 < a < w-48 and 1 <= c <= 8 and 6 <= d <= 17 and area > 8):
            continue
        if mask[:, a-4:a].sum() >= 3 or mask[:, a+c:a+c+4].sum() >= 3:
            continue
        if c <= 3 and d >= 14 and area >= .72*c*d:
            return '|'
        if 6 <= c <= 8 and 6 <= d <= 8 and 6 <= b <= 10:
            points = mask[b:b+d, a:a+c]
            if points[:2, :2].any() and points[-2:, -2:].any() and not points[:2, -2:].any():
                return '、'
    return None


def suffix_strip(frame, roi):
    """Locate the two bars of # and isolate the four digits after it at 720p."""
    x, y, w, h = roi
    if h != 24:
        return None
    gray = _gray(frame[y:y+h, x:x+w])
    ink = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, np.ones((5, 5), np.uint8))
    spans = cv2.morphologyEx((ink > 65).astype(np.uint8), cv2.MORPH_OPEN, np.ones((1, 8), np.uint8))
    bars = [(a, b, width) for a, b, width, height, _ in _components(spans)
            if w - 61 <= a <= w - 43 and 8 <= width <= 14 and height <= 3]
    ends = [(a + width, b) for a, b, width in bars if 12 <= b <= 16 and
            any(3 <= b - top <= 6 and 0 <= left - a <= 3 for left, top, _ in bars)]
    if len(ends) != 1:
        return None
    left, baseline = ends[0]
    top = baseline - 9
    digits = ink[top:top+15, left:left+38]
    if digits.shape != (15, 38) or (digits.max(axis=0) > 55).sum() < 18:
        return None
    digits = cv2.copyMakeBorder(digits, 3, 3, 5, 5, cv2.BORDER_CONSTANT, value=0)
    strip = cv2.cvtColor(cv2.convertScaleAbs(digits, alpha=1.6), cv2.COLOR_GRAY2BGR)
    return (x + left, y + top, 38, 15), strip


def uid_box(frame):
    # The two overlapping sheets of the Copy icon start above the digits.
    gray = _gray(frame[242:266, 355:418])
    contrast = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, np.ones((5, 5), np.uint8))
    # Opening the context menu dims the whole profile. Measure contrast in the
    # icon's upper edge, above the UID line, before looking for its four strokes.
    ink = contrast > max(22, float(contrast[5:7].max()) * .32)
    for x in range(10, 45):
        # On patterned profiles one thin edge may be only one pixel wide.
        # Require its full height and the gap between the two sheets.
        stem = ink[5:16, x:x+2]
        if (ink[5:7, x:x+8].sum() >= 13 and stem.any(axis=1).sum() >= 10 and stem.sum() >= 13 and
                ink[9:16, x+2].sum() <= 2 and ink[17:19, x+3:x+13].sum() >= 7 and
                ink[8:17, x+3:x+5].sum() >= 9):
            return 296, 244, 355 + x - 297, 20
    return None


def digit_strip(image):
    """Separate the UID strokes from the date rule, wallpaper and lower decoration."""
    gray = _gray(image)
    ink = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, np.ones((5, 5), np.uint8))
    # The first and last 3px are outside the digit cap height at 720p.
    ink = ink[3:-3]
    signal = np.percentile(ink, 95)
    if signal < 24:
        return None
    active = np.flatnonzero(ink.mean(axis=1) > signal * .22)
    if len(active) < 7:
        return None
    ink = ink[max(0, active[0]-1):active[-1]+2]
    columns = np.flatnonzero((ink > signal * .45).sum(axis=0) >= 2)
    if not len(columns) or columns[-1] - columns[0] < 63:
        return None
    ink = ink[:, columns[0]:columns[-1]+1]
    # Keep antialiasing on thin 1s and the diagonal strokes of 7s.
    ink = np.clip((ink.astype(np.float32) / signal - .15) * 290, 0, 255).astype(np.uint8)
    ink = cv2.copyMakeBorder(ink, 4, 4, 4, 4, cv2.BORDER_CONSTANT, value=0)
    return cv2.cvtColor(ink, cv2.COLOR_GRAY2BGR)


def profile_action_box(frame):
    gray = _gray(frame[620:674, 1076:1115])
    # The circular action marker remains visible on both dark and white wallpapers.
    markers = [(x + 1076, y + 620, h) for x, y, w, h, area in _components(gray < 125)
               if 19 <= w <= 23 and 19 <= h <= 23 and 215 <= area <= 305]
    if len(markers) == 1:
        x, y, h = markers[0]
        return x - 83, y - 4, 80, h + 8
    return None


def bracket_name_box(frame):
    gray = _gray(frame[178:205, 291:550])
    ink = cv2.morphologyEx(gray, cv2.MORPH_TOPHAT, np.ones((5, 5), np.uint8))
    markers = [(x, y) for x, y, w, h, _ in _components(ink > 17)
               if 2 <= w <= 5 and 8 <= h <= 10 and 8 <= y <= 10]
    if not any(7 <= x <= 10 for x, _ in markers):
        return None
    # A closing bracket has a vertical stem at its right edge, with short bars at both ends.
    for x, y in sorted(markers, reverse=True):
        if x < 52:
            continue
        stroke = ink[y:y+9, x:x+4]
        if (stroke[:, 1:] > 17).any(axis=1).sum() >= 7 and (stroke[2:7, 0] > 17).sum() <= 2:
            return 304, 182, 291 + x - 305, 19
    return None


def name_contrast(image):
    """Remove broad wallpaper shading while retaining the light 720p text strokes."""
    ink = cv2.morphologyEx(_gray(image), cv2.MORPH_TOPHAT, np.ones((5, 5), np.uint8))
    return cv2.cvtColor(ink, cv2.COLOR_GRAY2BGR)


def profile_name_strips(frame):
    """Read the second line independently of the first-line remark and rank badge."""
    if frame.shape[:2] != (720, 1280):
        return None
    ink = name_contrast(frame[178:205, 291:550])[:, :, 0].copy()
    # On illustrated cards the closing bracket can merge with the wallpaper.
    # Match its strokes at the text baseline and require a gap after the bracket.
    if not any(7 <= x <= 10 and 2 <= w <= 5 and 8 <= h <= 10 and 8 <= y <= 10
               for x, y, w, h, _ in _components(ink > 17)):
        return None
    bracket = np.array([[1, 1, 1, 1]] * 2 + [[0, 0, 1, 1]] * 5 + [[1, 1, 1, 1]] * 2, np.uint8)
    scores = cv2.matchTemplate(ink[9:18], bracket, cv2.TM_CCOEFF_NORMED)[0]
    ends = [x for x in range(52, ink.shape[1] - 10) if scores[x] >= .59
            and (ink[9:18, x+2:x+4] > 17).any(axis=1).sum() >= 7
            and (ink[9:18, x+5:x+11] > 17).sum() <= 2]
    if not ends or ends[-1] - ends[0] > 1:
        return None
    width = max(ends, key=scores.__getitem__) - 14
    raw = frame[185:199, 304:304+width, :3]
    clean = cv2.convertScaleAbs(name_contrast(raw), alpha=3)
    def padded(image):
        return cv2.copyMakeBorder(image, 4, 4, 5, 5, cv2.BORDER_CONSTANT, value=tuple(map(int, image[0, 0])))
    return (304, 185, width, 14), padded(raw), padded(clean)


def number_box(frame, icon, kind):
    # Offsets are relative to the upper left corner of a matched level / region icon.
    dx, dy, w, h = {'authority': (140, -2, 38, 20), 'valley': (94, -12, 30, 24),
                    'wuling': (94, -12, 30, 24)}[kind]
    x, y = icon[0] + dx, icon[1] + dy
    gray = _gray(frame[y:y+h, x:x+w])
    mask = gray > 165 if kind == 'authority' else gray < 119
    digits = [(a, b, c, d) for a, b, c, d, _ in _components(mask) if 2 <= c <= 26 and 10 <= d <= 20]
    if not digits:
        return None
    left, top = min(a for a, _, _, _ in digits), min(b for _, b, _, _ in digits)
    right = max(a + c for a, _, c, _ in digits)
    bottom = max(b + d for _, b, _, d in digits)
    if right - left > 28 or right < w - 9:
        return None
    return x + left - 3, y + top - 3, right - left + 6, bottom - top + 6


def recommendation_centers(frame, icon):
    # The small person-plus pictogram is independent of the game language.
    strip = _gray(frame[145:614, 1110:1170])
    scores = cv2.matchTemplate(strip, _gray(icon), cv2.TM_CCOEFF_NORMED)
    ys = []
    for i in np.argsort(scores.max(axis=1))[::-1]:
        if scores[i].max() < .81:
            break
        y = 145 + int(i) + icon.shape[0] // 2
        if 169 <= y <= 588 and all(abs(y - k) > 35 for k in ys):
            ys.append(y)
    return tuple(sorted(ys))
