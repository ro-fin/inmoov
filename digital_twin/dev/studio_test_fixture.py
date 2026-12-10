"""Test-only Studio on 127.0.0.1:8799 (in-process, no hardware, does not touch studio_runtime.json).
Usage: PYTHONPATH=.runtime-packages python digital_twin/dev/studio_test_fixture.py"""
import sys
import threading
from functools import partial
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import twin_server  # noqa: E402

root = twin_server.tk.Tk()
root.withdraw()
studio = twin_server.Studio(root)
server = twin_server.StudioServer(('127.0.0.1', 8799), partial(twin_server.Handler, studio=studio, token='fixture-token'))
server.daemon_threads = True
threading.Thread(target=server.serve_forever, daemon=True).start()
print('fixture ready', flush=True)
root.mainloop()
