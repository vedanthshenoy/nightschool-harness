# Nightschool

Do a task once with Claude Code. Overnight, Claude Code builds a **harness** that lets a small local model do the same kind of task
alone. No fine-tuning: only the instructions, steps, tools and checks around the model change.

## Commands
| | |
|---|---|
| `uv run nightschool hooks <folder>` | capture Claude Code sessions started in one folder |
| `uv run nightschool install` | capture every project and run nightly, 01:00-07:00 (`--undo` removes it) |
| `uv run nightschool queue` | captured sessions |
| `uv run nightschool night --until 07:00` | learn the queued tasks now |
| `uv run nightschool report` | what changed and how well it works |
| `uv run nightschool eval <task>` | every harness version against the goal |
| `uv run nightschool eval add <task> "<rule>"` | your own rule, turned into a test that every run must pass |
| `uv run nightschool run "<prompt>" --folder <f>` | do a task locally, no Claude |
| `uv run nightschool discover` | tasks you keep asking for |
| `uv run nightschool profile` | learn lasting preferences from your corrections, locally |

## A night
1. **Elephant**: Claude reads the finished session and writes a task card.
2. **Goldfish**: the student reads only the card and says what it would do. Gaps get fixed.
3. **Examiner**: a separate Claude call writes hidden tests and new variants. A test counts only if a correct solution passes, an
   untouched folder fails, and 4 plausible wrong results planted by Claude fail too. A test that lets one through is rewritten.
4. **Goal loop**: Claude writes the harness, the student tries, every eval is scored, and Claude changes one thing about the biggest
   gap. Changes are tried on the changed step alone first, then on full runs, and kept only if they get closer to the goal.
5. **Confirm**: variants the builder never saw, with Claude switched off. Ready means the `must` part of the goal: by default 3/3 on the
   original and at least 8/9 unseen, each run finished by the student itself. The loop then keeps working on the `want` part.

## Evals and the goal
`evals/<task>/goal.yaml` is yours to edit. Besides correctness, the loop judges what you would notice: details you stated that were
ignored, needless questions, a final message whose numbers or files do not exist, leftover code, stray files, edited inputs, and
minutes per run. Your own rules live in `evals/<task>/rules/`. The task files themselves stay in `data/`.

## The model
`engine/profile.json` says which model and settings the student uses. `engine/NOTES.md` has every measurement. In short: a 2.53 GB mix
calibrated on your own runs and sessions, with more bits where layers are sensitive, plus drafting from text already in the conversation
and from the model's own draft layer: 65 instead of 35 tokens per second, about 1 GB of RAM instead of 2.2 GB. The old profile is in
`engine/profile-q4km.json`. Runs of different profiles are never compared with each other.

Stopping at a usage limit or the deadline is safe: the next night continues from the same state.

## Safety
- Student and harness code run in WSL under bubblewrap: no network, no Windows drives.
- Sessions that used a browser, pushed, deployed or sent anything are never replayed.
- `run` works on a copy. Your folder changes only if every step succeeded, and edited files are backed up.
- Transcripts, snapshots and the profile stay in `data/`, which git ignores. Key-shaped strings are removed before anything is sent to
  Claude, but the filter is pattern-based, so do not rely on it for unusual secrets.

## Layout
`nightschool/` code, `harnesses/<task>/` learned harnesses, `engine/` model profile and the [speed brief](engine/BRIEF.md), `pilots/` test task.

Needs Windows, WSL Ubuntu with `bubblewrap` and `python3-pytest`, an `nsbox` user in it, Claude Code, and a llama.cpp build in `engine/bin`.
