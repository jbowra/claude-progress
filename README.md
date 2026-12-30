<p align="center">
  <img src="docs/banner.jpg" alt="Claude Progress: see what every Claude Code session is doing, and when it will be done">
</p>

<p align="center">
  <img alt="Windows 11" src="https://img.shields.io/badge/Windows-11-a9553a">
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-a9553a">
  <img alt="No packages to install" src="https://img.shields.io/badge/packages-none-a9553a">
  <img alt="No network requests" src="https://img.shields.io/badge/network%20requests-none-a9553a">
</p>

Claude Progress is a small always-on-top window for people who leave [Claude Code](https://claude.com/claude-code)
working while they do something else. It shows what each session is doing, how far along it is and roughly when it will
finish.

It opens when you send a prompt and closes itself when Claude is idle.

*This is an unofficial project. It is not made or endorsed by Anthropic.*

## What it shows

| Row | Meaning |
|---|---|
| **Time left** (coral) | Claude is working |
| **Time left** (blue) | A background job is running |
| **Your turn** | Claude is waiting for your answer |
| **Stuck?** | Nothing has happened for 5 minutes, and Claude didn't say to expect a long wait |
| **Stopped** | You interrupted it |
| **Done** | Finished. The row stays for a minute |

<p align="center">
  <img width="340" src="docs/states.png" alt="The window with six sessions: working, in the background, waiting for you, stuck, stopped and done"><br>
  <em>The screenshots show invented sessions.</em>
</p>

It also:

- **Corrects Claude's estimates.** It records how long tasks really took and adjusts new estimates to match.
- **Plays a sound** when a task of a minute or more finishes, or when Claude needs you.
- **Shows your usage limits**, with how much of the 5-hour and weekly limits is left.
- **Keeps the PC awake** while Claude works. The screens can still turn off.

Click a row to open that session's terminal. Right-click to choose the monitor or quit.

## Set it up

You need Windows 11, [Python](https://www.python.org/downloads/) 3.11 or newer, and Git Bash, which Claude Code uses to
run the commands below.

**1. Get the code**

```bash
git clone https://github.com/jbowra/claude-progress.git
```

**2. Open it with each prompt.** Add this to `~/.claude/settings.json`, with your own paths to `pythonw.exe` and the
folder you just cloned:

```json
{
  "hooks": {
    "UserPromptSubmit": [{"hooks": [{
      "type": "command",
      "command": "\"C:/path/to/pythonw.exe\" \"C:/path/to/claude-progress/claude_progress.pyw\" >/dev/null 2>&1 </dev/null &",
      "timeout": 5
    }]}]
  },
  "statusLine": {
    "type": "command",
    "command": "j=$(cat); case \"$j\" in *'\"rate_limits\"'*) printf '%s' \"$j\" > ~/.claude/progress-usage.json;; esac"
  }
}
```

The `statusLine` part is only needed for the usage limits. It prints nothing, so if you already have a status line, add
the saving part to yours.

**3. Ask Claude to report its progress.** Add this to `~/.claude/CLAUDE.md`:

```markdown
For any task likely to take more than about three tool calls, write `STEPS_DONE/TOTAL SECONDS_LEFT ACTIVITY`
at the start, after each step, and when your estimate changes:
`echo "2/5 90 Rendering scene 3" > ~/.claude/progress/$CLAUDE_CODE_SESSION_ID`
```

Without this step, the time left is a rough guess from how long your past chats took.

Send Claude a prompt, and the window appears in the top left corner.

## How the ETA works

1. Claude writes its step, its estimate and what it is doing to a small file.
2. When a task finishes, the window saves each estimate of 30 seconds or more next to how long it really took.
3. Once it has 10 saved estimates, each new estimate is corrected using past ones, and estimates of a similar size count most.
4. If a task has already outlasted some past ones, only the longer ones are used, so the time left stays realistic.

Tasks you interrupt, or that wait for your answer, are left out because they say nothing about the estimate.

## Privacy

Everything stays on your PC, and the program makes no network requests. It reads Claude Code's files in `~/.claude`:
session status, chat files (for past task times, recent activity and interruptions) and usage limits.

It saves three files beside the program, all kept out of git: `estimates.txt` (what it has learned), `monitor.txt` (your
chosen monitor) and `errors.txt` (the latest error). It also deletes progress notes older than 7 days from
`~/.claude/progress`.

## If something goes wrong

| Problem | Try this |
|---|---|
| No window appears | Check both paths in `settings.json`, then look for `errors.txt` beside the program |
| It says "Rough guess from past chats" | Claude hasn't reported yet for this prompt. Check step 3 |
| No usage limits | Check the `statusLine` part of step 2 |
| It stopped working after a Claude Code update | Claude Code's session files are not a documented format, so an update can break this |

To run the self-check:

```bash
python claude_progress.pyw --test
```

## Files

| File | What it does |
|---|---|
| `claude_progress.pyw` | The whole program and its self-check |
| `focus.ps1` | Brings a session's terminal window and tab to the front |
