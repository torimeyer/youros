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
