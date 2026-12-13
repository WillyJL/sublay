"""Text in images: OCR on the CPU, translation through llama-server, the English drawn back over
the erased original."""

import collections
import io
import json
import math
import threading
import time
import unicodedata
from dataclasses import dataclass, field

import cv2
import numpy as np
from PIL import Image, ImageOps
from PyQt6 import QtCore, QtGui

from . import core, fetch
from .core import dlog, log

# Detection works on a copy scaled down to this; recognition reads crops of the full image, where
# small text in tall pages survives.
DET_MAX_SIDE = 2000
# Rotations within this many degrees of axis-aligned are detector noise.
SNAP_DEG = 4
SAME_ANGLE_DEG = 6
# A crop this much taller than wide is a vertical column (with at least 2 characters).
VERTICAL_RATIO = 1.5
# Lines join a block when their gap is under this × the line height and their sizes are close.
LINE_GAP = 0.6
LINE_SIZE_RATIO = 1.6
LINE_OVERLAP = 0.3
# Lines starting within this × the line height of a block's left edge are left-aligned; a line
# that left room for the next one's first word and a space this wide ended its paragraph.
PARAGRAPH_ALIGN = 0.5
PARAGRAPH_SPACE = 0.3
# Furigana: kana whose short side is under this × the text it sits against.
FURIGANA_RATIO = 0.55
MIN_FONT_PX = 10
# Regions thicker than this (pixels) are inpainted scaled down to it.
INPAINT_THICKNESS = 48

_ocr_lock = threading.Lock()
_ocr = {}
# Image jobs take turns on their llama-server slot.
_translate_lock = threading.Lock()


@dataclass(eq=False)
class Box:
    quad: np.ndarray  # 4×2 float32, image pixels
    text: str
    score: float
    angle: float = 0.0  # degrees clockwise the text (or column) is turned
    vertical: bool = False
    # Axis-aligned rect in the frame turned back by `angle`.
    x: float = 0.0
    y: float = 0.0
    w: float = 0.0
    h: float = 0.0

    @property
    def short(self):
        return min(self.w, self.h)

    @property
    def size(self):
        """Line height for horizontal text, column width for vertical."""
        return self.w if self.vertical else self.h


@dataclass
class Block:
    boxes: list
    angle: float
    vertical: bool
    source: str = ""
    # "" when translating failed, None when it's left as it is (already English).
    translation: str = ""
    # Set on paragraphs split out of a left-aligned column: drawn left-aligned, at the column's
    # line height, so its lines keep their indent and size whatever their ascenders/descenders.
    column_size: float | None = None
    # Furigana on the block's text: erased with it, never translated.
    ruby: list = field(default_factory=list)
    # Filled in when erasing.
    ink: tuple | None = None
    bg: tuple | None = None
    # Filled in when drawing: the translation's lines as drawn, see lines().
    drawn: list = field(default_factory=list)

    def frame_rect(self):
        x0 = min(b.x for b in self.boxes)
        y0 = min(b.y for b in self.boxes)
        x1 = max(b.x + b.w for b in self.boxes)
        y1 = max(b.y + b.h for b in self.boxes)
        return x0, y0, x1 - x0, y1 - y0

    def bounds(self):
        return _bounds([b.quad for b in self.boxes])

    def lines(self):
        """The source's lines, for selecting them over the image: {quad, text}, the quad's corners
        in image pixels in the order top left, top right, bottom right, bottom left as the line
        reads (a column's top is its right side), text with what joins it to the next line, so
        a block's texts together are its source."""
        out = []
        for i, b in enumerate(self.boxes):
            _frame(b, self.angle)
            x, y, w, h = b.x, b.y, b.w, b.h
            corners = (
                ((x + w, y), (x + w, y + h), (x, y + h), (x, y))
                if self.vertical
                else ((x, y), (x + w, y), (x + w, y + h), (x, y + h))
            )
            nxt = self.boxes[i + 1].text if i + 1 < len(self.boxes) else None
            sep = " " if nxt and _join_text([b.text, nxt]) != b.text + nxt else ""
            out.append(
                {
                    "quad": [[round(float(v), 1) for v in _rot(cx, cy, self.angle)] for cx, cy in corners],
                    "text": b.text + sep,
                }
            )
        return out


def _bounds(quads):
    pts = np.concatenate(quads)
    x0, y0 = pts.min(0)
    x1, y1 = pts.max(0)
    return [int(x0), int(y0), int(math.ceil(x1 - x0)), int(math.ceil(y1 - y0))]


class Progress:
    """How far an image translation is, for showing while it runs: the stage, and how much of the
    whole translation is done. Set by the translating thread, read by any other."""

    # Each stage's rough share of the time a translation takes, in percent, in order.
    STAGES = {"identifying boxes": 30, "translating boxes": 40, "inpainting": 30}

    def __init__(self):
        self.lock = threading.Lock()
        self.stage, self.done, self.total = None, 0, 1
        self.began = None

    def start(self, stage, total=1):
        with self.lock:
            self.stage, self.done, self.total = stage, 0, max(total, 1)
            self.began = self.began or time.monotonic()

    def step(self, n=1):
        with self.lock:
            self.done = min(self.done + n, self.total)

    def set(self, done):
        with self.lock:
            self.done = min(max(done, self.done), self.total)

    def text(self):
        with self.lock:
            if not self.stage:
                # Models this image needs are downloaded before the first stage.
                return fetch.current
            before, share = 0, 100
            for stage, share in self.STAGES.items():
                if stage == self.stage:
                    break
                before += share
            pct = before + share * self.done // self.total
            left = core.remaining(self.began, pct / 100)
            left = None if left is None else core.clock(left)
            return f"{pct}%{f', {left} left' if left else ''} ({self.stage})"


