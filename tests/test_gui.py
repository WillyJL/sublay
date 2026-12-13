"""Result windows' selectable text, the models window, and the tray's settings."""

import tomllib
from types import SimpleNamespace
from typing import Any

import pytest
from PyQt6 import QtCore, QtGui, QtTest, QtWidgets

from sublay import config, desktop, fetch, gui, image

P = QtCore.QPointF
Qt = QtCore.Qt
# PyQt's stubs declare QTest's static functions as methods.
QTest: Any = QtTest.QTest

BLOCKS = [
    [
        {"quad": [[0, 0], [100, 0], [100, 10], [0, 10]], "text": "hello world "},
        {"quad": [[0, 12], [50, 12], [50, 22], [0, 22]], "text": "again"},
    ],
    [{"quad": [[200, 0], [200, 100], [190, 100], [190, 0]], "text": "縦書き"}],
]


def test_text_layer_selection(qapp):
    layer = gui.TextLayer(BLOCKS)
    assert layer.text(*layer.everything()) == "hello world again\n縦書き"
    a, b = layer.position(P(30, 5)), layer.position(P(195, 60))
    assert a[0] == 0 and b == (2, 2)
    assert layer.text(b, a) == layer.text(a, b)
    assert layer.text(a, b).endswith("world again\n縦書")
    assert layer.line_at(P(195, 50)) == 2 and layer.line_at(P(150, 50)) is None
    # Outside every line: the nearest one's nearest end.
    assert layer.position(P(-50, 5)) == (0, 0)
    polys = layer.highlight((0, 0), (0, 5))
    assert len(polys) == 1 and polys[0].boundingRect().left() == 0 and polys[0].boundingRect().right() < 100


def test_text_layer_words(qapp):
    layer = gui.TextLayer(BLOCKS + [[{"quad": [[0, 50], [120, 50], [120, 60], [0, 60]], "text": "東京へ行きます"}]])
    assert layer.word(P(80, 5)) == ((0, 6), (0, 11))
    a, b = layer.word(P(10, 5))
    assert layer.text(a, b) == "hello"
    # Past the end of a line: its last word, not the space that joins it to the next.
    assert layer.text(*layer.word(P(99, 5))) == "world"
    a, b = layer.word(P(5, 55))
    assert a == (3, 0) and 0 < b[1] < 7


def result(translated):
    return image.Result(
        b"",
        300,
        120,
        [
            {
                "box": [0, 0, 100, 22],
                "quads": [l["quad"] for l in BLOCKS[0]],
                "vertical": False,
                "source": "hello world again",
                "translation": "Bonjour" if translated else None,
                "lines": BLOCKS[0],
                "drawn": [{"quad": [[0, 0], [60, 0], [60, 20], [0, 20]], "text": "Bonjour"}],
            },
            {
                "box": [190, 0, 10, 100],
                "quads": [l["quad"] for l in BLOCKS[1]],
                "vertical": True,
                "source": "縦書き",
                "translation": None,
                "lines": BLOCKS[1],
                "drawn": [],
            },
        ],
    )


def test_result_window_selects_like_text(qapp):
    original = image.QtGui.QImage(300, 120, image.QtGui.QImage.Format.Format_RGBA8888)
    w = gui.ResultWindow(original, "test")
    w.resize(300, 120)
    w.set_result(result(True))
    # No PNG to decode here: stand in the original for the translated image.
    w.translated = original.copy()
    w._relayer()
    assert [l.text for l in w.layer.lines] == ["Bonjour", "縦書き"]
    QTest.mousePress(w, Qt.MouseButton.LeftButton, pos=QtCore.QPoint(2, 5))
    QTest.mouseMove(w, QtCore.QPoint(195, 99))
    QTest.mouseRelease(w, Qt.MouseButton.LeftButton, pos=QtCore.QPoint(195, 99))
    assert w._selected() == "Bonjour\n縦書き"
    # A click deselects, and doesn't toggle the original.
    QTest.mouseClick(w, Qt.MouseButton.LeftButton, pos=QtCore.QPoint(150, 60))
    assert not w.show_original and w.anchor is None
    QTest.keyClick(w, Qt.Key.Key_Space)
    assert w.show_original
    assert [l.text for l in w.layer.lines] == ["hello world ", "again", "縦書き"]
    # Double-click a word (Qt sends press, release, double click, release), then drag on by
    # whole words before letting go.
    at = QtCore.QPoint(80, 5)
    QTest.mouseClick(w, Qt.MouseButton.LeftButton, pos=at)
    QTest.mouseDClick(w, Qt.MouseButton.LeftButton, pos=at)
    assert w._selected() == "world"
    QTest.mouseMove(w, QtCore.QPoint(20, 17))
    QTest.mouseRelease(w, Qt.MouseButton.LeftButton, pos=QtCore.QPoint(20, 17))
    assert w._selected() == "world again"
    w.close()


def test_result_window_nothing_translated(qapp):
    w = gui.ResultWindow(image.QtGui.QImage(300, 120, image.QtGui.QImage.Format.Format_RGBA8888), "test")
    w.set_result(result(False))
    assert w.message == "nothing to translate" and w.translated is None
    w._select_all()
    assert w._selected() == "hello world again\n縦書き"
    w.close()


