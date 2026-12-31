#!/usr/bin/env python3
"""Build a Ghost Downloader Market compatible release .zip for ef2_pack.

Usage:
    python scripts/build_pack.py
    python scripts/build_pack.py --out dist/ef2_pack.zip
"""
from __future__ import annotations

import argparse
import hashlib
import keyword
import sys
import tomllib
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PACK_DIR = REPO_ROOT / "ef2_pack"
DIST_DIR = REPO_ROOT / "dist"
IGNORE_SUFFIXES = {".pyc", ".pyo", ".qrc"}
IGNORE_NAMES = {".DS_Store", "Thumbs.db"}
RESERVED_PACK_IDS = frozenset({
    "arxiv_pack",
    "bili_pack",
    "bittorrent_pack",
    "ed2k_pack",
    "ffmpeg_pack",
    "ftp_pack",
    "github_pack",
    "http_pack",
    "huggingface_pack",
    "m3u8_pack",
    "wrapped_link_pack",
    "yt_dlp_pack",
    "zip_pack",
})


def loadPackManifest(packDir: Path) -> dict[str, object]:
    manifestPath = packDir / "manifest.toml"
    if not manifestPath.is_file():
        raise FileNotFoundError(f"Missing manifest.toml: {manifestPath}")
    raw = tomllib.loads(manifestPath.read_text(encoding="utf-8"))
    section = raw.get("pack")
    if not isinstance(section, dict):
        raise ValueError("manifest.toml is missing [pack] section")
    return section


def buildZip(packDir: Path, outputPath: Path | None = None) -> tuple[Path, str, int]:
    section = loadPackManifest(packDir)
    packId = str(section.get("id") or packDir.name).strip()
    version = str(section.get("version") or "").strip()
    entry = str(section.get("entry") or "pack.py").strip()
    className = str(section.get("class") or "").strip()

    if not packId.isidentifier() or keyword.iskeyword(packId):
        raise ValueError(f"Invalid pack id: {packId!r}")
    if packId in RESERVED_PACK_IDS:
        raise ValueError(f"Pack id collides with official pack: {packId!r}")
    if not version:
        raise ValueError("[pack].version is required")
    if not className.isidentifier() or keyword.iskeyword(className):
        raise ValueError(f"Invalid [pack].class: {className!r}")
    if not (packDir / entry).is_file():
        raise FileNotFoundError(f"Entry file not found: {packDir / entry}")

    zipPath = outputPath if outputPath is not None else DIST_DIR / f"{packId}-{version}.zip"
    zipPath.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(zipPath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file in sorted(packDir.rglob("*")):
            if not file.is_file() or file.is_symlink():
                continue
            rel = file.relative_to(packDir)
            if any(part == "__pycache__" or part.startswith(".") for part in rel.parts):
                continue
            if file.name in IGNORE_NAMES or file.suffix.lower() in IGNORE_SUFFIXES:
                continue
            zf.write(file, rel.as_posix())

    with open(zipPath, "rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    return zipPath, digest, zipPath.stat().st_size


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Ghost Downloader FeaturePack release .zip")
    parser.add_argument("--out", type=Path, default=None, help="Optional output .zip path")
    args = parser.parse_args(argv)

    zipPath, digest, size = buildZip(PACK_DIR, args.out)
    print(f"Built:  {zipPath}")
    print(f"Size:   {size} bytes")
    print(f"SHA256: {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