@dataclass
class Result:
    png: bytes
    w: int
    h: int
    # In reading order: {box, quads, vertical, source, translation (see Block), lines (the
    # source's, see Block.lines), drawn (the translation's lines as drawn, alike, each with the
    # font's pixel size too)}.
    blocks: list = field(default_factory=list)
    # The font the translations are drawn in: {family, weight}, as CSS takes them.
    font: dict | None = None


def _rot(x, y, deg):
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return x * c - y * s, x * s + y * c


def _frame(b, angle):
    """Sets b's axis-aligned rect in the frame turned back by angle."""
    c = b.quad.mean(0)
    fx, fy = _rot(c[0], c[1], -angle)
    b.x, b.y = fx - b.w / 2, fy - b.h / 2


def _measure(quad, text):
    """Box from a detection quad: text angle, orientation and size along/across the text."""
    e1, e2 = quad[1] - quad[0], quad[3] - quad[0]
    l1, l2 = float(np.hypot(*e1)), float(np.hypot(*e2))
    long_e = e1 if l1 >= l2 else e2
    a = math.degrees(math.atan2(long_e[1], long_e[0]))
    a = (a + 90) % 180 - 90  # (-90, 90]
    long_s, short_s = max(l1, l2), min(l1, l2)
    if abs(a) > 45:
        # Long side runs top-bottom: a column (or a single tall glyph).
        angle, w, h = a - 90 if a > 0 else a + 90, short_s, long_s
    else:
        angle, w, h = a, long_s, short_s
    if abs(angle) < SNAP_DEG:
        angle = 0.0
    b = Box(quad, text, 0.0, angle, w=w, h=h)
    b.vertical = h > VERTICAL_RATIO * w and len(text) >= 2
    _frame(b, angle)
    return b


def _engine(det_path, rec_path):
    from rapidocr import RapidOCR

    key = (det_path, rec_path)
    if key not in _ocr:
        _ocr[key] = RapidOCR(
            params={
                "Global.use_cls": False,
                "Global.log_level": "warning",
                "Global.max_side_len": DET_MAX_SIDE,
                "Det.model_path": det_path,
                "Rec.model_path": rec_path,
            }
        )
    return _ocr[key]


def _recognizer(eng):
    # rapidocr 3.10 loads it on first use, 3.9 (which distributions may have) right away.
    load = getattr(eng, "_load_rec_model", None)
    return load() if load else eng.text_rec


def _model_path(cfg, key):
    models = cfg["image"]["models"]
    if key not in models:
        raise SystemExit(f"unknown image model {key!r}; known: {', '.join(models)}")
    return str(fetch.model(models[key], key))


def ocr(bgr, models, progress=None):
    """Detected text boxes, with recognition scores; nothing filtered yet. Progress: detection is
    the first third, recognition the rest. models: the detection and recognition model paths."""
    progress = progress or Progress()
    progress.start("identifying boxes", 3)
    from rapidocr.ch_ppocr_rec import TextRecInput
    from rapidocr.utils.process_img import get_rotate_crop_image

    det_path, rec_path = models
    with _ocr_lock:
        eng = _engine(det_path, rec_path)
        det = eng(bgr, use_rec=False)
        if det.boxes is None or not len(det.boxes):
            return []
        quads = [np.asarray(q, dtype=np.float32) for q in det.boxes]
        crops = [get_rotate_crop_image(bgr, q) for q in quads]
        progress.start("identifying boxes", 3 * len(crops))
        progress.set(len(crops))
        # The recognizer's own batching (by aspect ratio, rec_batch_num at a time), one batch per
        # call so there's progress between them; the results are the same as in one call.
        rec = _recognizer(eng)
        order = np.argsort(np.array([c.shape[1] / float(c.shape[0]) for c in crops]))
        txts, scores = [""] * len(crops), [0.0] * len(crops)
        for i in range(0, len(crops), rec.rec_batch_num):
            idx = order[i : i + rec.rec_batch_num]
            out = rec(TextRecInput(img=[crops[j] for j in idx]))
            for j, t, s in zip(idx, out.txts, out.scores):
                txts[j], scores[j] = t, s
            progress.step(2 * len(idx))
    boxes = []
    for q, t, s in zip(quads, txts, scores):
        if t.strip():
            b = _measure(q, t.strip())
            b.score = float(s)
            boxes.append(b)
    return boxes


def _is_kana(text):
    return bool(text) and all("぀" <= c <= "ヿ" or c in "ー・" for c in text)


def _furigana(boxes):
    """{index: base box} for kana boxes sitting tight against much larger text: above a
    horizontal line or right of a vertical column."""
    out = {}
    for i, a in enumerate(boxes):
        if not _is_kana(a.text):
            continue
        for b in boxes:
            if (
                b is a
                or abs(a.angle - b.angle) > SAME_ANGLE_DEG
                or a.short >= FURIGANA_RATIO * b.short
                or not any(unicodedata.name(c, "").startswith("CJK UNIFIED") for c in b.text)
            ):
                continue
            _frame(a, b.angle)
            slack = 0.3 * b.short
            if not b.vertical:
                gap = b.y - (a.y + a.h)
                along = a.x >= b.x - slack and a.x + a.w <= b.x + b.w + slack
            else:
                gap = a.x - (b.x + b.w)
                along = a.y >= b.y - slack and a.y + a.h <= b.y + b.h + slack
            if along and -0.6 * a.short <= gap <= 0.5 * a.short:
                out[i] = b
                dlog(f"furigana {a.text!r} on {b.text!r}")
                break
        _frame(a, a.angle)
    return out


