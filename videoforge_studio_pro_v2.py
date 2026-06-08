import sys
import cv2
import numpy as np
import threading
import os
import time
import subprocess
from pathlib import Path

# Novas importações da engine de processamento modular baseada em FFmpeg
from engine.ffmpeg_wrapper import FFmpegWrapper
from engine.jobs import VideoJob, JobType, JobStatus
from engine.pipeline import JobQueue
from services.render_service import RenderService
from services.capcut_service import AutoCapCutPipeline
from ui_integration.bridge import QueueBridge

from PyQt6.QtWidgets import (
    QApplication, QWidget, QLabel, QPushButton, QVBoxLayout,
    QHBoxLayout, QFileDialog, QProgressBar, QSlider, QComboBox,
    QGroupBox, QMessageBox, QSpinBox, QCheckBox, QTextEdit,
    QTabWidget, QLineEdit, QRadioButton, QButtonGroup
)
from PyQt6.QtCore import Qt, QSettings, pyqtSignal, QObject, QRect
from PyQt6.QtGui import QPixmap, QImage, QPainter, QPen, QColor, QFont, QMouseEvent

# ============ TESSERACT (OPCIONAL) ============
try:
    import pytesseract
    from PIL import Image
    HAS_TESSERACT = True
except ImportError:
    HAS_TESSERACT = False
    pytesseract = None
    Image = None


def autodetect_tesseract():
    if not HAS_TESSERACT:
        return False
    candidates = [
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        "/usr/bin/tesseract",
        "/usr/local/bin/tesseract",
        "/opt/homebrew/bin/tesseract",
    ]
    for path in candidates:
        if os.path.exists(path):
            pytesseract.pytesseract.tesseract_cmd = path
            return True
    return False


TESSERACT_AVAILABLE = autodetect_tesseract() if HAS_TESSERACT else False


def trim_legendas_content(content: str, query: str) -> tuple:
    if not query.strip() or not content.strip():
        return content, 0

    lines = content.splitlines()
    blocks = []
    current_header = None
    current_content = []
    intro_lines = []

    for line in lines:
        line_str = line.strip()
        is_header = False
        
        if line_str.startswith("--- ") and line_str.endswith(" ---"):
            is_header = True
        elif "Vídeo:" in line or "Video:" in line:
            parts = line.split(":", 1)
            prefix = parts[0].strip().lower()
            if "vídeo" in prefix or "video" in prefix:
                is_header = True

        if is_header:
            if current_header is not None:
                blocks.append((current_header, current_content))
            else:
                intro_lines = current_content
            current_header = line
            current_content = []
        else:
            current_content.append(line)

    if current_header is not None:
        blocks.append((current_header, current_content))
    else:
        intro_lines = current_content

    processed_blocks = []
    trimmed_count = 0
    
    for header, content_lines in blocks:
        actual_content_idx = 0
        for j, line in enumerate(content_lines):
            l_str = line.strip()
            if not l_str or all(c in "─═━-=_" for c in l_str):
                actual_content_idx = j + 1
            else:
                break
        
        header_prefix = content_lines[:actual_content_idx]
        body_lines = content_lines[actual_content_idx:]
        
        body_text = "\n".join(body_lines)
        idx = body_text.find(query)
        
        if idx != -1:
            remaining = body_text[idx + len(query):].lstrip(" \t\r\n")
            body_text = "\n" + remaining
            trimmed_count += 1
            
        block_text = "\n".join(header_prefix)
        if header_prefix and not block_text.endswith("\n"):
            block_text += "\n"
        block_text += body_text
        
        processed_blocks.append((header, block_text))

    result = ""
    intro_clean = [l for l in intro_lines if l.strip()]
    if intro_clean:
        result += "\n".join(intro_clean) + "\n\n"

    for header, block_text in processed_blocks:
        result += header + "\n"
        has_leading_newline = block_text.startswith("\n")
        text_clean = block_text.strip(" \t\r\n")
        if text_clean:
            if has_leading_newline:
                result += "\n" + text_clean + "\n\n"
            else:
                result += text_clean + "\n\n"
        else:
            result += "(sem texto)\n\n"

    return result, trimmed_count


# ============ SINAIS ============
class SignalEmitter(QObject):
    processing_progress = pyqtSignal(int)
    processing_finished = pyqtSignal(str)
    analysis_progress = pyqtSignal(int)
    analysis_finished = pyqtSignal(dict)
    thumbnail_progress = pyqtSignal(int, str)
    thumbnail_finished = pyqtSignal(str)
    ocr_progress = pyqtSignal(int, str)
    ocr_finished = pyqtSignal(str)
    log_message = pyqtSignal(str)
    trim_finished = pyqtSignal(str)
    montage_progress = pyqtSignal(int, str)
    montage_finished = pyqtSignal(str)


