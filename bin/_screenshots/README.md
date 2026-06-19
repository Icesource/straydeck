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

One continuous screencast: triage board → open a card → its detail + external
resources → sub-cards (with Merge-back) → by-project view → **resume a real
session in the embedded terminal**. Captured against an **isolated** serve
(never touches your real cache) at **1800×1080 @2x** — wide enough (>1640px)
that the terminal's side/resources panels float centered, then downscaled by
ImageMagick (no ffmpeg).

```bash
HERO=/tmp/stray-hero
DEMO_SID=feeddead-0000-4000-8000-c0ffee000001

# 1. mint a benign, resumable throwaway session — MANY turns, so the
#    conversation is long enough that claude's welcome banner (which prints
#    the maintainer's account email) scrolls off on its own (no cover needed).
#    STRAY_REPO_ROOT pins hook side-effects to the throwaway cache.
mkdir -p /tmp/stray-demo-proj && cd /tmp/stray-demo-proj
P="STRAY_REPO_ROOT=$HERO claude --dangerously-skip-permissions -p"
eval "$P 'Write reverse_words(s) that reverses word order, with a docstring + example.' --session-id $DEMO_SID < /dev/null"
for q in "Add type hints and handle multiple spaces." \
         "Write three short pytest cases for reverse_words." \
         "Walk through the multi-space handling, step by step." \
         "Add four more pytest cases for edge cases."; do
  eval "$P --resume $DEMO_SID \"$q\" < /dev/null"
done
cd -

# 2. isolated cache: English mock board + a demo card carrying the real sid
#    AND a few FAKE artifacts (so the terminal's EXTERNAL RESOURCES panel has
#    something to show). (make-mock-en.py seeds the board; append the demo card.)
rm -rf "$HERO/cache"; mkdir -p "$HERO/cache"; printf '{"lang":"en"}' > "$HERO/cache/config.json"
REPO_ROOT="$HERO" python3 bin/_screenshots/make-mock-en.py
#   …then insert {id:reverse-words-helper, sessions:[$DEMO_SID], artifacts:[pr,issue,doc]}
#   into $HERO/cache/dashboard.json (see the demo-card snippet in git history).

# 3. throwaway serve on :9890 reading that cache + THIS worktree's cockpit.html
#    (STRAY_REPO_ROOT pins the cockpit to the worktree; rm terminals.json so a
#     stale ttyd/tmux holder isn't reused with an old conversation).
rm -f "$HERO/cache/terminals.json"
STRAY_REPO_ROOT="$PWD" STRAY_CACHE_DIR="$HERO/cache" STRAY_PORTS=9890 \
  STRAY_NO_BG=1 python3 bin/serve.py --no-open &

# 4. capture + assemble (delay 9 ≈ 11fps, optimized palette)
DEMO_SID="$DEMO_SID" node bin/_screenshots/hero-capture.js   # needs playwright on NODE_PATH
magick -delay 9 -loop 0 "$HERO/cframes/f"*.png \
  -resize 1320x -layers Optimize -colors 160 docs/assets/hero.gif
```

`hero-capture.js` drives claude's folder-trust prompt (`1` + Enter); the
multi-turn conversation pushes the welcome banner off-screen, so the terminal
beat is just the resumed coding session — no banner cover, nothing faked. Use
a FRESH `DEMO_SID` each run to avoid reusing a stale terminal holder.

**Cleanup (important):**
- ⚠️ NEVER `tmux -L stray kill-server` — your own Claude session and the
  cockpit webterminals both live on that socket. Kill only the demo:
  `pkill -f "$DEMO_SID"`.
- Driving the terminal fires the Stop hook, which leaks the throwaway session
  into your *real* cache. Remove it:

```bash
pkill -f "$DEMO_SID"; lsof -ti:9890 | xargs kill
rm -rf ~/.claude/projects/-private-tmp-stray-demo-proj /tmp/stray-demo-proj
rm -f ~/Code/claude-stray/cache/{sessions,live,summaries,subcard-notify}/$DEMO_SID*
# also drop the demo card from cache/dashboard.json + the trust entry in
# ~/.claude.json (the live claude proc re-adds it — remove AFTER pkill).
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
