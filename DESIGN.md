# Noirate: design

Removes what the Mac's speakers are playing from the microphone, live, so people on a
call hear the voice and not the music or stream playing in the room. It runs as a
background daemon with a menu bar icon (decision 14).

This file is the record of what has been decided and why. Add to it when something is
settled; keep measurements with their date. The project was called echo-cancel before
it was published; measurements and logs from that time used the old names.

## The problem

Discord's own echo cancellation only knows about Discord's sound. Music or a stream
from another app goes out of the speakers, into the microphone, and on to the call.
Noise removers (Krisp, DPDFNet) only hear the microphone, so they have to guess what
is unwanted, and a streamer's voice is still a voice.

The Mac knows exactly what it sends to the speakers. Using that as a reference and
subtracting it from the microphone is echo cancellation, and that is what this does.

## What the spike showed (2026-12-07)

MacBook Pro M6, macOS 27.3, built-in speakers and microphone, Background Music app
running as the default output. The spike was throwaway code and is not part of this
repository.

| Question | Result |
| --- | --- |
| Can the microphone and the speaker feed be captured on one clock? | Yes. One private combined device, 48 kHz, no gaps in 30 s. The microphone trailed the feed by 45.2 ms, varying 0.17 ms over the recording. |
| Music alone, how much quieter? | 18 dB on average (12 to 24). Cleaned level about -63 dBFS, from -42 raw. |
| With noise suppression added after? | About -71 dBFS in the quiet part. Voice level unchanged. |
| Voice level while talking over music | -32 dBFS raw, -33 cleaned. |
| By ear | Music alone: very slightly audible. Under a voice: very quiet, almost not noticeable. |
| Left and right speaker feeds kept separate, or mixed to one? | Separate is better: on a made-up recording the stream under a voice came out 16 dB quieter with separate feeds, 13 dB mixed. |
| Loud artefacts | None. The safety cap never triggered. |

## Measured since the spike

First take (`data/corpus/2026-12-07_172424_first-take`), replayed through the project's
pipeline on 2026-12-07. "Quieter" is the per-second average over seconds 3 to 10,
where only the speakers were sounding.

| Config | Speakers alone | Cleaned level | Voice level |
| --- | --- | --- | --- |
| Default | 18.2 dB quieter | -63.0 dBFS (raw -42.4) | -33.1 dBFS (raw -32.3) |
| Default, left and right mixed to one | 18.3 dB quieter | | |
| Default, 45 ms delay hint | no change after the first second | | |
| Default plus noise suppression | 27.8 dB quieter | -71 dBFS | -33.3 dBFS |

- **Separate left and right made no difference on this take** (18.2 against 18.3 dB).
  The case for it rests on made-up recordings so far (38.6 against 20.4 dB on the
  test suite's stereo signal). It stays the default because it costs nothing; settle
  it with real takes of wide stereo music. Settled on 2026-12-07 with real wide stereo:
  separate is better (see "Worse after Background Music was removed").
- **The delay hint is not worth pursuing.** The canceller finds the delay itself. It
  also only accepts a hint while echo cancellation is on, so the pipeline ignores
  `stream_delay_ms` otherwise.
- **Speed:** 0.07 ms per 10 ms block on average, 0.58 ms at worst.

## First live test in Discord (2026-12-07)

After the reboot that BlackHole needed, `noirate live` ran with the default config
and Discord's input set to BlackHole 2ch. By ear, on the call: "working brilliantly".

- BlackHole's input carried the cleaned sound at the level the tool reported sending
  (-57 dBFS in a quiet room).
- Over the first five minutes, 159 seconds of them with speaker sound: a steady 100
  to 101 blocks a second, no safety-cap triggers, no blocks replaced with silence, none
  dropped by `noirate-io`.
- The slowest block took 6.75 ms against a 10 ms budget; typical is under 1 ms. One
  outlier, cause not looked into.
- `noirate-io` filled in silence 15 times because no cleaned block was waiting: 14 in the
  first second after starting, 1 later. Each is at most one device callback, about
  10 ms. Starting with a block or two already queued should remove the first 14.

## Worse after Background Music was removed (2026-12-07)

The user reported the cleaned microphone as "a lot worse" than earlier in the day.
Background Music had been removed at about 20:54 to 20:56, so apps now play straight to
the speakers. The live session that was running (`2026-12-07_205448_live`) showed 764
safety-cap triggers, 17 "too loud" and 8 "broken stream" detections in its first 207 s,
against no triggers in any earlier session apart from 11 just after one wake.

**What went wrong: the microphone, for about 35 s, below the tool.** Between 82 and
118 s into the session (20:56:11 to 20:56:47) Core Audio stopped delivering the
microphone properly while the driver was removed:

- The microphone was silent (every sample zero, or about -90 dBFS) for 6.5 s of the
  30 s clip `2026-12-07_205621_problem-auto-broken-stream`, in runs of up to 270 ms
  and four whole seconds below -75 dBFS. In every other session the quietest second of
  the microphone was -55 to -62 dBFS, and on all 17 clips its quietest 10 ms block
  outside these moments was -52 to -77 dBFS. The user's voice was simply missing.
- noirate-io reported "gaps in the input from Core Audio" at those moments, and four
  seconds had only 53 to 80 blocks. Nothing was dropped or filled in by noirate-io:
  the whole device stalled.
- At the first gap (20.0 s into that clip) the microphone came back 26.3 ms later
  relative to the speaker feed: 46.0 ms before, 72.3 ms after, measured only over
  stretches where the microphone was live. The feed had zeros for 22 frames at the same
  instant, the microphone for 12981. noirate-io pads only the tap, and only by what a
  callback is short, so the shift is Core Audio's. The canceller found the new delay by
  itself: 32.7 dB of the speaker sound was removed between 20.5 and 21.4 s. By the next
  clip (`..._205819_...`, two minutes later) the lag was 46.0 ms again.
- One more gap at 200 s: 150 ms of silent microphone and a second of 65 blocks.

Since then (from 120 s to 775 s, the latest numbers read) the session matches the
earlier ones: with the speakers playing, the output is a median 22.9 dB under the
microphone (21.2 and 22.7 dB in the two long sessions before), no microphone second
below -62 dBFS, no cap triggers. Nothing showed whether the gaps were caused by the
driver removal itself or by something else at the same time.

**The 764 cap triggers were a symptom, not the fault.** While the microphone was
silent the canceller produced comfort noise, at most -59.8 dBFS in every triggered
block on the clips. Six dB over a silent microphone is far below that, so the cap
turned the noise down. Nothing audible was capped, and the cap is not what the user
heard. The 11 triggers after the wake and the 13 at the start of this session were
the same thing: the microphone delivers 100 to 150 ms of nothing when a session starts.

**Real stereo in the feed is not the cause, and separate left and right is right.** Since
Background Music went, the feed is wider (in speakers-only seconds the side signal is
within 2 dB of the mid, against 5 to 98 dB under it before). The canceller does use both channels, and does not
mix them: given (L, -L), which mixes to silence, it still removed 52.9 dB of a made-up
echo of L. It starts each stream in a one-channel mode and takes longer to learn
two different channels: about 12 s to pass 45 dB on made-up stereo, 4 s with one
channel. Replayed from a fresh start, speakers-only seconds from 5 s on:

| Clip | Stereo (default) | Mono | Left and right as mid and side | Left, then right, in two passes |
| --- | --- | --- | --- | --- |
| `..._205819_...` (after) | 21.4 dB quieter; 36.0 dB of the speaker sound removed | 15.1; 23.5 | 20.5; 28.0 | 17.6; 34.0 |
| `..._195431_...` (before, stereo) | 22.3; 36.0 | 19.8; 30.7 | 22.0; 35.3 | 22.9; 39.7 |
| First take | 15.6; 15.4 | 16.2; 14.8 | 16.5; 14.6 | 19.8; 14.4 |

"Removed" here is the leak measure with both channels as inputs (below). Nothing beat
the default clearly, and mono is clearly worse on the clip that matters, so the config
is unchanged. On `..._205819_...` the live output removed a median 43.8 dB per 2 s
window by the watcher's measure, in line with the clips from before (45.4 on the stereo
one, 37.6 to 59.8 on the others, 18.4 on the first take).

**Also seen.** The speaker sound at the microphone is about 4 dB louder for the same
feed level than before (median -1.6 against -4.2 to -7.2 dB), since the speaker volume
is now applied after the tap; in absolute terms it is no louder (median -36.9 dBFS
against -33 to -36). The lag is 46.0 ms, up from 45.2 to 45.4. Skipping silent
microphone blocks in the canceller was tried and rejected: after the dropouts it helped
in two stretches (by 7 and 34 dB) and hurt in one (by 47 dB).

**The leak check cannot see leftover sound that differs between left and right.** It
mixes the feed to one channel first. On `..._205819_...`, in windows where the user
talked over near-mono sound, it read 44 to 54 dB removed, and the same measure with left
and right as two inputs read 17 to 22 dB. That is still far over the 6 dB that counts
as a leak, so no detection would have changed, but with stereo now normal it should
become two-channel. Not done yet: its thresholds were set with the one-channel version.

**What changed (watching only; the sound is exactly as before).** The watcher now says
what happened instead of "too loud":

