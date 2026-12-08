"""Text handling around translation: what gets translated, and cleaning what comes back."""

import pytest

from sublay import config, core


@pytest.fixture
def cfg():
    return config.load()


def test_wants_translation():
    skip = {"en"}
    assert core.wants_translation("こんにちは", skip)
    assert not core.wants_translation("12:30 !!", skip)
    assert not core.wants_translation("Hello there", skip)
    assert core.wants_translation("Hello there", skip, ascii_is_english=False)
    assert core.wants_translation("Olá, tudo bem", skip)


def test_reads_english():
    assert core.reads_english(["I think that it is what you want to get, and we can do it with the rest of them"])
    assert not core.reads_english(["veio da ideia de fazer testes de penetracao e utilizacao de clonagem para testes"])
    # Too few words to tell.
    assert not core.reads_english(["the cat"])


def test_same_text():
    assert core.same_text("Hello, World!", "hello world")
    assert not core.same_text("Hello", "Hallo")


def test_collapse_and_bad_translation():
    assert core._collapse("トントントントントン", 2) == "トントン"
    assert core._collapse("abcabc", 0) == "abcabc"
    assert core.bad_translation("短い", "x" * 200)
    assert core.bad_translation("こんにちは", "**")
    assert not core.bad_translation("こんにちは", "Hello")


@pytest.mark.parametrize(
    "raw, clean",
    [
        ('"Hello there."', "Hello there."),
        ("「そうか」", "そうか"),
        ("It's 'fine', right", "It's 'fine', right"),
        ("Hello (laughs)", "Hello"),
        ("**Bold** move", "Bold move"),
        ("*Just a little longer.*", "Just a little longer."),
        ("*knock knock*", "*knock knock*"),
    ],
)
def test_translator_clean(cfg, raw, clean):
    tr = core.Translator(cfg, core.Endpoint("http://127.0.0.1:1"), core.Sink())
    assert tr._clean(raw) == clean


@pytest.mark.parametrize(
    "src, out, want",
    [
        ("こんにちは", "Hello (likely referring to Bob)", "Hello"),
        ("こんにちは", "Hi [a] (b)", "Hi"),
        ("【限定】セール", "[Limited] Sale (note)", "[Limited] Sale (note)"),
        ("（笑）", "(laughs)", "(laughs)"),
        ("ガタッ", "(clatter)", "(clatter)"),
        ("彼は", "He said (maybe) hi", "He said (maybe) hi"),
    ],
)
def test_unnote(src, out, want):
    assert core.ListTranslator._unnote(src, out) == want


def test_list_chunks():
    texts = ["a" * 400, "b" * 300, "c" * 100, "d" * 700]
    assert [len(c) for c in core.ListTranslator._chunks(texts)] == [1, 2, 1]


def test_list_translation_parsing(cfg, monkeypatch):
    """A numbered reply, with a wrapped item, a note after a blank line, and an aside."""
    replies = iter(["1. First line\ncontinued\n2. Second (likely referring to X)\n\nNote: none of this"])
    monkeypatch.setattr(core, "chat", lambda *a, **k: next(replies))
    tr = core.ListTranslator(cfg, core.Endpoint("http://127.0.0.1:1"), "image", "system", None)
    done = []
    assert tr.translate(["一行目", "二行目"], done.append) == ["First line continued", "Second"]
    assert done[-1] == 2


def test_list_translation_one_by_one(cfg, monkeypatch):
    """A list that doesn't come back whole goes item by item."""
    replies = iter(["1. Only one", "One", "1. Two"])
    monkeypatch.setattr(core, "chat", lambda *a, **k: next(replies))
    tr = core.ListTranslator(cfg, core.Endpoint("http://127.0.0.1:1"), "image", "system", None)
    assert tr.translate(["一", "二"]) == ["One", "Two"]
