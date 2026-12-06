# Retro Journal Cam

A tiny video-journal recorder with retro looks, built to keep files small enough that an hour a day doesn't eat your disk.

There are two versions:

| | Web app (`web/`) | Desktop app (`retro_cam.py`) |
|---|---|---|
| Runs on | Phone or PC browser | Windows/Linux/macOS with Python |
| Video | H.264, constant quality, skips still frames | H.265 / H.264 via ffmpeg (CRF) |
| Audio | AAC / Opus, voice effects | Opus, voice effects (ffmpeg filters) |
| Typical size | ~60–160 MB / hour, much less when still | ~65 MB / hour (480p · 15 fps) |
| Tapes saved to | The browser (IndexedDB), share/download them | `recordings/` folder |

## Features

- **Quality controls.** Resolution (240p–720p), frame rate (10–30 fps), quality preset, audio bitrate (16–96 kbps), with a live MB-per-hour and GB-per-year estimate.
- **Small files.** Constant-quality encoding plus still-frame skipping, so sitting still costs almost nothing.
- **Cam off / pause.** Freezes the picture and turns the camera off while the mic keeps recording; no video data is used until you turn it back on.
- **Looks.** VHS, Camcorder, Sepia, Noir film, Green CRT, 8-bit, 70s film.
- **Voice effects.** Natural, Clean voice, Warm, Old radio, Cassette.
- **Stamps.** Camcorder-style date and time, optional timezone, optional location (typed, or GPS coordinates that never leave the device).
- **Phone friendly.** Portrait/landscape/square, front/back camera flip, screen kept awake while recording, and a **share** button that opens the phone's share sheet (WhatsApp, Instagram DMs, …). On a PC it downloads the file.

## Web app

**Try it: https://yogpanjarale.github.io/retro-cam/**

Open it, tap **turn on camera**, allow camera and mic, and press **● REC** (or Space).
Keyboard: `Space` record/stop · `C` cam off/on · `F` flip camera.

Everything runs in the browser. Video and audio never leave your device unless you share a tape.

> Smart mode (constant quality + still-frame skipping) needs WebCodecs: recent Chrome, Edge, or Samsung Internet. Other browsers fall back to the basic MediaRecorder engine automatically.

### Run it locally

```bash
cd web
python server.py
```

- PC: http://localhost:8000
- Phone on the same Wi-Fi: `https://<pc-ip>:8443`. Browsers only allow the camera over https, so this needs a self-signed certificate in `web/` (not committed):

  ```bash
  openssl req -x509 -newkey rsa:2048 -nodes -keyout web/key.pem -out web/cert.pem -days 825 -subj "/CN=retro-journal"
  ```

  Accept the certificate warning once on the phone.

## Desktop app

Needs Python 3.10+, [ffmpeg](https://ffmpeg.org/) on your PATH, and:

```bash
pip install opencv-python sounddevice numpy pillow
python retro_cam.py        # or double-click run.bat on Windows
```

Recordings are saved to `recordings/journal_YYYY-MM-DD_HH-MM-SS.mp4`.

## Hosting on GitHub Pages

The workflow in `.github/workflows/pages.yml` publishes `web/index.html` and `web/vendor/` on every push to `main`.

One-time setup:

1. **Settings → Pages → Build and deployment → Source: GitHub Actions**.
2. **Actions → Deploy to GitHub Pages → Run workflow** (or push to `main`).

> If the site shows this README instead of the app, Pages is still set to **Deploy from a branch**. That mode serves the repo root, which has no `index.html`, so GitHub renders `README.md` instead. Switch the source to **GitHub Actions** and run the workflow again.

## Credits

- [mp4-muxer](https://github.com/Vanilagy/mp4-muxer) by Vanilagy (MIT): `web/vendor/mp4-muxer.js`, license in `web/vendor/mp4-muxer.LICENSE`.
- Fonts: VT323 via Google Fonts.
