"""素材の置き場所を決める（inventory.py・render.py 共通）。

素材フォルダは 素材フォルダ.txt に書いた場所。
構成表で使った素材は、素材フォルダの中の 使用済/<作品名>/ へ移す（中身は変更しない）。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "素材フォルダ.txt"
USED_NAME = "使用済"
EXTS = {".mov", ".mp4", ".m4v"}


def source_dir():
    """素材フォルダ.txt の最初の行（# で始まる行と空行は飛ばす）。"""
    if CONFIG.exists():
        for line in CONFIG.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                return Path(line).expanduser()
    sys.exit("素材フォルダ.txt に素材フォルダの場所が書かれていません")


def used_dir():
    return source_dir() / USED_NAME


def videos(folder):
    if not folder.exists():
        return []
    return sorted(p for p in folder.rglob("*")
                  if p.suffix.lower() in EXTS and not p.name.startswith("."))
