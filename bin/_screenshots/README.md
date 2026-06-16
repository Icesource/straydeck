# Reproducer for promo screenshots

Regenerate `docs/assets/screenshots/{en,zh-CN}/` after the dashboard
UI changes.

## Prerequisites

- Repo cloned, `bash bin/install.sh` already run
- `stray --serve` running (the screenshot script hits
  http://127.0.0.1:9876/)
- Playwright skill installed at `~/.claude/skills/playwright-skill/`

## How it works

1. **Pause the pipeline** so the Stop hook can't overwrite our mock
   data mid-shoot:
   ```bash
   bin/stray --pause "screenshot session"
   ```

2. **Stash your real cache** (the script clobbers `cache/dashboard.json`):
   ```bash
   mkdir -p /tmp/stray-bak
   cp -a cache/dashboard.{json,html} cache/derived /tmp/stray-bak/
   mv cache/archive /tmp/stray-archive-stash   # hide real archived count
   mkdir cache/archive
   ```

3. **Pick a language** and run the mock script:
   ```bash
   python3 bin/_screenshots/make-mock-zh-CN.py    # writes zh-CN cards
   #   — or —
   python3 bin/_screenshots/make-mock-en.py       # also flips config.lang=en
   ```

4. **Lock dashboard files RO** while the screenshot script runs (so a
   stray classify can't race in):
   ```bash
   python3 bin/render-html.py
   chmod 444 cache/dashboard.{json,html}
   ```

5. **Shoot**:
   ```bash
   cd ~/.claude/skills/playwright-skill && \
     OUT_PREFIX=/tmp/shot- node run.js \
       /path/to/claude-stray/bin/_screenshots/playwright-shots.js
   ```
   Outputs `/tmp/shot1-overview.png` through `/tmp/shot5-filter-active.png`.

6. **Copy to repo**:
   ```bash
   cp /tmp/shot1-overview.png      docs/assets/screenshots/<lang>/01-overview.png
   # ... 02-05 ...
   ```

7. **Restore everything**:
   ```bash
   chmod 644 cache/dashboard.{json,html}
   cp -a /tmp/stray-bak/* cache/
   rmdir cache/archive && mv /tmp/stray-archive-stash cache/archive
   # flip config.lang back to your real language
   bin/stray --resume
   python3 bin/render-html.py
   ```

## Hero GIF (`docs/assets/hero.gif`)

The README hero is a short screencast of the English mock board. It's
captured against an **isolated** serve so it never touches your real cache,
and assembled with ImageMagick (no ffmpeg).

```bash
# 1. isolated cache with the English mock (2 waiting-on-you + 1 AI-running)
HERO=/tmp/stray-hero; rm -rf "$HERO"; mkdir -p "$HERO/cache"
printf '{"lang":"en"}' > "$HERO/cache/config.json"
REPO_ROOT="$HERO" python3 bin/_screenshots/make-mock-en.py

# 2. throwaway serve on :9890 reading that cache + THIS worktree's cockpit.html
#    (STRAY_REPO_ROOT pins the cockpit to the worktree; _repo_root would
#     otherwise resolve to the MAIN checkout and serve its cockpit.html)
STRAY_REPO_ROOT="$PWD" STRAY_CACHE_DIR="$HERO/cache" STRAY_PORTS=9890 \
  STRAY_NO_BG=1 python3 bin/serve.py --no-open &

# 3. capture PNG frames, then assemble (delay 8 ≈ 12fps, optimized palette)
node bin/_screenshots/hero-capture.js          # needs the playwright skill's node_modules on NODE_PATH
magick -delay 8 -loop 0 /tmp/stray-hero/frames/f*.png \
  -resize 1080x -layers Optimize -colors 200 docs/assets/hero.gif
```

`hero-capture.js` requires Playwright; run it the same way as
`playwright-shots.js` (via the skill's runner, or with
`NODE_PATH=~/.claude/skills/playwright-skill/node_modules`).

## Webterminal clip (`docs/assets/webterminal.gif`)

Shows the embedded terminal resuming a real session. It can't be faked
(`claude --resume` needs a real session), so:

```bash
# 1. mint a benign, resumable throwaway session — MULTIPLE turns, so the
#    conversation is long enough that claude's welcome banner (which prints
#    the maintainer's account email) scrolls off on its own (no cover needed).
#    STRAY_REPO_ROOT pins hook side-effects to the throwaway cache.
mkdir -p /tmp/stray-demo-proj && cd /tmp/stray-demo-proj
DEMO_SID=feeddead-0000-4000-8000-c0ffee000001
M="STRAY_REPO_ROOT=/tmp/stray-hero claude --dangerously-skip-permissions"
eval $M -p "Write reverse_words(s) that reverses word order, with a docstring + example." --session-id "$DEMO_SID"
eval $M -p --resume "$DEMO_SID" "Add type hints and handle multiple spaces."
eval $M -p --resume "$DEMO_SID" "Write three short pytest cases for reverse_words."

# 2. add the demo card to the isolated mock cache with the real sid AND a few
#    fake artifacts (so the terminal's right-hand EXTERNAL RESOURCES panel
#    has something to show), start the isolated serve (see "Hero GIF"), then:
DEMO_SID="$DEMO_SID" node bin/_screenshots/hero-webterminal.js
magick -delay 9 -loop 0 /tmp/stray-hero/wframes/f*.png \
  -resize 1040x -layers Optimize -colors 200 docs/assets/webterminal.gif
```

`hero-webterminal.js` drives claude's folder-trust prompt (`1` + Enter); the
multi-turn conversation pushes the welcome banner off-screen, so the frame is
just the resumed coding session — no banner cover, nothing faked. A fresh
`DEMO_SID` each run avoids reusing a stale ttyd/tmux holder.

**Cleanup (important):** driving the terminal interactively fires the Stop
hook, which processes the throwaway session into your *real* cache. After
capturing, remove it:

```bash
rm -rf ~/.claude/projects/-private-tmp-stray-demo-proj /tmp/stray-demo-proj
rm -f ~/Code/claude-stray/cache/{sessions,live,summaries,subcard-notify}/$DEMO_SID*
# and drop the card from cache/dashboard.json + the trust entry from ~/.claude.json
```

## Why the dance

- `stray --serve` polls `cache/dashboard.json` and re-renders HTML on
  changes. Locking the file RO prevents an async classify from racing
  in mid-shoot.
- The archive sidebar count is built from `cache/archive/*/*.json` on
  disk, NOT from `dashboard.json`. Stashing the directory keeps the
  count honest to the mock.
- The pause is belt + suspenders — if a classify was already running
  when we set the kill switch, it can still complete one writeback
  before stopping, so the chmod is the real guard.
