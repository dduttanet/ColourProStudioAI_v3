"""
Colour Pro Studio AI  v3.0
Developed by Ardhingini Photography & co

Features
  - Auto color correction (white balance, contrast, brightness, saturation)
  - Portrait mode: face detection + skin-tone aware exposure and color
  - Manual sliders and a before/after slider preview
  - Manual mode (single photo) and Batch mode (folder -> "cc" subfolder, JPG)
  - Drag & drop (photos or folders) and RAW file support
  - Resize on export, text/logo watermark, JPG quality

Install:  pip install pillow numpy "opencv-python-headless<5" rawpy tkinterdnd2
Run:      python colour_pro_studio_ai.py
"""

import io
import os
import queue
import subprocess
import sys
import tempfile
import threading
import traceback
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import numpy as np
from PIL import Image, ImageCms, ImageDraw, ImageFont, ImageOps, ImageTk

try:
    import cv2
except Exception:
    cv2 = None
try:
    import rawpy
except Exception:
    rawpy = None
try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
except Exception:
    DND_FILES = TkinterDnD = None

APP_NAME = "Colour Pro Studio AI"
APP_VERSION = "3.0"
COMPANY = "Ardhingini Photography & co"
OUTPUT_FOLDER_NAME = "cc"
PREVIEW_EDGE = 1400
STD_EXT = (".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".webp")
RAW_EXT = (".cr2", ".cr3", ".nef", ".nrw", ".arw", ".dng", ".raf", ".orf",
           ".rw2", ".pef", ".srw")
SUPPORTED_EXT = STD_EXT + RAW_EXT
CASCADE_NAME = "haarcascade_frontalface_alt2.xml"
EDGE_CHOICES = ["Original size", "4000 px", "3000 px", "2048 px", "1600 px", "1080 px"]
POSITIONS = ["Bottom right", "Bottom left", "Top right", "Top left", "Center"]
NEUTRAL_ADJ = {"strength": 100, "brightness": 0, "contrast": 0,
               "saturation": 0, "warmth": 0}

if sys.platform.startswith("win"):
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------
def resource_path(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def is_image(path):
    return path.lower().endswith(SUPPORTED_EXT)


def list_images(folder):
    return [os.path.join(folder, f) for f in sorted(os.listdir(folder), key=str.lower)
            if is_image(f) and os.path.isfile(os.path.join(folder, f))]


def unique_path(path):
    base, ext = os.path.splitext(path)
    n = 1
    while os.path.exists(path):
        path = f"{base}_{n}{ext}"
        n += 1
    return path


def log_error(text):
    try:
        folder = os.path.join(os.environ.get("LOCALAPPDATA", tempfile.gettempdir()),
                              "ColourProStudioAI")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "error.log")
        with open(path, "a", encoding="utf-8") as f:
            f.write(text + "\n" + "-" * 60 + "\n")
        return path
    except Exception:
        return ""


# ----------------------------------------------------------------------
# Loading
# ----------------------------------------------------------------------
def load_image(path):
    """Return (RGB PIL image, exif or None). Supports normal and RAW files."""
    if path.lower().endswith(RAW_EXT):
        if rawpy is None:
            raise RuntimeError("RAW support is not available in this build.")
        with rawpy.imread(path) as raw:
            rgb = raw.postprocess(use_camera_wb=True, output_bps=8)
        return Image.fromarray(rgb), None

    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        exif = im.getexif()
        icc = im.info.get("icc_profile")
        im = im.convert("RGB")
    if icc:
        try:
            src = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            if "srgb" not in ImageCms.getProfileDescription(src).lower():
                dst = ImageCms.createProfile("sRGB")
                im = ImageCms.profileToProfile(im, src, dst, outputMode="RGB")
        except Exception:
            pass
    return im, (exif if len(exif) else None)


# ----------------------------------------------------------------------
# Face detection (portrait mode)
# ----------------------------------------------------------------------
_cascade = None
_cascade_lock = threading.Lock()


def get_cascade():
    global _cascade
    if cv2 is None:
        return None
    if _cascade is None:
        candidates = [resource_path(CASCADE_NAME)]
        data = getattr(cv2, "data", None)
        if data is not None:
            candidates.append(os.path.join(data.haarcascades, CASCADE_NAME))
        for p in candidates:
            if os.path.isfile(p):
                c = cv2.CascadeClassifier(p)
                if not c.empty():
                    _cascade = c
                    break
    return _cascade


def detect_faces(img):
    casc = get_cascade()
    if casc is None:
        return []
    gray = np.array(img.convert("L"))
    min_size = max(32, int(img.width * 0.035))
    with _cascade_lock:
        faces = casc.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5,
                                      minSize=(min_size, min_size))
    return [tuple(int(v) for v in f) for f in faces]


