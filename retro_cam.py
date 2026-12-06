"""Retro Journal Cam - a tiny, low-file-size video journal recorder with retro looks.

Video: webcam -> OpenCV (effects) -> ffmpeg (H.265/H.264, CRF)  -> temp .mkv
Audio: mic -> sounddevice -> ffmpeg (Opus, voice filters)         -> temp .ogg
On stop both are muxed (stream copy, instant) into recordings/journal_<date>.mp4
"""

import datetime
import json
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

import cv2
import numpy as np
import sounddevice as sd
from PIL import Image, ImageTk

APP_DIR = Path(__file__).resolve().parent
REC_DIR = APP_DIR / "recordings"
SETTINGS_FILE = APP_DIR / "settings.json"
FFMPEG = shutil.which("ffmpeg")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

PREVIEW_W, PREVIEW_H = 640, 360

RESOLUTIONS = {"240p": (426, 240), "360p": (640, 360), "480p": (854, 480), "720p": (1280, 720)}
FPS_OPTIONS = ["10", "15", "20", "24", "30"]
QUALITY = {"Tiny": 34, "Small": 31, "Balanced": 28, "Sharp": 24}  # CRF for H.265
CODECS = {"H.265 (smallest)": "libx265", "H.264 (compatible)": "libx264"}
AUDIO_QUALITY = {"Voice 16 kbps": 16, "Voice+ 24 kbps": 24, "Good 48 kbps": 48, "Hi-Fi 96 kbps": 96}
AUDIO_FX = {
    "Natural": "",
    "Clean voice": "highpass=f=80,afftdn=nf=-25,dynaudnorm=f=250:g=15",
    "Warm": "highpass=f=70,lowpass=f=9000,bass=g=3,treble=g=-2",
    "Old radio": "highpass=f=300,lowpass=f=3400,acompressor=threshold=-20dB:ratio=4,volume=2",
    "Cassette": "highpass=f=50,lowpass=f=8000,vibrato=f=0.6:d=0.03",
}
EFFECTS = ["None", "VHS", "Camcorder", "Sepia", "Noir film", "Green CRT", "8-bit", "70s film"]

DEFAULTS = {
    "resolution": "480p", "fps": "15", "quality": "Balanced", "codec": "H.265 (smallest)",
    "audio_quality": "Voice+ 24 kbps", "audio_fx": "Clean voice", "mic": "Default",
    "effect": "VHS", "datestamp": True, "mirror": True, "camera": "0",
}

# ---- retro palette ----
BG, PANEL, FG, AMBER, RED, DIM = "#161412", "#221f1b", "#e8dcc4", "#ffb000", "#ff3b30", "#7a6f5e"
FONT = ("Consolas", 10)


def load_settings():
    cfg = dict(DEFAULTS)
    try:
        cfg.update(json.loads(SETTINGS_FILE.read_text()))
    except Exception:
        pass
    return cfg


def fit_frame(frame, w, h):
    """Center-crop to the target aspect ratio, then resize."""
    fh, fw = frame.shape[:2]
    target = w / h
    if fw / fh > target:
        nw = int(fh * target)
        x = (fw - nw) // 2
        frame = frame[:, x:x + nw]
    else:
        nh = int(fw / target)
        y = (fh - nh) // 2
        frame = frame[y:y + nh]
    return cv2.resize(frame, (w, h), interpolation=cv2.INTER_AREA)


def estimate_mb_per_hour(cfg):
    """Rough estimate for a talking-head webcam shot."""
    w, h = RESOLUTIONS[cfg["resolution"]]
    fps = int(cfg["fps"])
    crf = QUALITY[cfg["quality"]]
    bits_per_px = 0.02 * 2 ** ((28 - crf) / 6)
    if CODECS[cfg["codec"]] == "libx264":
        bits_per_px *= 1.6
    kbps = w * h * fps * bits_per_px / 1000 + AUDIO_QUALITY[cfg["audio_quality"]]
    return kbps * 3600 / 8 / 1000


def fmt_size(nbytes):
    return f"{nbytes / 1e6:.1f} MB" if nbytes < 1e9 else f"{nbytes / 1e9:.2f} GB"


