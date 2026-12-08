from sublay import config, fetch


def test_size_text():
    assert fetch.size_text(5_000) == "5 kB"
    assert fetch.size_text(12_345_678) == "12.3 MB"
    assert fetch.size_text(456_000_000) == "456 MB"
    assert fetch.size_text(1_230_000_000) == "1.23 GB"


def test_used():
    cfg = config.load()
    cfg["image"]["inpaint"] = "auto"
    vad, stt, tr = cfg["vad"]["model"], cfg["stt"]["model"], cfg["translate"]["model"]
    det, rec = cfg["image"]["ocr_det"], cfg["image"]["ocr_rec"]
    assert fetch.used(cfg) == [vad, stt, tr, det, rec, "lama"]
    cfg["image"]["inpaint"] = "fill"
    cfg["translate"]["server"]["url"] = "http://gpu:8080"
    assert fetch.used(cfg) == [vad, stt, det, rec]


def test_model_users_and_keys(user_dir):
    (user_dir / "profiles" / "mine.toml").write_text(
        '[translate]\nmodel = "mt"\n[translate.models.mt]\nfile = "sub/mt.gguf"\nstyle = "chat"\n'
    )
    users = fetch.model_users()
    assert ("mine", "mt") in users[fetch.MODELS / "sub" / "mt.gguf"]
    gemma = users[fetch.path(config.load()["translate"]["models"]["gemma"])]
    assert ("", "gemma") in gemma and ("mine", "gemma") not in gemma
    keys = fetch.model_keys()
    assert keys[fetch.MODELS / "sub" / "mt.gguf"] == ["mt"]
    # Known, but used by no profile.
    assert fetch.path(config.load()["stt"]["models"]["cohere"]) not in users


def test_installed(user_dir):
    assert fetch.installed() == []
    (fetch.MODELS / "sub").mkdir(parents=True)
    (fetch.MODELS / "sub" / "a.gguf").write_bytes(b"12345")
    (fetch.MODELS / "b.onnx.part").write_bytes(b"1")
    assert fetch.installed() == [(fetch.MODELS / "b.onnx.part", 1), (fetch.MODELS / "sub" / "a.gguf", 5)]


def test_model_is_there(user_dir):
    m = {"file": "x.gguf"}
    fetch.MODELS.mkdir(parents=True)
    (fetch.MODELS / "x.gguf").write_bytes(b"")
    assert fetch.model(m, "x") == fetch.MODELS / "x.gguf"


def test_model_without_url(user_dir):
    import pytest

    with pytest.raises(SystemExit, match="no url"):
        fetch.model({"file": "gone.gguf"}, "gone")


def test_model_kinds():
    cfg = config.load()
    kinds = fetch.model_kinds()
    assert kinds[fetch.path(cfg["stt"]["models"][cfg["vad"]["model"]])] == "vad"
    assert kinds[fetch.path(cfg["stt"]["models"][cfg["stt"]["model"]])] == "stt"
    assert kinds[fetch.path(cfg["translate"]["models"][cfg["translate"]["model"]])] == "translate"
    assert kinds[fetch.path(cfg["image"]["models"]["lama"])] == "image"
