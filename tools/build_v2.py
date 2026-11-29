#!/usr/bin/env python3
"""Clips GTA 6 — constructor de vídeos con el ESTILO V2.

Uso: python3 build_v2.py spec.json SALIDA.mp4

Spec (JSON):
  tag, hook1, hook2, cta1, cta2
  box: "square" (1080x1080, por defecto) | "wide" (1080x608) | "tall" (1080x1350)
  title_font: fuente de titulares (por defecto TITLE_FONT)
  parts[]: {src, ss, ee, credit, crop?}   crop = "w:h:x:y" en píxeles de la fuente
  subs[]:  [t0, t1, texto, quien?]        tiempos en la línea de tiempo final
  notes[]: [t0, t1, texto]                rótulo rosa encima del vídeo
"""
import json, os, re, subprocess, sys, tempfile

W, H, FPS = 1080, 1920, 30
OUTRO = 2.2
TITLE_FONT = os.environ.get('TITLE_FONT', 'Lilita One')
WFACT = {'Lilita One': 0.52, 'Archivo Black': 0.66}
SUB_FONT = 'Archivo Black'
# Paleta Vice City (formato ASS = &HAABBGGRR)
YEL, PINK, CYAN, WHITE, BLACK = '&H0000E5FF', '&H00882EFF', '&H00FFE500', '&H00FFFFFF', '&H00000000'
PINK_HEX = '0xFF2E88'

spec = json.load(open(sys.argv[1]))
OUT = sys.argv[2]
TMP = tempfile.mkdtemp(prefix='v2_')
BOX = {'square': (1000, 1000), 'wide': (1000, 562), 'tall': (1000, 1250)}[spec.get('box', 'square')]
BW, BH = BOX
Y0 = 490 if BH >= 1000 else 560          # parte superior del vídeo
SUBY = Y0 + BH - 110 if BH >= 1000 else Y0 + BH + 190   # línea base de subtítulos: dentro del vídeo, o debajo si es panorámico
X0 = (W - BW) // 2                         # margen lateral: los móviles alargados recortan los bordes
TFONT = spec.get('title_font', TITLE_FONT)


def run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        sys.stderr.write(r.stderr[-3000:])
        raise SystemExit(f'ffmpeg falló: {" ".join(cmd[:6])}...')
    return r


def has_audio(src):
    r = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'a', '-show_entries',
                        'stream=index', '-of', 'csv=p=0', src], capture_output=True, text=True)
    return bool(r.stdout.strip())


# ---------- 1. partes ----------
parts, durs = [], []
for i, p in enumerate(spec['parts']):
    d = round(p['ee'] - p['ss'], 3)
    pre = f"crop={p['crop']}," if p.get('crop') else ''
    # marco rosa de 6 px en los 4 lados (pad en vez de drawbox: drawbox perdía el borde derecho)
    fg = (f"scale={BW-12}:{BH-12}:force_original_aspect_ratio=increase:flags=lanczos,crop={BW-12}:{BH-12},"
          f"pad={BW}:{BH}:6:6:color={PINK_HEX}")
    fc = (f"[0:v]{pre}split[a][b];"
          f"[a]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},gblur=sigma=30,"
          f"eq=brightness=-0.28:saturation=1.25[bg];"
          f"[b]{fg}[fg];[bg][fg]overlay={X0}:{Y0},fps={FPS},format=yuv420p[v]")
    cmd = ['ffmpeg', '-y', '-v', 'error', '-ss', str(p['ss']), '-t', str(d), '-i', p['src']]
    if has_audio(p['src']):
        fc += ';[0:a]aresample=48000,aformat=channel_layouts=stereo[a]'
    else:
        cmd += ['-f', 'lavfi', '-t', str(d), '-i', 'anullsrc=r=48000:cl=stereo']
        fc += ';[1:a]acopy[a]'
    out = f'{TMP}/p{i:02d}.mp4'
    run(cmd + ['-filter_complex', fc, '-map', '[v]', '-map', '[a]', '-c:v', 'libx264', '-crf', '19',
               '-preset', 'veryfast', '-c:a', 'aac', '-b:a', '160k', '-ar', '48000', out])
    parts.append(out); durs.append(d)
    print(f'  parte {i+1} ok ({d:.1f} s)')

T = round(sum(durs), 3)        # fin del contenido; luego OUTRO
TOT = round(T + OUTRO, 3)
with open(f'{TMP}/list.txt', 'w') as f:
    f.writelines(f"file '{x}'\n" for x in parts)
run(['ffmpeg', '-y', '-v', 'error', '-f', 'concat', '-safe', '0', '-i', f'{TMP}/list.txt', '-c', 'copy', f'{TMP}/cat.mp4'])

