<h1 align="center">firstmate</h1>
<p align="center">
  <a
    href="https://img.shields.io/badge/platform-macOS%20%7C%20Linux-blue?style=flat-square"
    ><img
      alt="Platform"
      src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux-blue?style=flat-square"
  /></a>
  <a href="https://x.com/kunchenguid"
    ><img
      alt="X"
      src="https://img.shields.io/badge/X-@kunchenguid-black?style=flat-square"
  /></a>
  <a href="https://discord.gg/Wsy2NpnZDu"
    ><img
      alt="Discord"
      src="https://img.shields.io/discord/1439901831038763092?style=flat-square&label=discord"
  /></a>
</p>

<h3 align="center">Talk to one agent. Ship with a crew.</h3>

<p align="center"><strong>English</strong> · <a href="README.ar.md">العربية</a> · <a href="README.de.md">Deutsch</a> · <a href="README.es.md">Español</a> · <a href="README.fr.md">Français</a> · <a href="README.ja.md">日本語</a><br /><a href="README.ko.md">한국어</a> · <a href="README.pt-BR.md">Português (Brasil)</a> · <a href="README.ru.md">Русский</a> · <a href="README.vi.md">Tiếng Việt</a> · <a href="README.zh-CN.md">简体中文</a> · <a href="README.zh-Hant.md">繁體中文</a></p>

<p align="center">
  <img alt="firstmate - talk to one agent, ship with a crew" src="assets/banner.png" width="100%" />
</p>

Tell one agent what you want done.
It runs a crew of agents for you, each in its own clean git worktree, and brings back pull requests ready for your review.

Works with Claude Code, Grok, Pi, Oh My Pi, Codex, OpenCode, Cursor and Antigravity, on macOS and Linux.

## Start

```sh
git clone https://github.com/kunchenguid/firstmate && cd firstmate && claude
```

You need git, the GitHub CLI signed in (`gh auth login`) and one of the agents above.
The first mate checks for everything else and offers to install it, after you approve.

