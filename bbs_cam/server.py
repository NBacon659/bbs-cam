"""BBS-Cam: use an iPhone as a Windows webcam.

iPhone (browser) --WebRTC over LAN--> this server --pyvirtualcam--> virtual camera
                                            +-> reaction buttons --websocket--> OBS overlay

Two listeners share one state:
  * HTTPS on the LAN for the phone. Every control endpoint needs the pairing
    token that is embedded in the QR code / URL.
  * Plain HTTP on 127.0.0.1 for the OBS browser source (overlay + websocket)
    and the desktop remote window (bbs_cam.remote), which can fire reactions
    and nothing else.

This module is also the command-line entry point (python -m bbs_cam.server).
The desktop app (bbs_cam.app) runs the same listeners through bbs_cam.engine.
"""
from __future__ import annotations

import argparse
import asyncio
import hmac
import logging
import secrets
import socket
import ssl
import subprocess
import sys
import time
import warnings
import weakref
from pathlib import Path

from aiohttp import WSMsgType, web
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError

from .certs import ensure_cert
from .output import FrameBus, OutputThread, open_camera
from .paths import PACKAGE as ROOT, STATIC, data_dir
from .video import fit_frame

log = logging.getLogger("bbs-cam")

# Plain string keys on the aiohttp apps are fine for a program this size.
warnings.filterwarnings("ignore", category=web.NotAppKeyWarning)

REACTIONS = ("thumbs_up", "thumbs_down", "balloons", "confetti", "fireworks", "hearts", "rain", "lasers")

TOKEN_HEADER = "X-BBS-Token"
# Reachable without the token: the page itself (it holds no secrets) and the
# public CA certificate (needed before the phone can trust anything).
PUBLIC_PATHS = frozenset({"/", "/cert"})


def load_token(data_dir: Path, rotate: bool = False) -> str:
    """Pairing token shared with the phone through the QR code.

    Kept on disk so a Home Screen bookmark keeps working between runs;
    --new-token replaces it and locks out anything paired before.
    """
    path = data_dir / "token"
    if not rotate and path.exists():
        token = path.read_text().strip()
        if len(token) >= 20:
            return token
    data_dir.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(24)
    path.write_text(token)
    return token


class Pairing:
    """The current pairing token. Replaceable while the server runs."""

    def __init__(self, data_dir: Path, rotate: bool = False) -> None:
        self._dir = data_dir
        self.token = load_token(data_dir, rotate)

    def rotate(self) -> str:
        self.token = load_token(self._dir, rotate=True)
        return self.token


@web.middleware
async def require_token(request: web.Request, handler):
    """LAN listener only: no token, no control over the camera."""
    if request.path not in PUBLIC_PATHS:
        supplied = request.headers.get(TOKEN_HEADER, "")
        expected = request.config_dict["pairing"].token
        if not hmac.compare_digest(supplied.encode(), expected.encode()):
            raise web.HTTPUnauthorized(text="Missing or wrong pairing token. Rescan the QR code.")
    return await handler(request)


@web.middleware
async def require_local_host(request: web.Request, handler):
    """Localhost listener only: the request must be addressed to this PC by name.

    A web page can point its own domain at 127.0.0.1 (DNS rebinding) to reach
    this port as if it were same-origin. Such requests carry the page's domain
    in the Host header, so anything but 127.0.0.1/localhost is turned away.
    """
    if request.headers.get("Host", "") not in request.app["hosts"]:
        raise web.HTTPForbidden(text="This port only answers to 127.0.0.1")
    return await handler(request)


# Both pages are single files with inline script/style and load nothing else.
_CSP_COMMON = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
               "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


async def security_headers(request: web.Request, response: web.StreamResponse) -> None:
    h = response.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "no-referrer")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Cache-Control", "no-store")
    h.setdefault("Content-Security-Policy", request.app["csp"])


async def read_json(request: web.Request) -> dict:
    """Body must be declared JSON and be an object.

    Insisting on the JSON content type also blocks "simple" cross-site form
    posts that browsers would send without a preflight.
    """
    if request.content_type != "application/json":
        raise web.HTTPUnsupportedMediaType(text="Content-Type must be application/json")
    try:
        data = await request.json()
    except ValueError:
        raise web.HTTPBadRequest(text="Body is not valid JSON")
    if not isinstance(data, dict):
        raise web.HTTPBadRequest(text="Body must be a JSON object")
    return data


