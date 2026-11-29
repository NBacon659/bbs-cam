# BBS-Cam

Use an iPhone as a webcam on Windows. No iOS app, no Xcode: the phone opens a page in Safari,
streams its camera over your LAN via WebRTC, and the PC pushes the frames into a virtual camera
that Zoom, Discord, Teams, OBS, browsers, etc. can select.

```
iPhone Safari ──WebRTC (LAN)──▶ BBS-Cam ──▶ "Unity Video Capture" / "OBS Virtual Camera"
```

## Install

1. Download `BBS-Cam-Setup-x.y.z.exe` from the
   [latest release](https://github.com/NBacon659/bbs-cam/releases/latest) and run it.
   Setup shows the license agreement and camera notice, installs for all users, and can add a
   Windows Firewall rule (Private networks, local devices only) so the phone can reach the PC.
2. Install a virtual camera driver if you don't have one. Either works:
   - **OBS Studio** (includes *OBS Virtual Camera*), or
   - **Unity Capture** (github.com/schellingb/UnityCapture, run `Install\Install.bat` as
     administrator). BBS-Cam prefers this one because it leaves OBS's own virtual camera free
     for scenes and overlays.
3. Start **BBS-Cam** from the Start menu.

Windows SmartScreen may warn about the installer because it is not code-signed. Check the
SHA-256 in the release's `SHA256SUMS.txt` (`Get-FileHash BBS-Cam-Setup-x.y.z.exe`) before running it.

## Use

1. Click **Show pairing code** and scan the QR code with the iPhone camera. The phone and PC
   must be on the same Wi-Fi/LAN.
2. Safari warns the certificate isn't trusted → **Show Details → visit this website**.
3. Tap **Start streaming** and allow camera access. The preview in the BBS-Cam window shows
   exactly what other apps receive, so you don't need to look at the phone.
4. Pick **Unity Video Capture** (or **OBS Virtual Camera**) as the camera in your app.

The window also has:

- **Reactions**: eight buttons (keys **1-8**) that fire overlay effects, same as on the phone page.
- **Quality**: 720p or 1080p output. Changing it restarts the camera link.
- **Mirror**: flips the picture (also toggleable from the phone).
- **New code**: replaces the pairing code and disconnects the phone. Use it if the QR code or
  link was ever seen by someone else.
- **Disconnect**: drops the phone without closing BBS-Cam.
- **Update alerts**: on start, BBS-Cam asks GitHub whether a newer release exists and shows a
  banner if so. **Update now** downloads the installer, checks it against the release's
  `SHA256SUMS.txt`, and runs it: Windows asks for permission, a progress bar appears, and
  BBS-Cam reopens on the new version with the phone still paired. Nothing is downloaded until
  you click it. Switch the alerts off here if you prefer.

Closing the window stops the camera.

### Reactions overlay (OBS)
Apple's built-in Reactions aren't available to web pages, so BBS-Cam does its own: thumbs up,
thumbs down, hearts, balloons, confetti, fireworks, rain and lasers. Effects render in an
**OBS Browser source** layered over the camera, so they reach Discord through OBS's virtual camera.

**OBS setup:** Sources → **+** → **Browser** → URL `http://127.0.0.1:8444/overlay`
(**Copy OBS overlay** in the app), Width/Height = BBS-Cam's output (1280×720 default). Put it
directly above the camera source with the same position/size. Test:
`http://127.0.0.1:8444/overlay?demo=1` cycles every effect; `?debug=1` shows the frame edge
and connection state.

**Overlays in Discord:** iPhone → BBS-Cam → *Unity Video Capture* → OBS scene (a *Video Capture
Device* source set to Unity Video Capture, plus the overlay) → **Start Virtual Camera** → pick
*OBS Virtual Camera* in Discord.

### Tips
- Hold the phone sideways for a normal 16:9 picture; portrait is letterboxed.
- Keep the page in the foreground on the phone. It requests a screen wake lock; if your iOS
  version doesn't honor it, set Auto-Lock to Never while streaming.
- **Phone can't connect?** Windows marks new networks *Public* and blocks other devices.
  BBS-Cam warns when that is the case: set your own network to *Private* in
  Settings → Network & internet.
- Optional: remove the certificate warning by opening `https://<pc-ip>:8443/cert` on the phone,
  installing the profile (Settings → Profile Downloaded), then enabling it under
  Settings → General → About → Certificate Trust Settings. The certificate is renewed when the
  PC's IP changes or after a year.

## Security
- **Pairing code.** The QR code link ends in `#t=<token>` (192 random bits). The phone page
  sends it with every request, and BBS-Cam refuses to start, stop or change the stream without
  it, so other devices on the network can't take over the camera. The code stays hidden in the
  app until you ask for it and hides again once the phone connects, so it doesn't end up on a
  stream or screen share. **New code** replaces it.
- **Encryption.** The phone page is served over HTTPS (TLS 1.2+) and the video itself is
  encrypted by WebRTC (DTLS-SRTP). Nothing leaves your network; there is no cloud service,
  account, recording or telemetry.
- **Certificate.** BBS-Cam creates a one-time local CA, signs a server certificate for this PC's
  LAN address, then throws the CA's private key away. The profile offered at `/cert` is that CA.
  Trusting it only lets your phone accept this PC's BBS-Cam page: nothing saved on the PC can
  sign certificates for other sites.
- **Network exposure.** The phone listener binds to the LAN address only. The overlay page and
  its websocket listen on `127.0.0.1`, answer only to that name (so a website can't reach them
  by pointing its own domain at your PC) and accept websocket connections from the overlay page
  alone. The firewall rule added by Setup covers Private networks and local-subnet devices only.
- **Files.** The pairing code, TLS key, settings and log live in `%LOCALAPPDATA%\BBS-Cam`,
  readable only by your Windows account and administrators. The program itself installs to `Program Files`, where
  only administrators can change it.
- **Updates.** The update check is a single HTTPS request to GitHub's releases API. An update
  is downloaded only when you click **Update now**, only from this project's GitHub release
  page over verified HTTPS, and only run if its SHA-256 matches the release's `SHA256SUMS.txt`.
  The file is locked between that check and the launch so nothing can swap it, and Windows
  still asks for administrator permission. The installer is not code-signed, so the checksum
  guards against a corrupted or redirected download, not against a compromised GitHub account.

## Develop

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m bbs_cam                 # the desktop app
python -m unittest discover -s tests
```

- `python tests\fake_phone.py "<pairing link>"` streams a test pattern in place of a phone.
- `python -m bbs_cam.server` is the original command-line server (QR code in the terminal,
  separate reaction remote window). Run it with `--help` for its options, including
  `--new-token`, `--backend`, `--width/--height` and `--no-vcam`.
- `http://127.0.0.1:8444/status` returns JSON with live/connection/resolution info.

### Build the installer
Needs [NSIS 3](https://nsis.sourceforge.io) and `pip install -r requirements-build.txt`.

```powershell
.\build.ps1
```

This runs the tests, packages the app with PyInstaller, self-tests the packaged `BBS-Cam.exe`,
and writes `dist\BBS-Cam-Setup-<version>.exe`.

### Releasing an update
1. Bump `__version__` in `bbs_cam/__init__.py`, commit, and push `main`.
2. Build: `.uild.ps1`
3. Publish: `powershell -ExecutionPolicy Bypass -File publish-release.ps1`
   (optionally `-NotesFile notes.md`). This creates release `v<version>` in this repo with the
   installer and `SHA256SUMS.txt`, tagged at `main` and marked latest. Needs the GitHub CLI (`gh`).

Installed apps compare their version with the latest release when they open and offer
**Update now** (the release must contain both files above, named as the script names them). Running a newer installer over an older install
updates it in place and keeps the pairing; Setup says so on its first page, and warns before
replacing a newer version with an older one.

## License
BBS-Cam is free software under the GNU General Public License, version 2 (`installer/licenses/GPL-2.0.txt`).
It has to be: the packaged app includes pyvirtualcam (GPL v2) and an FFmpeg build with GPL
components. The installer's license page (`installer/terms.txt`) adds a camera and privacy notice.
