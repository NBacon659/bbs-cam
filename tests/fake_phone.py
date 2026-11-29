"""Stands in for the iPhone: streams a moving test pattern to a running BBS-Cam.

    python tests/fake_phone.py "https://<pc-ip>:8443/#t=<token>" [seconds]

Handy for checking the preview and virtual camera without picking up a phone.
The certificate is not verified (the link's address is this PC).
"""
from __future__ import annotations

import asyncio
import fractions
import ssl
import sys
import time
from urllib.parse import urlsplit

import aiohttp
import numpy as np
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription, VideoStreamTrack
from av import VideoFrame


class PatternTrack(VideoStreamTrack):
    """Colour bars with a block sweeping across, so motion and mirroring are obvious."""

    def __init__(self, width: int = 1280, height: int = 720) -> None:
        super().__init__()
        self.w, self.h, self.n = width, height, 0
        colours = [(232, 235, 242), (255, 140, 26), (61, 139, 255), (129, 189, 199), (244, 171, 171), (23, 26, 34)]
        self.base = np.zeros((height, width, 3), np.uint8)
        for i, c in enumerate(colours):
            self.base[:, i * width // len(colours):(i + 1) * width // len(colours)] = c

    async def recv(self) -> VideoFrame:
        pts, time_base = await self.next_timestamp()
        img = self.base.copy()
        x = (self.n * 12) % (self.w - 160)
        img[self.h // 2 - 80:self.h // 2 + 80, x:x + 160] = (13, 15, 20)
        self.n += 1
        frame = VideoFrame.from_ndarray(img, format="rgb24")
        frame.pts, frame.time_base = pts, time_base
        return frame


async def stream(link: str, seconds: float, track=None) -> str:
    """Connect like the phone page does. Returns the final connection state."""
    parts = urlsplit(link)
    token = dict(p.split("=", 1) for p in parts.fragment.split("&") if "=" in p).get("t", "")
    base = f"https://{parts.netloc}"
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE

    pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
    pc.addTrack(track or PatternTrack())
    await pc.setLocalDescription(await pc.createOffer())
    headers = {"X-BBS-Token": token}
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=ctx), trust_env=False) as http:
        body = {"sdp": pc.localDescription.sdp, "type": pc.localDescription.type, "mirror": False}
        async with http.post(base + "/offer", json=body, headers=headers) as res:
            res.raise_for_status()
            answer = await res.json()
        await pc.setRemoteDescription(RTCSessionDescription(**answer))
        end = time.monotonic() + seconds
        while time.monotonic() < end and pc.connectionState not in ("failed", "closed"):
            await asyncio.sleep(0.2)
        state = pc.connectionState
        async with http.post(base + "/hangup", headers=headers):
            pass
    await pc.close()
    return state


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    print(asyncio.run(stream(sys.argv[1], float(sys.argv[2]) if len(sys.argv) > 2 else 30)))
