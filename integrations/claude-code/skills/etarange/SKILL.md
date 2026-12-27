---
name: etarange
description: Run a command that may take more than a few minutes (video rendering, model training, batch processing, a long test suite) so that it survives this session and the user can watch its progress and remaining time in their own window. Use it before starting such a command, instead of a background task.
allowed-tools: Bash(etarange update *) Bash(etarange list) Bash(etarange watch *) Bash(etarange logs *)
---

# Long jobs with etarange

Use this for commands you expect to run longer than about three minutes. Run short ones normally.

## Start

```
etarange run --name "render intro video" -- python render.py --quality high
```

- Run it in the foreground, never as a background task: it returns within seconds, and the job goes on by itself.
- Everything after `--` is started directly, without a shell. For pipes, `&&` or redirections, put the
  commands in a script and run the script.
- Use the same name in the same folder whenever the same job is repeated. Earlier runs make the time estimate
  much better. Give different jobs different names.
- Tell the user the job id. One window shows all jobs: the first job opens it and later ones join it. Add
  `--no-window` only if the user does not want one.
- If a warning says the job may be killed with the session, pass it on to the user.

## Report progress

Common output such as tqdm bars, `12/40` or `35%` is recognised without any work. If you are writing or may edit
the script, print one line per finished unit instead; it is exact:

```
::etarange:: 5/29 scene_05.mp4
::etarange:: [Encode] 2/10 part_02.mp4
```

`[Encode]` names a step. Report a unit when it is finished, not when it starts, and leave the total out if you do
not know it. Never invent one. Scripts that cannot print the line can call `etarange update 5/29 --step Encode`.

## When the user has to decide

If the job itself stops for an approval, let it say so; the user gets a notification:

```
etarange update --job 3 --waiting "Approve the storyboard?"
etarange update --job 3 --resume
```

Inside the job, `--job` is not needed. Never mark the job as resumed before the user has answered.

## Check

- `etarange watch 3` prints one snapshot when it is not running in a terminal. `etarange list` shows all jobs.
- Do not poll in a tight loop. Look again when a result is needed or after a good part of the remaining time.
- Repeat the remaining time as the range you were given ("14-23 min"). If it says "too early to estimate", say that.
- `error` means failure, whatever the last percentage was. Read the end of `etarange logs 3` before explaining it.
- `may be stuck` is a guess based on silence. Tell the user; do not stop the job on your own.
- `etarange stop 3` ends the job and everything it started. Use it only if the user asks.

Never put passwords or tokens on the command line or in names and messages. Use environment variables.
