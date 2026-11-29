"""End-to-end checks against a real Engine on test ports (no virtual camera, no phone).

    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import asyncio
import ssl
import sys
import tempfile
import unittest
from pathlib import Path

import aiohttp
from cryptography import x509

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bbs_cam import updates  # noqa: E402
from bbs_cam.engine import Engine, EngineError  # noqa: E402
from bbs_cam.settings import Settings  # noqa: E402
from fake_phone import stream  # noqa: E402

PORT, OVERLAY_PORT = 28443, 28444


class EngineCase(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.engine = Engine(port=PORT, overlay_port=OVERLAY_PORT, no_vcam=True, data=Path(cls.tmp.name))
        cls.engine.start()
        cls.lan = f"https://{cls.engine.ip}:{PORT}"
        cls.local = f"http://127.0.0.1:{OVERLAY_PORT}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.engine.stop()
        cls.tmp.cleanup()

    async def asyncSetUp(self) -> None:
        # Trust only the CA that BBS-Cam offers to the phone: proves the chain is valid.
        ctx = ssl.create_default_context(cafile=str(self.engine.ca_path))
        self.http = aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=ctx), trust_env=False)
        self.addAsyncCleanup(self.http.close)

    def auth(self, token: str | None = None) -> dict:
        return {"X-BBS-Token": token or self.engine.pairing.token}

    # ------------------------------------------------------------ phone side

    async def test_page_is_public_and_carries_security_headers(self) -> None:
        async with self.http.get(self.lan + "/") as res:
            self.assertEqual(res.status, 200)
            self.assertIn("default-src 'none'", res.headers["Content-Security-Policy"])
            self.assertEqual(res.headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(res.headers["X-Frame-Options"], "DENY")
            self.assertNotIn(self.engine.pairing.token, await res.text())

    async def test_everything_else_needs_the_token(self) -> None:
        for method, path in (("GET", "/status"), ("POST", "/offer"), ("POST", "/settings"),
                             ("POST", "/react"), ("POST", "/hangup")):
            for headers in ({}, self.auth("x" * 32), self.auth(self.engine.pairing.token[:-1])):
                async with self.http.request(method, self.lan + path, json={}, headers=headers) as res:
                    self.assertEqual(res.status, 401, f"{method} {path} {headers}")
        async with self.http.get(self.lan + "/status", headers=self.auth()) as res:
            self.assertEqual(res.status, 200)

    async def test_bad_offers_are_rejected_and_server_survives(self) -> None:
        bad = [{"sdp": "not sdp", "type": "offer"}, {"sdp": 5, "type": "offer"}, {"type": "answer", "sdp": "v=0"},
               {"sdp": "v=0 m=video nonsense", "type": "offer"}]
        for body in bad:
            async with self.http.post(self.lan + "/offer", json=body, headers=self.auth()) as res:
                self.assertEqual(res.status, 400, body)
        async with self.http.post(self.lan + "/offer", data="a=b", headers=self.auth()) as res:
            self.assertEqual(res.status, 415)
        async with self.http.post(self.lan + "/offer", data=b"x" * 400_000,
                                  headers={**self.auth(), "Content-Type": "application/json"}) as res:
            self.assertEqual(res.status, 413)
        async with self.http.get(self.lan + "/status", headers=self.auth()) as res:
            self.assertEqual((await res.json())["connection"], "none")

    async def test_stream_reaches_the_frame_bus(self) -> None:
        before = self.engine.bus.frames_in
        state = await stream(self.engine.url, 3)
        self.assertEqual(state, "connected")
        self.assertGreater(self.engine.bus.frames_in, before + 10)
        frame, _ = self.engine.bus.get()
        self.assertEqual(frame.shape, (720, 1280, 3))

    async def test_new_pairing_code_locks_out_the_old_one(self) -> None:
        old = self.engine.pairing.token
        self.engine.new_pairing_code()
        try:
            self.assertNotEqual(old, self.engine.pairing.token)
            async with self.http.get(self.lan + "/status", headers=self.auth(old)) as res:
                self.assertEqual(res.status, 401)
            async with self.http.get(self.lan + "/status", headers=self.auth()) as res:
                self.assertEqual(res.status, 200)
            # ...and it survives a restart.
            self.assertEqual((Path(self.tmp.name) / "token").read_text(), self.engine.pairing.token)
        finally:
            await asyncio.sleep(0)

    # ---------------------------------------------------------- this-PC side

    async def test_localhost_port_refuses_other_host_names(self) -> None:
        async with self.http.get(self.local + "/status") as res:
            self.assertEqual(res.status, 200)
        for host in ("evil.example:%d" % OVERLAY_PORT, "evil.example", f"{self.engine.ip}:{OVERLAY_PORT}"):
            async with self.http.get(self.local + "/status", headers={"Host": host}) as res:
                self.assertEqual(res.status, 403, host)

    async def test_overlay_socket_refuses_web_pages(self) -> None:
        with self.assertRaises(aiohttp.WSServerHandshakeError) as caught:
            await self.http.ws_connect(self.local + "/ws", headers={"Origin": "https://evil.example"})
        self.assertEqual(caught.exception.status, 403)
        ws = await self.http.ws_connect(self.local + "/ws", headers={"Origin": self.local})
        try:
            self.engine.react("confetti")
            msg = await ws.receive_json(timeout=3)
            self.assertEqual((msg["type"], msg["name"]), ("reaction", "confetti"))
        finally:
            await ws.close()

    async def test_app_mode_has_no_localhost_reaction_endpoint(self) -> None:
        async with self.http.post(self.local + "/react", json={"name": "confetti"}) as res:
            self.assertIn(res.status, (404, 405))

    async def test_listeners_are_not_reachable_on_the_wrong_interface(self) -> None:
        if self.engine.ip == "127.0.0.1":
            self.skipTest("no LAN address on this machine")
        plain = aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=3))
        self.addAsyncCleanup(plain.close)
        with self.assertRaises(aiohttp.ClientConnectionError):   # overlay port is loopback only
            await plain.get(f"http://{self.engine.ip}:{OVERLAY_PORT}/status")

    # ------------------------------------------------------------ on disk

    def test_certificate_cannot_sign_and_no_ca_key_is_kept(self) -> None:
        folder = Path(self.tmp.name)
        leaf, ca = x509.load_pem_x509_certificates((folder / "bbs-cam.crt").read_bytes())
        self.assertFalse(leaf.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
        self.assertFalse(leaf.extensions.get_extension_for_class(x509.KeyUsage).value.key_cert_sign)
        self.assertTrue(ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca)
        self.assertEqual([p.name for p in folder.glob("*.key")], ["bbs-cam.key"])
        self.assertNotIn(b"PRIVATE", (folder / "bbs-cam-ca.crt").read_bytes())

    def test_second_engine_on_same_ports_fails_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(EngineError):
                Engine(port=PORT, overlay_port=OVERLAY_PORT, no_vcam=True, data=Path(tmp)).start()


class UpdateCase(unittest.TestCase):
    def test_version_comparison(self) -> None:
        self.assertEqual(updates.newer_version("v1.2.0", "1.1.9"), "1.2.0")
        self.assertEqual(updates.newer_version("1.10.0", "1.9.0"), "1.10.0")
        self.assertIsNone(updates.newer_version("v1.0.0", "1.0.0"))
        self.assertIsNone(updates.newer_version("v0.9.0", "1.0.0"))

    def test_odd_tags_are_ignored(self) -> None:
        for tag in ("", "latest", "v2", "1.2.3-beta", "1.2.3; rm -rf", "https://evil.example", None, 7):
            self.assertIsNone(updates.newer_version(tag, "1.0.0"), tag)


class SettingsCase(unittest.TestCase):
    def test_round_trip_and_bad_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            Settings(quality="1080p", mirror=True, check_updates=False).save(folder)
            self.assertEqual(Settings.load(folder), Settings("1080p", True, False))
            (folder / "settings.json").write_text('{"quality": "8k", "mirror": "yes"}')
            self.assertEqual(Settings.load(folder), Settings())
            (folder / "settings.json").write_text("not json")
            self.assertEqual(Settings.load(folder), Settings())


if __name__ == "__main__":
    unittest.main()
