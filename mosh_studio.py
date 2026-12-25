"""Mosh Studio — datamosh tool with a sector wheel, timeline and audio/VST databending.
Needs: Python 3.9+, ffmpeg + ffprobe in PATH, pip install numpy pedalboard dawdreamer
"""
import json, math, os, random, re, subprocess, sys, tempfile, threading
import tkinter as tk
from tkinter import filedialog, messagebox

import numpy as np

NOWIN = 0x08000000 if os.name == "nt" else 0
SR = 44100


# ---------------------------------------------------------------- ffmpeg helpers
def run(cmd):
    p = subprocess.run(cmd, capture_output=True, creationflags=NOWIN)
    if p.returncode:
        raise RuntimeError(p.stderr.decode(errors="ignore")[-800:])


def probe(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height,r_frame_rate,nb_frames,duration:format=duration", "-of", "json", path],
        capture_output=True, creationflags=NOWIN).stdout
    j = json.loads(out)
    s = j["streams"][0]
    n, d = s["r_frame_rate"].split("/")
    fps = float(n) / float(d)
    dur = float(s.get("duration") or j["format"]["duration"])
    if str(s.get("nb_frames", "")).isdigit() and int(s["nb_frames"]) > 0:
        dur = int(s["nb_frames"]) / fps
    return dict(w=int(s["width"]), h=int(s["height"]), fps=fps, dur=dur)


def ease_weights(n, fi, fo):
    """Per-frame strength 0..1 with smooth ease-in / ease-out (fi, fo = fractions of the region)."""
    k = np.arange(n, dtype=np.float32)
    sm = lambda t: np.clip(t, 0, 1) ** 2 * (3 - 2 * np.clip(t, 0, 1))
    w = np.ones(n, np.float32)
    if fi > 0:
        w = np.minimum(w, sm((k + 1) / max(1.0, fi * n)))
    if fo > 0:
        w = np.minimum(w, sm((n - k) / max(1.0, fo * n)))
    return w


def has_audio(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a", "-show_entries",
                          "stream=index", "-of", "csv=p=0", path],
                         capture_output=True, creationflags=NOWIN).stdout
    return bool(out.strip())


def finish(m4v, src, dst, fps, keep_audio):
    cmd = ["ffmpeg", "-y", "-r", f"{fps}", "-i", m4v]
    if keep_audio and has_audio(src):
        cmd += ["-i", src, "-map", "0:v", "-map", "1:a", "-c:a", "aac", "-shortest"]
    cmd += ["-c:v", "libx264", "-crf", "17", "-pix_fmt", "yuv420p", dst]
    run(cmd)


# ---------------------------------------------------------------- frame-level moshing
def to_frames(src, tmp, scenecuts):
    m4v = os.path.join(tmp, "src.m4v")
    cmd = ["ffmpeg", "-y", "-i", src, "-an", "-c:v", "mpeg4", "-q:v", "2", "-bf", "0", "-g", "9999"]
    if not scenecuts:
        cmd += ["-sc_threshold", "1000000000"]
    run(cmd + ["-f", "m4v", m4v])
    data = open(m4v, "rb").read()
    pos = [m.start() for m in re.finditer(b"\x00\x00\x01\xb6", data)]
    frames = [data[a:b] for a, b in zip(pos, pos[1:] + [len(data)])]
    return data[:pos[0]], frames


def kind(f):
    return "IPBS"[f[4] >> 6]


def mosh_frames(frames, a, b, mode, s, seed=1, fi=0.0, fo=0.0):
    """frames: list of bytes; region [a, b); s: strength 0..1. Returns (frames, keeps_length)."""
    rnd = random.Random(seed)
    head, mid, tail = frames[:a], frames[a:b], frames[b:]
    W = ease_weights(len(mid), fi, fo)
    if mode == "bloom":          # each P-frame repeated -> pixels keep flowing
        mid = [f for k, f in enumerate(mid) if kind(f) != "I"
               for _ in range(1 + round(s * 9 * W[k]) if kind(f) == "P" else 1)]
        return head + mid + tail, False
    if mode == "kill":           # drop keyframes: next scene moves the old picture
        keep = [f for f in mid if kind(f) != "I"]
        while len(keep) < len(mid):  # keep the length by holding the last P-frame
            keep.append(keep[-1] if keep else mid[0])
        return head + keep + tail, True
    if mode == "shuffle":        # P-frames swapped with neighbours
        mid = [f for f in mid if kind(f) != "I"] or mid
        rng = 1 + int(s * 20)
        for i in range(len(mid)):
            j = min(len(mid) - 1, i + rnd.randint(0, rng))
            if rnd.random() < (0.3 + 0.7 * s) * W[min(i, len(W) - 1)]:
                mid[i], mid[j] = mid[j], mid[i]
        return head + mid + tail, True
    if mode == "stutter":        # chunks replayed -> motion applied twice
        mid = [f for f in mid if kind(f) != "I"]
        size, out = 2 + int((1 - s) * 10), []
        for i in range(0, len(mid), size):
            ch = mid[i:i + size]
            out += ch * (1 + round((1 + s * 3) * W[min(i, len(W) - 1)]))
        return head + out + tail, False
    if mode == "glitch":         # random bytes inside frame payloads (hex-style, done safely)
        out = []
        for idx, f in enumerate(mid):
            fb = bytearray(f)
            n = int(len(fb) * 0.004 * (0.2 + s * 4) * W[idx])
            for _ in range(n):
                k = rnd.randint(12, len(fb) - 1) if len(fb) > 13 else 0
                if k:
                    fb[k] = rnd.randint(0, 255)
            out.append(bytes(fb))
        out = [f for f in out if kind(f) != "I"] + [f for f in out if kind(f) == "I"][:0]
        while len(out) < len(mid):
            out.append(out[-1])
        return head + out + tail, True
    raise ValueError(mode)