def test_models_window(qapp, monkeypatch):
    models = gui.config.load()["stt"]["models"]
    vad, stt = fetch.path(models["silero"]), fetch.path(models["qwen3asr"])
    fetch.MODELS.mkdir(parents=True)
    vad.write_bytes(b"x" * 3_000_000)
    stt.write_bytes(b"x" * 2_000_000)
    (fetch.MODELS / "mystery.bin").write_bytes(b"x" * 5000)
    w = gui.ModelsWindow()

    def item(i, j=None):
        it = w.tree.topLevelItem(i)
        if it is not None and j is not None:
            it = it.child(j)
        assert it is not None
        return it

    def sections():
        return [
            (item(i).text(0), [[item(i, j).text(c) for c in range(3)] for j in range(item(i).childCount())])
            for i in range(w.tree.topLevelItemCount())
        ]

    got = sections()
    assert [name for name, _ in got] == [
        "Speech-to-text: 1 file, 2.0 MB",
        "Voice detection: 1 file, 3.0 MB",
        "Other files: 1 file, 5 kB",
    ]
    assert got[1][1] == [["silero", "3.0 MB", "All profiles"]]
    assert got[0][1][0][2] == "Default, jpn, zho"
    assert got[2][1] == [["mystery.bin", "5 kB", ""]]
    # Sections keep their order whichever way a column sorts.
    w.tree.sortItems(0, Qt.SortOrder.DescendingOrder)
    assert [name for name, _ in sections()] == [name for name, _ in got]
    item(0).setSelected(True)
    assert not w.delete.isEnabled()
    item(1, 0).setSelected(True)
    assert w.delete.isEnabled()
    asked = []
    monkeypatch.setattr(
        QtWidgets.QMessageBox, "question", lambda *a: asked.append(a[2]) or QtWidgets.QMessageBox.StandardButton.Yes
    )
    w._delete()
    assert not vad.exists() and stt.exists() and "downloaded again when next needed" in asked[0]
    assert [name for name, _ in sections()] == ["Speech-to-text: 1 file, 2.0 MB", "Other files: 1 file, 5 kB"]
    w.close()


def test_model_menu_notes_missing_models(qapp, monkeypatch):
    from types import SimpleNamespace

    from sublay import service

    cfg = gui.config.load()
    fetch.MODELS.mkdir(parents=True)
    fetch.path(cfg["stt"]["models"]["qwen3asr"]).write_bytes(b"")
    missing = service._missing_models(cfg)
    assert "qwen3asr" not in missing["stt"] and "whisper" in missing["stt"]
    assert cfg["translate"]["model"] in missing["translator"]
    cfg["translate"]["server"]["url"] = "http://gpu:8080"
    assert service._missing_models(cfg)["translator"] == []

    opts = {
        "stt": "whisper",
        "set": [],
        "default": {"stt": "whisper"},
        "stt_models": ["qwen3asr", "whisper"],
        "missing": {"stt": ["whisper"]},
    }
    tray: Any = SimpleNamespace(svc=SimpleNamespace(options=lambda: opts))
    tray._fill_choices = lambda *a: gui.Tray._fill_choices(tray, *a)
    menu = QtWidgets.QMenu()
    gui.Tray._fill_models(tray, menu, "stt", "stt_models")
    assert [a.text() for a in menu.actions() if not a.isSeparator()] == [
        "Profile's default (whisper, will be downloaded)",
        "qwen3asr",
        "whisper (will be downloaded)",
    ]


def test_edit_config_links_the_defaults(qapp, user_dir, monkeypatch):
    opened = []
    monkeypatch.setattr(QtGui.QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()) or True)
    tray: Any = SimpleNamespace(_warn=pytest.fail)
    gui.Tray._edit_config(tray)
    path = user_dir / "config.toml"
    assert opened == [str(path)]
    assert config.DEFAULTS_URL in path.read_text()
    assert tomllib.loads(path.read_text()) == {}


def test_desktop_toggle_follows_a_system_entry(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(desktop, "APPLICATIONS", tmp_path / "user")
    monkeypatch.setattr(desktop, "AUTOSTART", tmp_path / "autostart")
    monkeypatch.setenv("XDG_DATA_DIRS", str(tmp_path / "system"))
    menu = QtWidgets.QMenu()
    tray: Any = SimpleNamespace(desktop_action=menu.addAction("desktop"), autostart_action=menu.addAction("auto"))
    for a in (tray.desktop_action, tray.autostart_action):
        a.setCheckable(True)
    gui.Tray._refresh_settings(tray)
    assert tray.desktop_action.isEnabled() and not tray.desktop_action.isChecked()
    entry = tmp_path / "system" / "applications" / desktop.NAME
    entry.parent.mkdir(parents=True)
    entry.write_text("[Desktop Entry]\n")
    gui.Tray._refresh_settings(tray)
    assert not tray.desktop_action.isEnabled() and tray.desktop_action.isChecked()
