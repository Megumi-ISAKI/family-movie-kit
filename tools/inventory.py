#!/usr/bin/env python3
"""素材フォルダの動画を調べて、素材台帳とコンタクトシートを作る。

使い方：python3 tools/inventory.py
  - 作業/素材台帳.md        … 撮影日時順の一覧（毎回作り直す。手で書き込まない）
  - 作業/サムネイル/<名前>.jpg … 1本あたり6コマを並べた確認用の画像
素材を追加・削除したら、そのたびに実行する。
素材フォルダの場所は 素材フォルダ.txt（tools/sources.py）。
素材フォルダの中の 使用済/ に移した素材も一緒に並べる（まとまりの判定に必要なため）。
「使用済」は 作業/*/plan.json で使われているかで判定する。
"""
import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from sources import ROOT, source_dir, videos

WORK = ROOT / "作業"
THUMB = WORK / "サムネイル"
SHORT = 1.0  # これより短いクリップは誤操作の可能性が高い
GAP_DAYS = 7  # 撮影日の間隔がこれ以上空いたら別の動画（編集ルール §3-2）
FAMILY = ROOT / "指示書" / "家族情報.md"


def used_in():
    """作業/<作品名>/plan.json の clip から {素材名: 作品名} を作る。"""
    used = {}
    for plan in sorted(WORK.glob("*/plan.json")):
        for sec in json.loads(plan.read_text(encoding="utf-8")).get("sections", []):
            if sec.get("kind") == "clip":
                used.setdefault(sec["src"], plan.parent.name)
    return used


def children():
    """家族情報.md の表から (呼び方, 誕生日) を誕生日順に読む。"""
    rows = []
    if FAMILY.exists():
        for line in FAMILY.read_text(encoding="utf-8").splitlines():
            m = re.match(r"\|\s*([^|]+?)\s*\|\s*(\d{4}-\d{2}-\d{2})\s*\|", line)
            if m:
                rows.append((m.group(1), datetime.strptime(m.group(2), "%Y-%m-%d").date()))
    return sorted(rows, key=lambda r: r[1])


def who(shot_date, kids):
    """撮影日に生まれている子と、その月齢（下の子から）。"""
    born = [k for k in kids if k[1] <= shot_date]
    if not born:
        return "誕生前"
    # 下の子が生まれた後は、誰が映っているかは日付では決まらないので全員の月齢を並べる
    return "・".join(age(name, bd, shot_date) for name, bd in reversed(born))


def age(name, bd, shot_date):
    days = (shot_date - bd).days
    if days < 31:
        return f"{name}（生後{days}日）"
    months = (shot_date.year - bd.year) * 12 + shot_date.month - bd.month - (shot_date.day < bd.day)
    return f"{name}（{months // 12}歳{months % 12}か月）" if months >= 12 else f"{name}（{months}か月）"


def probe(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout
    return json.loads(out)


def info(path, used):
    d = probe(path)
    tags = d["format"].get("tags", {})
    v = next(s for s in d["streams"] if s["codec_type"] == "video")
    w, h = v["width"], v["height"]
    rot = 0
    for sd in v.get("side_data_list", []):
        rot = int(sd.get("rotation", rot))
    if abs(rot) in (90, 270):
        w, h = h, w
    num, den = v["r_frame_rate"].split("/")
    raw = tags.get("com.apple.quicktime.creationdate") or tags.get("creation_time", "")
    try:
        shot = datetime.fromisoformat(raw.replace("Z", "+00:00").replace("+0900", "+09:00"))
    except ValueError:
        shot = None
    return {
        "name": path.name,
        "path": path,
        "used": used.get(path.name),
        "shot": shot,
        "dur": float(d["format"]["duration"]),
        "w": w,
        "h": h,
        "fps": round(int(num) / int(den), 2),
        "hdr": v.get("color_transfer") in ("arib-std-b67", "smpte2084"),
        "audio": any(s["codec_type"] == "audio" for s in d["streams"]),
        "model": tags.get("com.apple.quicktime.model", "不明"),
        "gps": "com.apple.quicktime.location.ISO6709" in tags,
    }


def contact_sheet(path, dur, out):
    """6コマを3×2に並べる（縦長素材は縦長のまま）。"""
    if out.exists() and out.stat().st_mtime > path.stat().st_mtime:
        return
    n = 6
    rate = n / max(dur, 0.1)
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(path),
         "-vf", f"fps={rate:.4f},scale=360:-2,tile=3x2:padding=6:color=white",
         "-frames:v", "1", "-q:v", "4", str(out)],
        check=True,
    )


