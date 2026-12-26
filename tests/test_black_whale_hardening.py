"""Regression tests for the hardened local deployment. Fictional data only."""

import csv
import io
import os
import stat

import pytest

from sellbird.csv_safety import safe_cell
from sellbird.export import to_csv
from sellbird.textio import write_private_text


@pytest.mark.parametrize("value", ["=1+1", " +2", "-3", "@TEST", "\tvalue", "\rvalue", "\nvalue", "\ufeff=1", "＝1", "\u200b+2"])
def test_formula_like_prospect_fields_are_exported_as_text(value):
    row = next(csv.DictReader(io.StringIO(to_csv([{"first_name": value, "company_name": "Fictional company", "score": 7}]))))
    assert row["first_name"] == "'" + value
    assert row["company_name"] == "Fictional company"
    assert row["score"] == "7"


@pytest.mark.parametrize("value", ["Acme", "sales@example.test", "a,b", "two\nlines", 0, -5])
def test_safe_cell_preserves_ordinary_data(value):
    assert safe_cell(value) == value


def test_secret_write_is_private_and_atomic(tmp_path, monkeypatch):
    target = tmp_path / "token.json"
    seen = []
    original = os.replace
    def inspect_replace(source, destination):
        if os.name != "nt":
            assert stat.S_IMODE(os.stat(source).st_mode) == 0o600
        seen.append(destination)
        return original(source, destination)
    monkeypatch.setattr(os, "replace", inspect_replace)
    write_private_text(target, '{"fictional": "placeholder"}')
    write_private_text(target, '{"fictional": "rotated"}')
    assert target.read_text() == '{"fictional": "rotated"}'
    assert seen == [target, target]
    assert list(tmp_path.iterdir()) == [target]
    if os.name != "nt":
        assert stat.S_IMODE(target.stat().st_mode) == 0o600


@pytest.mark.skipif(os.name == "nt", reason="Symlinks may require administrator rights on Windows")
def test_secret_write_refuses_linked_paths(tmp_path):
    victim = tmp_path / "unrelated.txt"
    victim.write_text("untouched")
    link = tmp_path / "token.json"
    link.symlink_to(victim)
    with pytest.raises(OSError):
        write_private_text(link, "fictional")
    assert victim.read_text() == "untouched"
    link.unlink()
    os.link(victim, link)
    with pytest.raises(OSError):
        write_private_text(link, "fictional")
    assert victim.read_text() == "untouched"


def test_gmail_requests_read_and_send_only():
    from sellbird.integrations.gmail import SCOPE
    assert set(SCOPE.split()) == {
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/gmail.send",
    }