- Each second's metrics carry `mic_silent` (10 ms microphone blocks below -80 dBFS),
  `noirate_io_gaps` (gaps Core Audio left in the input, from noirate-io's report) and
  `capped_from_dbfs` (how loud the loudest block the cap turned down was before it did).
- "Broken stream" now includes a silent microphone after the first 2 s, and any input
  gap.
- A cap trigger counts as "too loud" only if what it turned down was above -50 dBFS.

On the clips: the "too loud" detections at the start of the 19:37 and 20:54 sessions
go away; `..._205621_...` gives 10 "broken stream" seconds naming the silent microphone
instead of 7 "too loud"; `..._205819_...` reports its 150 ms of silence; nothing changes
on the other 13 clips. The live tool picks this up at its next restart.

**What would settle the rest.** A clip of the next input gap with `noirate_io_gaps` in its
metrics would show whether the microphone falls silent at every gap or only while a
driver is being removed. A `mixed` take of wide stereo music, with the user talking from
a known second, would show how much of the user's voice the canceller takes away in
two-channel mode, which none of the clips can separate.

## The voice while music plays (2026-12-07)

The user reported that with music playing their voice "can sound a bit rough around the
edges and lossy", where the first test that day had sounded very good. Removing music
with nobody talking was fine (about 22 dB). What hurts is what the canceller's
suppression stage does to the voice. Tonight the music at the microphone was louder than
in the first test, with the speaker feed up to about -22 dBFS against about -37.

**How it was measured.** A `voice` take could not be used as it is (none exists), so the
user recorded 22 s of talking with the speakers silent (`..._213848_voice-alone`; its 16
s from 6 s on, after the feed went silent, are the clean voice: -36 to -43 dBFS a second,
peak -19.8). It was mixed in software with three real music-only stretches: the
problem take `..._212210_...` from 0 to 29.5 s and from 33 to 60 s (checked: music only,
apart from a short speech-like sound at 29.7 to 32.8 s, which is left out), and
`..._212444_...` from 6 to 30 s, quieter music. The voice keeps its own level and the
music in the microphone is turned to sit 12, 6, 0 and -6 dB under, at and over it
(power over the voice's 16 s, pauses included), the range seen between the first test
and tonight. Turning only the microphone's music down is what the Mac's volume does now,
since the tap is taken before the volume. Each case is run twice, voice flipped the
second time (the flip method, below), after running the music once first so the
canceller has learned the room as it has live. Speeds are per 10 ms block on this Mac.

Two things about WebRTC's module had to be found first:

- **It is not a plain wire even when it removes nothing.** With echo cancellation on and
  the speakers silent it delays the microphone by about 9 ms and changes its phase (its
  band-splitting filters), and every setting with any switch on removes everything above
  16 kHz. So the clean voice to compare against is the voice run through the default
  config with silent speakers, not the recording itself. Through that, the voice's
  energy is within 1 dB of the recording in every band.
- **The high-pass switch and the delay hint change nothing** while echo cancellation is
  on: every figure below came out identical with them.

**The measures**, all against that clean voice, over the 16 s:

| Measure | What it means |
| --- | --- |
| Voice lost | How much quieter the voice comes out, on average. |
| Speech moments cut by 6 dB | Share of the 20 ms moments with speech in them where the voice came out more than 6 dB (half as loud or less) under the clean one. This is "lossy": syllables and word ends dropping away. Worked out from the part of the output in step with the clean voice, band by band, so leftover music does not count. |
| Voice match | Scale-invariant signal-to-distortion ratio, per second with speech, median: how much of what comes out is the clean voice, against everything else (missing bits, distortion), in dB. 20 or more is close to clean; under 10 is clearly processed. "Voice match" uses the flip's voice part; "output match" uses the plain output, music leftovers included: what the call hears. |
| Music removed under the voice | dB of the music gone while the user talks. The flip's music part has voice in it about 22 dB under the voice (see "How the scores are worked out"). That leak is the voice times real gains, so per time and frequency the part in step with the clean voice is taken out, which removes half of the real leftover on average, and 3 dB is added back. On made-up signals this is exact without the canceller and lowers the floor by 9 to 11 dB with it (an echo 39 dB under the voice read 0.4 dB removed, where the flip alone read -8.7). |
| Music removed alone, in pauses | The same with nobody talking: before the voice starts, and in the voice's own pauses (100 ms pieces 30 dB under its loudest). |

**How bad it is (default config), music turned down at the Mac's volume:**

| Voice against music at the mic | +12 dB | +6 dB | 0 dB | -6 dB |
| --- | --- | --- | --- | --- |
| Voice lost | 2.6 dB | 3.9 | 5.9 | 10.7 |
| Speech moments cut by 6 dB (by 12 dB) | 35% (21%) | 50% (26%) | 66% (30%) | 86% (36%) |
| Voice match, median second | 5.8 dB | 3.3 | 1.6 | 2.1 |
| Output match | 3.3 dB | 1.6 | 0.3 | -1.4 |
| Lost by band, 100-250 / 1k-2k / 2k-4k / 8k-16k Hz | 1.9 / 5.0 / 5.1 / 11.5 dB | 2.9 / 6.8 / 8.3 / 14.9 | 4.3 / 8.6 / 11.4 / 17.4 | 7.0 / 11.0 / 14.2 / 18.4 |
| Music removed under the voice; alone | 12.9; 21.2 dB | 17.5; 21.8 | 21.3; 22.1 | 24.4; 22.0 |

So even with the voice 12 dB over the music, a third of speech moments are cut by half
or more, and the top of the voice (above 1 kHz, most of all above 8 kHz) goes first,
which is what makes it dull and broken. Tonight's clips put the voice between about 4
dB under and 2 dB over the music at the microphone, where it loses about 5 to 9 dB on
average and two-thirds to four-fifths of speech moments are cut. The first test had it
about 14 dB over: hence "very good" then. The cuts come and go every few tens of milliseconds (the gain jumps by 2 to
2.5 dB from one 10 ms step to the next on average), which is the roughness.

**It follows the feed, not just the music in the room.** With the music turned down 30 dB
in the microphone and the feed unchanged, 28 to 54% of speech moments were still cut.
Turning the feed down by the same amount as the music (music turned down in the app,
not the Mac) behaves erratically: 1 to 59% cut, case by case, because the canceller
stops working properly on quiet feeds. Scaling the feed down inside the tool does cut
less voice, but the canceller then stops removing the music (alone: 17, 13 and 4 dB
removed with the feed 6, 12 and 20 dB down). Not a fix.

**Music volume, as advice.** With the Mac's volume, from the table above: going from the
music 6 dB louder than the voice at the microphone to level with it brings the voice
lost from 10.7 to 5.9 dB and the moments cut from 86 to 66%; 6 dB lower again, 3.9 dB and
50%; 6 dB more, 2.6 dB and 35%. Past that it hardly improves (+18: 2.1 dB, 27%; +24:
2.0 dB, 25%): some damage stays whenever music plays. Each 6 dB down helps most where it
is loudest.

**What the existing settings do** (same cases):

| Setting | Voice lost, +12 / 0 / -6 dB | Moments cut by 6 dB | Music removed alone |
| --- | --- | --- | --- |
| Default | 2.6 / 5.9 / 10.7 | 35 / 66 / 86% | 21-22 dB |
| High-pass off, delay hint 0 or 46 ms | identical to the default | | |
| Noise suppression on (against the voice through it, silent speakers) | 2.1 / 7.3 / 15.9 | 32 / 71 / 92% | 33-34 dB |
| Gain control on | turned up 1 to 10 dB | 18 / 23 / 35% | 6-7 dB: the music comes back |
| Mono reference | 2.3 / 4.3 / 7.3 | 27 / 51 / 70% | 13.6 dB: music 8 dB louder |
| `output_gain_db` | only the level: the voice and the music move together | | |

None protects the voice without bringing music back.

**What was built: `protect_voice`, off by default** (`noirate.voice_guard`, and
`Pipeline`). With it on:

1. A two-channel adaptive filter of our own (partitioned-block, frequency domain, 160 ms,
   with the step size of SpeexDSP's canceller, which slows when a voice is present)
   predicts the music in the microphone and subtracts it. Alone it removes about 13 dB of
   the music in this room, at most (laptop speakers are not linear), and leaves the voice
   whole: voice match 20 to 33 dB, no moments cut.
2. A second copy of WebRTC's module, given a silent feed, runs on what the filter left.
   It has exactly the canceller's filtering and delay and suppresses nothing.
3. The output moves from the canceller's towards that copy while the voice clearly stands
   out; quickly in (half the way each 10 ms), slowly out (about 200 ms).

How "the voice stands out" is decided is the whole difference. Two ways were kept, so they
can be compared by ear: `"protect_voice": "eager"` blends when the voice stands 8 to 18
dB over the music the filter thinks it left; `"careful"` only when two witnesses agree,
each against its own level over the last 3 s (a 20th percentile, as noise-floor trackers
do): the filter's leftover over its prediction (10 to 20 dB over usual) and the
canceller's output over the microphone (4 to 8 dB over usual). With music alone both sit
at their usual level; a voice lifts both. If someone talks for 3 s without a pause the
usual levels rise and it backs off, towards the canceller.

| | Default | Careful | Eager |
| --- | --- | --- | --- |
| Voice lost, +12 / +6 / 0 / -6 dB | 2.6 / 3.9 / 5.9 / 10.7 | 1.6 / 2.3 / 3.3 / 6.3 | 0.3 / 0.6 / 1.1 / 2.2 |
| Moments cut by 6 dB | 35 / 50 / 66 / 86% | 22 / 29 / 39 / 55% | 2 / 6 / 11 / 23% |
| Output match | 3.3 / 1.6 / 0.3 / -1.4 | 9.2 / 7.7 / 5.8 / 3.7 | 22.2 / 18.0 / 13.2 / 8.4 |
| Music removed under the voice | 12.9 / 17.5 / 21.3 / 24.4 | 14.9 / 18.3 / 20.3 / 22.6 | 12.8 / 14.5 / 16.5 / 18.5 |
| In the voice's pauses | 18.6 / 21.3 / 22.9 / 23.0 | 13.6 / 19.0 / 21.8 / 23.0 | 9.1 / 15.3 / 20.4 / 22.3 |
| Alone, after learning | 21.2 to 22.1 | the same | 20.6 to 21.3 |
| Real clips, seconds of music alone, against the default | | +1.0 dB on average | +4.0 dB on average, up to +21 |
| Per block, average (worst) | 0.07 ms (0.14) | 0.42 ms (1.5) | 0.38 ms (1.2) |

The last but one row is on the real clips where the user talked over music (the first
take, `..._205819_...`, `..._212745_...`, `..._212210_...`, `..._212444_...`), played
from a fresh start: seconds the default's output counts as music only (under -52 dBFS).
There "eager" goes wrong: the filter's estimate of what it left misses the speakers'
distortion, so loud passages and the seconds just after it has learned the room look
like a voice. The mixes did not show this, because there the music had already been
learned and was turned down in the microphone with its distortion. "Careful" adds 1.0 dB
on average there, and single seconds up to 9 to 13 dB on two clips, which may be voice
the default had removed entirely (those clips have talking in them) or false triggers:
nothing can tell without listening. In seconds with talking, the output on the three
clips with real talking is 0.3 to 0.6 dB louder with "careful" and 0.7 to 2.2 dB with
"eager", about what the mixes predict for a voice well over the music.

Tried and dropped: the filter in front of the canceller (the canceller then removes 1.5
to 2.5 dB less music alone); a per-band floor on the canceller's suppression from the filter's
estimate (keeps the voice like "eager", but music alone only 16 to 17 dB removed, and 10
ms more delay).

**Not changed:** the default stays as it was, `protect_voice` is "off", and a config
without it has the same digest as before. `configs/protect-voice-careful.json` and
`configs/protect-voice-eager.json` are the default plus the setting (now links to the
profiles of the same names in the package; see decision 17). Recommendation for
listening first: "careful". It roughly halves the damage at tonight's levels (6.3 dB lost
and 55% of moments cut, against 10.7 dB and 86%) for about 1 dB more music when nobody
talks and a few dB more in the pauses between words. "Eager" sounds closest to the clean
voice under the mixes but lets music back on real loud passages.

**Files for listening** (git ignores `data/`): `data/listening/2026-12-07-voice-over-music/`.
Folders 1 to 4 are the first music stretch with the voice 12 dB over, 6 dB over, level
with and 6 dB under the music; 5 is the louder stretch with bursts, 6 the quieter music,
both at level; each has `clean-voice.wav`, the voice as the tool gives it with silent
speakers. Folders 7 to 10 are copies of real clips: the first take, two clips of talking
over music, and the problem take of music alone with one short burst. In each:
`mic.wav` (what the microphone heard), `listen-default-...`,
`listen-protect-voice-careful-...` and `listen-protect-voice-eager-...`. These replay from
a fresh start, so the first seconds are the canceller learning the room.

**Still open:**

- Listening: whether "careful" is better by ear, and whether the extra music in pauses
  is heard. Then whether it becomes the default. The recorded comparisons did not settle
  it, so both modes are now offered as profiles to try on real calls (decision 17).
  Settled by ear for now: Standard stays the default, and the profiles are switched
  from the command line only (decision 18).
- The extra seconds on the two real clips: voice or false trigger.
- "Careful" with noise suppression (the voice-safe copy then gets it too): not measured.
- `score.py` still has the old measures. The ones above (the clean voice through the
  module, moments cut, the in-phase music measure) live in a scratch harness and should
  move into it, with the voice-alone take turned into a proper `voice` take.
- The filter has not been tried through a change of speaker volume, headphones being
  plugged in, or a jump in the room's delay (46 to 72 ms was seen). It starts again by
  itself if its numbers go bad, and the blend falls back to the canceller when its
  witnesses disagree, but that is untested on real sound.
- **Other packages (read about, nothing installed):** no package with wheels for macOS on
  Apple silicon exposes WebRTC's suppressor settings. `livekit` (Apache-2.0) passes only
  the four switches to WebRTC. `pywebrtc-audio` 0.2.0 (Apache-2.0, arm64 wheels for
  Python 3.10 to 3.14) wraps AEC3 at 48 kHz but builds its config with the defaults and
  exposes only the delay, a noise level and gain control; it is the nearest to one that
  could expose the settings, but that would mean building it. `pyaec` 1.0.1 (wraps a Rust
  port of SpeexDSP's canceller, MIT, arm64 wheel) offers frame size and filter length,
  no suppression setting. Others found have no macOS arm64 wheel for current Python,
  only noise suppression, or offline adaptive filters (pyroomacoustics, adaptfilt,
  padasip). Building WebRTC from source (see "Things to try") remains the way to its
  suppressor settings.


### The maintainer's verdict by ear (2026-12-07)

One real recording, music at the usual call volume (speaker feed about -45 dBFS, the
voice about 10 dB over the music at the microphone), cleaned with each profile after a
one-minute warm-up on music recorded earlier the same evening:

| Profile | Music only, before speaking | While speaking |
| --- | --- | --- |
| Raw microphone | -43.5 dBFS | -35.1 dBFS |
| Standard | -56.0 dBFS | -36.7 dBFS |
| Protect voice (careful) | -47.8 dBFS | -36.2 dBFS |
| Protect voice (eager) | -51.8 dBFS | -35.9 dBFS |

By ear: "standard is by far the best"; both protected versions were leaky, though the
voice was a little fuller on them. **Standard stays the default.** At this volume it
already keeps nearly all of the voice (1.6 dB lost), so the protection has little to
give back and costs audible music.

Two weaknesses of the protection this showed:

- **It needs a stretch of music alone before it does anything.** Its own filter must
  first remove 6 dB of a microphone signal that is mostly speaker sound. In a 30 s
  recording with only 5 s before the voice started it never switched on, and the
  three profiles came out identical, sample for sample. A comparison on a short
  recording needs a warm-up, or it compares nothing.
- **It lets music through while it settles after a change.** The warm-up minute had
  been recorded at a different volume, and the 4 to 8 dB more music before speaking
  is at least partly that. Volume changes are normal use, so this is a real cost.

The roughness that started this was heard with much louder music (speaker feed up to
-22 dBFS). The advice that follows from all of it: keep the music low enough that the
voice is well over it at the microphone; each 6 dB matters.

## Choppy on a call, better after a restart (2026-12-08)

During the live session `2026-12-08_173632_live` the user switched Discord back to the
raw microphone: the other people on the call heard the cleaned voice as choppy and
broken, also while the user talked alone with the video they were watching paused.
Turning off Discord's own echo cancellation and noise suppression on the BlackHole
input did not help. Quitting and reopening the app at 18:40 did: the new session
(`2026-12-08_184046_live`) sounded clearly better. When the choppiness started within
the 64-minute session is not known. The user marked two minutes from the menu, at 18:31
and at 18:40.

**The stream was not broken.** Over the 64 minutes: no blocks dropped or replaced with
silence, no gaps in the input, no silent microphone and no cap triggers after the first
2 s, 99 to 102 blocks a second, and `noirate-io` filled in silence 3 times (one callback
each). The slowest block took 19.4 ms; 19 blocks were over 5 ms, 7 of them over 10 ms.
The microphone, the speakers and BlackHole were all at 48 kHz, and the combined device
has drift compensation on for BlackHole and the tap. Python used about 9% of a core.

**The cleaned sound in the clips is not broken where the user said it was.** Measured
on 10 ms moments:

- With the feed digitally silent and the user talking (8.8 s of the 18:31 mark), the
  output was a median 0.2 dB under the microphone; 6% of moments were more than 6 dB under.
- The speaker feed is everything the speakers play, so the other people on the call
  are in it: pausing the video does not make the speakers silent. In the 18:31 mark the
  feed switches between digital silence and -15 to -30 dBFS as people talk.
- Where the voice was clearly over the speaker sound (microphone over -35 dBFS and at
  least 10 dB over the feed, delayed 50 ms, plus the clip's median microphone-over-feed
  level in moments the output had removed by 25 dB or more), 14% of moments came out
  more than 6 dB under the microphone in the 18:31 mark, and 30% in the 18:40 mark,
  where the speakers played for the whole minute. This rough measure is not the one in
  "The voice while music plays", but the figures fit what that section found (35% of
  speech moments cut with the voice 12 dB over the music): known damage, not a new fault.
- Replaying the 18:40 mark through a fresh pipeline with the same config (digest
  `3e7d7efd42`) cut about as much: 27% of those moments by more than 6 dB, against
  30% live (17% and 19% by more than 15 dB). An hour-old canceller is not why the
  restart helped.

So what the call heard is not in `cleaned.wav`, and a fresh canceller changes nothing
measurable, yet the restart helped. A restart also rebuilds the combined device and
the path into BlackHole, and nothing records what Discord actually reads from
BlackHole. That is the main suspect, not proven: what was playing may also have
changed around the restart.

**The session started right after a wake.** The Mac woke from sleep at 17:36:20;
Discord opened and the session started 12 s later, so the combined device was built
moments after the wake. The 18:40 session was not started after a wake. One case: it
fits a cause tied to the wake as well as one that builds up over an hour of running.

**Two false alarms of "Voice being cut"** (17:36:44 and 18:09:29, both with the
speakers silent). The microphone carried a strong rumble under 100 Hz, 20 to 30 dB over
the speech bands, and the module took it out, as it should. From 100 Hz to 8 kHz the
output was within 0.5 dB of the microphone in both clips. The rule compares whole
levels, so the rumble counted as voice cut. It should compare the bands that carry
the voice (above 100 Hz). Not changed yet.

**What would settle it.** If it happens again: note how long the session had run and
whether the Mac had just woken (after a wake the live tool starts a new session folder,
so the folder's time shows it), mark it, and before restarting record a few seconds
of what BlackHole carries next to the live output. If those two differ, the break is
after the pipeline. Recording BlackHole records the user's voice, so it needs their
go-ahead each time. Long sessions with no wake, and sessions started just after a wake,
will show which of the two it follows.

**It happened again, and BlackHole was recorded (2026-12-08, 19:38).** The session
`2026-12-08_184046_live` (the one started by the restart above, no sleep since) had run
55 minutes when the people on the call said the voice was choppy again. With the user's
go-ahead, a throwaway recorder outside the repo (AVAudioEngine reading BlackHole's
input, 1 channel, float) took 20 s of what BlackHole carried, and a mark right after
saved the live output for the same seconds. Recordings, recorder and comparison scripts
are in `data/blackhole-checks/2026-12-08/`.

- **BlackHole had holes the output did not.** 250 runs of exact zeros, 252 to 321
  frames (5.2 to 6.7 ms) each, in pairs 21.3 ms apart, one pair every 160 ms: 1.48 s
  of the 20 s. 8 of them fell in speech. The same 20 s of `cleaned.wav` had none.
- **Nothing else differed.** The two lined up at one fixed offset for the whole 20 s
  (best match in every half second within ±40 ms was 0 ms), so no samples were lost or
  added; they were replaced with zeros in place. Outside the holes BlackHole matched the
  output (correlation 0.96 overall; gain -0.64 dB, about what 7.4% zeros takes away).
- **After a restart it was clean.** The app was quit and reopened at 19:43:13 and BlackHole
  recorded the same way at 19:43:28: no zero runs, gain 0.00 dB, correlation 1.000 in
  every half second. Same recorder, so the recorder is not what made the holes.

So the break is after the pipeline: in the path from `noirate-io` into BlackHole, or in
how BlackHole is read. It built up within a session that did not start after a wake,
and a restart clears it. When it started in those 55 minutes is not known; `noirate-io`
filled in silence at 18:41:47, 19:05:06 and 19:29:10 (5 times in that second), and
whether one of those set it off is not known either.

**What BlackHole does when a read gets ahead of the writes.** From BlackHole 0.7.1's
source (`BlackHole/BlackHole.c`, `BlackHole_DoIOOperation`; 0.7.2 changes only a build
setting): every write records where it ended (`lastOutputSampleTime`). A read whose
block reaches past that point gets the whole block as zeros, and the first such read
after a write also clears BlackHole's entire buffer, so audio written but not yet read
is lost to every reader, Discord included. BlackHole reports 0 latency and 0 safety
offset, so nothing holds readers back from the writes: if the writes land even slightly
late against where readers read, some reads overshoot. Reads and writes in different
block sizes would make that happen at a fixed spacing that repeats, as measured. The
sizes were not checked: `noirate-io` does not set its combined device's buffer size, the
recorder's was not read, and holes of 5 to 7 ms are shorter than a default 512-frame
block. The other way to get exact zeros there is the combined device writing them
(its resampler for BlackHole), which nothing above rules out. Late writes fit the
source; neither is proven.

Why the writes would land later after an hour is not proven either. `noirate-io` does not
write to BlackHole directly: it writes through the combined device, which runs on the
microphone's clock and resamples onto BlackHole's (drift compensation). The microphone
and speakers share one clock domain; BlackHole declares none (domain 0) and runs on the
Mac's host clock. If the drift compensation lets the write position slide against
BlackHole's own time, the margin shrinks over a session until reads overshoot, and a
restart rebuilds the combined device and the margin. The rates could not be measured
from outside: Core Audio gives a device's current time only to a process running audio
on it, and an extra reader on BlackHole can itself set off the clearing above.

**Ways out, none chosen yet.**

- Play to BlackHole with its own IO procedure on BlackHole's clock, outside the
  combined device, with a small buffer between the two clocks. Apps that play into
  BlackHole directly are its ordinary use.
- Make BlackHole the combined device's main sub-device, so its clock drives the
  aggregate, and drift-compensate the microphone and the tap instead.
- Build BlackHole with a non-zero `kLatency_Frame_Size` (a documented build option),
  which gives readers a margin. This means building third-party source.
- The maintainer's idea: Noirate's own virtual microphone (an Audio Server plug-in)
  if BlackHole cannot be fixed or patched. It would keep a margin and never clear the
  whole buffer, but it has to be installed with admin rights in
  `/Library/Audio/Plug-Ins/HAL`, which changes installing on another Mac.

Logging from inside `noirate-io` (its IO timestamps, BlackHole's time and processor
overloads, and holes in the BlackHole input stream the combined device already
delivers) would show when the margin goes and whether it slides or jumps.

**Option 2 chosen and tried first (2026-12-08).** `noirate-io` now plays into BlackHole
the way an ordinary app does: from an IO procedure of its own on BlackHole, on BlackHole's
clock, outside the combined device, which keeps only the microphone and the speaker tap.
That procedure tells Core Audio it uses none of BlackHole's inputs, so `noirate-io` no
longer reads them. The combined device did read them (BlackHole's input stream was part of
it, and ignored), on the drift-compensated timeline: it was itself an extra reader of the
kind above. Between the microphone's clock and BlackHole's sits a clock bridge: a
resampler that reads a few ppm faster or slower than it plays, steered by a slow control
loop that holds the queue at a target (details under "Between the two clocks"). It holds
35 ms on its own measure; the queue then averages about 24 ms, against 20 to 23 ms for the
old play queue in the same simulation, so the call should hear only a few ms more delay.
**Untested live:** whether the holes go, and how the bridge holds on the maintainer's Mac
over a long session, are for the next sessions' logs. The measurements above are from the
old path.

**First live run of the clock bridge (2026-12-08, from 21:00:44).** Session
`2026-12-08_210047_live`, first 42 minutes:

- Core Audio accepted that `noirate-io` leaves BlackHole's inputs unread (no warning
  line). Callbacks are 512 frames on the combined device and on BlackHole.
- Writes landed 10.3 to 10.5 ms ahead of BlackHole's clock in every minute's report: no
  slide. The held measure stayed between 34.4 and 35.4 ms against the 35.0 ms target.
- The minute lines' resampling rate ranged from -49 to +33 ppm. Most of that is the
  loop's proportional part reacting to fractions of a millisecond of queue (0.1 ms moves
  it about 13 ppm); the learned clock difference is not printed on its own.
- Four blocks took 10 to 15 ms to process; none caused silence.
- **It ran empty four times:** 21:04:34 (5 callbacks of silence, then 4 blocks dropped on
  resuming), 21:05:00 (2, and 1 block dropped), 21:07:47 (1) and 21:41:27 (1); the watcher
  saved takes at 21:04:44, 21:07:57 and 21:41:37. In each of those seconds Python cleaned
  100 or 101 blocks and none took over 1.6 ms, so the time was lost where nothing is
  measured: between `noirate-io` writing a captured block, Python reading it, and the
  cleaned block coming back. The old path filled in silence 3 times in 64 minutes, one
  callback each. Running empty costs more on the bridge, because it waits for its whole
  target and drops the backlog before playing again (at 21:04:34 about 50 ms of silence
  and 40 ms of sound skipped). The simulation behind the target predicted about one an
  hour.

**Not changed yet, on purpose:** reproduce it and find where the time goes first. The
obvious changes could make it worse: keeping the late blocks instead of dropping them
raises the delay until the loop works it off, and a larger target adds delay to every
call. What would show it: `noirate-io` timing each block's round trip (a captured block
written to Python until its cleaned block comes back) and logging the late ones, next to
what the rest of the Mac was doing at those moments.

**BlackHole recorded 74 minutes in (2026-12-08, 22:15).** Same recorder and comparison
as at 19:38 and 19:43, with the user's go-ahead (`data/blackhole-checks/2026-12-08/`,
take `2026-12-08_221551_problem-clock-bridge-test-blackhole-recorded-al`). **No runs of
exact zeros**, against 250 in 20 s at 19:38 on the old path, 55 minutes in. Every half
second matched the output with correlation 0.998 or better; the best alignment moved by
0.1 ms over the 20 s, as it should when the sound is resampled onto another clock. Writes
stayed 10.3 to 10.5 ms ahead of BlackHole's clock in all 74 minute reports. That is one
recording past the point where the old path broke; longer sessions and sessions after a
sleep will show whether it holds.

