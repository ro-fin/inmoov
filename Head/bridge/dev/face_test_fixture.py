"""Test fixture for digital_twin/dev/verify-face-agent.mjs: the real head agent HTTP server (port 8767)
with a fake Uno, plus a static server for Head/control_ui on 8775. No hardware. Usage: face_test_fixture.py <lines.json>"""
import functools
import http.server
import json
import sys
import threading
import time
from pathlib import Path

BRIDGE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BRIDGE))
import head_agent as ha            # noqa: E402
import test_head_agent as tha      # noqa: E402

UI_PORT = 8775
agent, ports, clock = tha.make_agent(face_origins=[f"http://127.0.0.1:{UI_PORT}"])
agent.clock = time.monotonic
agent.connect_serial()
api = ha.make_server(agent, "127.0.0.1", 8767, "face-test-token")
threading.Thread(target=api.serve_forever, daemon=True).start()
handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(BRIDGE.parent / "control_ui"))
handler.log_message = lambda *a: None
ui = http.server.ThreadingHTTPServer(("127.0.0.1", UI_PORT), handler)
threading.Thread(target=ui.serve_forever, daemon=True).start()
out = Path(sys.argv[1])
print("ready", flush=True)
while True:                        # publish what reached the fake Uno, for the browser test
    agent.tick()
    tmp = out.with_suffix(".tmp"); tmp.write_text(json.dumps(ports[0].lines)); tmp.replace(out)
    time.sleep(0.05)
