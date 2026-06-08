import re

def rewrite_app_init():
    with open('videoforge_studio_pro_v2.py', 'r', encoding='utf-8') as f:
        code = f.read()

    # Find where the App class starts
    app_class_idx = code.find("class App(QWidget):")
    if app_class_idx == -1:
        print("Could not find App class")
        return
        
    start_str = "    def init_ui(self):"
    end_str = "    def create_detector_tab(self):"
    
    start_idx = code.find(start_str, app_class_idx)
    end_idx = code.find(end_str, app_class_idx)
    
    if start_idx == -1 or end_idx == -1:
        print("Could not find init_ui or create_detector_tab in App class")
        return
        
    new_init_ui = """    def init_ui(self):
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
        self.breadcrumb = QLabel("DETECTOR  ·  Pasta vazia")
        self.breadcrumb.setStyleSheet("font-size: 11px; color: #475569;")
        title_box.addWidget(brand)
        title_box.addWidget(self.breadcrumb)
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

        tb.addWidget(_pill("Sistema pronto", "#16a34a"))
        tb.addWidget(_pill(f"OCR {'ativo' if TESSERACT_AVAILABLE else 'off'}", "#16a34a" if TESSERACT_AVAILABLE else "#dc2626"))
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

        nav_items = [("🔍", "Detector"), ("🎬", "Montagem"), ("🖼", "Thumbs"), ("📝", "OCR"), ("✂", "Legendas")]
        for idx, (icon, label) in enumerate(nav_items):
            btn = QToolButton()
            btn.setCheckable(True)
            btn.setText(f"{icon}\\n{label}")
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            btn.setFixedSize(64, 60)
            btn.setStyleSheet('''
                QToolButton { border: none; border-radius: 6px; font-size: 10px; color: #475569; font-weight: 500; }
                QToolButton:hover { background: #eef2f7; }
                QToolButton:checked { background: #ffffff; color: #0b2a6b; font-weight: 600; border-left: 3px solid #0b2a6b; border-radius: 0px; }
            ''')
            btn.clicked.connect(lambda _, i=idx: self._select_module(i))
            self._nav_group.addButton(btn, idx)
            self._nav_buttons.append(btn)
            rl.addWidget(btn)
        rl.addStretch()
        main_row.addWidget(rail)

        # ------------------------------------------------------------
        # 3. ACTION PANEL (88px, Vertical)
        # ------------------------------------------------------------
        action_panel = QFrame()
        action_panel.setFixedWidth(88)
        action_panel.setStyleSheet("background: #eef2f7; border-right: 1px solid #e2e8f0;")
        al = QVBoxLayout(action_panel)
        al.setContentsMargins(8, 16, 8, 16)
        al.setSpacing(12)

        self.btn_toggle_log = QPushButton("📋\\nLOG")
        self.btn_toggle_log.setCheckable(True)
        self.btn_toggle_log.setFixedSize(72, 60)
        self.btn_toggle_log.setStyleSheet('''
            QPushButton { background: #ffffff; border: 1px solid #e2e8f0; border-radius: 8px; color: #0a0a0a; font-weight: 600; font-size: 11px; }
            QPushButton:hover { background: #f6f8fb; }
            QPushButton:checked { background: #0a0a0a; color: #ffffff; }
        ''')
        self.btn_toggle_log.clicked.connect(self._toggle_log_dock)
        al.addWidget(self.btn_toggle_log)
        
        div_ap = QFrame()
        div_ap.setFixedHeight(1)
        div_ap.setStyleSheet("background: #e2e8f0;")
        al.addWidget(div_ap)

        # Global Action Button
        self.btn_global_action = QPushButton("Executar")
        self.btn_global_action.setFixedSize(72, 60)
        self.btn_global_action.setStyleSheet('''
            QPushButton { background: #0b2a6b; color: white; border-radius: 8px; font-weight: 600; font-size: 11px; }
            QPushButton:hover { background: #143a8a; }
            QPushButton:disabled { background: #94a3b8; }
        ''')
        al.addWidget(self.btn_global_action)
        al.addStretch()
        main_row.addWidget(action_panel)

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
        
        self.montage_tab = MontageTab(self.signals, self.log)
        self.tabs.addWidget(self.montage_tab)
        
        self.thumbnail_tab = ThumbnailTab(self.signals, self.log)
        self.tabs.addWidget(self.thumbnail_tab)
        
        self.ocr_tab = OCRTab(self.signals, self.log)
        self.tabs.addWidget(self.ocr_tab)
        
        self.trim_tab = TrimLegendasTab(self.signals, self.log)
        self.tabs.addWidget(self.trim_tab)
        
        wl.addWidget(self.tabs)
        main_row.addWidget(workspace_wrap, 1)

        # ------------------------------------------------------------
        # 5. INSPECTOR (300px, Direita)
        # ------------------------------------------------------------
        self.inspector_panel = QFrame()
        self.inspector_panel.setFixedWidth(300)
        self.inspector_panel.setStyleSheet("background: #ffffff; border-left: 1px solid #e2e8f0;")
        il = QVBoxLayout(self.inspector_panel)
        il.setContentsMargins(16, 16, 16, 16)
        il.setSpacing(16)
        
        insp_title = QLabel("INSPECTOR")
        insp_title.setStyleSheet("font-weight: bold; font-size: 12px; color: #475569; letter-spacing: 1px;")
        il.addWidget(insp_title)
        
        self.inspector_stack = QStackedWidget()
        il.addWidget(self.inspector_stack, 1)
        
        self.global_progress = QProgressBar()
        self.global_progress.setFixedHeight(12)
        self.global_progress.setTextVisible(False)
        self.global_progress.setStyleSheet('''
            QProgressBar { background: #e2e8f0; border-radius: 6px; }
            QProgressBar::chunk { background: #0b2a6b; border-radius: 6px; }
        ''')
        self.global_progress.setVisible(False)
        il.addWidget(self.global_progress)
        
        main_row.addWidget(self.inspector_panel)

        root.addLayout(main_row, 1)

        # ------------------------------------------------------------
        # 6. LOG DOCK (Base, Retrátil)
        # ------------------------------------------------------------
        self.log_dock = QFrame()
        self.log_dock.setStyleSheet("background: #0a0a0a; border-top: 1px solid #1e293b;")
        ld = QVBoxLayout(self.log_dock)
        ld.setContentsMargins(16, 8, 16, 8)
        ld.setSpacing(4)

        log_head = QHBoxLayout()
        log_title = QLabel("CONSOLE DE DEPURAÇÃO")
        log_title.setStyleSheet("color: #94a3b8; font-weight: bold; font-size: 11px;")
        log_head.addWidget(log_title)
        log_head.addStretch()
        btn_clear_log = QPushButton("Limpar")
        btn_clear_log.setStyleSheet("color: #cbd5e1; background: transparent; border: none; font-size: 11px;")
        btn_clear_log.clicked.connect(lambda: self.log_text.clear())
        log_head.addWidget(btn_clear_log)
        ld.addLayout(log_head)

        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setStyleSheet("background: transparent; color: #22c55e; font-family: 'Courier New', monospace; font-size: 11px; border: none;")
        ld.addWidget(self.log_text, 1)

        self.log_dock.setMaximumHeight(0)
        self._log_open = False
        root.addWidget(self.log_dock)

        self._log_anim = QPropertyAnimation(self.log_dock, b"maximumHeight")
        self._log_anim.setDuration(250)
        self._log_anim.setEasingCurve(QEasingCurve.Type.OutExpo)

        self._nav_buttons[0].setChecked(True)
        self._select_module(0)

    def _select_module(self, idx: int):
        self.tabs.setCurrentIndex(idx)
        labels = ["DETECTOR", "MONTAGEM", "THUMBNAILS", "OCR", "LEGENDAS"]
        if hasattr(self, "breadcrumb"):
            self.breadcrumb.setText(f"{labels[idx]}  ·  Pronto")
        if idx < len(self._nav_buttons):
            self._nav_buttons[idx].setChecked(True)

    def _toggle_log_dock(self):
        self._log_open = not self._log_open
        target = 250 if self._log_open else 0
        self._log_anim.stop()
        self._log_anim.setStartValue(self.log_dock.maximumHeight())
        self._log_anim.setEndValue(target)
        self._log_anim.start()

"""
    
    modified_code = code[:start_idx] + new_init_ui + code[end_idx:]
    with open('videoforge_studio_pro_v2.py', 'w', encoding='utf-8') as f:
        f.write(modified_code)
    print("Successfully replaced App.init_ui and related layout code.")

if __name__ == '__main__':
    rewrite_app_init()
