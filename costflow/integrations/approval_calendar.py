"""Read compact, column-oriented crew calendars attached to an approval.

Recognition only supplies site evidence. Neither a financial amount nor an
hourly rate is inferred from a screenshot.
"""
from __future__ import annotations

import re
import threading
from functools import lru_cache

_LOCK = threading.Lock()


@lru_cache(maxsize=1)
def _reader():
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1)


def calendar_columns(lines):
    """Require the weekday header, crew and scope before transcribing cells."""
    if not lines or len(lines) > 1500:
        return []
    weekdays = [(box[0][0], box[2][1]) for box, text, score in lines
                if float(score) >= .5 and re.fullmatch(r"mo|tu|we|th|fr|sa|su", text, re.I)]
    if len(weekdays) < 5:
        return []
    bottom = sorted(y for x, y in weekdays)[len(weekdays) // 2]
    days = sorted(x for x, y in weekdays if abs(y - bottom) <= 15)
    if len(days) < 5:
        return []
    header = "".join(re.sub("[^a-z]", "", t.lower()) for b, t, _ in lines if b[0][1] < bottom)
    if not ("scope" in header and ("team" in header or "worker" in header)):
        return []
    # OCR boxes are in the upscaled image. The small tolerance is for
    # left-aligned wrapped text, never move across a neighboring column.
    cells = []
    for box, text, score in sorted(lines, key=lambda row: row[0][0][0]):
        x, y = box[0]
        if (x < days[0] - 42 or (box[2][1] + y) / 2 <= bottom + 4
                or float(score) < .52 or len(text) > 96):
            continue
        if not cells or x - cells[-1][0][0] >= 21:
            cells.append([])
        cells[-1].append((x, y, text))
    return [" ".join(t for _, _, t in sorted(group, key=lambda b: b[1]))[:512] for group in cells]


def calendar_image(payload):
    if len(payload) > 4_000_000:
        return None
    import io

    import cv2
    import numpy as np
    from PIL import Image

    with Image.open(io.BytesIO(payload)) as image:
        if (image.format not in {"JPEG", "PNG"} or image.width * image.height > 1_600_000
                or image.width < 500 or image.width > 3200 or image.width < image.height * 1.6):
            return None
        pixels = np.asarray(image.convert("RGB"))[:, :, ::-1]
    with _LOCK:
        data = cv2.resize(pixels, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
        lines, _ = _reader()(data, use_cls=False, det_box_thresh=.3)
    columns = calendar_columns(lines)
    if 2 <= len(columns) <= 64:
        return {"basis": "calendar_columns", "columns": columns}
    return None