# ----------------------------------------------------------------------------- effects
class Effects:
    """Effects avoid per-frame random noise: grain is a static texture so the
    encoder can predict it from the previous frame and files stay small."""

    def __init__(self):
        self.cache = {}

    def _vignette(self, w, h, strength):
        key = ("vig", w, h, strength)
        if key not in self.cache:
            xx, yy = np.meshgrid(np.linspace(-1, 1, w), np.linspace(-1, 1, h))
            r = np.clip(np.sqrt(xx ** 2 + yy ** 2) / 1.414, 0, 1)
            self.cache[key] = (1 - strength * r ** 2)[..., None].astype(np.float32)
        return self.cache[key]

    def _grain(self, w, h, amp):
        key = ("grain", w, h, amp)
        if key not in self.cache:
            rng = np.random.default_rng(7)
            self.cache[key] = (rng.standard_normal((h, w, 1)) * amp).astype(np.float32)
        return self.cache[key]

    def _scanlines(self, h, dark=0.82):
        key = ("scan", h, dark)
        if key not in self.cache:
            m = np.ones((h, 1, 1), np.float32)
            m[1::2] = dark
            self.cache[key] = m
        return self.cache[key]

    @staticmethod
    def _out(f):
        return np.clip(f, 0, 255).astype(np.uint8)

    def apply(self, name, f):
        fn = {
            "VHS": self.vhs, "Camcorder": self.camcorder, "Sepia": self.sepia,
            "Noir film": self.noir, "Green CRT": self.crt, "8-bit": self.eightbit,
            "70s film": self.seventies,
        }.get(name)
        return fn(f) if fn else f

    def vhs(self, f):
        h, w = f.shape[:2]
        s = max(1, w // 200)
        f = cv2.GaussianBlur(f, (3, 3), 0)
        b, g, r = cv2.split(f)
        f = cv2.merge([np.roll(b, -s, axis=1), g, np.roll(r, s, axis=1)]).astype(np.float32)
        gray = f.mean(axis=2, keepdims=True)
        f = f * 0.75 + gray * 0.25
        f[..., 2] *= 1.06
        f[..., 0] *= 0.94
        f = f * self._scanlines(h) + self._grain(w, h, 5)
        phase = time.time() % 9  # brief tracking glitch every 9 s
        if phase < 0.3:
            band = max(4, h // 14)
            y0 = int(phase / 0.3 * (h - band))
            f[y0:y0 + band] = np.roll(f[y0:y0 + band], w // 25, axis=1) + 30
        return self._out(f)

    def camcorder(self, f):
        h, w = f.shape[:2]
        f = f.astype(np.float32)
        gray = f.mean(axis=2, keepdims=True)
        f = gray + (f - gray) * 1.25
        f = (f - 128) * 1.08 + 132
        return self._out(f * self._vignette(w, h, 0.25))

    def sepia(self, f):
        h, w = f.shape[:2]
        m = np.array([[0.131, 0.534, 0.272], [0.168, 0.686, 0.349], [0.189, 0.769, 0.393]], np.float32)
        f = cv2.transform(f, m).astype(np.float32)
        return self._out(f * self._vignette(w, h, 0.55) + self._grain(w, h, 4))

    def noir(self, f):
        h, w = f.shape[:2]
        g = cv2.convertScaleAbs(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), alpha=1.35, beta=-35)
        flicker = 1 + 0.03 * np.sin(time.time() * 17)
        g = g.astype(np.float32)[..., None] * flicker * self._vignette(w, h, 0.6) + self._grain(w, h, 9)
        return self._out(np.repeat(g, 3, axis=2))

    def crt(self, f):
        h, w = f.shape[:2]
        g = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY).astype(np.float32)
        v = (g * 0.85 + cv2.GaussianBlur(g, (0, 0), 3) * 0.35)[..., None]
        f = np.concatenate([v * 0.3, v, v * 0.2], axis=2)
        return self._out(f * self._scanlines(h, 0.7) * self._vignette(w, h, 0.5))

    def eightbit(self, f):
        h, w = f.shape[:2]
        small = cv2.resize(f, (max(1, w // 6), max(1, h // 6)), interpolation=cv2.INTER_AREA)
        small = ((small.astype(np.int16) // 52) * 52 + 26).clip(0, 255).astype(np.uint8)
        return cv2.resize(small, (w, h), interpolation=cv2.INTER_NEAREST)

    def seventies(self, f):
        h, w = f.shape[:2]
        f = f.astype(np.float32) * 0.82 + 28
        f[..., 2] *= 1.08
        f[..., 1] *= 1.02
        f[..., 0] *= 0.85
        gray = f.mean(axis=2, keepdims=True)
        f = f * 0.8 + gray * 0.2
        return self._out(f * self._vignette(w, h, 0.45) + self._grain(w, h, 4))


def draw_datestamp(f):
    h, w = f.shape[:2]
    scale = h / 480 * 0.9
    th = max(1, round(h / 240))
    font = cv2.FONT_HERSHEY_DUPLEX
    now = datetime.datetime.now()
    for i, txt in enumerate([now.strftime("%H:%M:%S"), now.strftime("%b %d %Y").upper()]):
        (tw, tht), _ = cv2.getTextSize(txt, font, scale, th)
        x = w - tw - int(w * 0.04)
        y = h - int(h * 0.06) - i * int(tht * 1.7)
        cv2.putText(f, txt, (x + th, y + th), font, scale, (0, 0, 0), th + 1, cv2.LINE_AA)
        cv2.putText(f, txt, (x, y), font, scale, (90, 225, 255), th, cv2.LINE_AA)
    return f


# ----------------------------------------------------------------------------- devices
class Camera:
    def __init__(self, index):
        backend = cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY
        self.cap = cv2.VideoCapture(index, backend)
        self.cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
        self.ok = self.cap.isOpened()
        self.frame = None
        self.lock = threading.Lock()
        self.running = self.ok
        if self.ok:
            threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while self.running:
            ok, f = self.cap.read()
            if ok:
                with self.lock:
                    self.frame = f
            else:
                time.sleep(0.05)

    def read(self):
        with self.lock:
            return self.frame

    def release(self):
        self.running = False
        time.sleep(0.1)
        self.cap.release()


def list_mics():
    names = ["Default"]
    try:
        api = sd.default.hostapi
        for i in sd.query_hostapis(api)["devices"]:
            d = sd.query_devices(i)
            if d["max_input_channels"] > 0:
                names.append(f"{i}: {d['name']}")
    except Exception:
        pass
    return names


class Mic:
    """Always-on mic stream: feeds the level meter, and the recorder's queue when set."""

    def __init__(self, choice):
        device = None if choice == "Default" else int(choice.split(":")[0])
        info = sd.query_devices(device, "input")
        self.samplerate = int(info["default_samplerate"])
        self.level = 0.0
        self.q = None
        self.stream = sd.InputStream(device=device, channels=1, samplerate=self.samplerate,
                                     dtype="int16", callback=self._cb)
        self.stream.start()

    def _cb(self, indata, frames, t, status):
        self.level = float(np.abs(indata).max()) / 32768
        q = self.q
        if q is not None:
            q.put(indata.copy())

    def close(self):
        self.stream.stop()
        self.stream.close()


# ----------------------------------------------------------------------------- recorder
class Recorder:
    def __init__(self, app):
        self.app = app
        cfg = dict(app.cfg)
        self.w, self.h = RESOLUTIONS[cfg["resolution"]]
        self.fps = int(cfg["fps"])
        self.audio_kbps = AUDIO_QUALITY[cfg["audio_quality"]]
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        REC_DIR.mkdir(exist_ok=True)
        self.final = REC_DIR / f"journal_{stamp}.mp4"
        self.tmp_v = REC_DIR / f".tmp_{stamp}_video.mkv"  # mkv survives crashes
        self.tmp_a = REC_DIR / f".tmp_{stamp}_audio.ogg"
        self.log = REC_DIR / ".ffmpeg.log"
        self.last_frame = None
        self.error = None
        self.stop_flag = False

        codec = CODECS[cfg["codec"]]
        crf = QUALITY[cfg["quality"]]
        vcmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{self.w}x{self.h}",
                "-r", str(self.fps), "-i", "-", "-an", "-c:v", codec, "-pix_fmt", "yuv420p"]
        if codec == "libx265":
            vcmd += ["-preset", "veryfast" if self.h >= 720 else "fast", "-crf", str(crf),
                     "-x265-params", "log-level=error"]
        else:
            vcmd += ["-preset", "faster" if self.h >= 720 else "medium", "-crf", str(crf - 5)]
        vcmd += [str(self.tmp_v)]

        mic = app.mic
        acmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
                "-f", "s16le", "-ar", str(mic.samplerate), "-ac", "1", "-i", "-"]
        af = AUDIO_FX[cfg["audio_fx"]]
        if af:
            acmd += ["-af", af]
        acmd += ["-c:a", "libopus", "-b:a", f"{self.audio_kbps}k", "-ac", "1"]
        if self.audio_kbps <= 24:
            acmd += ["-application", "voip"]
        acmd += [str(self.tmp_a)]

        self.logf = open(self.log, "ab")
        self.vproc = subprocess.Popen(vcmd, stdin=subprocess.PIPE, stderr=self.logf, creationflags=NO_WINDOW)
        self.aproc = subprocess.Popen(acmd, stdin=subprocess.PIPE, stderr=self.logf, creationflags=NO_WINDOW)

        self.aq = queue.Queue()
        self.t0 = time.perf_counter()
        mic.q = self.aq
        self.vthread = threading.Thread(target=self._video_loop, daemon=True)
        self.athread = threading.Thread(target=self._audio_loop, daemon=True)
        self.vthread.start()
        self.athread.start()

    def elapsed(self):
        return time.perf_counter() - self.t0

    def current_size(self):
        try:
            v = self.tmp_v.stat().st_size
        except OSError:
            v = 0
        return v + self.elapsed() * self.audio_kbps * 125

    def _video_loop(self):
        black = np.zeros((self.h, self.w, 3), np.uint8)
        n = 0
        try:
            while not self.stop_flag:
                due = self.t0 + n / self.fps
                now = time.perf_counter()
                if now < due:
                    time.sleep(due - now)
                    continue
                raw = self.app.cam.read() if self.app.cam else None
                frame = self.app.render(raw) if raw is not None else black
                if frame.shape[:2] != (self.h, self.w):
                    frame = cv2.resize(frame, (self.w, self.h))
                self.last_frame = frame
                # wall-clock pacing: duplicate frames if we fell behind, keeps A/V in sync
                count = max(1, int((now - self.t0) * self.fps) - n + 1)
                data = frame.tobytes()
                for _ in range(count):
                    self.vproc.stdin.write(data)
                n += count
        except (BrokenPipeError, OSError) as e:
            self.error = f"Video encoder stopped: {e}"

    def _audio_loop(self):
        try:
            while True:
                chunk = self.aq.get()
                if chunk is None:
                    break
                self.aproc.stdin.write(chunk.tobytes())
        except (BrokenPipeError, OSError) as e:
            self.error = f"Audio encoder stopped: {e}"

    def stop(self):
        """Blocking: finish encoders and mux. Returns final path."""
        self.stop_flag = True
        self.app.mic.q = None
        self.vthread.join()
        self.aq.put(None)
        self.athread.join()
        for p in (self.vproc, self.aproc):
            try:
                p.stdin.close()
            except OSError:
                pass
            p.wait()
        mux = [FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
               "-i", str(self.tmp_v), "-i", str(self.tmp_a), "-map", "0:v", "-map", "1:a",
               "-c", "copy", "-movflags", "+faststart"]
        if CODECS[self.app.cfg["codec"]] == "libx265":
            mux += ["-tag:v", "hvc1"]
        mux += [str(self.final)]
        r = subprocess.run(mux, stderr=self.logf, creationflags=NO_WINDOW)
        self.logf.close()
        if r.returncode != 0 or not self.final.exists():
            raise RuntimeError(f"Muxing failed - temp files kept in {REC_DIR}. See {self.log}")
        self.tmp_v.unlink(missing_ok=True)
        self.tmp_a.unlink(missing_ok=True)
        return self.final


# ----------------------------------------------------------------------------- UI
class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_settings()
        self.fx = Effects()
        self.cam = None
        self.mic = None
        self.rec = None
        self.finishing = None  # result holder while saving
        self.level = 0.0
        self.photo = None

        root.title("Retro Journal Cam")
        root.configure(bg=BG)
        root.resizable(False, False)
        self._style()
        self._build()
        self._start_camera()
        self._start_mic()
        self._refresh_list()
        self._update_estimate()
        root.bind("<space>", lambda e: self.toggle())
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(30, self._tick)

    # ---------- layout
    def _style(self):
        s = ttk.Style()
        s.theme_use("clam")
        s.configure(".", background=BG, foreground=FG, font=FONT)
        s.configure("TLabelframe", background=PANEL, bordercolor=DIM)
        s.configure("TLabelframe.Label", background=PANEL, foreground=AMBER, font=("Consolas", 10, "bold"))
        s.configure("Panel.TLabel", background=PANEL, foreground=FG)
        s.configure("TCheckbutton", background=PANEL, foreground=FG)
        s.map("TCheckbutton", background=[("active", PANEL)])
        s.configure("TCombobox", fieldbackground="#2e2a24", background="#2e2a24", foreground=FG,
                    arrowcolor=AMBER, bordercolor=DIM)
        s.map("TCombobox", fieldbackground=[("readonly", "#2e2a24"), ("disabled", "#1e1c19")],
              foreground=[("disabled", DIM)], selectbackground=[("readonly", "#2e2a24")],
              selectforeground=[("readonly", FG)])
        self.root.option_add("*TCombobox*Listbox.background", "#2e2a24")
        self.root.option_add("*TCombobox*Listbox.foreground", FG)
        self.root.option_add("*TCombobox*Listbox.selectBackground", AMBER)
        self.root.option_add("*TCombobox*Listbox.selectForeground", BG)

    def _build(self):
        left = tk.Frame(self.root, bg=BG)
        left.grid(row=0, column=0, padx=14, pady=12, sticky="n")
        right = tk.Frame(self.root, bg=BG)
        right.grid(row=0, column=1, padx=(0, 14), pady=12, sticky="n")

        tk.Label(left, text="◉ RETRO JOURNAL CAM", bg=BG, fg=AMBER,
                 font=("Consolas", 16, "bold")).pack(anchor="w")
        tk.Label(left, text="your daily tape, small enough to keep forever", bg=BG, fg=DIM,
                 font=FONT).pack(anchor="w", pady=(0, 8))

        screen = tk.Frame(left, bg="#000", bd=0, highlightthickness=3, highlightbackground="#3a342c")
        screen.pack()
        self.preview = tk.Label(screen, bg="#000", width=PREVIEW_W, height=PREVIEW_H,
                                text="starting camera…", fg=DIM, font=FONT, compound="center")
        self.preview.pack()

        bar = tk.Frame(left, bg=BG)
        bar.pack(fill="x", pady=10)
        self.rec_btn = tk.Button(bar, text="●  REC", command=self.toggle, bg=RED, fg="white",
                                 activebackground="#c42d24", activeforeground="white", relief="flat",
                                 font=("Consolas", 14, "bold"), width=10, cursor="hand2")
        self.rec_btn.pack(side="left")
        info = tk.Frame(bar, bg=BG)
        info.pack(side="left", padx=14)
        self.timer = tk.Label(info, text="00:00:00", bg=BG, fg=FG, font=("Consolas", 20, "bold"))
        self.timer.pack(anchor="w")
        self.size_lbl = tk.Label(info, text="ready  ·  space = rec/stop", bg=BG, fg=DIM, font=FONT)
        self.size_lbl.pack(anchor="w")
        meter_box = tk.Frame(bar, bg=BG)
        meter_box.pack(side="right")
        tk.Label(meter_box, text="MIC", bg=BG, fg=DIM, font=FONT).pack(anchor="e")
        self.meter = tk.Canvas(meter_box, width=150, height=12, bg="#2e2a24", highlightthickness=0)
        self.meter.pack()

        # settings
        self.vars = {}
        video = ttk.LabelFrame(right, text=" VIDEO ", padding=8)
        video.pack(fill="x", pady=(0, 8))
        self._combo(video, "Resolution", "resolution", list(RESOLUTIONS))
        self._combo(video, "Frame rate", "fps", FPS_OPTIONS)
        self._combo(video, "Quality", "quality", list(QUALITY))
        self._combo(video, "Codec", "codec", list(CODECS))

        audio = ttk.LabelFrame(right, text=" AUDIO ", padding=8)
        audio.pack(fill="x", pady=(0, 8))
        self._combo(audio, "Quality", "audio_quality", list(AUDIO_QUALITY))
        self._combo(audio, "Voice fx", "audio_fx", list(AUDIO_FX))
        mics = list_mics()
        if self.cfg["mic"] not in mics:
            self.cfg["mic"] = "Default"
        self._combo(audio, "Mic", "mic", mics, width=22)

        look = ttk.LabelFrame(right, text=" LOOK ", padding=8)
        look.pack(fill="x", pady=(0, 8))
        self._combo(look, "Effect", "effect", EFFECTS, lock=False)
        self._combo(look, "Camera #", "camera", ["0", "1", "2", "3"])
        for key, label in (("datestamp", "Date stamp"), ("mirror", "Mirror")):
            v = tk.BooleanVar(value=self.cfg[key])
            self.vars[key] = v
            ttk.Checkbutton(look, text=label, variable=v,
                            command=lambda k=key, v=v: self._set(k, v.get())).pack(anchor="w")

        self.estimate = tk.Label(right, text="", bg=BG, fg=AMBER, font=("Consolas", 11, "bold"),
                                 justify="left")
        self.estimate.pack(anchor="w", pady=(2, 8))

        tapes = ttk.LabelFrame(right, text=" TAPES ", padding=8)
        tapes.pack(fill="both")
        self.listbox = tk.Listbox(tapes, height=6, width=34, bg="#2e2a24", fg=FG, font=FONT,
                                  selectbackground=AMBER, selectforeground=BG,
                                  highlightthickness=0, relief="flat")
        self.listbox.pack(fill="both")
        self.listbox.bind("<Double-Button-1>", self._open_selected)
        tk.Button(tapes, text="open folder", command=self._open_folder, bg="#2e2a24", fg=AMBER,
                  relief="flat", font=FONT, activebackground=PANEL, cursor="hand2").pack(anchor="e", pady=(6, 0))

    def _combo(self, parent, label, key, values, width=18, lock=True):
        row = ttk.Frame(parent, style="TLabelframe")
        row.pack(fill="x", pady=2)
        ttk.Label(row, text=label, width=11, style="Panel.TLabel").pack(side="left")
        v = tk.StringVar(value=self.cfg[key])
        cb = ttk.Combobox(row, textvariable=v, values=values, state="readonly", width=width)
        cb.pack(side="left")
        cb.lock_while_recording = lock

        def changed(_e):
            self._set(key, v.get())
            self.root.focus_set()
        cb.bind("<<ComboboxSelected>>", changed)
        self.vars[key] = v
        setattr(self, f"cb_{key}", cb)

    def _set(self, key, value):
        old = self.cfg.get(key)
        self.cfg[key] = value
        try:
            SETTINGS_FILE.write_text(json.dumps(self.cfg, indent=2))
        except OSError:
            pass
        self._update_estimate()
        if key == "camera" and value != old:
            self._start_camera()
        if key == "mic" and value != old:
            self._start_mic()

    def _update_estimate(self):
        mb = estimate_mb_per_hour(self.cfg)
        self.estimate.config(text=f"≈ {mb:,.0f} MB per hour\n≈ {mb * 365 / 1000:,.1f} GB per year (1 h/day)")

    def _set_controls(self, enabled):
        for key in ("resolution", "fps", "quality", "codec", "audio_quality", "audio_fx", "mic", "camera"):
            getattr(self, f"cb_{key}").config(state="readonly" if enabled else "disabled")

    # ---------- devices
    def _start_camera(self):
        old, self.cam = self.cam, None
        self.preview.config(image="", text="starting camera…")
        self.photo = None

        def work():
            if old:
                old.release()
            cam = Camera(int(self.cfg["camera"]))
            self.root.after(0, lambda: self._camera_ready(cam))
        threading.Thread(target=work, daemon=True).start()

    def _camera_ready(self, cam):
        if cam.ok:
            self.cam = cam
        else:
            self.preview.config(text=f"no camera #{self.cfg['camera']} found — try another Camera #")

    def _start_mic(self):
        if self.mic:
            self.mic.close()
            self.mic = None
        try:
            self.mic = Mic(self.cfg["mic"])
        except Exception as e:
            messagebox.showerror("Microphone", f"Could not open microphone:\n{e}")

    # ---------- frame pipeline
    def render(self, raw):
        cfg = self.cfg
        w, h = RESOLUTIONS[cfg["resolution"]]
        f = fit_frame(raw, w, h)
        if cfg["mirror"]:
            f = cv2.flip(f, 1)
        f = self.fx.apply(cfg["effect"], f)
        if cfg["datestamp"]:
            f = draw_datestamp(f)
        return f

    def _tick(self):
        img = None
        if self.rec is not None:
            img = self.rec.last_frame
        elif self.cam is not None:
            raw = self.cam.read()
            if raw is not None:
                img = self.render(raw)
        if img is not None:
            interp = cv2.INTER_NEAREST if img.shape[1] < PREVIEW_W else cv2.INTER_AREA
            disp = cv2.resize(img, (PREVIEW_W, PREVIEW_H), interpolation=interp)
            if self.rec is not None and int(time.time() * 2) % 2 == 0:
                cv2.circle(disp, (26, 26), 8, (48, 59, 255), -1, cv2.LINE_AA)
                cv2.putText(disp, "REC", (42, 33), cv2.FONT_HERSHEY_DUPLEX, 0.7, (255, 255, 255), 1, cv2.LINE_AA)
            self.photo = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(disp, cv2.COLOR_BGR2RGB)))
            self.preview.config(image=self.photo, text="")

        # mic meter
        lvl = self.mic.level if self.mic else 0
        self.level = max(lvl, self.level * 0.85)
        self.meter.delete("all")
        wpx = int(150 * min(1, self.level ** 0.5))
        color = "#4cd964" if self.level < 0.5 else (AMBER if self.level < 0.9 else RED)
        self.meter.create_rectangle(0, 0, wpx, 12, fill=color, width=0)

        if self.rec is not None:
            e = int(self.rec.elapsed())
            self.timer.config(text=f"{e // 3600:02d}:{e % 3600 // 60:02d}:{e % 60:02d}", fg=RED)
            self.size_lbl.config(text=f"recording  ·  {fmt_size(self.rec.current_size())}")
            if self.rec.error:
                err = self.rec.error
                self.toggle()
                messagebox.showerror("Recording", err)
        if self.finishing is not None and self.finishing.get("done"):
            self._finished(self.finishing)
            self.finishing = None
        self.root.after(33, self._tick)

    # ---------- record
    def toggle(self):
        if self.finishing is not None:
            return
        if self.rec is None:
            if not FFMPEG:
                messagebox.showerror("ffmpeg", "ffmpeg was not found on PATH.")
                return
            if self.cam is None or self.mic is None:
                messagebox.showwarning("Not ready", "Camera or microphone is not ready yet.")
                return
            self.rec = Recorder(self)
            self._set_controls(False)
            self.rec_btn.config(text="■  STOP", bg="#3a342c")
        else:
            rec, self.rec = self.rec, None
            self.rec_btn.config(text="saving…", state="disabled")
            self.size_lbl.config(text="finalizing tape…")
            result = {"done": False}
            self.finishing = result

            def work():
                try:
                    result["path"] = rec.stop()
                except Exception as e:
                    result["error"] = str(e)
                result["done"] = True
            threading.Thread(target=work, daemon=True).start()

    def _finished(self, result):
        self.rec_btn.config(text="●  REC", bg=RED, state="normal")
        self.timer.config(fg=FG)
        self._set_controls(True)
        if "error" in result:
            self.size_lbl.config(text="save failed")
            messagebox.showerror("Save failed", result["error"])
        else:
            p = result["path"]
            self.size_lbl.config(text=f"saved {p.name}  ·  {fmt_size(p.stat().st_size)}")
        self._refresh_list()
        if getattr(self, "closing", False):
            self._shutdown()

    # ---------- tapes list
    def _refresh_list(self):
        self.listbox.delete(0, "end")
        self.files = sorted(REC_DIR.glob("journal_*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True) \
            if REC_DIR.exists() else []
        for p in self.files:
            d = p.stem.replace("journal_", "")
            self.listbox.insert("end", f"{d[:10]} {d[11:16].replace('-', ':')}   {fmt_size(p.stat().st_size):>9}")

    def _open_selected(self, _e):
        sel = self.listbox.curselection()
        if sel:
            self._open_path(self.files[sel[0]])

    def _open_folder(self):
        REC_DIR.mkdir(exist_ok=True)
        self._open_path(REC_DIR)

    @staticmethod
    def _open_path(p):
        if os.name == "nt":
            os.startfile(p)
        else:
            subprocess.Popen(["xdg-open", str(p)])

    # ---------- shutdown
    def on_close(self):
        self.closing = True
        if self.rec is not None:
            self.toggle()  # finalize, then _finished() shuts down
        elif self.finishing is None:
            self._shutdown()

    def _shutdown(self):
        if self.cam:
            self.cam.release()
        if self.mic:
            self.mic.close()
        self.root.destroy()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
