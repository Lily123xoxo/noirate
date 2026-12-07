# Working in this repo

Standing instructions for anyone working in this repository, person or AI assistant.
The code here is written by AI under the maintainer's direction (see the README), and
this is the file an AI coding assistant reads first.

Read [DESIGN.md](DESIGN.md) first. It holds the decisions, the block format between
the two halves, the take format and the safety rules. When a decision is made, write
it there in the same change.

## Rules

- **One processing path.** Anything that changes the sound goes in `Pipeline`, driven
  by `Config`, so live running and replay stay identical. No processing in `noirate-io`.
- **Safety rules in DESIGN.md are not optional.** Output cap, silence when blocks stop,
  clamped samples, a tap that only listens.
- **Never play sound, and never record for longer than a test needs, unless the person
  whose Mac it is asks for it.** Tests use made-up signals or existing takes in `data/corpus/`.
- **Recordings stay out of git.** They go in `data/`. Do not copy sound anywhere else.
- **Dependencies are pinned.** Python through `uv.lock` (`uv add`, never pip). No new
  dependency without a reason written in DESIGN.md.
- **Don't download and build third-party source** without the maintainers agreeing
  first (see "Things to try" in DESIGN.md).

## Checks before calling something done

```sh
uv run pytest
uv run ruff check && uv run ruff format --check
swift build --package-path audio-io && swift test --package-path audio-io
```

## Style

- Python: type hints, docstrings that say what and why, `ruff format`. Line length 100.
- Swift: Swift 5 language mode, no third-party packages, comments where Core Audio is
  doing something non-obvious.
- Messages a person reads (errors, command output) are plain sentences that say what
  to do next.
