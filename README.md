<img src="assets/icon.svg" width="96" alt="Noirate icon">

# Noirate

A no-frills, set-and-forget daemon for macOS: no echo of your music or stream on Discord
and other call apps. Say it "no irate", with a nod to "narrate".

It runs in the background and removes what the speakers are playing from the
microphone, so people on a call hear your voice and nothing else. There is no window
and nothing to configure. Install it once: it starts at login, wakes when Discord
opens, and you can forget about it. Its only visible part is a small menu bar icon that
says what it is doing and lets you quit.

## What it does

Call apps cancel the echo of their own sound, but not of music or video from other apps,
so that reaches the call. Noirate takes a copy of everything the Mac sends to its
speakers, subtracts it from the microphone with WebRTC's echo canceller, and hands the
cleaned sound to the call app through a virtual microphone. Discord's own sound is the
one thing it leaves alone: Discord removes that itself.

## How this project is made

The code in this repository is written by AI. I decide what gets built, make the
architectural decisions, review the work and test it in daily use on my own Mac before
it lands here.

On my Mac I have turned saving sound on (see [What it keeps](#what-it-keeps-and-where)),
and when the tool catches a glitch, the clip it saves is analysed with AI to find the
cause. That happens on my machine only. The tool itself is ordinary signal processing:
it contains no AI model and sends nothing anywhere, on my Mac or yours, and as
installed it saves no sound at all.

## What it needs

- An Apple-silicon Mac on macOS 15 or later, used with its own speakers and microphone.
  With headphones there is nothing to remove.
- A call app that lets you choose its input device. Discord is the one it has been
  tested with, and the menu bar app starts the tool when Discord opens.
- BlackHole 2ch, a free virtual audio device that acts as the virtual microphone. It is
  installed separately, from its maker's site or with Homebrew.

## Status

Early. It has been built and used on one Mac (a MacBook Pro on macOS 27.3) with Discord.
It has not been run on a freshly set up Mac or on an Intel Mac, and the disk image has
been built and checked but not yet opened on another Mac. [DESIGN.md](DESIGN.md) lists
what is known to be rough.

## Install

### From the disk image

The app in the disk image holds everything the tool needs, Python included. Nothing else
is installed apart from BlackHole.

1. Download `Noirate-<version>.dmg` from the Releases page of this repository and open
   it.
2. Drag Noirate onto the Applications folder next to it.
3. Open Noirate from Applications. The first time, macOS refuses to open it, because it
   is not signed with a paid Apple developer account. Close the message, go to System
   Settings > Privacy & Security, and choose "Open Anyway" next to the line about
   Noirate. Each new version asks for this once.
4. Install BlackHole 2ch from [existential.audio](https://existential.audio/blackhole/),
   or with `brew install --cask blackhole-2ch`, then restart the Mac. Until it is there,
   Noirate's menu says so and offers "Get BlackHole…", which opens that page.
5. Open Noirate. Its icon appears in the menu bar, and from then on it opens by itself
   at login. The first time it starts the tool (when Discord is open), macOS asks
   Noirate for microphone access and for system audio recording. Allow both.
6. Set the call app's input device to BlackHole 2ch. In Discord, keep Echo Cancellation
   on (Voice & Video settings): Noirate leaves Discord's own sound for Discord to
   remove, so with it off the people you talk to hear themselves.

The image's "Read me first.txt" has the same steps.

### From source

From the cloned repository:

```sh
./scripts/install.sh
```

It checks what is there, says what it will install, and asks once. When it is done:
restart if BlackHole was just installed, open Noirate from `~/Applications` once,
allow the microphone and system audio recording prompts, and set the call app's input
device to BlackHole 2ch. After that there is nothing more to do. More under
[Setup](#setup).

## Use and stop

- **Use:** there is nothing to do. Noirate sits in the menu bar and runs the tool by
  itself while Discord is open. Keep the call app's input device set to BlackHole 2ch.
  If you have turned saving sound on (see below) and something sounds wrong, choose
  "Save the last minute as a problem" from its menu; otherwise that item is not there.
- **Stop:** choose "Quit" from its menu, then set the call app's input back to the
  microphone. While the input is BlackHole 2ch and the tool is not running, the call
  hears nothing at all.
- **Without the app** (from source): `uv run noirate live` in Terminal; Ctrl-C stops it.

### Profiles

Standard is the default, and the one to use. It is the canceller as it has always been,
and by ear it gave the cleanest result: the music gone, and nearly all of the voice kept
when the music is not too loud. While music plays loudly the canceller can cut bits of
your voice, so it sounds rough and lossy; turning the music down helps most.

Two other profiles try to keep more of the voice while music plays. They exist for
anyone who wants to experiment, and for future work on them. Both let more music
through, so they are not offered in the menu; they are switched from the command line
only.

| Profile | What it is for |
| --- | --- |
| Standard (`standard`) | The default. Removes the most music; cuts some voice while loud music plays. |
| Protect voice (careful) (`protect-voice-careful`) | Keeps more of your voice while music plays: about half the damage when the music is loud. More music gets through, between words and when nobody talks. |
| Protect voice (eager) (`protect-voice-eager`) | Keeps your voice closest to how it sounds with no music, but lets music back through on loud passages, even when nobody is talking. |

- **Switching** (from source): `uv run noirate profile` shows the one in use and what
  each is for; `uv run noirate profile protect-voice-careful` switches, and
  `uv run noirate profile standard` switches back. If the tool is running, it is asked
  to stop, and the menu bar app starts it again within a couple of seconds with the new
  profile. If you started it yourself in Terminal, start it again there.
- **Where the choice is kept:** `"profile"` in `settings.json` in the data folder, next
  to `save_clips`. No file, or no `profile` in it, means Standard. `live --config` (or
  `NOIRATE_CONFIG`) still wins over the profile. The app from the disk image has no
  `noirate` command, so there you write it yourself, for example
  `{"profile": "protect-voice-careful"}` (keep `save_clips` if the file has it), then
  quit and reopen Noirate.

## What it keeps, and where

Everything stays in one folder on the Mac, called the data folder below:
`~/Library/Application Support/Noirate` for the app from the disk image, and `data/`
inside the repository folder when it runs from source. Nothing is sent anywhere: the
only sound that leaves the Mac is the cleaned microphone, through your call app.

- **Numbers, always:** levels, timings and anything that looked like a glitch, about
  1 MB an hour.
- **No sound, unless you turn it on.** As installed, the live tool saves no sound. It
  holds the last two seconds in memory to check its own cleaning, and nothing more.
- **Turning it on** is for people who want to help track down a problem. Create
  `settings.json` in the data folder containing `{"save_clips": true}`, then quit
  Noirate and open it again (or restart `live`). Delete the file to turn it off. Nothing
  in the app or on the command line turns it on.
- **What it saves when on:** a 30-second clip around each detected glitch, at most one
  a minute. "Save the last minute as a problem" (or `mark`) keeps 60 seconds the same
  way, and `live --record` keeps a whole session. A clip holds the microphone, the
  speaker feed and the cleaned sound that was sent, so it can include the voices of
  other people on the call. All clips together are capped at 500 MB; past that the
  oldest are deleted.
- **Takes you record yourself** with `record`, for testing changes, are saved whatever
  the setting: you ask for each one.
- **Settings,** `settings.json` in the data folder, if you made one or chose a profile
  (see [Profiles](#profiles)).
- **A log,** `app.log` in the data folder, kept under 1 MB.
- **Python's compiled files** (the app from the disk image only), in `python-cache` in
  the data folder, so later starts are quicker.

Delete the data folder, with the tool stopped, to remove all of it.

## Remove it

1. Quit Noirate from its menu and set the call app's input back to the microphone.
2. Switch off Noirate under System Settings > General > Login Items, then delete the
   app: `/Applications/Noirate.app` from the disk image, `~/Applications/Noirate.app`
   from source. Remove its permissions under System Settings > Privacy & Security if
   you like.
3. If nothing else uses it, remove BlackHole with its own uninstaller or
   `brew uninstall --cask blackhole-2ch`, then restart. If the install script added
   `uv` and nothing else needs it, `brew uninstall uv`.
4. Delete the data folder and any recordings in it: `~/Library/Application
   Support/Noirate` (in Finder, Go > Go to Folder), or, from source, the repository
   folder, which holds `data/`. Its Discord switch is kept in
   `~/Library/Preferences/local.noirate.app.plist`.

## How it works

What has been decided and why, the measurements, the safety rules and how quality is
tracked are in [DESIGN.md](DESIGN.md).

## Layout

| Path | What it is |
| --- | --- |
| `audio-io/` | `noirate-io`, a small Swift program: captures the microphone and the speaker feed together, and plays the cleaned sound to a virtual microphone. |
| `src/noirate/` | The Python package: the pipeline, takes, replay, scoring, sweeps, the live loop and the command line. |
| `audio-io/Sources/NoirateApp`, `AppCore` | The menu bar app that starts the tool by itself, and its tested logic. |
| `scripts/install.sh` | Takes a Mac with only this repository to a working tool. |
| `scripts/build-app.sh` | Builds and installs the menu bar app. |
| `scripts/build-release.sh` | Builds the standalone app and the disk image into `dist/`. |
| `configs/` | Pipeline settings. `default.json` is what the live tool runs unless a profile is chosen, and the two `protect-voice-*.json` are the other profiles: links to the copies in `src/noirate/`, which the app carries. |
| `results/` | Scores over time. Numbers only. |
| `data/` | Numbers, the log, `settings.json` if you made one, and any recordings. Ignored by git. |
| `tests/` | Python tests. |

## Setup

Needs macOS 15 or later on Apple silicon. From the cloned repository:

```sh
scripts/install.sh            # check, say what it will do, ask once, install
scripts/install.sh --check    # only report what is present and missing
```

- **What it does:** lists what is present and missing, then, once you say yes and only
  for what is missing: installs `uv` and BlackHole 2ch (the virtual microphone) with
  Homebrew, the Python packages from `uv.lock`, builds `noirate-io`, and builds and
  installs the menu bar app with `scripts/build-app.sh`. Installing BlackHole asks for
  the Mac's password and needs a restart. Running it again is safe.
- **What it will not do:** install Homebrew or Apple's command line developer tools
  (it prints the command and stops; run it, then the script again), run on macOS
  older than 15, carry on on an Intel Mac without `--allow-intel`, or build while
  Noirate is running (quit it from its menu first).
- **It ends with what only you can do:** restart if BlackHole was just installed, open
  Noirate once, allow the two permission prompts, and set the call app's input
  device to BlackHole 2ch.

`scripts/install.sh --help` lists the options and exit codes.

### By hand

```sh
uv sync                              # Python side, from uv.lock
swift build -c release --package-path audio-io
brew install --cask blackhole-2ch    # the virtual microphone; needs a reboot
scripts/build-app.sh                 # the menu bar app (see "Starting by itself")
```

Whatever runs the tool needs microphone access and system audio recording access,
both under System Settings > Privacy & Security: Noirate when the app runs it,
Terminal when you run `uv run noirate live` yourself.

## Use

```sh
uv run noirate devices                      # what it will capture and play to
uv run noirate record --kind echo --seconds 30 --name quiet-music
uv run noirate replay data/corpus/<take>    # run the pipeline over a recording
uv run noirate score                        # score the default config on the corpus
uv run noirate sweep configs/*.json         # compare configs, append to results/
uv run noirate live                         # run it; set Discord's input to BlackHole 2ch
uv run noirate live --dry-run               # capture, clean and log, but play nowhere
uv run noirate mark "music leaked when the chorus hit"   # save the last minute (saving on)
uv run noirate events                       # what the live tool caught, newest first
uv run noirate profile                      # the profile in use, and the others
uv run noirate profile protect-voice-careful # switch; a running tool starts again with it
```

## Starting by itself

`Noirate.app` is a menu bar app with no window. It opens at login and runs
`noirate live` while Discord is open, starting it again if it stops.

```sh
uv sync                    # the app runs .venv/bin/noirate
scripts/build-app.sh       # builds, signs and installs ~/Applications/Noirate.app
```

- **First launch:** open Noirate from `~/Applications` once. Its icon appears in the
  menu bar and it is set to open at login. The first time it starts the tool (when
  Discord is open), macOS asks Noirate for microphone access and for system audio
  recording. Allow both. Rebuilding the app makes macOS ask again.
- **The menu:** one line saying what it is doing; "Get BlackHole…" (shown only while
  BlackHole 2ch is missing; it opens BlackHole's download page); "Save the last minute
  as a problem" (runs `mark`; shown only when `settings.json` in the data folder turns
  saving sound on); "Only while Discord is open" (on by default; off runs it all the
  time);
  "Quit", which stops the tool cleanly.
- **Its log:** `app.log` in the data folder, kept under 1 MB.
- **Switching it off:** System Settings > General > Login Items, switch off Noirate.
- **Removing it:** see [Remove it](#remove-it).

While it runs the tool, `uv run noirate live` in Terminal says another copy is
running. If a copy started in Terminal is running, the app waits and tries again.

Built this way, the app runs the tool from the repository. The disk image holds the
same app with Python and the packages inside it, built with `scripts/build-release.sh`
into `dist/` (it installs nothing). How the two differ is in DESIGN.md under
"Packaging as a standalone app".

## Checks

```sh
uv run pytest
uv run ruff check && uv run ruff format --check
swift build --package-path audio-io && swift test --package-path audio-io
```

## Licence

Copyright the Noirate authors. Released under the GNU General Public License,
version 3 or (at your option) any later version: see [LICENSE](LICENSE). You may use,
change and share the code; if you distribute something built from it, that must be
under the same licence, with its source available.

## Credits

- **Echo cancellation** is WebRTC's audio processing, used through the
  [LiveKit Python SDK](https://github.com/livekit/python-sdks) (Apache-2.0).
- **[NumPy](https://numpy.org)** (BSD-3-Clause).
- **[BlackHole 2ch](https://github.com/ExistentialAudio/BlackHole)** by Existential
  Audio (GPL-3.0), the virtual microphone. It is installed separately and is not
  included in this repository or in the disk image.

The app in the disk image also carries Python (from python-build-standalone) and the
Python packages in `uv.lock`. Their licence texts, and a list of each with its licence,
are inside it, in `Noirate.app/Contents/Resources/licences`.

This project is not affiliated with Discord, Existential Audio or LiveKit.