def _joins(a, b):
    """Whether lines a and b (same angle and orientation) belong to one block."""
    if max(a.size, b.size) > LINE_SIZE_RATIO * min(a.size, b.size):
        return False
    size = min(a.size, b.size)
    if not a.vertical:
        gap = max(a.y, b.y) - min(a.y + a.h, b.y + b.h)
        overlap = min(a.x + a.w, b.x + b.w) - max(a.x, b.x)
        span = min(a.w, b.w)
    else:
        gap = max(a.x, b.x) - min(a.x + a.w, b.x + b.w)
        overlap = min(a.y + a.h, b.y + b.h) - max(a.y, b.y)
        span = min(a.h, b.h)
    return -0.3 * size < gap < LINE_GAP * size and overlap > LINE_OVERLAP * span


def _join_text(lines):
    out = ""
    for t in lines:
        if out and not (core._wide(out[-1]) or core._wide(t[0])) and not out.endswith("-"):
            out += " "
        out += t
    return out


def _between(a, b, others):
    """Whether another box sits in the gap between lines a and b (all framed alike)."""
    if not a.vertical:
        x0, x1 = max(a.x, b.x), min(a.x + a.w, b.x + b.w)
        y0, y1 = min(a.y + a.h, b.y + b.h), max(a.y, b.y)
    else:
        y0, y1 = max(a.y, b.y), min(a.y + a.h, b.y + b.h)
        x0, x1 = min(a.x + a.w, b.x + b.w), max(a.x, b.x)
    for c in others:
        if c is a or c is b:
            continue
        if c.x < x1 and c.x + c.w > x0 and c.y < y1 and c.y + c.h > y0:
            return True
    return False


def _first_word(b):
    """Width the first word of line b takes."""
    return b.w * len(b.text.split()[0]) / len(b.text)


def _paragraphs(lines, angle, everything):
    """A horizontal block's lines (in reading order, framed at angle) split where one ended on a
    hard break rather than wrapping: in left-aligned text, when the next line's first word would
    have fit in the room left at its end. That room is up to the right edge of all similar lines
    starting at the same left edge (the column; chat messages, lists). Only between lines in
    scripts with spaces: CJK layouts break lines by design, and English needs more room than
    CJK, which a block cut into lines leaves it without."""
    if lines[0].vertical or len(lines) < 2:
        return [lines], None
    size = float(np.median([b.size for b in lines]))
    left = float(np.median([b.x for b in lines]))
    column = [c for c in everything if not c.vertical and abs(c.angle - angle) <= SAME_ANGLE_DEG]
    for c in column:
        _frame(c, angle)
    mates = [
        c
        for c in column
        if abs(c.x - left) < PARAGRAPH_ALIGN * size and max(c.h, size) < LINE_SIZE_RATIO * min(c.h, size)
    ]
    right = max([c.x + c.w for c in mates] + [b.x + b.w for b in lines])
    column_size = float(np.median([c.h for c in mates])) if mates else size
    for c in column:
        _frame(c, c.angle)
    out = [[lines[0]]]
    for a, b in zip(lines, lines[1:]):
        aligned = abs(a.x - left) < PARAGRAPH_ALIGN * size and abs(b.x - left) < PARAGRAPH_ALIGN * size
        room = right - (a.x + a.w)
        spaced = not any(core._wide(c) for c in a.text + b.text)
        if aligned and spaced and room > _first_word(b) + PARAGRAPH_SPACE * size:
            out.append([])
        out[-1].append(b)
    return out, column_size if len(out) > 1 else None


