# Privacy Policy — Autopilot YouTuber

_Last updated: 2026-12-05_

This page is the privacy policy for **Autopilot YouTuber**, a
self-hosted, open-source YouTube automation system. It exists so the
project has a public homepage and privacy-policy URL to use on the
Google Cloud OAuth consent screen (see `CONNECT_YOUTUBE.md`, Step 0).

> Replace the bracketed placeholders below (`[Your Name]`,
> `[your-email@example.com]`) with your own details before you use this
> page as your app's privacy policy.

## What this software is

Autopilot YouTuber runs on the user's own GitHub account (GitHub
Actions) and, with the user's own API keys, researches a topic, writes
a script, narrates it, edits a video, and uploads it to the user's own
YouTube channel. It is **self-hosted**: the person who sets it up runs
their own copy, with their own keys, on their own accounts.

## What data it collects

**None, by itself.** The software does not run a server, does not set
cookies, does not track visitors, and does not collect, store, or sell
any personal data of its own.

## What data it accesses on your behalf

When you set it up, you give it access to services you already own.
It only uses them for the job you configured:

- **Google / YouTube (OAuth):** with the YouTube upload permission you
  grant, it uploads videos to your channel, sets thumbnails, and reads
  your channel's public analytics (views, watch time, subscribers) to
  report progress. It never edits, deletes, or touches any other video
  on your channel, and it never shares your channel data with anyone.
- **Telegram (bot token + chat ID):** it sends daily run reports to the
  Telegram chat you configured, and to no one else.
- **AI / stock-media APIs (Gemini, Groq, OpenAI, Pexels, Pixabay,
  NASA):** it sends the topic and script text to these services to
  generate scripts, voiceover, and footage, under those services' own
  privacy policies.

## Where your keys live

Your API keys and OAuth tokens live only in two places you control:

1. Your local `.env` file (never committed to GitHub), and
2. Your GitHub repository Secrets (encrypted by GitHub).

They are never sent anywhere else, never logged (the code masks
secrets in logs), and never included in the repository itself.

## Data retention

The system keeps only its own working files in the repository:
the list of topics already used, learning notes from past videos, and
run reports. All of it lives in your repository, under your control,
and you can delete it at any time.

## Third-party services

The software depends on the third-party services listed above. Their
handling of your data is governed by their own privacy policies
(Google, Telegram, OpenAI, Pexels, Pixabay, NASA).

## Contact

If you have questions about this policy, contact the person running
this copy of the software: **[Your Name] — [your-email@example.com]**.

## Changes

If this policy changes, the updated version will be published on this
same page.
