# Using etarange with coding agents

Any agent that can run shell commands can use etarange; nothing here is required.

## Claude Code

Pick one:

- **Skill.** Copy `claude-code/skills/etarange` to `~/.claude/skills/etarange` for all your projects, or to
  `.claude/skills/etarange` inside one project. Claude uses it when it fits, or type `/etarange`.
- **CLAUDE.md.** Paste [CLAUDE-snippet.md](claude-code/CLAUDE-snippet.md) into the project's `CLAUDE.md` or
  `~/.claude/CLAUDE.md`.

The skill lets Claude report and read progress without asking. `etarange run` and `etarange stop` are left out on
purpose: allowing `etarange run` in advance would allow any command at all.

Start jobs in the foreground. Claude Code cleans up its own background tasks when it exits, and on macOS and Linux
that includes processes that detached from them.

## Codex and others

Paste the same snippet into the file your agent reads, such as `AGENTS.md`.