The run-empties went on: 8 times, 15 callbacks of silence in 76 minutes (21:04:34,
21:05:00, 21:07:47, 21:41:27, 22:01:54, 22:04:55, 22:06:34 and 22:06:35), with Python
under 2.3 ms a block every time and none inside the recording. The old path filled in 3
callbacks in 64 minutes, so the bridge runs empty more often than the old play queue did,
and each time costs more. The round-trip logging above is the next step.

**Round-trip logging added (2026-12-08); nothing about the sound changed.** `noirate-io` now
notes, in host time, when each block's capture callback began, when the writer had the block
all on standard output, when its cleaned block was all back, and when that was pushed into
the bridge (`BlockTimes`, the last 10 s, atomics only in the IO callbacks). Blocks pair by
order: Python writes exactly one cleaned block for each block it reads, in order (silence if
cleaning fails), and a block dropped on the capture side never reaches the writer. Each time
the bridge runs empty, the play callback notes what was queued then and one callback before,
and about a second later `noirate-io` describes it in a few lines with the time of day (see
"What the log shows" under "Between the two clocks"). Python's `metrics.jsonl` now also
says, per second, how long the loop waited for a block, its longest whole pass, its longest
time outside waiting and the pipeline, garbage collections, and the time the watcher and
saving took on their own threads. **What to look for after the next run-empty:** in the
lines listed one by one, which stretch grew for the blocks captured just before it. "to
written" growing means `noirate-io`'s writer (it polls the capture ring every 2 ms, and waits
when the pipe to Python is full); "through Python" growing, with Python's `read_wait_max_ms`
or `loop_max_ms` for that second also long, means Python got the block late or was busy
(compare `outside_pipeline_max_ms`, `gc_max_ms`, `watcher_ms`, `saving_ms`); "through Python"
growing while all of Python's numbers stay small means the time went in the pipes or in a
thread waking up late on either side. Blocks captured further apart than about 10.7 ms mean
the combined device's callback itself came late; a play callback much less than 10.7 ms after
the one before means the play side bunched up. The minute line shows slow round trips that
did not empty the bridge. Line the times up with `pmset -g log` and `log show`.