def skin_stats(a, boxes):
    """Mean (luma, cb, cr) of skin pixels inside the face boxes, or None."""
    pix = []
    for x, y, w, h in boxes:
        x0, x1 = int(x + 0.2 * w), int(x + 0.8 * w)
        y0, y1 = int(y + 0.3 * h), int(y + 0.85 * h)
        part = a[y0:y1, x0:x1].reshape(-1, 3)
        if len(part):
            pix.append(part)
    if not pix:
        return None
    p = np.concatenate(pix)
    luma = p @ np.array([0.299, 0.587, 0.114], np.float32)
    cb = 255.0 * (p @ np.array([-0.168736, -0.331264, 0.5], np.float32))
    cr = 255.0 * (p @ np.array([0.5, -0.418688, -0.081312], np.float32))
    m = ((cr >= 7) & (cr <= 47) & (cb >= -43) & (cb <= -1)
         & (luma > 0.12) & (luma < 0.95))
    if m.sum() < 40:
        return None
    return float(luma[m].mean()), float(cb[m].mean()), float(cr[m].mean())


# ----------------------------------------------------------------------
# Color correction
# ----------------------------------------------------------------------
LUM = np.array([0.299, 0.587, 0.114], np.float32)


def _skin_angle(cb, cr):
    return float(np.degrees(np.arctan2(cr, cb)) % 360.0)


def analyze(img, portrait=True):
    """Look at the photo and work out the auto correction settings."""
    a0 = np.asarray(img.convert("RGB"), dtype=np.float32) / 255.0
    boxes = detect_faces(img) if portrait else []

    # How much white balance to apply. Gray-world is fooled by big areas of one
    # colour (e.g. an orange jacket), so it is only applied partially. If the
    # faces already look natural, it is applied even less.
    wb_exp = 0.75
    pre = skin_stats(a0, boxes) if boxes else None
    if pre and 112.0 <= _skin_angle(pre[1], pre[2]) <= 138.0:
        wb_exp = 0.30

    lum = a0.mean(axis=2)
    mask = (lum > 0.08) & (lum < 0.92)
    sel = a0[mask] if mask.sum() > 100 else a0.reshape(-1, 3)
    means = sel.mean(axis=0)
    gains = np.clip(means.mean() / np.maximum(means, 1e-6), 0.75, 1.35)
    gains = (gains ** wb_exp).astype(np.float32)
    a = np.clip(a0 * gains, 0.0, 1.0)

    # contrast stretch (same range for all channels)
    lum = a.mean(axis=2)
    lo, hi = np.percentile(lum, (0.5, 99.5))
    lo, hi = min(float(lo), 0.30), max(float(hi), 0.70)
    a = np.clip((a - lo) / (hi - lo), 0.0, 1.0)

    # brightness: global mean by default
    mean_lum = float(np.clip(a.mean(), 0.05, 0.95))
    gamma = float(np.clip(np.log(0.45) / np.log(mean_lum), 0.6, 1.6))

    rot, faces = 0.0, 0
    stats = skin_stats(a, boxes) if boxes else None
    if stats:
        faces = len(boxes)
        luma, cb, cr = stats
        # exposure: keep faces in a natural range
        target = float(np.clip(luma, 0.40, 0.70))
        gamma = float(np.clip(np.log(target) / np.log(max(luma, 0.05)), 0.7, 1.4))
        # skin hue: move gently towards the vectorscope skin line (123 deg)
        delta = 123.0 - _skin_angle(cb, cr)
        if abs(delta) >= 6.0:
            rot = float(np.clip(delta, -10.0, 10.0) * 0.6)

    return {"gains": gains, "lo": lo, "hi": hi, "gamma": gamma,
            "rot": rot, "sat": 1.08, "faces": faces}


def _saturate(a, k):
    y = (a @ LUM)[..., None]
    return np.clip(y + (a - y) * k, 0.0, 1.0)


def _rotate_chroma(a, deg):
    t = np.deg2rad(deg)
    c, s = np.float32(np.cos(t)), np.float32(np.sin(t))
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    y = 0.299 * r + 0.587 * g + 0.114 * b
    cb = -0.168736 * r - 0.331264 * g + 0.5 * b
    cr = 0.5 * r - 0.418688 * g - 0.081312 * b
    cb2, cr2 = cb * c - cr * s, cb * s + cr * c
    r2 = y + 1.402 * cr2
    b2 = y + 1.772 * cb2
    g2 = (y - 0.299 * r2 - 0.114 * b2) / 0.587
    return np.clip(np.stack([r2, g2, b2], axis=-1), 0.0, 1.0)


