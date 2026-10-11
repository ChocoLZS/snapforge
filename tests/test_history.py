"""历史库测试：重点覆盖「清空历史」的保留语义（这里曾出现反向删除的严重缺陷）。"""

from __future__ import annotations

import pytest
from PySide6.QtGui import QColor, QImage


@pytest.fixture
def store(tmp_path):
    from snapforge.core.history import HistoryStore

    instance = HistoryStore(db_path=tmp_path / "history.db",
                            image_dir=tmp_path / "images", thumb_dir=tmp_path / "thumbs")
    yield instance
    instance.close()


def make_image(color: str = "#3355AA") -> QImage:
    image = QImage(64, 48, QImage.Format.Format_ARGB32)
    image.fill(QColor(color))
    return image


def test_add_and_list(store) -> None:
    first = store.add(make_image(), kind="region", action="copy")
    second = store.add(make_image("#AA5533"), kind="window", action="save")
    assert first is not None and second is not None
    items = store.list()
    assert [item.id for item in items] == [second.id, first.id]
    assert store.count() == 2
    assert items[0].width == 64 and items[0].height == 48


def test_clear_keeps_favorites_and_pins(store) -> None:
    """清空历史必须保留收藏与贴图，删除其余 —— 语义反了会误删用户的重要截图。"""
    old = store.add(make_image("#111111"), kind="region", action="copy")   # 非收藏
    favorite = store.add(make_image("#222222"), kind="region", action="copy")
    pinned = store.add(make_image("#333333"), kind="pin", action="pin")
    assert store.toggle_favorite(favorite.id) is True

    removed = store.clear(keep_favorites=True)
    assert removed == 1, "只应删掉那一条非收藏非贴图的记录"

    remaining = {item.id for item in store.list()}
    assert remaining == {favorite.id, pinned.id}
    assert old.id not in remaining
    # 收藏项的原图文件必须还在
    kept = store.get(favorite.id)
    assert kept is not None and kept.exists, "收藏项的原图被误删了"


def test_clear_without_keeping_removes_everything(store) -> None:
    store.add(make_image(), kind="region", action="copy")
    favorite = store.add(make_image(), kind="region", action="copy")
    store.toggle_favorite(favorite.id)
    removed = store.clear(keep_favorites=False, keep_pinned=False)
    assert removed == 2
    assert store.count() == 0


def test_clear_removes_files_on_disk(store, tmp_path) -> None:
    item = store.add(make_image(), kind="region", action="copy")
    assert item is not None
    from pathlib import Path

    stored = Path(item.path)
    assert stored.exists()
    store.clear(keep_favorites=False, keep_pinned=False)
    assert not stored.exists(), "删除记录时应同时清理磁盘文件"


def test_search_and_filters(store) -> None:
    store.add(make_image(), kind="region", action="copy", ocr_text="发票 金额 1280")
    store.add(make_image(), kind="window", action="copy", ocr_text="会议纪要")
    assert len(store.list(search="发票")) == 1
    assert len(store.list(kind="window")) == 1
    assert store.stats().get("total") == 2


def test_prune_by_count_and_days(store) -> None:
    for index in range(5):
        store.add(make_image(), kind="region", action="copy")
    assert store.prune(max_items=2) == 3
    assert store.count() == 2
    assert store.prune(max_items=0, keep_days=1) == 0


def test_cleanup_orphans(store) -> None:
    item = store.add(make_image(), kind="region", action="copy")
    assert item is not None
    from pathlib import Path

    Path(item.path).unlink()
    assert store.cleanup_orphans() == 1
    assert store.count() == 0