**First run with the round-trip logging (2026-12-08, session `2026-12-08_231357_live`, the
first 27 minutes).** The bridge ran empty twice, one callback of silence each, and both
times the time was lost inside Python's cleaning of one block:

- **23:15:23.813.** The two blocks captured 15.3 ms before it took 20.5 and 21.1 ms through
  Python (the second waited behind the first); the stretches before and after Python were
  normal. That second, Python's `slowest_ms` (the time `Pipeline.process` took for one
  block, normally about 1 ms) was 14.6 ms, `outside_pipeline_max_ms` 2.6 ms, no garbage
  collection, no saving, watcher 1.3 ms. The speaker feed was silent (-120 dBFS) and the
  microphone quiet (-57 dBFS), so the canceller had little to do. The block captured
  4.7 ms before it took 12.3 ms to be written, the longest of the session; at most two
  blocks (11.5 KB) were waiting in the pipe, which fits even its smallest buffer (16 KB),
  so a full pipe should not explain it. Both programs late at once hints that the Mac
  paused them, but it is one event.
- **23:22:14.053.** The two blocks captured 13.2 ms before it took 11.4 and 12.3 ms through
  Python; `slowest_ms` 11.1 ms, `loop_max_ms` 23.3 ms, no garbage collection, no saving,
  `outside_pipeline_max_ms` 0.7 ms. Music was playing, and the watcher was at its usual
  26 ms a second for that (on its own thread). Nothing else was late.

A third slow block (10.6 ms at 23:30:20) did not empty it. `pmset -g log` shows no sleep or
wake. Writes landed 10.3 to 10.5 ms ahead of BlackHole's clock in every minute; no gaps in
the play device's timing, nothing dropped, nothing replaced with silence. The smallest
spare before running empty in a minute ranged from 4.0 to 16.9 ms, so a block about 12 ms
late can empty it. These slow blocks are the ones noted as "slow blocks of 5 to 17 ms
every few minutes" since the start; they come with and without music, at no regular
interval. In the first run's 8 run-empties Python stayed under 2.3 ms a block, so those
lost their time somewhere else (unmeasured then); a pause of a whole program or of the
Mac would explain both.

**Why only sometimes is not known.** `Pipeline.process` does the same work for every block
in the standard profile: numpy steps on arrays of a fixed size and two calls into WebRTC's
canceller through LiveKit's library (each a request through its FFI layer). Either the
canceller sometimes does more inside, or the thread was not running for part of the block
(macOS gave the CPU to something else). **Next step, agreed with the maintainer
(2026-12-08), logging only:** time each block's `Pipeline.process` with the CPU time its
thread used (`time.thread_time`) as well as the clock (`perf_counter`), and add both for
the slowest block of each second to `metrics.jsonl`. CPU time far below the clock means the
thread was off the CPU. CPU time close to the clock means it was running the whole time:
either more work, or running slowly (a slower core or a lower clock speed), which this
alone does not separate.

## Leaving Discord out of the speaker feed (2026-12-18)

**Decided by the maintainer on 2026-12-18:** the speaker feed is everything the
speakers play except Discord's own sound. Discord removes its own sound from its
input itself (its Echo Cancellation switch), so removing it here as well was the
same work done twice. Until this change the feed held the other people's voices too,
and the canceller removed them from the microphone along with music and streams.

It ran first as a separate test app, on a call, before becoming the default the same
day. In that session the tap listed Discord's four processes as left out from the
start, and the microphone reached the output within 0.4 dB in its loud seconds.

What this trades, none of it measured yet:

- With no music playing, the reference is silent while others talk, so the canceller
  has nothing to act on and the voice passes as it does with silent speakers. Before,
  it was cut whenever the speakers played anything (see "The voice while music
  plays").
- While music plays, the others' voices in the microphone are not in the reference. To
  the canceller they are someone talking in the room, which is the case it removes
  music worst in.
- Discord has to remove its own echo from sound that has been through this tool:
  later than it expects by the tool's delay, and changed by the canceller while music
  plays.
- **Discord's Echo Cancellation has to be on**, or the others hear themselves. The
  README says so in its install steps.

**How it works.** `noirate-io stream --leave-out <bundle identifier prefix>` creates the
speaker tap excluding every process Core Audio lists whose bundle identifier starts
that way (`LeftOut` in `AudioIO`). `com.hnc.Discord` covers Discord, its other builds
and its helper processes; the one that plays a call's sound is
`com.hnc.Discord.helper.Renderer` (seen on Discord 0.0.428). The tap still only
listens: those programs play through the speakers as before.

- Core Audio only lists a program once it has opened a sound device, so the processes
  to leave out change while the tap runs. `noirate-io` is told when the list changes,
  looks once a second as well, and sets the tap's description again
  (`kAudioTapPropertyDescription`, which a live tap accepts; checked on macOS 27.3 with
  a tap that was created, changed, read back and removed without reading sound).
- After each change it reads the tap's own list back and says in the log what is left
  out: "The speaker feed leaves out programs whose bundle identifier starts with ...".
  If the tap does not take the change it says so once and keeps trying.
- Until a newly listed process is excluded (a second at most) its sound is in the feed.
- Python chooses what is left out (`paths.leave_out`, passed on by
  `helper.open_stream`): Discord by default, for `live` and `record` alike. The
  environment variable `NOIRATE_LEAVE_OUT` replaces the list (comma-separated
  prefixes), and its value `nothing` puts every program's sound back in the feed, for
  comparing the two or for a call app that does not remove its own sound.
- Other call apps are not left out: nothing is known here about how they treat their
  own sound, so theirs is still removed by this tool, as before.
- A session's `take.json` note says what was left out, because its reference is not
  everything the speakers played. Sessions and takes from before 2026-12-18 have no
  such note: their reference was everything, the others' voices included.

**Reading a session.** With the others talking and nothing else playing, the speaker
feed's level (`reference_dbfs` in `metrics.jsonl`) should be silence. If it is not,
Discord's sound is still in the feed.

## Decisions

1. **The canceller is WebRTC's**, through the `livekit` Python package
   (`rtc.AudioProcessingModule`). It runs at 48 kHz on 10 ms blocks. This is what the
   spike proved. It exposes four switches (echo cancellation, high-pass filter, noise
   suppression, gain control) and a delay hint.
2. **The reference is a tap on the real speaker device**, not on the default output.
   A virtual default output (Background Music) only forwards to the real device, so
   tapping the real one gives exactly what reaches the room. Left and right are kept
   separate. **Discord's own sound is left out of it** (amended 2026-12-18; see
   "Leaving Discord out of the speaker feed"): Discord removes that itself.
3. **One combined device** holds the microphone (its clock leads) and the speaker tap.
   Core Audio keeps them in step. **The cleaned sound is played from an IO procedure of
   its own on the play device**, on that device's clock, outside the combined device,
   through a clock bridge in `noirate-io` (amended 2026-12-08; see "Choppy on a call" and
   "Between the two clocks"). Until then the play device was a third member of the
   combined device, drift-compensated onto the microphone's clock.
4. **A small Swift program, `noirate-io`, does device work and nothing else.** All
   processing is Python. They exchange fixed 10 ms blocks over pipes (format below).
5. **One processing path.** Live running and replaying a recording go through the
   same `Pipeline` class with the same `Config`, so a score measured on recordings is
   a score for the live tool.
6. **The cleaned sound reaches Discord through BlackHole 2ch**, a virtual audio
   device: `noirate-io` plays into it, Discord uses it as its microphone.
7. **Safety rules**, so a bug cannot become a loud noise on the call:
   - Output is capped at 6 dB over the loudest the raw microphone has been in the
     last 0.3 s. A strict "never louder than the microphone" rule is wrong: where the
     speaker sound and the voice partly cancel in the air, correct output is briefly
     louder than the microphone.
   - If processed blocks stop arriving, `noirate-io` plays silence, never stale or
     partial data.
   - Samples are clamped to the valid range before they are played.
   - The speaker tap only listens. It never mutes or re-routes anything.
8. **Recordings never go into git.** They hold the user's voice, what they listen to
   and, in a call, other people's voices. They live in `data/`, which git ignores. Numbers
   (scores, configs) are committed, in `results/`.

9. **Problems are found, not invented** (decided 2026-12-07). The tool watches its own
   numbers for anything that looks like an error or a glitch, and only then, where
   saving sound is on (decision 10), saves the sound around that moment. Made-up test
   cases and settings comparisons are tools for checking a fix, not the source of what
   to fix.
