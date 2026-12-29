"""Run a bundled aw-watcher-input against virtual kernel devices and count what it sends."""
import json, os, subprocess, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from evdev import AbsInfo, UInput, ecodes as e

BEATS = []

class H(BaseHTTPRequestHandler):
    def reply(self):
        n = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(n)
        if "/heartbeat" in self.path:
            BEATS.append(json.loads(body))
        out = json.dumps({"id": 1, "hostname": "t", "version": "t", "testing": True,
                          "timestamp": "2026-01-01T00:00:00Z", "duration": 0, "data": {}}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)
    do_GET = do_POST = reply
    def log_message(self, *a): pass

srv = ThreadingHTTPServer(("127.0.0.1", 5999), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()

def mouse(name):
    return UInput({e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE],
                   e.EV_REL: [e.REL_X, e.REL_Y, e.REL_WHEEL, e.REL_WHEEL_HI_RES]}, name=name)

def press(d, code):
    for v in (1, 0):
        d.write(e.EV_KEY, code, v); d.syn(); time.sleep(0.02)

def use_mouse(d):
    for _ in range(10): press(d, e.BTN_LEFT)
    for _ in range(20):
        d.write(e.EV_REL, e.REL_X, 5); d.write(e.EV_REL, e.REL_Y, -3); d.syn(); time.sleep(0.01)
    for _ in range(4):
        d.write(e.EV_REL, e.REL_WHEEL, 1); d.write(e.EV_REL, e.REL_WHEEL_HI_RES, 120); d.syn(); time.sleep(0.01)

def total(since=0):
    t = {}
    for b in BEATS[since:]:
        for k, v in b["data"].items():
            if k != "seq": t[k] = t.get(k, 0) + v
    return t

m = mouse("Virtual Mouse")
k = UInput({e.EV_KEY: list(range(1, 100))}, name="Virtual Keyboard")
ax = lambda mx: AbsInfo(0, 0, mx, 0, 0, 10)
pad = UInput({e.EV_KEY: [e.BTN_LEFT, e.BTN_TOUCH, e.BTN_TOOL_FINGER, e.BTN_TOOL_DOUBLETAP],
              e.EV_ABS: [(e.ABS_X, ax(1200)), (e.ABS_Y, ax(800))]}, name="Virtual Touchpad")
time.sleep(1)

env = dict(os.environ, HOME=tempfile.mkdtemp(), WAYLAND_DISPLAY="wayland-0")
log = open("watcher.log", "w")
p = subprocess.Popen([sys.argv[1], "--testing", "--host", "127.0.0.1", "--port", "5999"],
                     env=env, stdout=log, stderr=subprocess.STDOUT)
time.sleep(6)

def phase(name, act):
    n = len(BEATS)
    act()
    time.sleep(11)  # one 5 s window, plus the one aw-client holds back
    print(f"{name:34} {total(n)}", flush=True)

def use_pad():
    pad.write(e.EV_KEY, e.BTN_TOOL_FINGER, 1); pad.write(e.EV_KEY, e.BTN_TOUCH, 1)
    for i in range(20):
        pad.write(e.EV_ABS, e.ABS_X, 100 + i * 10); pad.write(e.EV_ABS, e.ABS_Y, 100 + i * 5); pad.syn(); time.sleep(0.01)
    pad.write(e.EV_KEY, e.BTN_TOUCH, 0); pad.write(e.EV_KEY, e.BTN_TOOL_FINGER, 0); pad.syn()

phase("keyboard, 15 presses", lambda: [press(k, e.KEY_A) for _ in range(15)])
phase("mouse, 10 clicks, 100/60, wheel 4", lambda: use_mouse(m))
phase("touchpad, 190/95", use_pad)
def plugged_later():
    m2 = mouse("Mouse plugged in later"); time.sleep(6); use_mouse(m2)
phase("second mouse, plugged in later", plugged_later)
print("still running:", p.poll() is None, "exit:", p.poll())
p.terminate(); p.wait(10)
log.close()
print("--- watcher log\n" + open("watcher.log").read()[-3000:])
