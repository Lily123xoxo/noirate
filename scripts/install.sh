#!/bin/bash
# Takes a Mac with only this repository to a working Noirate. It checks what is
# there, says what it is about to do, asks once, then installs only what is missing.
# See "Installing on another Mac" in DESIGN.md. Running it again is safe.
#
# It never installs Homebrew or Apple's developer tools itself (it prints the command),
# and never builds while Noirate is running.

set -uo pipefail

usage() {
    cat <<'EOF'
Usage: scripts/install.sh [--check] [--yes] [--allow-intel]

  (nothing)       check this Mac, say what is missing, ask once, then install it
  --check         only report what is present and missing; change nothing
  --yes           do not ask before installing
  --allow-intel   carry on on an Intel Mac, where nothing has been tested
  -h, --help      this text

What it installs, only where missing: uv and BlackHole 2ch through Homebrew, the
Python packages from uv.lock, noirate-io built from source, and the menu bar app
(Noirate) through scripts/build-app.sh.

Exit codes: 0 done (with --check: everything is present); 1 a step failed;
2 stopped because something needs you first (with --check: something is missing);
64 bad usage.

For tests, NOIRATE_BLACKHOLE_DRIVER and NOIRATE_APPLICATIONS move the two
fixed places it looks (the BlackHole driver, and the folder the app is installed in).
EOF
}

check_only=0
assume_yes=0
allow_intel=0
while [ $# -gt 0 ]; do
    case "$1" in
        --check) check_only=1 ;;
        --yes) assume_yes=1 ;;
        --allow-intel) allow_intel=1 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown option $1. Use --check, --yes, --allow-intel, or --help to see what they do." >&2; exit 64 ;;
    esac
    shift
done