def _auto_chunk(a, p):
    a = np.clip(a * p["gains"], 0.0, 1.0)
    a = np.clip((a - p["lo"]) / (p["hi"] - p["lo"]), 0.0, 1.0)
    a = np.power(a, np.float32(p["gamma"]))
    if abs(p["rot"]) > 0.01:
        a = _rotate_chroma(a, p["rot"])
    return _saturate(a, p["sat"])


def _manual_chunk(a, adj):
    if adj["warmth"]:
        w = adj["warmth"] / 100.0 * 0.15
        a = a * np.array([1 + w, 1.0, 1 - w], np.float32)
    if adj["brightness"]:
        a = np.power(np.clip(a, 0.0, 1.0), np.float32(2.0 ** (-adj["brightness"] / 100.0)))
    if adj["contrast"]:
        a = (a - 0.5) * (1 + adj["contrast"] / 100.0) + 0.5
    if adj["saturation"]:
        a = _saturate(np.clip(a, 0.0, 1.0), 1 + adj["saturation"] / 100.0)
    return np.clip(a, 0.0, 1.0)


def render(img, auto, adj):
    """Apply auto correction + manual adjustments. Works in strips to save memory."""
    src = np.asarray(img.convert("RGB"))
    out = np.empty_like(src)
    k = adj["strength"] / 100.0
    step = 512
    for y0 in range(0, src.shape[0], step):
        a0 = src[y0:y0 + step].astype(np.float32) / 255.0
        a = _auto_chunk(a0, auto)
        if k < 0.999:
            a = a0 * (1 - k) + a * k
        a = _manual_chunk(a, adj)
        out[y0:y0 + step] = (a * 255.0 + 0.5).astype(np.uint8)
    return Image.fromarray(out)


# ----------------------------------------------------------------------
# Resize, watermark, save
# ----------------------------------------------------------------------
def resize_long_edge(img, edge):
    if not edge:
        return img
    w, h = img.size
    m = max(w, h)
    if m <= edge:
        return img
    s = edge / m
    return img.resize((max(1, round(w * s)), max(1, round(h * s))), Image.LANCZOS)


