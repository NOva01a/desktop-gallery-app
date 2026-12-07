"""Tests AI control (MCP) end to end: the real main window runs offscreen, a client talks
to it through mcp_bridge.py exactly like Claude Desktop would, and a set of hostile
requests checks the safety rules.

Run from the repository root:
    python tools/mcp_test.py
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_DIR = os.path.join(ROOT, "files", "app")
sys.path.insert(0, APP_DIR)

from PySide6.QtCore import QObject, QTimer, Signal  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

PORT = 47999
failures = []


def check(name, cond, info=""):
    print(("  ok    " if cond else "  FAIL  ") + name + ("" if cond else f"   [{info}]"), flush=True)
    if not cond:
        failures.append(name)


def raw(method="POST", body=None, headers=None, token=None, path="/mcp", ctype="application/json"):
    """One HTTP request straight to the server; returns (status, parsed body or text, headers)."""
    h = {"Host": f"127.0.0.1:{PORT}"}
    if ctype:
        h["Content-Type"] = ctype
    if token:
        h["Authorization"] = f"Bearer {token}"
    h.update(headers or {})
    data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=data, method=method, headers=h)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10) as r:
            txt, st, hd = r.read(), r.status, r.headers
    except urllib.error.HTTPError as e:
        txt, st, hd = e.read(), e.code, e.headers
    try:
        return st, json.loads(txt) if txt else None, hd
    except ValueError:
        return st, txt.decode(errors="replace"), hd


class BridgeClient:
    """Talks MCP over stdio to mcp_bridge.py, like an AI desktop app."""

    def __init__(self, token):
        env = dict(os.environ, DG_MCP_URL=f"http://127.0.0.1:{PORT}/mcp", DG_MCP_TOKEN=token)
        self.p = subprocess.Popen([sys.executable, "-I", os.path.join(APP_DIR, "mcp_bridge.py")], env=env,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, encoding="utf-8")
        self.n = 0

    def send(self, method, params=None, notify=False):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not notify:
            self.n += 1
            msg["id"] = self.n
        self.p.stdin.write(json.dumps(msg) + "\n")
        self.p.stdin.flush()
        if notify:
            return None
        return json.loads(self.p.stdout.readline())

    def call(self, name, args=None):
        return self.send("tools/call", {"name": name, "arguments": args or {}})["result"]

    def close(self):
        self.p.stdin.close()
        self.p.wait(10)
        return self.p.stderr.read()


def text_of(result):
    return json.loads(next(c["text"] for c in result["content"] if c["type"] == "text"))


# =====================================================================================
def run_tests(w, token):
    from dgallery.settings import settings
    srv = w.mcp.server

    print("Client through the bridge (like Claude Desktop)")
    c = BridgeClient(token)
    r = c.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                              "clientInfo": {"name": "test-client", "version": "1"}})
    check("initialize", r.get("result", {}).get("serverInfo", {}).get("name") == "desktop-gallery", r)
    check("protocol version agreed", r["result"]["protocolVersion"] == "2025-06-18")
    c.send("notifications/initialized", notify=True)
    tools = {t["name"]: t for t in c.send("tools/list")["result"]["tools"]}
    check("5 read-only tools listed", set(tools) == {"get_app_state", "get_project", "get_clip", "list_media",
                                                       "get_preview_image"}, list(tools))
    check("all tools marked read-only", all(t["annotations"]["readOnlyHint"] for t in tools.values()))

    st = text_of(c.call("get_app_state"))
    check("app state: project open in Edit tab", st["edit_tab"]["mode"] == "video_project", st)
    check("app state: gallery folders by name only", st["gallery_folders"] == ["gallery"], st["gallery_folders"])

    pr = text_of(c.call("get_project"))
    clips = [cl for t in pr["tracks"] for cl in t["clips"]]
    check("project: one clip", len(clips) == 1, pr)
    check("project: clip path relative to gallery", clips and clips[0]["in_gallery"] == "gallery/album/red.png",
          clips)
    check("project: no full paths anywhere", tempfile.gettempdir() not in json.dumps(pr))

    cl = text_of(c.call("get_clip", {"clip_id": clips[0]["id"]}))
    check("clip details", cl["settings"]["scale"] == 1.0 and cl["track"]["kind"] == "video", cl)
    bad = c.call("get_clip", {"clip_id": "nope"})
    check("unknown clip id -> error", bad.get("isError"))

    media = text_of(c.call("list_media", {"kind": "photo", "limit": 10}))
    check("list media", media["total_matching"] == 2 and {i["path"] for i in media["items"]} ==
          {"gallery/album/red.png", "gallery/blue.png"}, media)
    check("list media: no full paths", tempfile.gettempdir() not in json.dumps(media))
    check("list media: name filter", text_of(c.call("list_media", {"name_contains": "BLUE"}))["total_matching"] == 1)

    img = c.call("get_preview_image", {"max_size": 256})
    imgs = [x for x in img.get("content", []) if x["type"] == "image"]
    check("preview image returned", bool(imgs) and imgs[0]["mimeType"] == "image/png", img)

    print("Argument checks")
    check("unknown argument refused", c.call("list_media", {"evil": 1}).get("isError"))
    check("out-of-range number refused", c.call("list_media", {"limit": 100000}).get("isError"))
    check("wrong type refused", c.call("list_media", {"limit": "10"}).get("isError"))
    check("bad enum refused", c.call("list_media", {"kind": "exe"}).get("isError"))
    check("too-long text refused", c.call("get_clip", {"clip_id": "x" * 1000}).get("isError"))
    check("unknown tool refused", c.call("delete_everything").get("isError"))

    print("Pause")
    QTimer.singleShot(0, lambda: None)
    srv.paused = True
    p = c.call("get_app_state")
    check("paused -> tool calls refused", p.get("isError") and "paused" in p["content"][0]["text"])
    srv.paused = False
    check("resumed -> works again", not c.call("get_app_state").get("isError"))
    err = c.close()
    check("bridge closed cleanly", c.p.returncode == 0, err)

    print("Hostile requests")
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "x"}}}
    s, _, _ = raw(body=init)
    check("no access key -> 401", s == 401, s)
    s, _, _ = raw(body=init, token="wrong" * 10)
    check("wrong access key -> 401", s == 401, s)
    s, _, _ = raw(body=init, token=token, headers={"Origin": "https://evil.example"})
    check("request from a web page (Origin) -> 403", s == 403, s)
    s, _, _ = raw(body=init, token=token, headers={"Sec-Fetch-Site": "cross-site"})
    check("cross-site fetch -> 403", s == 403, s)
    s, _, _ = raw(body=init, token=token, headers={"Host": "evil.example:47999"})
    check("DNS-rebinding Host -> 403", s == 403, s)
    s, _, _ = raw(body=init, token=token, ctype="text/plain")
    check("non-JSON body (simple browser form) -> 415", s == 415, s)
    s, _, _ = raw(body=b"x" * (1024 * 1024 + 10), token=token)
    check("body over 1 MB -> 413", s == 413, s)
    s, _, _ = raw(body=b"{not json", token=token)
    check("broken JSON -> 400", s == 400, s)
    s, _, _ = raw(body=[init], token=token)
    check("batch arrays refused", s == 400, s)
    s, b, _ = raw(body={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, token=token)
    check("no session -> 404", s == 404, s)
    s, _, _ = raw(body={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, token=token,
                  headers={"Mcp-Session-Id": "made-up"})
    check("made-up session -> 404", s == 404, s)
    s, _, _ = raw("GET", token=token, ctype=None)
    check("GET -> 405", s == 405, s)
    s, _, hd = raw("OPTIONS", ctype=None, headers={"Origin": "https://evil.example"})
    check("CORS preflight gets no CORS headers", "Access-Control-Allow-Origin" not in hd, dict(hd))
    s, _, _ = raw(body=init, token=token, path="/other")
    check("other paths -> 404", s == 404, s)

    print("Lockout after repeated wrong keys")
    for _ in range(12):
        raw(body=init, token="wrong" * 10)
    s, _, _ = raw(body=init, token=token)
    check("locked even with the right key", s == 429, s)
    srv._locked_until = 0                     # end the lock for the remaining tests

    print("Network exposure")
    lan_ip = None
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as so:
            so.connect(("10.255.255.255", 1))
            lan_ip = so.getsockname()[0]
    except OSError:
        pass
    if lan_ip and not lan_ip.startswith("127."):
        try:
            socket.create_connection((lan_ip, PORT), timeout=2).close()
            check(f"not reachable on the network address {lan_ip}", False, "connected")
        except OSError:
            check(f"not reachable on the network address {lan_ip}", True)
    else:
        print("  (skipped: no network address)")
    sock = socket.socket()
    try:
        sock.bind(("127.0.0.1", PORT))
        check("port can't be taken by another program", False, "bound")
    except OSError:
        check("port can't be taken by another program", True)
    finally:
        sock.close()

    print("Activity log")
    log = srv.log.snapshot()
    check("tool calls logged", any(e["kind"] == "tool" and e["ok"] for e in log))
    check("refusals logged", any(e["kind"] == "security" and not e["ok"] for e in log))

    print("Turning off")
    done = threading.Event()
    w._test_call.emit(lambda: (w.mcp.turn_off(), done.set()))
    done.wait(5)
    time.sleep(0.3)
    try:
        socket.create_connection(("127.0.0.1", PORT), timeout=2).close()
        check("server stops when turned off", False, "still listening")
    except OSError:
        check("server stops when turned off", True)
    check("setting saved as off", settings().get("mcp/enabled") is False)


# =====================================================================================
class _Caller(QObject):
    sig = Signal(object)


def main():
    QApplication.setOrganizationName("DesktopGalleryTest")
    QApplication.setApplicationName("Desktop Gallery MCP test")
    app = QApplication([])
    from dgallery import project as P
    from dgallery.app import MainWindow
    from dgallery.settings import settings

    s = settings()
    s.q.clear()
    check("AI control is off by default", s.get("mcp/enabled") is False)

    tmp = tempfile.mkdtemp()
    gal = os.path.join(tmp, "gallery")
    os.makedirs(os.path.join(gal, "album"))
    for name, col in (("album/red.png", "red"), ("blue.png", "blue")):
        im = QImage(320, 180, QImage.Format_RGB32)
        im.fill(QColor(col))
        im.save(os.path.join(gal, name))

    w = MainWindow(gal)
    w.show()
    caller = _Caller()
    caller.sig.connect(lambda fn: fn())
    w._test_call = caller.sig
    check("no server before it's turned on", not w.mcp.server.running)

    s.set("mcp/enabled", True)
    s.set("mcp/port", PORT)
    blocker = socket.socket()                         # another program holding the port for a moment
    if sys.platform != "win32":                       # (allowed past connections from an earlier run)
        blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    blocker.bind(("127.0.0.1", PORT))
    blocker.listen(1)
    w.mcp.apply_settings()
    check("busy port: keeps retrying instead of failing", w.mcp.server.starting and not w.mcp.server.running)
    blocker.close()
    t_end = time.time() + 8
    while time.time() < t_end and not w.mcp.server.running:
        app.processEvents()
        time.sleep(0.05)
    token = s.get("mcp/token")
    check("starts once the port is free, and makes a key", w.mcp.server.running and len(token) >= 40, w.mcp.server.error)

    # a project with one picture, open in the Edit tab
    pr = P.Project.new("Test project", 1280, 720, 30.0)
    clip = P.Clip(kind="image", path=os.path.join(gal, "album", "red.png"), src_w=320, src_h=180)
    P.place(pr, pr.main_track(), clip, 0.0)
    w.project_editor.set_project(pr)
    w.edit_stack.setCurrentWidget(w.project_editor)
    w.set_tab(w.TAB_EDIT)

    result = {}

    def worker():
        deadline = time.time() + 20                   # wait for the folder scan and a preview frame
        while time.time() < deadline and (len(w.all_items) < 2 or w.mcp.server.main is None):
            time.sleep(0.1)
        time.sleep(1.0)
        try:
            run_tests(w, token)
        except Exception as e:
            import traceback
            traceback.print_exc()
            failures.append(f"crashed: {e}")
        result["done"] = True
        caller.sig.emit(app.quit)

    threading.Thread(target=worker, daemon=True).start()
    QTimer.singleShot(90000, app.quit)
    app.exec()
    w.mcp.shutdown()
    s.q.clear()
    print()
    if failures or not result.get("done"):
        print(f"{len(failures)} check(s) failed" if failures else "Timed out")
        sys.exit(1)
    print("All AI control checks passed")


if __name__ == "__main__":
    main()
