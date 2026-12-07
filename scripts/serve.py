"""Local static server for the app with HTTP Range support (PMTiles reads byte ranges; the
standard library http.server does not support Range). Development and checks only.
usage: python scripts/serve.py [port] [--bind 127.0.0.1] [-d DIR]
"""
from __future__ import annotations

import argparse
import functools
import os
import re
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer


class RangeHandler(SimpleHTTPRequestHandler):
    def send_head(self):
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip())
        path = self.translate_path(self.path)
        if not m or not os.path.isfile(path):
            return super().send_head()
        size = os.path.getsize(path)
        a, b = m.groups()
        start, end = (int(a), int(b) if b else size - 1) if a else (max(size - int(b or 0), 0), size - 1)
        end = min(end, size - 1)
        if start > end:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.end_headers()
            return None
        f = open(path, "rb")
        f.seek(start)
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(path))
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        self._remaining = end - start + 1
        return f

    def copyfile(self, source, outputfile):
        n = getattr(self, "_remaining", None)
        if n is None:
            return super().copyfile(source, outputfile)
        self._remaining = None
        while n > 0:
            buf = source.read(min(n, 1 << 16))
            if not buf:
                break
            outputfile.write(buf)
            n -= len(buf)


class Server(ThreadingHTTPServer):
    request_queue_size = 128  # listen backlog (default 5): bursts of tile range requests were refused


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("port", nargs="?", type=int, default=8000)
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("-d", "--directory", default=os.getcwd())
    a = ap.parse_args()
    RangeHandler.extensions_map.update({".pmtiles": "application/octet-stream", ".mjs": "text/javascript",
                                        ".pbf": "application/x-protobuf", ".geojson": "application/geo+json"})
    h = functools.partial(RangeHandler, directory=a.directory)
    with Server((a.bind, a.port), h) as s:
        print(f"serving {a.directory} on http://{a.bind}:{a.port}/")
        s.serve_forever()


if __name__ == "__main__":
    main()