def render_frames(src, dst, t0, t1, mode, s, keep_audio, fi=0.0, fo=0.0):
    info = probe(src)
    with tempfile.TemporaryDirectory() as tmp:
        header, frames = to_frames(src, tmp, scenecuts=(mode == "kill"))
        a = max(1, int(t0 * info["fps"]))
        b = min(len(frames), max(a + 1, int(t1 * info["fps"])))
        frames, same_len = mosh_frames(frames, a, b, mode, s, fi=fi, fo=fo)
        out = os.path.join(tmp, "out.m4v")
        open(out, "wb").write(header + b"".join(frames))
        finish(out, src, dst, info["fps"], keep_audio and same_len)


# ---------------------------------------------------------------- video <-> sound
def raw_reader(src, w, h):
    return subprocess.Popen(["ffmpeg", "-v", "error", "-i", src, "-vf", f"scale={w}:{h}",
                             "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                            stdout=subprocess.PIPE, creationflags=NOWIN)


def raw_writer(dst, w, h, fps, ow, oh, src, keep_audio):
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}",
           "-r", f"{fps}", "-i", "-"]
    if keep_audio and has_audio(src):
        cmd += ["-i", src, "-map", "0:v", "-map", "1:a", "-c:a", "aac", "-shortest"]
    cmd += ["-vf", f"scale={ow}:{oh}:flags=neighbor", "-c:v", "libx264", "-crf", "17",
            "-pix_fmt", "yuv420p", dst]
    return subprocess.Popen(cmd, stdin=subprocess.PIPE, creationflags=NOWIN)


def small_size(info, width):
    w = min(width, info["w"]) // 2 * 2
    return w, int(info["h"] * w / info["w"]) // 2 * 2


def u8_to_f(b):
    return (np.frombuffer(b, np.uint8).astype(np.float32) / 127.5 - 1.0)[None, :]


def f_to_u8(x):
    return (np.clip((x[0] + 1.0) * 127.5, 0, 255)).astype(np.uint8).tobytes()


CHUNK = 8_000_000  # samples per pass: keeps 1080p in memory


def process_audio(x, board, host, reset=True):
    y = board(x, SR, reset=reset) if len(board) else x
    if host and host.plugs:
        y = host.run(y)
    return y


def render_databend(src, dst, t0, t1, board, host, width, keep_audio, progress=None, scan="rows", luma=False,
                    fi=0.0, fo=0.0):
    info = probe(src)
    w, h = small_size(info, width)
    fsz = w * h * 3
    rd = raw_reader(src, w, h)
    wr = raw_writer(dst, w, h, info["fps"], info["w"], info["h"], src, keep_audio)
    a, b = int(t0 * info["fps"]), int(t1 * info["fps"])
    i, region = 0, []
    while True:
        buf = rd.stdout.read(fsz)
        if len(buf) < fsz:
            break
        if a <= i < b:
            region.append(np.frombuffer(buf, np.uint8))
        else:
            if region and i >= b:
                flush(region, h, w, board, host, wr, scan, luma, progress, fi, fo); region = []
            wr.stdin.write(buf)
        i += 1
    if region:
        flush(region, h, w, board, host, wr, scan, luma, progress, fi, fo)
    wr.stdin.close(); wr.wait(); rd.wait()


def flush(region, h, w, board, host, wr, scan, luma, progress, fi=0.0, fo=0.0):
    """scan: rows | cols | time. luma: bend only brightness, keep the original colours."""
    if progress:
        progress(0.5)
    F = np.stack(region).astype(np.float32).reshape(-1, h, w, 3) / 127.5 - 1.0
    if luma:
        Y = F @ np.array([0.299, 0.587, 0.114], np.float32)
        chroma = F - Y[..., None]
        X = Y[..., None]
    else:
        X = F
    n, c = X.shape[0], X.shape[3]
    mean = X.mean(axis=(1, 2, 3), keepdims=True)
    std = X.std(axis=(1, 2, 3), keepdims=True)
    X = X - mean
    order = {"rows": (0, 1, 2, 3), "cols": (0, 2, 1, 3), "time": (1, 2, 3, 0)}[scan]
    T = np.ascontiguousarray(X.transpose(order))
    y = process_audio(T.reshape(1, -1), board, host)[0]
    if y.size < T.size:
        y = np.pad(y, (0, T.size - y.size))
    Y2 = y[:T.size].reshape(T.shape).transpose(np.argsort(order))
    Y2 = Y2 - Y2.mean(axis=(1, 2, 3), keepdims=True)
    Y2 = Y2 * (std / (Y2.std(axis=(1, 2, 3), keepdims=True) + 1e-6)) + mean
    Wt = ease_weights(n, fi, fo)[:, None, None, None]
    Y2 = (X + mean) * (1 - Wt) + Y2 * Wt
    out = Y2 + chroma if luma else Y2
    out = np.clip((out + 1.0) * 127.5, 0, 255).astype(np.uint8)
    for fr in out:
        wr.stdin.write(fr.tobytes())


