"""Render the triage demo's real output as a terminal clip: GIF, MP4 and a still.

Run from anywhere: python3 demo/media/record.py  (needs Pillow, ffmpeg and the
JetBrains Mono font). Re-run after refreshing the snapshot so the clip matches.
"""
import subprocess, sys
from PIL import Image, ImageDraw, ImageFont

from pathlib import Path
REPO = str(Path(__file__).resolve().parents[2])
out = subprocess.run([sys.executable, "demo/triage_agent.py"], cwd=REPO, capture_output=True, text=True, check=True).stdout
lines = out.rstrip("\n").split("\n")
while lines and not lines[0].strip(): lines.pop(0)
CMD = "$ python3 demo/triage_agent.py"

W, H = 1600, 1000
FONT = ImageFont.truetype("/usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-Regular.ttf", 21)
BOLD = ImageFont.truetype("/usr/share/fonts/truetype/jetbrains-mono/JetBrainsMono-Bold.ttf", 21)
LH, TOP, LEFT = 28, 76, 36
ROWS = (H - TOP - 24) // LH
BG, FG, DIM = (16, 25, 43), (214, 222, 232), (130, 146, 168)
AMBER, BLUE, GREEN, WARN = (242, 165, 65), (122, 176, 230), (130, 200, 150), (214, 150, 110)

def style(s):
    t = s.strip()
    if t.startswith("$"): return GREEN, BOLD
    if set(t) <= set("─") and t: return DIM, FONT
    if t[:2] in ("1.", "2.", "3.") and t.isupper() is False and ("FAULTSCOPE" in t or "WHY" in t): return BLUE, BOLD
    if t.startswith("RUBRIC"): return BLUE, BOLD
    if "ESCALATE NOW" in t: return AMBER, BOLD
    if t.startswith("!"): return WARN, FONT
    if t.startswith(("Faultscope triage demo", "Zone scores", "Retrieved")): return DIM, FONT
    if "read-only" in t: return GREEN, FONT
    return FG, FONT

def frame(shown, cursor=False):
    im = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, W, 44], fill=(27, 40, 64))
    for i, c in enumerate([(237, 106, 94), (245, 191, 79), (98, 197, 84)]):
        d.ellipse([20 + i * 28, 14, 36 + i * 28, 30], fill=c)
    d.text((W // 2, 22), "Faultscope triage demo · Northwind snapshot", font=FONT, fill=DIM, anchor="mm")
    view = shown[-ROWS:]
    for i, s in enumerate(view):
        col, f = style(s)
        d.text((LEFT, TOP + i * LH), s, font=f, fill=col)
    if cursor:
        y = TOP + (len(view) - 1) * LH
        x = LEFT + d.textlength(view[-1] if view else "", font=BOLD) + 4
        d.rectangle([x, y + 2, x + 12, y + 24], fill=FG)
    return im

frames, durs = [], []
def add(im, ms): frames.append(im); durs.append(ms)

# Type the command.
for k in range(2, len(CMD) + 1, 2):
    add(frame([CMD[:k]], cursor=True), 45)
add(frame([CMD], cursor=True), 700)

# Reveal output: pause on each section's end so the viewer can read it.
shown = [CMD]
pauses = {}
for idx, s in enumerate(lines):
    if s.startswith("2. WITH"): pauses[idx - 2] = 2600      # end of "without" queue
    if s.startswith("3. WHY"): pauses[idx - 2] = 4500       # end of "with" queue: the key moment
    if s.strip().startswith("2. ALR-1042 ·"): pauses[idx - 1] = 5000  # end of the top alert's explanation
    if s.startswith("RUBRIC"): pauses[idx - 2] = 1500
for idx, s in enumerate(lines):
    shown.append(s)
    add(frame(shown), pauses.get(idx, 70 if s.strip() else 30))
add(frame(shown), 6000)

# GIF: smaller size and a shared 16-colour palette keep the file small enough for a repo.
gif = [im.resize((1200, 750), Image.LANCZOS) for im in frames]
pal = gif[-1].quantize(colors=16, method=Image.Quantize.MEDIANCUT)
gif = [im.quantize(palette=pal, dither=Image.Dither.NONE) for im in gif]
gif[0].save(f"{REPO}/demo/media/triage-demo.gif", save_all=True, append_images=gif[1:],
            duration=durs, loop=0, optimize=True)
# MP4 for slides and video players: write a frame list with durations for ffmpeg's concat demuxer.
import os, tempfile
tmp = tempfile.mkdtemp()
with open(f"{tmp}/list.txt", "w") as fl:
    for i, (im, ms) in enumerate(zip(frames, durs)):
        p = f"{tmp}/f{i:04d}.png"; im.save(p)
        fl.write(f"file '{p}'\nduration {ms/1000:.3f}\n")
    fl.write(f"file '{p}'\n")
subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", f"{tmp}/list.txt",
                "-vf", "fps=30,format=yuv420p", "-c:v", "libx264", "-crf", "20", "-movflags", "+faststart",
                f"{REPO}/demo/media/triage-demo.mp4"], check=True)
# Stills of the two key moments for the deck or the README.
key = [i for i, s in enumerate(frames) if durs[i] in (4500, 5000)]
frames[key[0]].save(f"{REPO}/demo/media/triage-demo-ranked.png")
print(len(frames), "frames,", round(sum(durs) / 1000, 1), "s; key frames", key)
