"""A damaged data file is kept, and never looks like a fresh install."""
import json

import pytest

from services import damaged_files as df


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUROS_HOME", str(tmp_path))
    return tmp_path


@pytest.mark.parametrize("raw", ['{"a": 1', "", "[]", "null"])
def test_damaged_file_is_kept_whole_and_blocks_until_someone_decides(home, raw):
    path = home / "runs.json"
    path.write_text(raw)
    with pytest.raises(df.DamagedFileError) as first:
        df.load_json(path, {})
    kept = first.value.notice["kept_at"]
    assert open(kept).read() == raw
    assert "Start fresh" in str(first.value)
    # The file is gone now, but that must not look like a new install.
    assert not path.exists()
    with pytest.raises(df.DamagedFileError):
        df.load_json(path, {})
    assert [n["file"] for n in df.list_damaged()] == ["runs.json"]

    assert df.start_fresh("runs.json") is True
    assert df.load_json(path, {}) == {}
    assert open(kept).read() == raw
    assert df.list_damaged() == [] and df.start_fresh("runs.json") is False


def test_putting_a_good_copy_back_clears_the_notice(home):
    path = home / "runs.json"
    path.write_text("{bad")
    with pytest.raises(df.DamagedFileError):
        df.load_json(path, {})
    path.write_text(json.dumps({"a": 1}))
    assert df.load_json(path, {}) == {"a": 1}
    assert df.list_damaged() == []


def test_records_that_start_nothing_keep_working_but_stay_flagged(home):
    path = home / "spec_receipts" / "S001.json"
    path.parent.mkdir()
    path.write_text("{bad")
    assert df.load_json(path, {}, keep_going=True) == {}
    path.write_text("{}")
    assert df.load_json(path, {}, keep_going=True) == {}
    assert df.damage_notice(path)["file"] == "S001.json"
    assert [n["file"] for n in df.list_damaged()] == ["S001.json"]


def test_missing_file_is_just_new(home):
    assert df.load_json(home / "new.json", []) == []
    assert df.damage_notice(home / "new.json") is None


def test_a_crash_while_setting_a_file_aside_still_leaves_a_notice(home, monkeypatch):
    path = home / "runs.json"
    path.write_text("{bad")
    move = df.quarantine_corrupt_file

    def crash(p):
        move(p)
        raise KeyboardInterrupt

    monkeypatch.setattr(df, "quarantine_corrupt_file", crash)
    with pytest.raises(KeyboardInterrupt):
        df.load_json(path, {})
    monkeypatch.undo()
    monkeypatch.setenv("YOUROS_HOME", str(home))
    with pytest.raises(df.DamagedFileError):
        df.load_json(path, {})


def test_many_readers_at_once_keep_one_copy_and_one_true_notice(home):
    from concurrent.futures import ThreadPoolExecutor

    path = home / "runs.json"
    path.write_text("{bad")

    def read(_):
        try:
            return df.load_json(path, {})
        except df.DamagedFileError as exc:
            return exc

    with ThreadPoolExecutor(8) as pool:
        results = list(pool.map(read, range(40)))
    assert all(isinstance(r, df.DamagedFileError) for r in results)
    kept = list(home.glob("runs.json.corrupt.*"))
    assert len(kept) == 1 and df.damage_notice(path)["kept_at"] == str(kept[0])


def test_start_fresh_after_a_crash_before_the_move_still_keeps_the_original(home, monkeypatch):
    path = home / "runs.json"
    path.write_text("{bad")

    def crash(_):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(df, "quarantine_corrupt_file", crash)
        with pytest.raises(KeyboardInterrupt):
            df.load_json(path, {})
    assert path.exists()
    assert df.start_fresh("runs.json")
    assert df.load_json(path, {}) == {}
    assert [k.read_text() for k in home.glob("runs.json.corrupt.*")] == ["{bad"]