Start a different agent in the same folder: `grok --trust`, `pi` or `omp`.
Pi asks once to trust the folder; say yes.
Codex, OpenCode, Cursor and Antigravity each need [one setup note](docs/configuration.md#recommended-harnesses).

Or hand the setup to an agent you already run:

```text
Clone https://github.com/kunchenguid/firstmate, check that git and gh are
installed and signed in, and tell me the command that starts you inside that
folder.
```

## Why

You can run one coding agent easily.
The moment you want three things done at once, you become a tab-juggler: babysitting sessions, copy-pasting context between repos, forgetting which terminal had the failing test.

firstmate flips the model.
You talk to the first mate, and it does the juggling.

## What you get

- **One conversation** - the first mate hands out the work, follows it to the end and asks you only for real decisions.
- **A crew you can watch** - every crewmate works in its own tmux window or Herdr tab, and you can step in at any time.
- **No collisions** - each task gets its own [treehouse](https://github.com/kunchenguid/treehouse) worktree, so parallel work on one repo stays apart.
- **Answers as well as code** - ask for an investigation, a plan or an audit and get a written report.
- **Waiting costs no tokens** - a script watches the crew and wakes the first mate only when something needs it.
- **Survives a restart** - all state is on disk, and the next session picks it up.

## What it may touch

- The first mate reads your projects; crewmates make the changes, each in a worktree.
- It never merges a pull request without your word, unless you turn on `+yolo` for that project.
- By default everything runs on your computer, with the agents and subscriptions you already have.

There is no app to install: this repository is the product, a folder of instructions, skills and scripts your agent follows.

## How it works

```
            you (the captain)
                  │  requests, decisions, "merge it"
                  ▼
           ┌─────────────┐
           │  firstmate  │
           └──┬───┬───┬──┘
              ▼   ▼   ▼
        crewmate crewmate crewmate     one window and one worktree each
              │   │   │
              ▼   ▼   ▼
   pull requests, local merges or written reports
```

[Architecture](docs/architecture.md) covers supervision, worktrees, project modes, second mates and Relay.

## Skills

| Say | What happens |
| --- | --- |
| `/ahoy` | Recaps what happened and walks you through open decisions |
| `/bearings` | Gives a short status of everything under way |
| `/afk` | Keeps the crew going while you are away |
| `/quiet` | Keeps routine updates out of the chat while you stay |
| `/stow` | Saves what this session learned before you reset it |
| `/projects` | Lists the projects registered in the active home |
| `/lavish-url <url>` | Turns a web page into one you can mark up for the crew |
| `/updatefirstmate` | Updates firstmate and its second mates |

Codex uses `$` in place of `/`.
[All options](docs/configuration.md#built-in-skills).

## Docs

- [Configuration](docs/configuration.md), [remote second mates](docs/remote-secondmates.md), [Calm](docs/calm.md), [voice](docs/voice-relay.md), [alerts](docs/wedge-alarm.md), [usage warnings](docs/usage-warner.md) and the [activity ledger](docs/fleet-ledger.md)
- Where the crew runs: [tmux](docs/tmux-backend.md) by default, [Herdr](docs/herdr-backend.md), and experimentally [Zellij](docs/zellij-backend.md), [Orca](docs/orca-backend.md), [cmux](docs/cmux-backend.md), [Paseo](docs/paseo-backend.md), [Rex](docs/rex-backend.md), [T3 Code](docs/t3code-backend.md), [tern](docs/tern-backend.md) and [hc](docs/hc-backend.md)
- For maintainers: [every page and who it is for](docs/documentation-audiences.md)

## Contributing

Contributions are welcome: [CONTRIBUTING.md](CONTRIBUTING.md) has the workflow and the tests.

## License

[MIT](LICENSE)

## Star history

<a href="https://www.star-history.com/?repos=kunchenguid%2Ffirstmate&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=kunchenguid/firstmate&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=kunchenguid/firstmate&type=date&legend=top-left" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=kunchenguid/firstmate&type=date&legend=top-left" />
 </picture>
</a>

## Firstmate Desktop

The desktop app is optional for terminal users.

In Firstmate Desktop, choose **Đọc PR** in **PR Health** or **Park on review**.
Paste a GitHub pull request URL into **Đọc từ liên kết** to read a PR without registering it.
**Mô tả** shows the original description and **Diff** shows changes by file.
Choose **Song song** for numbered old and new lines or **Xếp chồng** for the unified patch.
Switching views reuses the current file.
GitHub can omit patches for binary or very large files.

**Cài đặt → Cache PR** shows the number of cached PR files and their combined size.
Choose **Đo lại** to refresh the measurement.
Desktop stores its preferences, PR cache, per-home dispatch receipts and update staging files in `~/.config/firstmate`.
When first needed, it copies existing preferences, valid cache entries and receipt history from their former locations.
The old copies remain available for recovery.
Shared worker data stays in the selected Firstmate home.

The CI badge stays green when only optional checks fail.
Failed required checks block merging.
When the badge shows **Có thể merge**, choose **Merge PR** to check the live GitHub account, write permission, CI, reviews and unresolved discussions.
Verify the destination branch and commit, choose a method the repository allows, then select **Xác nhận merge** or **Hủy**.
Firstmate checks again and submits the exact head SHA.
If the result is uncertain, use **Đọc lại** to check GitHub before another attempt.

The reader checks the active GitHub account before using a local copy.
**Đọc lại** bypasses the five-minute cache.
The app keeps up to 24 private files under `~/.config/firstmate/cache/pr-reader`, keyed by account, Firstmate home and PR.
Each file holds up to 1 MiB of plain text, including private code if viewed.
Expired entries are ignored after seven days and pruned on writes.

In the optional Firstmate Desktop app, open **Giao việc** after restarting to see the selected home's dispatch receipts under **Biên nhận gửi**.
Choose **Đọc lại biên nhận** to reread local receipts without sending anything or contacting workers.
Choose **Kiểm tra VM** beside a receipt to check it with the original worker without resending the task.
See [receipt results and retry rules](docs/remote-secondmates.md#desktop-dispatch-receipts) before retrying an uncertain request.

Each machine card in the app has its own **Healthcheck**, a read-only SSH check of the required and optional tools using the worker's account and PATH. It never installs anything.
The card also shows slots in use against the registered limit.
Choose **Đăng ký slot worker** or **Chỉnh số slot** to write that home's `config/lane-capacity` as a fixed or automatic limit (0 stops new work), then reread it from the machine.
**Bật bảo trì** holds new sends for that machine in the app queue without stopping running tasks, and it stays on across restarts until Healthcheck passes.
Quota per agent shows remaining allowance only when the machine reports fresh data, and warns before you pick an exhausted agent.

**Công việc** shows tasks as a board with the lanes **Chờ giao**, **Đang chạy**, **Chờ quyết định**, **Bị chặn** and **Đã xong**.
Tasks without a verified state are listed under **Chưa xác minh**.
Choose **Chi tiết** on a card for its details, **Đọc PR** to open its PR in PR Health, and **Lịch sử** for its timeline.
History lists up to 500 recent events with attempt numbers and measured durations, filtered by date and state, and keeps them in `~/.config/firstmate/history` on this machine.
Search with `Cmd+F` and go back with `Cmd+[` or `Esc`.
The project filter is saved, and PR Health shows only that project's PRs while it is set; **Bỏ lọc dự án** clears it.
A task with no progress for 900 seconds is flagged as silent; write a number of seconds from 1 to 86400 in `config/desktop-stall-seconds` to change that.

Open **Dự án** in the same app to view the active home's registered projects (`data/projects.md`), register a new one (clone from GitHub, use an existing repo, or start a local-only project), or edit an existing entry's description and handoff mode.
It never deletes projects.
