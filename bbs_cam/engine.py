"""Runs the BBS-Cam listeners on a background thread for the desktop app.

The app owns one Engine at a time: start() brings up the virtual camera and
both listeners, stop() tears them down. Everything else here is a small,
thread-safe handle on the running server (fire a reaction, flip mirror,
replace the pairing code).
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import threading
import time
from pathlib import Path

from .certs import ensure_cert
from .output import NullCamera, open_camera
from .paths import data_dir
from .server import REACTIONS, Pairing, build_apps, close_pc, lan_ip, make_ssl_context, parse_args, serve

log = logging.getLogger("bbs-cam.engine")


class EngineError(Exception):
    """Startup failed in a way the user can act on."""


class Engine:
    def __init__(self, *, width: int = 1280, height: int = 720, fps: int = 30, mirror: bool = False,
                 port: int = 8443, overlay_port: int = 8444, no_vcam: bool = False,
                 data: Path | None = None) -> None:
        self.args = parse_args([])
        self.args.width, self.args.height, self.args.fps = width, height, fps
        self.args.mirror, self.args.port, self.args.overlay_port = mirror, port, overlay_port
        self.args.no_vcam = no_vcam
        self.data = data or data_dir()
        self.ip = ""
        self.vcam_error = ""          # why no virtual camera could be opened, if so
        self.pairing: Pairing | None = None
        self.ca_path: Path | None = None
        self._cam = None
        self._lan = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        """Blocks until both listeners are up. Raises EngineError otherwise."""
        self.ip = lan_ip()
        cert_path, key_path, self.ca_path = ensure_cert(self.data, self.ip)
        ssl_ctx = make_ssl_context(cert_path, key_path)
        self.pairing = Pairing(self.data)

        a = self.args
        try:
            self._cam = open_camera(a.width, a.height, a.fps, None, a.no_vcam)
        except RuntimeError as e:
            # Keep going without one: pairing and the preview still work, and
            # the app explains what to install.
            log.warning("No virtual camera: %s", e)
            self.vcam_error = str(e)
            self._cam = NullCamera(a.width, a.height, a.fps)

        self._lan, local = build_apps(a, self._cam, self.pairing, self.ca_path, allow_remote=False)
        self._lan["output"].start()

        ready = threading.Event()
        failure: list[BaseException] = []

        def run() -> None:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            self._loop, self._stop = loop, asyncio.Event()
            try:
                loop.run_until_complete(serve(self._lan, local, a, ssl_ctx, self.ip, self._stop, ready.set))
            except BaseException as e:  # reported to start() below
                if not ready.is_set():
                    failure.append(e)
                else:
                    log.exception("Server stopped unexpectedly")
            finally:
                ready.set()
                loop.close()

        self._thread = threading.Thread(target=run, name="bbs-cam-server", daemon=True)
        self._thread.start()
        ready.wait(15)
        if failure or not self._thread.is_alive():
            self._close_camera()
            err = failure[0] if failure else None
            if isinstance(err, OSError):
                raise EngineError(
                    f"Ports {a.port}/{a.overlay_port} are not available on this PC.\n"
                    "Another copy of BBS-Cam, or another program, is probably using them."
                ) from err
            raise EngineError(f"BBS-Cam could not start ({err!r}).") from err
        log.info("Listening on https://%s:%d (overlay on 127.0.0.1:%d), camera: %s",
                 self.ip, a.port, a.overlay_port, self._cam.device)

    def stop(self) -> None:
        if self._loop is not None and self._stop is not None and self._thread and self._thread.is_alive():
            self._loop.call_soon_threadsafe(self._stop.set)
            self._thread.join(8)
        self._close_camera()

    def _close_camera(self) -> None:
        if self._lan is not None:
            out = self._lan["output"]
            out.stop()
            if out.is_alive():
                out.join(2)
        if self._cam is not None:
            try:
                self._cam.close()
            except Exception:
                log.exception("Closing the virtual camera failed")
            self._cam = None

    # ------------------------------------------------------------ read side

    @property
    def url(self) -> str:
        """Link for the phone. Contains the pairing token: treat as a secret."""
        return f"https://{self.ip}:{self.args.port}/#t={self.pairing.token}"

    @property
    def overlay_url(self) -> str:
        return f"http://127.0.0.1:{self.args.overlay_port}/overlay"

    @property
    def device(self) -> str:
        return "" if self.vcam_error or self.args.no_vcam else self._lan["output"].cam.device

    @property
    def has_network(self) -> bool:
        return not ipaddress.ip_address(self.ip).is_loopback

    @property
    def on_private_network(self) -> bool:
        """False when the PC's address is public, i.e. reachable from the internet."""
        return ipaddress.ip_address(self.ip).is_private

    @property
    def bus(self):
        return self._lan["state"].bus

    def snapshot(self) -> dict:
        state, hub = self._lan["state"], self._lan["hub"]
        pc = state.pc
        frame, stamp = state.bus.get()
        return {
            "live": frame is not None and time.monotonic() - stamp < 1.5,
            "connection": pc.connectionState if pc else "none",
            "source": state.source,
            "peer": state.peer,
            "overlays": len(hub.sockets),
            "mirror": state.mirror,
        }

    # ------------------------------------------------------------ controls

    def _submit(self, coro) -> None:
        if self._loop is not None and self._thread and self._thread.is_alive():
            asyncio.run_coroutine_threadsafe(coro, self._loop)
        else:
            coro.close()

    def react(self, name: str) -> None:
        if name in REACTIONS:
            self._submit(self._lan["hub"].broadcast({"name": name, "x": 0.5, "y": 0.6, "source": "app"}))

    def set_mirror(self, on: bool) -> None:
        self._lan["state"].mirror = bool(on)

    def disconnect_phone(self) -> None:
        self._submit(close_pc(self._lan["state"]))

    def new_pairing_code(self) -> None:
        """Replace the token and drop the phone: everything paired before is locked out."""
        self.pairing.rotate()
        self.disconnect_phone()
        log.info("Pairing code replaced")
