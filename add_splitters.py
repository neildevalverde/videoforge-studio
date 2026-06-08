import re

def add_splitters():
    with open('videoforge_studio_pro_v2.py', 'r', encoding='utf-8') as f:
        code = f.read()

    # Find splitters and add names
    code = re.sub(
        r'(self\.splitter = QSplitter\(Qt\.Orientation\.Horizontal\))',
        r'\1\n        self.splitter.setObjectName("MontageMainSplitter")',
        code, count=1
    )
    code = re.sub(
        r'(center_splitter = QSplitter\(Qt\.Orientation\.Vertical\))',
        r'\1\n        center_splitter.setObjectName("MontageCenterSplitter")',
        code, count=1
    )
    code = re.sub(
        r'(splitter = QSplitter\(Qt\.Orientation\.Vertical\)\n\s+splitter\.setStyleSheet\("QSplitter::handle { background: #ccc; height: 4px; } QSplitter::handle:hover { background: #2196F3; }"\))',
        r'\1\n        splitter.setObjectName("ModuleSplitter")',
        code
    )
    code = re.sub(
        r'(det_splitter = QSplitter\(Qt\.Orientation\.Vertical\))',
        r'\1\n        det_splitter.setObjectName("DetectorSplitter")',
        code, count=1
    )

    # Now add a closeEvent to App to save splitter states
    # Find def closeEvent in App or add it
    app_class_idx = code.find("class App(QWidget):")
    if app_class_idx != -1:
        # Check if closeEvent exists
        if "def closeEvent(self, event):" in code[app_class_idx:]:
            # We would need to inject it. Let's just do it directly.
            pass
        else:
            # We'll inject closeEvent at the end of App
            close_event_code = """
    def closeEvent(self, event):
        # Salva o estado de todos os splitters
        settings = QSettings("VideoForge", "Studio")
        from PyQt6.QtWidgets import QSplitter
        for i, spl in enumerate(self.findChildren(QSplitter)):
            name = spl.objectName() or f"spl_{i}"
            settings.setValue(f"splitter_{name}", spl.saveState())
        super().closeEvent(event)
"""
            # Insert before the first top-level non-indented code block after App
            # App ends when the indentation goes back to 0. 
            app_end = code.find("\nif __name__ == ", app_class_idx)
            if app_end != -1:
                code = code[:app_end] + close_event_code + code[app_end:]

    # Also we need to inject the loading code in load_settings
    load_idx = code.find("def load_settings(self):")
    if load_idx != -1:
        # We find the end of load_settings block
        insert_idx = code.find("def ", load_idx + 10)
        if insert_idx != -1:
            load_splitter_code = """
        # Restaura splitters
        settings = QSettings("VideoForge", "Studio")
        from PyQt6.QtWidgets import QSplitter
        for i, spl in enumerate(self.findChildren(QSplitter)):
            name = spl.objectName() or f"spl_{i}"
            state = settings.value(f"splitter_{name}")
            if state:
                spl.restoreState(state)
"""
            # Put it right before the next def
            code = code[:insert_idx] + load_splitter_code + "\n    " + code[insert_idx:]

    with open('videoforge_studio_pro_v2.py', 'w', encoding='utf-8') as f:
        f.write(code)

if __name__ == "__main__":
    add_splitters()