# ---------- 2. efectos de sonido (sintetizados, sin derechos) ----------
run(['ffmpeg', '-y', '-v', 'error', '-f', 'lavfi', '-i',
     "aevalsrc='0.5*sin(2*PI*(1300-5200*t)*t)*exp(-28*t)':s=48000:d=0.16", '-ac', '2', f'{TMP}/pop.wav'])
run(['ffmpeg', '-y', '-v', 'error', '-f', 'lavfi', '-i', 'anoisesrc=d=0.45:c=pink:r=48000:a=0.6',
     '-af', 'bandpass=f=1800:w=1400,afade=t=in:d=0.2,afade=t=out:st=0.2:d=0.25,volume=0.7', '-ac', '2',
     f'{TMP}/whoosh.wav'])
sfx = [('pop', 0.05)]
acc = 0
for d in durs[:-1]:
    acc += d
    sfx.append(('whoosh', max(acc - 0.2, 0)))
sfx.append(('pop', T))


# ---------- 3. subtítulos y rótulos (ASS) ----------
def t(x):
    x = max(x, 0); h = int(x // 3600); m = int(x % 3600 // 60); s = x % 60
    return f'{h}:{m:02d}:{s:05.2f}'


def esc(s):
    return s.replace('\\', '\\\\').replace('{', '(').replace('}', ')').replace('\n', '\\N')


import math
def fit(txt, fs_max, fs_min, max_lines):
    fs = fs_max
    while fs > fs_min:
        cpl = 1000 / (WFACT.get(TFONT, 0.62) * fs)
        if math.ceil(len(txt) / cpl) <= max_lines:
            break
        fs -= 2
    return fs, math.ceil(len(txt) / (1000 / (WFACT.get(TFONT, 0.62) * fs)))
H1FS, h1l = fit(spec['hook1'], 84, 56, 2)
H2FS, h2l = fit(spec.get('hook2', ''), 68, 48, 1)
H1MV = 150
H2MV = H1MV + int(h1l * H1FS * 1.32) + 22
hdr = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Tag,Montserrat,36,{WHITE},{WHITE},{PINK},{PINK},-1,0,0,0,100,100,2,0,3,11,0,8,40,40,{66},1
Style: H1,{TFONT},{H1FS},{BLACK},{WHITE},{YEL},{YEL},0,0,0,0,100,100,0,0,3,14,0,8,40,40,{H1MV},1
Style: H2,{TFONT},{H2FS},{WHITE},{WHITE},{BLACK},&H80000000,0,0,0,0,100,100,0,0,1,6,3,8,40,40,{H2MV},1
Style: Sub,{SUB_FONT},74,{WHITE},{WHITE},{BLACK},&H96000000,0,0,0,0,100,100,0,0,1,7,3,2,60,60,{H-SUBY},1
Style: Who,Montserrat,40,{WHITE},{WHITE},{PINK},{PINK},-1,0,0,0,100,100,1,0,3,9,0,2,60,60,{H-SUBY+118},1
Style: Note,Montserrat,40,{WHITE},{WHITE},{PINK},{PINK},-1,0,0,0,100,100,0,0,3,11,0,8,60,60,{Y0+34},1
Style: Cred,Montserrat,28,&H30FFFFFF,{WHITE},{BLACK},{BLACK},-1,0,0,0,100,100,0,0,1,2,0,2,40,40,{H-Y0-BH-70},1
Style: Brand,{TFONT},128,{PINK},{WHITE},{CYAN},&H00000000,0,0,0,0,100,100,2,0,1,5,0,5,40,40,0,1
Style: CTA,{TFONT},78,{YEL},{WHITE},{BLACK},&H80000000,0,0,0,0,100,100,0,0,1,6,3,5,60,60,0,1
Style: CTA2,Montserrat,48,{WHITE},{WHITE},{BLACK},&H80000000,-1,0,0,0,100,100,1,0,1,4,2,5,60,60,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
pop_in = r'{\fscx70\fscy70\t(0,140,\fscx106\fscy106)\t(140,220,\fscx100\fscy100)}'
ev = [f'Dialogue: 5,{t(0)},{t(T)},Tag,,0,0,0,,{pop_in}{esc(spec.get("tag", "GTA 6").upper())}',
      f'Dialogue: 5,{t(0)},{t(T)},H1,,0,0,0,,{pop_in}{esc(spec["hook1"].upper())}',
      f'Dialogue: 5,{t(0.18)},{t(T)},H2,,0,0,0,,{pop_in}{esc(spec.get("hook2", "").upper())}']

# subtítulos palabra a palabra: grupos de hasta 3 palabras, la palabra activa en amarillo
for s in spec.get('subs', []):
    t0, t1, txt = s[0], s[1], s[2]
    who = s[3] if len(s) > 3 else None
    words = txt.upper().split()
    groups, g = [], []
    for w_ in words:
        g.append(w_)
        if len(g) == 3 or sum(len(x) for x in g) >= 14 or re.search(r'[.,!?…:]$', w_):
            groups.append(g); g = []
    if g:
        groups.append(g)
    total = sum(len(w_) + 2 for w_ in words) or 1
    cur = t0
    for g in groups:
        for k, w_ in enumerate(g):
            dw = (t1 - t0) * (len(w_) + 2) / total
            line = ' '.join((r'{\c' + YEL + r'&\fscx108\fscy108}' + esc(x) + r'{\r}') if j == k else esc(x)
                            for j, x in enumerate(g))
            ev.append(f'Dialogue: 2,{t(cur)},{t(cur + dw)},Sub,,0,0,0,,{line}')
            cur += dw
    if who:
        ev.append(f'Dialogue: 2,{t(t0)},{t(t1)},Who,,0,0,0,,{esc(who.upper())}')

for n in spec.get('notes', []):
    ev.append(f'Dialogue: 4,{t(n[0])},{t(n[1])},Note,,0,0,0,,{pop_in}{esc(n[2])}')

acc = 0
for p, d in zip(spec['parts'], durs):
    if p.get('credit'):
        ev.append(f'Dialogue: 1,{t(acc)},{t(acc + d)},Cred,,0,0,0,,{esc(p["credit"])}')
    acc += d

BY = Y0 + BH + 10
ev.append(f'Dialogue: 3,{t(0)},{t(T)},Cred,,0,0,0,,{{\\an7\\pos(0,0)\\bord0\\shad0\\1c{PINK}&\\1a&H00&'
          f'\\clip({X0},{BY},{X0},{BY+8})\\t(0,{int(T*1000)},\\clip({X0},{BY},{X0+BW},{BY+8}))\\p1}}'
          f'm {X0} {BY} l {X0+BW} {BY} l {X0+BW} {BY+8} l {X0} {BY+8}{{\\p0}}')
glow = r'{\blur6\bord5\3c' + CYAN + r'&}'
ev += [f'Dialogue: 6,{t(T)},{t(TOT)},CTA,,0,0,0,,{{\\pos({W//2},{700})}}{pop_in}{esc(spec.get("cta1", "").upper())}',
       f'Dialogue: 6,{t(T + 0.12)},{t(TOT)},Brand,,0,0,0,,{{\\pos({W//2},{960})}}{glow}{pop_in}CLIPS GTA 6',
       f'Dialogue: 6,{t(T + 0.3)},{t(TOT)},CTA2,,0,0,0,,{{\\pos({W//2},{1130})}}{esc(spec.get("cta2", "Síguenos para más"))}']
open(f'{TMP}/s.ass', 'w').write(hdr + '\n'.join(ev) + '\n')

# ---------- 4. pasada final ----------
inputs = ['-i', f'{TMP}/cat.mp4']
amix_in, chains = [], []
for k, (name, at) in enumerate(sfx):
    inputs += ['-i', f'{TMP}/{name}.wav']
    ms = int(at * 1000)
    chains.append(f'[{k+1}:a]adelay={ms}|{ms},volume={0.55 if name == "pop" else 0.35}[s{k}]')
    amix_in.append(f'[s{k}]')
fc = (f"[0:v]tpad=stop_mode=clone:stop_duration={OUTRO},"
      f"boxblur=24:2:enable='gte(t,{T})',drawbox=x=0:y=0:w=iw:h=ih:color=black@0.45:t=fill:enable='gte(t,{T})',"
      f"ass={TMP}/s.ass,format=yuv420p[v];"
      f"[0:a]apad=whole_dur={TOT}[ma];" + ';'.join(chains) + ';' +
      f"[ma]{''.join(amix_in)}amix=inputs={len(amix_in)+1}:normalize=0:duration=first,"
      f"loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]")
tmp_out = OUT + '.part.mp4'
run(['ffmpeg', '-y', '-v', 'error'] + inputs + ['-filter_complex', fc, '-map', '[v]', '-map', '[a]',
     '-t', str(TOT), '-c:v', 'libx264', '-crf', '20', '-preset', 'veryfast', '-pix_fmt', 'yuv420p',
     '-c:a', 'aac', '-b:a', '160k', '-movflags', '+faststart', tmp_out])
os.replace(tmp_out, OUT)
print(f'OK {OUT} {TOT:.1f} s')
