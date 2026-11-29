"""BBS-Cam desktop app: one window that runs the camera and shows what it sends.

    python -m bbs_cam

The window owns an Engine (the phone/overlay listeners plus the virtual
camera) and shows a live preview, the pairing QR code, the reaction buttons
and the few settings there are. Slow work runs on worker threads and reports
back through a queue; only the Tk thread touches widgets.
"""
from __future__ import annotations

import argparse
import ctypes
import logging
import logging.handlers
import os
import queue
import sys
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import messagebox

from . import __version__, updates
from .paths import ASSETS, data_dir
from .settings import QUALITIES, Settings

log = logging.getLogger("bbs-cam.app")

APP_NAME = "BBS-Cam"
OBS_URL = "https://obsproject.com/download"

# Same palette as the phone page.
BG, PANEL, RAISED, LINE = "#0d0f14", "#171a22", "#1f2430", "#262b36"
TEXT, DIM = "#e8ebf2", "#8a93a6"
BLUE, BLUE_HOVER, ORANGE = "#3d8bff", "#2f6fd1", "#ff8c1a"

# (reaction name, emoji, label) in key order 1-8. Matches the phone page.
REACTIONS = (
    ("thumbs_up", "👍", "Up"), ("thumbs_down", "👎", "Down"), ("hearts", "❤️", "Hearts"),
    ("balloons", "🎈", "Balloons"), ("confetti", "🎉", "Confetti"), ("fireworks", "🎆", "Fireworks"),
    ("rain", "🌧️", "Rain"), ("lasers", "🔦", "Lasers"),
)
REACTION_COOLDOWN_S = 0.8
PREVIEW_MS = 40           # ~25 fps is plenty for a monitor view
POLL_MS = 500