10. **What is kept** (amended 2026-12-07). Numbers always: about 1 MB an hour. Sound
    only when the local settings file, `data/settings.json`, has `"save_clips": true`.
    Without it, as on a fresh install, the live tool saves no sound and holds none
    beyond the last 2 s the leak check reads; detections are still logged. With it on:
    clips around a detected problem, a moment the user marks by hand, and runs started
    with `--record`.
    - **Why off by default.** The clips are what drives finding problems on the
      maintainer's Mac, where the file turns them on. On anyone else's Mac they would
      quietly save recordings of that person's microphone and of the people they talk
      to.
    - **Only the file turns it on.** Nothing in the menu bar app or on the command line
      does: the app only reads the file, to decide whether to show "Save the last
      minute as a problem", and `mark` and `live --record` refuse with a sentence that
      names the file. `live` reads it once when it starts and says in one line whether
      saving sound is on.
    - **The file is the person's own.** It is in `data/` (in the standalone app, its data
      folder; see "Packaging as a standalone app"), which git ignores, so a choice
      made on one Mac is never published. It holds settings that do not change the
      sound, kept apart from `Config` so they never enter a config's digest or a score.
      It also names the profile `live` runs (decision 17): a choice between configs,
      never part of one.
      A missing file means the defaults; an unknown key or a value of the wrong kind is
      an error saying what to fix, as in configs.

    Recording everything would be about 1.4 GB an hour, and the speaker feed includes
    the voices of the people on the call. Clips have a hard cap on disk. Details under
    "What the app keeps on disk, and how it is cleaned up".

11. **It starts by itself** (decided 2026-12-07), through a small menu bar app that opens
    at login. Details under "Starting by itself".

