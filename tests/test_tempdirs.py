"""Temporary folders also work where Python's own ones are refused (a Windows AppContainer)."""

import os
from pathlib import Path

import pytest

from pyvsm import tempdirs


def _write(folder: str) -> None:
    (Path(folder) / "deck.cir").write_text("x", encoding="utf-8")


def test_a_folder_is_used_and_removed(tmp_path):
    with tempdirs.TemporaryDirectory(prefix="pyvsm_", dir=tmp_path) as folder:
        _write(folder)
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(os.name != "nt", reason="only Windows gives the folder its own permissions")
def test_a_refused_folder_is_replaced_by_one_with_its_parents_permissions(tmp_path, monkeypatch):
    monkeypatch.setattr(tempdirs, "_usable", lambda folder: False)
    held = tempdirs.TemporaryDirectory(prefix="pyvsm_", dir=tmp_path)
    _write(held.name)
    assert [p.name for p in tmp_path.iterdir()] == [Path(held.name).name]
    held.cleanup()
    assert not list(tmp_path.iterdir())
