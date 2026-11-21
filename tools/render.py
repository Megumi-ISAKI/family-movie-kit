#!/usr/bin/env python3
"""構成表（作業/<作品名>/plan.json）から動画を書き出す。

使い方：
  python3 tools/render.py <作品名>           … プレビュー（作業/<作品名>/preview_<版>.mp4・540×960）
  python3 tools/render.py <作品名> --final   … 本番（plan.json の exports どおり 成果物フォルダ.txt の場所の 標準/・軽量/ へ）。終わったらプレビューを削除する
  オプション：--tmp <フォルダ>（中間ファイルの置き場所。既定は OS の一時フォルダ）

数値の既定は 指示書/編集ルール.md と1対1（文字の大きさ・フェードの長さ・ラウドネスなど）。
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

from sources import ROOT, bgm_path, output_dir, source_dir, used_dir, videos

FPS = 30
SAFE = 0.06                         # セーフエリア（端から6%）
FS = {"title": 96, "sub": 48, "chapter": 72, "telop": 56, "date": 40}
FADE_TEXT = 0.3                     # テロップの出入り
XFADE = 0.5                         # クロスフェード
DIP = 0.4                           # 白へのフェード
OPEN_FADE, END_FADE = 1.0, 1.5
BGM_IN, BGM_OUT = 1.0, 3.0
BGM_LOOP = 3.0                      # 曲が足りないときにつなぎ直すクロスフェード（秒）
BGM_GAIN = -20                      # 素のBGMの音量（dB・plan の bgm[].gain で上書き）。声のある区間はサイドチェーンでさらに下げる
CHAPTER_BG, CHAPTER_INK = "0xFFF6EC", "0x5A4636"
TP_SET = -2.0                       # AAC にするとピークが少し上がるので、規定（−1.5 dBTP）より低めに合わせる
TP_MAX = -1.5                       # 書き出したファイルのピークの上限（dBTP）。超えたら書き出し直す
DEFAULT_DUR = {"opening": 4.0, "chapter": 2.5, "ending": 5.0}
# HDR（iPhone 12 以降の HLG など）を SDR（Rec.709）に変換する。変換しないと色が薄く白っぽくなる。
# hable は暗く、mobius（基準白 203nit）が SDR の素材と並べていちばん自然だった
HDR_TRC = ("arib-std-b67", "smpte2084")
TONEMAP = ("zscale=t=linear:npl=203,format=gbrpf32le,zscale=p=bt709,tonemap=mobius:desat=0,"
           "zscale=t=bt709:m=bt709:r=tv,format=yuv420p")


FONT_DIRS = [Path("/System/Library/Fonts"), Path("/Library/Fonts"), Path.home() / "Library/Fonts",   # macOS
             Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts",                                  # Windows
             Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Microsoft/Windows/Fonts"]
# ヒラギノがない環境（Windows）で代わりに使うフォント（ファイル名・先にあるものを使う）
FONT_FALLBACK = {
    "ヒラギノ丸ゴ ProN W4": ["BIZ-UDGothicR", "YuGothM", "meiryo", "msgothic"],
    "ヒラギノ角ゴシック W6": ["BIZ-UDGothicB", "YuGothB", "meiryob", "msgothic"],
}


def font(name):
    """フォント名（例：ヒラギノ丸ゴ ProN W4）から .ttc/.ttf を探す。macOS のファイル名は濁点が分解されていることがある。
    ファイルのパスを直接書いてもよい。ヒラギノがない Windows では FONT_FALLBACK の日本語フォントを使う。"""
    if Path(name).is_file():
        return Path(name).as_posix()
    files = [p for d in FONT_DIRS if d.is_dir() for p in d.glob("*") if p.suffix.lower() in (".ttc", ".ttf", ".otf")]
    by_stem = {unicodedata.normalize("NFC", p.stem).lower(): p for p in files}
    for want in [name] + FONT_FALLBACK.get(name, []):
        p = by_stem.get(unicodedata.normalize("NFC", want).lower())
        if p:
            if want != name:
                print(f"  {name} がないので {p.name} を使います")
            return p.as_posix()   # Windows の C:\… は C:/… にする（ffmpeg のフィルターで \ を避ける）
    sys.exit(f"フォントが見つかりません：{name}（plan.json の font にフォントファイルのパスを書いてもよい）")


def run(cmd, cwd=None):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit(f"ffmpeg が失敗しました：\n{' '.join(map(str, cmd))}\n{r.stderr[-3000:]}")
    return r


def probe(path):
    out = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)]).stdout
    d = json.loads(out)
    v = next(s for s in d["streams"] if s["codec_type"] == "video")
    w, h = v["width"], v["height"]
    for sd in v.get("side_data_list", []):
        if abs(int(sd.get("rotation", 0))) in (90, 270):
            w, h = h, w
    return {"w": w, "h": h, "dur": float(d["format"]["duration"]),
            "audio": any(s["codec_type"] == "audio" for s in d["streams"]),
            "hdr": v.get("color_transfer") in HDR_TRC}


def find_src(name, title):
    src = source_dir()
    for p in (src / name, used_dir() / title / name):
        if p.exists():
            return p
    hits = [p for p in videos(src) if p.name == name]
    if hits:
        return hits[0]
    sys.exit(f"素材が見つかりません：{name}（{src} とその中の 使用済/ を探しました）")


def q(s):
    """フィルター内で使う文字列をシングルクォートで囲む。"""
    return "'" + str(s).replace("\\", "\\\\").replace("'", r"'\''") + "'"


class Renderer:
    def __init__(self, plan, tmp):
        self.plan = plan
        self.tmp = tmp
        self.W, self.H = (1080, 1920) if plan["orientation"] == "portrait" else (1920, 1080)
        k = min(self.W, self.H) / 1080
        self.fs = {key: round(v * k) for key, v in FS.items()}
        self.f_body = self.local_font(font(plan["font"]["body"]), "body")
        self.f_title = self.local_font(font(plan["font"]["title"]), "title")
        self.ntext = 0

    def local_font(self, path, role):
        # Windows の C:/… はコロンが ffmpeg のフィルターの区切りと重なるので、作業フォルダへコピーしてファイル名で指定する
        # （テロップの文字ファイルと同じく、ffmpeg は作業フォルダで動かす）
        if ":" not in path:
            return path
        dst = self.tmp / f"font_{role}{Path(path).suffix.lower()}"
        shutil.copyfile(path, dst)
        return dst.name

    def textfile(self, text):
        self.ntext += 1
        p = self.tmp / f"t{self.ntext:03d}.txt"
        p.write_text(text, encoding="utf-8")
        return p.name

    def drawtext(self, text, fnt, size, x, y, start, end, color="white", border=True, fade=FADE_TEXT):
        alpha = f"if(lt(t,{start}+{fade}),(t-{start})/{fade},if(gt(t,{end}-{fade}),({end}-t)/{fade},1))"
        style = ("borderw=3:bordercolor=0x333333@0.9:shadowx=2:shadowy=2:shadowcolor=black@0.35"
                 if border else "borderw=0")
        return (f"drawtext=fontfile={q(fnt)}:textfile={q(self.textfile(text))}:fontsize={size}:"
                f"fontcolor={color}:{style}:line_spacing={size // 4}:x={x}:y={y}:"
                f"alpha={q(alpha)}:enable={q(f'between(t,{start},{end})')}")

    def fit(self, text, size):
        # 1行が画面の幅（左右 6% のセーフエリアの内側）に収まるまで文字を小さくする。全角1字≒文字の大きさ・半角は半分で見積もる
        width = sum(1.0 if ord(ch) > 0x2000 else 0.55 for ch in text)
        return min(size, int(self.W * 0.88 / max(width, 1)))

    def cover(self, label_in, label_out, blur=False):
        f = f"[{label_in}]scale={self.W}:{self.H}:force_original_aspect_ratio=increase,crop={self.W}:{self.H}"
        if blur:
            f += ",boxblur=30:3,eq=brightness=-0.12"
        return f + f",setsar=1[{label_out}]"

    # --- セクションごとに1本の中間動画を作る ---
    def section(self, i, sec, prev, nxt):
        kind = sec["kind"]
        out = self.tmp / f"seg{i:02d}.mkv"
        fades = []
        if prev is not None and prev.get("transition") == "dip":
            fades.append(f"fade=t=in:st=0:d={DIP}:color=white")
        if kind == "clip":
            dur, args, vf, af = self.clip(sec)
        else:
            dur = sec.get("dur", DEFAULT_DUR[kind])
            args, vf = self.card(sec, kind, dur)
            af = f"[1:a]atrim=0:{dur}[a]"
        if sec.get("transition") == "dip" and nxt is not None:
            fades.append(f"fade=t=out:st={dur - DIP:.3f}:d={DIP}:color=white")
        if kind == "opening":
            fades.append(f"fade=t=in:st=0:d={OPEN_FADE}")
        if kind == "ending":
            fades.append(f"fade=t=out:st={dur - END_FADE:.3f}:d={END_FADE}")
        tail = ",".join(fades + ["format=yuv420p"])
        graph = f"{vf};[vpre]{tail}[v];{af}"
        script = self.tmp / f"seg{i:02d}.txt"
        script.write_text(graph, encoding="utf-8")
        run(["ffmpeg", "-v", "error", "-y", *args,
             "-/filter_complex", script.name, "-map", "[v]", "-map", "[a]", "-t", f"{dur:.3f}",
             "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "14",
             "-c:a", "pcm_s16le", "-ar", "48000", "-ac", "2", out.name], cwd=self.tmp)
        return out, dur

    def clip(self, sec):
        src = find_src(sec["src"], self.plan["title"])
        info = probe(src)
        t0 = sec.get("in", 0.0)
        t1 = sec.get("out", info["dur"])
        speed = sec.get("speed", 1.0)
        dur = (t1 - t0) / speed
        args = ["-ss", f"{t0}", "-t", f"{t1 - t0}", "-i", str(src),
                "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
        same = (info["h"] > info["w"]) == (self.H > self.W)
        fit = sec.get("fit", "auto")
        v = f"[0:v]setpts=(PTS-STARTPTS)/{speed},fps={FPS}" + (f",{TONEMAP}" if info["hdr"] else "")
        if fit == "blur" or (fit == "auto" and not same):
            low = info["w"] * info["h"] < self.W * self.H * 0.6
            # crossAspect：向きの違う素材の長辺を 短辺×r まで切って大きく見せる（1.0 で正方形。plan か各カットで指定・0 で切らない）
            # crossPos：切り取る位置（0＝左／上・0.5＝中央・1＝右／下。カットごとに指定）
            r = sec.get("crossAspect", self.plan.get("crossAspect"))
            pos = sec.get("crossPos", 0.5)
            crop = (f"crop='min(iw\\,ih*{r})':'min(ih\\,iw*{r})':'(iw-ow)*{pos}':'(ih-oh)*{pos}',"
                    if r else "")
            fg = crop + f"scale={self.W}:{self.H}:force_original_aspect_ratio=decrease" + (",unsharp=5:5:0.5" if low else "")
            vf = (f"{v},split[s1][s2];{self.cover('s1', 'bg', blur=True)};[s2]{fg},setsar=1[fg];"
                  f"[bg][fg]overlay=(W-w)/2:(H-h)/2[base]")
        else:
            vf = f"{v}[raw];{self.cover('raw', 'base')}"
        layers = []
        if self.plan.get("showDate") and sec.get("date"):
            m = round(self.W * SAFE)
            layers.append(self.drawtext(sec["date"], self.f_body, self.fs["date"], m,
                                        f"h-{round(self.H * SAFE)}-text_h", 0, dur, fade=0.01))
        for t in sec.get("telop", []):
            end = min(t["at"] + t["dur"], dur)
            layers.append(self.drawtext(t["text"], self.f_body, self.fs["telop"], "(w-text_w)/2",
                                        f"h*0.82-text_h/2", t["at"], end))
        vf += f";[base]{','.join(layers) or 'null'}[vpre]"
        audio = sec.get("audio", "keep")
        if audio == "mute" or not info["audio"]:
            af = f"[1:a]atrim=0:{dur:.3f}[a]"
        else:
            gain = 0 if audio == "keep" else float(audio)
            tempo = f",atempo={speed}" if speed != 1.0 else ""
            af = (f"[0:a]asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,"
                  f"highpass=f=80,volume={gain}dB{tempo},apad,atrim=0:{dur:.3f},"
                  f"afade=t=in:d=0.05,afade=t=out:st={dur - 0.08:.3f}:d=0.08[a]")
        return dur, args, vf, af

    def card(self, sec, kind, dur):
        args = []
        if kind == "chapter":
            args += ["-f", "lavfi", "-i", f"color=c={CHAPTER_BG}:s={self.W}x{self.H}:r={FPS}:d={dur}"]
            base = "[0:v]null[base]"
            layers = [self.drawtext(sec["text"], self.f_title, self.fs["chapter"], "(w-text_w)/2",
                                    "(h-text_h)/2", 0.2, dur, color=CHAPTER_INK, border=False)]
        else:
            bg = sec.get("bg", "blur:")
            if bg.startswith("blur:"):
                src = find_src(bg[5:], self.plan["title"])
                still = self.tmp / f"still_{kind}.png"
                info = probe(src)
                run(["ffmpeg", "-v", "error", "-y", "-ss", f"{info['dur'] / 2:.2f}", "-i", str(src),
                     *(["-vf", TONEMAP] if info["hdr"] else []), "-frames:v", "1", str(still)])
                args += ["-loop", "1", "-framerate", str(FPS), "-t", f"{dur}", "-i", still.name]
                base = self.cover("0:v", "base", blur=True)
            else:
                args += ["-f", "lavfi", "-i", f"color=c={bg}:s={self.W}x{self.H}:r={FPS}:d={dur}"]
                base = "[0:v]null[base]"
            start = 0.4 if kind == "opening" else 0.3
            size = self.fit(sec["text"], self.fs["title"] if kind == "opening" else self.fs["chapter"])
            layers = [self.drawtext(sec["text"], self.f_title, size,
                                    "(w-text_w)/2", "h*0.45-text_h", start, dur, fade=0.6)]
            if sec.get("sub"):
                layers.append(self.drawtext(sec["sub"], self.f_body, self.fs["sub"], "(w-text_w)/2",
                                            "h*0.45+40", start + 0.4, dur, fade=0.6))
        args += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
        return args, f"{base};[base]{','.join(layers)}[vpre]"

    # --- つなぐ・BGMを重ねる ---
    def assemble(self, segs):
        sections = self.plan["sections"]
        inputs, parts = [], []
        for p, _ in segs:
            inputs += ["-i", p.name]
        cur_v, cur_a, total = "[0:v]", "[0:a]", segs[0][1]
        for i in range(1, len(segs)):
            xd = XFADE if sections[i - 1].get("transition") == "fade" else 1 / FPS
            off = total - xd
            parts.append(f"{cur_v}[{i}:v]xfade=transition=fade:duration={xd:.4f}:offset={off:.4f}[v{i}]")
            parts.append(f"{cur_a}[{i}:a]acrossfade=d={xd:.4f}:c1=tri:c2=tri[a{i}]")
            cur_v, cur_a = f"[v{i}]", f"[a{i}]"
            total = off + segs[i][1]
        bgm = self.plan.get("bgm", [])
        if bgm:
            src = bgm_path(bgm[0]["src"])
            start = bgm[0].get("from", 0)
            # 曲が動画より短ければ、同じ曲をクロスフェードでつないで足りる長さにする（編集ルール §6）
            length = float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                str(src)]).stdout)
            copies = 1
            while start + total > copies * length - (copies - 1) * BGM_LOOP:
                copies += 1
            n = len(segs)
            inputs += ["-i", str(src)] * copies
            parts.append(f"{cur_a}asplit=3[main][sc][dry]")
            for k in range(copies):
                parts.append(f"[{n + k}:a]aresample=48000,aformat=channel_layouts=stereo[b{k}]")
            song = "[b0]"
            for k in range(1, copies):
                parts.append(f"{song}[b{k}]acrossfade=d={BGM_LOOP}:c1=tri:c2=tri[bl{k}]")
                song = f"[bl{k}]"
            parts.append(f"{song}atrim={start}:"
                         f"{start + total:.3f},asetpts=PTS-STARTPTS,volume={bgm[0].get('gain', BGM_GAIN)}dB,"
                         f"afade=t=in:d={BGM_IN},afade=t=out:st={total - BGM_OUT:.3f}:d={BGM_OUT}[bgm]")
            parts.append("[bgm][sc]sidechaincompress=threshold=0.02:ratio=8:attack=20:release=600[duck]")
            parts.append("[main][duck]amix=inputs=2:normalize=0:duration=first[mix]")
            cur_a = "[mix]"
        (self.tmp / "assemble.txt").write_text(";".join(parts), encoding="utf-8")
        out = self.tmp / "assembled.mkv"
        (self.tmp / "dry.wav").unlink(missing_ok=True)
        run(["ffmpeg", "-v", "error", "-y", *inputs, "-/filter_complex", "assemble.txt",
             "-map", cur_v, "-map", cur_a, "-c:v", "libx264", "-preset", "veryfast", "-crf", "14",
             "-c:a", "pcm_s16le", out.name,
             *(["-map", "[dry]", "-c:a", "pcm_s16le", "dry.wav"] if bgm else [])], cwd=self.tmp)
        return out, total


def loudnorm_json(stderr):
    start = stderr.rindex("{")
    return json.loads(stderr[start:stderr.index("}", start) + 1])


def loudnorm_args(src, target):
    # BGM があるときは、BGM を除いた撮影時の音（dry.wav）の大きさで全体の上げ幅を決める。
    # 全体で合わせると BGM の多い動画では BGM ごと持ち上がり、BGM の音量（gain）を下げても小さく聞こえない
    dry = src.parent / "dry.wav"
    if dry.exists():
        r = run(["ffmpeg", "-hide_banner", "-i", str(dry), "-af", f"loudnorm=I={target}:print_format=json",
                 "-f", "null", "-"])
        if loudnorm_json(r.stderr)["input_i"] not in ("-inf", "inf"):
            src = dry
    r = run(["ffmpeg", "-hide_banner", "-i", str(src), "-vn", "-af",
             f"loudnorm=I={target}:TP={TP_SET}:LRA=11:print_format=json", "-f", "null", "-"])
    m = loudnorm_json(r.stderr)
    # loudnorm はピークが収まらないと dynamic（自動音量）になり、BGMだけの区間を持ち上げて声とBGMの差を崩す。
    # 全体を同じ量だけ上げ、はみ出たピークだけをリミッターで抑える
    gain = target - float(m["input_i"])
    limit = 10 ** ((TP_SET - 0.5) / 20)
    return (f"volume={gain:.2f}dB,aresample=192000,alimiter=limit={limit:.4f}:attack=5:release=50:level=false,"
            f"aresample=48000")


def true_peak(path):
    r = run(["ffmpeg", "-hide_banner", "-i", str(path), "-vn", "-af", "loudnorm=print_format=json",
             "-f", "null", "-"])
    return float(loudnorm_json(r.stderr)["input_tp"])


def encode(src, dst, size, crf, preset, af):
    dst.parent.mkdir(parents=True, exist_ok=True)
    # 割れた大きな音（手でたたく音など）は AAC にすると数 dB はみ出すことがある。
    # 書き出し後にピークを測り、はみ出した分だけリミッターの上限を下げて書き出し直す（最大3回）
    for _ in range(3):
        run(["ffmpeg", "-v", "error", "-y", "-i", str(src),
             "-vf", f"scale={size[0]}:{size[1]}:flags=lanczos,format=yuv420p", "-af", af,
             "-c:v", "libx264", "-profile:v", "high", "-preset", preset, "-crf", str(crf),
             "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
             "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
             "-map_metadata", "-1", "-map_chapters", "-1", "-movflags", "+faststart", str(dst)])
        over = true_peak(dst) - TP_MAX
        if over <= 0:
            return
        limit = float(re.search(r"alimiter=limit=([0-9.]+)", af).group(1)) * 10 ** (-(over + 0.3) / 20)
        af = re.sub(r"alimiter=limit=[0-9.]+", f"alimiter=limit={limit:.4f}", af)
        print(f"  ピークが {over:.1f} dB はみ出したので、リミッターを下げて書き出し直します")


def report(path, target):
    info = json.loads(run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                           str(path)]).stdout)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    r = run(["ffmpeg", "-hide_banner", "-i", str(path), "-vn", "-af",
             f"loudnorm=I={target}:TP=-1.5:print_format=json", "-f", "null", "-"])
    m = loudnorm_json(r.stderr)
    tags = json.dumps(info["format"].get("tags", {}), ensure_ascii=False)
    gps = "location" in tags.lower()
    print(f"  {path.parent.name}/{path.name}：{v['width']}×{v['height']}・{v['r_frame_rate']}fps・"
          f"{float(info['format']['duration']):.1f}秒・{float(info['format']['size']) / 1e6:.1f}MB・"
          f"{m['input_i']} LUFS・ピーク {m['input_tp']} dBTP・位置情報 {'あり ❌' if gps else 'なし ✅'}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("title")
    ap.add_argument("--final", action="store_true")
    ap.add_argument("--tmp")
    a = ap.parse_args()
    work = ROOT / "作業" / a.title
    plan = json.loads((work / "plan.json").read_text(encoding="utf-8"))
    tmp = Path(a.tmp) if a.tmp else Path(tempfile.gettempdir()) / "family-movie"
    tmp = tmp / a.title
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)

    r = Renderer(plan, tmp)
    secs = plan["sections"]
    for sec in secs:   # 撮影日をカットに付ける（日付表示用）
        if sec["kind"] == "clip" and "date" not in sec:
            sec["date"] = shot_date(find_src(sec["src"], plan["title"]))
    segs = []
    for i, sec in enumerate(secs):
        print(f"  [{i + 1:02d}/{len(secs)}] {sec['kind']} {sec.get('src', sec.get('text', ''))}")
        segs.append(r.section(i, sec, secs[i - 1] if i else None, secs[i + 1] if i + 1 < len(secs) else None))
    assembled, total = r.assemble(segs)
    print(f"  つなぎ終わり：{total:.1f}秒。音量を整えて書き出します")
    af = loudnorm_args(assembled, plan.get("loudness", -16))
    ver = plan["version"]
    if a.final:
        for e in plan["exports"]:
            dst = output_dir() / e["name"]
            if dst.exists():
                sys.exit(f"{dst} は既にあります。版を上げてください（上書きしない）")
            encode(assembled, dst, e["size"], e["crf"], "medium", af)
            report(dst, plan.get("loudness", -16))
        for pv in work.glob("preview_*.mp4"):   # 完成品ができたらプレビューは消す（編集ルール §9）
            pv.unlink()
            print(f"  プレビューを削除しました：{pv.relative_to(ROOT)}")
    else:
        dst = work / f"preview_{ver}.mp4"
        encode(assembled, dst, (r.W // 2, r.H // 2), 28, "veryfast", af)
        report(dst, plan.get("loudness", -16))


def shot_date(path):
    out = run(["ffprobe", "-v", "error", "-show_entries",
               "format_tags=com.apple.quicktime.creationdate,creation_time", "-of", "json", str(path)]).stdout
    tags = json.loads(out).get("format", {}).get("tags", {})
    raw = tags.get("com.apple.quicktime.creationdate") or tags.get("creation_time")
    if not raw:
        sys.exit(f"撮影日がありません：{path.name}（編集ルール §3-2：ユーザーに確認する）")
    return raw[:10].replace("-", ".")


if __name__ == "__main__":
    main()
