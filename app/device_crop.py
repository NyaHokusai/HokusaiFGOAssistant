"""在应用内从模拟器截图框选模板，不再依赖宿主屏幕坐标。"""
from __future__ import annotations

import cv2
import numpy as np
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QRubberBand,
    QVBoxLayout,
)


class _CropLabel(QLabel):
    def __init__(self, pixmap: QPixmap, parent=None) -> None:
        super().__init__(parent)
        self.setPixmap(pixmap)
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumSize(pixmap.size())
        self.setCursor(Qt.CrossCursor)
        self._origin = QPoint()
        self._band = QRubberBand(QRubberBand.Rectangle, self)
        self.rect_px: QRect | None = None

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._origin = event.position().toPoint()
            self._band.setGeometry(QRect(self._origin, self._origin))
            self._band.show()
            self.rect_px = None

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._band.isVisible():
            self._band.setGeometry(QRect(self._origin, event.position().toPoint()).normalized())

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.LeftButton or not self._band.isVisible():
            return
        rect = QRect(self._origin, event.position().toPoint()).normalized()
        self._band.hide()
        if rect.width() >= 8 and rect.height() >= 8:
            self.rect_px = rect
        else:
            self.rect_px = None


class DeviceCropDialog(QDialog):
    """显示一张设备截图，让用户拖拽框选；返回原图坐标矩形和裁剪图。"""

    def __init__(self, device, title: str, parent=None, max_size=(960, 620)) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"HFA · 框选 {title}")
        self.setModal(True)
        self.device = device
        self.crop_bgr: np.ndarray | None = None
        self.crop_rect: tuple[int, int, int, int] | None = None
        self._rel_point: tuple[float, float] | None = None

        img = device.capture()
        if img is None:
            self._image = None
            self._scale = 1.0
            label = QLabel("无法从设备获取截图，请确认 ADB 已连接。")
        else:
            self._image = img
            h, w = img.shape[:2]
            scale = min(max_size[0] / w, max_size[1] / h, 1.0)
            self._scale = scale
            disp_w, disp_h = max(1, int(w * scale)), max(1, int(h * scale))
            rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
            qimg = QImage(rgb.data, rgb.shape[1], rgb.shape[0], rgb.strides[0],
                          QImage.Format_RGB888)
            pixmap = QPixmap.fromImage(qimg).scaled(
                disp_w, disp_h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            label = _CropLabel(pixmap, self)
            self._crop_label = label

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("在图片上按住左键拖拽框选，确定后保存为模板。"))
        layout.addWidget(label)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setEnabled(self._image is not None)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _accept(self) -> None:
        if self._image is None:
            self.reject()
            return
        label = getattr(self, "_crop_label", None)
        rect = label.rect_px if label is not None else None
        if rect is None:
            self.reject()
            return
        x1 = max(0, int(rect.left() / self._scale))
        y1 = max(0, int(rect.top() / self._scale))
        x2 = min(self._image.shape[1], int(rect.right() / self._scale))
        y2 = min(self._image.shape[0], int(rect.bottom() / self._scale))
        if x2 - x1 < 4 or y2 - y1 < 4:
            self.reject()
            return
        self.crop_rect = (x1, y1, x2, y2)
        self.crop_bgr = self._image[y1:y2, x1:x2].copy()
        self._rel_point = ((x1 + x2) / 2 / self._image.shape[1],
                           (y1 + y2) / 2 / self._image.shape[0])
        self.accept()

    @property
    def relative_point(self) -> tuple[float, float] | None:
        return self._rel_point
