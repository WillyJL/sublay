import pytest

from sublay import config


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_merge_tables_and_replace_values():
    base = {"a": {"b": 1, "c": [1, 2]}, "d": 1}
    config._merge(base, {"a": {"c": [3]}, "e": 2})
    assert base == {"a": {"b": 1, "c": [3]}, "d": 1, "e": 2}


def test_user_config_merges_over_own(user_dir):
    write(user_dir / "config.toml", "[overlay]\nhistory = 7\n")
    cfg = config.load()
    assert cfg["overlay"]["history"] == 7
    assert cfg["overlay"]["align"] == "left"


def test_profile_extends_chain(user_dir):
    write(user_dir / "profiles" / "base.toml", '[translate]\nmodel = "qwen"\n[overlay]\nhistory = 2\n')
    write(user_dir / "profiles" / "child.toml", 'extends = "base"\n[overlay]\nhistory = 5\n')
    cfg = config.load("child")
    assert cfg["translate"]["model"] == "qwen"
    assert cfg["overlay"]["history"] == 5
    assert "child" in config.profiles() and "jpn" in config.profiles()


def test_profile_extends_loop(user_dir):
    write(user_dir / "profiles" / "a.toml", 'extends = "b"\n')
    write(user_dir / "profiles" / "b.toml", 'extends = "a"\n')
    with pytest.raises(SystemExit, match="loop"):
        config.load("a")


def test_missing_profile(user_dir):
    with pytest.raises(SystemExit, match="no profile nope"):
        config.load("nope")


def test_bad_toml(user_dir):
    write(user_dir / "config.toml", "[overlay\n")
    with pytest.raises(SystemExit, match="config.toml"):
        config.load()


def test_apply_overrides():
    cfg = config.load()
    config.apply(
        cfg,
        {
            "stt": "whisper",
            "no_translate": True,
            "split": False,
            "stt_vocabulary": "a, b,,",
            "translate": True,
            "screen": 0,
            "align": "center",
        },
    )
    assert cfg["stt"]["model"] == "whisper"
    assert cfg["stt"]["vocabulary"] == ["a", "b"]
    assert cfg["audio"]["split_channels"] is False
    # The tray's options win over the command line's.
    assert cfg["translate"]["enabled"] is True
    assert cfg["overlay"]["screen"] == 0
    assert cfg["overlay"]["align"] == "center"


def test_state(user_dir):
    assert config.last_profile() is None
    config.save_last_profile("jpn")
    config.save_pace("burn", 0.25)
    assert config.last_profile() == "jpn"
    assert config.pace("burn", 1.0) == 0.25
    assert config.pace("embed", 1.0) == 1.0
    config.save_last_profile(None)
    assert config.last_profile() == ""
