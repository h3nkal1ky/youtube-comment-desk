from pathlib import Path

def sources():
    root = Path(__file__).resolve().parents[1] / 'ytcomment'
    return '\n'.join(path.read_text(encoding='utf8') for path in [root/'qt_gui.py', *sorted(root.glob('ui_*.py'))])
