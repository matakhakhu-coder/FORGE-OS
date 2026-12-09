"""Serve the public map with an empty fixture and current publisher assets on loopback."""
import argparse
import shutil
import tempfile
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from streaming_fixture import render

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=0, help="default: use an available port")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="forgemap-streaming-") as tmp:
        out = Path(tmp)
        (out / "index.html").write_text(render(), encoding="utf-8")
        shutil.copytree(Path(__file__).resolve().parents[2] / "publisher/static", out / "static")
        handler = partial(SimpleHTTPRequestHandler, directory=tmp)
        with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
            print(f"Streaming preview: http://127.0.0.1:{server.server_port}/?panel=streaming", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
