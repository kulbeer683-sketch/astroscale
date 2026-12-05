# Connect Your YouTube Channel — Step 0 + 3 Steps

This works for **any** channel. No channel name is hardcoded anywhere in
this project: you connect your own channel once, and the system uploads
to it from then on. You do not need to edit any code.

> **Do Step 0 first, before anything else.** It takes about 10 minutes
> once, and skipping it is the most common reason uploads stop working
> after a week.

## Step 0 — Publish your OAuth consent screen to "In production"

**Why this step exists — the 7-day token trap.** When your Google Cloud
OAuth consent screen is in **Testing** mode, Google issues refresh
tokens that **expire after 7 days**. Your channel would connect fine,
upload for a week, then every upload would fail with `invalid_grant`
and the system would stop. Publishing the app to **In production**
gives you a refresh token that does not expire after 7 days. Do this
**before** you run `scripts/connect_channel.py`, or the token you get
will be a 7-day one and you will have to connect again.

1. Go to **Google Cloud Console → APIs & Services → OAuth consent
   screen** for the project you will use (or create it first — see
   Step 1).
2. Choose **External** as the user type.
3. Fill in the **branding fields** Google asks for:
   - **App name** — anything, for example `Autopilot YouTuber`.
   - **User support email** — your own email.
   - **Developer contact email** — your own email.
   - **App homepage URL** — your repo's GitHub Pages site, for example
     `https://YOUR_USERNAME.github.io/autopilot-youtuber/` (see
     "GitHub Pages" below to turn it on).
   - **Privacy policy URL** — the policy page in this repo, published
     through the same Pages site, for example
     `https://YOUR_USERNAME.github.io/autopilot-youtuber/privacy-policy.html`
     (the file is `docs/privacy-policy.md` — fill in the bracketed
     placeholders with your name and email first).
   - **Authorized domain** — your Pages domain
     (`YOUR_USERNAME.github.io`). Google asks you to verify it in
     **Google Search Console**: open Search Console, add the property,
     and verify it with the **HTML file** method — Google gives you a
     small `googleXXXXXXXX.html` file; put it in this repo's `docs/`
     folder, push, and confirm in Search Console.
4. Add the scope `https://www.googleapis.com/auth/youtube.upload`.
5. Click **Publish app** (status changes from **Testing** to
   **In production**). Publishing for your own use does **not** need a
   Google verification audit — that is only for apps other people use.

**The "unverified app" warning is expected.** Because the app is not
Google-verified, the first time you sign in Google shows a warning
screen ("Google hasn't verified this app"). That is normal for a
personal automation app. Click **Advanced → Go to \<your app name\>
(unsafe)** to continue — you are signing in to your own app with your
own account. Only ever do this for an app you created yourself.

> **Good news (2 Nov 2026):** Google reversed the old unverified-app
> rule. Videos uploaded through the API from an unverified project are
> **no longer forced private** — `privacyStatus` defaults to public,
> exactly as requested. No audit is needed for public uploads.
> Source: <https://developers.google.com/youtube/data/revision_history>
> (2 November 2026 entry). The uploader also verifies the privacy
> YouTube actually applied after every upload and logs it, so a video
> that ever came back private would never be silent.

### GitHub Pages (for your homepage + privacy-policy URLs)

1. Push this repo to GitHub.
2. Repo → **Settings → Pages → Build and deployment → Source:
   Deploy from a branch**, branch `main`, folder **`/docs`**, Save.
3. Your site is live at
   `https://YOUR_USERNAME.github.io/autopilot-youtuber/` and the
   privacy policy at
   `https://YOUR_USERNAME.github.io/autopilot-youtuber/privacy-policy.html`.
   Use those two URLs in Step 0 above.

## Step 1 — Create a Google Cloud project and enable the YouTube API

1. Go to <https://console.cloud.google.com/> and sign in with the Google
   account that owns your YouTube channel.
2. Click the project dropdown at the top, then **New Project**. Give it
   any name (for example `autopilot-youtuber`) and click **Create**.
3. In the left menu go to **APIs & Services → Library**, search for
   **YouTube Data API v3**, open it and click **Enable**.

## Step 2 — Create an OAuth Desktop client

1. Go to **APIs & Services → OAuth consent screen**.
2. Choose **External**, fill in the app name (anything, for example
   `Autopilot YouTuber`), add your own email as a test user, and add the
   scope `https://www.googleapis.com/auth/youtube.upload`.
3. Go to **APIs & Services → Credentials → Create Credentials →
   OAuth client ID → Desktop app**. Click **Create**.
4. Copy the **Client ID** and **Client Secret** shown on that page.
5. Paste them into your `.env` file (copy `.env.example` to `.env` first
   if you have not already):
   - `YOUTUBE_CLIENT_ID=<the Client ID you just copied>`
   - `YOUTUBE_CLIENT_SECRET=<the Client Secret you just copied>`
6. Add the same two values as GitHub Secrets with the exact same names
   if you run on GitHub Actions (repo → Settings → Secrets and
   variables → Actions → New repository secret).

## Step 3 — Run the connect script and sign in once

```bash
python scripts/connect_channel.py
```

A browser window opens. Sign in with the same Google account that owns
your channel and allow the requested YouTube upload permission. The
script saves your refresh token — paste it into `.env` as
`YOUTUBE_REFRESH_TOKEN=...` and add it as a GitHub Secret with the same
name. That is the last manual step: from then on, uploads happen
automatically, daily, with no sign-in.

> Keep `token.json`, `credentials.json` and `.env` private. They are
> already in `.gitignore` and must never be committed to GitHub.

## Common errors

| Error | What it means | Fix |
|---|---|---|
| `redirect_uri_mismatch` | The OAuth client is not a Desktop app, or the wrong client was used. | Create a new OAuth client ID of type **Desktop app** and use its ID/secret. |
| `access_blocked: This app's request is invalid` / app not verified | The consent screen is in testing mode and the account is not a test user. | Add your Google account as a test user on the OAuth consent screen, or publish the app (see Step 0). |
| `quotaExceeded` | The free YouTube Data API daily quota (10,000 units; one upload ≈ 100 units, ~800 units/day total for this system) is used up. | Wait until midnight Pacific Time, or upload less often that day. |
| `upload skipped — no YouTube credentials` | `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET` or `YOUTUBE_REFRESH_TOKEN` is missing. | Check `.env` (local) or GitHub Secrets (cloud); re-run the connect script if the token is missing. |
| `invalid_grant` / token expired | The refresh token was revoked or replaced — most often because the OAuth app is still in **Testing** mode, where refresh tokens expire after 7 days. | Publish the app to **In production** (Step 0), then re-run `python scripts/connect_channel.py` and replace the `YOUTUBE_REFRESH_TOKEN` secret. |
| Wrong channel received the video | You signed in with a different Google account. | Re-run the connect script and sign in with the account that owns the intended channel. |

## How to reconnect

Run `python scripts/connect_channel.py` again and sign in with the
intended Google account. Replace `YOUTUBE_REFRESH_TOKEN` in `.env` and
in GitHub Secrets with the new token. Old tokens stop working once a
new one is issued — that is normal.

## How to disconnect

1. Delete the `YOUTUBE_REFRESH_TOKEN` GitHub Secret and remove it from
   `.env`.
2. Delete `token.json` and `credentials.json` from the project folder.
3. Optionally, go to <https://myaccount.google.com/permissions> and
   remove access for the app. The pipeline will then save videos locally
   in `output/` instead of uploading, until you connect a channel again.