# ---------------------------------------------------------------- old-Audacity raw databend
def _g711_tables():
    b = np.arange(256)
    u = ~b & 0xFF                                      # mu-law decode
    t = (((u & 0x0F) << 3) + 0x84) << ((u >> 4) & 7)
    ulaw_dec = np.where(u & 0x80, 0x84 - t, t - 0x84).astype(np.float32) / 32768
    a = b ^ 0x55                                       # A-law decode
    e, m = (a >> 4) & 7, a & 0x0F
    t = np.where(e == 0, (m << 4) + 8, ((m << 4) + 0x108) << np.maximum(e - 1, 0))
    alaw_dec = np.where(a & 0x80, t, -t).astype(np.float32) / 32768
    x = np.arange(-32768, 32768)                        # encoders as 65536-entry tables
    sign = np.where(x < 0, 0x80, 0)
    v = np.minimum(np.abs(x), 32635) + 0x84
    lut = np.array([0] + [int(math.log2(i)) for i in range(1, 256)])
    ex = lut[(v >> 7) & 0xFF]
    ulaw_enc = (~(sign | (ex << 4) | ((v >> (ex + 3)) & 0x0F)) & 0xFF).astype(np.uint8)
    pcm = x >> 3
    mask = np.where(pcm >= 0, 0xD5, 0x55)
    pcm = np.where(pcm >= 0, pcm, -pcm - 1)
    seg = np.searchsorted(np.array([0x1F, 0x3F, 0x7F, 0xFF, 0x1FF, 0x3FF, 0x7FF, 0xFFF]), pcm)
    av = np.where(seg >= 8, 0x7F, (np.minimum(seg, 7) << 4) |
                  np.where(seg < 2, (pcm >> 1) & 0xF, (pcm >> np.minimum(seg, 15)) & 0xF))
    alaw_enc = ((av ^ mask) & 0xFF).astype(np.uint8)
    u8_dec = (b.astype(np.float32) - 128) / 128
    u8_enc = np.clip((x >> 8) + 128, 0, 255).astype(np.uint8)
    return {"ulaw": (ulaw_dec, ulaw_enc), "alaw": (alaw_dec, alaw_enc), "u8": (u8_dec, u8_enc)}


G711 = _g711_tables()


