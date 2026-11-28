"""Connects an AI app that starts MCP servers as a local program (like Claude Desktop) to
Desktop Gallery's AI control.

The AI app runs this with the bundled python.exe. It reads one JSON-RPC message per line
from stdin, sends it to the running Desktop Gallery (http://127.0.0.1:<port>/mcp, with
the access key) and writes the answer to stdout. Standard library only; it never talks
to anything but 127.0.0.1, and it ignores any proxy settings.

Settings come from the AI app's config (Settings > AI control > Copy setup for Claude Desktop):
    DG_MCP_URL    http://127.0.0.1:47615/mcp
    DG_MCP_TOKEN  the access key
"""
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

URL = os.environ.get("DG_MCP_URL", "http://127.0.0.1:47615/mcp")
TOKEN = os.environ.get("DG_MCP_TOKEN", "")
NOT_RUNNING = ("Desktop Gallery isn't reachable. Start Desktop Gallery and turn on Settings > AI control "
               "> Allow AI apps to connect.")


def _log(text):
    sys.stderr.write(f"[desktop-gallery bridge] {text}\n")
    sys.stderr.flush()


def _local_only(url: str) -> bool:
    u = urllib.parse.urlparse(url)
    return u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost")


class Bridge:
    def __init__(self):
        self.session = None
        self.version = None
        # an empty ProxyHandler: never send local traffic through a system proxy
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def post(self, msg: dict):
        """Returns the reply dict, or None for notifications / empty replies."""
        body = json.dumps(msg).encode("utf-8")
        req = urllib.request.Request(URL, data=body, method="POST", headers={
            "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
            "Authorization": f"Bearer {TOKEN}"})
        if self.session:
            req.add_header("Mcp-Session-Id", self.session)
        if self.version:
            req.add_header("MCP-Protocol-Version", self.version)
        try:
            with self.opener.open(req, timeout=30) as r:
                sid = r.headers.get("Mcp-Session-Id")
                data = r.read()
        except urllib.error.HTTPError as e:
            data = e.read()
            if e.code == 401:
                raise RuntimeError("Desktop Gallery refused the access key. Copy the setup again from "
                                   "Settings > AI control (the key may have been changed).")
            if e.code == 404 and msg.get("method") != "initialize":
                raise RuntimeError("Desktop Gallery was restarted. Restart the AI app (or reconnect) to continue.")
            try:
                return json.loads(data)
            except ValueError:
                raise RuntimeError(f"Desktop Gallery answered with HTTP {e.code}")
        except (urllib.error.URLError, OSError):
            raise RuntimeError(NOT_RUNNING)
        if sid:
            self.session = sid
        if not data:
            return None
        reply = json.loads(data)
        if msg.get("method") == "initialize" and isinstance(reply, dict):
            self.version = (reply.get("result") or {}).get("protocolVersion")
        return reply


def main():
    if not _local_only(URL):
        _log("DG_MCP_URL must be http://127.0.0.1:<port>/mcp. Refusing to connect anywhere else.")
        return 2
    if not TOKEN:
        _log("DG_MCP_TOKEN (the access key) is missing. Copy the setup from Settings > AI control.")
        return 2
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    bridge = Bridge()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            _log("ignored a line that isn't JSON")
            continue
        if not isinstance(msg, dict):
            continue
        try:
            reply = bridge.post(msg)
        except RuntimeError as e:
            _log(str(e))
            if "id" in msg and "method" in msg:
                reply = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32000, "message": str(e)}}
            else:
                reply = None
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    if bridge.session:                       # tell the app the session is over
        try:
            req = urllib.request.Request(URL, method="DELETE", headers={
                "Authorization": f"Bearer {TOKEN}", "Mcp-Session-Id": bridge.session})
            bridge.opener.open(req, timeout=3).close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
