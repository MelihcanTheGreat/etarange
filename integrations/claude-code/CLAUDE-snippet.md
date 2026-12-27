## Long-running jobs

- Start commands that may take more than about three minutes with `etarange run --name "<job>" -- <command>`, in the
  foreground. It returns at once and the job survives this session. Keep the same name when repeating a job.
- In scripts you write, print `::etarange:: DONE/TOTAL message` after each finished unit.
- When a job needs my approval, run `etarange update --job ID --waiting "<question>"`, and `--resume` after I answer.
- Check with `etarange watch ID`. Give me the remaining time as the range it prints; never make one up.
- Do not run `etarange stop` unless I ask.
