"""Image text: measuring OCR boxes, grouping them into blocks, and laying out translations."""

from types import SimpleNamespace

import numpy as np
import pytest
from PyQt6 import QtGui

from sublay import config, image


def box(x, y, w, h, text):
    quad = np.array([[x, y], [x + w, y], [x + w, y + h], [x, y + h]], np.float32)
    return image._measure(quad, text)


def test_measure():
    b = box(10, 20, 200, 30, "hello")
    assert (b.angle, b.vertical) == (0.0, False)
    assert (b.x, b.y, b.w, b.h) == pytest.approx((10, 20, 200, 30))
    col = box(100, 0, 30, 200, "縦書き")
    assert col.vertical and col.size == pytest.approx(30)
    # A single tall glyph isn't a column.
    assert not box(0, 0, 30, 60, "I").vertical


def test_measure_turned():
    a = np.radians(20)
    c, s = np.cos(a), np.sin(a)
    quad = np.array([[0, 0], [200 * c, 200 * s], [200 * c - 30 * s, 200 * s + 30 * c], [-30 * s, 30 * c]], np.float32)
    b = image._measure(quad, "turned")
    assert b.angle == pytest.approx(20, abs=0.1)
    assert (b.w, b.h) == pytest.approx((200, 30), abs=0.1)


def test_group_lines_into_blocks():
    lines = [
        box(0, 0, 300, 20, "one two three four"),
        box(0, 26, 250, 20, "five six seven"),
        box(0, 200, 300, 20, "far away"),
    ]
    blocks = image.group(lines)
    assert [bl.source for bl in blocks] == ["one two three four five six seven", "far away"]


def test_group_keeps_apart():
    a, b = box(0, 0, 300, 20, "こんにちは世界"), box(0, 26, 250, 20, "hello world")
    assert len(image.group([a, b])) == 1
    blocks = image.group([a, b], frozenset({id(b)}))
    assert [bl.source for bl in blocks] == ["こんにちは世界", "hello world"]


def test_group_reads_columns_right_to_left():
    cols = [box(0, 0, 30, 200, "左の列"), box(40, 0, 30, 200, "右の列")]
    (bl,) = image.group(cols)
    assert bl.vertical and bl.source == "右の列左の列"


def test_paragraphs_at_hard_breaks():
    """A short left-aligned line followed by one whose first word would have fit ends a paragraph."""
    lines = [
        box(0, 0, 400, 20, "a long line that wraps over to"),
        box(0, 26, 100, 20, "the next."),
        box(0, 52, 380, 20, "Another paragraph starts here"),
    ]
    blocks = image.group(lines)
    assert [bl.source for bl in blocks] == ["a long line that wraps over to the next.", "Another paragraph starts here"]
    assert all(bl.column_size == pytest.approx(20) for bl in blocks)


def test_block_lines():
    (bl,) = image.group([box(0, 0, 300, 20, "one two"), box(0, 26, 250, 20, "three")])
    lines = bl.lines()
    assert [l["text"] for l in lines] == ["one two ", "three"]
    assert "".join(l["text"] for l in lines) == bl.source
    assert lines[0]["quad"] == [[0, 0], [300, 0], [300, 20], [0, 20]]
    (col,) = image.group([box(100, 0, 30, 200, "縦書き")])
    # The column reads downwards: its top is its right side.
    assert col.lines()[0]["quad"] == [[130, 0], [130, 200], [100, 200], [100, 0]]


def test_unoverlap_and_room():
    assert image._unoverlap((0, 0, 100, 20), [(90, 0, 100, 20)], 0) == (0, 0, 95, 20)
    assert image._room((100, 100, 50, 20), [(0, 100, 60, 20), (100, 300, 50, 20)], 1000, 1000) == (40, 850, 100, 180)


def test_tiles_cover_the_rect():
    W, H = 3000, 800
    tiles = image._tiles(100, 300, 2000, 60, W, H)
    covered = set()
    for (x0, y0, cw, ch), (kx, ky, kw, kh) in tiles:
        assert cw == ch or x0 + cw == W or y0 + ch == H
        assert x0 <= kx and kx + kw <= x0 + cw and y0 <= ky and ky + kh <= y0 + ch
        covered.update(range(int(kx), int(kx + kw)))
    assert set(range(100, 2100)) <= covered


def test_progress_text():
    p = image.Progress()
    p.start("translating boxes", 4)
    p.set(2)
    assert p.text().startswith("50%") and p.text().endswith("(translating boxes)")


def test_wrapped(qapp):
    font = QtGui.QFont("Noto Sans")
    font.setPixelSize(16)
    text = "a translation long enough to wrap over a few lines"
    flags = int(image.QtCore.Qt.AlignmentFlag.AlignHCenter | image.QtCore.Qt.AlignmentFlag.AlignVCenter)
    lines = image._wrapped(font, text, 150, 200, flags)
    assert len(lines) > 1
    assert "".join(t for t, _ in lines) == text
    for _, r in lines:
        assert r.left() >= -0.5 and r.right() <= 150.5
    # Centered vertically: as much room above as below.
    assert lines[0][1].top() == pytest.approx(200 - lines[-1][1].bottom(), abs=1)


def test_draw_reports_lines(qapp):
    cfg = config.load()
    img = QtGui.QImage(400, 200, QtGui.QImage.Format.Format_RGBA8888)
    img.fill(0xFFFFFFFF)
    (bl,) = image.group([box(50, 50, 300, 40, "元のテキスト")])
    bl.translation = "The text that was there"
    image.draw(cfg, img, [bl], [bl.bounds()])
    assert "".join(l["text"] for l in bl.drawn) == bl.translation
    for l in bl.drawn:
        assert image.MIN_FONT_PX <= l["size"] <= 40
        for x, y in l["quad"]:
            assert 0 <= x <= 400 and 0 <= y <= 200


def test_font_info(qapp):
    cfg = config.load()
    cfg["image"]["bold"] = True
    info = image.font_info(cfg)
    assert info["family"] and info["weight"] == 700


def test_recognizer_of_either_rapidocr():
    rec = object()
    lazy = SimpleNamespace(_load_rec_model=lambda: rec)
    eager = SimpleNamespace(text_rec=rec)
    assert image._recognizer(lazy) is rec and image._recognizer(eager) is rec


def test_release_drops_the_models(monkeypatch):
    monkeypatch.setattr(image, "_ocr", {("det", "rec"): object()})
    monkeypatch.setattr(image, "_lama_session", object())
    image.release()
    assert image._ocr == {} and image._lama_session is None