def group(boxes, apart=frozenset()):
    """Merges lines into blocks, each in reading order, and orders the blocks. Lines don't join
    across each other, nor lines whose ids are in apart (text left as it is) with the rest."""
    parent = list(range(len(boxes)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(boxes):
        for j in range(i + 1, len(boxes)):
            b = boxes[j]
            if (
                a.vertical != b.vertical
                or abs(a.angle - b.angle) > SAME_ANGLE_DEG
                or (id(a) in apart) != (id(b) in apart)
            ):
                continue
            _frame(b, a.angle)
            ok = _joins(a, b)
            if ok:
                others = [c for c in boxes if abs(c.angle - a.angle) <= SAME_ANGLE_DEG]
                for c in others:
                    _frame(c, a.angle)
                ok = not _between(a, b, others)
                for c in others:
                    _frame(c, c.angle)
            _frame(b, b.angle)
            if ok:
                parent[find(j)] = find(i)
    groups = collections.defaultdict(list)
    for i in range(len(boxes)):
        groups[find(i)].append(boxes[i])
    blocks = []
    for members in groups.values():
        angle = float(np.median([b.angle for b in members]))
        for b in members:
            _frame(b, angle)
        vertical = members[0].vertical
        # Columns read right to left, lines top to bottom.
        members.sort(key=(lambda b: -(b.x + b.w)) if vertical else (lambda b: b.y))
        parts, column_size = _paragraphs(members, angle, boxes)
        for part in parts:
            blocks.append(Block(part, angle, vertical, _join_text([b.text for b in part]), column_size=column_size))
    # Framing a block's neighbours to measure it turned theirs back to their own angles.
    for bl in blocks:
        for b in bl.boxes:
            _frame(b, bl.angle)

    vertical_chars = sum(len(b.source) for b in blocks if b.vertical)
    right_to_left = vertical_chars > sum(len(b.source) for b in blocks) / 2
    tops = {id(bl): bl.bounds() for bl in blocks}
    blocks.sort(key=lambda bl: tops[id(bl)][1])
    # Blocks whose tops are within half a line of each other are one row, read across.
    rows, row = [], []
    for bl in blocks:
        r = tops[id(bl)]
        if row and r[1] - tops[id(row[0])][1] > 0.5 * min(b.size for b in row[0].boxes):
            rows.append(row)
            row = []
        row.append(bl)
    if row:
        rows.append(row)
    ordered = []
    for row in rows:
        row.sort(key=lambda bl: -(tops[id(bl)][0] + tops[id(bl)][2]) if right_to_left else tops[id(bl)][0])
        ordered += row
    return ordered


class ImageTranslator:
    """Translates the blocks of one image at a time on llama-server's image slot."""

    def __init__(self, cfg, endpoint):
        self.endpoint = endpoint
        self.tr = core.ListTranslator(cfg, endpoint, "image", cfg["image"]["system"], None)

    def _pick_slot(self):
        """The last slot, when the server has more than one; any otherwise."""
        try:
            status, body = self.endpoint.get("/props")
            n = json.loads(body).get("total_slots", 1) if status == 200 else 1
        except (OSError, ValueError, AttributeError):
            n = 1
        return n - 1 if n > 1 else -1

    def translate(self, texts, progress=None):
        progress = progress or Progress()
        progress.start("translating boxes", len(texts))
        with _translate_lock:
            if self.tr.slot is None:
                self.tr.slot = self.tr.tr.slot = self._pick_slot()
            return self.tr.translate(texts, progress.set)


def _mask(shape, quads):
    m = np.zeros(shape[:2], np.uint8)
    cv2.fillPoly(m, [np.round(q).astype(np.int32) for q in quads], 255)
    return m


def _grow(b, pad):
    """b's quad pushed out by pad pixels on every side."""
    c = b.quad.mean(0)
    out = []
    for p in b.quad:
        d = p - c
        n = np.hypot(*d)
        out.append(p + d / n * pad * math.sqrt(2) if n else p)
    return np.array(out, np.float32)


# For progress: the share of inpainting spent looking at each box (finding its glyphs), and the
# rough relative cost of inpainting one LaMa tile and one OpenCV region after that.
LOOK_SHARE, LAMA_TILE_COST, TELEA_COST = 40, 10, 1


def erase(cfg, rgba, blocks, lama, progress=None):
    """Paints out the blocks' text (and furigana) in place: flat surroundings are filled with their
    median colour, the rest inpainted. Sets each block's bg and ink colours. lama: _lama(cfg)."""
    progress = progress or Progress()
    progress.start("inpainting", 100)
    max_std = cfg["image"]["fill_max_std"]
    always_lama = lama is not None and cfg["image"]["inpaint"] == "lama"
    H, W = rgba.shape[:2]
    orig = rgba.copy()
    # Small text gets OpenCV's inpainting on its glyphs, which is fine for thin strokes; LaMa is
    # for large text, where there's real picture to make up.
    small, big = np.zeros((H, W), np.uint8), np.zeros((H, W), np.uint8)
    areas = [(bl, b, _grow(b, 2 + 0.12 * b.short), b in bl.ruby) for bl in blocks for b in (*bl.boxes, *bl.ruby)]
    all_text = _mask(rgba.shape, [q for _, _, q, _ in areas])
    colours = collections.defaultdict(lambda: ([], []))
    for i, (bl, b, q, ruby) in enumerate(areas):
        progress.set(LOOK_SHARE * i // len(areas))
        r = max(3, int(0.2 * b.short))
        x0, y0 = np.maximum(np.floor(q.min(0)).astype(int) - r - 1, 0)
        x1, y1 = np.minimum(np.ceil(q.max(0)).astype(int) + r + 2, (W, H))
        if x1 <= x0 or y1 <= y0:
            continue
        m = _mask((y1 - y0, x1 - x0), [q - (x0, y0)])
        inside = m > 0
        if not inside.any():
            continue
        ring = (cv2.dilate(m, np.ones((2 * r + 1, 2 * r + 1), np.uint8)) > 0) & (all_text[y0:y1, x0:x1] == 0)
        win = orig[y0:y1, x0:x1]
        px = win[inside][:, :3].astype(np.float32)
        if ring.sum() >= 8:
            ring_px = win[ring]
            bg = np.median(ring_px, 0)
            flat = ring_px[:, :3].std(0).max() <= max_std
        else:
            bg = np.median(win[inside], 0)
            flat = False
        texture = _texture(win[:, :, :3], ring) if not flat else 0.0
        if flat and not always_lama:
            rgba[y0:y1, x0:x1][inside] = bg.astype(np.uint8)
        else:
            busy = b.short >= LAMA_MIN_TEXT and texture > LAMA_MIN_TEXTURE
            to = big if lama is not None and (always_lama or busy) else small
            to[y0:y1, x0:x1] |= _ink_mask(win[:, :, :3], inside, b.short)
        if not ruby:
            bgs, inks = colours[id(bl)]
            bgs.append(bg)
            # The original ink: the pixels least like the background.
            d = np.abs(px - bg[:3]).sum(1)
            inks.append(np.median(px[d >= np.percentile(d, 85)], 0))
    for bl in blocks:
        bgs, inks = colours[id(bl)]
        if not bgs:
            continue
        bl.bg = tuple(int(v) for v in np.median(bgs, 0)[:3])
        ink = np.median(inks, 0)
        if np.abs(ink - bl.bg).sum() < 120:
            lum = 0.299 * bl.bg[0] + 0.587 * bl.bg[1] + 0.114 * bl.bg[2]
            ink = np.zeros(3) if lum > 128 else np.full(3, 255)
        bl.ink = tuple(int(v) for v in ink)
    jobs = _lama_jobs(big) if big.any() else []
    n, _, stats, _ = cv2.connectedComponentsWithStats(small)
    cost, spent = LAMA_TILE_COST * len(jobs) + TELEA_COST * (n - 1), 0

    def step(c):
        nonlocal spent
        spent += c
        progress.set(LOOK_SHARE + (100 - LOOK_SHARE) * spent // cost)

    progress.set(LOOK_SHARE)
    if jobs:
        _inpaint_lama(lama, rgba, big, jobs, lambda: step(LAMA_TILE_COST))
    for x, y, w, h, _ in stats[1:n]:
        _inpaint(rgba, small, x, y, w, h)
        step(TELEA_COST)


def _texture(rgb, ring):
    """How busy the surroundings are: median absolute Laplacian of the ring's pixels. Unlike
    their colour spread, a few flat areas meeting there (a bar on a background) stay low."""
    if not ring.any():
        return np.inf
    lap = cv2.Laplacian(cv2.cvtColor(np.ascontiguousarray(rgb), cv2.COLOR_RGB2GRAY), cv2.CV_32F)
    return float(np.median(np.abs(lap[ring])))


def _ink_mask(rgb, inside, size):
    """The text's own pixels (fill, outline, glow) within a box on a busy background, as a 0/255
    mask the shape of inside: colours common in the box but rare along its padded edge, which is
    background. The whole box when that doesn't single anything out."""
    full = inside.astype(np.uint8) * 255
    band = max(2, int(0.08 * size))
    edge = inside & (cv2.erode(full, np.ones((2 * band + 1, 2 * band + 1), np.uint8)) == 0)
    inner = inside & ~edge
    if edge.sum() < 16 or inner.sum() < 16:
        return full
    px = rgb[inside].astype(np.float32)
    sample = px[:: max(1, len(px) // 4000)]
    k = min(INK_CLUSTERS, len(sample))
    _, _, centers = cv2.kmeans(
        sample, k, None, (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0), 2, cv2.KMEANS_PP_CENTERS
    )
    labels = np.full(inside.shape, -1, np.int32)
    labels[inside] = np.argmin(((px[:, None, :] - centers[None]) ** 2).sum(2), 1)
    on_edge = np.bincount(labels[edge], minlength=k) / edge.sum()
    within = np.bincount(labels[inner], minlength=k) / inner.sum()
    ink = [c for c in range(k) if within[c] > 0.03 and on_edge[c] < 0.35 * within[c]]
    if not ink:
        return full
    m = np.isin(labels, ink).astype(np.uint8) * 255
    # Whatever the ink encloses is glyph too: white fill inside a dark outline, whose colour
    # also runs along the edge.
    n, parts = cv2.connectedComponents(((m == 0) & inside).astype(np.uint8), connectivity=4)
    outside = np.unique(parts[edge])
    m[(parts > 0) & ~np.isin(parts, outside)] = 255
    # Out to the glow or outline around the strokes, which shares its colour with the background.
    grow = max(2, int(0.15 * size))
    m = cv2.dilate(m, np.ones((2 * grow + 1, 2 * grow + 1), np.uint8)) & full
    return full if m.sum() > 0.8 * full.sum() else m


_lama_lock = threading.Lock()
_lama_session = None
LAMA_SIZE = 512
# Boxes at least this many pixels across their text go to LaMa (with inpaint = "auto").
LAMA_MIN_TEXT = 64
# ...on surroundings with more texture than this (median |Laplacian|): on flat areas and
# gradients OpenCV's is as good, and LaMa, among a lot of other text, tends to draw glyph-like
# scribbles.
LAMA_MIN_TEXTURE = 2.5
INK_CLUSTERS = 4
# Smaller crops lack context and waste LaMa's fixed 512×512 run.
LAMA_MIN_TILE = 256
# Larger crops are scaled down further for LaMa than backgrounds stand well.
LAMA_MAX_TILE = 1024


def release():
    """Drops the OCR engines and LaMa, which otherwise keep their models and onnxruntime's buffers
    (a GB or more after a few images) until sublay quits."""
    global _lama_session
    with _ocr_lock:
        _ocr.clear()
    with _lama_lock:
        _lama_session = None


def _lama(cfg):
    """The LaMa session, or None when [image] inpaint is "fill", or is "auto" and the model
    can't be downloaded."""
    im = cfg["image"]
    if im["inpaint"] == "fill" or "lama" not in im["models"]:
        return None
    try:
        path = fetch.model(im["models"]["lama"], "lama")
    except SystemExit as e:
        if im["inpaint"] == "lama":
            raise
        log(f"{e.code}; erasing without LaMa")
        return None
    global _lama_session
    with _lama_lock:
        if _lama_session is None:
            import onnxruntime as ort

            _lama_session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    return _lama_session


def _tiles(x, y, w, h, W, H):
    """Square LaMa crops covering the rect (x, y, w, h) with context around it, laid along its long
    side, each as (crop rect, core rect): only the core, which has context all round, is used.
    Squares, so the text's surroundings aren't squashed going to LaMa's 512×512."""
    short, long_ = min(w, h), max(w, h)
    margin = max(16, short // 2)
    # As long as the text allows, up to LAMA_MAX_TILE: every tile costs a full LaMa run.
    side = max(LAMA_MIN_TILE, short + 2 * margin, min(LAMA_MAX_TILE, long_ + 2 * margin))
    margin = min(margin, side // 4)
    step = side - 2 * margin
    horizontal = w >= h
    length = long_
    n = max(1, math.ceil(length / step))
    out = []
    for i in range(n):
        a = i * step
        b = length if i == n - 1 else a + step
        core = (x + a, y, b - a, h) if horizontal else (x, y + a, w, b - a)
        s = max(side, core[2] + 2 * margin, core[3] + 2 * margin)
        cx, cy = core[0] + core[2] / 2, core[1] + core[3] / 2
        x0 = int(min(max(cx - s / 2, 0), max(W - s, 0)))
        y0 = int(min(max(cy - s / 2, 0), max(H - s, 0)))
        out.append(((x0, y0, min(int(s), W - x0), min(int(s), H - y0)), core))
    return out


def _lama_jobs(hard):
    """(crop, core) rectangles to inpaint hard's masked areas with LaMa in. Areas near each other
    share their crops, so one area's hole is never another's context."""
    H, W = hard.shape
    n, _, stats, _ = cv2.connectedComponentsWithStats(hard)
    if n <= 1:
        return []
    short = int(np.median([min(w, h) for _, _, w, h, _ in stats[1:n]]))
    # Lines of one block, and blocks closer than a line, go to LaMa together.
    near = max(16, short)
    n, labels = cv2.connectedComponents(cv2.dilate(hard, np.ones((2 * near + 1, 2 * near + 1), np.uint8)))
    jobs = []
    for i in range(1, n):
        ys, xs = np.nonzero((labels == i) & (hard > 0))
        if len(xs):
            x, y = int(xs.min()), int(ys.min())
            jobs += _tiles(x, y, int(xs.max()) - x + 1, int(ys.max()) - y + 1, W, H)
    return jobs


def _inpaint_lama(session, rgba, hard, jobs, step):
    """Inpaints the masked areas with LaMa, tile by tile (see _lama_jobs); step() after each."""
    src = rgba[:, :, :3].copy()
    for (x0, y0, cw, ch), (kx, ky, kw, kh) in jobs:
        crop = src[y0 : y0 + ch, x0 : x0 + cw]
        mask = hard[y0 : y0 + ch, x0 : x0 + cw]
        if not mask.any():
            step()
            continue
        img = cv2.resize(
            crop, (LAMA_SIZE, LAMA_SIZE), interpolation=cv2.INTER_AREA if cw > LAMA_SIZE else cv2.INTER_CUBIC
        )
        msk = cv2.resize(mask, (LAMA_SIZE, LAMA_SIZE), interpolation=cv2.INTER_NEAREST)
        with _lama_lock:
            out = session.run(
                None,
                {
                    "image": (img.transpose(2, 0, 1)[None] / 255).astype(np.float32),
                    "mask": (msk[None, None] > 0).astype(np.float32),
                },
            )[0][0]
        out = np.clip(out.transpose(1, 2, 0), 0, 255).astype(np.uint8)
        out = cv2.resize(out, (cw, ch), interpolation=cv2.INTER_CUBIC)
        # Only the core's masked pixels: elsewhere in the crop the context was thinner.
        cx0, cy0 = max(kx - x0, 0), max(ky - y0, 0)
        cx1, cy1 = min(kx + kw - x0, cw), min(ky + kh - y0, ch)
        core_mask = mask[cy0:cy1, cx0:cx1] > 0
        rgba[y0 + cy0 : y0 + cy1, x0 + cx0 : x0 + cx1, :3][core_mask] = out[cy0:cy1, cx0:cx1][core_mask]
        step()
    dlog(f"LaMa: {len(jobs)} tiles")


def _inpaint(rgba, hard, x, y, w, h):
    """Inpaints one masked region. Telea's cost grows with the mask's thickness, and what it fills in
    is smooth anyway, so thick regions are done scaled down."""
    H, W = hard.shape
    pad = max(8, min(w, h) // 4)
    x0, y0, x1, y1 = max(x - pad, 0), max(y - pad, 0), min(x + w + pad, W), min(y + h + pad, H)
    win, mask = rgba[y0:y1, x0:x1, :3], hard[y0:y1, x0:x1]
    scale = min(1.0, INPAINT_THICKNESS / min(w, h))
    if scale < 1:
        size = (max(1, round((x1 - x0) * scale)), max(1, round((y1 - y0) * scale)))
        small = cv2.inpaint(
            cv2.resize(win, size, interpolation=cv2.INTER_AREA),
            cv2.resize(mask, size, interpolation=cv2.INTER_NEAREST),
            3,
            cv2.INPAINT_TELEA,
        )
        filled = cv2.resize(small, (x1 - x0, y1 - y0), interpolation=cv2.INTER_LINEAR)
    else:
        filled = cv2.inpaint(np.ascontiguousarray(win), mask, 3, cv2.INPAINT_TELEA)
    win[mask > 0] = filled[mask > 0]


_qt_app = None


def ensure_qt():
    """Fonts need a QGuiApplication; without one (standalone, no window) an offscreen one."""
    global _qt_app
    if QtGui.QGuiApplication.instance() is None:
        import os

        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        _qt_app = QtGui.QGuiApplication([])


def _layout(font, text, w, flags):
    """Height and width the text takes wrapped at width w."""
    r = QtGui.QFontMetricsF(font).boundingRect(QtCore.QRectF(0, 0, w, 1e6), flags, text)
    return r.width(), r.height()


def _fit(font, text, w, h, max_px, flags, min_px=MIN_FONT_PX):
    """Largest pixel size (or None) at which text wraps into w×h."""
    lo, hi, best = min_px, max(min_px, int(max_px)), None
    while lo <= hi:
        mid = (lo + hi) // 2
        font.setPixelSize(mid)
        tw, th = _layout(font, text, w, flags)
        if tw <= w + 0.5 and th <= h + 0.5:
            best, lo = mid, mid + 1
        else:
            hi = mid - 1
    return best


def _wrapped(font, text, w, h, flags):
    """The lines drawText(QRectF(0, 0, w, h), flags, text) draws, laid out as Qt does: (text,
    QRectF of its ink's line box), the text with the spaces it wrapped at."""
    A = QtCore.Qt.AlignmentFlag
    layout = QtGui.QTextLayout(text, font)
    opt = QtGui.QTextOption()
    opt.setWrapMode(QtGui.QTextOption.WrapMode.WordWrap)
    layout.setTextOption(opt)
    leading = QtGui.QFontMetricsF(font).leading()
    layout.beginLayout()
    lines, height = [], -leading
    while (line := layout.createLine()).isValid():
        line.setLineWidth(w)
        height = math.ceil(height + leading)
        lines.append((line, height))
        height += line.height()
    layout.endLayout()
    dy = (h - height) / 2 if flags & A.AlignVCenter else 0
    out = []
    for line, y in lines:
        lw = line.naturalTextWidth()
        dx = (w - lw) / 2 if flags & A.AlignHCenter else w - lw if flags & A.AlignRight else 0
        out.append(
            (
                text[line.textStart() : line.textStart() + line.textLength()],
                QtCore.QRectF(dx, y + dy, lw, line.height()),
            )
        )
    return out


def _room(rect, others, W, H):
    """Free space (left, right, up, down) around an axis-aligned rect before other text or the
    image edge."""
    x, y, w, h = rect
    left, right, up, down = x, W - (x + w), y, H - (y + h)
    for ox, oy, ow, oh in others:
        if ox < x + w and ox + ow > x and oy < y + h and oy + oh > y:
            # Overlapping already: no growing towards it at all.
            dx, dy = ox + ow / 2 - (x + w / 2), oy + oh / 2 - (y + h / 2)
            if abs(dx) / w >= abs(dy) / h:
                left, right = (left, 0) if dx > 0 else (0, right)
            else:
                up, down = (up, 0) if dy > 0 else (0, down)
        elif oy < y + h and oy + oh > y:
            if ox + ow <= x:
                left = min(left, x - (ox + ow))
            else:
                right = min(right, ox - (x + w))
        elif ox < x + w and ox + ow > x:
            if oy + oh <= y:
                up = min(up, y - (oy + oh))
            else:
                down = min(down, oy - (y + h))
    return max(left, 0), max(right, 0), max(up, 0), max(down, 0)


def _unoverlap(rect, others, gap):
    """rect cut back to the middle of any overlap with others (less gap/2, so neighbours' text
    doesn't run together), on the side it overlaps most."""
    x, y, w, h = rect
    for ox, oy, ow, oh in others:
        ix = min(x + w, ox + ow) - max(x, ox)
        iy = min(y + h, oy + oh) - max(y, oy)
        if ix <= 0 or iy <= 0 or (ix >= w and iy >= h):
            continue
        # Cut across the thinner overlap: side by side → x, stacked → y.
        if ix / w <= iy / h:
            cut = min(ix / 2 + gap / 2, w / 2)
            if ox > x:
                w -= cut
            else:
                x, w = x + cut, w - cut
        else:
            cut = min(iy / 2 + gap / 2, h / 2)
            if oy > y:
                h -= cut
            else:
                y, h = y + cut, h - cut
    return x, y, w, h


def draw_font(cfg):
    """The font translations are drawn in, at no particular size."""
    im = cfg["image"]
    f = QtGui.QFont(im["font"] or cfg["overlay"]["font"])
    f.setWeight(QtGui.QFont.Weight.Bold if im["bold"] else QtGui.QFont.Weight.Normal)
    return f


def font_info(cfg):
    """{family, weight} of the font Qt really draws translations in, after any fallback."""
    info = QtGui.QFontInfo(draw_font(cfg))
    return {"family": info.family(), "weight": int(info.weight())}


def draw(cfg, img, blocks, others):
    """Draws each block's translation into its place on the QImage. others: [x, y, w, h] of all
    text in the image, which text that doesn't fit may grow up to but not into."""
    im = cfg["image"]
    W, H = img.width(), img.height()
    p = QtGui.QPainter(img)
    p.setRenderHints(QtGui.QPainter.RenderHint.Antialiasing | QtGui.QPainter.RenderHint.TextAntialiasing)
    A, T = QtCore.Qt.AlignmentFlag, QtCore.Qt.TextFlag
    turn_by = {"cw": 90, "ccw": -90}.get(im["vertical_rotation"], 0)
    for bl in blocks:
        if not bl.translation:
            continue
        size = bl.column_size or float(np.median([b.size for b in bl.boxes]))
        pad = 0.1 * size
        x, y, w, h = bl.frame_rect()
        x, y, w, h = x - pad, y - pad, w + 2 * pad, h + 2 * pad
        own = bl.bounds()
        rest = [o for o in others if o != own]
        if bl.angle == 0:
            x0, y0 = max(x, 0), max(y, 0)
            x, y, w, h = _unoverlap((x0, y0, min(x + w, W) - x0, min(y + h, H) - y0), rest, 0.3 * size)
        if w < 2 or h < 2:
            continue
        turn = turn_by if bl.vertical else 0
        align = A.AlignLeft if bl.column_size else A.AlignHCenter
        if not bl.vertical and len(bl.boxes) > 1 and not bl.column_size:
            lefts = [b.x for b in bl.boxes]
            rights = [b.x + b.w for b in bl.boxes]
            if np.std(lefts) < 0.25 * size < np.std(rights):
                align = A.AlignLeft
        flags = int(align | A.AlignVCenter) | int(T.TextWordWrap)
        f = draw_font(cfg)
        max_px = size * 0.85

        def fit(w, h, min_px=MIN_FONT_PX):
            return _fit(f, bl.translation, *((h, w) if turn else (w, h)), max_px, flags, min_px)  # noqa: B023

        px = fit(w, h)
        if px is None and bl.angle == 0:
            # Grow into the free space around it, along the text first, by up to its own size.
            left, right, up, down = _room((x, y, w, h), rest, W, H)
            along_x = not (bl.vertical and turn)
            for grow_x in (along_x, not along_x):
                if px is not None:
                    break
                if grow_x:
                    d = min(left, right, w / 2)
                    x, w = x - d, w + 2 * d
                else:
                    d = min(up, down, h / 2)
                    y, h = y - d, h + 2 * d
                px = fit(w, h)
        if px is None:
            px = fit(w, h, 6) or 6
        f.setPixelSize(px)
        cx, cy = _rot(x + w / 2, y + h / 2, bl.angle)
        if turn:
            w, h = h, w
        p.save()
        p.translate(cx, cy)
        p.rotate(bl.angle + turn)
        rect = QtCore.QRectF(-w / 2, -h / 2, w, h)
        p.setFont(f)
        ink = QtGui.QColor(*bl.ink) if bl.ink else QtGui.QColor("black")
        bg = QtGui.QColor(*bl.bg) if bl.bg else QtGui.QColor("white")
        o = max(1.0, px / 12)
        p.setPen(bg)
        for dx, dy in ((-o, 0), (o, 0), (0, -o), (0, o), (-o, -o), (o, o), (-o, o), (o, -o)):
            p.drawText(rect.translated(dx, dy), flags, bl.translation)
        p.setPen(ink)
        p.drawText(rect, flags, bl.translation)
        p.restore()
        place = QtGui.QTransform().translate(cx, cy).rotate(bl.angle + turn).translate(-w / 2, -h / 2)
        bl.drawn = []
        for text, r in _wrapped(f, bl.translation, w, h, flags):
            corners = [place.map(c) for c in (r.topLeft(), r.topRight(), r.bottomRight(), r.bottomLeft())]
            bl.drawn.append({"quad": [[round(c.x(), 1), round(c.y(), 1)] for c in corners], "text": text, "size": px})
    p.end()


def load(data):
    """Image bytes (any format Pillow reads) as an RGBA array, EXIF orientation applied."""
    with Image.open(io.BytesIO(data)) as im:
        im.seek(0)
        return np.array(ImageOps.exif_transpose(im).convert("RGBA"))


def check(data):
    """Raises Image.UnidentifiedImageError unless data is an image Pillow can read."""
    try:
        with Image.open(io.BytesIO(data)) as im:
            im.verify()
    except (OSError, SyntaxError, ValueError) as e:
        raise Image.UnidentifiedImageError(str(e)) from e


def qimage(data):
    """Image bytes as a QImage, decoded like translate_image does."""
    rgba = load(data)
    h, w = rgba.shape[:2]
    return QtGui.QImage(rgba.data, w, h, 4 * w, QtGui.QImage.Format.Format_RGBA8888).copy()


def translate_image(data, cfg, endpoint, progress=None):
    """Image bytes -> Result with the translated image as PNG. Needs a QGuiApplication. progress:
    a Progress to keep up to date."""
    progress = progress or Progress()
    # Downloaded before any stage begins, so the percentage and time left run uninterrupted.
    ocr_models = _model_path(cfg, cfg["image"]["ocr_det"]), _model_path(cfg, cfg["image"]["ocr_rec"])
    lama = _lama(cfg)
    t0 = time.time()
    rgba = load(data)
    h, w = rgba.shape[:2]
    # Transparent areas read as white, as most viewers show them.
    a = rgba[:, :, 3:4].astype(np.float32) / 255
    rgb = (rgba[:, :, :3] * a + 255 * (1 - a)).astype(np.uint8)
    boxes = ocr(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), ocr_models, progress)
    t_ocr = time.time() - t0
    im = cfg["image"]
    skip = set(cfg["translate"]["skip_languages"])
    kept = [b for b in boxes if b.score >= im["min_score"]]
    for b in boxes:
        if b.score < im["min_score"]:
            dlog(f"low score {b.score:.2f} {b.text!r}")
    furi = _furigana(kept)
    boxes_kept = kept
    kept = [b for i, b in enumerate(kept) if i not in furi]
    english = core.reads_english([b.text for b in kept if not core.wants_translation(b.text, skip)])
    wanted = {id(b) for b in kept if core.wants_translation(b.text, skip, english)}
    # Text left as it is is grouped too, apart from the rest, so it can be selected in place.
    everything = group(kept, frozenset(id(b) for b in kept if id(b) not in wanted))
    blocks = [bl for bl in everything if id(bl.boxes[0]) in wanted]
    translating = {id(bl) for bl in blocks}
    owner = {id(b): bl for bl in blocks for b in bl.boxes}
    for i, base in furi.items():
        if bl := owner.get(id(base)):
            bl.ruby.append(boxes_kept[i])
    for bl in everything:
        if id(bl) in translating:
            dlog(f"block {'V' if bl.vertical else 'H'} {bl.angle:+.0f}° {bl.bounds()} {bl.source!r}")
        else:
            bl.translation = None
    if blocks:
        tr = ImageTranslator(cfg, endpoint)
        for bl, out in zip(blocks, tr.translate([bl.source for bl in blocks], progress)):
            # Already English (sent along when the image's plain-ASCII text didn't read as
            # English): left as it is.
            bl.translation = None if out and core.same_text(out, bl.source) else out
            log(f"  {bl.source} -> {out}{' (unchanged)' if bl.translation is None else ''}")
    t_tr = time.time() - t0 - t_ocr
    todo = [bl for bl in blocks if bl.translation]
    erase(cfg, rgba, todo, lama, progress)
    qimg = QtGui.QImage(rgba.data, w, h, 4 * w, QtGui.QImage.Format.Format_RGBA8888).copy()
    left = [b for bl in everything if id(bl) not in translating for b in bl.boxes]
    draw(cfg, qimg, todo, [bl.bounds() for bl in blocks] + [_bounds([b.quad]) for b in left])
    buf = QtCore.QBuffer()
    buf.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
    qimg.save(buf, "PNG")
    log(
        f"image {w}×{h}: {len(boxes)} boxes, {len(blocks)} blocks; OCR {t_ocr:.1f}s, "
        f"translation {t_tr:.1f}s, total {time.time() - t0:.1f}s"
    )
    return Result(
        bytes(buf.data()),
        w,
        h,
        [
            {
                "box": bl.bounds(),
                "quads": [b.quad.round(1).tolist() for b in bl.boxes],
                "vertical": bl.vertical,
                "source": bl.source,
                "translation": bl.translation,
                "lines": bl.lines(),
                "drawn": bl.drawn,
            }
            for bl in everything
        ],
        font_info(cfg),
    )
