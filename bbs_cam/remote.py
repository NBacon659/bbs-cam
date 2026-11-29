"""BBS-Cam desktop remote: a small native window that fires overlay reactions.

Started automatically by the server (disable with --no-remote), or on its own:

    python -m bbs_cam.remote

It talks to the localhost listener only, so it works whether or not a phone is
connected. Keys 1-8 fire the reactions while the window has focus.
"""
from __future__ import annotations

import argparse
import json
import queue
import threading
import urllib.error
import urllib.request

# (reaction name, emoji, short label) in key order 1-8. Matches the phone page.
REACTIONS = (
    ("thumbs_up", "👍", "Up"),
    ("thumbs_down", "👎", "Down"),
    ("hearts", "❤️", "Hearts"),
    ("balloons", "🎈", "Balloons"),
    ("confetti", "🎉", "Confetti"),
    ("fireworks", "🎆", "Fireworks"),
    ("rain", "🌧️", "Rain"),
    ("lasers", "🔦", "Lasers"),
)

COOLDOWN_MS = 800      # same anti-double-tap gap as the phone page
POLL_MS = 3000         # how often the status line refreshes

BG, PANEL, LINE, TEXT, DIM = "#0d0f14", "#171a22", "#262b36", "#e8ebf2", "#8a93a6"
BLUE, ORANGE = "#3d8bff", "#ff8c1a"


class RemoteClient:
    """Tiny HTTP client for the localhost listener. No GUI code, so it is testable."""

    def __init__(self, port: int = 8444, timeout: float = 2.0) -> None:
        self.base = f"http://127.0.0.1:{port}"
        self.timeout = timeout
        # Never route loopback traffic through a system proxy.
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _call(self, path: str, body: dict | None = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method="GET" if data is None else "POST")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        with self._opener.open(req, timeout=self.timeout) as res:
            return json.loads(res.read().decode())

    def react(self, name: str) -> int:
        """Fire a reaction. Returns how many overlays received it."""
        return int(self._call("/react", {"name": name}).get("overlays", 0))

    def overlays(self) -> int:
        """How many overlays (OBS browser sources) are connected right now."""
        return int(self._call("/status").get("overlays", 0))


def status_for(overlays: int) -> tuple[str, bool]:
    """Status text plus whether things are OK. Text always carries the meaning, not colour."""
    if overlays > 0:
        return ("Overlay connected" + (f" ({overlays})" if overlays > 1 else ""), True)
    return ("No overlay: add the Browser source in OBS", False)


def run(port: int, on_top: bool) -> None:
    import customtkinter as ctk  # imported here so the client above works without a display

    client = RemoteClient(port)
    results: queue.Queue[tuple[str, bool]] = queue.Queue()

    ctk.set_appearance_mode("dark")
    root = ctk.CTk(fg_color=BG)
    root.title("BBS-Cam Remote")
    root.resizable(False, False)
    root.attributes("-topmost", on_top)

    def background(job) -> None:
        """Run a network call off the UI thread; the result comes back through the queue."""
        def work() -> None:
            try:
                results.put(status_for(job()))
            except urllib.error.HTTPError as e:
                results.put((f"BBS-Cam refused the request ({e.code})", False))
            except (OSError, ValueError):
                results.put(("BBS-Cam is not running", False))
        threading.Thread(target=work, daemon=True).start()

    grid = ctk.CTkFrame(root, fg_color="transparent")
    grid.pack(padx=10, pady=(10, 6))
    buttons: list = []
    ready = {"at": 0.0}

    def fire(index: int) -> None:
        now = root.tk.call("clock", "milliseconds")
        if now < ready["at"]:
            return
        ready["at"] = now + COOLDOWN_MS
        name = REACTIONS[index][0]
        button = buttons[index]
        button.configure(border_color=ORANGE)
        root.after(300, lambda: button.configure(border_color=LINE))
        background(lambda: client.react(name))

    for i, (_name, emoji, label) in enumerate(REACTIONS):
        b = ctk.CTkButton(
            grid, text=f"{emoji}\n{i + 1}  {label}", width=92, height=64, corner_radius=10,
            fg_color=PANEL, hover_color=LINE, border_width=1, border_color=LINE, text_color=TEXT,
            font=ctk.CTkFont(size=14), command=lambda i=i: fire(i),
        )
        b.grid(row=i // 4, column=i % 4, padx=3, pady=3)
        buttons.append(b)

    bar = ctk.CTkFrame(root, fg_color="transparent")
    bar.pack(fill="x", padx=12, pady=(0, 10))
    status = ctk.CTkLabel(bar, text="●  Connecting…", text_color=DIM, font=ctk.CTkFont(size=12), anchor="w")
    status.pack(side="left", fill="x", expand=True)
    pin = ctk.CTkSwitch(
        bar, text="On top", font=ctk.CTkFont(size=12), text_color=DIM, progress_color=BLUE,
        width=40, command=lambda: root.attributes("-topmost", bool(pin.get())),
    )
    pin.pack(side="right")
    if on_top:
        pin.select()

    def on_key(event) -> None:
        if event.char and event.char in "12345678":
            fire(int(event.char) - 1)

    root.bind("<Key>", on_key)

    def drain() -> None:
        try:
            while True:
                text, ok = results.get_nowait()
                status.configure(text=f"●  {text}", text_color=BLUE if ok else ORANGE)
        except queue.Empty:
            pass
        root.after(100, drain)

    def poll() -> None:
        background(client.overlays)
        root.after(POLL_MS, poll)

    drain()
    poll()
    root.mainloop()


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description="BBS-Cam desktop remote for overlay reactions.")
    p.add_argument("--port", type=int, default=8444, help="BBS-Cam overlay port on this PC")
    p.add_argument("--not-on-top", action="store_true", help="Don't keep the window above other apps")
    args = p.parse_args(argv)
    run(args.port, on_top=not args.not_on_top)


if __name__ == "__main__":
    main()
