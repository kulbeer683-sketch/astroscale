# Autopilot YouTuber

A fully autonomous, team-based YouTube automation system. Every day it
researches a topic, writes a script, narrates it, edits a video, makes
Shorts, designs a thumbnail, writes SEO metadata, quality-checks
everything, and uploads it — with no human in the loop.

It runs on **GitHub Actions (free cloud, no local server)** on a daily
schedule in **America/New_York (USA) time**, and it can also run locally
for testing.

**Generic by design:** this works for **any** channel. No channel name
is hardcoded anywhere. You connect your own channel once (see
[CONNECT_YOUTUBE.md](CONNECT_YOUTUBE.md)), paste your keys once, and
after that your work ends.

Default niche: **Space Stories** (English, USA audience). Second niche,
switchable in config: **Finance**.

---

## Normal user in 5 minutes

No code editing. No channel name. Just these steps:

0. **Publish your OAuth consent screen first (one-time, ~10 min)** —
   Google Cloud → OAuth consent screen → **Publish app** to
   **In production**. If you skip this, your YouTube refresh token
   expires after **7 days** (Testing mode) and uploads stop. Full
   plain-language guide: [CONNECT_YOUTUBE.md](CONNECT_YOUTUBE.md)
   Step 0 (includes the privacy-policy page in `docs/` and GitHub
   Pages setup for the homepage/privacy URLs it asks for).
1. **Download / unzip** this project (or `git clone` it) and open the folder.
2. **Copy `.env.example` to `.env`:**
   ```bash
   cp .env.example .env
   ```
3. **Paste your keys in that ONE section** — open `.env`, find the
   section headed `=== API KEYS — SAB KEYS YAHIN DALO / ALL YOUR KEYS HERE ===`,
   and paste each key after its `=` sign. Every key in that section says
   where to get it (website + 1-line steps) and whether it is required
   or optional/free. Do not paste keys anywhere else.
4. **Run the channel connect script** and sign in with your own Google
   account when the browser opens:
   ```bash
   python scripts/connect_channel.py
   ```
   Paste the refresh token it gives you into `.env` as
   `YOUTUBE_REFRESH_TOKEN`. (Full plain-language guide:
   [CONNECT_YOUTUBE.md](CONNECT_YOUTUBE.md).)
5. **Push to GitHub and add the same keys as GitHub Secrets** — repo →
   Settings → Secrets and variables → Actions → New repository secret,
   using the exact same names as in `.env` (see the table below). Done.
   After that, the daily workflow runs on its own. Your work ends here.

Local test first (optional but recommended):

```bash
python3.11 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python main.py --niche space --dry-run
```

A dry run builds the full video, audio, thumbnail and metadata in
`output/` without uploading anything, and needs no API keys.

Full run (uploads for real):

```bash
python main.py --niche space
python main.py --niche finance
python main.py --niche space --topic "Why Time Slows Down Near a Black Hole"
python main.py --niche space --skip-upload   # build only, save locally
```

---

## The MrBeast-based, future-level plan (summary)

This is not a plain "write a script and upload it" bot. It is built
around the retention and packaging lessons of the biggest YouTube
creators, applied automatically to every video:

- **Packaging first:** title, thumbnail idea and hook are decided
  *before* the script is written. The Director checks the package
  early (diagnostic — it cannot approve before QA has run) and gives
  the binding final verdict after QA: a package it rejects is never
  uploaded, so a weak title/thumbnail never wastes an upload.
- **Retention engineering:** the title sentence lands in the first
  5 seconds, every 30–60 seconds re-hooks the viewer, and the script
  is written in scenes with a payoff at the end, not a slow lecture.
- **Three series formats** (in `config/niches.yaml`): `$1 vs $1B Planet`,
  `Survived 50 Hours on...`, and `Earth vs...` — each with a season arc,
  so viewers come back for the next episode of the same format.
- **Trend hunting + competitor watching:** every day the system checks
  what is trending and what similar channels are doing, and picks the
  next unused topic from the bank instead of repeating one.
- **Shorts factory:** every long video also produces Shorts, published
  at separate best-times, so the channel grows from two formats at once.
