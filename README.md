# etarange

Run a long job outside your terminal or AI coding session, watch it in its own window, and get an honest time range
instead of a made-up number.

![etarange demo — start a job, close the terminal, the window keeps counting](https://raw.githubusercontent.com/MelihcanTheGreat/etarange/main/docs/demo.gif)

```
┌──────────────────────────────── etarange #7 ────────────────────────────────┐
│ dub episode 12                                                    | running │
│                                                                             │
│ ██████ ██████ ██████ ██████ ██████ ░▒▓█▓▒ ░░░░░░ ░░░░░░ ░░░░░░ ░░░░░░       │
│ 5/10  50%  part_05.wav                                                      │
│                                                                             │
│ elapsed  6m 12s                                                             │
│ left     4-7 min  ends 15:02-15:05                                          │
│ last log [5/10] part_05.wav                                                 │
└─────────────────────────────────────────────────────────────────────────────┘
```

- **Survives.** Closing the terminal, the IDE or the agent session does not end the job. Closing the window doesn't either.
- **Honest.** Time spent loading a model is not mistaken for pace, waiting for you does not count, and when there is
  too little to go on it says "too early to estimate".
- **Live.** The range is recalculated all the time and narrows as the job goes on.
- **Learns.** Repeat a job and its earlier runs sharpen the range.
- **Local.** No network requests, no telemetry, one dependency ([rich](https://github.com/Textualize/rich)).

## Install

Needs Python 3.11 or newer.

```
uv tool install etarange
```

`pipx install etarange` works as well, and so does `uv tool install .` in a checkout of this repository. With uv you do
not need Python beforehand; it fetches one.
Close the etarange window before upgrading, because Windows locks files that are in use.

## Use

```
etarange run --name "dub episode 12" -- python dub.py episode12.txt
```

A window opens and you get a notification when the job ends, fails or needs you. There is only ever one window: jobs you
start while it is open show up in it, and it stays for the next one until you press Enter or close it.

| Command | |
|---|---|
| `etarange run [--name N] [--no-window] [--no-notify] -- COMMAND` | start a job |
| `etarange watch [ID]` | follow it live, the newest by default |
| `etarange list` | all jobs |
| `etarange logs ID [--path]` | its output, or where the file is |
| `etarange stop ID` | end it and everything it started, nothing else |
| `etarange update ...` | report progress from inside the job |
| `etarange eval` | how good were the time ranges so far? |

The command is started directly, not through a shell. For pipes and the like, name the shell yourself:
`etarange run -- cmd /c "dir | sort"`.

A job is `running`, `waiting for you`, `may be stuck`, `done`, `error` or `stopped`. A job that crashes at 90% is an
`error`, never `done`.

## Progress

**Automatic.** tqdm bars, `12/40`, `5 of 10`, `35%` and `%35` are found in the output. Dates, versions, paths, retries and
the like are ignored; when in doubt, nothing is shown.

**Exact.** Print one line per finished unit, from any language:

```
::etarange:: 5/10 part_05.wav
::etarange:: [Encode] 2/10            a named step
::etarange:: 5                        total unknown, so no percentage
::etarange:: waiting Approve the storyboard?
::etarange:: resumed
```

or call `etarange update 5/10 --step Encode --message "part 5"`, `etarange update --waiting "Approve?"` and
`etarange update --resume` from inside the job.

**None.** Then earlier runs of the same job are used, and without those only the elapsed time is shown. "The same job"
means the same name in the same folder.

## How good are the ranges?

The goal is that the real end falls inside about 80% of the time. `etarange eval` checks that on your own finished jobs,
using only what was known at each moment. During development:

| | end inside range | mean error* | simple average* |
|---|---|---|---|
| 5 real workloads of 12-27 s, first run | 84% | 9.9% | 18.2% |
| the same, second run | 98% | 2.3% | 19.7% |
| simulated shapes not used for tuning, first run | **69%** | 10.1% | 15.4% |
| the same with 5 earlier runs | 78% | 5.3% | 27.1% |

\* of the job's duration. "Simple average" is elapsed / done × remaining.

tqdm's own estimate is better than the simple average because it follows the recent pace. On the first run of a job, the
middle of our range is about as accurate as tqdm's number (10.1% against 10.2% on the shapes not used for tuning). What
etarange adds is the range itself and, from the second run on, its memory: with 5 earlier runs, 5.2% against 13.2%.

So a first run of an unusual job misses the goal. The worst cases are jobs that keep slowing down faster and faster (34%)
and jobs with unannounced work after the last unit (49%). `python tests/scenarios.py` prints all of it.

## Limits

- Developed and tested on Windows 11. The tests also pass on macOS and Linux in CI, but **nobody has used it there by
  hand yet**. There, `run` does not open a window; use `etarange watch` in another terminal.
- Some programs end everything they started when they close, and Windows does not always allow a way out. etarange notices
  this and warns when the job starts. Shutting down the computer ends jobs too.
- Programs that hold back their output report late. Python is told not to (`PYTHONUNBUFFERED`, `PYTHONIOENCODING=utf-8`,
  unless you set them); others may need `etarange update`.
- Jobs cannot read from the keyboard.
- "May be stuck" is a guess from silence and processor use.
- `stop` asks first (Ctrl+Break, or SIGTERM) and ends the job after three seconds, so files may be incomplete.

## Your data

Everything stays in one folder and nothing is written into your projects:

- Windows: `%LOCALAPPDATA%\etarange`. Python from the Microsoft Store redirects this; `etarange logs ID --path` shows the
  real place.
- macOS: `~/Library/Application Support/etarange`
- Linux: `~/.local/share/etarange`

Set `ETARANGE_DATA_DIR` to use another folder. To delete a log, delete its file in `logs`. To delete everything, remove the
folder while no job is running and the window is closed. The sender name of notifications on Windows is kept in the
registry; remove it with `reg delete HKCU\Software\Classes\AppUserModelId\etarange`.

**Logs are the raw output of your command, including any secret it prints.** In the stored command line, names, messages and
notifications, common secret formats are masked, but no list of formats is complete. Pass secrets through environment
variables.

## Coding agents

There is a skill for Claude Code and a snippet for `CLAUDE.md` or `AGENTS.md` in
[integrations](https://github.com/MelihcanTheGreat/etarange/blob/main/integrations/README.md).

## Development

```
pip install -e ".[dev]"
python -m pytest
```

Next: notifications through Telegram.

If etarange saved you some waiting, a star helps others find it.

## License

[MIT](https://github.com/MelihcanTheGreat/etarange/blob/main/LICENSE)