class App:
    def __init__(self, opts: argparse.Namespace) -> None:
        import customtkinter as ctk

        self.ctk = ctk
        self.opts = opts
        self.data = data_dir()
        self.settings = Settings.load(self.data)
        self.engine = None
        self.busy = False
        self.closing = False
        self.jobs: queue.Queue = queue.Queue()
        self.banners: dict[str, object] = {}
        self.qr_shown = False
        self.was_connected = False
        self.last_stamp = 0.0
        self.showing_video = False
        self.photo = None
        self.flash_until = 0.0
        self.react_ready = 0.0
        self.polls = 0
        self.updating = False

        ctk.set_appearance_mode("dark")
        self.root = root = ctk.CTk(fg_color=BG)
        root.title(APP_NAME)
        root.geometry("1080x720")
        root.minsize(940, 700)
        icon = str(ASSETS / "logo.ico")
        root.iconbitmap(icon)
        root.iconbitmap(default=icon)   # dialogs too
        root.protocol("WM_DELETE_WINDOW", self.quit)
        root.report_callback_exception = lambda *exc: log.error("UI error", exc_info=exc)

        root.grid_columnconfigure(0, weight=1)
        root.grid_rowconfigure(2, weight=1)
        self._build_header()
        self.banner_box = ctk.CTkFrame(root, fg_color="transparent")
        self.banner_box.grid_columnconfigure(0, weight=1)
        self._build_body()
        self._build_footer()

        root.bind("<Key>", self._on_key)
        root.after(60, self._drain)
        root.after(PREVIEW_MS, self._tick_preview)
        root.after(POLL_MS, self._poll)
        root.after(80, self.start_engine)
        if self.settings.check_updates:
            root.after(1500, self.check_updates)

    # ---------------------------------------------------------------- layout

    def font(self, size: int, bold: bool = False):
        return self.ctk.CTkFont(size=size, weight="bold" if bold else "normal")

    def button(self, parent, text: str, command, primary: bool = False, **kw):
        style = dict(fg_color=BLUE, hover_color=BLUE_HOVER, text_color="#ffffff", border_width=0) if primary else \
            dict(fg_color=RAISED, hover_color=LINE, text_color=TEXT, border_width=1, border_color=LINE)
        style.update(height=32, corner_radius=8, font=self.font(13, bold=primary))
        style.update(kw)
        return self.ctk.CTkButton(parent, text=text, command=command, **style)

    def emoji_image(self, emoji: str):
        """Colour emoji as a picture (Tk itself only draws them small and grey)."""
        from PIL import Image, ImageDraw, ImageFont

        try:
            face = ImageFont.truetype("seguiemj.ttf", 56)
        except OSError:
            return None
        img = Image.new("RGBA", (72, 72), (0, 0, 0, 0))
        ImageDraw.Draw(img).text((36, 38), emoji.replace("️", ""), font=face, embedded_color=True, anchor="mm")
        return self.ctk.CTkImage(img, size=(26, 26))

    def card(self, parent, title: str):
        ctk = self.ctk
        frame = ctk.CTkFrame(parent, fg_color=PANEL, corner_radius=12, border_width=1, border_color=LINE)
        frame.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(frame, text=title, font=self.font(14, bold=True), text_color=TEXT, anchor="w") \
            .grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 6))
        return frame

    def _build_header(self) -> None:
        ctk = self.ctk
        from PIL import Image

        head = ctk.CTkFrame(self.root, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=18, pady=(14, 8))
        head.grid_columnconfigure(2, weight=1)
        logo = ctk.CTkImage(Image.open(ASSETS / "logo.png"), size=(44, 44))
        ctk.CTkLabel(head, image=logo, text="").grid(row=0, column=0, rowspan=2, padx=(0, 12))
        ctk.CTkLabel(head, text=APP_NAME, font=self.font(22, bold=True), text_color=TEXT, anchor="w") \
            .grid(row=0, column=1, sticky="sw")
        ctk.CTkLabel(head, text=f"Your phone, your webcam  ·  v{__version__}", font=self.font(12),
                     text_color=DIM, anchor="w", height=16).grid(row=1, column=1, sticky="nw")
        self.pill = ctk.CTkLabel(head, text="●  Starting…", font=self.font(13, bold=True), text_color=DIM,
                                 fg_color=PANEL, corner_radius=16, height=32, padx=14)
        self.pill.grid(row=0, column=3, rowspan=2, sticky="e")

    def _build_body(self) -> None:
        ctk = self.ctk
        body = ctk.CTkFrame(self.root, fg_color="transparent")
        body.grid(row=2, column=0, sticky="nsew", padx=18)
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(0, weight=1)

        # ---- left: preview + reactions
        left = ctk.CTkFrame(body, fg_color="transparent")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        left.grid_columnconfigure(0, weight=1)
        left.grid_rowconfigure(0, weight=1)

        shell = ctk.CTkFrame(left, fg_color="#000000", corner_radius=12, border_width=1, border_color=LINE)
        shell.grid(row=0, column=0, sticky="nsew")
        self.stage = tk.Frame(shell, bg="#000000", highlightthickness=0)
        self.stage.pack(fill="both", expand=True, padx=8, pady=8)
        self.video = tk.Label(self.stage, bg="#000000", bd=0, highlightthickness=0)
        self.idle = ctk.CTkFrame(self.stage, fg_color="#000000")
        self.idle_title = ctk.CTkLabel(self.idle, text="Starting…", font=self.font(18, bold=True), text_color=TEXT)
        self.idle_title.pack()
        self.idle_text = ctk.CTkLabel(self.idle, text="", font=self.font(13), text_color=DIM, justify="center")
        self.idle_text.pack(pady=(4, 0))
        self.idle.place(relx=0.5, rely=0.5, anchor="center")
        # The pairing code is shown here, big enough to scan from across the desk.
        self.qr_panel = ctk.CTkFrame(self.stage, fg_color="#ffffff", corner_radius=14)
        self.qr_image = ctk.CTkLabel(self.qr_panel, text="")
        self.qr_image.pack(padx=10, pady=(10, 0))
        ctk.CTkLabel(self.qr_panel, text="Scan with the iPhone camera", font=self.font(13, bold=True),
                     text_color="#0d0f14").pack(pady=(2, 8))

        bar = ctk.CTkFrame(left, fg_color="transparent")
        bar.grid(row=1, column=0, sticky="ew", pady=(10, 0))
        self.react_buttons = []
        for i, (_name, emoji, label) in enumerate(REACTIONS):
            bar.grid_columnconfigure(i, weight=1, uniform="react")
            picture = self.emoji_image(emoji)
            b = ctk.CTkButton(bar, text=label if picture else f"{emoji}\n{i + 1}  {label}",
                              image=picture, compound="top", height=62, corner_radius=10, width=40,
                              fg_color=PANEL, hover_color=LINE, border_width=1, border_color=LINE,
                              text_color=DIM if picture else TEXT, font=self.font(12),
                              command=lambda i=i: self.fire(i))
            b.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 3, 0 if i == 7 else 3))
            self.react_buttons.append(b)

        # ---- right: pairing + camera
        right = ctk.CTkFrame(body, fg_color="transparent", width=292)
        right.grid(row=0, column=1, sticky="ns")
        right.grid_propagate(False)
        right.grid_columnconfigure(0, weight=1)
        right.grid_rowconfigure(1, weight=1)

        pair = self.card(right, "Connect your phone")
        pair.grid(row=0, column=0, sticky="ew")
        ctk.CTkLabel(pair, text="Show the pairing code, scan it with the\niPhone camera, then tap Start streaming.\n"
                                "The phone must be on the same Wi-Fi.",
                     font=self.font(12), text_color=DIM, justify="left", anchor="w") \
            .grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 10))
        self.qr_toggle = self.button(pair, "Show pairing code", self.toggle_qr, primary=True, height=36)
        self.qr_toggle.grid(row=2, column=0, sticky="ew", padx=14)
        ctk.CTkLabel(pair, text="It works like a password: keep it off stream.",
                     font=self.font(12), text_color=DIM, justify="left", anchor="w") \
            .grid(row=3, column=0, sticky="ew", padx=14, pady=(8, 8))
        row = ctk.CTkFrame(pair, fg_color="transparent")
        row.grid(row=4, column=0, sticky="ew", padx=14, pady=(0, 14))
        row.grid_columnconfigure((0, 1), weight=1, uniform="pair")
        self.button(row, "Copy link", self.copy_link).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.button(row, "New code", self.new_code).grid(row=0, column=1, sticky="ew", padx=(4, 0))

        cam = self.card(right, "Camera")
        cam.grid(row=1, column=0, sticky="new", pady=(12, 0))
        cam.grid_columnconfigure(1, weight=1)

        def line(r: int, label: str):
            ctk.CTkLabel(cam, text=label, font=self.font(12), text_color=DIM, anchor="w") \
                .grid(row=r, column=0, sticky="w", padx=(14, 8), pady=3)

        line(1, "Shows up as")
        self.device_label = ctk.CTkLabel(cam, text="…", font=self.font(12, bold=True), text_color=TEXT, anchor="e")
        self.device_label.grid(row=1, column=1, sticky="e", padx=(0, 14))
        line(2, "Phone")
        self.phone_label = ctk.CTkLabel(cam, text="Not connected", font=self.font(12, bold=True),
                                        text_color=TEXT, anchor="e")
        self.phone_label.grid(row=2, column=1, sticky="e", padx=(0, 14))
        line(3, "Quality")
        self.quality = ctk.CTkSegmentedButton(
            cam, values=list(QUALITIES), command=self.set_quality, font=self.font(12), height=28,
            fg_color=BG, selected_color=BLUE, selected_hover_color=BLUE_HOVER,
            unselected_color=BG, unselected_hover_color=LINE, text_color=TEXT)
        self.quality.set(self.settings.quality)
        self.quality.grid(row=3, column=1, sticky="e", padx=(0, 14), pady=3)
        line(4, "Mirror")
        self.mirror = ctk.CTkSwitch(cam, text="", width=40, progress_color=BLUE, command=self.set_mirror)
        if self.settings.mirror:
            self.mirror.select()
        self.mirror.grid(row=4, column=1, sticky="e", padx=(0, 8), pady=3)
        line(5, "Update alerts")
        self.updates_switch = ctk.CTkSwitch(cam, text="", width=40, progress_color=BLUE, command=self.set_updates)
        if self.settings.check_updates:
            self.updates_switch.select()
        self.updates_switch.grid(row=5, column=1, sticky="e", padx=(0, 8), pady=3)
        row = ctk.CTkFrame(cam, fg_color="transparent")
        row.grid(row=6, column=0, columnspan=2, sticky="ew", padx=14, pady=(8, 14))
        row.grid_columnconfigure((0, 1), weight=1, uniform="cam")
        self.button(row, "Copy OBS overlay", self.copy_overlay).grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.disconnect = self.button(row, "Disconnect", self.disconnect_phone, state="disabled")
        self.disconnect.grid(row=0, column=1, sticky="ew", padx=(4, 0))

    def _build_footer(self) -> None:
        ctk = self.ctk
        foot = ctk.CTkFrame(self.root, fg_color="transparent")
        foot.grid(row=3, column=0, sticky="ew", padx=18, pady=(8, 10))
        foot.grid_columnconfigure(0, weight=1)
        self.status = ctk.CTkLabel(foot, text="", font=self.font(12), text_color=DIM, anchor="w")
        self.status.grid(row=0, column=0, sticky="ew")
        ctk.CTkLabel(foot, text="BaconBitsStudio", font=self.font(12), text_color=DIM).grid(row=0, column=1)

    # --------------------------------------------------------------- banners

    def show_banner(self, key: str, text: str, actions=(), color: str = ORANGE, closable: bool = False) -> None:
        ctk = self.ctk
        self.hide_banner(key)
        row = ctk.CTkFrame(self.banner_box, fg_color=PANEL, corner_radius=10, border_width=1, border_color=color)
        row.grid(sticky="ew", pady=(0, 6))
        row.grid_columnconfigure(0, weight=1)
        row.message = ctk.CTkLabel(row, text=text, font=self.font(13), text_color=TEXT, anchor="w",
                                   justify="left", wraplength=560)
        row.message.grid(row=0, column=0, sticky="ew", padx=14, pady=8)
        col = 1
        for label, command in actions:
            self.button(row, label, command, primary=(col == 1), width=110, height=28) \
                .grid(row=0, column=col, padx=(0, 8), pady=8)
            col += 1
        if closable:
            self.button(row, "Dismiss", lambda: self.hide_banner(key), width=80, height=28) \
                .grid(row=0, column=col, padx=(0, 8), pady=8)
        self.banners[key] = row
        self.banner_box.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 2))

    def hide_banner(self, key: str) -> None:
        row = self.banners.pop(key, None)
        if row is not None:
            row.destroy()
        if not self.banners:
            self.banner_box.grid_remove()

    # ------------------------------------------------------- background jobs

    def run_job(self, work, done) -> None:
        """Run work() off the UI thread, then done(result, error) back on it."""
        def target() -> None:
            try:
                self.jobs.put((done, work(), None))
            except Exception as e:
                log.exception("Background job failed")
                self.jobs.put((done, None, e))
        threading.Thread(target=target, daemon=True).start()

    def _drain(self) -> None:
        try:
            while True:
                done, result, error = self.jobs.get_nowait()
                if not self.closing:
                    done(result, error)
        except queue.Empty:
            pass
        if not self.closing:
            self.root.after(60, self._drain)

    # ---------------------------------------------------------------- engine

    def start_engine(self) -> None:
        """(Re)start the listeners and the virtual camera with the current settings."""
        if self.busy:
            return
        self.busy = True
        old, self.engine = self.engine, None
        self.set_pill("Starting…", DIM)
        self.set_idle("Starting…", "")
        self.hide_qr()
        for key in ("engine", "vcam", "network"):
            self.hide_banner(key)
        width, height = self.settings.size
        mirror, opts, data = self.settings.mirror, self.opts, self.data

        def work():
            from .engine import Engine   # heavy imports (aiortc, av) stay off the UI thread

            if old is not None:
                old.stop()
            engine = Engine(width=width, height=height, mirror=mirror, port=opts.port,
                            overlay_port=opts.overlay_port, no_vcam=opts.no_vcam, data=data)
            engine.start()
            return engine

        self.run_job(work, self._engine_started)

    def _engine_started(self, engine, error) -> None:
        self.busy = False
        if error is not None:
            from .engine import EngineError

            text = str(error) if isinstance(error, EngineError) else \
                f"BBS-Cam could not start ({type(error).__name__}). Details are in the log file."
            self.show_banner("engine", text, [("Try again", self.start_engine), ("Open log folder", self.open_data)])
            self.set_pill("Stopped", ORANGE)
            self.set_idle("Camera is off", "BBS-Cam could not start. See the message above.")
            self.device_label.configure(text="Not running")
            return
        self.engine = engine
        self.was_connected = False
        if engine.args.no_vcam:
            self.device_label.configure(text="Off (test mode)")
        elif engine.vcam_error:
            self.device_label.configure(text="No camera driver")
            self.show_banner(
                "vcam",
                "No virtual camera driver was found, so other apps can't see BBS-Cam yet. "
                "Install OBS Studio (it includes one), then try again.",
                [("Get OBS Studio", lambda: webbrowser.open(OBS_URL)), ("Try again", self.start_engine)])
        else:
            self.device_label.configure(text=engine.device)
        if not engine.has_network:
            self.show_banner("network", "This PC isn't connected to a network, so a phone can't reach it. "
                                        "BBS-Cam will pick it up when Wi-Fi or Ethernet comes back.")
        elif not engine.on_private_network:
            self.show_banner("network", f"This PC's address ({engine.ip}) is not a home-network address. "
                                        "Only use BBS-Cam on a network you trust.", closable=True)
        else:
            self.run_job(lambda: network_category(engine.ip), self._network_checked)
        self._poll_once()

    def _network_checked(self, category, _error) -> None:
        # Windows marks new networks Public and its firewall then keeps other devices out.
        if category == "Public" and "network" not in self.banners:
            self.show_banner(
                "network",
                "Windows has this network set to Public, so its firewall may block your phone. "
                "If the phone can't connect and this is your own network, set it to Private.",
                [("Network settings", lambda: os.startfile("ms-settings:network"))], closable=True)

    def quit(self) -> None:
        self.closing = True
        self.settings.save(self.data)
        engine, self.engine = self.engine, None
        self.root.withdraw()
        if engine is not None:
            try:
                engine.stop()
            except Exception:
                log.exception("Shutdown failed")
        self.root.destroy()

    # --------------------------------------------------------------- pairing

    def toggle_qr(self) -> None:
        if self.qr_shown:
            self.hide_qr()
        elif self.engine is not None:
            self.show_qr()

    def show_qr(self) -> None:
        import numpy as np
        import qrcode
        from PIL import Image

        qr = qrcode.QRCode(border=2, error_correction=qrcode.constants.ERROR_CORRECT_M)
        qr.add_data(self.engine.url)
        qr.make(fit=True)
        modules = np.array(qr.get_matrix(), dtype=bool)
        img = Image.fromarray(np.where(modules, 0, 255).astype(np.uint8))
        scale = max(1, 720 // img.width)
        img = img.resize((img.width * scale, img.height * scale), Image.NEAREST)
        # As large as the preview area allows (in CustomTkinter's scaled units).
        room = self.stage.winfo_height() / self.ctk.ScalingTracker.get_window_scaling(self.root)
        side = int(max(160, min(320, room - 90)))
        self.qr_photo = self.ctk.CTkImage(img, size=(side, side))
        self.qr_image.configure(image=self.qr_photo)
        self.qr_panel.place(relx=0.5, rely=0.5, anchor="center")
        self.qr_panel.lift()
        self.qr_toggle.configure(text="Hide pairing code")
        self.qr_shown = True

    def hide_qr(self) -> None:
        self.qr_panel.place_forget()
        self.qr_toggle.configure(text="Show pairing code")
        self.qr_shown = False

    def copy_text(self, text: str, note: str) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.flash(note)

    def copy_link(self) -> None:
        if self.engine is not None:
            self.copy_text(self.engine.url, "Pairing link copied. It works like a password: only send it to your own phone.")

    def copy_overlay(self) -> None:
        if self.engine is not None:
            width, height = self.settings.size
            self.copy_text(self.engine.overlay_url,
                           f"Overlay address copied. In OBS add a Browser source with it, sized {width}x{height}.")

    def new_code(self) -> None:
        if self.engine is None:
            return
        if messagebox.askyesno(
                "New pairing code",
                "Make a new pairing code?\n\nThe old QR code, link and Home Screen bookmark stop working, "
                "and a connected phone is disconnected. You'll need to scan the new code.",
                parent=self.root):
            self.engine.new_pairing_code()
            if self.qr_shown:
                self.show_qr()
            self.flash("New pairing code made. Scan it again on the phone.")

    def disconnect_phone(self) -> None:
        if self.engine is not None:
            self.engine.disconnect_phone()
            self.flash("Phone disconnected.")

    # -------------------------------------------------------------- settings

    def set_quality(self, value: str) -> None:
        if value == self.settings.quality:
            return
        if self.busy:
            self.quality.set(self.settings.quality)
            return
        self.settings.quality = value
        self.settings.save(self.data)
        self.flash(f"Switching to {value}. Tap Start streaming on the phone again.")
        self.start_engine()

    def set_mirror(self) -> None:
        self.settings.mirror = bool(self.mirror.get())
        self.settings.save(self.data)
        if self.engine is not None:
            self.engine.set_mirror(self.settings.mirror)

    def set_updates(self) -> None:
        self.settings.check_updates = bool(self.updates_switch.get())
        self.settings.save(self.data)
        if self.settings.check_updates:
            self.check_updates()
        else:
            self.hide_banner("update")

    def check_updates(self) -> None:
        def done(update, _error) -> None:
            if update and self.settings.check_updates and not self.updating:
                self.offer_update(update)
        self.run_job(updates.check, done)

    def offer_update(self, update) -> None:
        page = ("Release notes", lambda: webbrowser.open(updates.DOWNLOAD_URL))
        # One-click install only from an installed copy; a source checkout just gets the link.
        if update.installable and getattr(sys, "frozen", False):
            actions = [("Update now", lambda: self.install_update(update)), page]
        else:
            actions = [("Get the update", page[1])]
        self.show_banner("update", f"BBS-Cam {update.version} is available. You have {__version__}.",
                         actions, color=BLUE, closable=True)

    def install_update(self, update) -> None:
        if self.updating:
            return
        self.updating = True
        self.show_banner("update", f"Downloading BBS-Cam {update.version}…", color=BLUE)
        last = [-1]

        def progress(fraction: float) -> None:      # worker thread: hand over to the UI thread
            percent = int(fraction * 100)
            if percent != last[0]:
                last[0] = percent
                self.jobs.put((lambda p, _e: self._update_progress(update, p), percent, None))

        self.run_job(lambda: updates.download_verified(update, progress),
                     lambda locked, error: self._update_downloaded(update, locked, error))

    def _update_progress(self, update, percent: int) -> None:
        row = self.banners.get("update")
        if self.updating and row is not None:
            row.message.configure(text=f"Downloading BBS-Cam {update.version}…  {percent}%")

    def _update_downloaded(self, update, locked, error) -> None:
        self.updating = False
        page = ("Open download page", lambda: webbrowser.open(updates.DOWNLOAD_URL))
        if error is not None:
            text = str(error) if isinstance(error, updates.UpdateError) else "The update could not be downloaded."
            self.show_banner("update", text, [("Try again", lambda: self.install_update(update)), page], closable=True)
            return
        self.show_banner("update", "Download checked. Windows will now ask for permission to install the update.",
                         color=BLUE)
        self.root.update_idletasks()
        if updates.run_installer(locked):
            log.info("Update to %s started; closing", update.version)
            self.quit()          # Setup waits for this, then reopens BBS-Cam
        else:
            locked.close()
            self.show_banner("update", "The update was not installed because permission was not given.",
                             [("Try again", lambda: self.install_update(update)), page], closable=True)

    def open_data(self) -> None:
        try:
            os.startfile(self.data)  # noqa: S606 - our own folder
        except OSError:
            pass

    # ------------------------------------------------------------- reactions

    def fire(self, index: int) -> None:
        now = time.monotonic()
        if self.engine is None or now < self.react_ready:
            return
        self.react_ready = now + REACTION_COOLDOWN_S
        button = self.react_buttons[index]
        button.configure(border_color=ORANGE)
        self.root.after(300, lambda: button.configure(border_color=LINE))
        self.engine.react(REACTIONS[index][0])
        if not self.engine.snapshot()["overlays"]:
            self.flash("No overlay is connected. Add the Browser source in OBS (Copy OBS overlay).")

    def _on_key(self, event) -> None:
        if event.char and event.char in "12345678":
            self.fire(int(event.char) - 1)

    # ---------------------------------------------------------------- status

    def set_pill(self, text: str, color: str) -> None:
        self.pill.configure(text=f"●  {text}", text_color=color)

    def set_idle(self, title: str, text: str) -> None:
        self.idle_title.configure(text=title)
        self.idle_text.configure(text=text)

    def flash(self, text: str, seconds: float = 6.0) -> None:
        self.flash_until = time.monotonic() + seconds
        self.status.configure(text=text, text_color=TEXT)

    def _poll(self) -> None:
        if self.closing:
            return
        self._poll_once()
        self.polls += 1
        if self.polls % 10 == 0 and self.engine is not None and not self.busy:
            from .server import lan_ip

            if lan_ip() != self.engine.ip:   # moved networks: the address in the QR code is stale
                self.flash("Network changed. Restarting the camera link.")
                self.start_engine()
        self.root.after(POLL_MS, self._poll)

    def _poll_once(self) -> None:
        engine = self.engine
        if engine is None:
            return
        snap = engine.snapshot()
        state = snap["connection"]
        connected = state == "connected"
        if snap["live"]:
            self.set_pill("Live", BLUE)
        elif connected:
            self.set_pill("Phone connected, no video", ORANGE)
            self.set_idle("No video from the phone", "Keep the BBS-Cam page open and in front on the phone.")
        elif state in ("new", "connecting"):
            self.set_pill("Connecting…", ORANGE)
            self.set_idle("Connecting…", "")
        else:
            self.set_pill("Waiting for phone", DIM)
            self.set_idle("Waiting for your phone",
                          "Show the pairing code and scan it with the iPhone camera.\n"
                          "Apps using the camera see a standby card until then.")
        if connected and not self.was_connected:
            self.hide_qr()          # paired: get the code back off the screen
        self.was_connected = connected

        self.phone_label.configure(
            text=f"{snap['peer']}  ·  {snap['source']}" if connected and snap["source"] != "-"
            else ("Connected" if connected else "Not connected"))
        self.disconnect.configure(state="normal" if state != "none" else "disabled")
        if bool(self.mirror.get()) != snap["mirror"]:      # toggled from the phone
            (self.mirror.select if snap["mirror"] else self.mirror.deselect)()
            self.settings.mirror = snap["mirror"]

        if time.monotonic() >= self.flash_until:
            width, height = self.settings.size
            overlay = "overlay connected" if snap["overlays"] else "no OBS overlay"
            self.status.configure(text=f"Output {width}x{height} at 30 fps  ·  {overlay}  ·  keys 1-8 fire reactions",
                                  text_color=DIM)

    # --------------------------------------------------------------- preview

    def _tick_preview(self) -> None:
        if self.closing:
            return
        try:
            self._draw_preview()
        except Exception:
            log.exception("Preview failed")
        self.root.after(PREVIEW_MS, self._tick_preview)

    def _draw_preview(self) -> None:
        engine = self.engine
        frame, stamp = engine.bus.get() if engine is not None else (None, 0.0)
        live = frame is not None and time.monotonic() - stamp < 1.5
        if not live:
            if self.showing_video:
                self.video.place_forget()
                self.idle.place(relx=0.5, rely=0.5, anchor="center")
                self.showing_video, self.photo = False, None
            return
        if stamp == self.last_stamp or self.root.state() == "iconic":
            return
        self.last_stamp = stamp

        from PIL import Image, ImageTk

        box_w, box_h = self.stage.winfo_width(), self.stage.winfo_height()
        if box_w < 16 or box_h < 16:
            return
        src_h, src_w = frame.shape[:2]
        scale = min(box_w / src_w, box_h / src_h)
        step = max(1, int(1 / scale))                      # cheap pre-shrink before the real resize
        img = Image.fromarray(frame[::step, ::step])
        img = img.resize((max(1, int(src_w * scale)), max(1, int(src_h * scale))), Image.BILINEAR)
        self.photo = ImageTk.PhotoImage(img)
        self.video.configure(image=self.photo)
        if not self.showing_video:
            self.idle.place_forget()
            self.video.place(relx=0.5, rely=0.5, anchor="center")
            self.showing_video = True


# ------------------------------------------------------------------ startup

def network_category(ip: str) -> str:
    """'Public', 'Private' or 'DomainAuthenticated' for the adapter that has `ip`; '' if unknown."""
    import ipaddress
    import subprocess

    try:
        address = str(ipaddress.ip_address(ip))    # nothing but a literal address reaches the command
        shell = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                             "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        done = subprocess.run(
            [shell, "-NoProfile", "-NonInteractive", "-Command",
             f"(Get-NetConnectionProfile -InterfaceIndex (Get-NetIPAddress -IPAddress '{address}')"
             ".InterfaceIndex).NetworkCategory"],
            capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return done.stdout.strip()
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""


_instance_lock = None


def already_running(port: int) -> bool:
    """Take a per-user lock; if another BBS-Cam holds it, bring that window forward."""
    global _instance_lock
    if sys.platform != "win32":
        return False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _instance_lock = kernel32.CreateMutexW(None, False, f"BBS-Cam-{port}")
    if ctypes.get_last_error() != 183:   # ERROR_ALREADY_EXISTS
        return False
    user32 = ctypes.WinDLL("user32")
    hwnd = user32.FindWindowW(None, APP_NAME)
    if hwnd:
        user32.ShowWindow(hwnd, 9)       # SW_RESTORE
        user32.SetForegroundWindow(hwnd)
    return True


def setup_logging(folder) -> None:
    handlers: list[logging.Handler] = []
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.handlers.RotatingFileHandler(
            folder / "bbs-cam.log", maxBytes=512 * 1024, backupCount=1, encoding="utf-8"))
    except OSError:
        pass
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers or [logging.NullHandler()],
                        format="%(asctime)s %(levelname)-5s %(name)s: %(message)s")
    for noisy in ("aioice", "aiortc", "aiohttp.access", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def selftest(report: str) -> int:
    """Start everything headless once and write OK/FAIL to `report` (used to check a build)."""
    import ssl
    import tempfile
    import urllib.error
    import urllib.request
    from pathlib import Path

    result = "FAIL"
    try:
        import customtkinter  # noqa: F401
        import qrcode  # noqa: F401
        from PIL import Image

        from .engine import Engine

        Image.open(ASSETS / "logo.png").load()
        with tempfile.TemporaryDirectory() as tmp:
            engine = Engine(port=18443, overlay_port=18444, no_vcam=True, data=Path(tmp))
            engine.start()
            try:
                ctx = ssl.create_default_context(cafile=str(engine.ca_path))
                base = f"https://{engine.ip}:18443"
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                                     urllib.request.HTTPSHandler(context=ctx))
                page = opener.open(base + "/", timeout=5).read()
                try:
                    opener.open(base + "/status", timeout=5)
                    locked = False
                except urllib.error.HTTPError as e:
                    locked = e.code == 401
                if b"BBS-Cam" in page and locked:
                    result = "OK"
                else:
                    result = "FAIL page/token check"
            finally:
                engine.stop()
    except Exception as e:
        result = f"FAIL {type(e).__name__}: {e}"
    Path(report).write_text(result, encoding="utf-8")
    return 0 if result == "OK" else 1


def main(argv=None) -> None:
    for name in ("stdout", "stderr"):      # windowed builds have neither
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w"))
    p = argparse.ArgumentParser(description="BBS-Cam desktop app.")
    p.add_argument("--port", type=int, default=8443, help="HTTPS port for the phone")
    p.add_argument("--overlay-port", type=int, default=8444, help="Localhost port for the OBS overlay")
    p.add_argument("--no-vcam", action="store_true", help="Run without a virtual camera (testing)")
    p.add_argument("--selftest", metavar="FILE", help=argparse.SUPPRESS)
    opts = p.parse_args(argv)

    if opts.selftest:
        raise SystemExit(selftest(opts.selftest))
    if already_running(opts.port):
        return
    setup_logging(data_dir())
    log.info("BBS-Cam %s starting", __version__)
    threading.Thread(target=updates.clean_old_downloads, daemon=True).start()
    if sys.platform == "win32":
        # Own taskbar identity (and icon) instead of python.exe's.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("BaconBitsStudio.BBSCam")
    App(opts).root.mainloop()


if __name__ == "__main__":
    main()
