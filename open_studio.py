"""Open the authenticated local calibrator after its service is ready."""
import json
import os
import subprocess
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

def open_visible_browser(url):
    """Use a visible Edge window on Windows, even without a default HTTP app."""
    roots = (os.environ.get('ProgramFiles(x86)'), os.environ.get('ProgramFiles'))
    for root in roots:
        if not root:
            continue
        edge = Path(root) / 'Microsoft' / 'Edge' / 'Application' / 'msedge.exe'
        if edge.is_file():
            subprocess.Popen([str(edge), '--new-window', url], close_fds=True)
            return
    if not webbrowser.open(url, new=1):
        raise RuntimeError('No browser could open Studio. Install Microsoft Edge or set a default browser.')

def focus_existing_window():
    """An open Studio window is reused (it reconnects by itself); returns True when one was found."""
    if os.name != 'nt':
        return False
    import ctypes
    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def visit(hwnd, _):
        length = user32.GetWindowTextLengthW(hwnd)
        title = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title, length + 1)
        if title.value.startswith('InMoov Studio') and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True
    user32.EnumWindows(visit, 0)
    if not found:
        return False
    user32.ShowWindow(found[0], 9)          # SW_RESTORE
    user32.SetForegroundWindow(found[0])
    return True

def main():
    runtime=json.loads(Path(__file__).with_name('studio_runtime.json').read_text(encoding='utf-8'))
    url=runtime['url']
    parsed=urlsplit(url)
    if parsed.scheme!='http' or parsed.hostname!='127.0.0.1':
        raise ValueError('Expected the local Studio URL.')
    if focus_existing_window():
        return
    open_visible_browser(url+'&tab=robot&view=calibrator')

if __name__=='__main__': main()
