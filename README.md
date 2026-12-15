# nightschool-harness

Do a task once with Claude Code. Overnight, Claude Code teaches a small local model to do the same kind of task on its own, by
building a **harness** around it: the instructions, the steps, the tools and the checks. The model itself is never fine-tuned.
The next morning the small model does that kind of task on your laptop, without Claude, and without your files leaving the machine.

Which model runs and with which settings is the job of the companion repo,
[nightschool-engine](https://github.com/vedanthshenoy/nightschool-engine). It writes the model profile this repo reads.

## How a night works
Claude is the teacher, the small model is the student.

1. **Capture.** Hooks record a Claude Code session: your prompt, a snapshot of the folder before, and the result Claude reached.
2. **Elephant.** Claude reads the finished session and writes a task card: goal, steps, conventions, what done means.
3. **Goldfish.** The student reads only the card and says what it would do. Each gap it shows gets fixed in the card.
4. **Examiner.** A separate Claude call writes hidden tests and new variants of the task. A test counts only if a correct
   solution passes, the untouched folder fails, and 4 plausible wrong results planted by Claude fail too. A test that lets a wrong
   result through is rewritten.
5. **Goal loop.** Claude writes the harness, the student tries, every eval is scored, and Claude changes one thing about the biggest
   gap. A change is tried on the step it touches first, then on full runs, and kept only if it brings the student closer to the goal.
6. **Confirm.** Variants the builder never saw, with Claude switched off. Ready means the `must` part of the goal: by default 3/3 on
   the original and at least 8/9 unseen, each run finished by the student itself. Then the loop keeps working on the `want` part.

Stopping at a usage limit or at the deadline is safe: the next night continues from the same state.

## Result so far
`harnesses/messy-csv-month-group-summary-json/`: summarize a messy CSV (mixed date formats, thousands commas, truncated rows) per
month and category into JSON. Nine harness versions, each with the reason it was kept or rejected in the git history. Version v009
is promoted: **3/3 on the original task, 9/9 on unseen variants, Claude off, 3.9 minutes per run**, on a 4B model on a laptop GPU.

## Commands
| | |
|---|---|
| `uv run nightschool hooks <folder>` | capture Claude Code sessions started in one folder |
| `uv run nightschool install` | capture every project and run nightly, 01:00-07:00 (`--undo` removes it) |
| `uv run nightschool queue` | captured sessions |
| `uv run nightschool night --until 07:00` | learn the queued tasks now |
| `uv run nightschool report` | what changed and how well it works |
| `uv run nightschool eval <task>` | every harness version against the goal |
| `uv run nightschool eval add <task> "<rule>"` | your own rule, turned into a test every run must pass |
| `uv run nightschool run "<prompt>" --folder <f>` | do a task locally, no Claude |
| `uv run nightschool discover` | tasks you keep asking for |
| `uv run nightschool profile` | learn lasting preferences from your corrections, locally |

## Evals and the goal
`evals/<task>/goal.yaml` is yours to edit. Besides correctness, the loop judges what you would notice: details you stated that were
ignored, needless questions, a final message whose numbers or files do not exist, leftover code, stray files, edited inputs, and
minutes per run. Your own rules live in `evals/<task>/rules/`. The task files themselves stay in `data/`.

## The model
The student is any model llama-server can run. Its profile (model file, server, context, flags, sampling) is read from
`$NIGHTSCHOOL_PROFILE`, or `engine/profile.json`; relative paths are taken from `engine/`. Make one with nightschool-engine:

```
nsengine pick                                    # which model fits this laptop
nsengine get <repo> --quant <quant>
nsengine tune <model.gguf> --nightschool <this repo>/data --profile <this repo>/engine/profile.json
```

`tune` replays the student's own recorded requests, so the settings are chosen on real traffic. Runs made with different profiles
are kept apart (`runs-<profile name>/`) and never compared with each other: a faster model is not a better harness. After changing
the model, let a night confirm the harness on it before trusting it. The profile in `engine/` is the one the result above was
measured with (a 2.53 GB Qwen3.5-4B mix with drafting, from nightschool-engine's case study).

Both repos take the same GPU lock (`$NIGHTSCHOOL_GPU_LOCK`, default `~/.nightschool-gpu.lock`), so a benchmark never runs during a night.

## Safety
- Student and harness code run in WSL under bubblewrap: no network, no Windows drives.
- Sessions that used a browser, pushed, deployed or sent anything are never replayed.
- `run` works on a copy. Your folder changes only if every step succeeded, and edited files are backed up.
- Transcripts, snapshots and the profile of your preferences stay in `data/`, which git ignores. Key-shaped strings are removed before
  anything is sent to Claude, but the filter is pattern-based, so do not rely on it for unusual secrets.

## Layout
`nightschool/` code, `harnesses/<task>/` learned harnesses, `evals/<task>/` goals and rules, `engine/` the model profile,
`pilots/` a test task, `tests/` tests (`uv run pytest`).

Needs Windows with WSL Ubuntu (`bubblewrap`, `python3-pytest`, an `nsbox` user), Claude Code, and llama.cpp.
