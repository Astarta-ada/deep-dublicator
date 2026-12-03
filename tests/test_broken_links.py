"""Безопасная обработка битых символических ссылок."""

import os
from pathlib import Path

import pytest

from core.broken_links import delete_broken_link, find_broken_links, link_snapshot
from core.file_ops import undo_action
from utils import history


@pytest.fixture
def broken_link(tmp_path):
    link = tmp_path / "link"
    try:
        os.symlink("missing-target", link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Создание симлинков недоступно: {exc}")
    return link


def test_broken_link_delete_and_undo(broken_link, tmp_path, mocker):
    mocker.patch("utils.history.APP_DATA_DIR", tmp_path)
    mocker.patch("utils.history.DB_PATH", tmp_path / "history.db")
    assert find_broken_links([broken_link]) == {"BROKEN_LINKS": [broken_link]}
    snapshot = link_snapshot(broken_link)
    delete_broken_link(broken_link, snapshot)
    assert not os.path.lexists(broken_link)
    action_id, _, action, path, _, meta, _ = history.get_history()[0]
    assert undo_action(action_id, action, path, meta)
    assert broken_link.is_symlink()
    assert os.readlink(broken_link) == "missing-target"


def test_dry_run_and_changed_target_are_safe(broken_link, tmp_path):
    before = link_snapshot(broken_link)
    delete_broken_link(broken_link, before, dry_run=True)
    (tmp_path / "missing-target").write_text("now exists")
    with pytest.raises(ValueError):
        delete_broken_link(broken_link, before)
    assert broken_link.is_symlink()


def test_inaccessible_target_is_not_reported(broken_link, mocker):
    mocker.patch("core.broken_links.os.stat", side_effect=PermissionError("denied"))
    assert find_broken_links([broken_link]) == {}


def test_history_failure_prevents_delete(broken_link, mocker):
    mocker.patch("core.broken_links.log_action_required", side_effect=OSError("database unavailable"))
    with pytest.raises(OSError):
        delete_broken_link(broken_link, link_snapshot(broken_link))
    assert broken_link.is_symlink()