- **Self-improving loop (the core loop):** analytics from each video
  feed `data/learnings.json`. If a video performs well, the next video
  must be even better than it — one thing is improved per video, and
  lessons (for example, "swap the thumbnail within 24h if CTR is below
  the channel median") are applied automatically to the next run.
- **Monetization tracking:** the Monetization agent tracks progress
  towards the YouTube Partner Program thresholds and reports it daily
  (see "Monetization reality" below).
- **Best-time uploads:** the Best Time agent picks the best upload slot
  for the USA audience instead of uploading whenever the run finishes.

---

## Architecture + agent list

```
                    ┌──────────────────────┐
                    │  Orchestrator        │
                    │  src/orchestrator.py │
                    └──────────┬───────────┘
                               │
        ┌──────────┬───────────┼───────────┬────────────┐
        ▼          ▼           ▼           ▼            ▼
  Trend Hunter  Researcher  Packaging   Scriptwriter  Voiceover
        │          │           │           │            │
        └──────────┴───────────┴───────────┴────────────┘
                               │
              Director (early check, binding verdict after QA)
                               │
        ┌──────────┬───────────┼───────────┬────────────┐
        ▼          ▼           ▼           ▼            ▼
  Video Editor  Shorts     Thumbnail      SEO          QA gate
  (1080p mp4)   Editor     (1280x720)   (title/desc)  (blocks upload
        │          │           │           │            on failure)
        └──────────┴───────────┴───────────┴────────────┘
                               ▼
                        Uploader Agent
                  (YouTube Data API v3)
                               ▼
        Analytics → Monetization → Best Time → Telegram report
```

| Agent | File | Job |
|---|---|---|
| Trend Hunter | `src/agents/trend_hunter.py` | Finds what is trending today (Google Trends / search). |
| Competitor Watcher | `src/agents/competitor_watcher.py` | Watches similar channels and notes what works for them. Best-effort. |
| Researcher | `src/agents/researcher.py` | Picks an unused topic, gathers facts and a hook. Uses Gemini/Groq/OpenAI when a key is set, otherwise the built-in fact bank. |
| Packaging | `src/agents/packaging.py` | Title, thumbnail concept and hook — decided before the script. |
| Director | `src/agents/director.py` | Checks the package early; binding final verdict after QA — a rejected package is never uploaded. |
| Scriptwriter | `src/agents/scriptwriter.py` | Complete 1,200–1,500 word, 8–10 minute narration script with scenes and timestamps. |
| Voiceover | `src/agents/voiceover.py` | Narrates with Edge-TTS first (free, neural voices, unlimited, no key), gTTS fallback, silent WAV last resort so the pipeline never crashes. ElevenLabs is not used by the default chain. |
| Video Editor | `src/agents/video_editor.py` | Builds a 1920×1080 MP4 with MoviePy: stock footage, per-scene text, subtitles, audio sync. |
| Shorts Editor | `src/agents/shorts_editor.py` | Cuts vertical Shorts from the long video. |
| Thumbnail | `src/agents/thumbnail.py` | 1280×720 JPG with Pillow, bold high-contrast title. |
| SEO | `src/agents/seo.py` | Title (≤100 chars), description with chapters, tags (≤500 chars), category. |
| QA | `src/agents/qa.py` | Checks script length, audio, video resolution/duration, thumbnail, metadata limits. **Blocks upload on failure.** |
| Uploader | `src/agents/uploader.py` | Resumable upload to YouTube Data API v3, sets thumbnail and description, verifies the privacy YouTube actually applied, sets `hasPaidProductPlacement=false`. Without credentials it saves everything locally. |
| Analytics | `src/agents/analytics.py` | Reads channel/video performance and updates `data/state.json`. Best-effort. |
| Monetization | `src/agents/monetization.py` | Tracks subscribers and watch hours against the Partner Program thresholds. |
| Best Time | `src/agents/best_time.py` | Picks the best upload slot for the USA audience. |
| Telegram Reporter | `src/agents/telegram_reporter.py` | Sends the daily report to Telegram. |
| Comment Engagement | `src/agents/comment_engagement.py` | Engages with comments on new videos. Best-effort. |

Core files (this delivery): `config/settings.py` (all config, secrets
masked in logs), `src/utils.py` (logging, retry, safe filenames,
secret redaction), `src/orchestrator.py` (pipeline order, QA gate,
timings, state and run reports), `main.py` (CLI), `config/niches.yaml`
(30 space + 20 finance topics, 3 series, 20 hooks),
`data/topics_space.json`, `data/state.json`, `data/learnings.json`.

Each agent follows the same contract: `Agent(settings)` then
`run(ctx: dict) -> dict` (returns the updated context). Agents are
imported lazily inside the orchestrator, so a missing optional
dependency in one agent cannot break the whole pipeline.

---

## Setup steps (full)

1. Clone / download, as in "Normal user in 5 minutes" above.
2. `cp .env.example .env` and paste keys in the one API keys section.
3. **Publish the OAuth consent screen to In production first**
   ([CONNECT_YOUTUBE.md](CONNECT_YOUTUBE.md) Step 0 — otherwise the
   refresh token expires after 7 days), then
   `python scripts/connect_channel.py` — connect your own channel once.
4. Push to GitHub:
   ```bash
   git init
   git add .
   git commit -m "Autopilot YouTuber"
   git branch -M main
   git remote add origin https://github.com/YOUR_USERNAME/autopilot-youtuber.git
   git push -u origin main
   ```
   (Replace `YOUR_USERNAME` with your own GitHub username.)
5. Add GitHub Secrets (below), then run daily — the workflow
   `.github/workflows/daily-video.yml` runs on its own schedule, and
   can also be triggered manually from Actions → Run workflow.

> **Never commit `.env`, `credentials.json`, or `token.json`.**
> `.gitignore` already excludes them. Real keys live only in
> **GitHub Secrets** (cloud) and `.env` (local, never pushed).

### GitHub Secrets to add (exact names)

Repository → **Settings → Secrets and variables → Actions → New
repository secret**. Add one secret per row — names must match exactly
the names in `.env`:

| Secret name | Value |
|---|---|
| `GEMINI_API_KEY` | Your Gemini key |
| `GROQ_API_KEY` | Your Groq key |
| `OPENAI_API_KEY` | Your OpenAI key (optional) |
| `ELEVENLABS_API_KEY` | Your ElevenLabs key (optional) |
| `PEXELS_API_KEY` | Your Pexels key |
| `PIXABAY_API_KEY` | Your Pixabay key |
| `NASA_API_KEY` | Your NASA key |
| `YOUTUBE_CLIENT_ID` | OAuth client ID |
| `YOUTUBE_CLIENT_SECRET` | OAuth client secret |
| `YOUTUBE_REFRESH_TOKEN` | Refresh token from the connect script |
| `TELEGRAM_BOT_TOKEN` | Your Telegram bot token |
| `TELEGRAM_CHAT_ID` | Your Telegram chat ID |

If a key is missing, the pipeline does **not** crash: that agent falls
back to its free built-in behaviour and logs a clear warning. Only
YouTube upload is skipped without YouTube credentials — the video and
metadata are saved in `output/` instead.

---

## Schedule

All times below are the GitHub cron times (UTC) and their
America/New_York equivalents in winter (EST, UTC-5). In summer (EDT,
UTC-4) the ET times are one hour later. GitHub cron is always UTC, so
no single cron is the same ET time year-round.

| Content | UTC cron | Winter ET | Summer ET |
|---|---|---|---|
| Long video | `0 17 * * *` | **12:00** | **13:00** |
| Shorts — hook | `0 18 * * *` | **13:00** | **14:00** |
| Shorts — fact | `0 21 * * *` | **16:00** | **17:00** |
| Shorts — CTA | `0 0 * * *` | **19:00** | **20:00** |
| Analytics night report | `0 2 * * *` | 21:00 (prev. day) | 22:00 (prev. day) |

How Shorts work: the Shorts runs do **not** build a new long video.
Each one cuts a single Short from the latest long video — the daily
run saves the episode's script/scenes to `data/latest_episode.json`,
and the Shorts run at 18:00 UTC cuts the hook, 21:00 UTC the
mind-blowing fact, 00:00 UTC the subscribe CTA. The first Shorts slot
(18:00 UTC) deliberately runs **after** the 17:00 UTC long video, so
the episode it cuts from already exists. If a slot runs before any
episode exists, it skips cleanly instead of failing, and a slot that
already published today is never uploaded twice.

The GitHub workflow runs daily and the Best Time agent picks the best
slot inside those windows. To change the time, edit the `cron:` lines
in `.github/workflows/daily-video.yml` and `.github/workflows/shorts.yml`.

---

## 30 days free — the real numbers

This system is designed to run 30 days on free tiers with no paid
service and no server. The numbers below are the verified ones — not
the ones the first draft of this README claimed.

| Bottleneck | The real number | Verdict |
|---|---|---|
| GitHub Actions minutes (public repo) | Unlimited, free, on standard runners (`ubuntu-latest` = 4 vCPU / 16 GB RAM) | ✅ No limit to hit |
| GitHub Actions minutes (private repo) | ~2,000 min/month free allowance (~$12); runners are 2 vCPU / 8 GB | ✅ Fits: measured runs are ~25–35 min/day → ~750–1,050 min/month |
| YouTube Data API quota | 10,000 units/day; one upload ≈ **100 units** (not 1,600 — that changed in Dec 2025) and `videos.insert` has its own quota bucket | ✅ ~800 units/day total for this system (4 uploads ≈ 400 + thumbnails/playlist ≈ 400) |
| YouTube "unverified app" private lock | **Reversed 2 Nov 2026** — API uploads from unverified apps are no longer forced private; `privacyStatus` defaults to public, and the uploader verifies it after every upload | ✅ No audit needed |
| Voiceover | Edge-TTS first — free, neural voices, unlimited, no key. gTTS fallback. ElevenLabs is never called by the default chain, so its 10k chars/month limit is irrelevant | ✅ Free |
| Script / LLM | Gemini + Groq free tiers (Groq is the fast fallback) | ✅ Free |
| Rendering RAM | GitHub free runner has 16 GB on public repos (4 vCPU); the 8–10 min 1080p render fits comfortably | ✅ No crash risk at this size |

**The one real 30-day killer was not any of the above: it was the
OAuth token.** Google consent screens left in **Testing** mode issue
refresh tokens that expire after **7 days**. That is fixed by
[CONNECT_YOUTUBE.md](CONNECT_YOUTUBE.md) Step 0 — publish the consent
screen to **In production** before you run the connect script. The
uploader also reports a dead token (`invalid_grant`) in plain language
with the exact fix, instead of a raw traceback.

---

## Free-first tools

| Tool | Cost | Used for | Without it |
|---|---|---|---|
| Google Gemini | Free tier | Scripting / research | Groq / built-in fact bank |
| Groq | Free tier | Fast scripting / research | Gemini / built-in fact bank |
| OpenAI (gpt-4o-mini) | Paid, optional | Scripting / SEO | Gemini / Groq |
| ElevenLabs | Not used by the default voice chain (key kept for future use) | — | Edge-TTS (free) is the default voice |
| Pexels | Free | Stock video / images | Generated backgrounds |
| Pixabay | Free | Stock video / images | Generated backgrounds |
| NASA API | Free | Real space imagery / facts | Built-in fact bank |
| YouTube Data API v3 | Free, quota 10,000 units/day (one upload ≈ 100 units; ~800 units/day total) | Uploads, analytics | Videos saved locally in `output/` |
| Telegram Bot API | Free | Daily reports | Reports saved in `output/reports/` |
| GitHub Actions | Free tier | Daily cloud runs | Run locally with `python main.py` |
| pytrends | Free | Trend hunting | Built-in topic bank |

Paid tools are optional upgrades only — the default stack works 100%
on free tiers for months.

---

## Telegram reports

Every run ends with a daily report sent to your Telegram bot/chat
(`TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` in the one API keys
section). The report includes the topic, title, upload status / video
link, step timings, any failures, and monetization progress
(subscribers and watch hours so far). If Telegram is not configured,
the same report is saved as `output/reports/YYYY-MM-DD.json`.

---

## Configuration

`config/settings.py` loads everything from the environment (with
sensible defaults). `config/niches.yaml` holds the topic banks.

| Setting | Default | Meaning |
|---|---|---|
| `NICHE` | `space` | `space` or `finance` |
| `VIDEO_LENGTH_MIN` | `9` | Target video length in minutes |
| `LANGUAGE` | `en-US` | Narration language |
| `TIMEZONE` | `America/New_York` | Logging and scheduling timezone |
| `UPLOAD_PRIVACY` | `public` | `public`, `unlisted`, or `private` |
| `DRY_RUN` | `false` | When true, builds everything but never uploads |

Edit topics without touching code: add entries to
`config/niches.yaml` and `data/topics_space.json`. The state file
`data/state.json` tracks already-used topics so nothing repeats.
`data/learnings.json` holds the lessons the system has learned from
past videos.

## Output layout

```
output/
  videos/2026-12-05-why-black-holes-glow.mp4
  audio/2026-12-05-why-black-holes-glow.mp3
  thumbnails/2026-12-05-why-black-holes-glow.jpg
  reports/2026-12-05.json
data/state.json          # done_topics, last_run, videos_uploaded
```

## Troubleshooting

| Problem | Fix |
|---|---|
| Upload skipped, files in `output/` | No YouTube credentials — run `python scripts/connect_channel.py` and add the three YouTube GitHub Secrets (see [CONNECT_YOUTUBE.md](CONNECT_YOUTUBE.md)). |
| `quotaExceeded` from YouTube | Daily quota used up; wait until midnight Pacific, or upload as `private` and publish later. |
| Video has no real voice | Edge-TTS and gTTS both unreachable — check internet. The run falls back to a silent track so it never crashes; the voice is Edge-TTS by default, not ElevenLabs. |
| GitHub Action never runs | Actions must be enabled in the repo; cron can take up to ~15 min to start; use **Run workflow** to test manually. |
| `moviepy` / `ffmpeg` errors locally | Install ffmpeg: `sudo apt install ffmpeg` (Linux), `brew install ffmpeg` (macOS), or `choco install ffmpeg` (Windows). |
| Topic repeats | Delete that topic from `data/state.json` → `done_topics`, or add fresh topics to `config/niches.yaml`. |
| `invalid_grant` on upload | Refresh token expired — most often the OAuth app is still in **Testing** mode (tokens die after 7 days). Publish it to **In production** ([CONNECT_YOUTUBE.md](CONNECT_YOUTUBE.md) Step 0), re-run `python scripts/connect_channel.py` and replace `YOUTUBE_REFRESH_TOKEN`. |
| Shorts run skipped, no episode yet | The Shorts run needs the daily long video to have run first — it cuts from `data/latest_episode.json`. Check the daily-video run succeeded; the first Shorts slot (18:00 UTC) runs after it. |

## Monetization reality

No system can guarantee monetization. The YouTube Partner Program
thresholds are **1,000 subscribers + 4,000 watch hours** in the last
12 months (or, via the Shorts route, 10 million Shorts views in 90
days). This system is built to maximise the chance of reaching them
and to track progress daily: trend-led topics, retention-first scripts,
packaging approved before production, Shorts from every long video,
and one improvement per video from the analytics learning loop.

**Project target: 1 February 2027.** The internal stretch goal is to
hit the thresholds by that date; after that date the team's internal
watch-hours stretch goal doubles to **8,000 hours** as the next
milestone — the official YouTube threshold itself does not change.
Treat any "guaranteed in 30 days" claim with suspicion: growth depends
on the content, the niche and the audience, and this system reports
honest numbers every day so you can see exactly where you stand.

## Safety / originality

- No real API key is in this repo. Rotate any key immediately if you
  ever paste one into a file that gets pushed.
- The uploader never deletes, edits, or touches other videos on your
  channel — it only uploads the one video it just made.
- Scripts are written fresh for each topic from researched facts; do
  not copy other creators' scripts, titles or thumbnails verbatim.
  Stock footage is used under its licence (Pexels / Pixabay / NASA).
- Review the first 2–3 auto-uploaded videos yourself, then let it run.
- Secrets are masked in logs (`config/settings.py` /
  `src/utils.py` — `mask_secret` / `redact_secrets`); never paste a
  raw key into a log, issue or chat message.