def lan_ip() -> str:
    """Best guess at the LAN address the phone should connect to (no packets are sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class ReactionHub:
    """Fan-out of reaction events to every connected overlay (OBS browser sources)."""

    def __init__(self) -> None:
        self.sockets: weakref.WeakSet[web.WebSocketResponse] = weakref.WeakSet()
        self.sent = 0

    async def broadcast(self, event: dict) -> None:
        msg = {"type": "reaction", **event}
        self.sent += 1
        for ws in list(self.sockets):
            try:
                await ws.send_json(msg)
            except (ConnectionError, RuntimeError):
                self.sockets.discard(ws)


class CamState:
    def __init__(self, args: argparse.Namespace, bus: FrameBus) -> None:
        self.args = args
        self.bus = bus
        self.pc: RTCPeerConnection | None = None
        self.mirror = args.mirror
        self.source = "-"
        self.peer = ""
        self.connected_at = 0.0


async def consume_video(state: CamState, track) -> None:
    w, h = state.args.width, state.args.height
    first = True
    while True:
        try:
            frame = await track.recv()
        except MediaStreamError:
            log.info("Video track ended")
            return
        if first:
            log.info("First frame: %dx%d", frame.width, frame.height)
            first = False
        state.source = f"{frame.width}x{frame.height}"
        # Scaling/colour conversion is CPU work; keep it off the event loop.
        img = await asyncio.to_thread(fit_frame, frame, w, h, state.mirror)
        state.bus.put(img)


async def drain(track) -> None:
    """Throw away a track we don't use so its frames can't pile up in memory."""
    try:
        while True:
            await track.recv()
    except MediaStreamError:
        pass


async def close_pc(state: CamState) -> None:
    if state.pc is not None:
        pc, state.pc = state.pc, None
        state.source, state.peer = "-", ""
        await pc.close()


# ---------------------------------------------------------------- routes

async def index(request: web.Request) -> web.Response:
    return web.FileResponse(STATIC / "index.html")


async def overlay(request: web.Request) -> web.Response:
    return web.FileResponse(STATIC / "overlay.html")


async def offer(request: web.Request) -> web.Response:
    state: CamState = request.app["state"]
    params = await read_json(request)
    sdp, kind = params.get("sdp"), params.get("type")
    if not isinstance(sdp, str) or kind != "offer" or "m=video" not in sdp:
        raise web.HTTPBadRequest(text="Expected a WebRTC offer with video")
    desc = RTCSessionDescription(sdp=sdp, type=kind)
    if "mirror" in params:
        state.mirror = bool(params["mirror"])

    # One phone at a time: a new connection replaces the old one.
    await close_pc(state)

    # LAN only -> no STUN/TURN; host candidates are all we need.
    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    state.pc = pc
    state.connected_at = time.monotonic()
    peer = state.peer = request.remote or ""

    @pc.on("connectionstatechange")
    async def on_state() -> None:
        log.info("Peer %s connection: %s", peer, pc.connectionState)
        if pc.connectionState in ("failed", "closed"):
            if state.pc is pc:
                await close_pc(state)

    @pc.on("track")
    def on_track(track) -> None:
        if track.kind == "video":
            log.info("Receiving video from %s", peer)
            asyncio.ensure_future(consume_video(state, track))
        else:
            asyncio.ensure_future(drain(track))

    try:
        await pc.setRemoteDescription(desc)
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)  # aiortc gathers all candidates here (non-trickle)
    except Exception as e:  # malformed or unsupported offer: drop it, keep serving
        log.warning("Rejected WebRTC offer from %s (%s)", peer, type(e).__name__)
        if state.pc is pc:
            await close_pc(state)
        else:
            await pc.close()
        raise web.HTTPBadRequest(text="Could not use that WebRTC offer")
    return web.json_response({"sdp": pc.localDescription.sdp, "type": pc.localDescription.type})


async def settings(request: web.Request) -> web.Response:
    state: CamState = request.app["state"]
    params = await read_json(request)
    if "mirror" in params:
        state.mirror = bool(params["mirror"])
    return web.json_response({"mirror": state.mirror})


async def fire_reaction(request: web.Request, source: str) -> web.Response:
    params = await read_json(request)
    name = params.get("name")
    if name not in REACTIONS:
        raise web.HTTPBadRequest(text=f"unknown reaction {name!r}")
    event = {"name": name, "x": 0.5, "y": 0.6, "source": source}
    await request.app["hub"].broadcast(event)
    log.info("%s -> %s", source.capitalize(), name)
    return web.json_response({"ok": True, "overlays": len(request.app["hub"].sockets)})


async def react(request: web.Request) -> web.Response:
    """Phone buttons (LAN listener, pairing token already checked)."""
    return await fire_reaction(request, "button")


async def remote_react(request: web.Request) -> web.Response:
    """Desktop remote window (localhost listener, no token).

    Only native programs on this PC may use it. Browsers attach an Origin
    header to every cross-site POST, so any request carrying one is a web page
    trying its luck and is turned away.
    """
    if "Origin" in request.headers:
        raise web.HTTPForbidden(text="Reactions on this port are not available to web pages")
    return await fire_reaction(request, "remote")


async def ws_handler(request: web.Request) -> web.WebSocketResponse:
    # Localhost listener only. Browsers always send Origin on websockets, so this
    # stops a web page open on this PC from attaching to the overlay feed.
    origin = request.headers.get("Origin")
    if origin is not None and origin not in request.app["overlay_origins"]:
        raise web.HTTPForbidden(text="Overlay websocket is only available to the local overlay page")
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    hub: ReactionHub = request.app["hub"]
    hub.sockets.add(ws)
    log.info("Overlay connected (%d total)", len(hub.sockets))
    try:
        async for msg in ws:
            if msg.type == WSMsgType.ERROR:
                break
    finally:
        hub.sockets.discard(ws)
        log.info("Overlay disconnected (%d left)", len(hub.sockets))
    return ws


async def hangup(request: web.Request) -> web.Response:
    await close_pc(request.app["state"])
    return web.json_response({"ok": True})


async def status(request: web.Request) -> web.Response:
    state: CamState = request.app["state"]
    out: OutputThread = request.app["output"]
    return web.json_response({
        "live": out.live,
        "connection": state.pc.connectionState if state.pc else "none",
        "source": state.source,
        "output": f"{state.args.width}x{state.args.height}@{state.args.fps}",
        "device": out.cam.device,
        "frames_in": state.bus.frames_in,
        "overlays": len(request.app["hub"].sockets),
        "reactions_sent": request.app["hub"].sent,
        "mirror": state.mirror,
    })


async def cert_download(request: web.Request) -> web.Response:
    # The CA certificate only (public, and its private key was never saved).
    # Served with the profile MIME type so iOS offers to install it.
    return web.Response(
        body=request.app["ca_path"].read_bytes(),
        content_type="application/x-x509-ca-cert",
        headers={"Content-Disposition": 'attachment; filename="bbs-cam-ca.crt"'},
    )


def build_apps(args: argparse.Namespace, cam, pairing: Pairing, ca_path: Path,
               allow_remote: bool = True) -> tuple[web.Application, web.Application]:
    """Return (LAN app for the phone, localhost app for the OBS overlay).

    allow_remote=False leaves out the localhost reaction endpoint; the desktop
    app fires reactions in-process and doesn't need it.
    """
    bus = FrameBus()
    shared = {
        "state": CamState(args, bus),
        "output": OutputThread(cam, bus),
        "hub": ReactionHub(),
    }

    lan = web.Application(middlewares=[require_token], client_max_size=256 * 1024)
    lan.update(shared)
    lan["pairing"] = pairing
    lan["ca_path"] = ca_path
    lan["csp"] = _CSP_COMMON + "; connect-src 'self'; media-src 'self' blob: mediastream:"
    lan.on_response_prepare.append(security_headers)
    lan.router.add_get("/", index)
    lan.router.add_get("/cert", cert_download)
    lan.router.add_post("/offer", offer)
    lan.router.add_post("/settings", settings)
    lan.router.add_post("/react", react)
    lan.router.add_post("/hangup", hangup)
    lan.router.add_get("/status", status)

    local = web.Application(middlewares=[require_local_host], client_max_size=16 * 1024)
    local.update(shared)
    local["hosts"] = frozenset(f"{host}:{args.overlay_port}" for host in ("127.0.0.1", "localhost"))
    local["overlay_origins"] = frozenset(f"http://{host}" for host in local["hosts"])
    # 'self' doesn't cover ws:// in older embedded browsers, so name it.
    local["csp"] = _CSP_COMMON + "; connect-src 'self' " + " ".join(f"ws://{host}" for host in sorted(local["hosts"]))
    local.on_response_prepare.append(security_headers)
    local.router.add_get("/overlay", overlay)
    if allow_remote:
        local.router.add_post("/react", remote_react)
    local.router.add_get("/ws", ws_handler)
    local.router.add_get("/status", status)
    return lan, local


def start_remote(args: argparse.Namespace) -> subprocess.Popen | None:
    """Open the desktop remote window as a separate process (its own UI loop)."""
    if args.no_remote:
        return None
    import importlib.util

    if importlib.util.find_spec("customtkinter") is None:
        log.warning("customtkinter not installed -> no desktop remote. pip install customtkinter")
        return None
    try:
        return subprocess.Popen([sys.executable, "-m", "bbs_cam.remote", "--port", str(args.overlay_port)],
                                cwd=ROOT.parent)
    except OSError as e:
        log.warning("Could not start the desktop remote (%s)", e)
        return None


def print_banner(url: str, overlay_url: str, device: str, args: argparse.Namespace) -> None:
    line = "=" * 64
    print(f"\n{line}\n  BBS-Cam running")
    print(f"  Virtual camera : {device}  ({args.width}x{args.height} @ {args.fps}fps)")
    if device == "Unity Video Capture":
        print("  In OBS         : Video Capture Device -> 'Unity Video Capture'")
    print(f"  OBS overlay    : Browser source -> {overlay_url}  ({args.width}x{args.height})")
    print("  Desktop remote : " + ("off (--no-remote)" if args.no_remote else "opens in its own window (keys 1-8)"))
    print(f"  Open on iPhone : {url}\n{line}")
    try:
        import qrcode

        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.print_ascii(invert=True)
    except Exception:  # QR is a convenience; never block startup on it
        pass
    print("Browser will warn the certificate isn't trusted: Show Details -> visit this website.")
    print("The link contains your pairing token. Treat it like a password; --new-token replaces it.")
    print("Press Ctrl+C to stop.\n")


def make_ssl_context(cert_path: Path, key_path: Path) -> ssl.SSLContext:
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert_path, key_path)
    return ctx


async def serve(lan: web.Application, local: web.Application, args: argparse.Namespace,
                ssl_ctx: ssl.SSLContext, host: str,
                stop: asyncio.Event | None = None, ready=None) -> None:
    """Run both listeners until `stop` is set (forever without one).

    `ready` is called once both ports are bound.
    """
    lan_runner = web.AppRunner(lan, access_log=None)
    local_runner = web.AppRunner(local, access_log=None)
    await lan_runner.setup()
    await local_runner.setup()
    try:
        # HTTPS on the LAN for the phone (camera needs a secure origin)...
        await web.TCPSite(lan_runner, host, args.port, ssl_context=ssl_ctx).start()
        # ...plain HTTP on localhost only for the OBS browser source (no cert hassle).
        await web.TCPSite(local_runner, "127.0.0.1", args.overlay_port).start()
        if ready is not None:
            ready()
        await (stop or asyncio.Event()).wait()
    finally:
        await close_pc(lan["state"])
        for ws in list(lan["hub"].sockets):
            await ws.close()
        await lan_runner.cleanup()
        await local_runner.cleanup()


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Use your iPhone as a Windows webcam.")
    p.add_argument("--width", type=int, default=1280)
    p.add_argument("--height", type=int, default=720)
    p.add_argument("--fps", type=int, default=30)
    p.add_argument("--port", type=int, default=8443)
    p.add_argument("--overlay-port", type=int, default=8444, help="Localhost HTTP port for the OBS overlay")
    p.add_argument("--host", help="Address to listen on (default: the LAN IP only; 0.0.0.0 = every adapter)")
    p.add_argument("--ip", help="LAN IP to put in the URL/cert (auto-detected if omitted)")
    p.add_argument("--backend", choices=["unitycapture", "obs"],
                   help="Virtual camera driver (default: unitycapture, then obs)")
    p.add_argument("--mirror", action="store_true", help="Mirror the output horizontally")
    p.add_argument("--no-remote", action="store_true", help="Don't open the desktop remote window")
    p.add_argument("--new-token", action="store_true",
                   help="Generate a new pairing token (old QR codes/bookmarks stop working)")
    p.add_argument("--no-vcam", action="store_true", help="Don't open a virtual camera (testing)")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv=None) -> None:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-5s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    for noisy in ("aioice", "aiortc", "aiohttp.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    ip = args.ip or lan_ip()
    data = data_dir()
    cert_path, key_path, ca_path = ensure_cert(data, ip)
    ssl_ctx = make_ssl_context(cert_path, key_path)
    pairing = Pairing(data, rotate=args.new_token)

    try:
        cam = open_camera(args.width, args.height, args.fps, args.backend, args.no_vcam)
    except RuntimeError as e:
        raise SystemExit(
            f"\nCould not open a virtual camera:\n{e}\n\n"
            "Recommended: install Unity Capture (github.com/schellingb/UnityCapture, run\n"
            "Install\\Install.bat as administrator). BBS-Cam then outputs to 'Unity Video Capture'\n"
            "and OBS keeps its own virtual camera for your overlays.\n"
            "Or use --backend obs with OBS closed (no overlays)."
        )

    lan, local = build_apps(args, cam, pairing, ca_path)
    lan["output"].start()

    # The token rides in the URL fragment: browsers never send that part to a
    # server, so it stays out of request lines and logs.
    print_banner(f"https://{ip}:{args.port}/#t={pairing.token}", f"http://127.0.0.1:{args.overlay_port}/overlay",
                 cam.device, args)
    remote = start_remote(args)
    try:
        asyncio.run(serve(lan, local, args, ssl_ctx, args.host or ip))
    except KeyboardInterrupt:
        print("\nStopping...")
    finally:
        if remote is not None and remote.poll() is None:
            remote.terminate()
        lan["output"].stop()
        cam.close()


if __name__ == "__main__":
    main()
