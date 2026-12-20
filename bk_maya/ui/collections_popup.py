"""Drop-down list of the user's collections, to add an asset to them or remove it."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from qtpy.QtCore import QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from qtpy.QtGui import QColor, QPainter, QPen
from qtpy.QtWidgets import (
    QAbstractButton,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..core import auth, collection_membership

# One worker, so changes reach the server in the order they were made.
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bk_membership")

_WIDTH = 300
_ROW_HEIGHT = 32
_VISIBLE_ROWS = 8
_STYLE = """
QFrame#collections { background: #2b2b2b; border: 1px solid #555; }
QLabel { color: #9a9a9a; background: transparent; }
QScrollArea, QWidget#rows { background: transparent; border: none; }
QLineEdit { background: #1e1e1e; color: #dedede; border: 1px solid #444;
            border-radius: 3px; padding: 5px 6px; }
QLineEdit:focus { border-color: #0078d4; }
QPushButton { background: #0078d4; color: white; border: none;
              border-radius: 3px; padding: 6px 12px; }
QPushButton:hover { background: #1a88e0; }
QPushButton:disabled { background: #3a3a3a; color: #777; }
"""


class _Signals(QObject):
    """Delivers results from the worker thread to the UI thread."""

    loaded = Signal(object, str)  # list of collections, message
    changed = Signal(str, int, bool)  # collection id, asset count, has the asset
    failed = Signal(str, str)  # message, collection id ('' when none was changed)


class CollectionRow(QAbstractButton):
    """A collection; the tick shows that the asset is in it."""

    def __init__(self, entry: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.entry = entry
        self.setText(str(entry["title"]))
        self.setToolTip(self.text())  # long titles are cut
        self.setCheckable(True)
        self.setChecked(bool(entry["contains"]))
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(_ROW_HEIGHT)

    def sizeHint(self):
        """Qt override: rows are as wide as the list."""
        return QSize(100, _ROW_HEIGHT)

    def enterEvent(self, event) -> None:
        """Qt override: highlight the row."""
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        """Qt override: remove the highlight."""
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        """Qt override: tick box, title, and the number of assets on the right."""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        if self.underMouse() or self.hasFocus():
            painter.setBrush(QColor("#3d3d3d"))
            painter.drawRoundedRect(QRectF(self.rect()), 3, 3)
        box = QRectF(8, (self.height() - 16) / 2, 16, 16)
        if self.isChecked():
            painter.setBrush(QColor("#0078d4"))
            painter.drawRoundedRect(box, 3, 3)
            painter.setPen(QPen(QColor("white"), 2))
            points = [box.topLeft() + QPointF(x, y) for x, y in ((4, 8), (7, 11), (12, 5))]
            painter.drawLine(points[0], points[1])
            painter.drawLine(points[1], points[2])
        else:
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor("#888"), 1))
            painter.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), 3, 3)

        metrics = painter.fontMetrics()
        count = str(self.entry["count"])
        painter.setPen(QColor("#9a9a9a"))
        painter.drawText(self.rect().adjusted(0, 0, -10, 0), Qt.AlignRight | Qt.AlignVCenter, count)
        area = self.rect().adjusted(34, 0, -metrics.horizontalAdvance(count) - 20, 0)
        painter.setPen(QColor("#dedede"))
        title = metrics.elidedText(self.text(), Qt.ElideRight, area.width())
        painter.drawText(area, Qt.AlignLeft | Qt.AlignVCenter, title)
        painter.end()


class CollectionsPopup(QFrame):
    """Ticking a collection adds the asset to it, unticking removes it.

    Closes on a click outside, like a menu. Changes are saved right away.
    """

    counted = Signal(int)  # how many of the user's collections have the asset

    def __init__(self, asset: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.Popup)
        self._asset_uuid = str(asset.get("assetBaseId") or "")
        self._api_key = auth.get_api_key()
        self._anchor = QRect()
        self.rows: list[CollectionRow] = []
        # Changes being saved: collection id -> the wanted states, oldest first.
        self._pending: dict[str, list[bool]] = {}
        self.setObjectName("collections")
        self.setStyleSheet(_STYLE)
        self.setAttribute(Qt.WA_DeleteOnClose)
        # Clicking the button that opened the list closes it, not reopens it.
        self.setAttribute(Qt.WA_NoMouseReplay)
        self.setFixedWidth(_WIDTH)

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)
        self.filter = QLineEdit()
        self.filter.setPlaceholderText("Find a collection")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(lambda _text: self._fit())
        root.addWidget(self.filter)

        holder = QWidget()
        holder.setObjectName("rows")
        self._rows_layout = QVBoxLayout(holder)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(0)
        self._rows_layout.setAlignment(Qt.AlignTop)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setWidget(holder)
        root.addWidget(self._scroll)

        self.status = QLabel("")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        root.addWidget(self.status)

        new_row = QHBoxLayout()
        self.new_title = QLineEdit()
        self.new_title.setPlaceholderText("New collection")
        self.new_title.setMaxLength(200)
        self.new_title.returnPressed.connect(self._create)
        new_row.addWidget(self.new_title, 1)
        self.create_button = QPushButton("Create")
        self.create_button.setToolTip("Create a private collection with this asset in it")
        self.create_button.setEnabled(False)
        self.create_button.clicked.connect(self._create)
        self.new_title.textChanged.connect(lambda text: self.create_button.setEnabled(bool(text.strip())))
        new_row.addWidget(self.create_button)
        root.addLayout(new_row)

        self._signals = _Signals()
        self._signals.loaded.connect(self._loaded)
        self._signals.changed.connect(self._changed)
        self._signals.failed.connect(self._failed)
        known = collection_membership.cached(self._asset_uuid, self._api_key)
        if known is None:
            self._set_status("Loading your collections...")
        else:
            self._loaded(known, "")
        self._load("")  # or bring the known list up to date

    def show_at(self, anchor: QRect) -> None:
        """Show the list under *anchor*, or above it when there is no room below.

        Args:
            anchor: Screen area of the button that opens the list.
        """
        self._anchor = anchor
        self._fit()
        self.show()

    def _set_status(self, message: str) -> None:
        self.status.setText(message)
        self._fit()

    def _fit(self) -> None:
        """Make the window as tall as its content and keep it on the screen."""
        self.filter.setVisible(len(self.rows) > _VISIBLE_ROWS)
        wanted = self.filter.text().strip().lower()
        for row in self.rows:
            row.setVisible(wanted in row.text().lower())
        # Hidden rows still count, so the list does not jump while filtering.
        self._scroll.setFixedHeight(min(len(self.rows), _VISIBLE_ROWS) * _ROW_HEIGHT)
        self._scroll.setVisible(bool(self.rows))
        self.status.setVisible(bool(self.status.text()))
        layout = self.layout()
        layout.invalidate()
        height = layout.heightForWidth(_WIDTH) if layout.hasHeightForWidth() else layout.sizeHint().height()
        self.setFixedHeight(height)
        if self._anchor.isNull():
            return
        position = self._anchor.bottomLeft() + QPoint(0, 4)
        screen = QApplication.screenAt(self._anchor.center())
        if screen is not None:
            area = screen.availableGeometry()
            if position.y() + height > area.bottom():
                position.setY(max(area.top(), self._anchor.top() - 4 - height))
            position.setX(max(area.left(), min(position.x(), area.right() - _WIDTH)))
        self.move(position)

    def _load(self, message: str) -> None:
        """Load the list; *message* is shown with it (why a change failed)."""
        signals, asset_uuid, api_key = self._signals, self._asset_uuid, self._api_key

        def run() -> None:
            try:
                entries = collection_membership.load(asset_uuid, api_key)
            except collection_membership.CollectionError as exc:
                _emit(signals, "failed", message or str(exc), "")
                return
            _emit(signals, "loaded", entries, message)

        _pool.submit(run)

    def _loaded(self, entries: list[dict[str, Any]], message: str) -> None:
        for entry in entries:
            if entry["id"] in self._pending:  # loaded before the change was saved
                entry["contains"] = self._pending[entry["id"]][-1]
        status = message or ("" if entries else "You have no collections yet. Name your first one:")
        shown = {(row.entry["id"], row.text(), row.entry["count"], row.isChecked()) for row in self.rows}
        loaded = {(entry["id"], str(entry["title"]), entry["count"], entry["contains"]) for entry in entries}
        if self.rows and shown == loaded:  # keep the order and scroll position
            self._set_status(status)
            return
        for row in self.rows:
            row.hide()
            self._rows_layout.removeWidget(row)
            row.deleteLater()
        self.rows = []
        # Collections with the asset first, so they are easy to find and untick.
        for entry in sorted(entries, key=lambda entry: not entry["contains"]):
            row = CollectionRow(entry)
            row.clicked.connect(lambda checked, uuid=entry["id"]: self._toggled(uuid, checked))
            self._rows_layout.addWidget(row)
            self.rows.append(row)
        self._set_status(status)
        self._count()

    def _count(self) -> None:
        self.counted.emit(sum(row.isChecked() for row in self.rows))

    def _toggled(self, collection_id: str, wanted: bool) -> None:
        signals, asset_uuid, api_key = self._signals, self._asset_uuid, self._api_key
        self._pending.setdefault(collection_id, []).append(wanted)
        self._set_status("")
        self._count()

        def run() -> None:
            try:
                count = collection_membership.set_in_collection(collection_id, asset_uuid, wanted, api_key)
            except collection_membership.CollectionError as exc:
                _emit(signals, "failed", str(exc), collection_id)
                return
            _emit(signals, "changed", collection_id, count, wanted)

        _pool.submit(run)

    def _saved(self, collection_id: str) -> bool:
        """Note that the oldest change is done; tell whether it was the last one."""
        waiting = self._pending.get(collection_id, [])[1:]
        if waiting:
            self._pending[collection_id] = waiting
        else:
            self._pending.pop(collection_id, None)
        return not waiting

    def _changed(self, collection_id: str, count: int, wanted: bool) -> None:
        last = self._saved(collection_id)
        for row in self.rows:
            if row.entry["id"] == collection_id:
                row.entry["count"] = count
                if last:
                    row.setChecked(wanted)
                row.update()
        self._count()

    def _failed(self, message: str, collection_id: str) -> None:
        self._set_status(message)
        if collection_id:
            self._saved(collection_id)
            self._load(message)  # show what is really saved

    def _create(self) -> None:
        title = self.new_title.text().strip()
        if not title:
            return
        self.new_title.clear()
        self.filter.clear()
        self._set_status(f"Creating {title}...")
        signals, asset_uuid, api_key = self._signals, self._asset_uuid, self._api_key

        def run() -> None:
            try:
                collection_membership.create(title, asset_uuid, api_key)
                entries = collection_membership.load(asset_uuid, api_key)
            except collection_membership.CollectionError as exc:
                _emit(signals, "failed", str(exc), "")
                return
            _emit(signals, "loaded", entries, "")

        _pool.submit(run)


def _emit(signals: _Signals, name: str, *args: object) -> None:
    try:
        getattr(signals, name).emit(*args)
    except RuntimeError:
        pass  # the list was closed meanwhile


def preload(asset: dict[str, Any], loaded: Callable[[object, str], None]) -> QObject:
    """Load the collections of an asset in advance, so that their list opens at once.

    Args:
        asset: Asset data with ``assetBaseId``.
        loaded: Method of a widget, called with the collections and a message.

    Returns:
        Sender of the result; keep it until *loaded* was called.
    """
    signals = _Signals()
    signals.loaded.connect(loaded)
    asset_uuid, api_key = str(asset.get("assetBaseId") or ""), auth.get_api_key()

    def run() -> None:
        try:
            _emit(signals, "loaded", collection_membership.load(asset_uuid, api_key), "")
        except collection_membership.CollectionError:
            pass  # the list tries again and shows why

    _pool.submit(run)
    return signals


def open_collections(asset: dict[str, Any], parent: QWidget, anchor: QRect | None = None) -> CollectionsPopup:
    """Open the list of collections for an asset.

    Args:
        asset: Asset data with ``assetBaseId``.
        parent: Widget the list belongs to; it opens under it without *anchor*.
        anchor: Screen area to open the list under.

    Returns:
        The shown list.
    """
    popup = CollectionsPopup(asset, parent)
    popup.show_at(anchor or QRect(parent.mapToGlobal(QPoint(0, 0)), parent.size()))
    return popup