# ============ LABEL INTERATIVO PARA SELEÇÃO DE ÁREA (CORRIGIDO) ============
class InteractiveLabel(QLabel):
    selection_changed = pyqtSignal(tuple)
    overlay_drag_finished = pyqtSignal()
    
    def __init__(self, color=QColor(0, 255, 0), label_text="Área"):
        super().__init__()
        self.original_pixmap = None
        self.scaled_pixmap = None
        self.scale_factor = 1.0
        self.offset_x = 0
        self.offset_y = 0
        self.scaled_w = 0
        self.scaled_h = 0
        self.drawing = False
        self.start_point = None
        self.end_point = None
        self.selection_rect = None
        self.color = color
        self.label_text = label_text
        
        # Subtitle styling
        self.subtitle_text = None
        self.sub_color = "Branco"
        self.sub_outline = True
        self.sub_size = 40
        self.sub_align = "Centro"
        self.sub_font_name = "Arial"
        self.sub_pos_pct = [0.5, 0.85]
        self._dragging_sub = False
        self._sub_rect = None
        
        # Overlay Image styling
        self.overlay_pixmap = None
        self.overlay_pos_pct = [0.5, 0.5]
        self.overlay_scale_pct = 100
        self._dragging_overlay = False
        self._overlay_rect = None
        self.overlay_locked = True
        self._lock_rect = None

        self.setMouseTracking(True)
        self.setMinimumSize(320, 240)
        self.setStyleSheet("background: #1a1a1a; border: 2px solid #444;")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCursor(Qt.CursorShape.CrossCursor)
        
    def setPixmap(self, pixmap):
        if pixmap is None:
            self.original_pixmap = None
            self.scaled_pixmap = None
            self.update()
            return
            
        self.original_pixmap = pixmap
        self.update_cached_scaled()
        self.update()
        
    def update_cached_scaled(self):
        if not self.original_pixmap:
            return
            
        widget_w = self.width()
        widget_h = self.height()
        pixmap_w = self.original_pixmap.width()
        pixmap_h = self.original_pixmap.height()
        
        if widget_w <= 0 or widget_h <= 0:
            return
            
        scale_w = widget_w / pixmap_w if pixmap_w > 0 else 1
        scale_h = widget_h / pixmap_h if pixmap_h > 0 else 1
        self.scale_factor = min(scale_w, scale_h)
        
        self.scaled_w = int(pixmap_w * self.scale_factor)
        self.scaled_h = int(pixmap_h * self.scale_factor)
        
        self.offset_x = (widget_w - self.scaled_w) // 2
        self.offset_y = (widget_h - self.scaled_h) // 2
        
        self.scaled_pixmap = self.original_pixmap.scaled(
            self.scaled_w, self.scaled_h,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation
        )
        
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_cached_scaled()
        
    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton and self.original_pixmap:
            # Check lock icon click first
            if self._lock_rect and self._lock_rect.contains(event.pos()):
                self.overlay_locked = not self.overlay_locked
                self.update()
                return

            if self._overlay_rect and self._overlay_rect.contains(event.pos()):
                self._dragging_overlay = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                return
                
            if self._sub_rect and self._sub_rect.contains(event.pos()):
                self._dragging_sub = True
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                return
            
            self.drawing = True
            self.start_point = self.get_image_coords(event.pos())
            self.end_point = self.start_point
            self.selection_rect = None
            
    def mouseMoveEvent(self, event: QMouseEvent):
        if self._dragging_overlay and self.scaled_w > 0 and self.scaled_h > 0:
            x_pct = (event.pos().x() - self.offset_x) / self.scaled_w
            y_pct = (event.pos().y() - self.offset_y) / self.scaled_h
            self.overlay_pos_pct[0] = max(0.0, min(1.0, x_pct))
            self.overlay_pos_pct[1] = max(0.0, min(1.0, y_pct))
            self.update()
            return

        if self._dragging_sub and self.scaled_w > 0 and self.scaled_h > 0:
            x_pct = (event.pos().x() - self.offset_x) / self.scaled_w
            y_pct = (event.pos().y() - self.offset_y) / self.scaled_h
            self.sub_pos_pct[0] = max(0.0, min(1.0, x_pct))
            self.sub_pos_pct[1] = max(0.0, min(1.0, y_pct))
            self.update()
            return

        if (self._overlay_rect and self._overlay_rect.contains(event.pos())) or \
           (self._sub_rect and self._sub_rect.contains(event.pos())):
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setCursor(Qt.CursorShape.CrossCursor)
            
        if self.drawing and self.original_pixmap:
            new_pos = self.get_image_coords(event.pos())
            if new_pos != self.end_point:
                self.end_point = new_pos
                self.update()

    def mouseReleaseEvent(self, event: QMouseEvent):
        if self._dragging_overlay:
            self._dragging_overlay = False
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self.overlay_drag_finished.emit()
            return

        if self._dragging_sub:
            self._dragging_sub = False
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            return

        if event.button() == Qt.MouseButton.LeftButton and self.drawing:
            self.drawing = False
            self.end_point = self.get_image_coords(event.pos())
            if self.start_point and self.end_point:
                x = min(self.start_point[0], self.end_point[0])
                y = min(self.start_point[1], self.end_point[1])
                w = abs(self.end_point[0] - self.start_point[0])
                h = abs(self.end_point[1] - self.start_point[1])
                if w > 5 and h > 5:
                    self.selection_rect = (x, y, w, h)
                    self.selection_changed.emit((x, y, w, h))
                else:
                    self.selection_rect = None
            self.update()
            
    def get_image_coords(self, widget_pos):
        if not self.original_pixmap or self.scale_factor <= 0:
            return (0, 0)
            
        img_x = (widget_pos.x() - self.offset_x) / self.scale_factor
        img_y = (widget_pos.y() - self.offset_y) / self.scale_factor
        
        pixmap_w = self.original_pixmap.width()
        pixmap_h = self.original_pixmap.height()
        
        img_x = max(0, min(pixmap_w - 1, img_x))
        img_y = max(0, min(pixmap_h - 1, img_y))
        
        return (int(img_x), int(img_y))
        
    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        
        painter.fillRect(self.rect(), QColor(26, 26, 26))
        
        if not self.original_pixmap or not self.scaled_pixmap:
            painter.setPen(QColor(100, 100, 100))
            font = QFont("Arial", 14)
            painter.setFont(font)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "🎬 Sem imagem carregada")
            painter.end()
            return
            
        painter.drawPixmap(self.offset_x, self.offset_y, self.scaled_pixmap)
        
        scale = self.scale_factor
        
        if self.selection_rect:
            x, y, w, h = self.selection_rect
            
            sx = int(x * scale) + self.offset_x
            sy = int(y * scale) + self.offset_y
            sw = int(w * scale)
            sh = int(h * scale)
            
            fill_color = QColor(self.color)
            fill_color.setAlpha(30)
            painter.fillRect(sx, sy, sw, sh, fill_color)
            
            pen = QPen(self.color, 2, Qt.PenStyle.SolidLine)
            painter.setPen(pen)
            painter.drawRect(sx, sy, sw, sh)
            
            corner_len = min(20, sw // 4, sh // 4)
            painter.setPen(QPen(QColor(255, 255, 255), 3))
            painter.drawLine(sx, sy + corner_len, sx, sy)
            painter.drawLine(sx, sy, sx + corner_len, sy)
            painter.drawLine(sx + sw - corner_len, sy, sx + sw, sy)
            painter.drawLine(sx + sw, sy, sx + sw, sy + corner_len)
            painter.drawLine(sx, sy + sh - corner_len, sx, sy + sh)
            painter.drawLine(sx, sy + sh, sx + corner_len, sy + sh)
            painter.drawLine(sx + sw - corner_len, sy + sh, sx + sw, sy + sh)
            painter.drawLine(sx + sw, sy + sh - corner_len, sx + sw, sy + sh)
            
            painter.setPen(QColor(255, 255, 255))
            font = QFont("Arial", 10, QFont.Weight.Bold)
            painter.setFont(font)
            
            label = f" {self.label_text}: {w}x{h}px "
            text_width = painter.fontMetrics().horizontalAdvance(label) + 20
            text_height = 24
            
            text_rect = QRect(sx + 5, sy - text_height - 2, text_width, text_height)
            if text_rect.y() < 0:
                text_rect.moveTop(sy + sh + 2)
            
            painter.fillRect(text_rect, QColor(0, 0, 0, 220))
            painter.setPen(QColor(255, 255, 255))
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignCenter, label)
        
        if self.drawing and self.start_point and self.end_point:
            x1, y1 = self.start_point
            x2, y2 = self.end_point
            
            sx1 = int(x1 * scale) + self.offset_x
            sy1 = int(y1 * scale) + self.offset_y
            sx2 = int(x2 * scale) + self.offset_x
            sy2 = int(y2 * scale) + self.offset_y
            
            rx = min(sx1, sx2)
            ry = min(sy1, sy2)
            rw = abs(sx2 - sx1)
            rh = abs(sy2 - sy1)
            
            pen = QPen(QColor(255, 255, 255), 1, Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawRect(rx, ry, rw, rh)
            
            img_w = abs(self.start_point[0] - self.end_point[0])
            img_h = abs(self.start_point[1] - self.end_point[1])
            painter.setPen(QColor(255, 255, 255, 200))
            font = QFont("Arial", 9)
            painter.setFont(font)
            painter.drawText(rx + 5, ry - 5, f"{img_w}x{img_h}px")
            
        if self.overlay_pixmap and self.original_pixmap:
            bg_w = self.original_pixmap.width()
            bg_h = self.original_pixmap.height()
            ref_h = 1080.0 if bg_w >= bg_h else 1920.0
            scale_ratio = bg_h / ref_h
            
            ow = int(self.overlay_pixmap.width() * (self.overlay_scale_pct / 100.0) * scale_ratio * self.scale_factor)
            oh = int(self.overlay_pixmap.height() * (self.overlay_scale_pct / 100.0) * scale_ratio * self.scale_factor)
            if ow > 0 and oh > 0:
                scaled_overlay = self.overlay_pixmap.scaled(ow, oh, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                
                cx = self.offset_x + int(self.overlay_pos_pct[0] * self.scaled_w)
                cy = self.offset_y + int(self.overlay_pos_pct[1] * self.scaled_h)
                
                ox = cx - ow // 2
                oy = cy - oh // 2
                
                self._overlay_rect = QRect(ox, oy, ow, oh)
                
                painter.drawPixmap(ox, oy, scaled_overlay)
                
                if self._dragging_overlay:
                    painter.setPen(QPen(QColor(0, 255, 255, 150), 2, Qt.PenStyle.DashLine))
                    painter.drawRect(self._overlay_rect)
                
                # Draw lock icon at top-right corner of overlay
                lock_size = 24
                lock_x = ox + ow - lock_size - 4
                lock_y = oy + 4
                self._lock_rect = QRect(lock_x, lock_y, lock_size, lock_size)
                
                # Lock background
                if self.overlay_locked:
                    painter.fillRect(self._lock_rect, QColor(30, 30, 30, 200))
                    painter.setPen(QPen(QColor(255, 200, 50), 2))
                    painter.drawRect(self._lock_rect)
                    # Draw locked padlock icon
                    lock_font = QFont("Arial", 13)
                    painter.setFont(lock_font)
                    painter.setPen(QColor(255, 200, 50))
                    painter.drawText(self._lock_rect, Qt.AlignmentFlag.AlignCenter, "🔒")
                else:
                    painter.fillRect(self._lock_rect, QColor(30, 30, 30, 200))
                    painter.setPen(QPen(QColor(100, 200, 255), 2))
                    painter.drawRect(self._lock_rect)
                    # Draw unlocked padlock icon
                    lock_font = QFont("Arial", 13)
                    painter.setFont(lock_font)
                    painter.setPen(QColor(100, 200, 255))
                    painter.drawText(self._lock_rect, Qt.AlignmentFlag.AlignCenter, "🔓")

        if self.subtitle_text and self.original_pixmap:
            display_font_size = max(8, int(self.sub_size * self.scale_factor))
            font_name = self.sub_font_name if hasattr(self, 'sub_font_name') else "Arial"
            is_bold = "Bold" in font_name
            clean_font_name = font_name.replace(" Bold", "").strip()
            font = QFont(clean_font_name, display_font_size, QFont.Weight.Bold if is_bold else QFont.Weight.Normal)
            painter.setFont(font)
            
            align_flags = Qt.AlignmentFlag.AlignCenter
            if self.sub_align == "Esquerda":
                align_flags = Qt.AlignmentFlag.AlignLeft
            elif self.sub_align == "Direita":
                align_flags = Qt.AlignmentFlag.AlignRight
            align_flags |= Qt.TextFlag.TextWordWrap
            
            box_w = int(self.scaled_w * 0.9)
            temp_rect = QRect(0, 0, box_w, 1000)
            bound_rect = painter.boundingRect(temp_rect, align_flags, self.subtitle_text)
            
            box_h = bound_rect.height()
            
            cx = self.offset_x + int(self.sub_pos_pct[0] * self.scaled_w)
            cy = self.offset_y + int(self.sub_pos_pct[1] * self.scaled_h)
            
            text_rect = QRect(cx - box_w // 2, cy - box_h // 2, box_w, box_h)
            
            self._sub_rect = text_rect.adjusted(-10, -10, 10, 10)
            
            if self.sub_color == "Branco":
                main_color = QColor(255, 255, 255)
                outline_color = QColor(0, 0, 0)
            else:
                main_color = QColor(0, 0, 0)
                outline_color = QColor(255, 255, 255)
            
            if self.sub_outline:
                painter.setPen(outline_color)
                offset = max(1, int(2 * self.scale_factor))
                for dx, dy in [(-offset,-offset), (offset,-offset), (-offset,offset), (offset,offset),
                               (0, offset), (0, -offset), (offset, 0), (-offset, 0)]:
                    painter.drawText(text_rect.translated(dx, dy), align_flags, self.subtitle_text)
            
            painter.setPen(main_color)
            painter.drawText(text_rect, align_flags, self.subtitle_text)
            
            if self._dragging_sub:
                painter.setPen(QPen(QColor(255, 255, 0, 150), 1, Qt.PenStyle.DashLine))
                painter.drawRect(text_rect)
        
        painter.end()


class MontageTab(QWidget):
    local_log_signal = pyqtSignal(str)
    local_finished_signal = pyqtSignal()

    def __init__(self, signals, log_func, job_queue=None, render_service=None, ffmpeg_wrapper=None):
        super().__init__()
        self.local_log_signal.connect(self._log)
        self.local_finished_signal.connect(self._reset_ui)
        self.signals = signals
        self.log_func = log_func
        self.job_queue = job_queue
        self.render_service = render_service
        self.ffmpeg_wrapper = ffmpeg_wrapper
        self.settings = QSettings("VideoForge", "MontageTab")

        self.videos_folder = ""
        self.output_folder = ""
        self.output_final_folder = ""
        self.background_path = ""
        self.background_image = None
        self.overlay_image_path = ""
        self.overlay_per_video = {}  # {video_name: {"pos": [x,y], "scale": value}}
        self.video_area = None
        self.subtitle_area = None
        self.video_files = []
        self.current_video_index = -1
        self.current_video_path = ""
        self.current_frame = None
        self.processing = False
        self.stop_flag = False

        # Playback state
        self._cap = None
        self._total_frames = 0
        self._fps = 30.0
        self._video_w = 0
        self._video_h = 0
        self._audio_info = "—"
        self._playing = False
        self._play_timer = None
        self._scrubbing = False

        self.legendas_file = ""
        self.subtitles_dict = {}

        self.init_ui()
        self.load_settings()

    # ─────────────────────────────────────────────
    def init_ui(self):
        from PyQt6.QtWidgets import QSizePolicy, QFrame, QScrollArea, QSplitter
        root = QVBoxLayout()
        root.setContentsMargins(0, 0, 0, 0)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setObjectName("MontageMainSplitter")
        self.splitter.setStyleSheet(
            "QSplitter::handle { background: #ffffff; width: 4px; }"
            "QSplitter::handle:hover { background: #3b82f6; }"
        )



        # ── CENTER: preview + timeline ───────────
        center = QWidget()
        center.setStyleSheet("background:#ffffff;")
        cl = QVBoxLayout(center)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)

        center_splitter = QSplitter(Qt.Orientation.Vertical)
        center_splitter.setObjectName("MontageCenterSplitter")
        center_splitter.setStyleSheet("QSplitter::handle { background: #cbd5e1; height: 4px; } QSplitter::handle:hover { background: #3b82f6; }")
        cl.addWidget(center_splitter)

        top_center_widget = QWidget()
        top_cl = QVBoxLayout(top_center_widget)
        top_cl.setContentsMargins(0, 0, 0, 0)
        top_cl.setSpacing(0)

        # Nav bar
        nav = QWidget()
        nav.setFixedHeight(52)
        nav.setStyleSheet("background:#f1f5f9; border-bottom:1px solid #cbd5e1;")
        nl = QHBoxLayout(nav)
        nl.setContentsMargins(10, 6, 10, 6)

        self.btn_prev_montage = QPushButton("◀")
        self.btn_prev_montage.setFixedSize(36, 36)
        self.btn_prev_montage.setEnabled(False)
        self.btn_prev_montage.setObjectName("ArrowBtn")
        self.btn_prev_montage.clicked.connect(self.prev_video)
        nl.addWidget(self.btn_prev_montage)

        name_box = QVBoxLayout()
        name_box.setSpacing(0)
        self.montage_video_name = QLabel("Nenhum vídeo carregado")
        self.montage_video_name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.montage_video_name.setStyleSheet(
            "color:#0f172a; font-weight:bold; font-size:13px;"
        )
        self.montage_video_name.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        name_box.addWidget(self.montage_video_name)
        self.montage_video_counter = QLabel("")
        self.montage_video_counter.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.montage_video_counter.setStyleSheet("color:#475569; font-size:11px;")
        name_box.addWidget(self.montage_video_counter)
        nl.addLayout(name_box, 1)

        self.btn_next_montage = QPushButton("▶")
        self.btn_next_montage.setFixedSize(36, 36)
        self.btn_next_montage.setEnabled(False)
        self.btn_next_montage.setObjectName("ArrowBtn")
        self.btn_next_montage.clicked.connect(self.next_video)
        nl.addWidget(self.btn_next_montage)
        top_cl.addWidget(nav)

        # ── Video preview (large, fills space) ──
        self.preview_label = InteractiveLabel(QColor(0, 255, 0), "Vídeo")
        self.preview_label.selection_changed.connect(self.on_area_selected)
        self.preview_label.overlay_drag_finished.connect(self.on_overlay_drag_finished)
        self.preview_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        # Removido min height para funcionar bem no splitter
        top_cl.addWidget(self.preview_label, 1)

        bottom_center_widget = QWidget()
        bottom_cl = QVBoxLayout(bottom_center_widget)
        bottom_cl.setContentsMargins(0, 0, 0, 0)
        bottom_cl.setSpacing(0)

        # ── Info bar ────────────────────────────
        info_bar = QWidget()
        info_bar.setFixedHeight(38)
        info_bar.setStyleSheet("background:#f1f5f9; border-top:1px solid #cbd5e1;")
        il = QHBoxLayout(info_bar)
        il.setContentsMargins(10, 0, 10, 0)
        il.setSpacing(14)

        for icon, attr in [
            ("🕐", "lbl_time"), ("📐", "lbl_res"),
            ("⚡", "lbl_fps"), ("🔊", "lbl_audio"), ("📝", "lbl_legend"),
        ]:
            w = QLabel(f"{icon} —")
            w.setStyleSheet("color:#475569; font-size:11px;")
            setattr(self, attr, w)
            il.addWidget(w)

        il.addStretch()

        # Mode radios
        self.mode_group = QButtonGroup()
        self.radio_video = QRadioButton("🎬 Vídeo")
        self.radio_video.setChecked(True)
        self.radio_video.setStyleSheet("color:#475569; font-size:11px;")
        self.radio_subtitle = QRadioButton("📝 Legenda")
        self.radio_subtitle.setStyleSheet("color:#475569; font-size:11px;")
        self.mode_group.addButton(self.radio_video)
        self.mode_group.addButton(self.radio_subtitle)
        self.radio_video.toggled.connect(self.on_mode_changed)
        il.addWidget(self.radio_video)
        il.addWidget(self.radio_subtitle)

        self.btn_clear = QPushButton("🗑 Limpar Área Atual")
        self.btn_clear.setFixedHeight(26)
        self.btn_clear.setObjectName("DangerBtn")
        self.btn_clear.clicked.connect(self.clear_current_area)
        il.addWidget(self.btn_clear)
        bottom_cl.addWidget(info_bar)

        # ── Timeline ────────────────────────────
        timeline_widget = QWidget()
        timeline_widget.setFixedHeight(36)
        timeline_widget.setStyleSheet("background:#ffffff;")
        tl = QHBoxLayout(timeline_widget)
        tl.setContentsMargins(10, 4, 10, 4)
        tl.setSpacing(8)

        self.btn_play = QPushButton("▶")
        self.btn_play.setFixedSize(28, 28)
        self.btn_play.setEnabled(False)
        self.btn_play.setObjectName("PrimaryBtn")
        self.btn_play.clicked.connect(self.toggle_play)
        tl.addWidget(self.btn_play)


        self.lbl_timecode = QLabel("00:00:00 de 00:00:00")
        self.lbl_timecode.setStyleSheet("color:#475569; font-size:11px; min-width:140px;")
        tl.addWidget(self.lbl_timecode)

        self.scrubber = QSlider(Qt.Orientation.Horizontal)
        self.scrubber.setMinimum(0)
        self.scrubber.setMaximum(1000)
        self.scrubber.setValue(0)
        self.scrubber.setEnabled(False)
        self.scrubber.setStyleSheet(
            "QSlider::groove:horizontal{height:4px;background:#cbd5e1;border-radius:2px;}"
            "QSlider::handle:horizontal{width:12px;height:12px;border-radius:6px;"
            "background:#3b82f6;margin:-4px 0;}"
            "QSlider::sub-page:horizontal{background:#3b82f6;border-radius:2px;}"
        )
        self.scrubber.sliderPressed.connect(self._on_scrub_start)
        self.scrubber.sliderReleased.connect(self._on_scrub_end)
        self.scrubber.valueChanged.connect(self._on_scrub_move)
        tl.addWidget(self.scrubber, 1)
        bottom_cl.addWidget(timeline_widget)

        # ── Thumbnail filmstrip ──────────────────
        strip_widget = QWidget()
        strip_widget.setFixedHeight(72)
        strip_widget.setStyleSheet("background:#e2e8f0; border-top:1px solid #f1f5f9;")
        strip_layout = QHBoxLayout(strip_widget)
        strip_layout.setContentsMargins(0, 0, 0, 0)

        self.strip_scroll = QScrollArea()
        self.strip_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.strip_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.strip_scroll.setWidgetResizable(True)
        self.strip_scroll.setStyleSheet("border:none; background:transparent;")
        self.strip_inner = QWidget()
        self.strip_inner.setStyleSheet("background:transparent;")
        self.strip_row = QHBoxLayout(self.strip_inner)
        self.strip_row.setSpacing(2)
        self.strip_row.setContentsMargins(4, 4, 4, 4)
        self.strip_row.addStretch()
        self.strip_scroll.setWidget(self.strip_inner)
        strip_layout.addWidget(self.strip_scroll)
        bottom_cl.addWidget(strip_widget)

        # ── Area info row ────────────────────────
        area_row = QWidget()
        area_row.setFixedHeight(30)
        area_row.setStyleSheet("background:#f1f5f9; border-top:1px solid #cbd5e1;")
        ar = QHBoxLayout(area_row)
        ar.setContentsMargins(14, 0, 14, 0)

        self.video_area_label = QLabel("✅ Vídeo: Não definido")
        self.video_area_label.setStyleSheet(
            "color:#ef4444; font-size:11px; font-weight:bold;"
        )
        ar.addWidget(self.video_area_label)
        ar.addStretch()
        self.subtitle_area_label = QLabel("📄 Legenda: Não definida")
        self.subtitle_area_label.setStyleSheet(
            "color:#f59e0b; font-size:11px; font-weight:bold;"
        )
        ar.addWidget(self.subtitle_area_label)
        ar.addStretch()
        self.status_label = QLabel("⏳ Aguardando: área do vídeo")
        self.status_label.setStyleSheet("color:#f59e0b; font-size:11px;")
        ar.addWidget(self.status_label)
        bottom_cl.addWidget(area_row)
        
        center_splitter.addWidget(top_center_widget)
        center_splitter.addWidget(bottom_center_widget)
        center_splitter.setSizes([600, 200])

        self.splitter.addWidget(center)

        # ── RIGHT: config panel ──────────────────
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setStyleSheet("QScrollArea { border: none; background: #f8fafc; }")

        right = QFrame()
        right.setStyleSheet("background:#f8fafc;")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(12, 12, 12, 12)
        rl.setSpacing(8)

        def _section(title):
            lbl = QLabel(title)
            lbl.setStyleSheet(
                "color:#6b7280; font-size:10px; font-weight:bold; margin-top:4px;"
            )
            rl.addWidget(lbl)

        def _folder_row(label, attr):
            _section(label)
            row = QHBoxLayout()
            row.setSpacing(4)
            entry = QLineEdit()
            entry.setReadOnly(True)
            entry.setPlaceholderText("—")
            entry.setStyleSheet(
                "background:#ffffff; color:#0f172a; border:1px solid #e2e8f0; "
                "border-radius:5px; padding:4px 6px; font-size:11px;"
            )
            btn = QPushButton("📁")
            btn.setFixedSize(28, 28)
            setattr(self, attr, entry)
            row.addWidget(entry, 1)
            row.addWidget(btn)
            rl.addLayout(row)
            return btn

        btn_v = _folder_row("⊞ Pasta do vídeo (entrada)", "entry_videos")
        btn_v.clicked.connect(self.select_videos_folder)
        btn_o = _folder_row("⊞ Pasta de saída", "entry_output")
        btn_o.clicked.connect(self.select_output_folder)
        btn_f = _folder_row("⊞ Pasta de saída final", "entry_final")
        btn_f.clicked.connect(self.select_final_folder)

        btn_l = _folder_row("📄 Arquivo de Legendas (.txt)", "entry_legendas")
        btn_l.clicked.connect(self.select_legendas_file)
        
        _section("✍️ Legenda Manual (Para Todos)")
        
        self.manual_subtitle_input = QTextEdit()
        self.manual_subtitle_input.setPlaceholderText("Digite a legenda para todos os vídeos...")
        self.manual_subtitle_input.setFixedHeight(50)
        self.manual_subtitle_input.setStyleSheet(
            "background:#ffffff; color:#0f172a; border:1px solid #e2e8f0; "
            "border-radius:5px; padding:4px 6px; font-size:11px;"
        )
        rl.addWidget(self.manual_subtitle_input)
        
        self.btn_apply_manual_sub = QPushButton("Aplicar para todos")
        self.btn_apply_manual_sub.setFixedHeight(28)
        self.btn_apply_manual_sub.setObjectName("PrimaryBtn")
        self.btn_apply_manual_sub.clicked.connect(self.apply_manual_subtitle_to_all)
        rl.addWidget(self.btn_apply_manual_sub)
        
        _section("🎨 Estilo da Legenda")
        
        sub_layout1 = QHBoxLayout()
        sub_layout1.addWidget(QLabel("Cor:", styleSheet="color:#475569; font-size:11px;"))
        self.combo_sub_color = QComboBox()
        self.combo_sub_color.addItems(["Branco", "Preto"])
        self.combo_sub_color.setStyleSheet("background:#e2e8f0; color:#0f172a; border-radius:3px;")
        self.combo_sub_color.currentTextChanged.connect(self.update_sub_style)
        sub_layout1.addWidget(self.combo_sub_color)
        rl.addLayout(sub_layout1)
        
        sub_layout2 = QHBoxLayout()
        self.check_sub_outline = QCheckBox("Contorno")
        self.check_sub_outline.setChecked(True)
        self.check_sub_outline.setStyleSheet("color:#475569; font-size:11px;")
        self.check_sub_outline.toggled.connect(self.update_sub_style)
        sub_layout2.addWidget(self.check_sub_outline)
        
        sub_layout2.addWidget(QLabel("Tam:", styleSheet="color:#475569; font-size:11px;"))
        from PyQt6.QtWidgets import QSpinBox
        self.spin_sub_size = QSpinBox()
        self.spin_sub_size.setRange(10, 150)
        self.spin_sub_size.setValue(40)
        self.spin_sub_size.setStyleSheet("background:#e2e8f0; color:#0f172a; border-radius:3px;")
        self.spin_sub_size.valueChanged.connect(self.update_sub_style)
        sub_layout2.addWidget(self.spin_sub_size)
        rl.addLayout(sub_layout2)
        
        sub_layout3 = QHBoxLayout()
        sub_layout3.addWidget(QLabel("Alinhamento:", styleSheet="color:#475569; font-size:11px;"))
        self.combo_sub_align = QComboBox()
        self.combo_sub_align.addItems(["Centro", "Esquerda", "Direita"])
        self.combo_sub_align.setStyleSheet("background:#e2e8f0; color:#0f172a; border-radius:3px;")
        self.combo_sub_align.currentTextChanged.connect(self.update_sub_style)
        sub_layout3.addWidget(self.combo_sub_align)
        rl.addLayout(sub_layout3)
        
        sub_layout4 = QHBoxLayout()
        sub_layout4.addWidget(QLabel("Fonte:", styleSheet="color:#475569; font-size:11px;"))
        self.combo_sub_font = QComboBox()
        self.combo_sub_font.addItems([
            "Arial",
            "Arial Bold",
            "Impact",
            "Verdana",
            "Tahoma",
            "Trebuchet MS",
            "Georgia",
            "Times New Roman",
            "Courier New",
            "Comic Sans MS",
            "Calibri",
            "Roboto",
            "Open Sans",
            "Oswald",
            "Montserrat",
            "Lato",
            "Raleway",
            "Bebas Neue",
            "Anton",
        ])
        self.combo_sub_font.setStyleSheet("background:#e2e8f0; color:#0f172a; border-radius:3px;")
        self.combo_sub_font.currentTextChanged.connect(self.update_sub_style)
        sub_layout4.addWidget(self.combo_sub_font)
        rl.addLayout(sub_layout4)

        hint = QLabel("Arraste o texto no preview para reposicionar.")
        hint.setStyleSheet("color:#6b7280; font-size:9px; font-style:italic;")
        rl.addWidget(hint)

        bg_header_layout = QHBoxLayout()
        bg_lbl = QLabel("⚙ Background")
        bg_lbl.setStyleSheet("color:#6b7280; font-size:10px; font-weight:bold; margin-top:4px;")
        bg_header_layout.addWidget(bg_lbl)
        
        self.check_use_bg = QCheckBox("Usar")
        self.check_use_bg.setChecked(True)
        self.check_use_bg.setStyleSheet("color:#475569; font-size:11px; margin-top:4px;")
        self.check_use_bg.toggled.connect(self.check_ready)
        # Also trigger a preview update when toggled
        self.check_use_bg.toggled.connect(lambda: self._show_frame(self.current_frame) if self.current_frame is not None else None)
        
        bg_header_layout.addWidget(self.check_use_bg)
        bg_header_layout.addStretch()
        rl.addLayout(bg_header_layout)
        self.btn_background = QPushButton("🖼 Importar Background")
        self.btn_background.setFixedHeight(36)
        self.btn_background.setObjectName("PrimaryBtn")
        self.btn_background.clicked.connect(self.import_background)
        rl.addWidget(self.btn_background)

        self.bg_label = QLabel("Nenhum background")
        self.bg_label.setWordWrap(True)
        self.bg_label.setStyleSheet("color:#6b7280; font-size:10px;")
        rl.addWidget(self.bg_label)


        _section("🖼 Imagem Sobreposta")
        
        overlay_btn_layout = QHBoxLayout()
        self.btn_overlay = QPushButton("🖼 Importar")
        self.btn_overlay.setFixedHeight(36)
        self.btn_overlay.setObjectName("PrimaryBtn")
        self.btn_overlay.clicked.connect(self.import_overlay)
        overlay_btn_layout.addWidget(self.btn_overlay)
        
        self.btn_remove_overlay = QPushButton("❌ Remover")
        self.btn_remove_overlay.setFixedHeight(36)
        self.btn_remove_overlay.setObjectName("DangerBtn")
        self.btn_remove_overlay.clicked.connect(self.remove_overlay)
        overlay_btn_layout.addWidget(self.btn_remove_overlay)
        
        rl.addLayout(overlay_btn_layout)

        self.overlay_label = QLabel("Nenhuma imagem")
        self.overlay_label.setWordWrap(True)
        self.overlay_label.setStyleSheet("color:#6b7280; font-size:10px;")
        rl.addWidget(self.overlay_label)

        overlay_scale_row = QHBoxLayout()
        overlay_scale_row.addWidget(QLabel("Tamanho:", styleSheet="color:#334155; font-size:11px;"))
        self.slider_overlay_scale = QSlider(Qt.Orientation.Horizontal)
        self.slider_overlay_scale.setMinimum(10)
        self.slider_overlay_scale.setMaximum(300)
        self.slider_overlay_scale.setValue(100)
        self.slider_overlay_scale.setStyleSheet(
            "QSlider::groove:horizontal{height:4px;background:#e2e8f0;border-radius:2px;}"
            "QSlider::handle:horizontal{width:14px;height:14px;border-radius:7px;"
            "background:#10b981;margin:-5px 0;}"
            "QSlider::sub-page:horizontal{background:#10b981;border-radius:2px;}"
        )
        self.slider_overlay_scale.valueChanged.connect(self.update_overlay_scale)
        overlay_scale_row.addWidget(self.slider_overlay_scale)
        rl.addLayout(overlay_scale_row)

        _section("⚙ Exportação")

        preset_row = QHBoxLayout()
        preset_lbl = QLabel("Preset:")
        preset_lbl.setStyleSheet("color:#334155; font-size:11px;")
        preset_row.addWidget(preset_lbl)
        self.combo_preset = QComboBox()
        self.combo_preset.addItems(["Custom", "YouTube (16:9)", "TikTok (9:16)", "Instagram Reels (9:16)"])
        self.combo_preset.setStyleSheet("background:#ffffff; color:#0f172a; border-radius:4px;")
        preset_row.addWidget(self.combo_preset)
        rl.addLayout(preset_row)

        codec_row = QHBoxLayout()
        codec_lbl = QLabel("Codec/GPU:")
        codec_lbl.setStyleSheet("color:#334155; font-size:11px;")
        codec_row.addWidget(codec_lbl)
        self.combo_codec = QComboBox()
        self.combo_codec.addItem("H.264 (CPU)", "libx264")
        self.combo_codec.setStyleSheet("background:#ffffff; color:#0f172a; border-radius:4px;")
        
        # Popula encoders GPU se disponíveis
        if self.ffmpeg_wrapper:
            for encoder in self.ffmpeg_wrapper.gpu_encoders:
                if encoder == "h264_nvenc":
                    self.combo_codec.addItem("NVIDIA H.264 (GPU)", "h264_nvenc")
                elif encoder == "h264_qsv":
                    self.combo_codec.addItem("Intel H.264 (GPU)", "h264_qsv")
                elif encoder == "h264_amf":
                    self.combo_codec.addItem("AMD H.264 (GPU)", "h264_amf")
                elif encoder == "h264_videotoolbox":
                    self.combo_codec.addItem("Apple H.264 (GPU)", "h264_videotoolbox")
                    
        codec_row.addWidget(self.combo_codec)
        rl.addLayout(codec_row)

        crf_row = QHBoxLayout()
        crf_lbl = QLabel("Qualidade (CRF):")
        crf_lbl.setStyleSheet("color:#334155; font-size:11px;")
        crf_row.addWidget(crf_lbl)
        self.quality_spin = QSpinBox()
        self.quality_spin.setMinimum(1)
        self.quality_spin.setMaximum(51)
        self.quality_spin.setValue(18)
        self.quality_spin.setStyleSheet(
            "background:#ffffff; color:#0f172a; border:1px solid #e2e8f0; "
            "border-radius:4px; padding:2px;"
        )
        crf_row.addWidget(self.quality_spin)
        rl.addLayout(crf_row)
        
        self.check_remove_metadata = QCheckBox("Remover todos os metadados")
        self.check_remove_metadata.setChecked(True)
        self.check_remove_metadata.setStyleSheet("color:#475569; font-size:11px; margin-top:4px;")
        rl.addWidget(self.check_remove_metadata)
        
        rl.addStretch()

        self.progress = QProgressBar()
        self.progress.setFixedHeight(6)
        self.progress.setVisible(False)
        self.progress.setStyleSheet(
            "QProgressBar{background:#ffffff;border-radius:3px;}"
            "QProgressBar::chunk{background:#3b82f6;border-radius:3px;}"
        )
        rl.addWidget(self.progress)

        self.btn_process = QPushButton("🎬 Gerar Vídeos com Background")
        self.btn_process.setFixedHeight(46)
        self.btn_process.setEnabled(False)
        self.btn_process.setObjectName("PrimaryBtn")
        self.btn_process.clicked.connect(self.toggle_processing)
        rl.addWidget(self.btn_process)

        self.btn_capcut = QPushButton("⚡ CapCut Automático")
        self.btn_capcut.setFixedHeight(46)
        self.btn_capcut.setEnabled(False)
        self.btn_capcut.setObjectName("AccentBtn")
        self.btn_capcut.setStyleSheet("background-color: #8b5cf6; color: #ffffff; font-weight: bold; border-radius: 8px;")
        self.btn_capcut.clicked.connect(self.start_capcut_processing)
        rl.addWidget(self.btn_capcut)

        right_scroll.setWidget(right)
        self.splitter.addWidget(right_scroll)
        self.splitter.setSizes([200, 800, 250])
        self.splitter.setCollapsible(0, False)
        self.splitter.setCollapsible(1, False)
        self.splitter.setCollapsible(2, False)

        root.addWidget(self.splitter)
        self.setLayout(root)

    # ─── helpers ─────────────────────────────────
    def _log(self, msg):
        self.log_func(msg)

    def _reset_ui(self):
        self.processing = False
        self.btn_process.setText("🎬 Gerar Vídeos com Background")
        self.btn_process.setObjectName("PrimaryBtn")
        if hasattr(self, 'btn_capcut'):
            self.btn_capcut.setText("⚡ CapCut Automático")
        self.progress.setVisible(False)

    def _fmt_time(self, frames, fps):
        if fps <= 0:
            return "00:00:00"
        secs = int(frames / fps)
        h, m, s = secs // 3600, (secs % 3600) // 60, secs % 60
        return f"{h:02d}:{m:02d}:{s:02d}"

    def _update_info_bar(self):
        if self._cap:
            pos = int(self._cap.get(cv2.CAP_PROP_POS_FRAMES))
        else:
            pos = 0
        cur_t = self._fmt_time(pos, self._fps)
        tot_t = self._fmt_time(self._total_frames, self._fps)
        self.lbl_time.setText(f"🕐 {cur_t} de {tot_t}")
        self.lbl_res.setText(f"📐 {self._video_w}x{self._video_h}")
        self.lbl_fps.setText(f"⚡ {self._fps:.2f} FPS")
        self.lbl_audio.setText(f"🔊 {self._audio_info}")
        self.lbl_timecode.setText(f"{cur_t} de {tot_t}")

    # ─── video navigation ────────────────────────
    def load_videos(self):
        if not self.videos_folder:
            return
        exts = ('.mp4', '.avi', '.mov', '.mkv')
        self.video_files = sorted(
            [f for f in os.listdir(self.videos_folder) if f.lower().endswith(exts)]
        )
        if self.video_files:
            self.current_video_index = 0
            self.load_current_video()
            self.update_nav_buttons()
            self._log(f"📹 {len(self.video_files)} vídeo(s) encontrado(s)")
        else:
            self.current_video_index = -1
            self.update_nav_buttons()

    def _save_current_overlay_state(self):
        """Save overlay state for the current video before switching."""
        if 0 <= self.current_video_index < len(self.video_files):
            name = self.video_files[self.current_video_index]
            if name in self.overlay_per_video:
                self.overlay_per_video[name]["pos"] = list(self.preview_label.overlay_pos_pct)

    def load_current_video(self):
        if self._cap:
            self._cap.release()
            self._cap = None
        self._stop_play()

        if 0 <= self.current_video_index < len(self.video_files):
            name = self.video_files[self.current_video_index]
            self.current_video_path = os.path.join(self.videos_folder, name)
            self.montage_video_name.setText(f"📹 {name}")
            self.montage_video_counter.setText(
                f"Vídeo {self.current_video_index + 1} de {len(self.video_files)}"
            )
            cap = cv2.VideoCapture(self.current_video_path)
            if cap.isOpened():
                self._cap = cap
                self._total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
                self._fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
                self._video_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                self._video_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                self._audio_info = "AAC"
                ret, frame = cap.read()
                if ret:
                    self.current_frame = frame
                    self._show_frame(frame)
                cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                self.scrubber.setEnabled(True)
                self.btn_play.setEnabled(True)
                self._update_info_bar()
                
                # Load global scale ALWAYS
                global_scale = self.settings.value("overlay_scale", 100, type=int)
                self.preview_label.overlay_scale_pct = global_scale
                self.slider_overlay_scale.blockSignals(True)
                self.slider_overlay_scale.setValue(global_scale)
                self.slider_overlay_scale.blockSignals(False)

                # Load per-video overlay pos if available
                if name in self.overlay_per_video:
                    pv = self.overlay_per_video[name]
                    self.preview_label.overlay_pos_pct = list(pv["pos"])
                else:
                    # Use global values
                    global_pos_x = self.settings.value("overlay_pos_x", 0.5, type=float)
                    global_pos_y = self.settings.value("overlay_pos_y", 0.5, type=float)
                    self.preview_label.overlay_pos_pct = [global_pos_x, global_pos_y]
                
                # Setup subtitles if available
                # Tenta buscar pelo nome completo e pelo nome sem extensão
                name_no_ext = os.path.splitext(name)[0]
                sub = self.subtitles_dict.get(name) or self.subtitles_dict.get(name_no_ext)
                if sub:
                    self.lbl_legend.setText("📝 Legenda Ativa")
                    self.preview_label.subtitle_text = sub
                else:
                    self.lbl_legend.setText("📝 Sem Legendas")
                    self.preview_label.subtitle_text = None
                
                self._build_thumbnail_strip()
            self.check_ready()
        else:
            self.montage_video_name.setText("Nenhum vídeo carregado")
            self.montage_video_counter.setText("")
            self.btn_play.setEnabled(False)
            self.scrubber.setEnabled(False)
            if self.background_image is not None:
                self.show_background_only()

    def _show_frame(self, frame):
        use_bg = self.check_use_bg.isChecked() if hasattr(self, 'check_use_bg') else True
        if use_bg and self.background_image is not None and self.video_area:
            result = self.background_image.copy()
            bg_h, bg_w = result.shape[:2]
            vx, vy, vw, vh = self.video_area
            fh, fw = frame.shape[:2]
            scale = min(vw / fw, vh / fh)
            nw, nh = int(fw * scale), int(fh * scale)
            ox = max(0, min(vx + (vw - nw) // 2, bg_w - nw))
            oy = max(0, min(vy + (vh - nh) // 2, bg_h - nh))
            nw = min(nw, bg_w - ox)
            nh = min(nh, bg_h - oy)
            if nw > 0 and nh > 0:
                result[oy:oy+nh, ox:ox+nw] = cv2.resize(frame, (nw, nh))
            display = result
        elif use_bg and self.background_image is not None:
            display = self.background_image
        else:
            display = frame

        rgb = cv2.cvtColor(display, cv2.COLOR_BGR2RGB)
        h, w, ch = rgb.shape
        img = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888)
        self.preview_label.setPixmap(QPixmap.fromImage(img))

    def _build_thumbnail_strip(self):
        for i in reversed(range(self.strip_row.count())):
            item = self.strip_row.itemAt(i)
            if item and item.widget():
                item.widget().deleteLater()
        while self.strip_row.count():
            self.strip_row.takeAt(0)

        if not self._cap or self._total_frames <= 0:
            return

        N = 12
        indices = [int(i * self._total_frames / N) for i in range(N)]
        for idx in indices:
            self._cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ret, frame = self._cap.read()
            if not ret:
                continue
            thumb_h = 62
            thumb_w = int(frame.shape[1] * thumb_h / frame.shape[0])
            small = cv2.resize(frame, (thumb_w, thumb_h))
            rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
            img = QImage(rgb.data, thumb_w, thumb_h, thumb_w * 3, QImage.Format.Format_RGB888)
            lbl = QLabel()
            lbl.setFixedSize(thumb_w, thumb_h)
            lbl.setPixmap(QPixmap.fromImage(img))
            lbl.setStyleSheet("border:1px solid #f1f5f9;")
            pos_idx = idx
            lbl.mousePressEvent = lambda e, p=pos_idx: self._seek_to(p)
            self.strip_row.addWidget(lbl)
        self.strip_row.addStretch()
        self._cap.set(cv2.CAP_PROP_POS_FRAMES, 0)

    def prev_video(self):
        if self.current_video_index > 0:
            self._save_current_overlay_state()
            self.current_video_index -= 1
            self.load_current_video()
            self.update_nav_buttons()

    def next_video(self):
        if self.current_video_index < len(self.video_files) - 1:
            self._save_current_overlay_state()
            self.current_video_index += 1
            self.load_current_video()
            self.update_nav_buttons()

    def update_nav_buttons(self):
        self.btn_prev_montage.setEnabled(self.current_video_index > 0)
        self.btn_next_montage.setEnabled(
            self.current_video_index < len(self.video_files) - 1
        )

    # ─── playback ────────────────────────────────
    def toggle_play(self):
        if self._playing:
            self._stop_play()
        else:
            self._start_play()

    def _start_play(self):
        if not self._cap:
            return
        self._playing = True
        self.btn_play.setText("⏸")
        self.btn_play.setObjectName("DangerBtn")
        from PyQt6.QtCore import QTimer
        self._play_timer = QTimer()
        interval = max(16, int(1000 / self._fps))
        self._play_timer.setInterval(interval)
        self._play_timer.timeout.connect(self._next_frame)
        self._play_timer.start()

    def _stop_play(self):
        self._playing = False
        if self._play_timer:
            self._play_timer.stop()
            self._play_timer = None
        self.btn_play.setText("▶")
        self.btn_play.setObjectName("PrimaryBtn")

    def _next_frame(self):
        if not self._cap:
            return
        pos = int(self._cap.get(cv2.CAP_PROP_POS_FRAMES))
        if pos >= self._total_frames:
            self._cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            self._stop_play()
            return
        ret, frame = self._cap.read()
        if ret:
            self.current_frame = frame
            self._show_frame(frame)
            new_pos = int(self._cap.get(cv2.CAP_PROP_POS_FRAMES))
            self._scrubbing = True
            if self._total_frames > 0:
                self.scrubber.setValue(int(new_pos * 1000 / self._total_frames))
            self._scrubbing = False
            self._update_info_bar()

    def _on_scrub_start(self):
        self._scrubbing = True
        if self._playing:
            self._stop_play()

    def _on_scrub_end(self):
        if not self._cap:
            return
        frame_idx = int(self.scrubber.value() * self._total_frames / 1000)
        self._seek_to(frame_idx)
        self._scrubbing = False

    def _on_scrub_move(self, value):
        if not self._scrubbing or not self._cap:
            return
        frame_idx = int(value * self._total_frames / 1000)
        self._seek_to(frame_idx)

    def _seek_to(self, frame_idx):
        if not self._cap:
            return
        self._cap.set(cv2.CAP_PROP_POS_FRAMES, frame_idx)
        ret, frame = self._cap.read()
        if ret:
            self.current_frame = frame
            self._show_frame(frame)
            self._update_info_bar()
            if self._total_frames > 0:
                prev = self._scrubbing
                self._scrubbing = True
                self.scrubber.setValue(int(frame_idx * 1000 / self._total_frames))
                self._scrubbing = prev

    # ─── style ───────────────────────────────────
    def update_sub_style(self):
        self.preview_label.sub_color = self.combo_sub_color.currentText()
        self.preview_label.sub_outline = self.check_sub_outline.isChecked()
        self.preview_label.sub_size = self.spin_sub_size.value()
        self.preview_label.sub_align = self.combo_sub_align.currentText()
        self.preview_label.sub_font_name = self.combo_sub_font.currentText()
        
        # Refresh the preview frame to show the change immediately
        if self.current_frame is not None:
            self._show_frame(self.current_frame)
        self.preview_label.repaint()
        
        # Save to settings
        self.settings.setValue("sub_color", self.preview_label.sub_color)
        self.settings.setValue("sub_outline", self.preview_label.sub_outline)
        self.settings.setValue("sub_size", self.preview_label.sub_size)
        self.settings.setValue("sub_align", self.preview_label.sub_align)
        self.settings.setValue("sub_font_name", self.preview_label.sub_font_name)

    # ─── folders ─────────────────────────────────
    def select_videos_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Pasta de vídeos")
        if folder:
            self.videos_folder = folder
            self.entry_videos.setText(folder)
            self.settings.setValue("videos_folder", folder)
            self.load_videos()
            self.check_ready()

    def select_output_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Pasta de saída")
        if folder:
            self.output_folder = folder
            self.entry_output.setText(folder)
            self.settings.setValue("output_folder", folder)
            self.check_ready()

    def select_final_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Pasta de saída final")
        if folder:
            self.output_final_folder = folder
            self.entry_final.setText(folder)
            self.settings.setValue("output_final_folder", folder)
            self.check_ready()

    def select_legendas_file(self):
        file_path, _ = QFileDialog.getOpenFileName(self, "Selecionar Arquivo de Legendas", "", "Text Files (*.txt);;All Files (*)")
        if file_path:
            self.legendas_file = file_path
            self.entry_legendas.setText(file_path)
            self.settings.setValue("last_legendas_file", file_path)
            self.load_legendas_file(file_path)
            self.load_current_video() # reload subtitle for current video
            self.check_ready()

    def load_legendas_file(self, file_path):
        self.subtitles_dict.clear()
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                content = f.read()
            
            blocks = []
            current_header = None
            current_content = []
            for line in content.splitlines():
                line_str = line.strip()
                is_header = False
                if line_str.startswith("--- ") and line_str.endswith(" ---"):
                    is_header = True
                elif "Vídeo:" in line or "Video:" in line:
                    parts = line.split(":", 1)
                    prefix = parts[0].strip().lower()
                    if "vídeo" in prefix or "video" in prefix:
                        is_header = True
                
                if is_header:
                    if current_header is not None:
                        blocks.append((current_header, current_content))
                    current_header = line
                    current_content = []
                else:
                    if current_header is not None:
                        current_content.append(line)
            if current_header is not None:
                blocks.append((current_header, current_content))
                
            for header, content_lines in blocks:
                # Extract video name from header
                # Ex: "--- Vídeo: video1.mp4 ---" -> "video1.mp4"
                vname = header.replace("---", "").replace("Vídeo:", "").replace("Video:", "").strip()
                text = "\n".join(content_lines).strip()
                if text and text != "(sem texto)":
                    self.subtitles_dict[vname] = text
                    
            self._log(f"Legendas carregadas: {len(self.subtitles_dict)} vídeos encontrados no arquivo.")
        except Exception as e:
            self._log(f"Erro ao ler legendas: {str(e)}")

    def apply_manual_subtitle_to_all(self):
        text = self.manual_subtitle_input.toPlainText().strip()
        if not text:
            QMessageBox.warning(self, "Aviso", "Digite um texto para a legenda!")
            return
            
        if not self.video_files:
            QMessageBox.warning(self, "Aviso", "Nenhum vídeo carregado! Selecione a pasta de vídeos primeiro.")
            return
            
        for name in self.video_files:
            self.subtitles_dict[name] = text
            name_no_ext = os.path.splitext(name)[0]
            self.subtitles_dict[name_no_ext] = text
            
        self._log(f"✅ Legenda manual aplicada para {len(self.video_files)} vídeo(s).")
        self.entry_legendas.setText("Legenda Manual Ativa")
        self.load_current_video()
        self.check_ready()
        QMessageBox.information(self, "Sucesso", "Legenda aplicada a todos os vídeos carregados!")

    # ─── background ──────────────────────────────
    def import_background(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self, "Selecionar Background", "",
            "Imagens (*.jpg *.jpeg *.png *.bmp);;Todos (*.*)"
        )
        if file_path:
            img = cv2.imread(file_path)
            if img is not None:
                self.background_path = file_path
                self.background_image = img
                n = os.path.basename(file_path)
                self.bg_label.setText(f"✅ {n} ({img.shape[1]}x{img.shape[0]})")
                self.bg_label.setStyleSheet("color:#22c55e; font-size:10px;")
                self.settings.setValue("background_path", file_path)
                if self.current_frame is not None:
                    self._show_frame(self.current_frame)
                else:
                    self.show_background_only()
                self.check_ready()
            else:
                QMessageBox.critical(self, "Erro", "Não foi possível carregar a imagem!")

    def import_overlay(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self, "Selecionar Imagem Sobreposta", "",
            "Imagens (*.png *.jpg *.jpeg *.bmp);;Todos (*.*)"
        )
        if file_path:
            img = QPixmap(file_path)
            if not img.isNull():
                self.overlay_image_path = file_path
                self.overlay_label.setText(f"✅ {os.path.basename(file_path)}")
                self.overlay_label.setStyleSheet("color:#10b981; font-size:10px;")
                self.settings.setValue("overlay_path", file_path)
                self.preview_label.overlay_pixmap = img
                if self.current_frame is not None and self.background_image is not None:
                    self._show_frame(self.current_frame)
                elif self.background_image is not None:
                    self.show_background_only()
            else:
                QMessageBox.critical(self, "Erro", "Não foi possível carregar a imagem!")

    def remove_overlay(self):
        self.overlay_image_path = ""
        self.settings.setValue("overlay_path", "")
        self.overlay_label.setText("Nenhuma imagem")
        self.overlay_label.setStyleSheet("color:#6b7280; font-size:10px;")
        self.preview_label.overlay_pixmap = None
        self.preview_label.update()
        if self.current_frame is not None and self.background_image is not None:
            self._show_frame(self.current_frame)
        elif self.background_image is not None:
            self.show_background_only()

    def update_overlay_scale(self, value):
        self.preview_label.overlay_scale_pct = value
        self.settings.setValue("overlay_scale", value)
        self.preview_label.update()

    def on_overlay_drag_finished(self):
        """Called when the user finishes dragging the overlay image."""
        if self.preview_label.overlay_locked:
            # Locked: save as global position for all videos
            self.settings.setValue("overlay_pos_x", self.preview_label.overlay_pos_pct[0])
            self.settings.setValue("overlay_pos_y", self.preview_label.overlay_pos_pct[1])
        else:
            # Unlocked: save only for current video
            if 0 <= self.current_video_index < len(self.video_files):
                name = self.video_files[self.current_video_index]
                if name not in self.overlay_per_video:
                    self.overlay_per_video[name] = {
                        "pos": list(self.preview_label.overlay_pos_pct)
                    }
                else:
                    self.overlay_per_video[name]["pos"] = list(self.preview_label.overlay_pos_pct)

    def show_background_only(self):
        if self.background_image is not None:
            rgb = cv2.cvtColor(self.background_image, cv2.COLOR_BGR2RGB)
            h, w, ch = rgb.shape
            img = QImage(rgb.data, w, h, ch * w, QImage.Format.Format_RGB888)
            self.preview_label.setPixmap(QPixmap.fromImage(img))

    # ─── area selection ──────────────────────────
    def on_mode_changed(self):
        if self.radio_video.isChecked():
            self.preview_label.color = QColor(0, 255, 0)
            self.preview_label.label_text = "Vídeo"
            self.preview_label.selection_rect = self.video_area
        else:
            self.preview_label.color = QColor(255, 165, 0)
            self.preview_label.label_text = "Legenda"
            self.preview_label.selection_rect = self.subtitle_area
        self.preview_label.update()

    def on_area_selected(self, rect):
        if self.radio_video.isChecked():
            self.video_area = rect
            self.video_area_label.setText(
                f"✅ Vídeo: {rect[2]}x{rect[3]}px em ({rect[0]},{rect[1]})"
            )
            self.video_area_label.setStyleSheet("color:#22c55e; font-size:11px; font-weight:bold;")
            if self.current_frame is not None and self.background_image is not None:
                self._show_frame(self.current_frame)
        else:
            self.subtitle_area = rect
            self.subtitle_area_label.setText(
                f"📄 Legenda: {rect[2]}x{rect[3]}px em ({rect[0]},{rect[1]})"
            )
            self.subtitle_area_label.setStyleSheet(
                "color:#f59e0b; font-size:11px; font-weight:bold;"
            )
        self.check_ready()

    def clear_current_area(self):
        if self.radio_video.isChecked():
            self.video_area = None
            self.video_area_label.setText("✅ Vídeo: Não definido")
            self.video_area_label.setStyleSheet("color:#ef4444; font-size:11px; font-weight:bold;")
        else:
            self.subtitle_area = None
            self.subtitle_area_label.setText("📄 Legenda: Não definida")
            self.subtitle_area_label.setStyleSheet(
                "color:#f59e0b; font-size:11px; font-weight:bold;"
            )
        self.preview_label.selection_rect = None
        self.preview_label.update()
        if self.current_frame is not None and self.background_image is not None:
            self._show_frame(self.current_frame)
        elif self.background_image is not None:
            self.show_background_only()
        self.check_ready()

    def check_ready(self):
        use_bg = self.check_use_bg.isChecked() if hasattr(self, 'check_use_bg') else True
        ready = bool(
            self.videos_folder and
            self.output_folder and
            (not use_bg or (self.background_image is not None and self.video_area is not None)) and
            len(self.video_files) > 0
        )
        self.btn_process.setEnabled(ready)
        
        capcut_ready = bool(
            self.videos_folder and
            self.output_folder and
            len(self.video_files) > 0
        )
        if hasattr(self, 'btn_capcut'):
            self.btn_capcut.setEnabled(capcut_ready)
        if ready:
            self.status_label.setText("✅ Pronto para processar!")
            self.status_label.setStyleSheet("color:#22c55e; font-size:11px;")
        else:
            missing = []
            if not self.videos_folder:
                missing.append("pasta de vídeos")
            if not self.output_folder:
                missing.append("pasta de saída")
            if use_bg and self.background_image is None:
                missing.append("background")
            if use_bg and not self.video_area:
                missing.append("área do vídeo")
            self.status_label.setText("⏳ Aguardando: " + ", ".join(missing))
            self.status_label.setStyleSheet("color:#f59e0b; font-size:11px;")

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Left:
            self.prev_video()
        elif event.key() == Qt.Key.Key_Right:
            self.next_video()
        elif event.key() == Qt.Key.Key_Space:
            self.toggle_play()

    # ─── settings ────────────────────────────────
    def load_settings(self):
        vf = self.settings.value("videos_folder", "")
        if vf and os.path.isdir(vf):
            self.videos_folder = vf
            self.entry_videos.setText(vf)
            self.load_videos()

        of = self.settings.value("output_folder", "")
        if of and os.path.isdir(of):
            self.output_folder = of
            self.entry_output.setText(of)

        ff = self.settings.value("output_final_folder", "")
        if ff and os.path.isdir(ff):
            self.output_final_folder = ff
            self.entry_final.setText(ff)

        bp = self.settings.value("background_path", "")
        if bp and os.path.isfile(bp):
            img = cv2.imread(bp)
            if img is not None:
                self.background_path = bp
                self.background_image = img
                n = os.path.basename(bp)
                self.bg_label.setText(f"✅ {n} ({img.shape[1]}x{img.shape[0]})")
                self.bg_label.setStyleSheet("color:#22c55e; font-size:10px;")

        op = self.settings.value("overlay_path", "")
        if op and os.path.isfile(op):
            img = QPixmap(op)
            if not img.isNull():
                self.overlay_image_path = op
                self.overlay_label.setText(f"✅ {os.path.basename(op)}")
                self.overlay_label.setStyleSheet("color:#10b981; font-size:10px;")
                self.preview_label.overlay_pixmap = img
        
        oscale = self.settings.value("overlay_scale", 100, type=int)
        self.slider_overlay_scale.setValue(oscale)
        self.preview_label.overlay_scale_pct = oscale

        opos_x = self.settings.value("overlay_pos_x", 0.5, type=float)
        opos_y = self.settings.value("overlay_pos_y", 0.5, type=float)
        self.preview_label.overlay_pos_pct = [opos_x, opos_y]

        last_legendas = self.settings.value("last_legendas_file", "")
        if last_legendas and os.path.exists(last_legendas):
            self.legendas_file = last_legendas
            self.entry_legendas.setText(self.legendas_file)
            self.load_legendas_file(self.legendas_file)

        sub_color = self.settings.value("sub_color", "Branco")
        self.combo_sub_color.setCurrentText(sub_color)
        
        sub_outline = self.settings.value("sub_outline", True, type=bool)
        self.check_sub_outline.setChecked(sub_outline)
        
        sub_size = self.settings.value("sub_size", 40, type=int)
        self.spin_sub_size.setValue(sub_size)
        
        sub_align = self.settings.value("sub_align", "Centro")
        self.combo_sub_align.setCurrentText(sub_align)

        sub_font = self.settings.value("sub_font_name", "Arial")
        self.combo_sub_font.setCurrentText(sub_font)

        spos_x = self.settings.value("sub_pos_x", 0.5, type=float)
        spos_y = self.settings.value("sub_pos_y", 0.85, type=float)
        self.preview_label.sub_pos_pct = [spos_x, spos_y]

        self.update_sub_style()
        self.check_ready()

    # ─── processing ──────────────────────────────
    
        # Restaura splitters
        settings = QSettings("VideoForge", "Studio")
        from PyQt6.QtWidgets import QSplitter
        for i, spl in enumerate(self.findChildren(QSplitter)):
            name = spl.objectName() or f"spl_{i}"
            state = settings.value(f"splitter_{name}")
            if state:
                spl.restoreState(state)

    def toggle_processing(self):
        if not self.processing:
            self.start_processing()
        else:
            if self.job_queue:
                self.job_queue.stop()

    def start_processing(self):
        if self.ffmpeg_wrapper and not self.ffmpeg_wrapper.check_install()[0]:
            QMessageBox.critical(self, "Erro", "FFmpeg não está instalado. Verifique as instruções de instalação no log.")
            return

        self.settings.setValue("overlay_pos_x", self.preview_label.overlay_pos_pct[0])
        self.settings.setValue("overlay_pos_y", self.preview_label.overlay_pos_pct[1])
        self.settings.setValue("sub_pos_x", self.preview_label.sub_pos_pct[0])
        self.settings.setValue("sub_pos_y", self.preview_label.sub_pos_pct[1])

        reply = QMessageBox.question(
            self, "Confirmar",
            f"Processar {len(self.video_files)} vídeo(s) na fila com FFmpeg?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.No:
            return

        self.processing = True
        self.btn_process.setText("⏹ PARAR")
        self.btn_process.setObjectName("DangerBtn")
        self.progress.setVisible(True)
        self.progress.setValue(0)

        if self.job_queue:
            self.job_queue.clear()
            
            out_dir = self.output_final_folder or self.output_folder
            
            # Determina o codec selecionado
            codec_index = self.combo_codec.currentIndex()
            codec_name = self.combo_codec.itemData(codec_index) or "libx264"

            # Determina o preset selecionado
            preset_text = self.combo_preset.currentText()
            if "TikTok" in preset_text:
                preset = "TikTok"
            elif "Reels" in preset_text:
                preset = "Instagram Reels"
            elif "YouTube" in preset_text:
                preset = "YouTube"
            else:
                preset = "Custom"

            for idx, filename in enumerate(self.video_files):
                video_path = os.path.join(self.videos_folder, filename)
                output_path = os.path.join(out_dir, f"montagem_{filename}")
                
                # Resgata legenda associada
                name_no_ext = os.path.splitext(filename)[0]
                sub_text = self.subtitles_dict.get(filename) or self.subtitles_dict.get(name_no_ext) or ""

                # Cria o VideoJob de montagem
                job = VideoJob(
                    job_id=f"job_{idx}_{int(time.time())}",
                    name=filename,
                    job_type=JobType.MONTAGE,
                    inputs=[video_path],
                    output=output_path,
                    params={
                        "preset": preset,
                        "bg_use": self.check_use_bg.isChecked() if hasattr(self, 'check_use_bg') else True,
                        "bg_path": self.background_path,
                        "video_area": self.video_area,
                        "overlay_image_path": self.overlay_image_path,
                        "overlay_pos": [self.preview_label.overlay_pos_pct[0], self.preview_label.overlay_pos_pct[1]],
                        "overlay_scale": self.slider_overlay_scale.value(),
                        "subtitle_text": sub_text,
                        "sub_color": self.preview_label.sub_color,
                        "sub_outline": self.preview_label.sub_outline,
                        "sub_size": self.preview_label.sub_size,
                        "sub_align": self.preview_label.sub_align,
                        "sub_font": self.preview_label.sub_font_name,
                        "sub_pos": [self.preview_label.sub_pos_pct[0], self.preview_label.sub_pos_pct[1]],
                        "crf": self.quality_spin.value(),
                        "preset_speed": "ultrafast",
                        "remove_metadata": self.check_remove_metadata.isChecked(),
                        "codec": codec_name
                    }
                )
                self.job_queue.add_job(job)

    def start_capcut_processing(self):
        if self.ffmpeg_wrapper and not self.ffmpeg_wrapper.check_install()[0]:
            QMessageBox.critical(self, "Erro", "FFmpeg não está instalado. Verifique as instruções de instalação no log.")
            return

        reply = QMessageBox.question(
            self, "Confirmar",
            f"Processar {len(self.video_files)} vídeo(s) no CapCut Automático?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.No:
            return

        self.processing = True
        self.btn_capcut.setText("⏹ PARAR")
        self.btn_capcut.setObjectName("DangerBtn")
        self.progress.setVisible(True)
        self.progress.setValue(0)

        if self.job_queue:
            self.job_queue.clear()
            
            out_dir = self.output_final_folder or self.output_folder
            
            # Determina o codec selecionado
            codec_index = self.combo_codec.currentIndex()
            codec_name = self.combo_codec.itemData(codec_index) or "libx264"

            for idx, filename in enumerate(self.video_files):
                video_path = os.path.join(self.videos_folder, filename)
                output_path = os.path.join(out_dir, f"capcut_{filename}")
                
                # Cria o VideoJob de capcut
                job = VideoJob(
                    job_id=f"job_cc_{idx}_{int(time.time())}",
                    name=filename,
                    job_type=JobType.CAPCUT,
                    inputs=[video_path],
                    output=output_path,
                    params={
                        "crf": self.quality_spin.value(),
                        "preset_speed": "ultrafast",
                        "codec": codec_name
                    }
                )
                self.job_queue.add_job(job)

    def process_montage(self):
        out_dir = self.output_final_folder or self.output_folder
        total = len(self.video_files)
        processed = 0
        self.local_log_signal.emit(f"🎬 Iniciando montagem de {total} vídeo(s)…")
        use_bg = self.check_use_bg.isChecked() if hasattr(self, 'check_use_bg') else True
        bg = self.background_image.copy() if (use_bg and self.background_image is not None) else None

        for i, filename in enumerate(self.video_files):
            if self.stop_flag:
                break
            video_path = os.path.join(self.videos_folder, filename)
            output_path = os.path.join(out_dir, f"montagem_{filename}")
            self.signals.montage_progress.emit(
                int(i / total * 100), f"{i+1}/{total}: {filename}"
            )
            try:
                ok = self.overlay_video_on_background(video_path, output_path, bg)
                self.local_log_signal.emit(f"   {'✅' if ok else '❌'} {filename}")
                if ok:
                    processed += 1
            except Exception as e:
                self.local_log_signal.emit(f"   ❌ {filename}: {e}")

        msg = (f"⏹ Interrompido! {processed}/{total}" if self.stop_flag
               else f"✅ {processed}/{total} vídeo(s) processado(s)!")
        self.signals.montage_finished.emit(msg)
        self.local_finished_signal.emit()

    def overlay_video_on_background(self, video_path, output_path, background):
        import subprocess
        import struct
        import textwrap
        import numpy as np

        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return False
        fw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        fh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        fps = cap.get(cv2.CAP_PROP_FPS) or 30
        cap.release()

        if background is not None:
            vx, vy, vw, vh = self.video_area
            bg_h, bg_w = background.shape[:2]
            scale = min(vw / fw, vh / fh)
            nw, nh = int(fw * scale), int(fh * scale)
            ox = max(0, min(vx + (vw - nw) // 2, bg_w - nw))
            oy = max(0, min(vy + (vh - nh) // 2, bg_h - nh))
            nw = min(nw, bg_w - ox)
            nh = min(nh, bg_h - oy)
        else:
            bg_h, bg_w = fh, fw
            nw, nh = fw, fh
            ox, oy = 0, 0

        if nw % 2: nw -= 1
        if nh % 2: nh -= 1
        if nw <= 0 or nh <= 0:
            return False

        # ── Subtitle pre-computation ───────────────────────────────────
        filename = os.path.basename(video_path)
        name_no_ext = os.path.splitext(filename)[0]
        sub_text = self.subtitles_dict.get(filename) or self.subtitles_dict.get(name_no_ext)

        pil_font = None
        wrapped_sub = None
        sub_x = sub_y = 0
        main_color = outline_color = (255, 255, 255)
        align_pil = "center"
        sub_outline_off = 2
        draw_subtitle = False

        if sub_text:
            try:
                from PIL import Image, ImageDraw, ImageFont
                font_name = getattr(self.preview_label, 'sub_font_name', 'Arial')
                is_bold = 'Bold' in font_name
                clean_name = font_name.replace(' Bold', '').strip()
                _font_map = {
                    'Arial':           ('arialbd.ttf' if is_bold else 'arial.ttf'),
                    'Impact':          'impact.ttf',
                    'Verdana':         ('verdanab.ttf' if is_bold else 'verdana.ttf'),
                    'Tahoma':          ('tahomabd.ttf' if is_bold else 'tahoma.ttf'),
                    'Trebuchet MS':    ('trebucbd.ttf' if is_bold else 'trebuc.ttf'),
                    'Georgia':         ('georgiab.ttf' if is_bold else 'georgia.ttf'),
                    'Times New Roman': ('timesbd.ttf'  if is_bold else 'times.ttf'),
                    'Courier New':     ('courbd.ttf'   if is_bold else 'cour.ttf'),
                    'Comic Sans MS':   ('comicbd.ttf'  if is_bold else 'comic.ttf'),
                    'Calibri':         ('calibrib.ttf' if is_bold else 'calibri.ttf'),
                    'Roboto':          ('Roboto-Bold.ttf' if is_bold else 'Roboto-Regular.ttf'),
                    'Open Sans':       ('OpenSans-Bold.ttf' if is_bold else 'OpenSans-Regular.ttf'),
                    'Oswald':          'Oswald-Bold.ttf',
                    'Montserrat':      ('Montserrat-Bold.ttf' if is_bold else 'Montserrat-Regular.ttf'),
                    'Lato':            ('Lato-Bold.ttf' if is_bold else 'Lato-Regular.ttf'),
                    'Raleway':         ('Raleway-Bold.ttf' if is_bold else 'Raleway-Regular.ttf'),
                    'Bebas Neue':      'BebasNeue-Regular.ttf',
                    'Anton':           'Anton-Regular.ttf',
                }
                ttf_file = _font_map.get(clean_name, 'arial.ttf')
                try:
                    pil_font = ImageFont.truetype(ttf_file, self.preview_label.sub_size)
                except:
                    try:
                        pil_font = ImageFont.truetype('arial.ttf', self.preview_label.sub_size)
                    except:
                        pil_font = ImageFont.load_default()

                # Pre-calculate text layout once
                avg_char_width = max(1, int(self.preview_label.sub_size * 0.55))
                box_w = int(bg_w * 0.9)
                max_chars = max(10, box_w // avg_char_width)
                wrapped_sub = "\n".join([textwrap.fill(ln, width=max_chars) for ln in sub_text.splitlines()])

                align_pil = "center"
                if self.preview_label.sub_align == "Esquerda": align_pil = "left"
                elif self.preview_label.sub_align == "Direita": align_pil = "right"

                main_color = (255, 255, 255) if self.preview_label.sub_color == "Branco" else (0, 0, 0)
                outline_color = (0, 0, 0) if self.preview_label.sub_color == "Branco" else (255, 255, 255)
                sub_outline_off = max(1, self.preview_label.sub_size // 20)

                # Measure text size once
                dummy_img = Image.new("RGB", (bg_w, bg_h))
                dummy_draw = ImageDraw.Draw(dummy_img)
                bbox = dummy_draw.multiline_textbbox((0, 0), wrapped_sub, font=pil_font, align=align_pil)
                text_w = bbox[2] - bbox[0]
                text_h = bbox[3] - bbox[1]
                cx = int(self.preview_label.sub_pos_pct[0] * bg_w)
                cy = int(self.preview_label.sub_pos_pct[1] * bg_h)
                sub_x = cx - text_w // 2
                sub_y = cy - text_h // 2
                draw_subtitle = True
            except ImportError:
                pass

        # ── Pre-render Background ───────────────────────────────────────
        if background is not None:
            bg_frame = background.copy()
        else:
            bg_frame = np.zeros((bg_h, bg_w, 4), dtype=np.uint8)

        if draw_subtitle:
            from PIL import Image, ImageDraw
            if bg_frame.shape[2] == 3:
                bg_color_converted = cv2.cvtColor(bg_frame, cv2.COLOR_BGR2RGB)
            else:
                bg_color_converted = cv2.cvtColor(bg_frame, cv2.COLOR_BGRA2RGBA)
                
            pil_img = Image.fromarray(bg_color_converted)
            draw = ImageDraw.Draw(pil_img)
            if self.preview_label.sub_outline:
                off = sub_outline_off
                for dx in [-off, 0, off]:
                    for dy in [-off, 0, off]:
                        if dx != 0 or dy != 0:
                            draw.multiline_text((sub_x+dx, sub_y+dy), wrapped_sub,
                                                font=pil_font, fill=outline_color, align=align_pil)
            draw.multiline_text((sub_x, sub_y), wrapped_sub,
                                font=pil_font, fill=main_color, align=align_pil)
                                
            if bg_frame.shape[2] == 3:
                bg_frame = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
            else:
                bg_frame = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGBA2BGRA)

        # ── Setup Overlay Image ─────────────────────────────────────────
        overlay_temp = None
        has_overlay_image = False
        ox_img, oy_img = 0, 0
        if self.overlay_image_path and os.path.exists(self.overlay_image_path):
            import tempfile
            from PIL import Image
            overlay_temp = os.path.join(tempfile.gettempdir(), f"ovl_{filename}.png")
            
            # Use per-video overlay pos if available, otherwise global pos
            if filename in self.overlay_per_video:
                pv = self.overlay_per_video[filename]
                ovl_pos = pv["pos"]
            else:
                ovl_pos = [
                    self.settings.value("overlay_pos_x", 0.5, type=float),
                    self.settings.value("overlay_pos_y", 0.5, type=float)
                ]
            
            # Scale is always global
            ovl_scale = self.settings.value("overlay_scale", 100, type=int)
            
            try:
                with Image.open(self.overlay_image_path) as pil_overlay:
                    orig_w, orig_h = pil_overlay.size
                    ref_h = 1080.0 if bg_w >= bg_h else 1920.0
                    scale_ratio = bg_h / ref_h
                    ow = int(orig_w * (ovl_scale / 100.0) * scale_ratio)
                    oh = int(orig_h * (ovl_scale / 100.0) * scale_ratio)
                    if ow > 0 and oh > 0:
                        scaled = pil_overlay.resize((ow, oh), Image.Resampling.LANCZOS)
                        scaled.save(overlay_temp, "PNG")
                        has_overlay_image = True
                        
                        cx = int(ovl_pos[0] * bg_w)
                        cy = int(ovl_pos[1] * bg_h)
                        ox_img = cx - ow // 2
                        oy_img = cy - oh // 2
            except Exception as e:
                print("Overlay processing error:", e)

        # ── FFmpeg processing ───────────────────────────────────────────
        cflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        try:
            subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True, creationflags=cflags)
            has_ffmpeg = True
        except Exception:
            has_ffmpeg = False

        if has_ffmpeg:
            import tempfile
            import time
            bg_temp = os.path.join(tempfile.gettempdir(), f"bg_{filename}.png")
            cv2.imwrite(bg_temp, bg_frame)

            if background is not None:
                if has_overlay_image:
                    ffmpeg_cmd = [
                        "ffmpeg", "-y",
                        "-loop", "1", "-i", bg_temp,
                        "-i", video_path,
                        "-i", overlay_temp,
                        "-filter_complex", f"[1:v]scale={nw}:{nh}[scaled_vid];[0:v][scaled_vid]overlay={ox}:{oy}:shortest=1[bg_and_vid];[bg_and_vid][2:v]overlay={ox_img}:{oy_img}[outv]",
                        "-map", "[outv]",
                        "-map", "1:a:0?",
                        "-c:v", "libx264",
                        "-preset", "ultrafast",
                        "-crf", str(self.quality_spin.value()),
                        "-c:a", "aac",
                        "-b:a", "192k",
                        "-shortest",
                        "-movflags", "+faststart",
                        output_path
                    ]
                else:
                    ffmpeg_cmd = [
                        "ffmpeg", "-y",
                        "-loop", "1", "-i", bg_temp,
                        "-i", video_path,
                        "-filter_complex", f"[1:v]scale={nw}:{nh}[scaled_vid];[0:v][scaled_vid]overlay={ox}:{oy}:shortest=1[outv]",
                        "-map", "[outv]",
                        "-map", "1:a:0?",
                        "-c:v", "libx264",
                        "-preset", "ultrafast",
                        "-crf", str(self.quality_spin.value()),
                        "-c:a", "aac",
                        "-b:a", "192k",
                        "-shortest",
                        "-movflags", "+faststart",
                        output_path
                    ]
            else:
                # No background case
                if has_overlay_image:
                    ffmpeg_cmd = [
                        "ffmpeg", "-y",
                        "-i", video_path,
                        "-i", bg_temp, # transparent image with subtitles
                        "-i", overlay_temp,
                        "-filter_complex", f"[0:v][1:v]overlay=0:0[vid_sub];[vid_sub][2:v]overlay={ox_img}:{oy_img}[outv]",
                        "-map", "[outv]",
                        "-map", "0:a:0?",
                        "-c:v", "libx264",
                        "-preset", "ultrafast",
                        "-crf", str(self.quality_spin.value()),
                        "-c:a", "aac",
                        "-b:a", "192k",
                        "-movflags", "+faststart",
                        output_path
                    ]
                else:
                    ffmpeg_cmd = [
                        "ffmpeg", "-y",
                        "-i", video_path,
                        "-i", bg_temp,
                        "-filter_complex", f"[0:v][1:v]overlay=0:0[outv]",
                        "-map", "[outv]",
                        "-map", "0:a:0?",
                        "-c:v", "libx264",
                        "-preset", "ultrafast",
                        "-crf", str(self.quality_spin.value()),
                        "-c:a", "aac",
                        "-b:a", "192k",
                        "-movflags", "+faststart",
                        output_path
                    ]
                    
            if self.check_remove_metadata.isChecked():
                ffmpeg_cmd.insert(-1, "-map_metadata")
                ffmpeg_cmd.insert(-1, "-1")
                
            proc = subprocess.Popen(ffmpeg_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=cflags)
            
            while proc.poll() is None:
                if self.stop_flag:
                    proc.terminate()
                    proc.wait()
                    try:
                        os.remove(bg_temp)
                        if has_overlay_image and os.path.exists(overlay_temp):
                            os.remove(overlay_temp)
                    except:
                        pass
                    return False
                time.sleep(0.2)
                
            try:
                os.remove(bg_temp)
                if has_overlay_image and os.path.exists(overlay_temp):
                    os.remove(overlay_temp)
            except:
                pass
                
            return os.path.exists(output_path) and os.path.getsize(output_path) > 0

        else:
            # Fallback: OpenCV VideoWriter (sem áudio)
            cap = cv2.VideoCapture(video_path)
            fourcc = cv2.VideoWriter_fourcc(*'mp4v')
            out = cv2.VideoWriter(output_path, fourcc, fps, (bg_w, bg_h))
            while True:
                if self.stop_flag:
                    break
                ret, frame = cap.read()
                if not ret:
                    break
                result = bg_frame.copy()
                result[oy:oy+nh, ox:ox+nw] = cv2.resize(frame, (nw, nh))

                if has_overlay_image:
                    ovl_cv = cv2.imread(overlay_temp, cv2.IMREAD_UNCHANGED)
                    if ovl_cv is not None:
                        h_o, w_o = ovl_cv.shape[:2]
                        x1, x2 = max(0, ox_img), min(bg_w, ox_img + w_o)
                        y1, y2 = max(0, oy_img), min(bg_h, oy_img + h_o)
                        fg_x1 = x1 - ox_img
                        fg_x2 = fg_x1 + (x2 - x1)
                        fg_y1 = y1 - oy_img
                        fg_y2 = fg_y1 + (y2 - y1)
                        if x1 < x2 and y1 < y2:
                            fg_crop = ovl_cv[fg_y1:fg_y2, fg_x1:fg_x2]
                            bg_crop = result[y1:y2, x1:x2]
                            if ovl_cv.shape[2] == 4:
                                alpha = fg_crop[:, :, 3:] / 255.0
                                result[y1:y2, x1:x2] = (1.0 - alpha) * bg_crop + alpha * fg_crop[:, :, :3]
                            else:
                                result[y1:y2, x1:x2] = fg_crop

                out.write(result)
            cap.release()
            
            try:
                if has_overlay_image and os.path.exists(overlay_temp):
                    os.remove(overlay_temp)
            except:
                pass
            out.release()
            return os.path.exists(output_path) and os.path.getsize(output_path) > 0



# ============ ABA DE THUMBNAILS ============
class ThumbnailTab(QWidget):
    def __init__(self, signals, log_func):
        super().__init__()
        self.signals = signals
        self.log_func = log_func
        self.input_folder = ""
        self.output_folder = ""
        self.processing = False
        self.stop_flag = False
        self.settings = QSettings("VideoForge", "ThumbnailTab")
        self.init_ui()
        self.load_settings()
        
    def init_ui(self):
        from PyQt6.QtWidgets import QSplitter
        layout = QVBoxLayout()
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setStyleSheet("QSplitter::handle { background: #ccc; height: 4px; } QSplitter::handle:hover { background: #2196F3; }")
        splitter.setObjectName("ModuleSplitter")

        top_widget = QWidget()
        top_layout = QVBoxLayout(top_widget)
        top_layout.setContentsMargins(0, 0, 0, 0)
        
        folder_layout = QHBoxLayout()
        self.btn_input = QPushButton("📁 Pasta de vídeos")
        self.btn_input.clicked.connect(self.select_input)
        folder_layout.addWidget(self.btn_input)
        
        self.btn_output = QPushButton("📂 Pasta de saída")
        self.btn_output.clicked.connect(self.select_output)
        folder_layout.addWidget(self.btn_output)
        top_layout.addLayout(folder_layout)
        
        self.input_label = QLabel("Nenhuma pasta selecionada")
        self.input_label.setStyleSheet("color: #666; font-style: italic; font-size: 11px;")
        top_layout.addWidget(self.input_label)
        
        self.output_label = QLabel("Nenhuma pasta selecionada")
        self.output_label.setStyleSheet("color: #666; font-style: italic; font-size: 11px;")
        top_layout.addWidget(self.output_label)
        
        config_group = QGroupBox("Configurações de Thumbnails")
        config_layout = QVBoxLayout()
        config_layout.addWidget(QLabel("Extrai o frame do meio de cada vídeo como JPG."))
        config_layout.addWidget(QLabel("Salvo em: pasta_saida/thumbnail/"))
        config_group.setLayout(config_layout)
        top_layout.addWidget(config_group)
        top_layout.addStretch()
        splitter.addWidget(top_widget)

        bottom_widget = QWidget()
        bottom_layout = QVBoxLayout(bottom_widget)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        
        self.btn_process = QPushButton("🖼️ GERAR THUMBNAILS")
        self.btn_process.clicked.connect(self.toggle_processing)
        self.btn_process.setObjectName("PrimaryBtn")
        bottom_layout.addWidget(self.btn_process)
        
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        bottom_layout.addWidget(self.progress)
        
        self.status_label = QLabel("")
        bottom_layout.addWidget(self.status_label)
        bottom_layout.addStretch()
        
        splitter.addWidget(bottom_widget)
        splitter.setSizes([300, 200])
        layout.addWidget(splitter, 1)
        self.setLayout(layout)
    
    def select_input(self):
        start_dir = self.input_folder if self.input_folder else ""
        folder = QFileDialog.getExistingDirectory(self, "Pasta de vídeos", start_dir)
        if folder:
            self.input_folder = folder
            self.input_label.setText(f"📁 {folder}")
            self.input_label.setStyleSheet("color: #2E7D32; font-size: 11px;")
            self.settings.setValue("input_folder", folder)
    
    def select_output(self):
        start_dir = self.output_folder if self.output_folder else ""
        folder = QFileDialog.getExistingDirectory(self, "Pasta de saída", start_dir)
        if folder:
            self.output_folder = folder
            self.output_label.setText(f"📂 {folder}")
            self.output_label.setStyleSheet("color: #2E7D32; font-size: 11px;")
            self.settings.setValue("output_folder", folder)
    
    def load_settings(self):
        saved_input = self.settings.value("input_folder", "")
        saved_output = self.settings.value("output_folder", "")
        
        if saved_input and os.path.exists(saved_input):
            self.input_folder = saved_input
            self.input_label.setText(f"📁 {saved_input}")
            self.input_label.setStyleSheet("color: #2E7D32; font-size: 11px;")
        
        if saved_output and os.path.exists(saved_output):
            self.output_folder = saved_output
            self.output_label.setText(f"📂 {saved_output}")
            self.output_label.setStyleSheet("color: #2E7D32; font-size: 11px;")
    
    def toggle_processing(self):
        if not self.processing:
            self.start_processing()
        else:
            self.stop_processing()
    
    def start_processing(self):
        if not self.input_folder or not self.output_folder:
            QMessageBox.warning(self, "Aviso", "Selecione as pastas!")
            return
        
        videos = [f for f in os.listdir(self.input_folder) 
                 if f.lower().endswith(('.mp4', '.avi', '.mov', '.mkv'))]
        
        if not videos:
            QMessageBox.warning(self, "Aviso", "Nenhum vídeo encontrado!")
            return
        
        self.processing = True
        self.stop_flag = False
        self.btn_process.setText("⏹️ PARAR")
        self.progress.setVisible(True)
        
        thread = threading.Thread(target=self.process_thumbnails)
        thread.daemon = True
        thread.start()
    
    def stop_processing(self):
        self.stop_flag = True
    
    def process_thumbnails(self):
        out_dir = os.path.join(self.output_folder, "thumbnail")
        os.makedirs(out_dir, exist_ok=True)
        
        videos = [f for f in os.listdir(self.input_folder) 
                 if f.lower().endswith(('.mp4', '.avi', '.mov', '.mkv'))]
        
        total = len(videos)
        self.log_func(f"🖼️ Gerando {total} thumbnails...")
        
        for i, filename in enumerate(videos):
            if self.stop_flag:
                break
            
            video_path = os.path.join(self.input_folder, filename)
            name = os.path.splitext(filename)[0]
            thumb_path = os.path.join(out_dir, f"{name}.jpg")
            
            progress = int((i / total) * 100)
            self.signals.thumbnail_progress.emit(progress, f"{i+1}/{total} • {filename}")
            
            try:
                cap = cv2.VideoCapture(video_path)
                if cap.isOpened():
                    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
                    if total_frames > 0:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, total_frames // 2)
                    ok, frame = cap.read()
                    cap.release()
                    if ok and frame is not None:
                        cv2.imwrite(thumb_path, frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
            except Exception as e:
                self.log_func(f"   ✗ {filename}: {e}")
        
        self.signals.thumbnail_finished.emit(f"✅ {total} thumbnails em {out_dir}")
        self.processing = False
        self.btn_process.setText("🖼️ GERAR THUMBNAILS")
        self.progress.setVisible(False)


# ============ ABA DE OCR ============
class OCRTab(QWidget):
    def __init__(self, signals, log_func):
        super().__init__()
        self.signals = signals
        self.log_func = log_func
        self.output_folder = ""
        self.processing = False
        self.stop_flag = False
        self.settings = QSettings("VideoForge", "OCRTab")
        self.init_ui()
        self.load_settings()
        
    def init_ui(self):
        from PyQt6.QtWidgets import QSplitter
        layout = QVBoxLayout()
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setStyleSheet("QSplitter::handle { background: #ccc; height: 4px; } QSplitter::handle:hover { background: #2196F3; }")
        splitter.setObjectName("ModuleSplitter")

        top_widget = QWidget()
        top_layout = QVBoxLayout(top_widget)
        top_layout.setContentsMargins(0, 0, 0, 0)
        
        folder_layout = QHBoxLayout()
        self.btn_output = QPushButton("📂 Pasta de saída (com thumbnails)")
        self.btn_output.clicked.connect(self.select_output)
        folder_layout.addWidget(self.btn_output)
        top_layout.addLayout(folder_layout)
        
        self.output_label = QLabel("Nenhuma pasta selecionada")
        self.output_label.setStyleSheet("color: #666; font-style: italic; font-size: 11px;")
        top_layout.addWidget(self.output_label)
        
        config_group = QGroupBox("Configurações de OCR")
        config_layout = QVBoxLayout()
        
        lang_layout = QHBoxLayout()
        lang_layout.addWidget(QLabel("Idiomas:"))
        self.lang_input = QLineEdit("por+eng")
        lang_layout.addWidget(self.lang_input)
        config_layout.addLayout(lang_layout)
        
        status = "✅ Tesseract detectado" if TESSERACT_AVAILABLE else "❌ Tesseract NÃO encontrado"
        status_label = QLabel(status)
        status_label.setStyleSheet(f"color: {'green' if TESSERACT_AVAILABLE else 'red'}; font-weight: bold;")
        config_layout.addWidget(status_label)
        
        if not TESSERACT_AVAILABLE:
            config_layout.addWidget(QLabel("Instale: pip install pytesseract pillow"))
            config_layout.addWidget(QLabel("E o Tesseract: https://github.com/UB-Mannheim/tesseract/wiki"))
        
        config_layout.addWidget(QLabel("Extrai texto das miniaturas usando OCR."))
        config_layout.addWidget(QLabel("Resultado: legendas.txt na pasta de saída."))
        config_group.setLayout(config_layout)
        top_layout.addWidget(config_group)
        top_layout.addStretch()
        splitter.addWidget(top_widget)

        bottom_widget = QWidget()
        bottom_layout = QVBoxLayout(bottom_widget)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        
        self.btn_process = QPushButton("📝 EXTRAIR TEXTO (OCR)")
        self.btn_process.clicked.connect(self.toggle_processing)
        self.btn_process.setEnabled(TESSERACT_AVAILABLE)
        self.btn_process.setObjectName("PrimaryBtn")
        bottom_layout.addWidget(self.btn_process)
        
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        bottom_layout.addWidget(self.progress)
        
        self.status_label = QLabel("")
        bottom_layout.addWidget(self.status_label)
        bottom_layout.addStretch()
        
        splitter.addWidget(bottom_widget)
        splitter.setSizes([300, 200])
        layout.addWidget(splitter, 1)
        self.setLayout(layout)
    
    def select_output(self):
        start_dir = self.output_folder if self.output_folder else ""
        folder = QFileDialog.getExistingDirectory(self, "Pasta de saída", start_dir)
        if folder:
            self.output_folder = folder
            self.output_label.setText(f"📂 {folder}")
            self.output_label.setStyleSheet("color: #2E7D32; font-size: 11px;")
            self.settings.setValue("output_folder", folder)
    
    def load_settings(self):
        saved_output = self.settings.value("output_folder", "")
        if saved_output and os.path.exists(saved_output):
            self.output_folder = saved_output
            self.output_label.setText(f"📂 {saved_output}")
            self.output_label.setStyleSheet("color: #2E7D32; font-size: 11px;")
    
    def toggle_processing(self):
        if not self.processing:
            self.start_processing()
        else:
            self.stop_processing()
    
    def start_processing(self):
        if not self.output_folder:
            QMessageBox.warning(self, "Aviso", "Selecione a pasta de saída!")
            return
        
        thumb_dir = os.path.join(self.output_folder, "thumbnail")
        if not os.path.exists(thumb_dir):
            QMessageBox.warning(self, "Aviso", "Pasta 'thumbnail' não encontrada!")
            return
        
        images = [f for f in os.listdir(thumb_dir) 
                 if f.lower().endswith(('.jpg', '.jpeg', '.png', '.bmp'))]
        
        if not images:
            QMessageBox.warning(self, "Aviso", "Nenhuma imagem na pasta thumbnail!")
            return
        
        self.processing = True
        self.stop_flag = False
        self.btn_process.setText("⏹️ PARAR")
        self.progress.setVisible(True)
        
        thread = threading.Thread(target=self.process_ocr)
        thread.daemon = True
        thread.start()
    
    def stop_processing(self):
        self.stop_flag = True
    
    def process_ocr(self):
        thumb_dir = os.path.join(self.output_folder, "thumbnail")
        images = sorted([f for f in os.listdir(thumb_dir) 
                        if f.lower().endswith(('.jpg', '.jpeg', '.png', '.bmp'))])
        
        target = os.path.join(self.output_folder, "legendas.txt")
        langs = self.lang_input.text().strip() or "por+eng"
        total = len(images)
        
        self.log_func(f"📝 OCR em {total} imagens ({langs})...")
        
        try:
            with open(target, "w", encoding="utf-8") as fp:
                fp.write("Legendas extraídas por OCR\n")
                fp.write("=" * 60 + "\n\n")
                
                for i, fname in enumerate(images):
                    if self.stop_flag:
                        break
                    
                    progress = int((i / total) * 100)
                    self.signals.ocr_progress.emit(progress, f"{i+1}/{total} • {fname}")
                    
                    name = os.path.splitext(fname)[0]
                    path = os.path.join(thumb_dir, fname)
                    
                    try:
                        img = Image.open(path)
                        try:
                            text = pytesseract.image_to_string(img, lang=langs)
                        except:
                            text = pytesseract.image_to_string(img, lang="eng")
                        text = text.strip()
                    except Exception as e:
                        text = f"(erro: {e})"
                    
                    fp.write(f"--- {name} ---\n")
                    fp.write(text + "\n\n" if text else "(sem texto)\n\n")
            
            self.signals.ocr_finished.emit(f"✅ Legendas salvas em: {target}")
        except Exception as e:
            self.signals.ocr_finished.emit(f"❌ Erro: {e}")
        
        self.processing = False
        self.btn_process.setText("📝 EXTRAIR TEXTO (OCR)")
        self.progress.setVisible(False)


# ============ ABA DE EDITAR LEGENDAS ============
class TrimLegendasTab(QWidget):
    def __init__(self, signals, log_func):
        super().__init__()
        self.signals = signals
        self.log_func = log_func
        self.legendas_file = ""
        self.settings = QSettings("VideoForge", "TrimTab")
        self.init_ui()
        self.load_settings()
        
    def init_ui(self):
        from PyQt6.QtWidgets import QSplitter
        layout = QVBoxLayout()
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setStyleSheet("QSplitter::handle { background: #ccc; height: 4px; } QSplitter::handle:hover { background: #2196F3; }")
        splitter.setObjectName("ModuleSplitter")

        top_widget = QWidget()
        top_layout = QVBoxLayout(top_widget)
        top_layout.setContentsMargins(0, 0, 0, 0)
        
        file_layout = QHBoxLayout()
        self.btn_select_legendas = QPushButton("📄 Selecionar legendas.txt")
        self.btn_select_legendas.clicked.connect(self.select_legendas_file)
        file_layout.addWidget(self.btn_select_legendas)
        
        self.file_label = QLabel("Nenhum arquivo selecionado")
        self.file_label.setStyleSheet("color: #666; font-style: italic;")
        file_layout.addWidget(self.file_label, 1)
        top_layout.addLayout(file_layout)
        
        config_group = QGroupBox("Configurações de Limpeza")
        config_layout = QVBoxLayout()
        config_layout.addWidget(QLabel("Remove todo texto antes da query em cada bloco."))
        
        query_layout = QHBoxLayout()
        query_layout.addWidget(QLabel("Query:"))
        self.query_input = QLineEdit()
        self.query_input.setPlaceholderText("@usuario_instagram")
        query_layout.addWidget(self.query_input)
        config_layout.addLayout(query_layout)
        
        config_group.setLayout(config_layout)
        top_layout.addWidget(config_group)
        top_layout.addStretch()
        splitter.addWidget(top_widget)

        bottom_widget = QWidget()
        bottom_layout = QVBoxLayout(bottom_widget)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        
        preview_group = QGroupBox("Preview")
        preview_layout = QVBoxLayout()
        self.preview_text = QTextEdit()
        self.preview_text.setReadOnly(True)
        # Removido limite de altura para expandir no splitter
        self.preview_text.setStyleSheet("background: #f9f9f9; font-family: 'Courier New', monospace;")
        preview_layout.addWidget(self.preview_text)
        preview_group.setLayout(preview_layout)
        bottom_layout.addWidget(preview_group, 1)
        
        btn_layout = QHBoxLayout()
        
        self.btn_preview = QPushButton("👁️ PREVIEW")
        self.btn_preview.clicked.connect(self.preview_trim)
        self.btn_preview.setEnabled(False)
        self.btn_preview.setObjectName("ArrowBtn")
        btn_layout.addWidget(self.btn_preview)
        
        self.btn_process = QPushButton("✂️ APLICAR LIMPEZA")
        self.btn_process.clicked.connect(self.apply_trim)
        self.btn_process.setEnabled(False)
        self.btn_process.setObjectName("PrimaryBtn")
        btn_layout.addWidget(self.btn_process)
        
        self.btn_join_lines = QPushButton("🔗 QUEBRAR LINHAS")
        self.btn_join_lines.clicked.connect(self.join_lines)
        self.btn_join_lines.setEnabled(False)
        self.btn_join_lines.setObjectName("PrimaryBtn")
        btn_layout.addWidget(self.btn_join_lines)
        
        bottom_layout.addLayout(btn_layout)
        
        self.status_label = QLabel("")
        self.status_label.setStyleSheet("padding: 5px; font-weight: bold;")
        bottom_layout.addWidget(self.status_label)
        
        splitter.addWidget(bottom_widget)
        splitter.setSizes([150, 400])
        layout.addWidget(splitter, 1)
        self.setLayout(layout)
    
    def select_legendas_file(self):
        start_dir = os.path.dirname(self.legendas_file) if self.legendas_file else ""
        file_path, _ = QFileDialog.getOpenFileName(
            self, "Selecionar legendas", start_dir, "*.txt;;*.*"
        )
        if file_path:
            self.legendas_file = file_path
            self.file_label.setText(os.path.basename(file_path))
            self.file_label.setStyleSheet("color: #2E7D32; font-weight: bold;")
            self.btn_preview.setEnabled(True)
            self.btn_process.setEnabled(True)
            self.btn_join_lines.setEnabled(True)
            self.settings.setValue("last_legendas_file", file_path)
            self.log_func(f"📄 Legendas: {file_path}")
            self.preview_trim()
    
    def load_settings(self):
        saved_file = self.settings.value("last_legendas_file", "")
        if saved_file and os.path.exists(saved_file):
            self.legendas_file = saved_file
            self.file_label.setText(os.path.basename(saved_file))
            self.file_label.setStyleSheet("color: #2E7D32; font-weight: bold;")
            self.btn_preview.setEnabled(True)
            self.btn_process.setEnabled(True)
            self.btn_join_lines.setEnabled(True)
            self.preview_trim()
    
    def preview_trim(self):
        if not self.legendas_file:
            return
        try:
            with open(self.legendas_file, 'r', encoding='utf-8') as f:
                content = f.read()
            query = self.query_input.text().strip()
            result, count = trim_legendas_content(content, query)
            lines = result.splitlines()
            preview = "\n".join(lines[:30])
            if len(lines) > 30:
                preview += f"\n\n... (total: {len(lines)} linhas)"
            self.preview_text.setPlainText(preview)
            self.status_label.setText(f"🔍 Preview: {count} blocos serão alterados")
            self.status_label.setStyleSheet("color: #FF9800; font-weight: bold;")
        except Exception as e:
            QMessageBox.critical(self, "Erro", str(e))
    
    def apply_trim(self):
        if not self.legendas_file or not self.query_input.text().strip():
            QMessageBox.warning(self, "Aviso", "Selecione o arquivo e defina a query!")
            return
        reply = QMessageBox.question(self, "Confirmar", "⚠ SOBRESCREVER arquivo original?", 
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.No:
            return
        try:
            with open(self.legendas_file, 'r', encoding='utf-8') as f:
                content = f.read()
            query = self.query_input.text().strip()
            result, count = trim_legendas_content(content, query)
            with open(self.legendas_file, 'w', encoding='utf-8') as f:
                f.write(result)
            message = f"✅ {count} blocos alterados!"
            self.signals.trim_finished.emit(message)
            self.status_label.setText(message)
            self.status_label.setStyleSheet("color: #4CAF50; font-weight: bold;")
            self.preview_trim()
            QMessageBox.information(self, "Sucesso", f"{count} blocos alterados.")
        except Exception as e:
            QMessageBox.critical(self, "Erro", str(e))

    def join_lines(self):
        if not self.legendas_file:
            QMessageBox.warning(self, "Aviso", "Selecione o arquivo de legendas primeiro!")
            return
        reply = QMessageBox.question(
            self, "Confirmar",
            "⚠ Isso vai juntar as linhas quebradas de cada bloco em uma única linha.\n"
            "O arquivo original será SOBRESCRITO. Continuar?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if reply == QMessageBox.StandardButton.No:
            return
        try:
            with open(self.legendas_file, 'r', encoding='utf-8') as f:
                content = f.read()

            import re
            # Split into blocks separated by --- headers ---
            header_pattern = re.compile(r'(--- .+? ---)', re.MULTILINE)
            parts = header_pattern.split(content)
            # parts = ['', '--- header1 ---', '\ntext\ntext\n', '--- header2 ---', '\ntext\n', ...]
            
            result_parts = []
            changed = 0
            for part in parts:
                if header_pattern.fullmatch(part.strip()):
                    # It's a header – keep as-is
                    result_parts.append(part)
                else:
                    # Text block: join non-empty lines into one line
                    lines = part.splitlines()
                    non_empty = [l.strip() for l in lines if l.strip()]
                    if non_empty:
                        joined = ' '.join(non_empty)
                        if joined != ' '.join([l.strip() for l in lines if l.strip()]):
                            changed += 1
                        # Count as changed if there were line breaks inside the text
                        if len(non_empty) > 1:
                            changed += 1
                        result_parts.append('\n\n' + joined + '\n\n')
                    else:
                        result_parts.append(part)

            result = ''.join(result_parts)

            with open(self.legendas_file, 'w', encoding='utf-8') as f:
                f.write(result)

            message = f"✅ Linhas quebradas foram unidas com sucesso!"
            self.status_label.setText(message)
            self.status_label.setStyleSheet("color: #1565C0; font-weight: bold;")
            self.log_func(f"🔗 Linhas de legendas unidas: {self.legendas_file}")

            # Refresh preview
            lines = result.splitlines()
            preview = "\n".join(lines[:30])
            if len(lines) > 30:
                preview += f"\n\n... (total: {len(lines)} linhas)"
            self.preview_text.setPlainText(preview)

            QMessageBox.information(self, "Sucesso", "Linhas quebradas foram unidas com sucesso!")
        except Exception as e:
            QMessageBox.critical(self, "Erro", str(e))


# ============ VIDEO LABEL ============
class VideoLabel(QLabel):
    def __init__(self, parent):
        super().__init__()
        self.parent = parent
        self.original_pixmap = None
        self.setMouseTracking(True)

    def setPixmapWithBoxes(self, pixmap):
        self.original_pixmap = pixmap
        self.setPixmap(pixmap)

    def paintEvent(self, event):
        if self.original_pixmap:
            painter = QPainter(self)
            scaled_pixmap = self.original_pixmap.scaled(
                self.width(), self.height(),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.FastTransformation
            )
            x = (self.width() - scaled_pixmap.width()) // 2
            y = (self.height() - scaled_pixmap.height()) // 2
            painter.drawPixmap(x, y, scaled_pixmap)
            
            if (hasattr(self.parent, 'video_region') and self.parent.video_region and 
                hasattr(self.parent, 'current_frame') and self.parent.current_frame is not None):
                h, w = self.parent.current_frame.shape[:2]
                scale_x = scaled_pixmap.width() / w
                scale_y = scaled_pixmap.height() / h
                offset_x, offset_y = x, y
                
                vx, vy, vw, vh = self.parent.video_region
                sx = int(vx * scale_x) + offset_x
                sy = int(vy * scale_y) + offset_y
                sw = int(vw * scale_x)
                sh = int(vh * scale_y)
                
                red = QColor(255, 0, 0, 50)
                if sy > offset_y:
                    painter.fillRect(QRect(offset_x, offset_y, scaled_pixmap.width(), sy - offset_y), red)
                bottom_y = sy + sh
                if bottom_y < offset_y + scaled_pixmap.height():
                    painter.fillRect(QRect(offset_x, bottom_y, scaled_pixmap.width(), 
                                          offset_y + scaled_pixmap.height() - bottom_y), red)
                if sx > offset_x:
                    painter.fillRect(QRect(offset_x, sy, sx - offset_x, sh), red)
                right_x = sx + sw
                if right_x < offset_x + scaled_pixmap.width():
                    painter.fillRect(QRect(right_x, sy, offset_x + scaled_pixmap.width() - right_x, sh), red)
                
                pen = QPen(QColor(0, 255, 0), 3)
                painter.setPen(pen)
                painter.drawRect(sx, sy, sw, sh)
                painter.fillRect(QRect(sx, sy, sw, sh), QColor(0, 255, 0, 30))
                
                painter.setPen(QColor(255, 255, 255))
                font = QFont("Arial", 10, QFont.Weight.Bold)
                painter.setFont(font)
                text = f" VÍDEO: {vw}x{vh}px "
                text_rect = painter.boundingRect(QRect(sx + 5, sy - 25, 250, 25), 
                                                Qt.AlignmentFlag.AlignLeft, text)
                painter.fillRect(text_rect, QColor(0, 0, 0, 180))
                painter.drawText(sx + 10, sy - 8, text)
        else:
            super().paintEvent(event)


# ============ APP PRINCIPAL ============
class App(QWidget):
    def __init__(self):
        super().__init__()

        self.input_folder = ""
        self.output_folder = ""
        self.video_region = None
        self.current_frame = None
        self.stop_flag = False
        self.processing = False
        self.video_files = []
        self.current_video_index = -1
        self.current_video_path = ""
        self.cached_frames = {}
        self.analyzed_videos = {}
        
        self.signals = SignalEmitter()
        self.signals.processing_progress.connect(self.update_progress)
        self.signals.processing_finished.connect(self.on_processing_finished)
        self.signals.analysis_progress.connect(self.update_analysis_progress)
        self.signals.analysis_finished.connect(self.on_analysis_finished)
        self.signals.thumbnail_progress.connect(self.on_thumbnail_progress)
        self.signals.thumbnail_finished.connect(self.on_thumbnail_finished)
        self.signals.ocr_progress.connect(self.on_ocr_progress)
        self.signals.ocr_finished.connect(self.on_ocr_finished)
        self.signals.trim_finished.connect(self.on_trim_finished)
        self.signals.montage_progress.connect(self.on_montage_progress)
        self.signals.montage_finished.connect(self.on_montage_finished)
        self.signals.log_message.connect(self.log)
        
        # Inicializa a engine FFmpeg e os serviços modulares
        self.ffmpeg_wrapper = FFmpegWrapper()
        self.job_queue = JobQueue(self.ffmpeg_wrapper)
        self.render_service = RenderService(self.ffmpeg_wrapper)
        self.capcut_pipeline = AutoCapCutPipeline(self.ffmpeg_wrapper, self.job_queue, self.render_service)
        self.queue_bridge = QueueBridge(self.job_queue)
        
        # Conecta os sinais da Queue Bridge à interface principal
        self.queue_bridge.log_emitted.connect(self.log)
        self.queue_bridge.job_progress.connect(self.on_montage_progress)
        
        # Registra executores no pipeline
        self.job_queue.register_executor(JobType.MONTAGE, self.render_service.run_montage_job)
        self.job_queue.register_executor(JobType.CAPCUT, self.capcut_pipeline.run_capcut_job)
        
        self.settings = QSettings("VideoForge", "Studio")

        self.setWindowTitle("VideoForge Studio")
        self.setGeometry(100, 100, 1400, 850)

        from PyQt6.QtGui import QKeySequence, QShortcut
        from PyQt6.QtCore import Qt

        self.shortcut_left = QShortcut(QKeySequence(Qt.Key.Key_Left), self)
        self.shortcut_left.activated.connect(self.prev_video)
        
        self.shortcut_right = QShortcut(QKeySequence(Qt.Key.Key_Right), self)
        self.shortcut_right.activated.connect(self.next_video)

        self.init_ui()
        self.load_settings()

    def init_ui(self):
        from PyQt6.QtWidgets import (
            QFrame, QStackedWidget, QSizePolicy, QToolButton, QButtonGroup as _BG, QLabel, QPushButton
        )
        from PyQt6.QtCore import QPropertyAnimation, QEasingCurve, Qt

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.setStyleSheet("background-color: #ffffff; color: #0a0a0a; font-family: 'Segoe UI', Arial, sans-serif;")

        # ============================================================
        # 1. TOP BAR (56px)
        # ============================================================
        topbar = QFrame()
        topbar.setObjectName("TopBar")
        topbar.setFixedHeight(56)
        topbar.setStyleSheet("background: #ffffff; border-bottom: 1px solid #e2e8f0;")
        tb = QHBoxLayout(topbar)
        tb.setContentsMargins(18, 0, 18, 0)
        tb.setSpacing(14)

        # Esquerda: Monograma "VF"
        monogram = QLabel("VF")
        monogram.setFixedSize(32, 32)
        monogram.setAlignment(Qt.AlignmentFlag.AlignCenter)
        monogram.setStyleSheet("background: #0a0a0a; color: #ffffff; font-weight: bold; border-radius: 4px; font-size: 14px;")
        tb.addWidget(monogram)

        title_box = QVBoxLayout()
        title_box.setSpacing(0)
        title_box.setContentsMargins(0, 8, 0, 8)
        brand = QLabel("VideoForge Studio")
        brand.setStyleSheet("font-weight: 600; font-size: 14px; color: #0a0a0a;")
        title_box.addWidget(brand)
        tb.addLayout(title_box)
        tb.addStretch()

        # status pills (Meio/Direita)
        def _pill(text, color):
            f = QFrame()
            f.setStyleSheet("background: #f6f8fb; border: 1px solid #e2e8f0; border-radius: 12px;")
            l = QHBoxLayout(f)
            l.setContentsMargins(10, 4, 10, 4)
            l.setSpacing(6)
            d = QLabel("●")
            d.setStyleSheet(f"color: {color}; font-size: 10px;")
            t = QLabel(text)
            t.setStyleSheet("font-size: 11px; color: #475569; font-weight: 500;")
            l.addWidget(d)
            l.addWidget(t)
            return f
            
        # Adiciona pílula indicando se o FFmpeg está instalado
        ffmpeg_ok, ffmpeg_info = self.ffmpeg_wrapper.check_install()
        if ffmpeg_ok:
            tb.addWidget(_pill("FFmpeg: OK", "#22c55e"))
        else:
            tb.addWidget(_pill("FFmpeg: Ausente", "#ef4444"))
            # Imprime erro no log no início da execução com um pequeno delay
            from PyQt6.QtCore import QTimer
            QTimer.singleShot(1000, lambda: self.log(f"⚠️ FFmpeg não encontrado!\n{ffmpeg_info}"))

        # Botão LOG na direita da top bar
        self.btn_toggle_log = QPushButton("📋  LOG")
        self.btn_toggle_log.setCheckable(True)
        self.btn_toggle_log.setFixedHeight(32)
        self.btn_toggle_log.clicked.connect(self._toggle_log_dock)
        tb.addWidget(self.btn_toggle_log)

        root.addWidget(topbar)

        # ============================================================
        # HORIZONTAL BODY (Nav Rail + Action + Workspace + Inspector)
        # ============================================================
        main_row = QHBoxLayout()
        main_row.setContentsMargins(0, 0, 0, 0)
        main_row.setSpacing(0)

        # ------------------------------------------------------------
        # 2. NAV RAIL (72px, Vertical)
        # ------------------------------------------------------------
        rail = QFrame()
        rail.setFixedWidth(72)
        rail.setStyleSheet("background: #f6f8fb; border-right: 1px solid #e2e8f0;")
        rl = QVBoxLayout(rail)
        rl.setContentsMargins(4, 16, 4, 16)
        rl.setSpacing(12)

        self._nav_buttons = []
        self._nav_group = _BG(self)
        self._nav_group.setExclusive(True)

        nav_items = [("🔍", "Detector"), ("🎬", "Montagem"), ("🖼", "Mídia"), ("✂", "Legendas")]
        for idx, (icon, label) in enumerate(nav_items):
            btn = QToolButton()
            btn.setCheckable(True)
            btn.setText(f"{icon}\n{label}")
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            btn.setFixedSize(64, 60)
            btn.clicked.connect(lambda _, i=idx: self._select_module(i))
            self._nav_group.addButton(btn, idx)
            self._nav_buttons.append(btn)
            rl.addWidget(btn)
        rl.addStretch()
        main_row.addWidget(rail)


        # ------------------------------------------------------------
        # 4. WORKSPACE (Center Stack)
        # ------------------------------------------------------------
        workspace_wrap = QFrame()
        workspace_wrap.setStyleSheet("background: #f6f8fb;")
        wl = QVBoxLayout(workspace_wrap)
        wl.setContentsMargins(16, 16, 16, 16)
        
        self.tabs = QStackedWidget()
        self.detector_tab = self.create_detector_tab()
        self.tabs.addWidget(self.detector_tab)
        
        self.montage_tab = MontageTab(
            self.signals, self.log,
            job_queue=self.job_queue,
            render_service=self.render_service,
            ffmpeg_wrapper=self.ffmpeg_wrapper
        )
        self.tabs.addWidget(self.montage_tab)
        # Quando a fila inteira termina, emite o sinal para resetar a interface
        self.queue_bridge.queue_finished.connect(self.montage_tab.local_finished_signal.emit)
        
        self.thumbnail_tab = ThumbnailTab(self.signals, self.log)
        self.ocr_tab = OCRTab(self.signals, self.log)
        
        # ── Aba mesclada: Thumbs + OCR ─────────────────────
        self.media_tab = QWidget()
        media_layout = QVBoxLayout(self.media_tab)
        media_layout.setContentsMargins(0, 0, 0, 0)
        media_layout.setSpacing(0)

        from PyQt6.QtWidgets import QTabWidget
        media_tabs = QTabWidget()
        media_tabs.setStyleSheet("""
            QTabWidget::pane {
                border: none;
                background: #f6f8fb;
            }
            QTabBar::tab {
                background: #eef2f7;
                color: #475569;
                font-weight: 600;
                font-size: 12px;
                padding: 8px 24px;
                border: none;
                border-bottom: 3px solid transparent;
                margin-right: 2px;
            }
            QTabBar::tab:selected {
                background: #ffffff;
                color: #0b2a6b;
                border-bottom: 3px solid #0b2a6b;
            }
            QTabBar::tab:hover:!selected {
                background: #e2e8f0;
            }
        """)
        media_tabs.addTab(self.thumbnail_tab, "🖼  Thumbnails")
        media_tabs.addTab(self.ocr_tab, "📝  OCR")
        media_layout.addWidget(media_tabs)
        self.tabs.addWidget(self.media_tab)   # index 2
        
        self.trim_tab = TrimLegendasTab(self.signals, self.log)
        self.tabs.addWidget(self.trim_tab)    # index 3
        
        wl.addWidget(self.tabs)
        main_row.addWidget(workspace_wrap, 1)


        root.addLayout(main_row, 1)

        # ------------------------------------------------------------
        # LOG DOCK (retrátil, rodapé)
        # ------------------------------------------------------------
        self.log_dock = QFrame()
        self.log_dock.setStyleSheet(
            "background: #0f172a; border-top: 1px solid #1e293b;"
        )
        ld = QVBoxLayout(self.log_dock)
        ld.setContentsMargins(16, 8, 16, 8)
        ld.setSpacing(4)

        log_head = QHBoxLayout()
        log_title = QLabel("CONSOLE")
        log_title.setStyleSheet(
            "color: #64748b; font-weight: bold; font-size: 10px; letter-spacing: 1px;"
        )
        log_head.addWidget(log_title)
        log_head.addStretch()
        btn_clr = QPushButton("Limpar")
        btn_clr.clicked.connect(lambda: self.log_text.clear())
        log_head.addWidget(btn_clr)
        ld.addLayout(log_head)

        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setStyleSheet(
            "background: transparent; color: #22c55e;"
            " font-family: 'Courier New', monospace; font-size: 11px; border: none;"
        )
        ld.addWidget(self.log_text, 1)

        self.log_dock.setMaximumHeight(0)
        self._log_open = False
        root.addWidget(self.log_dock)

        self._log_anim = QPropertyAnimation(self.log_dock, b"maximumHeight")
        self._log_anim.setDuration(220)
        self._log_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._nav_buttons[0].setChecked(True)
        self._select_module(0)

    def _build_inspector_pages(self):
        """Build one inspector page per module tab."""
        from PyQt6.QtWidgets import QScrollArea, QFrame

        def _section(title):
            w = QWidget()
            vl = QVBoxLayout(w)
            vl.setContentsMargins(0, 8, 0, 8)
            vl.setSpacing(8)
            lbl = QLabel(title)
            lbl.setStyleSheet("font-weight:bold; font-size:11px; color:#0b2a6b; text-transform:uppercase;")
            vl.addWidget(lbl)
            sep = QFrame()
            sep.setFrameShape(QFrame.Shape.HLine)
            sep.setStyleSheet("color:#e2e8f0;")
            vl.addWidget(sep)
            return w, vl

        # ── Page 0: Detector ─────────────────────────────
        det_page, det_vl = _section("Detector")
        self.insp_video_count = QLabel("Vídeos: —")
        self.insp_analyzed = QLabel("Analisados: —")
        self.insp_region = QLabel("Região: —")
        self.insp_video_count.setWordWrap(True)
        self.insp_analyzed.setWordWrap(True)
        self.insp_region.setWordWrap(True)
        for lbl in [self.insp_video_count, self.insp_analyzed, self.insp_region]:
            lbl.setStyleSheet("font-size:12px; color:#334155;")
            det_vl.addWidget(lbl)
        det_vl.addStretch()
        self.inspector_stack.addWidget(det_page)   # index 0

        # ── Page 1: Montagem ─────────────────────────────
        mon_page, mon_vl = _section("Montagem")
        mon_vl.addWidget(QLabel("Configure os vídeos\nno painel de trabalho."))
        mon_vl.addStretch()
        self.inspector_stack.addWidget(mon_page)   # index 1

        # ── Page 2: Thumbnails ────────────────────────────
        th_page, th_vl = _section("Thumbnails")
        th_vl.addWidget(QLabel("Miniaturas geradas\naparecerão na grade."))
        th_vl.addStretch()
        self.inspector_stack.addWidget(th_page)    # index 2

        # ── Page 3: OCR ──────────────────────────────────
        ocr_page, ocr_vl = _section("OCR")
        ocr_status = QLabel("Tesseract: " + ("✅ Ativo" if TESSERACT_AVAILABLE else "❌ Não instalado"))
        ocr_status.setWordWrap(True)
        ocr_vl.addWidget(ocr_status)
        ocr_vl.addStretch()
        self.inspector_stack.addWidget(ocr_page)   # index 3

        # ── Page 4: Legendas ─────────────────────────────
        leg_page, leg_vl = _section("Legendas")
        leg_vl.addWidget(QLabel("Carregue um .txt\npara ver o preview."))
        leg_vl.addStretch()
        self.inspector_stack.addWidget(leg_page)   # index 4

    def _select_module(self, idx: int):
        self.tabs.setCurrentIndex(idx)
        labels = ["DETECTOR", "MONTAGEM", "MÍDIA", "LEGENDAS"]
        if hasattr(self, "breadcrumb"):
            self.breadcrumb.setText(f"{labels[idx]}  ·  Pronto")
        if idx < len(self._nav_buttons):
            self._nav_buttons[idx].setChecked(True)
        if hasattr(self, "inspector_stack"):
            self.inspector_stack.setCurrentIndex(idx)

    def create_detector_tab(self):
        tab = QWidget()
        layout = QVBoxLayout()
        layout.setSpacing(10)

        top_layout = QHBoxLayout()
        
        self.btn_input = QPushButton("📁 Selecionar pasta de vídeos")
        self.btn_input.clicked.connect(self.load_folder)
        self.btn_input.setObjectName("SecondaryBtn")
        top_layout.addWidget(self.btn_input)

        self.btn_output = QPushButton("📂 Selecionar pasta de saída")
        self.btn_output.clicked.connect(self.select_output)
        self.btn_output.setObjectName("SecondaryBtn")
        top_layout.addWidget(self.btn_output)
        
        self.btn_detect = QPushButton("🔍 AUTO-DETECTAR")
        self.btn_detect.clicked.connect(self.auto_detect_video_area)
        self.btn_detect.setEnabled(False)
        self.btn_detect.setObjectName("PrimaryBtn")
        top_layout.addWidget(self.btn_detect)
        layout.addLayout(top_layout)

        from PyQt6.QtWidgets import QSplitter
        det_splitter = QSplitter(Qt.Orientation.Vertical)
        det_splitter.setObjectName("DetectorSplitter")
        det_splitter.setStyleSheet(
            "QSplitter::handle { background: #ccc; height: 4px; }"
            "QSplitter::handle:hover { background: #2196F3; }"
        )
        
        preview_container = QWidget()
        main_layout = QHBoxLayout(preview_container)
        main_layout.setContentsMargins(0, 0, 0, 0)
        
        self.btn_prev = QPushButton("◀")
        self.btn_prev.setFixedWidth(50)
        self.btn_prev.clicked.connect(self.prev_video)
        self.btn_prev.setEnabled(False)
        self.btn_prev.setObjectName("ArrowBtn")
        main_layout.addWidget(self.btn_prev)
        
        preview_layout = QVBoxLayout()
        
        self.video_name_label = QLabel("Nenhum vídeo carregado")
        self.video_name_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.video_name_label.setObjectName("VideoNameLabel")
        preview_layout.addWidget(self.video_name_label)
        
        self.preview = VideoLabel(self)
        self.preview.setMinimumHeight(200)
        self.preview.setObjectName("PreviewCanvas")
        preview_layout.addWidget(self.preview, 1)
        
        info_layout = QHBoxLayout()
        self.video_counter_label = QLabel("")
        info_layout.addWidget(self.video_counter_label)
        info_layout.addStretch()
        self.region_info_label = QLabel("📐 Não detectado")
        self.region_info_label.setObjectName("RegionInfo")
        info_layout.addWidget(self.region_info_label)
        preview_layout.addLayout(info_layout)
        
        main_layout.addLayout(preview_layout, 1)
        
        self.btn_next = QPushButton("▶")
        self.btn_next.setFixedWidth(50)
        self.btn_next.clicked.connect(self.next_video)
        self.btn_next.setEnabled(False)
        self.btn_next.setObjectName("ArrowBtn")
        main_layout.addWidget(self.btn_next)
        
        det_splitter.addWidget(preview_container)

        config_group = QGroupBox("⚙️ Configurações")
        config_layout = QHBoxLayout()
        
        config_layout.addWidget(QLabel("Sensibilidade:"))
        self.sensitivity_slider = QSlider(Qt.Orientation.Horizontal)
        self.sensitivity_slider.setMinimum(1)
        self.sensitivity_slider.setMaximum(50)
        self.sensitivity_slider.setValue(15)
        self.sensitivity_slider.setFixedWidth(150)
        config_layout.addWidget(self.sensitivity_slider)
        self.sensitivity_label = QLabel("15")
        self.sensitivity_slider.valueChanged.connect(lambda v: self.sensitivity_label.setText(str(v)))
        config_layout.addWidget(self.sensitivity_label)
        
        config_layout.addSpacing(20)
        config_layout.addWidget(QLabel("Margem:"))
        self.margin_spin = QSpinBox()
        self.margin_spin.setMinimum(0)
        self.margin_spin.setMaximum(100)
        self.margin_spin.setValue(0)
        self.margin_spin.setSuffix("px")
        config_layout.addWidget(self.margin_spin)
        
        config_layout.addSpacing(20)
        config_layout.addWidget(QLabel("Amostras:"))
        self.samples_spin = QSpinBox()
        self.samples_spin.setMinimum(3)
        self.samples_spin.setMaximum(50)
        self.samples_spin.setValue(10)
        config_layout.addWidget(self.samples_spin)
        
        config_layout.addStretch()
        self.fill_bg_check = QCheckBox("Fundo preto (mantém tamanho)")
        self.fill_bg_check.setChecked(True)
        config_layout.addWidget(self.fill_bg_check)
        config_group.setLayout(config_layout)

        btn_layout = QHBoxLayout()
        
        self.btn_analyze_all = QPushButton("🔍 ANALISAR TODOS")
        self.btn_analyze_all.clicked.connect(self.analyze_all_videos)
        self.btn_analyze_all.setEnabled(False)
        self.btn_analyze_all.setObjectName("PrimaryBtn")
        btn_layout.addWidget(self.btn_analyze_all)
        
        self.btn_process = QPushButton("✂️ RECORTAR TODOS")
        self.btn_process.clicked.connect(self.toggle_processing)
        self.btn_process.setEnabled(False)
        self.btn_process.setObjectName("PrimaryBtn")
        btn_layout.addWidget(self.btn_process)

        self.btn_stop = QPushButton("⏹️ PARAR")
        self.btn_stop.clicked.connect(self.stop_operation)
        self.btn_stop.setEnabled(False)
        self.btn_stop.setObjectName("DangerBtn")
        btn_layout.addWidget(self.btn_stop)

        btn_layout.addStretch()

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        
        config_container = QWidget()
        config_layout_container = QVBoxLayout(config_container)
        config_layout_container.setContentsMargins(0, 0, 0, 0)
        config_layout_container.addWidget(config_group)
        config_layout_container.addLayout(btn_layout)
        config_layout_container.addWidget(self.progress)
        
        det_splitter.addWidget(config_container)
        det_splitter.setSizes([600, 150])
        layout.addWidget(det_splitter, 1)

        self.status_label = QLabel("👋 Selecione uma pasta de vídeos.")
        self.status_label.setStyleSheet("padding: 8px; background: #f5f5f5; border-radius: 5px;")
        layout.addWidget(self.status_label)

        tab.setLayout(layout)
        return tab

    # ============ CALLBACKS ============
    def on_thumbnail_progress(self, percent, message):
        self.thumbnail_tab.progress.setValue(percent)
        self.thumbnail_tab.status_label.setText(message)
    
    def on_thumbnail_finished(self, message):
        self.thumbnail_tab.status_label.setText(message)
        self.log(message)
    
    def on_ocr_progress(self, percent, message):
        self.ocr_tab.progress.setValue(percent)
        self.ocr_tab.status_label.setText(message)
    
    def on_ocr_finished(self, message):
        self.ocr_tab.status_label.setText(message)
        self.log(message)
    
    def on_trim_finished(self, message):
        self.log(message)
    
    def on_montage_progress(self, value, message):
        self.montage_tab.progress.setValue(value)
        self.montage_tab.status_label.setText(message)
    
    def on_montage_finished(self, message):
        self.montage_tab.status_label.setText(message)
        self.log(message)

    def load_folder(self):
        start_dir = self.input_folder if self.input_folder else ""
        folder = QFileDialog.getExistingDirectory(self, "Selecionar pasta de vídeos", start_dir)
        if folder:
            self.input_folder = folder
            self.save_settings()
            extensions = ('.mp4', '.avi', '.mov', '.mkv', '.webm')
            self.video_files = sorted([f for f in os.listdir(folder) if f.lower().endswith(extensions)])
            if self.video_files:
                self.current_video_index = 0
                self.video_region = None
                self.analyzed_videos = {}
                self.load_current_video()
                self.update_navigation_buttons()
                self.btn_detect.setEnabled(True)
                self.btn_analyze_all.setEnabled(True)
                self.btn_process.setEnabled(False)
                self.log(f"✅ {len(self.video_files)} vídeos encontrados")
            else:
                QMessageBox.information(self, "Aviso", "Nenhum vídeo encontrado!")

    def load_current_video(self):
        if 0 <= self.current_video_index < len(self.video_files):
            video_name = self.video_files[self.current_video_index]
            self.current_video_path = os.path.join(self.input_folder, video_name)
            self.video_name_label.setText(f"📹 {video_name}")
            self.video_counter_label.setText(f"Vídeo {self.current_video_index + 1} de {len(self.video_files)}")
            
            if self.current_video_path in self.cached_frames:
                self.current_frame = self.cached_frames[self.current_video_path]
            else:
                cap = cv2.VideoCapture(self.current_video_path)
                if cap.isOpened():
                    ret, frame = cap.read()
                    if ret:
                        self.current_frame = frame
                        self.cached_frames[self.current_video_path] = frame
                cap.release()
            
            if self.current_video_path in self.analyzed_videos:
                self.video_region = self.analyzed_videos[self.current_video_path]
                self.update_region_info()
            else:
                self.video_region = None
                self.region_info_label.setText("📐 Não analisado")
                self.region_info_label.setObjectName("RegionInfo")
            
            if self.current_frame is not None:
                self.show_frame(self.current_frame)
            self.preview.update()

    def next_video(self):
        """Rota para a aba ativa."""
        current = self.tabs.currentIndex()
        if current == 0:  # Detector
            if self.current_video_index < len(self.video_files) - 1:
                self.current_video_index += 1
                self.load_current_video()
                self.update_navigation_buttons()
        elif current == 1:  # Montagem
            self.montage_tab.next_video()

    def prev_video(self):
        """Rota para a aba ativa."""
        current = self.tabs.currentIndex()
        if current == 0:  # Detector
            if self.current_video_index > 0:
                self.current_video_index -= 1
                self.load_current_video()
                self.update_navigation_buttons()
        elif current == 1:  # Montagem
            self.montage_tab.prev_video()

    def update_navigation_buttons(self):
        self.btn_prev.setEnabled(self.current_video_index > 0)
        self.btn_next.setEnabled(self.current_video_index < len(self.video_files) - 1)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Left:
            self.prev_video()
        elif event.key() == Qt.Key.Key_Right:
            self.next_video()

    def select_output(self):
        start_dir = self.output_folder if self.output_folder else ""
        folder = QFileDialog.getExistingDirectory(self, "Selecionar pasta de saída", start_dir)
        if folder:
            self.output_folder = folder
            self.save_settings()
            self.log(f"📂 Saída: {folder}")

    def auto_detect_video_area(self):
        if self.current_frame is None:
            return
        self.btn_detect.setEnabled(False)
        self.btn_analyze_all.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.setValue(0)
        thread = threading.Thread(target=self._detect_thread)
        thread.daemon = True
        thread.start()

    def _detect_thread(self):
        try:
            region = self.detect_video_region(self.current_video_path)
            if region:
                self.analyzed_videos[self.current_video_path] = region
                self.video_region = region
                self.signals.analysis_finished.emit({'success': True, 'region': region})
            else:
                self.video_region = None
                self.signals.analysis_finished.emit({'success': False, 'error': 'Não detectado'})
        except Exception as e:
            self.signals.analysis_finished.emit({'success': False, 'error': str(e)})

    def detect_video_region(self, video_path):
        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return None
        
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        fw, fh = int(cap.get(3)), int(cap.get(4))
        
        if total_frames < 2:
            cap.release()
            return None
        
        num = min(self.samples_spin.value(), total_frames)
        indices = np.linspace(0, total_frames - 1, num, dtype=int)
        frames = []
        
        for i, idx in enumerate(indices):
            cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
            ret, frame = cap.read()
            if ret:
                frames.append(frame)
            self.signals.analysis_progress.emit(int(((i + 1) / len(indices)) * 30))
        
        cap.release()
        
        if len(frames) < 2:
            return None
        
        first_frame = frames[0]
        gray = cv2.cvtColor(first_frame, cv2.COLOR_BGR2GRAY)
        
        _, black_mask = cv2.threshold(gray, 15, 255, cv2.THRESH_BINARY_INV)
        _, white_mask = cv2.threshold(gray, 240, 255, cv2.THRESH_BINARY)
        border_mask = cv2.bitwise_or(black_mask, white_mask)
        content_mask = cv2.bitwise_not(border_mask)
        
        kernel = np.ones((5, 5), np.uint8)
        content_mask = cv2.morphologyEx(content_mask, cv2.MORPH_CLOSE, kernel)
        content_mask = cv2.morphologyEx(content_mask, cv2.MORPH_OPEN, kernel)
        
        self.signals.analysis_progress.emit(50)
        
        gray_frames = [cv2.cvtColor(f, cv2.COLOR_BGR2GRAY) for f in frames]
        diff_acc = np.zeros_like(gray_frames[0], dtype=np.float32)
        
        for i in range(len(gray_frames) - 1):
            diff = cv2.absdiff(gray_frames[i], gray_frames[i + 1])
            diff = cv2.bitwise_and(diff, content_mask)
            diff_acc += diff
            self.signals.analysis_progress.emit(50 + int(((i + 1) / (len(gray_frames) - 1)) * 20))
        
        if diff_acc.max() <= 0:
            return None
        
        diff_acc = (diff_acc / diff_acc.max() * 255).astype(np.uint8)
        _, mask = cv2.threshold(diff_acc, self.sensitivity_slider.value(), 255, cv2.THRESH_BINARY)
        
        kc = np.ones((7, 7), np.uint8)
        ko = np.ones((5, 5), np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kc)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, ko)
        
        self.signals.analysis_progress.emit(80)
        
        contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            return None
        
        min_area = fw * fh * 0.02
        valid = [c for c in contours if cv2.contourArea(c) > min_area]
        if not valid:
            return None
        
        x, y, w, h = cv2.boundingRect(np.vstack(valid))
        m = self.margin_spin.value()
        x = max(0, x - m)
        y = max(0, y - m)
        w = min(fw - x, w + 2 * m)
        h = min(fh - y, h + 2 * m)
        
        frame_region = first_frame[y:y+h, x:x+w]
        gray_region = cv2.cvtColor(frame_region, cv2.COLOR_BGR2GRAY)
        
        top_trim = 0
        for row in range(h):
            if 20 < np.mean(gray_region[row, :]) < 235:
                top_trim = row
                break
        
        bottom_trim = h
        for row in range(h-1, -1, -1):
            if 20 < np.mean(gray_region[row, :]) < 235:
                bottom_trim = row + 1
                break
        
        left_trim = 0
        for col in range(w):
            if 20 < np.mean(gray_region[:, col]) < 235:
                left_trim = col
                break
        
        right_trim = w
        for col in range(w-1, -1, -1):
            if 20 < np.mean(gray_region[:, col]) < 235:
                right_trim = col + 1
                break
        
        x += left_trim
        y += top_trim
        w = right_trim - left_trim
        h = bottom_trim - top_trim
        
        area = w * h
        frame_area = fw * fh
        if area < 0.10 * frame_area or area > 0.98 * frame_area:
            return None
        
        if w % 2 != 0:
            w -= 1
        if h % 2 != 0:
            h -= 1
        
        if w <= 0 or h <= 0:
            return None
        
        self.signals.analysis_progress.emit(100)
        return (x, y, w, h)

    def update_region_info(self):
        if self.video_region:
            x, y, w, h = self.video_region
            self.region_info_label.setText(f"✅ {w}x{h}px")
            self.region_info_label.setStyleSheet("font-weight: bold; color: #4CAF50;")

    def on_analysis_finished(self, result):
        self.btn_detect.setEnabled(True)
        self.btn_analyze_all.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.progress.setVisible(False)
        
        if result.get('success') and 'region' in result:
            self.update_region_info()
            self.preview.update()
            self.btn_process.setEnabled(True)
            self.log(f"✅ Detectado: {result['region'][2]}x{result['region'][3]}px")
            self.status_label.setText(f"✅ {result['region'][2]}x{result['region'][3]}px - Pronto!")
        else:
            self.video_region = None
            self.region_info_label.setText("❌ Falha")
            self.region_info_label.setStyleSheet("font-weight: bold; color: #f44336;")
            self.status_label.setText(f"❌ {result.get('error', 'Falha')}")
            self.preview.update()

    def update_analysis_progress(self, value):
        self.progress.setValue(value)

    def analyze_all_videos(self):
        if not self.video_files:
            return
        reply = QMessageBox.question(self, "Analisar todos",
            f"Analisar {len(self.video_files)} vídeos?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.No:
            return
        self.stop_flag = False
        self.btn_analyze_all.setEnabled(False)
        self.btn_detect.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.progress.setVisible(True)
        thread = threading.Thread(target=self._analyze_all_thread)
        thread.daemon = True
        thread.start()

    def _analyze_all_thread(self):
        total = len(self.video_files)
        detected = 0
        for i, filename in enumerate(self.video_files):
            if self.stop_flag:
                break
            remaining = total - i - 1
            # Live counter in status label
            self.status_label.setText(
                f"🔍 Analisando {i+1}/{total} — falta: {remaining} — detectados: {detected}"
            )
            # Update inspector
            if hasattr(self, 'insp_video_count'):
                self.insp_video_count.setText(f"Vídeos: {total}")
                self.insp_analyzed.setText(f"Analisados: {i+1}/{total} (falta {remaining})")

            video_path = os.path.join(self.input_folder, filename)
            if video_path not in self.analyzed_videos:
                region = self.detect_video_region(video_path)
                if region:
                    self.analyzed_videos[video_path] = region
                    detected += 1
            self.signals.analysis_progress.emit(int(((i + 1) / total) * 100))
        
        if self.current_video_path in self.analyzed_videos:
            self.video_region = self.analyzed_videos[self.current_video_path]
        else:
            self.video_region = None
        
        result = {'success': detected > 0, 'detected': detected, 'total': total}
        if self.video_region:
            result['region'] = self.video_region
        self.signals.analysis_finished.emit(result)
        self.log(f"✅ {detected}/{total} vídeos detectados")

    def toggle_processing(self):
        if not self.processing:
            self.start_processing()
        else:
            self.stop_processing()

    def start_processing(self):
        if not self.input_folder or not self.output_folder:
            QMessageBox.warning(self, "Aviso", "Selecione as pastas!")
            return
        
        videos_to_process = {path: region for path, region in self.analyzed_videos.items() 
                           if os.path.dirname(path) == self.input_folder}
        
        if not videos_to_process:
            QMessageBox.warning(self, "Aviso", "Nenhum vídeo detectado!")
            return
        
        fill_mode = "fundo preto" if self.fill_bg_check.isChecked() else "recortado"
        reply = QMessageBox.question(self, "Confirmar",
            f"Processar {len(videos_to_process)} vídeos?\nModo: {fill_mode}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.No:
            return
        
        self.processing = True
        self.stop_flag = False
        self.btn_process.setText("⏹️ PARAR")
        self.btn_process.setObjectName("DangerBtn")
        self.btn_stop.setEnabled(True)
        self.progress.setVisible(True)
        self.progress.setValue(0)
        self.btn_prev.setEnabled(False)
        self.btn_next.setEnabled(False)
        self.btn_input.setEnabled(False)
        self.btn_output.setEnabled(False)
        self.btn_detect.setEnabled(False)
        self.btn_analyze_all.setEnabled(False)
        
        thread = threading.Thread(target=self.process_all_videos, args=(videos_to_process,))
        thread.daemon = True
        thread.start()

    def stop_processing(self):
        self.stop_flag = True

    def stop_operation(self):
        self.stop_flag = True
        self.log("⏹️ Parada solicitada...")
        self.btn_stop.setEnabled(False)

    def crop_video_with_audio(self, input_path, output_path, region):
        x, y, w, h = region
        fill_bg = self.fill_bg_check.isChecked()
        
        cflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        try:
            subprocess.run(["ffmpeg", "-version"], capture_output=True, check=True, creationflags=cflags)
            has_ffmpeg = True
        except:
            has_ffmpeg = False
        
        if has_ffmpeg:
            if fill_bg:
                cap = cv2.VideoCapture(input_path)
                orig_w, orig_h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                cap.release()
                vf = f"crop={w}:{h}:{x}:{y}:exact=1,pad={orig_w}:{orig_h}:{x}:{y}:black"
            else:
                vf = f"crop={w}:{h}:{x}:{y}:exact=1"

            cmd = [
                "ffmpeg", "-y", "-i", input_path,
                "-vf", vf,
                "-c:a", "copy", "-c:v", "libx264",
                "-preset", "fast", "-crf", "18",
                "-pix_fmt", "yuv420p", output_path
            ]
            try:
                subprocess.run(cmd, capture_output=True, check=True, creationflags=cflags)
                return True
            except subprocess.CalledProcessError:
                pass
        
        cap = cv2.VideoCapture(input_path)
        orig_w, orig_h = int(cap.get(3)), int(cap.get(4))
        fps = cap.get(cv2.CAP_PROP_FPS)
        if fps <= 0:
            fps = 30
        
        x, y = max(0, min(x, orig_w-1)), max(0, min(y, orig_h-1))
        w, h = min(w, orig_w-x), min(h, orig_h-y)
        if w % 2: w -= 1
        if h % 2: h -= 1
        if w <= 0 or h <= 0:
            cap.release()
            return False
        
        fourcc = cv2.VideoWriter_fourcc(*'mp4v')
        out = cv2.VideoWriter(output_path, fourcc, fps, (orig_w, orig_h) if fill_bg else (w, h))
        
        while True:
            if self.stop_flag:
                break
            ret, frame = cap.read()
            if not ret:
                break
            if fill_bg:
                result = np.zeros((orig_h, orig_w, 3), dtype=np.uint8)
                result[0:h, 0:w] = frame[y:y+h, x:x+w].copy()
                out.write(result)
            else:
                out.write(frame[y:y+h, x:x+w].copy())
        
        cap.release()
        out.release()
        return os.path.exists(output_path) and os.path.getsize(output_path) > 0

    def process_all_videos(self, videos_to_process):
        start_time = time.time()
        processed = 0
        total = len(videos_to_process)
        
        for i, (video_path, region) in enumerate(videos_to_process.items()):
            if self.stop_flag:
                break
            filename = os.path.basename(video_path)
            output_path = os.path.join(self.output_folder, filename)
            if os.path.exists(output_path):
                name, ext = os.path.splitext(filename)
                counter = 1
                while os.path.exists(os.path.join(self.output_folder, f"{name}_{counter}{ext}")):
                    counter += 1
                output_path = os.path.join(self.output_folder, f"{name}_{counter}{ext}")
            
            self.status_label.setText(f"✂️ ({i+1}/{total}): {filename}")
            video_start = time.time()
            success = self.crop_video_with_audio(video_path, output_path, region)
            video_time = time.time() - video_start
            if not self.stop_flag and success:
                processed += 1
                self.log(f"   ✅ {filename}: {video_time:.1f}s")
        
        total_time = time.time() - start_time
        message = f"⏹️ Interrompido! {processed}/{total} em {total_time:.1f}s" if self.stop_flag else f"✅ {processed} vídeos processados em {total_time:.1f}s"
        self.signals.processing_finished.emit(message)

    def update_progress(self, value):
        self.progress.setValue(value)

    def on_processing_finished(self, message):
        self.processing = False
        self.btn_process.setText("✂️ RECORTAR TODOS")
        self.btn_process.setObjectName("PrimaryBtn")
        self.btn_stop.setEnabled(False)
        self.progress.setVisible(False)
        self.btn_prev.setEnabled(True)
        self.btn_next.setEnabled(True)
        self.btn_input.setEnabled(True)
        self.btn_output.setEnabled(True)
        self.btn_detect.setEnabled(True)
        self.btn_analyze_all.setEnabled(True)
        self.update_navigation_buttons()
        self.status_label.setText(message)
        self.log(message)

    def show_frame(self, frame):
        frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        h, w, ch = frame_rgb.shape
        img = QImage(frame_rgb.data, w, h, ch * w, QImage.Format.Format_RGB888)
        self.preview.setPixmapWithBoxes(QPixmap.fromImage(img))

    def _toggle_log_dock(self):
        self._log_open = not self._log_open
        target = 220 if self._log_open else 0
        self._log_anim.stop()
        self._log_anim.setStartValue(self.log_dock.maximumHeight())
        self._log_anim.setEndValue(target)
        self._log_anim.start()

    def log(self, message):
        timestamp = time.strftime("%H:%M:%S")
        try:
            print(f"[{timestamp}] {message}")
        except UnicodeEncodeError:
            print(f"[{timestamp}] " + message.encode("ascii", "replace").decode("ascii"))
        if hasattr(self, 'log_text'):
            self.log_text.append(f"[{timestamp}] {message}")
            self.log_text.verticalScrollBar().setValue(
                self.log_text.verticalScrollBar().maximum()
            )

    def load_settings(self):
        last_input = self.settings.value("last_input_folder", "")
        last_output = self.settings.value("last_output_folder", "")
        if last_input and os.path.exists(last_input):
            self.input_folder = last_input
        if last_output and os.path.exists(last_output):
            self.output_folder = last_output

    def save_settings(self):
        if self.input_folder:
            self.settings.setValue("last_input_folder", self.input_folder)
        if self.output_folder:
            self.settings.setValue("last_output_folder", self.output_folder)


    def closeEvent(self, event):
        # Salva o estado de todos os splitters
        settings = QSettings("VideoForge", "Studio")
        from PyQt6.QtWidgets import QSplitter
        for i, spl in enumerate(self.findChildren(QSplitter)):
            name = spl.objectName() or f"spl_{i}"
            settings.setValue(f"splitter_{name}", spl.saveState())
        super().closeEvent(event)

if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle('Fusion')

    # =================== LIGHT PRO THEME ===================
    from PyQt6.QtGui import QPalette, QColor as _QC
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window,          _QC("#ffffff"))
    pal.setColor(QPalette.ColorRole.WindowText,      _QC("#0a0a0a"))
    pal.setColor(QPalette.ColorRole.Base,            _QC("#ffffff"))
    pal.setColor(QPalette.ColorRole.AlternateBase,   _QC("#f6f8fb"))
    pal.setColor(QPalette.ColorRole.ToolTipBase,     _QC("#0a0a0a"))
    pal.setColor(QPalette.ColorRole.ToolTipText,     _QC("#ffffff"))
    pal.setColor(QPalette.ColorRole.Text,            _QC("#0a0a0a"))
    pal.setColor(QPalette.ColorRole.Button,          _QC("#ffffff"))
    pal.setColor(QPalette.ColorRole.ButtonText,      _QC("#0a0a0a"))
    pal.setColor(QPalette.ColorRole.Highlight,       _QC("#0b2a6b"))
    pal.setColor(QPalette.ColorRole.HighlightedText, _QC("#ffffff"))
    app.setPalette(pal)

    app.setStyleSheet("""
        /* ======= BASE ======= */
        * { font-family: 'Inter','Segoe UI','SF Pro Display',Arial,sans-serif; }
        QWidget { background:#ffffff; color:#0a0a0a; font-size:12px; }
        QToolTip {
            background:#0a0a0a; color:#ffffff; padding:6px 10px;
            border:none; border-radius:6px;
        }

        /* ======= TOP BAR ======= */
        QFrame#TopBar { background:#ffffff; }
        QLabel#Monogram {
            background:#0a0a0a; color:#ffffff;
            font-size:14px; font-weight:800; letter-spacing:1px;
            border-radius:10px;
        }
        QLabel#Brand {
            color:#0a0a0a; font-size:15px; font-weight:700; letter-spacing:0.2px;
        }
        QLabel#Breadcrumb {
            color:#64748b; font-size:10px; font-weight:600; letter-spacing:1.2px;
        }
        QFrame#Pill {
            background:#f6f8fb; border:1px solid #e2e8f0; border-radius:999px;
        }
        QLabel#PillText { color:#0a0a0a; font-size:11px; font-weight:600; }
        QPushButton#TopBtn {
            background:#ffffff; color:#0a0a0a;
            border:1px solid #e2e8f0; border-radius:10px;
            padding:7px 14px; font-weight:600;
        }
        QPushButton#TopBtn:hover { border-color:#0a0a0a; }
        QPushButton#TopBtn:checked {
            background:#0b2a6b; color:#ffffff; border-color:#0b2a6b;
        }
        QFrame#Divider { background:#e2e8f0; }

        /* ======= NAV RAIL ======= */
        QFrame#NavRail { background:#f6f8fb; }
        QToolButton#NavBtn, QToolButton#NavBtnGhost {
            background:transparent;
            color:#64748b;
            border:none;
            border-radius:12px;
            font-size:11px;
            font-weight:600;
            padding:6px 0;
        }
        QToolButton#NavBtn { font-size:11px; }
        QToolButton#NavBtn:hover, QToolButton#NavBtnGhost:hover {
            background:#ffffff;
            color:#0a0a0a;
        }
        QToolButton#NavBtn:checked {
            background:#ffffff;
            color:#0a0a0a;
            border-left: 3px solid #0b2a6b;
            padding-left: 0;
        }
        /* icon size for nav buttons - first line is icon */

        /* ======= STACK WRAP ======= */
        QFrame#StackWrap { background:#ffffff; }
        QStackedWidget#ModuleStack { background:#ffffff; }

        /* ======= GROUP BOX (used by tabs internally) ======= */
        QGroupBox {
            font-weight:600;
            color:#0a0a0a;
            background:#ffffff;
            border:1px solid #e2e8f0;
            border-radius:12px;
            margin-top:16px;
            padding:16px 14px 12px 14px;
        }
        QGroupBox::title {
            subcontrol-origin: margin;
            subcontrol-position: top left;
            left:14px;
            padding:0 8px;
            background:#ffffff;
            color:#0b2a6b;
            font-size:10px;
            letter-spacing:1px;
            text-transform:uppercase;
            font-weight:700;
        }

        /* ======= GENERIC BUTTONS ======= */
        QPushButton {
            background:#ffffff;
            color:#0a0a0a;
            border:1px solid #e2e8f0;
            border-radius:10px;
            padding:9px 16px;
            font-weight:600;
        }
        QPushButton:hover  { border-color:#0a0a0a; }
        QPushButton:pressed{ background:#f6f8fb; }
        QPushButton:disabled {
            background:#f6f8fb; color:#94a3b8; border-color:#eef2f7;
        }
        QPushButton:focus { outline:none; border-color:#0b2a6b; }

        /* Primary (dark blue) */
        QPushButton#PrimaryBtn, QPushButton[primary="true"] {
            background:#0b2a6b; color:#ffffff;
            border:1px solid #0b2a6b;
            padding:10px 20px;
            font-weight:700;
            letter-spacing:0.3px;
        }
        QPushButton#PrimaryBtn:hover { background:#143a8a; border-color:#143a8a; }
        QPushButton#PrimaryBtn:pressed { background:#081e4d; }
        QPushButton#PrimaryBtn:disabled {
            background:#cbd5e1; color:#ffffff; border-color:#cbd5e1;
        }

        /* Danger (black) */
        QPushButton#DangerBtn {
            background:#0a0a0a; color:#ffffff;
            border:1px solid #0a0a0a;
        }
        QPushButton#DangerBtn:hover { background:#1f2937; }

        /* Secondary */
        QPushButton#SecondaryBtn {
            background:#ffffff; color:#0a0a0a;
            border:1px solid #e2e8f0;
            padding:11px 16px;
            font-weight:600;
        }
        QPushButton#SecondaryBtn:hover { border-color:#0a0a0a; }

        QPushButton#GhostBtn {
            background:transparent; color:#64748b;
            border:none; padding:4px 10px; font-size:11px;
        }
        QPushButton#GhostBtn:hover { color:#0a0a0a; }

        /* Arrow nav buttons (prev/next on detector preview) */
        QPushButton#ArrowBtn {
            background:#ffffff; color:#0a0a0a;
            border:1px solid #e2e8f0; border-radius:12px;
            font-size:18px; font-weight:700;
            min-width:48px; min-height:48px;
        }
        QPushButton#ArrowBtn:hover { background:#0b2a6b; color:#ffffff; border-color:#0b2a6b; }
        QPushButton#ArrowBtn:disabled { background:#f6f8fb; color:#cbd5e1; border-color:#eef2f7; }

        /* Module labels */
        QLabel#VideoNameLabel {
            font-size:13px; font-weight:700; color:#0a0a0a;
            background:#f6f8fb; border:1px solid #e2e8f0;
            border-radius:10px; padding:10px 14px;
        }
        QLabel#PreviewCanvas {
            background:#0a0a0a; border:1px solid #e2e8f0; border-radius:12px;
        }
        QLabel#RegionInfo {
            color:#0b2a6b; background:#eef2f7; border:1px solid #e2e8f0;
            border-radius:999px; padding:5px 12px;
            font-size:11px; font-weight:700;
        }

        /* ======= INPUTS ======= */
        QLineEdit, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {
            background:#ffffff;
            color:#0a0a0a;
            border:1px solid #e2e8f0;
            border-radius:8px;
            padding:7px 10px;
            selection-background-color:#0b2a6b;
            selection-color:#ffffff;
        }
        QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus,
        QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {
            border-color:#0b2a6b;
        }
        QComboBox::drop-down { border:none; width:22px; }
        QComboBox::down-arrow {
            image:none;
            border-left:4px solid transparent;
            border-right:4px solid transparent;
            border-top:5px solid #0a0a0a;
            margin-right:8px;
        }
        QComboBox QAbstractItemView {
            background:#ffffff; color:#0a0a0a;
            border:1px solid #e2e8f0;
            selection-background-color:#0b2a6b;
            selection-color:#ffffff;
            outline:none;
        }

        /* ======= CHECK / RADIO ======= */
        QCheckBox, QRadioButton { color:#0a0a0a; spacing:8px; }
        QCheckBox::indicator, QRadioButton::indicator {
            width:16px; height:16px;
            border:1.5px solid #cbd5e1; background:#ffffff;
        }
        QCheckBox::indicator { border-radius:4px; }
        QRadioButton::indicator { border-radius:8px; }
        QCheckBox::indicator:hover, QRadioButton::indicator:hover {
            border-color:#0a0a0a;
        }
        QCheckBox::indicator:checked, QRadioButton::indicator:checked {
            background:#0b2a6b; border-color:#0b2a6b;
        }

        /* ======= SLIDER ======= */
        QSlider::groove:horizontal {
            height:6px; background:#eef2f7; border-radius:3px;
        }
        QSlider::sub-page:horizontal {
            background:#0b2a6b; border-radius:3px;
        }
        QSlider::handle:horizontal {
            background:#ffffff;
            width:16px; height:16px;
            margin:-6px 0;
            border-radius:8px;
            border:2px solid #0a0a0a;
        }
        QSlider::handle:horizontal:hover { border-color:#0b2a6b; }

        /* ======= PROGRESS BAR ======= */
        QProgressBar {
            background:#eef2f7;
            color:#0a0a0a;
            border:1px solid #e2e8f0;
            border-radius:8px;
            text-align:center;
            height:20px;
            font-weight:700;
            font-size:11px;
        }
        QProgressBar::chunk {
            background:#0b2a6b;
            border-radius:6px;
        }

        /* ======= SCROLLBARS ======= */
        QScrollBar:vertical { background:transparent; width:10px; margin:0; }
        QScrollBar::handle:vertical { background:#cbd5e1; min-height:30px; border-radius:5px; }
        QScrollBar::handle:vertical:hover { background:#94a3b8; }
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }
        QScrollBar:horizontal { background:transparent; height:10px; margin:0; }
        QScrollBar::handle:horizontal { background:#cbd5e1; min-width:30px; border-radius:5px; }
        QScrollBar::handle:horizontal:hover { background:#94a3b8; }
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal { width:0; }
        QAbstractScrollArea { background:#ffffff; }
        QScrollArea { border:none; background:#ffffff; }

        /* ======= SPLITTERS ======= */
        QSplitter::handle { background:#e2e8f0; }
        QSplitter::handle:hover { background:#0b2a6b; }
        QSplitter::handle:horizontal { width:3px; }
        QSplitter::handle:vertical { height:3px; }

        /* ======= TABS (legacy fallback — none rendered now) ======= */
        QTabWidget::pane { border:1px solid #e2e8f0; border-radius:10px; background:#ffffff; }
        QTabBar::tab {
            background:transparent; color:#64748b; padding:9px 18px;
            margin-right:4px; border:none; border-radius:8px; font-weight:600;
        }
        QTabBar::tab:hover { color:#0a0a0a; background:#f6f8fb; }
        QTabBar::tab:selected { color:#ffffff; background:#0b2a6b; }

        /* ======= LOG DOCK ======= */
        QFrame#LogDock {
            background:#0a0a0a;
            border-top:1px solid #0a0a0a;
        }
        QLabel#LogTitle {
            color:#94a3b8; font-size:10px; font-weight:700; letter-spacing:1.5px;
        }
        QTextEdit#LogConsole {
            background:#0a0a0a;
            color:#93c5fd;
            border:none;
            font-family:'JetBrains Mono','Consolas','Courier New',monospace;
            font-size:11px;
            padding:8px;
        }
    """)

    win = App()
    win.show()
    sys.exit(app.exec())