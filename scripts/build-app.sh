#!/usr/bin/env bash
# Builds Noirate.app, the menu bar app that starts `noirate live` by itself, and
# installs it in ~/Applications. See "Starting by itself" in DESIGN.md.
#
#   scripts/build-app.sh                  build, sign and install
#   scripts/build-app.sh --out DIR        build and sign into DIR/Noirate.app; install nothing
#   --scratch-path DIR                    where Swift builds (default: audio-io/.build-app)
#
# It never builds into audio-io/.build, where the noirate-io the live tool runs is kept.
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd -P)"
package="$repo/audio-io"
scratch="$package/.build-app"
out=""

while [ $# -gt 0 ]; do
    case "$1" in
        --out)
            [ $# -ge 2 ] || { echo "Give a folder after --out." >&2; exit 64; }
            out="$2"; shift 2 ;;
        --scratch-path)
            [ $# -ge 2 ] || { echo "Give a folder after --scratch-path." >&2; exit 64; }
            scratch="$2"; shift 2 ;;
        -h|--help)
            sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *)
            echo "Unknown option $1. Use --out DIR, --scratch-path DIR, or nothing." >&2; exit 64 ;;
    esac
done

if [ ! -x "$repo/.venv/bin/noirate" ]; then
    echo "$repo/.venv/bin/noirate does not exist, and the app runs it. Run \`uv sync\` in $repo first, then this script again." >&2
    exit 1
fi

installed="$HOME/Applications/Noirate.app"
if [ -z "$out" ] && pgrep -f "$installed/Contents/MacOS/Noirate" >/dev/null 2>&1; then
    echo "Noirate is running. Quit it from its menu bar icon first (that stops noirate live too), then run this script again." >&2
    exit 1
fi

echo "Building Noirate..."
swift build -c release --package-path "$package" --scratch-path "$scratch" --product NoirateApp
binary="$(swift build -c release --package-path "$package" --scratch-path "$scratch" --show-bin-path)/NoirateApp"

# Assemble next to where it ends up, then swap it in, so a failure leaves the old copy.
if [ -n "$out" ]; then
    mkdir -p "$out"
    destination="$(cd "$out" && pwd -P)/Noirate.app"
else
    mkdir -p "$HOME/Applications"
    destination="$installed"
fi
staging="$(mktemp -d "$(dirname "$destination")/.Noirate.XXXXXX")"
trap 'rm -rf "$staging"' EXIT
app="$staging/Noirate.app"

mkdir -p "$app/Contents/MacOS"
cp "$binary" "$app/Contents/MacOS/Noirate"
cp "$package/Sources/NoirateApp/Info.plist" "$app/Contents/Info.plist"
mkdir -p "$app/Contents/Resources"
cp "$repo/assets/Noirate.icns" "$app/Contents/Resources/Noirate.icns"
# Where the app finds .venv/bin/noirate and data/.
plutil -insert NoirateRepo -string "$repo" "$app/Contents/Info.plist"
plutil -lint -s "$app/Contents/Info.plist"

# Ad hoc: enough for a local app. A new build is a new signature, so macOS asks for the
# microphone and system audio permissions again after each rebuild.
codesign --force --sign - "$app"
codesign --verify --strict "$app"

rm -rf "$destination"
mv "$app" "$destination"

echo
echo "Built $destination."
if [ -n "$out" ]; then
    echo "Nothing was installed (--out). Run this script without --out to install it in ~/Applications."
    exit 0
fi
cat <<EOF
Installed it in ~/Applications. Next:
  1. Open it once: double-click Noirate in ~/Applications. It has no window; its icon
     appears in the menu bar, and from now on it opens by itself at login.
  2. When Discord is open it starts noirate live, and macOS asks Noirate for
     microphone access and for system audio recording. Allow both. If either was
     refused, switch it on under System Settings > Privacy & Security.
  3. Discord's input device stays BlackHole 2ch.
To stop it opening at login: System Settings > General > Login Items, switch off Noirate.
Output goes to $repo/data/app.log.
EOF
