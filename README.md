# Claude progress

A small always-on-top window for Windows 11 that shows what each Claude Code session is doing, with a progress bar and an ETA.

- One row per session: working, running in the background, waiting for you, stuck, stopped or done.
- Learns how far off Claude's own time estimates are, and corrects them.
- Plays a sound when a long task finishes or Claude needs you.
- Shows how much of your 5-hour and weekly usage limits is left.
- Keeps the PC awake while Claude works.
- Click a row to open that session. Right-click to choose the monitor or quit.

It opens when you send a prompt and closes when Claude is idle.

## Set up

You need Python 3.11 or newer (no packages) and Git Bash, which Claude Code uses to run the commands below.

1. Add this to `~/.claude/settings.json`, with your own paths to `pythonw.exe` and this folder:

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

   The status line is only needed for the usage limits. It prints nothing, so if you already have one, add the saving part to yours.

2. Add this to `~/.claude/CLAUDE.md`, so Claude reports its progress:

   ```markdown
   For any task likely to take more than about three tool calls, write `STEPS_DONE/TOTAL SECONDS_LEFT ACTIVITY`
   at the start, after each step, and when your estimate changes:
   `echo "2/5 90 Rendering scene 3" > ~/.claude/progress/$CLAUDE_CODE_SESSION_ID`
   ```

   Without it, the ETA is a rough guess from how long past chats took.

## Good to know

- It reads Claude Code's own session files, whose format is not documented. A Claude Code update could break it.
- `estimates.txt` (what it has learned), `monitor.txt` (your chosen monitor) and `errors.txt` (the latest error) are made beside the program and stay out of git.
- Everything stays on your PC. It makes no network requests.

Self-check: `python claude_progress.pyw --test`