def render_raw(src, dst, t0, t1, board, host, width, keep_audio, codec="ulaw", pixfmt="yuv420p", progress=None,
               fi=0.0, fo=0.0):
    """Exactly the old trick: video -> raw .yuv -> Import Raw (U-Law) -> effects -> Export RAW (U-Law) -> video."""
    info = probe(src)
    w, h = small_size(info, width)
    fsz = w * h * 3 // 2 if pixfmt == "yuv420p" else w * h * 3
    rd = subprocess.Popen(["ffmpeg", "-v", "error", "-i", src, "-vf", f"scale={w}:{h}", "-f", "rawvideo",
                           "-pix_fmt", pixfmt, "-"], stdout=subprocess.PIPE, creationflags=NOWIN)
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", pixfmt, "-s", f"{w}x{h}",
           "-r", f"{info['fps']}", "-i", "-"]
    if keep_audio and has_audio(src):
        cmd += ["-i", src, "-map", "0:v", "-map", "1:a", "-c:a", "aac", "-shortest"]
    cmd += ["-vf", f"scale={info['w']}:{info['h']}:flags=neighbor", "-c:v", "libx264", "-crf", "17",
            "-pix_fmt", "yuv420p", dst]
    wr = subprocess.Popen(cmd, stdin=subprocess.PIPE, creationflags=NOWIN)
    dec, enc = G711[codec]
    a, b = int(t0 * info["fps"]), int(t1 * info["fps"])
    i, region = 0, []

    def flush():
        raw = np.frombuffer(b"".join(region), np.uint8)
        W = ease_weights(len(region), fi, fo)
        for start in range(0, raw.size, CHUNK):
            if progress:
                progress(start / raw.size)
            part = raw[start:start + CHUNK]
            dry = dec[part]
            y = process_audio(dry[None, :], board, host, reset=(start == 0))[0][:part.size]
            if y.size < part.size:
                y = np.pad(y, (0, part.size - y.size))
            wk = W[(start + np.arange(part.size)) // fsz]
            y = dry + (y - dry) * wk
            q = np.clip(y * 32768, -32768, 32767).astype(np.int32) + 32768
            wr.stdin.write(enc[q].tobytes())

    while True:
        buf = rd.stdout.read(fsz)
        if len(buf) < fsz:
            break
        if a <= i < b:
            region.append(buf)
        else:
            if region and i >= b:
                flush(); region = []
            wr.stdin.write(buf)
        i += 1
    if region:
        flush()
    wr.stdin.close(); wr.wait(); rd.wait()


class PluginHost:
    """VST2 + VST3 through DawDreamer."""
    def __init__(self):
        import dawdreamer as daw
        self.engine = daw.RenderEngine(SR, 512)
        self.plugs, self.n = [], 0

    def add(self, path):
        self.n += 1
        p = self.engine.make_plugin_processor(f"p{self.n}", path)
        self.plugs.append(p)
        return p

    def run(self, y):
        n = y.shape[1]
        self.n += 1
        name = f"src{self.n}"
        play = self.engine.make_playback_processor(name, np.vstack([y[0], y[0]]).astype(np.float32))
        graph, prev = [(play, [])], name
        for p in self.plugs:
            graph.append((p, [prev])); prev = p.get_name()
        self.engine.load_graph(graph)
        self.engine.render(n / SR + 0.05)
        out = self.engine.get_audio()
        return out.mean(axis=0, keepdims=True)[:, :n].astype(np.float32)


def export_wav(src, wav, t0, t1, width):
    """Region of the video as a sound file for Audacity / a DAW."""
    from pedalboard.io import AudioFile
    info = probe(src)
    w, h = small_size(info, width)
    fsz, a, b = w * h * 3, int(t0 * info["fps"]), int(t1 * info["fps"])
    rd = raw_reader(src, w, h)
    with AudioFile(wav, "w", SR, 1) as f:
        i = 0
        while True:
            buf = rd.stdout.read(fsz)
            if len(buf) < fsz:
                break
            if a <= i < b:
                f.write(u8_to_f(buf))
            i += 1
    rd.wait()
    json.dump(dict(src=src, t0=t0, t1=t1, width=width), open(wav + ".json", "w"))


def import_wav(wav, dst, keep_audio):
    from pedalboard.io import AudioFile
    meta = json.load(open(wav + ".json"))
    src, info = meta["src"], probe(meta["src"])
    w, h = small_size(info, meta["width"])
    fsz = w * h * 3
    a, b = int(meta["t0"] * info["fps"]), int(meta["t1"] * info["fps"])
    with AudioFile(wav) as f:
        snd = f.read(f.frames)[:1]
    rd = raw_reader(src, w, h)
    wr = raw_writer(dst, w, h, info["fps"], info["w"], info["h"], src, keep_audio)
    i, k = 0, 0
    while True:
        buf = rd.stdout.read(fsz)
        if len(buf) < fsz:
            break
        if a <= i < b:
            chunk = snd[:, k:k + fsz]
            if chunk.shape[1] == fsz:
                buf = f_to_u8(chunk)
            k += fsz
        wr.stdin.write(buf)
        i += 1
    wr.stdin.close(); wr.wait(); rd.wait()


# ---------------------------------------------------------------- GUI
MODES = [("bloom", "Bloom", "#c45ab3"), ("kill", "Kill I", "#5a8fc4"),
         ("shuffle", "Shuffle", "#c4a35a"), ("stutter", "Stutter", "#5ac48a"),
         ("glitch", "Glitch", "#c45a5a"), ("sound", "Звук/VST", "#8a5ac4")]
FX = ["Reverb", "Delay", "Chorus", "Phaser", "Distortion", "Bitcrush", "LadderFilter"]
BG, FG = "#16131c", "#e8e2f0"
PLUGIN_DIRS = [r"C:\Program Files\Common Files\VST3",
               r"C:\Program Files\VstPlugins", r"C:\Program Files (x86)\VSTPlugIns",
               r"C:\Program Files (x86)\Common Files\VST3", r"C:\Program Files\Steinberg\VSTPlugins"]
# свои папки с плагинами: файл plugins.txt рядом с программой, по одной папке на строку
_own = os.path.join(os.path.dirname(os.path.abspath(__file__)), "plugins.txt")
if os.path.exists(_own):
    PLUGIN_DIRS += [x.strip() for x in open(_own, encoding="utf-8-sig") if x.strip()]


def scan_plugins():
    out, seen = [], set()
    for root in PLUGIN_DIRS:
        for dp, dns, fns in os.walk(root):
            for d in list(dns):
                if d.lower().endswith(".vst3"):
                    out.append((os.path.join(dp, d), "VST3")); dns.remove(d)
            for f in fns:
                low = f.lower()
                if low.endswith(".vst3"):
                    out.append((os.path.join(dp, f), "VST3"))
                elif low.endswith(".dll"):
                    out.append((os.path.join(dp, f), "VST2"))
    res = []
    for p, k in sorted(out, key=lambda x: (x[1] != "VST3", os.path.basename(x[0]).lower())):
        key = (os.path.basename(p).lower(), k)
        if key not in seen:
            seen.add(key); res.append((p, k))
    return res


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Mosh Studio"); self.configure(bg=BG); self.resizable(False, False)
        self.src, self.info, self.mode, self.s = None, None, "bloom", 0.5
        self.t0 = self.t1 = 0.0
        self.host, self.thumb = None, None

        top = tk.Frame(self, bg=BG); top.pack(fill="x", padx=10, pady=8)
        self.btn(top, "Открыть видео", self.open).pack(side="left")
        self.lbl = tk.Label(top, text="файл не выбран", bg=BG, fg="#9a90a8"); self.lbl.pack(side="left", padx=10)

        self.tl = tk.Canvas(self, width=760, height=90, bg="#0d0b11", highlightthickness=0)
        self.tl.pack(padx=10)
        self.tl.bind("<Button-1>", self.tl_down); self.tl.bind("<B1-Motion>", self.tl_drag)

        mid = tk.Frame(self, bg=BG); mid.pack(padx=10, pady=10)
        self.wheel = tk.Canvas(mid, width=260, height=260, bg=BG, highlightthickness=0)
        self.wheel.grid(row=0, column=0); self.wheel.bind("<Button-1>", self.wheel_click)
        self.dial = tk.Canvas(mid, width=200, height=200, bg=BG, highlightthickness=0)
        self.dial.grid(row=0, column=1, padx=10)
        self.dial.bind("<B1-Motion>", self.dial_drag); self.dial.bind("<Button-1>", self.dial_drag)

        self.snd = tk.Frame(mid, bg=BG); self.snd.grid(row=0, column=2, sticky="n")
        tk.Label(self.snd, text="Цепочка эффектов", bg=BG, fg=FG).pack(anchor="w")
        self.fxv = {n: tk.BooleanVar(value=n in ("Reverb", "Delay")) for n in FX}
        for n in FX:
            tk.Checkbutton(self.snd, text=n, variable=self.fxv[n], bg=BG, fg=FG, selectcolor="#2a2433",
                           activebackground=BG, activeforeground=FG).pack(anchor="w")
        self.vlist = tk.Listbox(self.snd, height=3, width=26, bg="#0d0b11", fg=FG, borderwidth=0)
        self.vlist.pack(pady=4)
        r = tk.Frame(self.snd, bg=BG); r.pack()
        self.btn(r, "+ Плагин", self.add_vst).pack(side="left")
        self.btn(r, "Настроить", self.edit_vst).pack(side="left", padx=2)
        self.btn(r, "✕", self.del_vst).pack(side="left")
        self.btn(r, "🎲", self.rand_vst).pack(side="left", padx=2)
        self.aud = tk.BooleanVar(value=True)
        tk.Checkbutton(self.snd, text="как в старом Audacity (raw)", variable=self.aud, bg=BG, fg=FG,
                       selectcolor="#2a2433", activebackground=BG).pack(anchor="w", pady=(4, 0))
        self.codec, self.pixfmt = tk.StringVar(value="ulaw"), tk.StringVar(value="yuv420p")
        ra = tk.Frame(self.snd, bg=BG); ra.pack(anchor="w")
        for val, txt in (("ulaw", "U-Law"), ("alaw", "A-Law"), ("u8", "8-bit")):
            tk.Radiobutton(ra, text=txt, value=val, variable=self.codec, bg=BG, fg=FG, selectcolor="#2a2433",
                           activebackground=BG, indicatoron=0, padx=6).pack(side="left")
        for val, txt in (("yuv420p", "YUV"), ("rgb24", "RGB")):
            tk.Radiobutton(ra, text=txt, value=val, variable=self.pixfmt, bg=BG, fg=FG, selectcolor="#2a2433",
                           activebackground=BG, indicatoron=0, padx=6).pack(side="left", padx=(4, 0))
        tk.Label(self.snd, text="или свой способ:", bg=BG, fg="#9a90a8").pack(anchor="w")
        self.scan = tk.StringVar(value="time")
        rs = tk.Frame(self.snd, bg=BG); rs.pack(anchor="w", pady=(4, 0))
        for val, txt in (("rows", "Строки"), ("cols", "Столбцы"), ("time", "Время")):
            tk.Radiobutton(rs, text=txt, value=val, variable=self.scan, bg=BG, fg=FG, selectcolor="#2a2433",
                           activebackground=BG, indicatoron=0, padx=6).pack(side="left")
        self.luma = tk.BooleanVar(value=True)
        tk.Checkbutton(self.snd, text="только яркость (свои цвета)", variable=self.luma, bg=BG, fg=FG,
                       selectcolor="#2a2433", activebackground=BG).pack(anchor="w")
        r2 = tk.Frame(self.snd, bg=BG); r2.pack(pady=4)
        self.btn(r2, "→ WAV", self.to_wav).pack(side="left")
        self.btn(r2, "WAV →", self.from_wav).pack(side="left", padx=2)
        tk.Label(self.snd, text="Ширина кадра (меньше = быстрее, крупнее пиксели)", bg=BG, fg="#9a90a8",
                 wraplength=200, justify="left").pack(anchor="w")
        self.width = tk.Scale(self.snd, from_=160, to=1920, resolution=16, orient="horizontal", bg=BG, fg=FG,
                              highlightthickness=0, troughcolor="#2a2433", length=200)
        self.width.set(480); self.width.pack()

        ez = tk.Frame(self, bg=BG); ez.pack(fill="x", padx=10)
        self.ein, self.eout = tk.IntVar(value=0), tk.IntVar(value=0)
        for txt, var in (("Ease in %", self.ein), ("Ease out %", self.eout)):
            tk.Label(ez, text=txt, bg=BG, fg=FG).pack(side="left")
            tk.Scale(ez, from_=0, to=100, orient="horizontal", variable=var, bg=BG, fg=FG, length=180,
                     highlightthickness=0, troughcolor="#2a2433",
                     command=lambda v: self.draw_tl()).pack(side="left", padx=(4, 16))
        bot = tk.Frame(self, bg=BG); bot.pack(fill="x", padx=10, pady=(0, 10))
        self.keep = tk.BooleanVar(value=True)
        tk.Checkbutton(bot, text="оставить звук (если длина не меняется)", variable=self.keep, bg=BG, fg=FG,
                       selectcolor="#2a2433", activebackground=BG).pack(side="left")
        self.go = self.btn(bot, "  МОШИТЬ  ", self.render); self.go.pack(side="right")
        self.status = tk.Label(bot, text="", bg=BG, fg="#9a90a8"); self.status.pack(side="right", padx=10)

        self.draw_wheel(); self.draw_dial(); self.draw_tl(); self.update_snd()

    def btn(self, p, t, c):
        return tk.Button(p, text=t, command=c, bg="#2a2433", fg=FG, activebackground="#3a3245",
                         activeforeground=FG, relief="flat", padx=8, pady=3)

    # --- file / timeline
    def open(self):
        p = filedialog.askopenfilename(filetypes=[("Видео", "*.mp4 *.mov *.avi *.mkv *.webm"), ("Все", "*.*")])
        if not p:
            return
        self.src, self.info = p, probe(p)
        d = self.info["dur"]
        self.t0, self.t1 = d * 0.7, d
        self.lbl.config(text=f"{os.path.basename(p)}  ·  {d:.2f} с  ·  {self.info['fps']:.0f} fps")
        th = os.path.join(tempfile.gettempdir(), "mosh_thumbs.png")
        try:
            n = max(12, int(d * self.info["fps"]))
            step = max(1, n // 12)
            run(["ffmpeg", "-y", "-ss", f"{step / 2 / self.info['fps']:.3f}", "-i", p, "-vf",
                 f"framestep={step},scale=63:60,tile=12x1", "-frames:v", "1", th])
            self.thumb = tk.PhotoImage(file=th)
        except Exception as ex:
            self.thumb = None
            self.status.config(text="превью не получилось: " + str(ex).strip().splitlines()[-1][:80])
        self.draw_tl()

    def x2t(self, x):
        return max(0.0, min(1.0, x / 760)) * (self.info["dur"] if self.info else 1)

    def tl_down(self, e):
        if self.info:
            self.t0 = self.t1 = self.x2t(e.x); self.anchor = self.t0; self.draw_tl()

    def tl_drag(self, e):
        if self.info:
            t = self.x2t(e.x)
            self.t0, self.t1 = min(self.anchor, t), max(self.anchor, t); self.draw_tl()

    def draw_tl(self):
        c = self.tl; c.delete("all")
        if self.thumb:
            c.create_image(0, 5, image=self.thumb, anchor="nw")
        if not self.info:
            c.create_text(380, 45, text="открой видео, потом выдели мышкой кусок для мошинга", fill="#6a6078")
            return
        d = self.info["dur"]
        for s in range(int(d) + 1):
            x = s / d * 760
            c.create_line(x, 70, x, 90, fill="#4a4258"); c.create_text(x + 3, 80, text=f"{s}", fill="#6a6078", anchor="w")
        x0, x1 = self.t0 / d * 760, self.t1 / d * 760
        col = dict((k, cl) for k, _, cl in MODES)[self.mode]
        c.create_rectangle(x0, 0, x1, 90, outline=col, width=2, stipple="gray25", fill=col)
        L = x1 - x0
        fi, fo = self.ein.get() / 100 * L, self.eout.get() / 100 * L
        c.create_line(x0, 68, x0 + fi, 8, x1 - fo, 8, x1, 68, fill=FG, width=2, smooth=False)
        c.create_text(x0 + 4, 4, anchor="nw", fill=FG, text=f"{self.t0:.2f}–{self.t1:.2f} с")

    # --- wheel
    def draw_wheel(self):
        c = self.wheel; c.delete("all"); n = len(MODES)
        for i, (k, name, col) in enumerate(MODES):
            st = 90 - (i + 1) * 360 / n
            sel = k == self.mode
            pad = 4 if sel else 18
            c.create_arc(pad, pad, 260 - pad, 260 - pad, start=st, extent=360 / n, fill=col if sel else "#2a2433",
                         outline=BG, width=3)
            a = math.radians(st + 180 / n)
            c.create_text(130 + 82 * math.cos(a), 130 - 82 * math.sin(a), text=name, fill=FG,
                          font=("Segoe UI", 10, "bold" if sel else "normal"))
        c.create_oval(85, 85, 175, 175, fill=BG, outline=BG)
        c.create_text(130, 130, text=self.desc(), fill="#9a90a8", width=84, font=("Segoe UI", 8), justify="center")

    def desc(self):
        return dict(bloom="P-кадры повторяются, картинка течёт", kill="без ключевых кадров: новая сцена ползёт по старой",
                    shuffle="кадры движения меняются местами", stutter="куски движения проигрываются по многу раз",
                    glitch="битые байты внутри кадров", sound="кадры как звук → эффекты и VST")[self.mode]

    def wheel_click(self, e):
        dx, dy = e.x - 130, 130 - e.y
        if math.hypot(dx, dy) < 45:
            return
        ang = (90 - math.degrees(math.atan2(dy, dx))) % 360
        self.mode = MODES[int(ang // (360 / len(MODES)))][0]
        self.draw_wheel(); self.draw_tl(); self.update_snd()

    def update_snd(self):
        for w in self.snd.winfo_children():
            try:
                w.configure(state="normal" if self.mode == "sound" else "disabled")
            except tk.TclError:
                pass

    # --- strength dial
    def dial_drag(self, e):
        ang = (math.degrees(math.atan2(100 - e.y, e.x - 100)) - 225) % 360  # 0 at lower-left, clockwise
        ang = (360 - ang) % 360
        if ang <= 270:
            self.s = ang / 270; self.draw_dial()

    def draw_dial(self):
        c = self.dial; c.delete("all")
        c.create_arc(15, 15, 185, 185, start=-45, extent=270, style="arc", outline="#2a2433", width=16)
        col = dict((k, cl) for k, _, cl in MODES)[self.mode]
        c.create_arc(15, 15, 185, 185, start=225, extent=-270 * self.s, style="arc", outline=col, width=16)
        a = math.radians(225 - 270 * self.s)
        c.create_oval(100 + 85 * math.cos(a) - 9, 100 - 85 * math.sin(a) - 9,
                      100 + 85 * math.cos(a) + 9, 100 - 85 * math.sin(a) + 9, fill=FG, outline="")
        c.create_text(100, 92, text=f"{int(self.s * 100)}%", fill=FG, font=("Segoe UI", 22, "bold"))
        c.create_text(100, 122, text="сила", fill="#9a90a8")

    # --- VST / effects
    def add_vst(self):
        win = tk.Toplevel(self); win.title("Плагины"); win.configure(bg=BG)
        q = tk.StringVar()
        tk.Entry(win, textvariable=q, bg="#0d0b11", fg=FG, insertbackground=FG, width=60).pack(padx=8, pady=6, fill="x")
        lb = tk.Listbox(win, width=80, height=22, bg="#0d0b11", fg=FG, borderwidth=0)
        lb.pack(padx=8, fill="both", expand=True)
        found = scan_plugins()
        shown = []

        def refresh(*_):
            lb.delete(0, "end"); shown.clear()
            for path, kind_ in found:
                name = os.path.basename(path)
                if q.get().lower() in name.lower():
                    shown.append((path, kind_))
                    lb.insert("end", f"{name}   [{kind_}]")

        def pick(*_):
            sel = lb.curselection()
            if not sel:
                return
            path, kind_ = shown[sel[0]]
            try:
                if self.host is None:
                    self.host = PluginHost()
                self.host.add(path); self.vlist.insert("end", f"{os.path.basename(path)} [{kind_}]")
                win.destroy()
            except Exception as ex:
                messagebox.showerror("VST", str(ex))
        q.trace_add("write", refresh); lb.bind("<Double-Button-1>", pick)
        self.btn(win, "Добавить", pick).pack(pady=6)
        refresh()

    def edit_vst(self):
        sel = self.vlist.curselection()
        if sel:
            self.host.plugs[sel[0]].open_editor()  # окно плагина; закрой его, чтобы вернуться

    SAFE_SKIP = ("bypass", "output", "out gain", "volume", "master", "power", "on/off", "mute", "enable", "level out")

    def rand_vst(self):
        """Randomize parameters of the selected plugin (or all). The strength dial = how far from current."""
        if not self.host or not self.host.plugs:
            return
        sel = self.vlist.curselection()
        plugs = [self.host.plugs[sel[0]]] if sel else self.host.plugs
        amt = max(self.s, 0.05)
        for p in plugs:
            for i in range(p.get_plugin_parameter_size()):
                name = (p.get_parameter_name(i) or "").lower()
                if any(k in name for k in self.SAFE_SKIP):
                    continue
                try:
                    cur = p.get_parameter(i)
                    p.set_parameter(i, float(min(1.0, max(0.0, cur * (1 - amt) + random.random() * amt))))
                except Exception:
                    pass
        self.status.config(text=f"🎲 параметры перемешаны на {int(amt * 100)}%")

    def del_vst(self):
        sel = self.vlist.curselection()
        if sel:
            self.vlist.delete(sel[0]); self.host.plugs.pop(sel[0])

    def board(self):
        import pedalboard as pb
        s, fx = self.s, []
        make = dict(Reverb=lambda: pb.Reverb(room_size=0.3 + 0.7 * s, wet_level=0.2 + 0.6 * s),
                    Delay=lambda: pb.Delay(delay_seconds=0.002 + 0.05 * s, feedback=0.3 + 0.6 * s, mix=0.5),
                    Chorus=lambda: pb.Chorus(depth=0.25 + 0.75 * s, mix=0.6),
                    Phaser=lambda: pb.Phaser(depth=0.3 + 0.7 * s, mix=0.6),
                    Distortion=lambda: pb.Distortion(drive_db=5 + 30 * s),
                    Bitcrush=lambda: pb.Bitcrush(bit_depth=8 - 6 * s),
                    LadderFilter=lambda: pb.LadderFilter(cutoff_hz=8000 - 7500 * s, resonance=0.3 + 0.6 * s))
        for n in FX:
            if self.fxv[n].get():
                fx.append(make[n]())
        return pb.Pedalboard(fx)

    # --- actions
    def out_name(self, tag):
        b, _ = os.path.splitext(self.src)
        i = 1
        while os.path.exists(f"{b}_{tag}{i}.mp4"):
            i += 1
        return f"{b}_{tag}{i}.mp4"

    def check(self):
        if not self.src:
            messagebox.showinfo("Mosh Studio", "Сначала открой видео"); return False
        if self.t1 - self.t0 < 0.05:
            messagebox.showinfo("Mosh Studio", "Выдели кусок на таймлайне"); return False
        return True

    def busy(self, text, fn):
        self.go.config(state="disabled"); self.status.config(text=text)

        def job():
            try:
                res = fn()
                self.after(0, lambda: self.done(res))
            except Exception as ex:
                self.after(0, lambda: self.fail(ex))
        threading.Thread(target=job, daemon=True).start()

    def done(self, path):
        self.go.config(state="normal"); self.status.config(text="готово: " + os.path.basename(path))
        if path.endswith(".mp4") and os.name == "nt":
            os.startfile(path)

    def fail(self, ex):
        self.go.config(state="normal"); self.status.config(text="ошибка")
        messagebox.showerror("Ошибка", str(ex)[-600:])

    def render(self):
        if not self.check():
            return
        dst = self.out_name(self.mode)
        src, t0, t1, s, keep = self.src, self.t0, self.t1, self.s, self.keep.get()
        fi, fo = self.ein.get() / 100, self.eout.get() / 100
        if self.mode == "sound":
            board, width = self.board(), self.width.get()
            scan, luma = self.scan.get(), self.luma.get()
            prog = lambda p: self.after(0, lambda: self.status.config(text=f"обработка {int(p * 100)}%"))
            if self.aud.get():
                codec, pixfmt = self.codec.get(), self.pixfmt.get()
                self.busy("обработка…", lambda: (render_raw(src, dst, t0, t1, board, self.host, width, keep,
                                                             codec, pixfmt, prog, fi, fo), dst)[1])
            else:
                self.busy("обработка…", lambda: (render_databend(src, dst, t0, t1, board, self.host, width, keep,
                                                                  prog, scan, luma, fi, fo), dst)[1])
        else:
            mode = self.mode
            self.busy("мошу…", lambda: (render_frames(src, dst, t0, t1, mode, s, keep, fi, fo), dst)[1])

    def to_wav(self):
        if not self.check():
            return
        p = filedialog.asksaveasfilename(defaultextension=".wav", filetypes=[("WAV", "*.wav")])
        if p:
            src, t0, t1, w = self.src, self.t0, self.t1, self.width.get()
            self.busy("экспорт в звук…", lambda: (export_wav(src, p, t0, t1, w), p)[1])

    def from_wav(self):
        p = filedialog.askopenfilename(filetypes=[("WAV", "*.wav")])
        if not p:
            return
        if not os.path.exists(p + ".json"):
            messagebox.showerror("WAV", "Рядом нет файла .wav.json — экспортируй через «→ WAV» и сохраняй под тем же именем")
            return
        src = json.load(open(p + ".json"))["src"]
        b, _ = os.path.splitext(src)
        dst = f"{b}_fromwav.mp4"
        keep = self.keep.get()
        self.busy("собираю видео из звука…", lambda: (import_wav(p, dst, keep), dst)[1])


if __name__ == "__main__":
    App().mainloop()
