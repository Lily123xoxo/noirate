"""Tests for scripts/install.sh, run against a made-up Mac.

Each test copies the script into a temporary folder with only the files it looks at, and
runs it with a PATH holding stub commands (sw_vers, uname, xcode-select, swift, brew, uv,
pgrep) plus /bin and two harmless tools. Every stub writes its arguments to a log, and
the ones that would install something only create the file the script looks for
afterwards. The real brew, uv, swift and scripts/build-app.sh are never on that PATH.
"""

import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "install.sh"

# What the script may use from /usr/bin. Everything else it needs is a stub or in /bin.
SYSTEM_TOOLS = ["find", "touch"]

STUBS = {
    "sw_vers": 'echo "${STUB_MACOS:-15.4}"',
    "uname": 'echo "${STUB_ARCH:-arm64}"',
    "xcode-select": """
[ -n "${STUB_NO_DEVTOOLS:-}" ] && { echo "xcode-select: error: unable to get active developer directory" >&2; exit 2; }
echo /Library/Developer/CommandLineTools
""",
    "swift": """
if [ "$1" = "--version" ]; then
    [ -n "${STUB_SWIFT_BROKEN:-}" ] && { echo "xcrun: error: invalid active developer path" >&2; exit 1; }
    echo "Apple Swift version 6.2 (swiftlang-6.2.0.1)"
    echo "Target: arm64-apple-macosx15.0"
    exit 0
fi
[ "${STUB_FAIL:-}" = "swift" ] && { echo "error: something did not compile" >&2; exit 1; }
mkdir -p audio-io/.build/release
touch audio-io/.build/release/noirate-io
chmod +x audio-io/.build/release/noirate-io
""",
    "brew": """
if [ "$1 $2" = "install uv" ]; then
    [ "${STUB_FAIL:-}" = "brew-uv" ] && exit 1
    cp "$STUB_TEMPLATES/uv" "$STUB_BIN/uv"
elif [ "$1 $2 $3" = "install --cask blackhole-2ch" ]; then
    [ "${STUB_FAIL:-}" = "brew-cask" ] && exit 1
    mkdir -p "$NOIRATE_BLACKHOLE_DRIVER"
fi
""",
    "uv": """
if [ "$1" = "sync" ]; then
    [ "${STUB_FAIL:-}" = "uv" ] && exit 1
    mkdir -p .venv/bin
    printf '#!/bin/sh\\n' > .venv/bin/noirate
    chmod +x .venv/bin/noirate
fi
""",
    "pgrep": """
case "$*" in
    *Noirate.app*) [ -n "${STUB_APP_RUNNING:-}" ] && exit 0 ;;
    *"noirate-io stream"*) [ -n "${STUB_TOOL_RUNNING:-}" ] && exit 0 ;;
esac
exit 1
""",
}

BUILD_APP = """
[ "${STUB_FAIL:-}" = "build-app" ] && exit 1
mkdir -p "$NOIRATE_APPLICATIONS/Noirate.app"
"""

# The calls that would change the Mac, as they appear in the log.
CHANGING = ("brew ", "uv ", "swift build", "build-app.sh")


def write_stub(path: Path, name: str, body: str) -> None:
    """A bash script that logs `name args...`, then runs `body`."""
    path.write_text(f'#!/bin/bash\necho "{name} $*" >> "$STUB_LOG"\n{body.strip()}\n')
    path.chmod(0o755)


