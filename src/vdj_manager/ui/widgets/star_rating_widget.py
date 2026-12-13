"""Clickable 5-star rating widget."""

from __future__ import annotations

import math

from PySide6.QtCore import QEvent, QPointF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QPolygonF,
)
from PySide6.QtWidgets import QWidget

from vdj_manager.ui.theme import ThemeManager


class StarRatingWidget(QWidget):
    """Interactive 5-star rating widget.

    Displays filled and empty stars. Click to set rating, click
    same star again to clear rating to 0. With keyboard focus: Left/Right
    (or Down/Up) change the rating by one, 0-5 set it, Delete clears it.

    Signals:
        rating_changed(int): Emitted when user changes rating (0-5).
    """

    rating_changed = Signal(int)

    STAR_COUNT = 5
    STAR_SIZE = 20
    STAR_SPACING = 4
    MARGIN = 2

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._rating = 0
        self._hover_rating = -1
        self._read_only = False
        t = ThemeManager().theme
        self._filled_style = (QColor(t.rating_filled), QPen(QColor(t.rating_filled_border), 1))
        self._empty_style = (QColor(t.rating_empty), QPen(QColor(t.rating_empty_border), 1))
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedSize(self.sizeHint())
        self.setToolTip(
            "Click to rate (1-5 stars); click the same star to clear. "
            "Keyboard: arrows, 0-5, Delete."
        )
        self.setAccessibleName("Rating")
        self._describe()

    def sizeHint(self) -> QSize:
        w = self.STAR_COUNT * (self.STAR_SIZE + self.STAR_SPACING) - self.STAR_SPACING
        # 2 px on every side for the focus outline
        return QSize(w + 2 * self.MARGIN, self.STAR_SIZE + 2 * self.MARGIN)

    def _describe(self) -> None:
        self.setAccessibleDescription(
            f"{self._rating} of {self.STAR_COUNT} stars" if self._rating else "Not rated"
        )

    @property
    def rating(self) -> int:
        return self._rating

    @rating.setter
    def rating(self, value: int) -> None:
        value = max(0, min(5, value))
        if value != self._rating:
            self._rating = value
            self._describe()
            self.update()

    def set_read_only(self, read_only: bool) -> None:
        self._read_only = read_only
        self.setCursor(
            Qt.CursorShape.ArrowCursor if read_only else Qt.CursorShape.PointingHandCursor
        )
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus if read_only else Qt.FocusPolicy.StrongFocus)

    def _set_by_user(self, value: int) -> None:
        """Change the rating from user input and announce it."""
        value = max(0, min(self.STAR_COUNT, value))
        if value != self._rating:
            self.rating = value
            self.rating_changed.emit(value)

    def _star_at(self, x: int) -> int:
        """Return 1-based star index at x position, or 0 if outside."""
        for i in range(self.STAR_COUNT):
            left = self.MARGIN + i * (self.STAR_SIZE + self.STAR_SPACING)
            right = left + self.STAR_SIZE
            if left <= x <= right:
                return i + 1
        return 0

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self._read_only or event.button() != Qt.MouseButton.LeftButton:
            return
        star = self._star_at(int(event.position().x()))
        if star > 0:
            self._set_by_user(0 if star == self._rating else star)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if self._read_only:
            super().keyPressEvent(event)
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_Up):
            self._set_by_user(self._rating + 1)
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Down):
            self._set_by_user(self._rating - 1)
        elif Qt.Key.Key_0 <= key <= Qt.Key.Key_5:
            self._set_by_user(key - Qt.Key.Key_0)
        elif key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            self._set_by_user(0)
        else:
            super().keyPressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._read_only:
            return
        star = self._star_at(int(event.position().x()))
        if star != self._hover_rating:
            self._hover_rating = star
            self.update()

    def leaveEvent(self, event: QEvent) -> None:
        self._hover_rating = -1
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        display_rating = self._hover_rating if self._hover_rating > 0 else self._rating

        for i in range(self.STAR_COUNT):
            x = self.MARGIN + i * (self.STAR_SIZE + self.STAR_SPACING)
            filled = i < display_rating
            self._draw_star(painter, x, self.MARGIN, self.STAR_SIZE, filled)

        if self.hasFocus():
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(ThemeManager().theme.border_focus), 1))
            painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 3, 3)

        painter.end()

    def _draw_star(self, painter: QPainter, x: int, y: int, size: int, filled: bool) -> None:
        """Draw a single star at the given position."""
        cx = x + size / 2
        cy = y + size / 2
        outer_r = size / 2
        inner_r = outer_r * 0.4

        points = []
        for j in range(10):
            angle = math.pi / 2 + j * math.pi / 5
            r = outer_r if j % 2 == 0 else inner_r
            px = cx + r * math.cos(angle)
            py = cy - r * math.sin(angle)
            points.append(QPointF(px, py))

        polygon = QPolygonF(points)

        brush, pen = self._filled_style if filled else self._empty_style
        painter.setBrush(brush)
        painter.setPen(pen)

        painter.drawPolygon(polygon)