# The repository is the folder above this script's own, wherever it is run from.
case "$0" in
    */*) here="${0%/*}" ;;
    *) here="." ;;
esac
repo="$(cd "$here/.." && pwd -P)"
if [ ! -f "$repo/uv.lock" ] || [ ! -f "$repo/audio-io/Package.swift" ]; then
    echo "$repo does not look like the Noirate repository (there is no uv.lock or audio-io/Package.swift). This script has to stay in the repository's scripts folder; run it from a full clone." >&2
    exit 1
fi
cd "$repo" || exit 1

driver="${NOIRATE_BLACKHOLE_DRIVER:-/Library/Audio/Plug-Ins/HAL/BlackHole2ch.driver}"
applications="${NOIRATE_APPLICATIONS:-$HOME/Applications}"
app="$applications/Noirate.app"
noirate_io="audio-io/.build/release/noirate-io"
venv_tool=".venv/bin/noirate"
brew_command='/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"'

# A path as a person would type it: ~ for the home folder.
pretty() {
    case "$1" in
        "$HOME"/*) printf '~%s' "${1#"$HOME"}" ;;
        *) printf '%s' "$1" ;;
    esac
}

row() {
    printf '  %-24s %-8s %s\n' "$1" "$2" "$3"
}

# ---------------------------------------------------------------- checks (read only)

macos_version=""
if command -v sw_vers >/dev/null 2>&1; then
    macos_version="$(sw_vers -productVersion 2>/dev/null)"
fi
macos_major="${macos_version%%.*}"
macos_ok=0
case "$macos_major" in
    ''|*[!0-9]*) ;;
    *) [ "$macos_major" -ge 15 ] && macos_ok=1 ;;
esac

arch="$(uname -m 2>/dev/null)"
apple_silicon=0
[ "$arch" = "arm64" ] && apple_silicon=1

# xcode-select -p first: on a Mac without the developer tools, running swift opens
# Apple's install dialog, which nobody asked for.
devtools_ok=0
devtools_detail="xcode-select -p found no developer tools"
swift_error=""
if developer_dir="$(xcode-select -p 2>/dev/null)" && [ -n "$developer_dir" ]; then
    if swift_out="$(swift --version 2>&1)"; then
        devtools_ok=1
        if [[ $swift_out =~ Swift\ version\ ([0-9][0-9.]*) ]]; then
            devtools_detail="Swift ${BASH_REMATCH[1]}"
        else
            devtools_detail="swift runs"
        fi
    else
        devtools_detail="$developer_dir is set, but swift does not run"
        swift_error="${swift_out%%$'\n'*}"
    fi
fi

brew_path="$(command -v brew 2>/dev/null)"
uv_path="$(command -v uv 2>/dev/null)"

need_uv=0
[ -n "$uv_path" ] || need_uv=1
need_blackhole=0
[ -e "$driver" ] || need_blackhole=1
need_venv=0
[ -x "$venv_tool" ] || need_venv=1

# The same rule as helper.binary(): noirate-io is out of date when a file under its two
# source folders is newer than the binary.
noirate_io_state="present"
need_noirate_io=0
if [ ! -x "$noirate_io" ]; then
    noirate_io_state="missing"
    need_noirate_io=1
elif [ -n "$(find audio-io/Sources/noirate-io audio-io/Sources/AudioIO -type f -newer "$noirate_io" 2>/dev/null)" ]; then
    noirate_io_state="old"
    need_noirate_io=1
fi

need_app=0
[ -d "$app" ] || need_app=1

brew_needed=0
[ "$need_uv" = 1 ] || [ "$need_blackhole" = 1 ] && brew_needed=1

# ---------------------------------------------------------------- the report

echo "Checking this Mac for Noirate:"
if [ "$macos_ok" = 1 ]; then
    row "macOS 15 or later" present "$macos_version"
else
    row "macOS 15 or later" missing "${macos_version:-could not tell (sw_vers gave no version)}"
fi
if [ "$apple_silicon" = 1 ]; then
    row "Apple silicon" present "$arch"
else
    row "Apple silicon" missing "${arch:-unknown}: an Intel Mac, where nothing has been tested"
fi
if [ "$devtools_ok" = 1 ]; then
    row "Developer tools, swift" present "$devtools_detail"
else
    row "Developer tools, swift" missing "$devtools_detail"
fi
if [ -n "$brew_path" ]; then
    row "Homebrew" present "$brew_path"
elif [ "$brew_needed" = 1 ]; then
    row "Homebrew" missing "needed to install uv and BlackHole 2ch"
else
    row "Homebrew" missing "not needed: uv and BlackHole 2ch are already here"
fi
if [ "$need_uv" = 0 ]; then row "uv" present "$uv_path"; else row "uv" missing ""; fi
if [ "$need_blackhole" = 0 ]; then
    row "BlackHole 2ch" present "$driver"
else
    row "BlackHole 2ch" missing "$driver"
fi
if [ "$need_venv" = 0 ]; then
    row "Python environment" present "$venv_tool"
else
    row "Python environment" missing "$venv_tool"
fi
case "$noirate_io_state" in
    present) row "noirate-io" present "$noirate_io" ;;
    missing) row "noirate-io" missing "$noirate_io" ;;
    old) row "noirate-io" old "$noirate_io is older than its sources" ;;
esac
if [ "$need_app" = 0 ]; then
    row "Noirate app" present "$(pretty "$app")"
else
    row "Noirate app" missing "$(pretty "$app")"
fi
echo

# ---------------------------------------------------------------- what stops it

if [ "$macos_ok" = 0 ]; then
    echo "Noirate needs macOS 15 or later (noirate-io uses Swift features that arrived in 15), and this Mac reports ${macos_version:-no version}. Update macOS under System Settings > General > Software Update, then run this script again. Nothing was changed." >&2
    exit 2
fi

if [ "$apple_silicon" = 0 ]; then
    if [ "$allow_intel" = 0 ]; then
        echo "This is an Intel Mac (uname -m says ${arch:-nothing}). Nothing in Noirate has been tested on Intel. To try anyway, run this script again with --allow-intel. Nothing was changed." >&2
        exit 2
    fi
    echo "Warning: this is an Intel Mac, and nothing in Noirate has been tested on Intel. Carrying on because of --allow-intel."
    echo
fi

blocked=0
if [ "$devtools_ok" = 0 ]; then
    blocked=1
    if [ -n "$swift_error" ]; then
        echo "Apple's command line developer tools are set up, but swift does not run. It said: $swift_error" >&2
        echo "If that does not say what to do, reinstall the developer tools with this command:" >&2
    else
        echo "Apple's command line developer tools are missing. They have their own installer; start it with this command:" >&2
    fi
    echo >&2
    echo "    xcode-select --install" >&2
    echo >&2
    echo "When it has finished, run this script again." >&2
    echo >&2
fi
if [ "$brew_needed" = 1 ] && [ -z "$brew_path" ]; then
    blocked=1
    echo "Homebrew is missing, and it is how uv and BlackHole 2ch are installed. This script will not install Homebrew for you. The command from https://brew.sh is:" >&2
    echo >&2
    echo "    $brew_command" >&2
    echo >&2
    echo "When it has finished, do the \"Next steps\" it prints (they put brew on your PATH), open a new Terminal window, and run this script again." >&2
    echo >&2
fi
if [ "$blocked" = 1 ]; then
    echo "Nothing was changed." >&2
    exit 2
fi

# ---------------------------------------------------------------- the plan

total=$((need_uv + need_blackhole + need_venv + need_noirate_io + need_app))

print_plan() {
    local n=0
    if [ "$need_uv" = 1 ]; then
        n=$((n + 1))
        echo "  $n. Install uv, which runs the Python side, with Homebrew."
        echo "       brew install uv"
    fi
    if [ "$need_blackhole" = 1 ]; then
        n=$((n + 1))
        echo "  $n. Install BlackHole 2ch, the virtual microphone, with Homebrew. Homebrew will"
        echo "     ask for this Mac's password, and the Mac needs a restart afterwards."
        echo "       brew install --cask blackhole-2ch"
    fi
    if [ "$need_venv" = 1 ]; then
        n=$((n + 1))
        echo "  $n. Download the Python packages listed in uv.lock into .venv in the repository."
        echo "       uv sync --frozen --no-dev"
    fi
    if [ "$need_noirate_io" = 1 ]; then
        n=$((n + 1))
        if [ "$noirate_io_state" = "old" ]; then
            echo "  $n. Rebuild noirate-io, because its sources are newer than the copy built here."
        else
            echo "  $n. Build noirate-io from source. The first build takes a few minutes."
        fi
        echo "       swift build -c release --package-path audio-io"
    fi
    if [ "$need_app" = 1 ]; then
        n=$((n + 1))
        echo "  $n. Build the menu bar app, sign it for this Mac, and install it in $(pretty "$applications")."
        echo "       scripts/build-app.sh"
    fi
    echo "  The commands run in $repo."
}

# Whether Noirate or an noirate-io stream is running. Sets app_running and tool_running;
# returns 1 if pgrep could not answer, so nothing is built on a guess.
find_running() {
    app_running=0
    tool_running=0
    local status
    pgrep -f "Noirate.app/Contents/MacOS/Noirate" >/dev/null 2>&1
    status=$?
    [ "$status" = 0 ] && app_running=1
    [ "$status" -gt 1 ] && return 1
    pgrep -f "noirate-io stream" >/dev/null 2>&1
    status=$?
    [ "$status" = 0 ] && tool_running=1
    [ "$status" -gt 1 ] && return 1
    return 0
}

# Says why a build cannot happen now, if it cannot. Returns 1 when it is blocked.
running_blocks_build() {
    if [ "$need_noirate_io" = 0 ] && [ "$need_app" = 0 ]; then
        return 0
    fi
    if ! find_running; then
        echo "Could not tell whether Noirate is running (pgrep failed), so nothing will be built. Make sure Noirate is not running, then run this script again." >&2
        return 1
    fi
    if [ "$app_running" = 1 ]; then
        echo "Noirate is running, and this would build noirate-io or the app underneath it. Quit Noirate from its menu bar icon first (Quit stops the tool too), then run this script again." >&2
    elif [ "$tool_running" = 1 ]; then
        echo "noirate live is running (an noirate-io stream process was found), and this would build noirate-io underneath it. Stop it first with Ctrl-C in the Terminal window it runs in, then run this script again." >&2
    else
        return 0
    fi
    echo "Until it runs again, Discord, or whichever call app has BlackHole 2ch as its input, hears nothing from you; switch its input back to your microphone if you need to talk meanwhile." >&2
    return 1
}

# The steps only a person can do, for what just happened.
print_next_steps() {
    local did_blackhole="$1" did_app="$2" n=0
    find_running || app_running=0
    echo "What is left needs you:"
    if [ "$did_blackhole" = 1 ]; then
        n=$((n + 1))
        echo "  $n. Restart the Mac. BlackHole 2ch only appears as a device after a restart."
    fi
    if [ "$did_app" = 1 ] || [ "$app_running" = 0 ]; then
        n=$((n + 1))
        echo "  $n. Open Noirate once: double-click it in $(pretty "$applications"). It has no window;"
        echo "     its icon appears in the menu bar, and from then on it opens by itself at login."
    fi
    if [ "$did_app" = 1 ]; then
        n=$((n + 1))
        echo "  $n. The first time it starts the tool, macOS asks Noirate for microphone access"
        echo "     and for system audio recording. Allow both. If either was refused, switch it on"
        echo "     under System Settings > Privacy & Security."
    fi
    n=$((n + 1))
    echo "  $n. In Discord, or whichever call app you use, set the input device (the microphone)"
    echo "     to BlackHole 2ch. Noirate runs the tool while Discord is open; for another"
    echo "     call app, switch off \"Only while Discord is open\" in its menu."
    echo "     In Discord, keep Echo Cancellation on (Voice & Video settings): Noirate leaves"
    echo "     Discord's own sound for Discord to remove."
    echo "To switch it off: quit Noirate from its menu bar icon, and switch it off under"
    echo "System Settings > General > Login Items so it does not open at login. While it is"
    echo "off, set the call app's input back to your microphone, or the call hears nothing."
}

if [ "$check_only" = 1 ]; then
    if [ "$total" = 0 ]; then
        echo "Everything is present."
        exit 0
    fi
    echo "Running scripts/install.sh without --check would:"
    print_plan
    # Only a note here: --check changes nothing either way.
    running_blocks_build 2>&1 || true
    exit 2
fi

if [ "$total" = 0 ]; then
    echo "Everything is already installed. Nothing was changed."
    echo
    print_next_steps 0 0
    exit 0
fi

if ! running_blocks_build; then
    echo "Nothing was changed." >&2
    exit 2
fi

echo "About to:"
print_plan
echo
if [ "$assume_yes" = 0 ]; then
    printf 'Go ahead? [y/N] '
    answer=""
    read -r answer || echo
    case "$answer" in
        y|Y|yes|Yes|YES) ;;
        *) echo "Nothing was changed."; exit 2 ;;
    esac
fi

# ---------------------------------------------------------------- the steps

step=0
step_name=""
step_command=""

start_step() {
    step=$((step + 1))
    step_name="$1"
    step_command="$2"
    echo
    echo "Step $step of $total: $step_name."
    [ -n "${3:-}" ] && echo "$3"
    echo "  \$ $step_command"
}

# Stops the run at the step that failed and says how to see why.
fail_step() {
    echo >&2
    echo "Step $step of $total failed: $step_name. ${1:-}The steps after it were not run." >&2
    printf 'To see why, run it yourself:\n\n    cd %q && %s\n\n' "$repo" "$step_command" >&2
    echo "Then run this script again; it skips what is already done." >&2
    exit 1
}

did_blackhole=0
did_app=0

if [ "$need_uv" = 1 ]; then
    start_step "installing uv" "brew install uv"
    brew install uv || fail_step
    hash -r
    command -v uv >/dev/null 2>&1 || fail_step "Homebrew finished, but uv is still not on your PATH. "
fi

if [ "$need_blackhole" = 1 ]; then
    start_step "installing BlackHole 2ch" "brew install --cask blackhole-2ch" \
        "Homebrew will now ask for this Mac's password: BlackHole is a sound driver and goes
in /Library/Audio/Plug-Ins/HAL. The Mac needs a restart afterwards."
    brew install --cask blackhole-2ch || fail_step
    [ -e "$driver" ] || fail_step "Homebrew finished, but $driver is not there. "
    did_blackhole=1
fi

if [ "$need_venv" = 1 ]; then
    start_step "installing the Python packages" "uv sync --frozen --no-dev"
    uv sync --frozen --no-dev || fail_step
    [ -x "$venv_tool" ] || fail_step "uv finished, but $venv_tool is not there. "
fi

if [ "$need_noirate_io" = 1 ]; then
    start_step "building noirate-io" "swift build -c release --package-path audio-io"
    swift build -c release --package-path audio-io || fail_step
    [ -x "$noirate_io" ] || fail_step "swift finished, but $noirate_io is not there. "
    # A build that found nothing to do may leave the binary's time alone; mark it as
    # current so the tool does not build it again when it starts (as helper.binary does).
    touch "$noirate_io"
fi

if [ "$need_app" = 1 ]; then
    start_step "building and installing Noirate" "scripts/build-app.sh"
    scripts/build-app.sh || fail_step
    [ -d "$app" ] || fail_step "build-app.sh finished, but $(pretty "$app") is not there. "
    did_app=1
fi

echo
echo "Done: everything Noirate needs is installed."
echo
print_next_steps "$did_blackhole" "$did_app"
exit 0