@dataclass
class Mac:
    """A made-up Mac: a repository copy, a stub PATH, and what is installed."""

    root: Path
    env: dict[str, str] = field(default_factory=dict)

    @property
    def repo(self) -> Path:
        return self.root / "repo"

    @property
    def bin(self) -> Path:
        return self.root / "bin"

    @property
    def log(self) -> Path:
        return self.root / "calls.log"

    @property
    def driver(self) -> Path:
        return self.root / "HAL" / "BlackHole2ch.driver"

    @property
    def applications(self) -> Path:
        return self.root / "home" / "Applications"

    @property
    def noirate_io(self) -> Path:
        return self.repo / "audio-io" / ".build" / "release" / "noirate-io"

    @property
    def venv_tool(self) -> Path:
        return self.repo / ".venv" / "bin" / "noirate"

    def remove(self, *names: str) -> None:
        """Takes away stub commands, as if they were not installed."""
        for name in names:
            (self.bin / name).unlink()

    def install_everything(self) -> None:
        self.driver.mkdir(parents=True)
        (self.applications / "Noirate.app").mkdir(parents=True)
        for path in (self.venv_tool, self.noirate_io):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\n")
            path.chmod(0o755)
        # Sources older than the binary, as after a build.
        source_time = self.noirate_io.stat().st_mtime - 100
        for source in (self.repo / "audio-io" / "Sources").rglob("*.swift"):
            os.utime(source, (source_time, source_time))

    def make_noirate_io_old(self) -> None:
        """One source edited after the last build. Both times are in the past, so a new
        build is newer than every source again."""
        source = self.repo / "audio-io" / "Sources" / "AudioIO" / "Capture.swift"
        now = time.time()
        os.utime(self.noirate_io, (now - 200, now - 200))
        os.utime(source, (now - 50, now - 50))

    def run(self, *args: str, answer: str | None = None) -> subprocess.CompletedProcess[str]:
        """Runs the script from outside the repository, as someone might."""
        return subprocess.run(
            [str(self.repo / "scripts" / "install.sh"), *args],
            cwd=self.root,
            env=self.env,
            input=answer if answer is not None else "",
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def calls(self) -> list[str]:
        if not self.log.exists():
            return []
        return [line.strip() for line in self.log.read_text().splitlines()]

    def changes(self) -> list[str]:
        """Only the calls that would install or build something."""
        return [call for call in self.calls() if call.startswith(CHANGING)]


def status(report: str, row: str) -> str:
    """The status word (present, missing, old) on one row of the report."""
    prefix = f"  {row:<24} "
    lines = [line for line in report.splitlines() if line.startswith(prefix)]
    assert len(lines) == 1, report
    return lines[0][len(prefix) :].split()[0]


@pytest.fixture
def mac(tmp_path: Path) -> Mac:
    """A Mac with macOS 15.4, Apple silicon, the developer tools, Homebrew and uv, and
    nothing of Noirate's own installed yet."""
    m = Mac(tmp_path)

    (m.repo / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, m.repo / "scripts" / "install.sh")
    (m.repo / "scripts" / "install.sh").chmod(0o755)
    write_stub(m.repo / "scripts" / "build-app.sh", "build-app.sh", BUILD_APP)
    (m.repo / "uv.lock").write_text("")
    (m.repo / "audio-io" / "Sources" / "noirate-io").mkdir(parents=True)
    (m.repo / "audio-io" / "Sources" / "AudioIO").mkdir(parents=True)
    (m.repo / "audio-io" / "Package.swift").write_text("")
    (m.repo / "audio-io" / "Sources" / "noirate-io" / "main.swift").write_text("")
    (m.repo / "audio-io" / "Sources" / "AudioIO" / "Capture.swift").write_text("")

    m.bin.mkdir()
    templates = tmp_path / "templates"
    templates.mkdir()
    for name, body in STUBS.items():
        write_stub(m.bin / name, name, body)
    write_stub(templates / "uv", "uv", STUBS["uv"])
    for tool in SYSTEM_TOOLS:
        (m.bin / tool).symlink_to(f"/usr/bin/{tool}")
    (tmp_path / "home").mkdir()

    m.env = {
        "PATH": f"{m.bin}:/bin",
        "HOME": str(tmp_path / "home"),
        "STUB_LOG": str(m.log),
        "STUB_BIN": str(m.bin),
        "STUB_TEMPLATES": str(templates),
        "NOIRATE_BLACKHOLE_DRIVER": str(m.driver),
        "NOIRATE_APPLICATIONS": str(m.applications),
    }
    return m


@pytest.fixture
def ready(mac: Mac) -> Mac:
    """The same Mac with everything installed."""
    mac.install_everything()
    return mac


# -------------------------------------------------------------------- everything present


def test_check_with_everything_present_exits_0_and_changes_nothing(ready: Mac):
    result = ready.run("--check")
    assert result.returncode == 0, result.stderr
    assert "Everything is present." in result.stdout
    rows = [
        "macOS 15 or later",
        "Apple silicon",
        "Developer tools, swift",
        "Homebrew",
        "uv",
        "BlackHole 2ch",
        "Python environment",
        "noirate-io",
        "Noirate app",
    ]
    assert [status(result.stdout, row) for row in rows] == ["present"] * len(rows)
    # In this order, as DESIGN.md lists them.
    positions = [result.stdout.index(f"  {row:<24} ") for row in rows]
    assert positions == sorted(positions)
    assert ready.changes() == []


def test_install_with_everything_present_does_nothing(ready: Mac):
    result = ready.run("--yes")
    assert result.returncode == 0, result.stderr
    assert "Nothing was changed." in result.stdout
    assert "BlackHole 2ch" in result.stdout  # the call app's input, still a person's step
    assert "Restart the Mac" not in result.stdout
    assert ready.changes() == []


# -------------------------------------------------------------------- missing pieces


def _take_away(mac: Mac, piece: str) -> None:
    if piece == "uv":
        mac.remove("uv")
    elif piece == "blackhole":
        shutil.rmtree(mac.driver)
    elif piece == "venv":
        mac.venv_tool.unlink()
    elif piece == "noirate-io":
        mac.noirate_io.unlink()
    elif piece == "noirate-io old":
        mac.make_noirate_io_old()
    elif piece == "app":
        shutil.rmtree(mac.applications / "Noirate.app")


@pytest.mark.parametrize(
    ("piece", "row", "command"),
    [
        ("uv", "uv", "brew install uv"),
        ("blackhole", "BlackHole 2ch", "brew install --cask blackhole-2ch"),
        ("venv", "Python environment", "uv sync --frozen --no-dev"),
        ("noirate-io", "noirate-io", "swift build -c release --package-path audio-io"),
        ("noirate-io old", "noirate-io", "swift build -c release --package-path audio-io"),
        ("app", "Noirate app", "scripts/build-app.sh"),
    ],
)
def test_check_reports_each_missing_piece_and_exits_2(ready: Mac, piece, row, command):
    _take_away(ready, piece)
    result = ready.run("--check")
    assert result.returncode == 2
    assert status(result.stdout, row) == ("old" if piece == "noirate-io old" else "missing")
    assert command in result.stdout
    assert ready.changes() == []


def test_old_macos_stops(ready: Mac):
    ready.env["STUB_MACOS"] = "14.6.1"
    for args in (["--check"], ["--yes"]):
        result = ready.run(*args)
        assert result.returncode == 2
        assert "needs macOS 15 or later" in result.stderr
        assert "14.6.1" in result.stderr
    assert ready.changes() == []


def test_intel_warns_and_needs_the_flag(ready: Mac):
    ready.env["STUB_ARCH"] = "x86_64"
    result = ready.run("--check")
    assert result.returncode == 2
    assert "--allow-intel" in result.stderr
    assert "Nothing in Noirate has been tested on Intel" in result.stderr

    result = ready.run("--check", "--allow-intel")
    assert result.returncode == 0
    assert "Warning: this is an Intel Mac" in result.stdout


def test_intel_without_the_flag_installs_nothing(mac: Mac):
    mac.env["STUB_ARCH"] = "x86_64"
    result = mac.run("--yes")
    assert result.returncode == 2
    assert mac.changes() == []


def test_intel_with_the_flag_installs(mac: Mac):
    mac.env["STUB_ARCH"] = "x86_64"
    result = mac.run("--yes", "--allow-intel")
    assert result.returncode == 0, result.stderr
    assert "build-app.sh" in mac.changes()


# -------------------------------------------------------------------- what it will not install


def test_missing_homebrew_prints_its_command_and_runs_nothing(mac: Mac):
    mac.remove("brew", "uv")
    result = mac.run("--yes")
    assert result.returncode == 2
    assert (
        '/bin/bash -c "$(curl -fsSL '
        'https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"' in result.stderr
    )
    assert "will not install Homebrew" in result.stderr
    assert "run this script again" in result.stderr
    assert mac.changes() == []


def test_homebrew_is_only_needed_for_uv_and_blackhole(ready: Mac):
    ready.remove("brew")
    result = ready.run("--check")
    assert result.returncode == 0
    assert "not needed" in result.stdout


def test_missing_developer_tools_prints_the_command_and_never_runs_swift(mac: Mac):
    mac.env["STUB_NO_DEVTOOLS"] = "1"
    result = mac.run("--yes")
    assert result.returncode == 2
    assert "xcode-select --install" in result.stderr
    assert "run this script again" in result.stderr
    # Running swift without the tools would open Apple's install dialog.
    assert not any(call.startswith("swift") for call in mac.calls())
    assert mac.changes() == []


def test_swift_that_does_not_run_counts_as_missing(ready: Mac):
    ready.env["STUB_SWIFT_BROKEN"] = "1"
    result = ready.run("--check")
    assert result.returncode == 2
    assert "invalid active developer path" in result.stderr
    assert "xcode-select --install" in result.stderr


# -------------------------------------------------------------------- installing


def test_full_install_runs_each_step_in_order(mac: Mac):
    mac.remove("uv")
    result = mac.run("--yes")
    assert result.returncode == 0, result.stderr
    assert mac.changes() == [
        "brew install uv",
        "brew install --cask blackhole-2ch",
        "uv sync --frozen --no-dev",
        "swift build -c release --package-path audio-io",
        "build-app.sh",
    ]
    out = result.stdout
    # Said before BlackHole is installed, not after.
    assert out.index("Step 2 of 5") < out.index("Homebrew will now ask for this Mac's password")
    assert out.index("will now ask for this Mac's password") < out.index(
        "$ brew install --cask blackhole-2ch"
    )
    assert "Restart the Mac" in out
    assert "Open Noirate once" in out
    assert "Allow both" in out
    assert "BlackHole 2ch" in out
    assert "Login Items" in out

    # Running it again is safe: everything is there now.
    again = mac.run("--yes")
    assert again.returncode == 0
    assert mac.changes() == [
        "brew install uv",
        "brew install --cask blackhole-2ch",
        "uv sync --frozen --no-dev",
        "swift build -c release --package-path audio-io",
        "build-app.sh",
    ]
    assert "Nothing was changed." in again.stdout


def test_install_skips_what_is_present(ready: Mac):
    ready.make_noirate_io_old()
    result = ready.run("--yes")
    assert result.returncode == 0, result.stderr
    assert ready.changes() == ["swift build -c release --package-path audio-io"]
    assert "Restart the Mac" not in result.stdout
    assert "Allow both" not in result.stdout
    assert ready.run("--check").returncode == 0


def test_asks_once_and_goes_ahead_on_yes(ready: Mac):
    shutil.rmtree(ready.applications / "Noirate.app")
    result = ready.run(answer="y\n")
    assert result.returncode == 0, result.stderr
    assert result.stdout.count("[y/N]") == 1
    assert ready.changes() == ["build-app.sh"]


@pytest.mark.parametrize("answer", ["n\n", "\n", ""])
def test_anything_but_yes_changes_nothing(ready: Mac, answer: str):
    shutil.rmtree(ready.applications / "Noirate.app")
    result = ready.run(answer=answer)
    assert result.returncode == 2
    assert "Nothing was changed." in result.stdout
    assert ready.changes() == []


# -------------------------------------------------------------------- a running tool


@pytest.mark.parametrize(
    ("running", "says"),
    [("STUB_APP_RUNNING", "Quit Noirate from its menu"), ("STUB_TOOL_RUNNING", "Ctrl-C")],
)
@pytest.mark.parametrize("piece", ["noirate-io old", "app"])
def test_a_running_tool_blocks_builds(ready: Mac, running: str, says: str, piece: str):
    _take_away(ready, piece)
    ready.env[running] = "1"
    result = ready.run("--yes")
    assert result.returncode == 2
    assert says in result.stderr
    assert "hears nothing" in result.stderr
    assert ready.changes() == []


def test_a_running_tool_does_not_block_what_is_not_a_build(ready: Mac):
    ready.remove("uv")
    ready.env["STUB_APP_RUNNING"] = "1"
    result = ready.run("--yes")
    assert result.returncode == 0, result.stderr
    assert ready.changes() == ["brew install uv"]
    assert "Open Noirate once" not in result.stdout  # it is already running


def test_check_mentions_a_running_tool_but_changes_nothing(ready: Mac):
    ready.noirate_io.unlink()
    ready.env["STUB_APP_RUNNING"] = "1"
    result = ready.run("--check")
    assert result.returncode == 2
    assert "Quit Noirate from its menu" in result.stdout
    assert ready.changes() == []


# -------------------------------------------------------------------- failures and usage


@pytest.mark.parametrize(
    ("fail", "step", "command", "ran"),
    [
        ("brew-uv", "Step 1 of 5 failed: installing uv", "brew install uv", 1),
        (
            "brew-cask",
            "Step 2 of 5 failed: installing BlackHole 2ch",
            "brew install --cask blackhole-2ch",
            2,
        ),
        ("uv", "Step 3 of 5 failed: installing the Python packages", "uv sync --frozen", 3),
        ("swift", "Step 4 of 5 failed: building noirate-io", "swift build -c release", 4),
        ("build-app", "Step 5 of 5 failed: building and installing Noirate", "build-app", 5),
    ],
)
def test_a_failing_step_stops_the_run_and_names_it(mac: Mac, fail, step, command, ran):
    mac.remove("uv")
    mac.env["STUB_FAIL"] = fail
    result = mac.run("--yes")
    assert result.returncode == 1
    assert step in result.stderr
    assert command in result.stderr
    assert "To see why" in result.stderr
    assert len(mac.changes()) == ran
    assert "Done" not in result.stdout


def test_unknown_option_is_bad_usage(ready: Mac):
    result = ready.run("--force")
    assert result.returncode == 64
    assert "Unknown option --force" in result.stderr
    assert ready.calls() == []


def test_help(ready: Mac):
    result = ready.run("--help")
    assert result.returncode == 0
    assert "Usage: scripts/install.sh" in result.stdout
    assert ready.calls() == []
