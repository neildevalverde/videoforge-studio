import re

def remove_montage_log():
    with open('videoforge_studio_pro_v2.py', 'r', encoding='utf-8') as f:
        code = f.read()

    start_marker = "        # ── LEFT: log panel ──────────────────────"
    end_marker = "        self.splitter.addWidget(left)"
    
    start_idx = code.find(start_marker)
    end_idx = code.find(end_marker)
    
    if start_idx != -1 and end_idx != -1:
        # include the end_marker and the newline
        end_idx += len(end_marker)
        code = code[:start_idx] + code[end_idx:]
        
    with open('videoforge_studio_pro_v2.py', 'w', encoding='utf-8') as f:
        f.write(code)

if __name__ == '__main__':
    remove_montage_log()
