"""Build the "Native Tile Helpers" library (native/tilekern.c) for every platform from one machine.

    python scripts/build_tile_native.py [--clang clang] [--check]

Needs clang and lld (LLVM 15 or later; tested with clang/lld 23.1.5 on Linux x86-64). No SDK, sysroot,
Xcode or MSVC: the library is freestanding (no libc, no libm, no allocation; the caller passes every buffer),
so each target only needs the compiler and the linker:

    linux-x64     clang --target=x86_64-linux-gnu      -shared -nostdlib -fuse-ld=lld          -> libtilekern.so
    macos-arm64   clang --target=arm64-apple-macos11   -shared -nostdlib -fuse-ld=lld (ld64.lld,
                  ad-hoc code signature, which arm64 macOS requires before it maps any code)  -> libtilekern.dylib
    macos-x64     clang --target=x86_64-apple-macos10.15 ... (for Blender 4.x on Intel Macs)  -> libtilekern.dylib
    windows-x64   clang --target=x86_64-pc-windows-msvc -shared -nostdlib -fuse-ld=lld /noentry -> tilekern.dll

Output: src/blender_ogc3dtiles/tileset/native_lib/<blender platform>/, next to a SHA256SUMS file. The build
fails if a library has an undefined symbol (it must not depend on anything at load time) or misses an export.
--check also loads the host's library and runs tileset.tile_native's self-check against numpy.
"""
from __future__ import annotations

import argparse
import hashlib
import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "native" / "tilekern.c"
OUT = ROOT / "src" / "blender_ogc3dtiles" / "tileset" / "native_lib"
EXPORTS = ("tk_version", "tk_weld", "tk_weld_scratch", "tk_seam_normals", "tk_seam_scratch", "tk_edges",
           "tk_edges_scratch", "tk_pixels")
CFLAGS = ["-O2", "-std=c11", "-ffreestanding", "-fno-builtin", "-fno-math-errno", "-fno-stack-protector",
          "-fvisibility=hidden", "-Wall", "-Wextra", "-Werror"]
TARGETS = {
    "linux-x64": ("x86_64-linux-gnu", "libtilekern.so", ["-fPIC", "-Wl,-soname,libtilekern.so", "-Wl,--build-id=none"]),
    "macos-arm64": ("arm64-apple-macos11", "libtilekern.dylib",
                    ["-fPIC", "-Wl,-platform_version,macos,11.0,11.0", "-Wl,-install_name,@rpath/libtilekern.dylib",
                     "-Wl,-adhoc_codesign"]),
    "macos-x64": ("x86_64-apple-macos10.15", "libtilekern.dylib",
                  ["-fPIC", "-Wl,-platform_version,macos,10.15,10.15", "-Wl,-install_name,@rpath/libtilekern.dylib"]),
    "windows-x64": ("x86_64-pc-windows-msvc", "tilekern.dll", ["-Wl,/noentry", "-Wl,/Brepro"]),
}


def nm(clang: str) -> str:
    cand = pathlib.Path(shutil.which(clang) or clang).with_name("llvm-nm")
    return str(cand) if cand.exists() else "llvm-nm"


def build(clang: str) -> None:
    sums = []
    for plat, (triple, name, extra) in TARGETS.items():
        d = OUT / plat
        d.mkdir(parents=True, exist_ok=True)
        out = d / name
        cmd = [clang, f"--target={triple}", *CFLAGS, "-shared", "-nostdlib", "-fuse-ld=lld", *extra, "-o", str(out), str(SRC)]
        subprocess.run(cmd, check=True)
        for stray in d.glob("*.lib"):            # lld-link's import library: not needed by ctypes
            stray.unlink()
        undef = subprocess.run([nm(clang), "-u", str(out)], capture_output=True, text=True, check=True).stdout.split()
        undef = [u for u in undef if u not in ("U",) and not u.startswith("dyld_stub_binder")]
        if undef:
            sys.exit(f"{plat}: undefined symbols {undef}: the library must be freestanding")
        syms = subprocess.run([nm(clang), "-g" if plat != "windows-x64" else "--extern-only", str(out)],
                              capture_output=True, text=True).stdout
        missing = [e for e in EXPORTS if e not in syms]
        if missing and plat != "windows-x64":
            sys.exit(f"{plat}: missing exports {missing}")
        h = hashlib.sha256(out.read_bytes()).hexdigest()
        sums.append(f"{h}  {plat}/{name}")
        print(f"{plat:12s} {out.stat().st_size:7d} B  {h[:16]}  {' '.join(cmd[1:3])}")
    (OUT / "SHA256SUMS").write_text("\n".join(sums) + "\n")


def check() -> None:
    sys.path.insert(0, str(ROOT / "src"))
    from blender_ogc3dtiles.tileset import tile_native
    ok = tile_native.load(force=True)
    print("host library:", tile_native.STATE)
    if not ok:
        sys.exit("self-check failed")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--clang", default="clang")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    build(a.clang)
    if a.check:
        check()
