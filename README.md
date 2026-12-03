# INOVUES Weekly Intelligence Digest

Automated weekly briefing for INOVUES, emailed every Monday at 8 AM Eastern (13:00 UTC).
Runs as a **Railway cron service** (it moved from the Hetzner server in Dec 2026).

## What is in the email

**1. General News**: about 60 targeted web searches (Claude + web search), curated by Claude into 5 categories:
Industry & Adjacent Tech, Market & Industry News, Commercial Real Estate News, Deals Announced, Utility News.
Each story gets an "INOVUES angle" and a 1 to 10 score. Up to 8 stories, score 4 or higher only.

**2. Competitor Watch**: for each competitor in `competitors.py`:

| Check | How | Compared to |
|---|---|---|
| News | Claude web search, last 7 days | URLs already sent (never repeats) |
| LinkedIn | Apollo company data (headcount, open jobs, funding, description) + web search for public LinkedIn posts | Last week's Apollo snapshot |
| Website | Sitemap (all public pages) + text of key pages | Last week's snapshot |

The first run only saves a baseline. Changes show from the second run on.

Competitors: LuxWall, Alpen (WinSert), Indow (IndowPRO), State Energy Group (NovaVu, formerly Intelligent
Energy Group), WexEnergy (WexWindows), Thermolite (RetroWAL), QUANTA Technologies, Larson (Commercial Insider).

## Files

| File | Job |
|---|---|
| `digest.py` | Main run: General News, email layout, send |
| `competitors.py` | Competitor list + Competitor Watch checks |
| `ai.py` | Claude API helpers (search, JSON answers, 429 backoff) |
| `railway.toml` | Railway build, start command, cron schedule |

## Add or remove a competitor

Edit the `COMPETITORS` list in `competitors.py`. Copy one block. `pages` are the key pages to watch
(the homepage is always watched). Leave `pages` out and the bot picks pages from the homepage menu.

## Website rules (do not change)

The bot names itself honestly (`INOVUES-Digest-Bot/1.0`) and obeys robots.txt. It never fakes a browser.
If a site blocks bots (for example Larson), the bot uses web search for new pages on that site instead.

## State (memory between runs)

`STATE_DIR` (Railway volume at `/data`) holds:
- `sent_urls.log`: every URL already emailed
- `competitors/<name>.json`: last week's sitemap, key-page text, Apollo snapshot and job titles

If the volume is lost, the next run is a new baseline. Nothing breaks.

## Environment variables

See `.env.example`. Secrets (Anthropic key, Gmail API keys, Apollo key) go into Railway > Variables.

**Email sending:** Railway blocks SMTP below the Pro plan, so the digest sends with the **Gmail API over HTTPS**
from marketing@inovues.com, using the same 3 Google keys as the inovues-bid-filter service
(`GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN`). Without them it falls back to SMTP.

## Test without sending

```bash
PREVIEW_ONLY=1 ONLY_COMPETITORS=1 python digest.py   # fast: competitors only, writes preview.html
PREVIEW_ONLY=1 python digest.py                      # full run, writes preview.html
```

## Cost per weekly run (approx.)

- Claude Haiku: about 60 general searches + about 3 searches and 1 summary per competitor
- Apollo: 8 companies x (1 enrich + 1 job page) = 16 credits per week, about 70 per month
