import re

def replace_log_display():
    with open('videoforge_studio_pro_v2.py', 'r', encoding='utf-8') as f:
        code = f.read()

    code = re.sub(r'self\.log_display\.append\(msg\)', 'self.log_func(msg)', code)
    code = re.sub(r'\s*self\.log_display\.verticalScrollBar\(\)\.setValue\([^)]+\)', '', code)
    code = re.sub(r'\s*self\.log_display\.verticalScrollBar\(\)\.maximum\(\)', '', code)

    with open('videoforge_studio_pro_v2.py', 'w', encoding='utf-8') as f:
        f.write(code)

if __name__ == '__main__':
    replace_log_display()