def fmt_dur(sec):
    return f"{int(sec // 60)}:{sec % 60:04.1f}"


def label(n):
    """0→A … 25→Z、26→AA、27→AB …（まとまりの名前）。"""
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(ord("A") + r) + s
    return s


def main():
    src = source_dir()
    if not src.exists():
        sys.exit(f"素材フォルダが見つかりません：{src}（素材フォルダ.txt を確認してください）")
    files = videos(src)
    if not files:
        sys.exit(f"素材フォルダ（{src}）に動画がありません")
    THUMB.mkdir(parents=True, exist_ok=True)
    used = used_in()
    rows = [info(p, used) for p in files]
    rows.sort(key=lambda r: (r["shot"] is None, r["shot"] or datetime.min, r["name"]))

    kids = children()
    group, prev = 0, None
    for r in rows:
        if r["shot"] is None:
            r["group"] = "?"
            continue
        d = r["shot"].date()
        if prev is not None and (d - prev).days >= GAP_DAYS:
            group += 1
        r["group"] = label(group)
        prev = d

    portrait = sum(r["h"] > r["w"] for r in rows)
    total = sum(r["dur"] for r in rows)
    lines = [
        "# 素材台帳（自動生成：`python3 tools/inventory.py`）",
        "",
        f"作成：{datetime.now():%Y-%m-%d %H:%M}　本数：{len(rows)}本　合計：{fmt_dur(total)}"
        f"　縦向き：{portrait}本／横向き：{len(rows) - portrait}本",
        "",
        "このファイルは素材を入れ替えるたびに作り直されます。メモは `指示書/` の編集指示書に書いてください。",
        f"「まとまり」は1本の動画にできる範囲です（撮影日の間隔が{GAP_DAYS}日以上空いたら次の文字。編集ルール §3-2）。"
        "「子ども」は 指示書/家族情報.md の誕生日から判定しています。",
        "",
        f"素材フォルダ：`{src}`（使った素材は中の `使用済/<作品名>/` へ移す）",
        "",
        "| No | まとまり | ファイル | 撮影日時 | 子ども | 長さ | 向き | 解像度 | fps | 機種 | 注意 |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for i, r in enumerate(rows, 1):
        contact_sheet(r["path"], r["dur"], THUMB / (Path(r["name"]).stem + ".jpg"))
        notes = []
        if r["used"]:
            notes.append(f"使用済（{r['used']}）")
        if r["shot"] is None:
            notes.append("**撮影日なし（使う前に確認）**")
        if r["dur"] < SHORT:
            notes.append("1秒未満（誤操作？）")
        if r["hdr"]:
            notes.append("HDR")
        if not r["audio"]:
            notes.append("音声なし")
        if r["gps"]:
            notes.append("位置情報あり")
        shot = r["shot"].strftime("%Y-%m-%d %H:%M") if r["shot"] else "不明"
        orient = "縦" if r["h"] > r["w"] else "横"
        lines.append(
            f"| {i:02d} | {r['group']} | {r['name']} | {shot} | {who(r['shot'].date(), kids) if r['shot'] else '不明'} "
            f"| {fmt_dur(r['dur'])} | {orient} | {r['w']}×{r['h']} "
            f"| {r['fps']} | {r['model']} | {'・'.join(notes)} |"
        )
    lines += ["", "## まとまり", "", "| まとまり | 期間 | 本数 | 合計 |", "|---|---|---|---|"]
    for g in dict.fromkeys(r["group"] for r in rows):   # 撮影日時順
        gs = [r for r in rows if r["group"] == g]
        dated = [r["shot"] for r in gs if r["shot"]]
        span = f"{min(dated):%Y-%m-%d} 〜 {max(dated):%Y-%m-%d}" if dated else "撮影日なし"
        lines.append(f"| {g} | {span} | {len(gs)}本 | {fmt_dur(sum(r['dur'] for r in gs))} |")
    lines += ["", "コンタクトシート（各6コマ）：`作業/サムネイル/<ファイル名>.jpg`", ""]
    (WORK / "素材台帳.md").write_text("\n".join(lines), encoding="utf-8")
    unused = sum(1 for r in rows if not r["used"])
    print(f"✅ {len(rows)}本（未使用 {unused}本）を台帳に記録しました → 作業/素材台帳.md")


if __name__ == "__main__":
    main()
