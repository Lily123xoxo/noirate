#!/bin/bash
# Builds the standalone app and its disk image: dist/Noirate.app with everything inside
# it (the menu bar app, noirate-io, a Python with the packages from uv.lock, and the
# licences), and dist/Noirate-<version>.dmg around it. See "Packaging as a standalone
# app" in DESIGN.md.
#
#   scripts/build-release.sh          build both
#   scripts/build-release.sh --help   this text
#
# It compiles into audio-io/.build-release and writes only under dist/, so a copy of
# the tool running from this repository (audio-io/.build, .venv) is never touched. It
# installs nothing and opens nothing. Signing is ad hoc. Needs uv, Apple's developer
# tools and the network (uv fetches the locked wheels, and its Python if missing).
set -uo pipefail

case "${1:-}" in
    "") ;;
    -h|--help) sed -n '2,13p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option $1. Run it with no options, or --help." >&2; exit 64 ;;
esac

repo="$(cd "$(dirname "$0")/.." && pwd -P)"
package="$repo/audio-io"
scratch="$package/.build-release"
dist="$repo/dist"
work="$dist/.work"
app="$dist/Noirate.app"
contents="$app/Contents"
python_root="$contents/Resources/python"
python="$python_root/bin/python3"
packages="$contents/Resources/python-packages"
licences="$contents/Resources/licences"
python_minor="3.14"  # the Python bundled; the project needs 3.12 or later

step_number=0
step_name=""

step() {
    step_number=$((step_number + 1))
    step_name="$1"
    echo
    echo "Step $step_number: $step_name."
}

# Stops at the step that failed, saying which and why.
fail() {
    echo >&2
    echo "Step $step_number failed: $step_name. ${1:-See the output above for why.}" >&2
    echo "Nothing after it was done. Fix that, then run scripts/build-release.sh again." >&2
    exit 1
}

# Runs Python inside the app the way nothing should: isolated from this shell, and
# never writing compiled files into the bundle, whose signature covers every file.
bundled_python() {
    env -i HOME="$work/home" PATH=/usr/bin:/bin TMPDIR="$work/tmp" \
        PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 PYTHONSAFEPATH=1 \
        PYTHONPATH="$packages" NOIRATE_DATA="$work/data" \
        NOIRATE_IO="$contents/MacOS/noirate-io" "$python" "$@"
}

is_macho() {
    case "$(file -b "$1")" in
        Mach-O*) return 0 ;;
        *) return 1 ;;
    esac
}

# ---------------------------------------------------------------------------- checks

step "checking the tools and reading the version"
for tool in uv swift strip codesign hdiutil plutil ditto file; do
    command -v "$tool" >/dev/null 2>&1 || fail "$tool is not on PATH. uv comes from https://docs.astral.sh/uv/; the rest are Apple's developer tools (xcode-select --install)."
