"""Offline Live transport tests. Synthetic pixels only, no model or app required."""

import json
import os
import secrets
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

LIVE = Path(__file__).resolve().parents[1] / "live"
LIBRARY = LIVE / "net/target/release/liblivenet.dylib"
sys.path.insert(0, str(LIVE))
import mlx_server
import server
import wire


class LocalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name) / "session"
        self.run_dir.mkdir(mode=0o700)
        self.path = self.run_dir.parent / "endpoint.json"

    def test_publish_only_after_ready(self):
        key = secrets.token_hex(32)
        with mlx_server.endpoint(self.run_dir, 9000, key) as ready:
            self.assertFalse(self.path.exists())
            ready()
            self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
            self.assertEqual(self.path.stat().st_uid, os.getuid())
            self.assertEqual(json.loads(self.path.read_text()),
                             {"relay": "127.0.0.1:9000", "key": key, "asr": "0"})
        self.assertFalse(self.path.exists())
        self.assertFalse(any(self.run_dir.iterdir()))

    def test_do_not_replace_or_remove_another_endpoint(self):
        with mlx_server.endpoint(self.run_dir, 9000, "test") as ready:
            ready()
            self.path.unlink()
            self.path.write_text("different server")
        with self.assertRaises(SystemExit):
            with mlx_server.endpoint(self.run_dir, 9000, "test") as ready:
                ready()
        self.assertEqual(self.path.read_text(), "different server")

    def test_private_defaults_do_not_affect_other_backends(self):
        self.assertEqual(server.options(self.run_dir), {})
        defaults = {"sizes": [[1280, 736]], "dump": False}
        self.assertEqual(server.options(self.run_dir, mlx=True), defaults)
        (self.run_dir / "options.json").write_text('{"audio": true, "sizes": [[640, 384]]}')
        self.assertEqual(server.options(self.run_dir, mlx=True),
                         {"sizes": [[640, 384]], "dump": False})
        row = dict(n=5, first=37.0, tokens=18, say="s", jpg="pixels", prompt="s",
                   thought="s", text="s", stamp="s", heard="s", unknown=2)
        self.assertEqual(server.timings([row]), [dict(n=5, first=37.0, tokens=18)])
        self.assertEqual(server.timings([dict(did=8, done=41, error="s")]),
                         [dict(did=8, done=41, failed=1)])

    @unittest.skipUnless(sys.platform == "darwin" and LIBRARY.is_file(), "build live/net on Mac")
    def test_loopback_hevc(self):
        # Rust's listener lives for the duration of its process. Keep the port and
        # environment isolated from subsequent tests.
        subprocess.run([sys.executable, "-B", __file__, "--check-link"], check=True, timeout=30)


def check_link():
    import av
    import numpy as np
    import session
    from backends.rgb import RGBFrames
    from frame_codec import delta_frame

    os.environ.update(LIVE_KEY=secrets.token_hex(32), LIVE_LOOPBACK="1", LIVE_BIND="0.0.0.0")
    net = wire.Net(str(LIBRARY))
    assert net.l.ln_loopback() == 1
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    listener = net.listen(port)
    assert listener
    client = net.connect(f"127.0.0.1:{port}")
    peer = net.accept(listener, 3000)
    assert peer
    try:
        fds = subprocess.check_output(["/usr/sbin/lsof", "-nP", "-a", "-p", str(os.getpid()),
                                       "-i", "-Fn"], text=True)
        names = [line[1:] for line in fds.splitlines() if line.startswith("n")]
        assert len(names) == 3 and all(n.startswith("127.0.0.1:") for n in names), names
        # Two pictures in one HEVC stream. Only tile 0 changes on the second.
        w, h, tile = 1280, 736, 32
        enc = av.CodecContext.create("libx265", "w")
        enc.width, enc.height, enc.pix_fmt, enc.time_base = w, h, "yuv420p", Fraction(1, 30)
        enc.options = {"preset": "ultrafast", "tune": "zerolatency", "x265-params":
                       "pools=none:frame-threads=1:bframes=0:repeat-headers=1:log-level=error"}
        mask_bytes = (w // tile * (h // tile) + 7) // 8
        stream = SimpleNamespace(name="test", frames=RGBFrames(None), pix=None, film=None,
                                 have=wire.NONE, lost=False, view=0, link=peer, resyncs=0)

        def transfer(n, body):
            base = wire.NONE if not n else n - 1
            client.send(wire.FRAME, wire.frame(n, n * 33, base, w, h, 0, body))
            kind, data = peer.recv(3000)
            number, t, reference, width, height, *_rest, payload = wire.parse_frame(data)
            assert (kind, number, reference, width, height) == (wire.FRAME, n, base, w, h)
            output = session.Session._decode(stream, t, number, reference, width, height,
                                             payload, f"test-{n}")
            assert output is not None and not stream.lost
            peer.send(wire.LOG, wire.ctrl(received=n))
            assert client.recv(3000) == (wire.LOG, wire.ctrl(received=n))
            return np.frombuffer(output, np.uint8).reshape(h, w, 3)

        for n, color in enumerate([255, 0]):
            image = np.full((h, w, 3), color, np.uint8)
            frame = av.VideoFrame.from_ndarray(image, format="rgb24")
            frame.pts = n
            packet, = enc.encode(frame)
            mask = b"\xff" * mask_bytes if not n else b"\x01" + bytes(mask_bytes - 1)
            body = b"H265" + struct.pack("<BBH", int(not n), tile, n) + mask + bytes(packet)
            pixels = transfer(n, body)
            assert np.all(np.abs(pixels[:tile, :tile].astype(int) - color) < 5)
            assert pixels[tile:, :].min() > 250 and pixels[:, tile:].min() > 250
        # The Mac can switch to exact RGB deltas for smaller changes.
        updated = pixels.copy()
        updated[-tile:, -tile:] = [12, 34, 56]
        _, delta, _ = delta_frame(updated, pixels, "test-2", "test-1")
        assert np.array_equal(transfer(2, delta), updated)
        assert np.array_equal(transfer(3, b""), updated)
    finally:
        client.close()
        peer.close()


if __name__ == "__main__":
    if sys.argv[1:] == ["--check-link"]:
        check_link()
    else:
        unittest.main()