12. **It is published on GitHub as open source under GPL-3.0-or-later** (decided
    2026-12-07). GPL-3.0 is what BlackHole's maker asks of projects that use it, and
    every Python dependency is Apache-2.0 or BSD-style and compatible with it. The
    public repository starts from a fresh history. Not the App Store (see "Licences
    and similar tools"). It is free and not for sale.

13. **The repository says plainly how it is made** (decided 2026-12-07): the code is
    written by AI; the maintainer decides what is built, makes the architectural
    decisions, reviews the work and tests it; clips of glitches on the maintainer's Mac,
    where saving sound is turned on (decision 10), are analysed with AI. The assistant
    instructions file is part of the repository.

14. **It is named Noirate and presented as a no-frills, set-and-forget daemon** (decided
    2026-12-07). The name is read as "no irate", with a nod to "narrate". The pitch: no
    echo of your music or stream on Discord and other call apps. Install once, it starts
    at login, wakes when Discord opens, and needs no window and no settings. Its only
    visible part is the menu bar icon. The README says what it does in its own terms and
    does not describe it by comparison with other tools. The command is `noirate`,
    the Python package `noirate`, the device program `noirate-io` and the app
    `Noirate.app` (bundle identifier `local.noirate.app`).

15. **The icon** (decided 2026-12-07) is a tile split down the middle, light on the left
    and dark on the right, with a dot at the centre: three rings on the light side and
    only the innermost carrying across to the dark side. Echo on one side, none on the
    other. `assets/icon.svg` is the drawing, `assets/app-icon.svg` the same with the
    margins macOS expects, and `assets/Noirate.icns` is built from that and copied into
    the app by `scripts/build-app.sh`.

16. **It is also released as a standalone app in a disk image** (decided 2026-12-07), so
    using it does not need the repository, Homebrew, Python or a compiler. The image
    is unsigned for now: opening it the first time means approving it under
    System Settings > Privacy & Security, and each new version asks for the two
    permissions again. Paying for Apple's developer programme would remove both, and
    would put the account holder's legal name in the signature; revisit if people use
    it. Details under "Packaging as a standalone app".

17. **The two ways of protecting the voice are offered as profiles** (decided 2026-12-07),
    so they can be judged on real calls: the recorded comparisons under "The voice while
    music plays" could not settle which is better by ear.
    - **What a profile is:** a named config shipped inside the package, with a short
      title and a sentence on what it is for (`noirate.profiles`). Three:
      `standard` ("Standard"), which is `src/noirate/default.json` itself, so its digest
      is the default's (3e7d7efd42); `protect-voice-careful` and `protect-voice-eager`
      ("Protect voice (careful)", "Protect voice (eager)"), the default plus
      `protect_voice`, in `src/noirate/profile-configs/`. They are package data, so a
      clone and the standalone app have the same ones; `configs/` links to them for
      `sweep` and `listen`, so there is one copy of each. A profile is only a choice
      between configs: nothing about it enters a config or its digest.
    - **Where the choice is stored:** `"profile"` in the local settings file
      (`settings.json` in the data folder, decision 10), next to `save_clips`. Missing
      file or key means `standard`, so a Mac that never chose one runs exactly what it
      ran before. An unknown name is an error listing the real ones. `live --config`,
      and `NOIRATE_CONFIG`, still win over it.
    - **Switching:** `noirate profile` shows the one in use and what each is for;
      `noirate profile <name>` writes the choice (keeping the file's other keys) and, if
      `live` is running, sends it SIGTERM: it stops as for Ctrl-C, and the menu bar app
      starts it again after its usual wait (2 s after a healthy run). The menu no longer
      offers them (decision 18).
    - **What is recorded:** `live` names the profile in its first lines, and each
      session's and each clip's `take.json` records `config_digest` and, when the
      config came from a profile, `profile`.
18. **Profiles are switched from the command line only** (decided 2026-12-07). After
    listening to the same recording cleaned with each profile ("The maintainer's verdict
    by ear"), the maintainer found Standard by far the best and both voice-protection
    profiles leaky. The menu's "Voice over music" submenu is removed, to keep the app
    no-frills (decision 14). The profiles stay, reachable through `noirate profile` and
    the `profile` key in the settings file, for anyone who wants to experiment and for
    future work on them.
    - **Removed with it:** what only the submenu used: `Profiles` in AppCore (titles,
      ticks), `Supervisor.restart` and its status line, and `profile --leave-running`,
      which let the app restart the tool itself after switching.
    - **Kept:** the app still reads `profile` in the settings file only to check it the
      way the tool does (`LocalSettings.profileNames`, which a Python test keeps in step
      with `noirate.profiles`), so a file naming a profile still shows "Save the last
      minute as a problem" when `save_clips` is true, and one the tool would refuse hides
      it. The app never passes a profile: the tool reads the file itself when it starts.

## How the pieces fit

```
speakers  <---- everything the Mac plays
    |  (tap, listen only)        microphone
    v                                |
 combined device, on the microphone's clock
    |
    v
 noirate-io  ---- 10 ms blocks: mic + left + right ---->  Pipeline (Python)
 (Swift)  <--- 10 ms blocks: cleaned ----------------  canceller, safety cap,
    |                                                  optional later stages
    |  clock bridge, then an IO callback of its own, on BlackHole's clock
    v
BlackHole 2ch  ---->  Discord's microphone
```

`noirate-io` runs two IO callbacks on two clocks: the combined device's, which captures,
and the play device's, which plays. They meet in the clock bridge (since 2026-12-08;
before, the play device was part of the combined device).

### Block format between `noirate-io` and Python

- `noirate-io stream` writes one line of JSON to standard output, then raw blocks.
  The line: `{"rate": 48000, "block": 480, "mic_channels": 1, "reference_channels": 2}`.
- Each block out is 480 frames of 32-bit little-endian floats, interleaved
  `mic, left, right`: 5760 bytes.
- With `--play-to <device uid>`, it reads blocks from standard input: 480 mono
  32-bit little-endian floats, 1920 bytes each, and plays them to that device.
- Everything a person should read goes to standard error.

### What `noirate-io` does at the edges

- **Stream order.** Core Audio lists a combined device's streams as its sub-devices in
  the order they were given, then the taps. `noirate-io` reads that order back from the
  device and stops if the counts do not match, rather than assume microphone first.
  (Probed 2026-12-07: Background Music, microphone and a stereo tap came out as 2, 1, 2
  channels.) Since 2026-12-08 the combined device holds only the microphone and the tap;
  any outputs it has (a headset microphone's own) are kept silent.
- **Where it will play.** `--play-to` refuses the speakers being tapped, the default
  output and the default alert output, so the cleaned sound cannot be sent somewhere
  that would be heard or fed back. It also refuses a device not running at 48 kHz.
- **When Python falls behind.** Up to 500 ms of capture is held; past that, whole
  blocks are dropped and counted, so the stream can have gaps after a stall. On the
  playing side at most 100 ms is queued; older whole blocks are dropped (see "Between the
  two clocks").
- **Exit codes.** 0 for a normal stop (a pipe closed, or a signal), 1 for a failure a
  person has to fix, with a sentence on standard error, 64 for bad usage, and 2 when
  the devices are not delivering sound right now, so waiting and starting again may fix
  it. It exits 2 if no callback arrives for 2 s from the combined device, or from the
  play device.
  `noirate live` itself exits 3 when another copy is already running, and 4 when there
  is no BlackHole device to play to, so the app can tell those apart from a failure.
  Every other failure of `live` exits 1.
- **What counts as "try again" (2).** No callbacks for 2 s; the combined device cannot
  be made, attached to or started; the play device cannot be attached to or started; no
  default microphone, or no speaker device, at the moment it starts. These are what a
  sleep, a wake or a device change looks like. Not 2: no microphone permission, the
  speaker tap cannot be made (the system audio permission), a device at the wrong rate,
  a device UID that was given and is not found, stream layouts that do not match. Those
  need a person, and waiting would only hide them. Python reads the code, not the
  sentence: `helper.DevicesUnavailable`.
- **Waits for the clock bridge's target before playing**, at the start and again after
  running empty (see "Between the two clocks"). Until 2026-12-08 it waited for two
  blocks, which removed the 14 gaps the first live session had in its first second.
- **Needs macOS 15**, for Swift's built-in atomics. The taps alone need 14.2.

### Between the two clocks

Decided 2026-12-08 with option 2 under "Choppy on a call". `ClockBridge` in
`audio-io/Sources/AudioIO/ClockBridge.swift`; the play device's callback is `PlayOutput`.

- **Why a bridge.** Cleaned blocks come back from Python at the microphone's pace, and the
  play device's IO callback takes sound at its own. BlackHole declares no clock domain and
  runs on the Mac's host clock; the microphone and speakers have their own. The two differ
  by an unknown, steady amount of some parts per million: at 100 ppm a plain queue would
  gain or lose 0.36 s an hour. Before, Core Audio's drift compensation absorbed this,
  inside the combined device.
- **How: a resampler that follows the difference.** The bridge reads its input a few ppm
  faster or slower than one input sample per output sample, at the clocks' difference, so
  while it keeps up it never drops or repeats a sample. Each output is the input
  interpolated at a position that advances by that rate, with a windowed sinc (Kaiser
  window, beta 8, 32 taps, tabulated at 256 positions between samples with linear
  interpolation between them). Against an ideal fractional delay it is within -75 dB at
  every position up to 20 kHz, -82 dB up to 16 kHz (worked out numerically on
  2026-12-08), and at a whole-sample position it copies its input exactly. 100 ppm off is
  a pitch change of 0.17 cents. Turned down: dropping or repeating single samples, which
  puts a step in the waveform each time (every 0.2 s at 100 ppm), and whole blocks, worse;
  cubic interpolation, which loses up to 3 dB at 16 kHz at half-sample positions, coming
  and going as the position drifts.
- **The control loop.** Proportional-integral, natural frequency 1/15 rad/s, damping 1, on
  a measure of the queue smoothed over 1 s. The integral learns the clocks' difference
  (at most ±500 ppm); the proportional part pulls the queue back after a disturbance. The
  rate is kept within ±1000 ppm (1.7 cents). It settles in about a minute; after that, in
  simulation, the learned difference was within 3 ppm of the true one and the rate
  within about 110 ppm of it (0.19 cents). It starts again from nothing each time
  `noirate-io` starts.
- **What it measures.** The queue (input not yet played) plus the time since the last
  block arrived, as frames, at most a capture callback and a block. Blocks arrive one per
  512-frame capture callback (two every 15th, since 512 is not a multiple of 480), and
  play callbacks take 512 frames on the other clock. Seen at play callbacks, the plain
  queue stays flat and then jumps by a whole callback each time the slowly drifting phase
  between the two cycles crosses over; the added term makes it continuous, so the jumps
  do not steer the rate.
- **Target and added delay.** The measure is held at the play callback plus the capture
  callback plus 656 frames: half a block for the 480-in-512 swing, 400 frames (8 ms) for
  Python's and the threads' jitter, and the kernel's 16 frames of look-ahead. With
  512-frame callbacks on both sides, Core Audio's usual size, that is 1680 frames, 35 ms.
  Chosen by simulating the two cycles with blocks arriving 0.2 to 2.6 ms after their
  callback plus a slow block of 5 to 20 ms about every 3 minutes, over seven simulated
  hours at clock differences from -300 to +300 ppm: 30 ms gave about 7 silence fills an
  hour, 35 ms about 1, 40 ms none; at 28 ms or less the phase alone makes fills, with no
  slow blocks at all. The same
  model of the old path gave 2 to 3 an hour, as the 64-minute session on 2026-12-08 had
  (3). The queue itself then averages about 24 ms over time, against 20 to 23 ms for the
  old play queue in the same model, and the kernel's look-ahead adds 0.33 ms: a few ms
  more delay on the call than before. Scripts and numbers were throwaway, not kept.
- **When it runs empty** the rest of the callback is silence, never a repeat, and it
  waits for the target again. Every callback of silence after the first start is counted,
  in the same sentence as before ("times silence was played because no cleaned block was
  waiting"), so `noirate_io_filled` means what it did. The kernel's left side restarts
  from silence, so nothing from before the gap is played again. Only whole blocks reach
  the bridge, as before: a partial block at the end of input is never played.
- **When too much is queued.** At a restart after running empty, where silence has
  already broken the sound (often because Python is catching up), whole blocks are
  dropped while the measure is a block or more over the target. While playing, the same
  if more than 100 ms is queued. Counted as "cleaned blocks dropped to keep the delay
  down".
- **Clamped twice.** Samples are clamped as they enter the bridge (NaN becomes silence)
  and as they leave it, since the kernel can overshoot full scale by a few percent.
- **Not a reader of BlackHole.** The play device's IO procedure is marked as using none of
  the device's input streams (`kAudioDevicePropertyIOProcStreamUsage`), so Core Audio does
  not read BlackHole's input for this process. If Core Audio refuses, `noirate-io` says so
  in one line at the start and carries on.
- **Built and rebuilt with the combined device.** The play device's IO procedure is made
  when `stream` starts and removed when it stops. Sleep, wake and device changes rebuild
  both the way they did: `noirate-io` exits 2 and `live` starts it again. The play device
  is started first and plays silence until the target is queued.
- **What the log shows.** At the start: both devices' callback sizes and the target.
  After 10 s and then every minute, one line: the rate correction in ppm (positive when
  the microphone's clock runs faster), the smoothed measure against the target, the least
  input to spare at the start of a play callback (how close it came to running empty),
  and the least time between a play callback starting and its output being due on the
  play device's clock (how far ahead of BlackHole's own time the writes land). In the
  once-a-second problem line, new: "gaps in the play device's timing from Core Audio",
  when its output time stamps skip.
- **Where each block's time went (since 2026-12-08, logging only).** Right after each
  minute line, one more: how many blocks came back from Python, the longest round trip
  through Python with the time of day its block was captured, how many took over 10 ms, and
  the longest "capture to written" and "back to pushed". After each run-empty, once the
  blocks around it are back (0.5 to 3 s later, at most three described at once), a few
  lines: when it happened (time of day, to the millisecond), what the play callback found
  queued and what the one before found, when the last cleaned block arrived before it and
  the next after it; the longest and median of each stretch over the 0.5 s before it; then
  each block captured from 100 ms before to 30 ms after it, one per line. Made-up examples
  (in the log each line starts with `noirate-io: `):

  ```
  Blocks in the 60 s to 22:07:00.118: 5622 came back from Python; the longest round trip through Python was 3.9 ms (the block captured at 22:06:12.402), and 0 were over 10 ms; the longest from capture to written was 2.4 ms, and from back to pushed into the clock bridge 0.0 ms.
  The clock bridge ran empty at 22:06:34.512: the play callback found 7.9 ms queued for a callback of 10.7 ms, and the one 10.7 ms before had found 18.6 ms. The last cleaned block had arrived 32.9 ms before; the next arrived 6.3 ms after.
  In the 0.5 s before it, 47 blocks were captured: capture to written took at most 2.1 ms (median 0.9), the round trip through Python at most 31.0 ms (median 1.8), back to pushed at most 0.0 ms (median 0.0).
  Blocks captured from 100 ms before it to 30 ms after, by when they were captured (ms from the run-empty):
    -36.1 ms: 0.8 ms to written, 1.7 ms through Python, 0.0 ms to pushed (pushed at -33.6 ms)
    -25.4 ms: 0.9 ms to written, 31.0 ms through Python, 0.0 ms to pushed (pushed at +6.5 ms)
    -14.7 ms: 1.1 ms to written, 20.1 ms through Python, 0.0 ms to pushed (pushed at +6.5 ms)
  ```

  "Capture to written" is `noirate-io`'s writer thread (and waiting for room in the pipe);
  "through Python" is everything from the block being on the pipe to its cleaned block being
  read back: both pipes, Python's loop, and both threads waking up; "back to pushed" is the
  reader handing it to the bridge.
- **How this squares with "no processing in `noirate-io`".** That rule keeps everything
  that shapes the sound in `Pipeline`, so a replay scores exactly what runs live. The
  bridge does not shape the sound: it carries samples from one clock to another, as Core
  Audio's drift compensation did before, outside our code. Its only effects are a rate
  change of a few ppm and an interpolation error under -75 dB, it takes nothing from
  `Config`, and a replay has no second clock to bridge. It is device work.

### What a live session leaves behind

- Every session gets a folder in `data/sessions/` with `metrics.jsonl` (one line a
  second: levels of the raw microphone, the speaker feed and the cleaned output,
  safety-cap triggers, blocks processed, blocks replaced with silence, the slowest
  block, blocks `noirate-io` dropped) and, when it stops, a `take.json` of kind `session`.
- Where the loop's time went, in the same line (since 2026-12-08, for "Choppy on a call";
  `slowest_ms` is only the pipeline). All in ms, the longest in the second unless said:
  `read_wait_max_ms`, waiting for a block from `noirate-io` (normally up to about 10.7 ms,
  one capture callback); `loop_max_ms`, a whole pass from asking for a block to asking for
  the next, everything included; `outside_pipeline_max_ms`, a pass less its wait and its
  pipeline time: handing the cleaned block to `noirate-io`, the rolling buffer, levels,
  clips, marks, the metrics line and the watcher hand-off; `gc_collections` and
  `gc_max_ms`, Python's garbage collections (`gc.callbacks`; one holds every thread, the
  loop's included, whichever thread set it off); `watcher_ms` and `saving_ms`, the total
  time the watcher's checks and saving problem takes took on their own threads, finished
  since the line before (they share the interpreter with the loop, so the loop may have
  waited for them). A pass's numbers count in the line written after it ends, so the time
  a line takes to write shows in the next. The watcher does not use these fields.
- Nothing else, unless `data/settings.json` turns saving sound on (decision 10). With
  it off, the only sound in memory is the last 2 s of microphone, speaker feed and
  cleaned output, for the leak check; `events.jsonl` still lists every detection, each
  with `started_clip` false, and `metrics.jsonl` is the same as with it on.
- The session's own sound is written only with `--record`, which is refused while
  saving sound is off. If the process crashes mid-session those WAV files have wrong
  headers, because they are only finalised on a clean stop.
- With saving sound on, `mark` copies the last 60 seconds out as a `problem` take in
  the corpus without stalling the loop. With it off, `mark` does not ask the live tool
  and says saving sound is off, naming the file; a mark signal that reaches the live
  tool anyway saves nothing and says the same.
- A dry run (`live --dry-run`) captures, cleans and logs but plays nowhere. Measured
  on 2026-12-07: 99 to 101 blocks a second, slowest block 0.95 ms, nothing dropped.
- While Discord's input is BlackHole 2ch and the live tool is not running, Discord
  hears nothing at all. Start the tool first, or switch Discord back to the microphone.
- Known wart: `noirate-io devices` lists the default outputs (Background Music) as places
  to play to, though `stream --play-to` refuses them.

**When the devices stop (2026-12-07).** The Mac went to sleep during a call. noirate-io
stopped ("the combined device stopped delivering sound") and `live` exited 1 after 279
s. The app's restarts at 19:14:09, 19:14:44, 19:19:55 and 19:24:16 each reached
"Streaming." and failed the same way within 2 to 3 s, in moments the Mac was briefly
awake, so the app's wait grew to 30 s. The restart at the real wake (19:36:59) failed
too and the next worked at 19:37:30: Discord heard nothing for about half a minute after
the Mac woke. Plugging in headphones or changing a device would do the same.

Now `live` does not exit for this. When noirate-io exits 2, the session ends as if
stopped (its `take.json` is written), it says the devices stopped and that it is
waiting, and it starts noirate-io again every 2 s. The devices count as back only once
the first block arrives, since noirate-io can say "Streaming." and still get nothing; tries
that get no sound leave no session folder. When they are back it says so and starts a
new session folder with a fresh `Pipeline`, because the canceller's state is stale
after a gap. While waiting it says "still waiting" at most once a minute, with
noirate-io's last sentence, and noirate-io's own lines are not passed on from each try, so a
long wait does not fill `data/app.log`. The pid file is held throughout. Ctrl-C or
SIGTERM while waiting stops within a quarter of a second and exits 0. A `mark` while
waiting saves nothing and says so (with saving sound off it says that instead). A dry
run does the same. Every other failure exits 1 as before. Not yet seen through a real
sleep and wake.

For `record`, "silent speakers" means no 10 ms block of the feed above -80 dBFS.

### Takes

A take is a folder: one recording and what is known about it. Live sessions are saved
in the same shape, so anything recorded can be replayed.

- `mic.wav`: raw microphone, mono, 48 kHz, 16-bit.
- `reference.wav`: speaker feed, stereo, 48 kHz, 16-bit.
- `cleaned.wav`: what the pipeline produced at the time, if anything.
- `take.json`: kind, when, a note, labelled time ranges, and the config and code
  version that produced `cleaned.wav`. Takes the live tool writes (sessions and
  problem clips) also record the config's digest (`config_digest`) and, when it came
  from a profile, the profile's name (`profile`).

Kinds:

- `echo`: the speakers play, nobody talks. Real room, real speakers.
- `voice`: someone talks, the speakers are silent.
- `mixed`: both, recorded together, with ranges labelled (quiet until 10 s, and so on).
- `problem`: saved with `mark` when something sounded wrong live.

### What the app keeps on disk, and how it is cleaned up

Decided 2026-12-08. Everything the app writes by itself is in its data folder (`data/` in
the repository, `~/Library/Application Support/Noirate` for the standalone app), and is
listed in `KINDS` in `src/noirate/storage.py` with its rule; a new kind of file means a new
entry there. `live` applies the rules at the start of each session and once an hour while it
runs, on a thread of its own (never the audio loop), and says in the log what it deleted.

| What | Where | Rule |
| --- | --- | --- |
| Session folders | `sessions/<date>_<time>_live/` (or `_dry-run`) | 200 MB for all together; past that the oldest go first. Never the running session. A session holding a recording (`live --record`) is neither counted nor deleted: the cap is for the logs (about 2 MB an hour), and a recording was asked for. |
| Problem takes | `corpus/<date>_<time>_problem.../`, with any `replay-<digest>.wav` that `noirate replay` wrote into one | 500 MB for all together; past that the oldest go, clips saved automatically before ones the user marked. Also checked after each save. |
| Python's compiled files | `python-cache/` (standalone app only) | Deleted once their source is gone (an older or moved copy of the app), or, checked by the app's own Python, when made by another Python version. |
| Notes left by `mark` | `live-marks/` | Deleted when over a day old (`live` reads each within a second, and all of them as it starts). |
| The app's log | `app.log` | Kept under 1 MB by the menu bar app itself (`LogTrim` in AppCore). |
| The pid file | `live.pid` | Removed by `live` as it stops; a stale one is replaced. |
| Settings | `settings.json` | Never touched. |
| Other takes | `corpus/` (echo, voice, mixed from `noirate record`) | Never touched. |

**Only what is positively Noirate's is deleted.** A folder counts only if its name matches
the pattern Noirate gives it and it holds Noirate's marker file (`take.json` in a take,
`metrics.jsonl` in a session, which is made as the session starts). Inside it, only the
files Noirate writes there are deleted, by name, the marker last so a clean-up cut short is
finished next time; the folder goes only if that leaves it empty. A file someone put there
stays, so does the folder, and the log says which file was left and that it was not made by
Noirate (once: without its marker the folder is not looked at again). Caps count only
Noirate's own files, so such a file never makes Noirate delete more of its own. Links are
never followed, and nothing outside the data folder is deleted.

**No separate manifest.** The folder layout and `take.json` are the record of what is
Noirate's. A second copy of those facts, a list of files written, could drift from the disk:
a crash between writing a file and recording it, or files deleted by hand. Revisit if the
app ever writes outside its data folder.

## Starting by itself

`Noirate.app` is a menu bar app with no window. It does no sound work: it starts
and stops the same `noirate live` that runs from Terminal, and keeps it running.

- **Why an app and not a script run at login.** macOS ties microphone and system
  audio permission to the app that asks. Run from Terminal, the permission is
  Terminal's. An app of its own gets its own prompts, once, and shows up under
  System Settings > Login Items, where it can be switched off.
- **Opens at login**, registered with `SMAppService`.
- **Only runs the tool while Discord is open**, by default: it starts `live` when
  Discord launches and stops it when Discord quits. With Discord closed the microphone
  is closed, nothing is listened to and nothing can be saved. A menu switch,
  "Only while Discord is open", turns this off so it runs all the time.
- **Keeps it running.** If `live` stops by itself while it should be running, the app
  starts it again, waiting 2 s, then longer each time up to 30 s. If another copy is
  already running (started from Terminal), it waits and tries again. Sleep, wake and
  device changes no longer stop `live`: it waits for the devices itself (see "When the
  devices stop"). If BlackHole is missing (`live` exits 4), it says so and tries again
  every 30 s, a wait that does not grow: installing BlackHole takes a person, and the
  app should notice soon after they have.
- **Menu:** what it is doing in one line (idle, running, restarting, BlackHole missing,
  or what went wrong); "Get BlackHole…", shown only while BlackHole is missing, which
  opens https://existential.audio/blackhole/ in the browser; "Save the last minute as a
  problem", which runs `mark`, shown only while `settings.json` in the data folder
  turns saving sound on; the Discord switch; "Quit". No profiles: they are switched
  from the command line (decision 18). The app reads that file when it opens and each
  time the menu opens, and never writes it. A missing file means saving off; an
  unreadable file, or one the tool would refuse, hides the save item. No menu item
  turns saving sound on.
- **What it runs:** `.venv/bin/noirate live` in the repo, whose path is written
  into the app when it is built; or, in the standalone app, the Python inside it (see
  "Packaging as a standalone app"). It does not call `uv` or the network at login.
  Output goes to `app.log` in the data folder (`data/` in the repo), kept under 1 MB.
- **Built and installed by `scripts/build-app.sh`** into `~/Applications`, signed
  ad hoc. Rebuilding the app changes its signature, so macOS asks for the two
  permissions again; changing the Python code or `noirate-io` does not.
- The app's logic (when to start, stop, wait and retry) is in a library with tests,
  driven by fakes; the app itself is a thin shell around it.
- The two permission prompts come when the tool first starts, which is when Discord
  is first open, not when the app opens.
- "Discord open" means the Discord app is running; closing its window does not count.
- It registers to open at login only if it never has, so switching it off under
  Login Items sticks.
- If the app is force-quit, the tool it started may keep running. The next launch
  then shows "another copy" until that one is stopped.
- The tool only rebuilds `noirate-io` when a file under `Sources/noirate-io` or
  `Sources/AudioIO` is newer than the binary, so changes to the app never cause a
  compile at login.

## Installing on another Mac

`scripts/install.sh` takes a Mac with only the cloned repository to a working tool.

- **It checks first and changes second.** It lists what is present and what is
  missing, says what it is about to do, and asks once before doing it. `--check` only
  reports; `--yes` does not ask. Running it again is safe.
- **What it installs:** `uv` and BlackHole 2ch through Homebrew, the Python packages
  from `uv.lock`, `noirate-io` built from source, and the menu bar app through
  `scripts/build-app.sh`.
- **What it will not install by itself:** Homebrew and Apple's command line developer
  tools have their own installers. If one is missing it prints the exact command and
  stops; run that, then run the script again. Homebrew counts as missing only when
  `uv` or BlackHole 2ch still has to be installed, so a Mac that got `uv` another way
  is not sent to install Homebrew for nothing. It checks the developer tools with
  `xcode-select -p` before running `swift`, because `swift` on a Mac without them
  opens Apple's install dialog.
- **What it refuses:** macOS older than 15. On an Intel Mac it warns that nothing has
  been tested there and carries on only with `--allow-intel`.
- **It never builds over a running tool.** If Noirate, or a `noirate-io stream`
  started from Terminal, is running and `noirate-io` or the app has to be built, it stops
  and asks for it to be quit first. Steps that build nothing (`uv`, BlackHole) go ahead.
- **Exit codes:** 0 done; 1 a step failed, named, with the command to run to see why;
  2 stopped because something needs the person first, or `--check` found something
  missing; 64 bad usage. It stops at the first failing step.
- **Tested without installing anything:** `tests/test_install_script.py` runs it
  against stub commands on `PATH`. `NOIRATE_BLACKHOLE_DRIVER` and
  `NOIRATE_APPLICATIONS` move the two fixed places it looks. Not yet run on a
  clean Mac.
- **It ends with the steps only a person can do:** reboot if BlackHole was just
  installed, open Noirate once, allow the microphone and system audio prompts, and
  set the call app's input device to BlackHole 2ch.
- Homebrew cannot pin versions. The script was written against BlackHole 2ch 0.7.1.

## Packaging as a standalone app

`scripts/build-release.sh` builds `dist/Noirate.app` with everything inside it and
`dist/Noirate-<version>.dmg` around it. The version comes from `pyproject.toml` and is
written into the app's `CFBundleShortVersionString` and `CFBundleVersion`. The script
runs in steps and stops at the first that fails, naming it.

- **What is inside the app:**
  - `Contents/MacOS/Noirate`, the menu bar program, and `Contents/MacOS/noirate-io`,
    both compiled in release mode.
  - `Contents/Resources/python`: CPython 3.14, copied from the python-build-standalone
    build that `uv` manages (relocatable). Trimmed: headers, man pages, pkg-config
    files, the static-library folder, Tcl/Tk and tkinter, IDLE, turtledemo, ensurepip,
    pip, the pydoc and `-config` scripts, every `__pycache__`, and
    `libpython3.14.dylib`, since the interpreter has the standard library built in and
    the shared library is only for programs that embed Python. `uv` writes its own
    install folder into `_sysconfigdata`; the build puts back the build's `/install`.
  - `Contents/Resources/python-packages`: exactly the packages in `uv.lock`
    (`uv export --frozen --no-dev`, wheels only, hashes checked) and the `noirate` wheel
    built from the repository, which carries the default config. Removed: numpy's own
    test suite, console scripts, and `direct_url.json` (it names the build folder).
  - `Contents/Resources/licences`: `NOTICES.txt`, listing each component with its
    licence, and the licence texts from each package's metadata and from inside the
    packages (livekit's lists WebRTC and the libraries in its native library), CPython's
    `LICENSE.txt` and this project's `LICENSE`.
  - `Contents/Resources/Noirate.icns`.
- **Two ways the app can run**, decided by `ToolCommand` in AppCore from Info.plist.
  With `NoirateRepo` (written by `scripts/build-app.sh`) it runs `.venv/bin/noirate`
  in that repository, as before: that is for development. Without the key it is
  standalone and runs `Contents/Resources/python/bin/python3 -m noirate live`, in its
  data folder, with this environment added to the usual small one: `NOIRATE_DATA` (the
  data folder), `NOIRATE_IO` (the bundled `noirate-io`), `PYTHONPATH` (the bundled
  packages), `PYTHONPYCACHEPREFIX` (`python-cache` in the data folder),
  `PYTHONNOUSERSITE=1` and `PYTHONSAFEPATH=1` (only what was bundled is imported). A
  repository key that is there but unusable is reported as before, never taken to mean
  standalone.
- **How the tool is told where things are** (`noirate.paths`). Unset or empty means the
  default, so a clone behaves exactly as before.

  | Variable | What it moves | Default |
  | --- | --- | --- |
  | `NOIRATE_DATA` | Sessions, the corpus, `settings.json`, `live.pid` and `live-marks` | `data/` in the repository |
  | `NOIRATE_IO` | The noirate-io program. Used as it is and never built; a missing one is an error naming the variable. | `audio-io/.build/release/noirate-io`, rebuilt when its sources are newer |
  | `NOIRATE_CONFIG` | The config `live`, `replay` and `score` use without `--config`; for `live` it also wins over the chosen profile | `src/noirate/default.json`, which `configs/default.json` links to; for `live`, the chosen profile's config (decision 17) |

  `python -m noirate` is the same as the `noirate` command. `code_version` runs git
  only when there is a `.git` beside the package: on a Mac without Apple's developer
  tools, `/usr/bin/git` opens their installer. Without one, takes record `null`.
- **Where a standalone copy keeps things:** `~/Library/Application Support/Noirate`
  holds what the repository's `data/` folder holds in development (session logs,
  `settings.json`, any clips, the pid file, `app.log`) and Python's compiled files.
  Nothing is written inside the app: its signature covers every file in it. The
  Discord switch is kept in `~/Library/Preferences/local.noirate.app.plist`, as before;
  the chosen profile, in `settings.json` in the data folder.
- **BlackHole stays a separate install.** It is a system audio driver. `live` exits 4
  when it finds none; the app then says so in its status line, shows "Get BlackHole…",
  which opens BlackHole's download page, and tries again every 30 s. It does not install
  it. Each try shows "Running" for the second or so it takes to find BlackHole missing.
- **Signing:** ad hoc. Every Mach-O file inside is signed first (24 in 0.1.0: the
  interpreter, `noirate-io`, the `.so` and `.dylib` files), then the app, and
  `codesign --verify --deep --strict` must pass.
- **Nothing personal in the image.** The build stops if any file in the app names the
  build machine's home folder. Swift compiles with `-file-prefix-map` and the two
  binaries are stripped of their debug map (symbols stay), because both otherwise carry
  the build folder.
- **The image** (lzma-compressed, HFS+, volume "Noirate <version>") holds the app, a
  shortcut to the Applications folder, and `Read me first.txt` with the first-run
  steps: drag to Applications, approve it under Privacy & Security, install BlackHole
  and restart, open it, allow the two prompts, set the call app's input; where it keeps
  things and how to remove it.
- **The build never touches a running tool:** it compiles into `audio-io/.build-release`
  and writes only under `dist/` (intermediates in `dist/.work`, removed at the end),
  both ignored by git. It installs a Python with `uv` only if `uv` has no 3.14.
- **Measured on 2026-12-07 (0.1.0):** the app is 66 MB and the image 19 MB. The largest
  parts are the interpreter (18 MB), livekit's native library (17 MB) and numpy
  (14 MB). The bundled Python, in a clean environment with the variables the app sets
  and a scratch data folder, ran `--help`, `devices` and a 5 s dry run: 100 to 101
  blocks a second, slowest block 1.44 ms, nothing dropped, nothing written into the app.
- **Not yet confirmed**, until it is opened from the image on a Mac: the "Open Anyway"
  approval, the two permission prompts naming Noirate when its Python and `noirate-io`
  ask, opening at login, and the BlackHole status and menu item.
- **Licences still to complete:** `NOTICES.txt` names the libraries built into this
  Python (OpenSSL, SQLite, libffi, mpdecimal, Expat, xz, bzip2, Zstandard, HACL*) with
  their licences, but their texts are not copied, because uv's Python does not include
  them; python-build-standalone lists them. Add them before a wider release.


### First real launch of the standalone app (2026-12-07)

Version 0.1.0, copied into /Applications on the maintainer's Mac (not downloaded, so
macOS's "Open Anyway" step was not exercised).

- It ran the tool from inside its own bundle, kept its data in
  `~/Library/Application Support/Noirate`, asked for the two permissions under its
  own name, and both the microphone and the speaker feed arrived: 100 blocks a
  second, no gaps, slowest block 2.7 ms in the first half minute.
- **Registering to open at login failed**: "The operation couldn't be completed.
  Operation not permitted". macOS still held a login record for the same app at its
  earlier location (`~/Applications`, the copy built from the repository), which had
  just been deleted.
- **After a restart it did not open.** The only login record (`sfltool dumpbtm`)
  still pointed at the deleted `~/Applications` copy, so macOS had nothing to open.
  Fixed by hand: the old entry was removed and `/Applications/Noirate.app` added under
  System Settings > General > Login Items & Extensions. After the next restart the
  app opened by itself about 15 s after boot, and `app.log` shows no registration
  error. So the cause was the stale record, not the copy being in /Applications.
  Anyone moving the app should remove its old Login Items entry. The app does not
  yet notice a record that points at a missing copy.
- Still untried: the "Open Anyway" step on a downloaded copy, and a Mac without
  BlackHole.

## Getting better over time

The loop, driven by real use. Steps 2 to 5 need saving sound turned on in
`data/settings.json` (decision 10), as it is on the maintainer's Mac; without it only
step 1 runs.

1. **Watch.** While the tool runs live, each second's numbers are checked for the
   signs of a problem listed below. Every detection is a line in the session's
   `events.jsonl`, with the numbers that triggered it.
2. **Clip.** A detection saves the 30 seconds around it (20 before, 10 after) as a
   `problem` take: raw microphone, speaker feed, what was sent, and why it was saved.
3. **Review.** `noirate events` lists what was caught, most recent first. Clips
   are listened to and replayed to see what went wrong.
4. **Fix and confirm.** A change to the settings or the code is replayed over the
   clips it is meant to fix (`replay`, `listen`, `sweep`), and over the older clips to
   see nothing got worse. Numbers go to `results/history.jsonl`.
5. **Tune the watching.** A detector that fires on things that sound fine, or misses
   something the user heard, gets its threshold changed here, with the clip that showed it.

With saving sound on, the user can also save a moment by hand with
`noirate mark "what I heard"`.

### Watching for problems

The thresholds are starting values, set from the first take and the first live
session. They are constants in `watch.py`; change them there and here together.

| Sign | What it means | Starting rule |
| --- | --- | --- |
| Speaker sound in the output | The canceller is leaking: speaker sound that was in the microphone is still in what was sent. | Over a 2 s window, less than 6 dB of the speaker sound in the microphone was removed, for 2 windows in a row. Not judged in the first 5 s of a session, when the speakers are silent, when the feed cannot be found in the microphone, or when the speaker sound is more than 13 dB under the rest of the microphone. |
| Voice being cut | The output is much quieter than the microphone although nothing is playing. | Speakers silent for 2 s, microphone above -45 dBFS, cleaned more than 6 dB below it, for 2 s in a row. |
| Too loud | Something made the output jump. | The safety cap turned down a block that was above -50 dBFS before it did, or a cleaned sample above -1 dBFS that is also more than 1 dB above the loudest raw microphone sample of the same second. Cap triggers on quieter blocks are the canceller's comfort noise over a silent microphone (2026-12-07). |
| Broken stream | Sound was lost or late. | Any block replaced with silence, any block dropped by `noirate-io`, a second with fewer than 98 or more than 102 blocks, or silence filled in by `noirate-io`, a gap Core Audio left in the input, or a microphone block below -80 dBFS (it delivered nothing). The block count, filled-in silence and a silent microphone are not judged in the first 2 s, while the stream is starting: the first second of the 18:27 session on 2026-12-07 had 93 blocks with nothing lost, and was caught as a false alarm before this exception was added; every session starts with 100 to 150 ms of silent microphone. |
| Slow | Processing is close to its 10 ms budget. | A block that took more than 5 ms. Logged only: it never starts a clip. |

Tuned after the first 45 minutes of real use (2026-12-07), which saved 12 clips, 11 with
nothing wrong to hear. Three were "too loud" at 0.0 dBFS, but each time the raw
microphone had itself peaked at -0.8 to 0.0 dBFS and the cap had not triggered: the voice was
loud, the input clipped, and the output only matched it. Eight were "slow", blocks of
5.1 to 14.0 ms with nothing audible; the one slow block that did lose sound was caught
as "broken stream" too, so slow blocks are still logged but no longer clipped.

How the leak is measured (2026-12-07). The first idea, checking whether the speaker
feed can still be matched in the output with the `lag_ms` clarity figure, does not
work: on the first take, while someone talked, the raw microphone scored 12 to 78 and the
cleaned output 8 to 77, so no threshold separates a leak from a working canceller.
The rule instead measures how many dB of the speaker sound in the microphone are gone
from the output, counting only the part of each signal that follows the speaker feed,
so a voice does not count as leaked sound.

| Signal | dB of speaker sound removed |
| --- | --- |
| First take, cleaned, speakers only | 24 to 40 |
| First take, cleaned, talking over the speakers | 12 to 17 |
| Raw microphone (a full leak) | 0 |
| Made-up leaks of 25, 50, 70 and 100% | 12, 6, 3 and 0 |

A loud voice over quiet music drowns the measure, which is why windows where the
speaker sound is far under the rest of the microphone are not judged.

Rules for clips:

- Clips are saved only while saving sound is on (decision 10). With it off nothing
  starts a clip and none is counted against the limits below; the loop keeps a 2 s
  buffer for the leak check instead of the two-minute one clips are copied from.
- One clip covers everything detected inside its 30 seconds. At most one clip a minute,
  and at most 20 a session; further detections are still logged.
- Clips are `problem` takes in `data/corpus/`, with the detection in `take.json` and
  the moment labelled.
- All `problem` takes together may use 500 MB: see "What the app keeps on disk, and how
  it is cleaned up".
- `mark` saves the last 60 seconds (only with saving sound on).
- Checking runs on its own thread, off the audio loop. The leak check costs 22 to 30 ms
  of that thread per window. **To watch:** one dry run with the check running every
  second showed a single 21 ms block; a test with made-up blocks showed no added
  delay, so the cause is not known. The "slow" sign will show whether live sessions
  get slow blocks they did not have before (the first live session, without the
  watcher, had one 6.75 ms block in five minutes). If they do, move the watcher to its
  own process.

What is written where:

- `events.jsonl` in the session folder: one line per detection with `time`,
  `elapsed_s`, `sign`, `detail` (a sentence), `numbers` and `started_clip` (always
  false while saving sound is off). Created empty at the start, so an empty file means
  nothing was caught. `noirate events` ends with a line saying there are no clips
  when the settings file has saving sound off.
- `metrics.jsonl` also carries `peak_dbfs` (loudest cleaned sample that second),
  `mic_peak_dbfs` (loudest raw microphone sample that second),
  `noirate_io_filled` (times `noirate-io` played silence because no block was waiting),
  `noirate_io_gaps` (gaps Core Audio left in the input, as `noirate-io` reported them),
  `mic_silent` (10 ms microphone blocks below -80 dBFS) and `capped_from_dbfs` (the
  loudest block the cap turned down, as it was before; -120 when it did not trigger).
- A clip's `take.json` has `source` ("auto" or "marked"), `session`, and `events`, each
  with `at_s`, its position in seconds from the clip's start. These keys are written
  only when set; older `take.json` files still load.
- The block-count rule skips the part-second at the end of a session.

### Scoring with known answers

Still available for checking a change, not the driver. Mixing an `echo` take with a
`voice` take in software gives a microphone signal where both parts are known. Running
the pipeline twice, once with the voice flipped upside down, separates what is left of
each: adding the two outputs cancels the voice, subtracting cancels the stream.
`sweep` runs configs over the corpus and appends to `results/history.jsonl`; a config
becomes the default only if no clip gets clearly worse and it sounds better by ear.

### How the scores are worked out, and where they stop being reliable

- **Stream figures are averaged per second**: each second counts once, and digitally
  silent seconds are skipped. This is the 18.2 dB of the first take; one average over
  the same seconds would give 20.6. **Voice lost is one average over the whole
  overlap**, because per second the pauses would measure room hiss, not the voice.
- **Mixing:** the voice starts half-way through the echo take, so the first half
  measures the stream alone. If the sum would pass full scale both are turned down
  together, because clipping breaks the flip.
- **The flip method has a floor when echo cancellation is on** (made-up signals,
  2026-12-07). The canceller treats echo plus voice and echo minus voice slightly
  differently, so some voice leaks into the "what is left of the stream" figure, about
  22 dB below the voice whatever the real leftover is. "Stream under voice" therefore
  tops out near 22, 28 and 34 dB at voice levels 0, 6 and 12 dB over the echo. A figure
  near those means "at least this good", not a measurement.
- **Voice lost reads high on made-up signals** (3.6 to 8.8 dB, and 2.5 dB with almost
  no echo). How much is the canceller and how much the method is not settled; real
  `voice` takes and listening will tell.
- Nothing has been scored on real `echo` or `voice` takes yet: none exist. A real voice
  over real music was measured on 2026-12-07 outside `score.py`, with better measures:
  see "The voice while music plays".

### Things to try, roughly in order

- Noise suppression after the canceller (first take: 27.8 dB quieter against 18.2,
  voice level unchanged). Needs more takes and a listening check before it is the default.
- A gate that closes fully when only leftover speaker sound remains.
- Following the speaker volume, so a volume change does not briefly leak.
- Louder music, where laptop speakers distort and plain subtraction falls short.
- DPDFNet (the fast-dpdfnet build) as a last stage on the cleaned signal.
- Building WebRTC's canceller from source, which exposes many more settings than the
  four switches. Started on 2026-12-07 and set aside: it means downloading and
  compiling a large third-party codebase, which has to be agreed before it is done.

## Licences and similar tools (checked 2026-12-07)

- **BlackHole is GPL-3.0.** Its README: "You can use BlackHole as long as your app is
  also licensed as GPL-3.0. For all other applications please contact Existential
  Audio directly." BlackHole is installed separately through Homebrew, the tool only
  plays sound into it, and this repository holds none of its code. Because the tool is
  published, it is licensed GPL-3.0-or-later as that asks (decision 12). The other
  options were to ask Existential Audio or to ship a virtual microphone of our own.
- **Similar tools exist, as small one-person projects on GitHub**, none tried here:
  Loopbacker (JacobCoffee/loopbacker; own virtual microphone, echo cancellation off by
  default, FSL-1.1-MIT), Echoless (Haor/echoless; the closest to this design, plays into
  BlackHole, MIT), VoiceBridge (bryantpa/voicebridge; SpeexDSP, own virtual microphone,
  experimental, MIT), Anti-Bleed_mic (not validated on hardware) and, found later,
  Unbleed (AndBobsYourUncle/unbleed). Nothing equivalent was found in the App Store, in
  Homebrew, or from Rogue Amoeba, Elgato, Ecamm or SteelSeries. Loopbacker and
  VoiceBridge show a virtual microphone without BlackHole is practical.
- **The App Store is not an option as built:** a virtual microphone needs a system
  audio driver, which a sandboxed App Store app cannot install. Tools like this are
  distributed as notarised downloads or through Homebrew.

## Known limits

- Laptop speakers distort when loud; distortion cannot be subtracted, only suppressed.
- The reference is taken before the speaker volume is applied, so a volume change
  needs a moment of re-learning.
- Discord's own sound is left for Discord to remove. With its Echo Cancellation switch
  off, the other people on the call hear themselves.
- Headphones make all of this unnecessary: with no speaker sound there is nothing to cancel.
- Reading the microphone through Core Audio does not raise the permission prompt by
  itself; without permission it delivers silence. `noirate-io` asks explicitly. Terminal
  needed a restart after permission was granted.
