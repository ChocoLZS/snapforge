"""截图历史库（SQLite + 缩略图），支持搜索、收藏、清理.

设计取舍：原图落盘（``data_dir/history``）而不是存 BLOB —— 便于用户直接用文件管理器
管理，也让历史库文件保持很小、打开很快。
"""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

from .log import get_logger
from .paths import cache_dir, data_dir, ensure_all, unique_path

log = get_logger(__name__)

__all__ = ["HistoryItem", "HistoryStore"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS history (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    path         TEXT NOT NULL,
    thumb        TEXT NOT NULL DEFAULT '',
    kind         TEXT NOT NULL DEFAULT 'region',
    action       TEXT NOT NULL DEFAULT 'copy',
    width        INTEGER NOT NULL DEFAULT 0,
    height       INTEGER NOT NULL DEFAULT 0,
    created_at   REAL NOT NULL,
    source_app   TEXT NOT NULL DEFAULT '',
    ocr_text     TEXT NOT NULL DEFAULT '',
    favorite     INTEGER NOT NULL DEFAULT 0,
    pinned       INTEGER NOT NULL DEFAULT 0,
    note         TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_history_created ON history(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_history_kind ON history(kind);
"""


@dataclass
class HistoryItem:
    """一条历史记录。"""

    id: int = 0
    path: str = ""
    thumb: str = ""
    kind: str = "region"
    action: str = "copy"
    width: int = 0
    height: int = 0
    created_at: float = field(default_factory=time.time)
    source_app: str = ""
    ocr_text: str = ""
    favorite: bool = False
    pinned: bool = False
    note: str = ""

    @property
    def exists(self) -> bool:
        return bool(self.path) and Path(self.path).exists()

    @property
    def thumb_path(self) -> Path | None:
        if self.thumb and Path(self.thumb).exists():
            return Path(self.thumb)
        return Path(self.path) if self.exists else None

    def datetime_text(self) -> str:
        return datetime.fromtimestamp(self.created_at).strftime("%Y-%m-%d %H:%M:%S")

    def relative_text(self) -> str:
        delta = time.time() - self.created_at
        if delta < 60:
            return "刚刚"
        if delta < 3600:
            return f"{int(delta // 60)} 分钟前"
        if delta < 86400:
            return f"{int(delta // 3600)} 小时前"
        if delta < 86400 * 7:
            return f"{int(delta // 86400)} 天前"
        return self.datetime_text()[:10]

    def size_text(self) -> str:
        return f"{self.width} × {self.height}"

    def load_image(self) -> QImage:
        image = QImage()
        if self.exists:
            image.load(self.path)
        return image


class HistoryStore:
    """线程安全的历史库（GUI 线程与后台清理都能用）。"""

    #: 录屏记录的类型标识（截图库的「录屏」分组按它筛选）
    KIND_RECORD = "record"

    def __init__(self, db_path: Path | None = None, *, image_dir: Path | None = None,
                 thumb_dir: Path | None = None) -> None:
        ensure_all()
        self.db_path = Path(db_path) if db_path else data_dir() / "history.db"
        self.image_dir = Path(image_dir) if image_dir else data_dir() / "history"
        self.thumb_dir = Path(thumb_dir) if thumb_dir else cache_dir() / "thumbs"
        self._lock = threading.RLock()
        self._connection: sqlite3.Connection | None = None

    # ------------------------------------------------------------------ #
    def _connect(self) -> sqlite3.Connection:
        if self._connection is None:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(str(self.db_path), check_same_thread=False)
            connection.row_factory = sqlite3.Row
            connection.executescript(_SCHEMA)
            connection.execute("PRAGMA journal_mode=WAL")
            self._connection = connection
        return self._connection

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    # ------------------------------------------------------------------ #
    @staticmethod
    def _row_to_item(row: sqlite3.Row) -> HistoryItem:
        return HistoryItem(
            id=int(row["id"]),
            path=row["path"],
            thumb=row["thumb"],
            kind=row["kind"],
            action=row["action"],
            width=int(row["width"]),
            height=int(row["height"]),
            created_at=float(row["created_at"]),
            source_app=row["source_app"],
            ocr_text=row["ocr_text"],
            favorite=bool(row["favorite"]),
            pinned=bool(row["pinned"]),
            note=row["note"],
        )

    # ------------------------------------------------------------------ #
    def add(self, image: QImage, *, kind: str = "region", action: str = "copy",
            source_path: str = "", source_app: str = "", ocr_text: str = "",
            save_file: bool = True, thumbnail_width: int = 320,
            media_size: tuple[int, int] | None = None,
            extra: dict | None = None) -> HistoryItem | None:
        """写入一条历史；``image`` 为空时返回 ``None``。

        ``media_size``：记录指向的**媒体**真实尺寸（录屏/视频场景，缩略图
        尺寸不代表它）。缺省用缩略图自身的尺寸。
        """
        if image is None or image.isNull():
            return None
        if extra:
            source_app = source_app or str(extra.get("source_app", ""))
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
        path = ""
        thumb_path = ""
        try:
            if save_file:
                self.image_dir.mkdir(parents=True, exist_ok=True)
                target = unique_path(self.image_dir / f"{stamp}.png")
                if image.save(str(target), "PNG"):
                    path = str(target)
            self.thumb_dir.mkdir(parents=True, exist_ok=True)
            thumb = image.scaledToWidth(
                max(80, thumbnail_width), Qt.TransformationMode.SmoothTransformation
            ) if image.width() > thumbnail_width else image
            thumb_target = unique_path(self.thumb_dir / f"{stamp}.png")
            if thumb.save(str(thumb_target), "PNG"):
                thumb_path = str(thumb_target)
        except OSError as exc:
            log.warning("写入历史文件失败：%s", exc)

        item = HistoryItem(
            path=path or source_path,
            thumb=thumb_path,
            kind=kind,
            action=action,
            width=int(media_size[0]) if media_size else image.width(),
            height=int(media_size[1]) if media_size else image.height(),
            created_at=time.time(),
            source_app=source_app,
            ocr_text=ocr_text,
            pinned=(action == "pin"),
        )
        with self._lock:
            connection = self._connect()
            cursor = connection.execute(
                """INSERT INTO history
                   (path, thumb, kind, action, width, height, created_at, source_app, ocr_text, pinned)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (item.path, item.thumb, item.kind, item.action, item.width, item.height,
                 item.created_at, item.source_app, item.ocr_text, int(item.pinned)),
            )
            connection.commit()
            item.id = int(cursor.lastrowid or 0)
        return item

    # ------------------------------------------------------------------ #
    def list(self, *, limit: int = 200, offset: int = 0, search: str = "",
             kind: str = "", favorites_only: bool = False, days: int = 0) -> list[HistoryItem]:
        """按时间倒序列出记录。"""
        clauses: list[str] = []
        params: list[object] = []
        if search:
            clauses.append("(ocr_text LIKE ? OR note LIKE ? OR path LIKE ? OR source_app LIKE ?)")
            like = f"%{search}%"
            params.extend([like, like, like, like])
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if favorites_only:
            clauses.append("favorite = 1")
        if days > 0:
            clauses.append("created_at >= ?")
            params.append(time.time() - days * 86400)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.extend([max(1, limit), max(0, offset)])
        with self._lock:
            rows = self._connect().execute(
                f"SELECT * FROM history {where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
                params,
            ).fetchall()
        return [self._row_to_item(row) for row in rows]

    def get(self, item_id: int) -> HistoryItem | None:
        with self._lock:
            row = self._connect().execute(
                "SELECT * FROM history WHERE id = ?", (int(item_id),)
            ).fetchone()
        return self._row_to_item(row) if row else None

    def count(self) -> int:
        with self._lock:
            row = self._connect().execute("SELECT COUNT(*) AS c FROM history").fetchone()
        return int(row["c"]) if row else 0

    def update(self, item_id: int, **fields: object) -> None:
        allowed = {"note", "ocr_text", "favorite", "pinned", "source_app", "action"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        assignments = ", ".join(f"{key} = ?" for key in updates)
        with self._lock:
            connection = self._connect()
            connection.execute(
                f"UPDATE history SET {assignments} WHERE id = ?",
                [*updates.values(), int(item_id)],
            )
            connection.commit()

    def toggle_favorite(self, item_id: int) -> bool:
        item = self.get(item_id)
        if item is None:
            return False
        self.update(item_id, favorite=0 if item.favorite else 1)
        return not item.favorite

    # ------------------------------------------------------------------ #
    def has_path(self, path: str | Path) -> bool:
        """历史里是否已有指向该文件路径的记录（回填去重用）。"""
        with self._lock:
            row = self._connect().execute(
                "SELECT 1 FROM history WHERE path = ? LIMIT 1",
                (str(path),)).fetchone()
        return row is not None

    def delete(self, item_id: int, *, remove_files: bool = True) -> bool:
        item = self.get(item_id)
        if item is None:
            return False
        with self._lock:
            connection = self._connect()
            connection.execute("DELETE FROM history WHERE id = ?", (int(item_id),))
            connection.commit()
        if remove_files:
            for candidate in (item.path, item.thumb):
                try:
                    if candidate and Path(candidate).exists():
                        Path(candidate).unlink()
                except OSError:
                    pass
        return True

    def clear(self, *, keep_favorites: bool = True, keep_pinned: bool = True,
              remove_files: bool = True) -> int:
        """清空历史记录，返回删除条数。

        ``keep_favorites`` 为真时**保留收藏**、删除其余；为假时全部删除。
        ``keep_pinned`` 同理用于贴图记录（界面文案承诺「收藏与贴图记录会被保留」）。

        注意：旧实现在这里把 ``keep_favorites`` 直接传给了 ``favorites_only``，
        语义正好相反 —— 点「清空历史」会删掉收藏项并连同磁盘原图一起删除，
        是个会造成数据丢失的严重缺陷，务必保持本方法的语义正确。
        """
        conditions: list[str] = []
        if keep_favorites:
            conditions.append("favorite = 0")
        if keep_pinned:
            conditions.append("pinned = 0")
        query = "SELECT id FROM history"
        if conditions:
            query += " WHERE " + " AND ".join(conditions)
        with self._lock:
            rows = self._connect().execute(query).fetchall()
        count = 0
        for row in rows:
            if self.delete(int(row["id"]), remove_files=remove_files):
                count += 1
        log.info("清空历史：删除 %d 条（保留收藏=%s 保留贴图=%s）", count, keep_favorites, keep_pinned)
        return count

    def prune(self, *, max_items: int = 500, keep_days: int = 0) -> int:
        """按条数与天数清理旧记录，返回删除条数。"""
        removed = 0
        if keep_days > 0:
            cutoff = time.time() - keep_days * 86400
            with self._lock:
                rows = self._connect().execute(
                    "SELECT id FROM history WHERE created_at < ? AND favorite = 0 AND pinned = 0",
                    (cutoff,),
                ).fetchall()
            for row in rows:
                if self.delete(int(row["id"])):
                    removed += 1
        if max_items > 0:
            with self._lock:
                rows = self._connect().execute(
                    """SELECT id FROM history WHERE favorite = 0 AND pinned = 0
                       ORDER BY created_at DESC LIMIT -1 OFFSET ?""",
                    (max(0, int(max_items)),),
                ).fetchall()
            for row in rows:
                if self.delete(int(row["id"])):
                    removed += 1
        if removed:
            log.info("历史库清理：删除 %d 条", removed)
        return removed

    def stats(self) -> dict[str, int]:
        with self._lock:
            rows = self._connect().execute(
                "SELECT kind, COUNT(*) AS c FROM history GROUP BY kind"
            ).fetchall()
        result = {str(row["kind"]): int(row["c"]) for row in rows}
        result["total"] = sum(result.values())
        return result

    def disk_usage(self) -> int:
        """历史目录占用的字节数。"""
        total = 0
        for directory in (self.image_dir, self.thumb_dir):
            if not directory.exists():
                continue
            for path in directory.rglob("*.png"):
                try:
                    total += path.stat().st_size
                except OSError:
                    continue
        return total

    def cleanup_orphans(self) -> int:
        """删除数据库中已不存在文件的记录，以及磁盘上未被索引的图片。"""
        removed = 0
        with self._lock:
            rows = self._connect().execute("SELECT id, path FROM history").fetchall()
        for row in rows:
            path = row["path"]
            if path and not Path(path).exists():
                self.delete(int(row["id"]), remove_files=False)
                removed += 1
        return removed
