"""素材の置き場所を決める（inventory.py・render.py 共通）。

素材フォルダは 素材フォルダ.txt、完成品の置き場所は 成果物フォルダ.txt に書いた場所（相対パスはこのフォルダから）。
構成表で使った素材は、素材フォルダの中の 使用済/<作品名>/ へ移す（中身は変更しない）。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "素材フォルダ.txt"
OUT_CONFIG = ROOT / "成果物フォルダ.txt"
USED_NAME = "使用済"
EXTS = {".mov", ".mp4", ".m4v"}


def _read_path(config):
    """設定ファイルの最初の行（# で始まる行と空行は飛ばす）。"""
    if config.exists():
        for line in config.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                return ROOT / Path(line).expanduser()   # 絶対パスならそのまま
    sys.exit(f"{config.name} に場所が書かれていません")


def source_dir():
    return _read_path(CONFIG)


def output_dir():
    """完成品の置き場所。中に 標準/ と 軽量/（plan.json の exports の name で指定）。"""
    return _read_path(OUT_CONFIG)


def used_dir():
    return source_dir() / USED_NAME


def videos(folder):
    if not folder.exists():
        return []
    return sorted(p for p in folder.rglob("*")
                  if p.suffix.lower() in EXTS and not p.name.startswith("."))