def _load_font(size):
    for name in ("segoeuib.ttf", "arialbd.ttf", "arial.ttf",
                 "DejaVuSans-Bold.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size)
    except Exception:
        return ImageFont.load_default()


def _text_layer(text, target_w):
    font = _load_font(100)
    bb = font.getbbox(text)
    size = max(8, int(100 * target_w / max(bb[2] - bb[0], 1)))
    font = _load_font(size)
    bb = font.getbbox(text)
    tw, th = bb[2] - bb[0], bb[3] - bb[1]
    off = max(1, size // 22)
    layer = Image.new("RGBA", (tw + off + 4, th + off + 4), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    d.text((2 - bb[0] + off, 2 - bb[1] + off), text, font=font, fill=(0, 0, 0, 170))
    d.text((2 - bb[0], 2 - bb[1]), text, font=font, fill=(255, 255, 255, 255))
    return layer


def add_watermark(img, wm):
    if not wm or not wm["enabled"]:
        return img
    W, H = img.size
    target_w = max(24, int(W * wm["size"] / 100.0))
    if wm["kind"] == "logo":
        if wm["logo"] is None:
            return img
        lg = wm["logo"].convert("RGBA")
        lg = lg.resize((target_w, max(1, int(lg.height * target_w / lg.width))), Image.LANCZOS)
    else:
        text = wm["text"].strip()
        if not text:
            return img
        lg = _text_layer(text, target_w)
    if lg.height > H * 0.5:
        s = H * 0.5 / lg.height
        lg = lg.resize((max(1, int(lg.width * s)), max(1, int(lg.height * s))), Image.LANCZOS)
    alpha = lg.getchannel("A").point(lambda v: int(v * wm["opacity"] / 100.0))
    lg.putalpha(alpha)

    m = int(W * 0.02)
    lw, lh = lg.size
    pos = wm["pos"]
    x = m if "left" in pos else (W - lw - m if "right" in pos else (W - lw) // 2)
    y = m if "Top" in pos else (H - lh - m if "Bottom" in pos else (H - lh) // 2)
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    layer.paste(lg, (max(0, x), max(0, y)))
    return Image.alpha_composite(img.convert("RGBA"), layer).convert("RGB")


def save_jpg(img, path, quality, exif=None):
    kw = {"quality": int(quality), "optimize": True}
    if int(quality) >= 95:
        kw["subsampling"] = 0
    try:
        if exif is not None:
            img.save(path, "JPEG", exif=exif, **kw)
            return
    except Exception:
        pass
    img.save(path, "JPEG", **kw)


def export_image(full, auto, adj, export, exif, out_path):
    img = resize_long_edge(full, export["edge"])
    img = render(img, auto, adj)
    img = add_watermark(img, export["wm"])
    save_jpg(img, out_path, export["quality"], exif)


def process_file(path, out_dir, adj, export, portrait):
    full, exif = load_image(path)
    small = full.copy()
    small.thumbnail((PREVIEW_EDGE, PREVIEW_EDGE), Image.LANCZOS)
    auto = analyze(small, portrait)
    name = os.path.splitext(os.path.basename(path))[0] + ".jpg"
    out_path = unique_path(os.path.join(out_dir, name))
    export_image(full, auto, adj, export, exif, out_path)
    return out_path


# ----------------------------------------------------------------------
# Before / after canvas
# ----------------------------------------------------------------------
class CompareCanvas(tk.Canvas):
    HINT = "Drag & drop a photo or folder here\nor click the Open button"

    def __init__(self, master):
        super().__init__(master, bg="#1b1b1f", highlightthickness=0,
                         cursor="sb_h_double_arrow")
        self.before = None
        self.after_img = None
        self.split = 0.5
        self.x0 = self.y0 = 0
        self.dw = 1
        self._rb = self._ra = self._tk = None
        self.bind("<Configure>", lambda e: self.redraw())
        self.bind("<Button-1>", self._drag)
        self.bind("<B1-Motion>", self._drag)

    def set_before(self, img):
        self.before = img
        self._rb = self._ra = None
        self.redraw()

    def set_after(self, img):
        self.after_img = img
        self._ra = None
        self.redraw()

    def _label(self, x, y, text, anchor):
        self.create_text(x + 1, y + 1, text=text, fill="black", anchor=anchor,
                         font=("Segoe UI", 10, "bold"))
        self.create_text(x, y, text=text, fill="white", anchor=anchor,
                         font=("Segoe UI", 10, "bold"))

    def redraw(self):
        self.delete("all")
        cw, ch = self.winfo_width(), self.winfo_height()
        if self.before is None or cw < 40 or ch < 40:
            self.create_text(cw // 2, ch // 2, text=self.HINT, fill="#9a9aa5",
                             font=("Segoe UI", 13), justify="center")
            return
        iw, ih = self.before.size
        s = min((cw - 16) / iw, (ch - 16) / ih)
        dw, dh = max(1, int(iw * s)), max(1, int(ih * s))
        if self._rb is None or self._rb.size != (dw, dh):
            self._rb = self.before.resize((dw, dh), Image.BILINEAR)
            self._ra = None
        if self._ra is None or self._ra.size != (dw, dh):
            self._ra = (self.after_img or self.before).resize((dw, dh), Image.BILINEAR)
        self.x0, self.y0, self.dw = (cw - dw) // 2, (ch - dh) // 2, dw
        cut = int(dw * self.split)
        comp = self._ra.copy()
        if cut > 0:
            comp.paste(self._rb.crop((0, 0, cut, dh)), (0, 0))
        self._tk = ImageTk.PhotoImage(comp)
        self.create_image(self.x0, self.y0, anchor="nw", image=self._tk)
        x, cy = self.x0 + cut, self.y0 + dh // 2
        self.create_line(x, self.y0, x, self.y0 + dh, fill="white", width=2)
        self.create_oval(x - 14, cy - 14, x + 14, cy + 14, fill="white", outline="#555")
        self.create_text(x, cy, text="<>", fill="#222", font=("Segoe UI", 9, "bold"))
        if cut > 70:
            self._label(self.x0 + 8, self.y0 + 8, "BEFORE", "nw")
        if dw - cut > 70:
            self._label(self.x0 + dw - 8, self.y0 + 8, "AFTER", "ne")

    def _drag(self, e):
        if self.before is None:
            return
        self.split = min(1.0, max(0.0, (e.x - self.x0) / float(self.dw)))
        self.redraw()


# ----------------------------------------------------------------------
# Application
# ----------------------------------------------------------------------
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} v{APP_VERSION} - {COMPANY}")
        try:
            self.iconbitmap(resource_path("icon.ico"))
        except Exception:
            pass
        self.geometry("1180x760")
        self.minsize(1020, 680)

        self.dnd_ok = False
        if TkinterDnD is not None:
            try:
                TkinterDnD._require(self)
                self.dnd_ok = True
            except Exception:
                pass

        self.mode = tk.StringVar(value="manual")
        self.status = tk.StringVar(value="Ready")
        self.faces_info = tk.StringVar(value="")
        self.v_strength = tk.DoubleVar(value=100)
        self.v_bright = tk.DoubleVar(value=0)
        self.v_contrast = tk.DoubleVar(value=0)
        self.v_sat = tk.DoubleVar(value=0)
        self.v_warmth = tk.DoubleVar(value=0)
        self.portrait = tk.BooleanVar(value=True)
        self.v_edge = tk.StringVar(value=EDGE_CHOICES[0])
        self.v_quality = tk.IntVar(value=95)
        self.wm_on = tk.BooleanVar(value=False)
        self.wm_kind = tk.StringVar(value="text")
        self.wm_text = tk.StringVar(value=COMPANY)
        self.wm_pos = tk.StringVar(value=POSITIONS[0])
        self.wm_size = tk.DoubleVar(value=18)
        self.wm_opacity = tk.DoubleVar(value=60)
        self.logo_name = tk.StringVar(value="No logo selected")
        self.logo_img = None

        self.path = self.full = self.small = self.auto = self.exif = None
        self.last_out = None
        self.busy = False
        self._job = None
        self._labels = []
        self.manual_scales = []
        self._q = None

        self._build_ui()
        for v in (self.wm_on, self.wm_kind, self.wm_text, self.wm_pos):
            v.trace_add("write", lambda *a: self._schedule_preview())
        self._set_mode()
        if self.dnd_ok:
            self.update_idletasks()
            self._register_drop(self)
        else:
            self.status.set("Ready (drag & drop not available - use the Open button)")

    # ---------------- UI ----------------
    def _slider(self, parent, text, var, lo, hi, fmt="{:+.0f}"):
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=2)
        ttk.Label(row, text=text, width=13).pack(side="left")
        val = ttk.Label(row, width=6, anchor="e")
        val.pack(side="right")
        sc = ttk.Scale(row, from_=lo, to=hi, variable=var,
                       command=lambda v: (val.config(text=fmt.format(float(v))),
                                          self._schedule_preview()))
        sc.pack(side="left", fill="x", expand=True)
        self._labels.append((var, val, fmt))
        val.config(text=fmt.format(var.get()))
        return sc

    def _refresh_labels(self):
        for var, lbl, fmt in self._labels:
            lbl.config(text=fmt.format(var.get()))

    def _build_ui(self):
        top = ttk.Frame(self, padding=(10, 8))
        top.pack(fill="x")
        ttk.Label(top, text="Mode:").pack(side="left")
        ttk.Radiobutton(top, text="Manual (single photo)", variable=self.mode,
                        value="manual", command=self._set_mode).pack(side="left", padx=8)
        ttk.Radiobutton(top, text="Batch (folder)", variable=self.mode,
                        value="batch", command=self._set_mode).pack(side="left", padx=8)
        ttk.Button(top, text="Open Output Folder", command=self._open_out).pack(side="right")
        self.save_btn = ttk.Button(top, text="Save JPG", command=self._save, state="disabled")
        self.save_btn.pack(side="right", padx=6)
        self.open_btn = ttk.Button(top, text="Open Photo", command=self._on_open)
        self.open_btn.pack(side="right")

        bottom = ttk.Frame(self, padding=(10, 6))
        bottom.pack(side="bottom", fill="x")
        self.progress = ttk.Progressbar(bottom, mode="determinate")
        self.progress.pack(fill="x")
        ttk.Label(bottom, textvariable=self.status).pack(anchor="w", pady=(4, 0))
        ttk.Label(bottom, text=f"{APP_NAME} v{APP_VERSION}  |  Developed by {COMPANY}",
                  foreground="#777777").pack(anchor="e")

        body = ttk.Frame(self, padding=(10, 0))
        body.pack(fill="both", expand=True)
        right = ttk.Frame(body, width=330)
        right.pack(side="right", fill="y", padx=(10, 0))
        right.pack_propagate(False)
        left = ttk.Frame(body)
        left.pack(side="left", fill="both", expand=True)
        self.canvas = CompareCanvas(left)
        self.canvas.pack(fill="both", expand=True)
        self.log = tk.Listbox(left, activestyle="none")

        nb = ttk.Notebook(right)
        nb.pack(fill="both", expand=True)

        # --- Adjust tab
        t1 = ttk.Frame(nb, padding=10)
        nb.add(t1, text="Adjust")
        g = ttk.LabelFrame(t1, text="Auto correction", padding=8)
        g.pack(fill="x")
        self._slider(g, "Auto strength", self.v_strength, 0, 100, "{:.0f}%")
        self.portrait_cb = ttk.Checkbutton(g, text="Portrait mode (face & skin tone)",
                                           variable=self.portrait, command=self._on_portrait)
        self.portrait_cb.pack(anchor="w", pady=(6, 0))
        ttk.Label(g, textvariable=self.faces_info, foreground="#777777").pack(anchor="w")
        if get_cascade() is None:
            self.portrait.set(False)
            self.portrait_cb.state(["disabled"])
            self.faces_info.set("Portrait mode is not available in this build.")
        m = ttk.LabelFrame(t1, text="Manual adjustments (single photo)", padding=8)
        m.pack(fill="x", pady=(10, 0))
        self.manual_scales = [
            self._slider(m, "Brightness", self.v_bright, -100, 100),
            self._slider(m, "Contrast", self.v_contrast, -100, 100),
            self._slider(m, "Saturation", self.v_sat, -100, 100),
            self._slider(m, "Warmth", self.v_warmth, -100, 100),
        ]
        ttk.Button(m, text="Reset adjustments", command=self._reset_adj).pack(anchor="e", pady=(6, 0))
        self.batch_note = ttk.Label(t1, foreground="#777777", wraplength=290,
                                    text="Batch mode uses Auto correction and the Export "
                                         "settings only. Manual sliders are for single photos.")

        # --- Export tab
        t2 = ttk.Frame(nb, padding=10)
        nb.add(t2, text="Export")
        r = ttk.LabelFrame(t2, text="Size & quality", padding=8)
        r.pack(fill="x")
        row = ttk.Frame(r)
        row.pack(fill="x", pady=2)
        ttk.Label(row, text="Resize (long edge)", width=17).pack(side="left")
        ttk.Combobox(row, textvariable=self.v_edge, values=EDGE_CHOICES, state="readonly",
                     width=14).pack(side="left")
        row = ttk.Frame(r)
        row.pack(fill="x", pady=2)
        ttk.Label(row, text="JPG quality", width=17).pack(side="left")
        ttk.Spinbox(row, from_=60, to=100, textvariable=self.v_quality, width=6).pack(side="left")

        w = ttk.LabelFrame(t2, text="Watermark", padding=8)
        w.pack(fill="x", pady=(10, 0))
        ttk.Checkbutton(w, text="Add watermark", variable=self.wm_on).pack(anchor="w")
        row = ttk.Frame(w)
        row.pack(fill="x", pady=2)
        ttk.Radiobutton(row, text="Text", variable=self.wm_kind, value="text").pack(side="left")
        ttk.Radiobutton(row, text="Logo", variable=self.wm_kind, value="logo").pack(side="left", padx=10)
        ttk.Entry(w, textvariable=self.wm_text).pack(fill="x", pady=2)
        row = ttk.Frame(w)
        row.pack(fill="x", pady=2)
        ttk.Button(row, text="Choose logo...", command=self._choose_logo).pack(side="left")
        ttk.Label(row, textvariable=self.logo_name, foreground="#777777").pack(side="left", padx=6)
        row = ttk.Frame(w)
        row.pack(fill="x", pady=2)
        ttk.Label(row, text="Position", width=13).pack(side="left")
        cb = ttk.Combobox(row, textvariable=self.wm_pos, values=POSITIONS, state="readonly", width=14)
        cb.pack(side="left")
        self._slider(w, "Size (% width)", self.wm_size, 5, 40, "{:.0f}")
        self._slider(w, "Opacity", self.wm_opacity, 10, 100, "{:.0f}%")

    # ---------------- drag & drop ----------------
    def _register_drop(self, widget):
        try:
            widget.drop_target_register(DND_FILES)
            widget.dnd_bind("<<Drop>>", self._on_drop)
        except Exception:
            pass
        for child in widget.winfo_children():
            self._register_drop(child)

    def _on_drop(self, event):
        if self.busy:
            return
        paths = list(self.tk.splitlist(event.data))
        dirs = [p for p in paths if os.path.isdir(p)]
        files = [p for p in paths if os.path.isfile(p) and is_image(p)]
        if dirs:
            folder = dirs[0]
            files = list_images(folder)
            if not files:
                self.status.set("No supported photos in the dropped folder.")
                return
            self.mode.set("batch")
            self._set_mode()
            self._run_batch(files, os.path.join(folder, OUTPUT_FOLDER_NAME))
        elif len(files) == 1:
            self.mode.set("manual")
            self._set_mode()
            self._load(files[0])
        elif len(files) > 1:
            self.mode.set("batch")
            self._set_mode()
            self._run_batch(files, os.path.join(os.path.dirname(files[0]), OUTPUT_FOLDER_NAME))
        else:
            self.status.set("No supported photo found in what was dropped.")

    # ---------------- mode ----------------
    def _set_mode(self):
        manual = self.mode.get() == "manual"
        if manual:
            self.log.pack_forget()
            self.canvas.pack(fill="both", expand=True)
            self.open_btn.config(text="Open Photo")
            self.save_btn.config(state="normal" if self.full is not None else "disabled")
            self.batch_note.pack_forget()
            for sc in self.manual_scales:
                sc.state(["!disabled"])
        else:
            self.canvas.pack_forget()
            self.log.pack(fill="both", expand=True)
            self.open_btn.config(text="Select Folder")
            self.save_btn.config(state="disabled")
            self.batch_note.pack(anchor="w", pady=(10, 0))
            for sc in self.manual_scales:
                sc.state(["disabled"])
        self.progress.config(value=0)

    # ---------------- settings ----------------
    def _get_adj(self, batch=False):
        adj = dict(NEUTRAL_ADJ)
        adj["strength"] = int(round(self.v_strength.get()))
        if not batch:
            adj["brightness"] = int(round(self.v_bright.get()))
            adj["contrast"] = int(round(self.v_contrast.get()))
            adj["saturation"] = int(round(self.v_sat.get()))
            adj["warmth"] = int(round(self.v_warmth.get()))
        return adj

    def _get_wm(self):
        return {"enabled": self.wm_on.get(), "kind": self.wm_kind.get(),
                "text": self.wm_text.get(), "logo": self.logo_img,
                "pos": self.wm_pos.get(), "size": self.wm_size.get(),
                "opacity": self.wm_opacity.get()}

    def _get_export(self):
        txt = self.v_edge.get()
        edge = 0 if txt.startswith("Original") else int(txt.split()[0])
        try:
            q = int(self.v_quality.get())
        except Exception:
            q = 95
        return {"edge": edge, "quality": min(100, max(60, q)), "wm": self._get_wm()}

    def _reset_adj(self):
        for v in (self.v_bright, self.v_contrast, self.v_sat, self.v_warmth):
            v.set(0)
        self._refresh_labels()
        self._schedule_preview()

    def _choose_logo(self):
        path = filedialog.askopenfilename(
            title="Select logo", filetypes=[("Images", "*.png *.jpg *.jpeg *.webp"),
                                            ("All files", "*.*")])
        if not path:
            return
        try:
            with Image.open(path) as im:
                self.logo_img = im.convert("RGBA")
            self.logo_name.set(os.path.basename(path))
            self.wm_kind.set("logo")
            self.wm_on.set(True)
        except Exception as e:
            messagebox.showerror("Logo", str(e))

    def _on_portrait(self):
        if self.small is not None:
            self._analyze()
            self._schedule_preview()

    # ---------------- manual mode ----------------
    def _on_open(self):
        if self.busy:
            return
        if self.mode.get() == "manual":
            patterns = " ".join("*" + e for e in SUPPORTED_EXT)
            path = filedialog.askopenfilename(
                title="Select a photo",
                filetypes=[("Photos", patterns), ("All files", "*.*")])
            if path:
                self._load(path)
        else:
            folder = filedialog.askdirectory(title="Select a folder")
            if not folder:
                return
            files = list_images(folder)
            if not files:
                messagebox.showinfo("No photos", "No supported photos found in this folder.")
                return
            self._run_batch(files, os.path.join(folder, OUTPUT_FOLDER_NAME))

    def _analyze(self):
        self.auto = analyze(self.small, self.portrait.get())
        if self.portrait.get():
            n = self.auto["faces"]
            self.faces_info.set(f"{n} face(s) found - portrait correction on" if n
                                else "No face found - normal auto correction")
        elif get_cascade() is not None:
            self.faces_info.set("")

    def _load(self, path):
        self.config(cursor="watch")
        self.status.set("Loading...")
        self.update_idletasks()
        try:
            full, exif = load_image(path)
            small = full.copy()
            small.thumbnail((PREVIEW_EDGE, PREVIEW_EDGE), Image.LANCZOS)
            self.path, self.full, self.exif, self.small = path, full, exif, small
            self._analyze()
            self.canvas.set_before(small)
            self._update_preview()
            self.save_btn.config(state="normal")
            self.status.set(f"{os.path.basename(path)}  -  {full.width} x {full.height}px.  "
                            "Adjust if you like, then click Save JPG.")
        except Exception as e:
            log_error(traceback.format_exc())
            messagebox.showerror("Error", f"Could not open this photo.\n\n{e}")
            self.status.set("Error")
        finally:
            self.config(cursor="")

    def _schedule_preview(self):
        if self._job is not None:
            self.after_cancel(self._job)
        self._job = self.after(100, self._update_preview)

    def _update_preview(self):
        self._job = None
        if self.small is None or self.auto is None:
            return
        img = render(self.small, self.auto, self._get_adj())
        self.canvas.set_after(add_watermark(img, self._get_wm()))

    def _save(self):
        if self.full is None:
            return
        self.config(cursor="watch")
        self.status.set("Saving...")
        self.update_idletasks()
        try:
            out_dir = os.path.join(os.path.dirname(self.path), OUTPUT_FOLDER_NAME)
            os.makedirs(out_dir, exist_ok=True)
            name = os.path.splitext(os.path.basename(self.path))[0] + ".jpg"
            out_path = unique_path(os.path.join(out_dir, name))
            export_image(self.full, self.auto, self._get_adj(), self._get_export(),
                         self.exif, out_path)
            self.last_out = out_dir
            self.progress.config(value=self.progress["maximum"])
            self.status.set(f"Saved: {out_path}")
        except Exception as e:
            log_error(traceback.format_exc())
            messagebox.showerror("Error", str(e))
            self.status.set("Error")
        finally:
            self.config(cursor="")

    # ---------------- batch mode ----------------
    def _run_batch(self, files, out_dir):
        os.makedirs(out_dir, exist_ok=True)
        self.last_out = out_dir
        self.busy = True
        self.open_btn.config(state="disabled")
        self.log.delete(0, "end")
        self.progress.config(maximum=len(files), value=0)
        self._q = queue.Queue()
        args = (files, out_dir, self._get_adj(batch=True), self._get_export(),
                self.portrait.get())
        threading.Thread(target=self._worker, args=args, daemon=True).start()
        self.after(100, self._poll)

    def _worker(self, files, out_dir, adj, export, portrait):
        ok = fail = 0
        total = len(files)
        for i, path in enumerate(files, 1):
            name = os.path.basename(path)
            try:
                process_file(path, out_dir, adj, export, portrait)
                ok += 1
                self._q.put(("item", i, total, f"OK    {name}"))
            except Exception as e:
                fail += 1
                log_error(f"{path}\n{traceback.format_exc()}")
                self._q.put(("item", i, total, f"FAIL  {name}: {e}"))
        self._q.put(("done", ok, fail, out_dir))

    def _poll(self):
        done = False
        try:
            while True:
                msg = self._q.get_nowait()
                if msg[0] == "item":
                    _, i, total, text = msg
                    self.progress.config(value=i)
                    self.log.insert("end", text)
                    self.log.see("end")
                    self.status.set(f"Processing {i}/{total}")
                else:
                    _, ok, fail, out_dir = msg
                    self.status.set(f"Done. {ok} saved, {fail} failed. Output: {out_dir}")
                    messagebox.showinfo("Done", f"{ok} photo(s) saved in:\n{out_dir}"
                                        + (f"\n{fail} failed." if fail else ""))
                    done = True
        except queue.Empty:
            pass
        if done:
            self.busy = False
            self.open_btn.config(state="normal")
        else:
            self.after(100, self._poll)

    # ---------------- misc ----------------
    def _open_out(self):
        d = self.last_out
        if not d or not os.path.isdir(d):
            self.status.set("Nothing saved yet.")
            return
        try:
            if sys.platform.startswith("win"):
                os.startfile(d)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", d])
            else:
                subprocess.Popen(["xdg-open", d])
        except Exception:
            pass

    def report_callback_exception(self, exc, val, tb):
        path = log_error("".join(traceback.format_exception(exc, val, tb)))
        self.status.set(f"Error: {val}  (details: {path})")


# ----------------------------------------------------------------------
# Self test (used by the build pipeline: ColourProStudioAI.exe --selftest)
# ----------------------------------------------------------------------
def selftest():
    lines, ok = [], True
    try:
        rng = np.random.default_rng(1)
        arr = (rng.random((300, 400, 3)) * 200 + 20).astype(np.uint8)
        img = Image.fromarray(arr)
        auto = analyze(img, True)
        wm = {"enabled": True, "kind": "text", "text": COMPANY, "logo": None,
              "pos": "Bottom right", "size": 20, "opacity": 60}
        out = tempfile.mkdtemp()
        export = {"edge": 200, "quality": 90, "wm": wm}
        dst = os.path.join(out, "t.jpg")
        export_image(img, auto, dict(NEUTRAL_ADJ, contrast=10), export, None, dst)
        assert os.path.getsize(dst) > 0
        lines.append("core pipeline: OK")
    except Exception:
        ok = False
        lines.append("core pipeline: FAILED\n" + traceback.format_exc())
    lines.append("face cascade (portrait mode): " + ("OK" if get_cascade() is not None else "MISSING"))
    lines.append("RAW support (rawpy): " + ("OK" if rawpy is not None else "MISSING"))
    try:
        r = tk.Tk()
        r.withdraw()
        TkinterDnD._require(r)
        r.destroy()
        lines.append("drag & drop: OK")
    except Exception as e:
        lines.append(f"drag & drop: MISSING ({e})")
    try:
        with open("selftest_report.txt", "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception:
        pass
    return 0 if ok else 1


def main():
    if "--selftest" in sys.argv:
        sys.exit(selftest())
    try:
        App().mainloop()
    except Exception:
        path = log_error(traceback.format_exc())
        try:
            r = tk.Tk()
            r.withdraw()
            messagebox.showerror(APP_NAME, f"Unexpected error.\nDetails saved in:\n{path}")
            r.destroy()
        except Exception:
            pass


if __name__ == "__main__":
    main()
