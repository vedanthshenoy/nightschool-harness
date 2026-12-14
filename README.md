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
| `uv run nightschool run "<prompt>" --folder <f>` | do a task locally, no Claude |
| `uv run nightschool discover` | tasks you keep asking for |
| `uv run nightschool profile` | learn lasting preferences from your corrections, locally |

## A night
1. **Elephant**: Claude reads the finished session and writes a task card.
2. **Goldfish**: the student reads only the card and says what it would do. Gaps get fixed.
3. **Examiner**: a separate Claude call writes hidden tests and new variants. A test counts only if a correct solution passes and an
   untouched folder fails.
4. **Build and repair**: Claude writes the harness, the student tries, Claude sees the raw failures and makes one change at a time. A change
   is kept only if the score goes up. After three failures in a row it must change strategy.
5. **Confirm**: variants the builder never saw, with Claude switched off. Ready means 3/3 on the original and at least 8/9 unseen.
   An attempt counts only if every hidden test passes and the student finished by itself, because unfinished work is never handed over.
6. **Review**: Claude reads finished results for what tests miss, such as leftover code. A fix must pass everything again to be kept.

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