done
version="$(sed -n 's/^version = "\([^"]*\)"$/\1/p' "$repo/pyproject.toml" | head -n 1)"
[ -n "$version" ] || fail "No version = \"...\" line was found in pyproject.toml."
image="$dist/Noirate-$version.dmg"
echo "Version $version, from pyproject.toml."

rm -rf "$work" "$app" "$image" || fail "Could not clear the last build out of dist/."
mkdir -p "$work/home" "$work/tmp" "$work/data" || fail
trap 'rm -rf "$work"' EXIT

# ---------------------------------------------------------------------------- Swift

step "compiling the app and noirate-io in release mode"
# Source paths are written relative to the repository, so the binaries do not carry
# the folder they were built in.
swift_build=(swift build -c release --package-path "$package" --scratch-path "$scratch"
    -Xswiftc -file-prefix-map -Xswiftc "$repo/=")
for product in NoirateApp noirate-io; do
    "${swift_build[@]}" --product "$product" || fail "swift build of $product failed."
done
bin="$("${swift_build[@]}" --show-bin-path)" || fail "swift did not say where it put the build."

step "assembling Noirate.app"
mkdir -p "$contents/MacOS" "$contents/Resources" || fail
cp "$bin/NoirateApp" "$contents/MacOS/Noirate" || fail
cp "$bin/noirate-io" "$contents/MacOS/noirate-io" || fail
# Debug map entries name the object files in the scratch folder; symbols are kept.
strip -S "$contents/MacOS/Noirate" "$contents/MacOS/noirate-io" || fail
cp "$repo/assets/Noirate.icns" "$contents/Resources/Noirate.icns" || fail
# The same Info.plist as a development build, without the NoirateRepo key that
# scripts/build-app.sh adds: no key means standalone (ToolCommand in AppCore).
cp "$package/Sources/NoirateApp/Info.plist" "$contents/Info.plist" || fail
plutil -replace CFBundleShortVersionString -string "$version" "$contents/Info.plist" || fail
plutil -replace CFBundleVersion -string "$version" "$contents/Info.plist" || fail
plutil -lint -s "$contents/Info.plist" || fail "The Info.plist is not valid."
if plutil -extract NoirateRepo raw "$contents/Info.plist" >/dev/null 2>&1; then
    fail "The Info.plist names a repository; a standalone app must not."
fi

# ---------------------------------------------------------------------------- Python

step "copying Python $python_minor from uv"
# From the root folder, so the project's .venv is not what is found. Installed only if
# uv has none, so a Python already in use is never changed.
if ! found="$(cd / && uv python find --managed-python --no-project "$python_minor" 2>/dev/null)"; then
    uv python install "$python_minor" || fail "uv could not install Python $python_minor."
    found="$(cd / && uv python find --managed-python --no-project "$python_minor")" \
        || fail "uv could not find its Python $python_minor."
fi
source_root="$(cd "$(dirname "$found")/.." && pwd -P)" || fail
case "$source_root" in
    "$(cd "$(uv python dir)" && pwd -P)"/*) ;;
    *) fail "$found is not one of uv's own Pythons, which are the relocatable ones." ;;
esac
[ -d "$source_root/lib/python$python_minor" ] || fail "$source_root does not look like a Python $python_minor."
ditto "$source_root" "$python_root" || fail
echo "Copied $(basename "$source_root")."

step "trimming what the tool never uses from that Python"
# Programs and files for building, editing, installing and Tk: none is used to run
# `python3 -m noirate`. The interpreter has the standard library built in, so the
# shared libpython is only for programs that embed Python.
rm -rf \
    "$python_root/include" "$python_root/share" \
    "$python_root/lib/pkgconfig" "$python_root/lib/libpython$python_minor.dylib" \
    "$python_root"/lib/libtcl* "$python_root"/lib/tcl* "$python_root"/lib/tk* \
    "$python_root"/lib/itcl* "$python_root"/lib/thread* \
    "$python_root"/bin/idle* "$python_root"/bin/pip* "$python_root"/bin/pydoc* \
    "$python_root"/bin/python*-config \
    || fail
stdlib="$python_root/lib/python$python_minor"
rm -rf \
    "$stdlib/test" "$stdlib/idlelib" "$stdlib/tkinter" "$stdlib/turtledemo" \
    "$stdlib/turtle.py" "$stdlib/ensurepip" "$stdlib/config-$python_minor-darwin" \
    "$stdlib"/lib-dynload/_tkinter.* "$stdlib"/site-packages/pip "$stdlib"/site-packages/pip-* \
    || fail
find "$python_root" -name __pycache__ -type d -prune -exec rm -rf {} + || fail
# uv writes where it installed this Python into the build settings (used only to compile
# extensions). Put back the build's own placeholder rather than publish that folder.
for sysconfig in "$stdlib"/_sysconfigdata_*.py; do
    "$python" -I -B -c '
import sys
path, old = sys.argv[1], sys.argv[2]
with open(path) as f:
    text = f.read()
with open(path, "w") as f:
    f.write(text.replace(old, "/install"))
' "$sysconfig" "$source_root" || fail "Could not rewrite $sysconfig."
done
[ -x "$python" ] || fail "$python is not there after trimming."
bundled_python -c "import ssl, sqlite3, ctypes, decimal, lzma, bz2, zlib, json, asyncio" \
    || fail "The trimmed Python cannot import its own standard library."

step "installing the Python packages from uv.lock"
uv export --project "$repo" --frozen --no-dev --no-emit-project --format requirements.txt \
    --quiet -o "$work/requirements.txt" || fail "uv export failed: is uv.lock up to date?"
# Wheels only, checked against the hashes in uv.lock; nothing is built from source.
uv pip install --target "$packages" --python "$python" --no-deps --only-binary :all: \
    --require-hashes -r "$work/requirements.txt" || fail
uv build "$repo" --wheel --out-dir "$work/wheel" || fail "Building the noirate wheel failed."
uv pip install --target "$packages" --python "$python" --no-deps "$work"/wheel/noirate-*.whl || fail
# Console scripts point at the Python they were installed with, and direct_url.json
# names the folder the wheel was built in: neither belongs in the app.
rm -rf "$packages/bin" || fail
find "$packages" -name direct_url.json -path "*.dist-info/*" -delete || fail
# numpy's own test suite, never imported by the tool.
find "$packages/numpy" -name tests -type d -prune -exec rm -rf {} + || fail
find "$packages" -name __pycache__ -type d -prune -exec rm -rf {} + || fail

step "checking that the bundled Python runs the tool"
bundled_python -c '
from importlib.metadata import version
import numpy as np
from livekit import rtc
from noirate import profiles
from noirate.config import DEFAULT_PATH, Config
from noirate.pipeline import Pipeline
assert DEFAULT_PATH.is_file(), DEFAULT_PATH
for profile in profiles.PROFILES:  # every profile travels in the wheel and loads
    profile.load()
cleaned = Pipeline(Config.load(DEFAULT_PATH)).process(
    np.zeros(480, np.float32), np.zeros((480, 2), np.float32))
assert cleaned.shape == (480,), cleaned.shape
print(*(f"{name} {version(name)}" for name in ("noirate", "numpy", "livekit")), "import and run.")
' || fail "The bundled Python could not import the packages or run one block."
bundled_python -m noirate --help >/dev/null || fail "python3 -m noirate --help failed."
bundled_python -m noirate profile >/dev/null || fail "python3 -m noirate profile failed."

# ---------------------------------------------------------------------------- licences

step "collecting the licences of everything bundled"
mkdir -p "$licences" || fail
bundled_python -B - "$licences" "$packages" "$stdlib" "$repo/LICENSE" "$(basename "$source_root")" <<'PY' || fail
"""Copies each bundled component's licence texts and writes NOTICES.txt."""

import shutil
import sqlite3
import ssl
import sys
from email.parser import HeaderParser
from pathlib import Path

licences, packages, stdlib, own_licence, python_name = sys.argv[1:]
licences, packages, stdlib = Path(licences), Path(packages), Path(stdlib)
TEXTS = ("LICENSE", "LICENCE", "COPYING", "NOTICE", "AUTHORS")
lines = [
    "Noirate: the components inside this app and their licences.",
    "The licence texts are in the folders next to this file.",
    "",
    "Noirate",
    "  Licence: GPL-3.0-or-later. Text: Noirate/LICENSE.",
    "  The menu bar app, noirate-io and the noirate Python package.",
    "",
]
(licences / "Noirate").mkdir()
shutil.copy(own_licence, licences / "Noirate" / "LICENSE")

(licences / "Python").mkdir()
shutil.copy(stdlib / "LICENSE.txt", licences / "Python" / "LICENSE.txt")

def built_in() -> list[str]:
    """The libraries built into this Python, found by importing what uses each."""
    found = [f"{ssl.OPENSSL_VERSION} (Apache-2.0)", f"SQLite {sqlite3.sqlite_version} (public domain)"]
    checks = [
        ("ctypes", "libffi (MIT)"),
        ("_decimal", "mpdecimal (BSD-2-Clause)"),
        ("pyexpat", "Expat (MIT)"),
        ("_lzma", "xz (0BSD)"),
        ("_bz2", "bzip2 (bzip2-1.0.6)"),
        ("_zstd", "Zstandard (BSD-3-Clause)"),
        ("_hashlib", "HACL* (MIT), in hashlib"),
    ]
    for module, what in checks:
        try:
            __import__(module)
        except ImportError:
            continue
        found.append(what)
    return found


lines += [
    f"Python {sys.version.split()[0]} (CPython)",
    "  Licence: PSF-2.0. Text: Python/LICENSE.txt.",
    f"  The build is python-build-standalone ({python_name}), as installed by uv:",
    "  https://github.com/astral-sh/python-build-standalone",
    "  Built into it, each under its own licence, which that project lists:",
]
lines += [f"    {each}" for each in built_in()]
lines.append("")

for info in sorted(packages.glob("*.dist-info")):
    meta = HeaderParser().parsestr((info / "METADATA").read_text())
    name, version = meta["Name"], meta["Version"]
    licence = meta.get("License-Expression") or meta.get("License") or "see the texts"
    folder = licences / f"{name}-{version}"
    copied = []
    for path in sorted(info.rglob("*")):
        relative = path.relative_to(info)
        if path.is_file() and (relative.parts[0] == "licenses" or path.name.upper().startswith(TEXTS)):
            target = folder / (relative.relative_to("licenses") if relative.parts[0] == "licenses" else relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(path, target)
            copied.append(str(target.relative_to(licences)))
    # Licence files shipped inside the package itself (livekit's lists WebRTC and the
    # other libraries in its native library).
    tops = (info / "top_level.txt").read_text().split() if (info / "top_level.txt").exists() else []
    tops = tops or [name.replace("-", "_").lower()]
    for top in tops:
        root = packages / top
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_file() and path.name.upper().startswith(TEXTS):
                target = folder / "in-package" / path.relative_to(packages)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(path, target)
                copied.append(str(target.relative_to(licences)))
    lines.append(f"{name} {version}")
    lines.append(f"  Licence: {licence}.")
    lines += [f"  Text: {each}" for each in copied] or ["  No licence text is shipped with it."]
    lines.append("")

lines += [
    "Not included: BlackHole 2ch, the virtual microphone, which is installed separately.",
    "",
]
(licences / "NOTICES.txt").write_text("\n".join(lines))
print("\n".join(lines))
PY
grep -q "No licence text is shipped" "$licences/NOTICES.txt" \
    && echo "Note: some package ships no licence text; NOTICES.txt names its licence."

# ---------------------------------------------------------------------------- signing

step "checking that nothing in the app names this Mac's home folder"
if grep -rl -- "$HOME" "$app" >"$work/home-paths" 2>/dev/null; then
    sed 's/^/  /' "$work/home-paths" >&2
    fail "These files name $HOME, which must not be published. Remove what writes it."
fi
find "$app" -name __pycache__ -type d -prune -exec rm -rf {} + || fail

step "signing ad hoc, every binary inside first, then the app"
signed=0
while IFS= read -r -d '' file; do
    [ "$file" = "$contents/MacOS/Noirate" ] && continue  # signed with the app below
    is_macho "$file" || continue
    identifier=()
    [ "$file" = "$contents/MacOS/noirate-io" ] && identifier=(--identifier local.noirate.noirate-io)
    codesign --force --sign - --timestamp=none ${identifier[@]+"${identifier[@]}"} "$file" \
        || fail "codesign refused $file."
    signed=$((signed + 1))
done < <(find "$contents" -type f \( -perm -u+x -o -name "*.so" -o -name "*.dylib" \) -print0)
codesign --force --sign - --timestamp=none "$app" || fail "codesign refused the app."
codesign --verify --deep --strict "$app" || fail "The signature does not verify."
echo "Signed $signed binaries inside, then the app; it verifies."

# ---------------------------------------------------------------------------- the image

step "building the disk image"
stage="$work/image"
mkdir -p "$stage" || fail
ditto "$app" "$stage/Noirate.app" || fail
ln -s /Applications "$stage/Applications" || fail
cat >"$stage/Read me first.txt" <<EOF || fail
Noirate $version

Noirate removes what your Mac's speakers are playing from the microphone, so people
on a call hear your voice and not your music or stream. It lives in the menu bar and
has no window. It needs an Apple-silicon Mac with macOS 15 or later.

FIRST RUN

1. Drag Noirate onto the Applications folder in this window.

2. Open Noirate from Applications. The first time, macOS will refuse to open it,
   because it is not signed with a paid Apple developer account. Close that message,
   go to System Settings > Privacy & Security, scroll down to the line about
   Noirate, and choose "Open Anyway". Each new version asks for this once.

3. Install BlackHole 2ch, the free virtual microphone Noirate sends the cleaned
   sound to. Download it from https://existential.audio/blackhole/ (choose
   BlackHole 2ch), or, if you use Homebrew, run this in Terminal:
       brew install --cask blackhole-2ch
   Then restart the Mac. Until BlackHole is there, Noirate's menu says so and offers
   "Get BlackHole", which opens that page.

4. Open Noirate. Its icon appears in the menu bar, and from then on it opens by
   itself at login. It runs while Discord is open.

5. The first time it starts, macOS asks Noirate for access to the microphone and
   for system audio recording. Allow both. If you refused one, switch it on under
   System Settings > Privacy & Security.

6. In Discord, or whichever call app you use, set the input device (the
   microphone) to BlackHole 2ch. For a call app other than Discord, switch off
   "Only while Discord is open" in Noirate's menu.
   In Discord, keep Echo Cancellation on (Voice & Video settings): Noirate
   leaves Discord's own sound for Discord to remove.

While the call app's input is BlackHole 2ch and Noirate is not running, the call
hears nothing at all. To stop: choose Quit from Noirate's menu, and set the call
app's input back to your microphone.

WHERE IT KEEPS THINGS

Everything stays on this Mac, in ~/Library/Application Support/Noirate: numbers
about each session (about 1 MB an hour), its log (app.log, kept under 1 MB), and
Python's compiled files. It saves no sound unless you turn that on (the project's
README says how). Nothing is sent anywhere.

TO REMOVE IT

1. Quit Noirate from its menu and set the call app's input back to your microphone.
2. Switch Noirate off under System Settings > General > Login Items.
3. Move Noirate from Applications to the Trash.
4. Delete the folder ~/Library/Application Support/Noirate (in Finder: Go > Go to
   Folder, then paste that path).
5. If you like, remove Noirate under System Settings > Privacy & Security, delete
   its Discord switch setting, ~/Library/Preferences/local.noirate.app.plist, and remove
   BlackHole with its own uninstaller (or brew uninstall --cask blackhole-2ch),
   then restart.

Noirate is free software under the GNU General Public License, version 3 or later.
The licences of everything inside it are in Noirate.app/Contents/Resources/licences.
EOF
hdiutil create -volname "Noirate $version" -srcfolder "$stage" -fs HFS+ -format ULMO \
    -ov -quiet "$image" || fail "hdiutil could not make the image."
hdiutil verify -quiet "$image" || fail "The image does not verify."

echo
echo "Done."
echo "  $(du -sh "$app" | cut -f1)	$app"
echo "  $(du -sh "$image" | cut -f1)	$image"
echo "Nothing was installed or opened. To try it, open the image and follow Read me first.txt."
