"""Serve only a release marker on the runner's loopback interface."""
import os
import re
import tempfile
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.request import urlopen

sha = os.environ["RELEASE_SHA"]
if not re.fullmatch("[0-9a-f]{40}", sha):
    raise ValueError("Invalid SHA")
with tempfile.TemporaryDirectory() as root:
    Path(root, "index.html").write_text(sha)
    with HTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=root)) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with urlopen(f"http://127.0.0.1:{server.server_port}/", timeout=5) as response:
            if response.read().decode() != sha:
                raise RuntimeError("Unexpected release")
        server.shutdown()
print("Verified test release", sha)
