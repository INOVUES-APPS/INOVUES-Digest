#!/usr/bin/env python3
"""
INOVUES Weekly Intelligence Digest

Two sections, sent every Monday:
  1. GENERAL NEWS     - Claude web search over ~60 targeted sources, curated into 5 categories.
  2. COMPETITOR WATCH - for each competitor (see competitors.py): news, LinkedIn/company changes
                        (Apollo + web search) and website changes (compared to last week).

Email: sent with the Gmail API over HTTPS when GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET / GMAIL_REFRESH_TOKEN
are set (Railway blocks SMTP below the Pro plan). Without them it falls back to Gmail SMTP + app password.

Env flags for testing:
  TEST_MODE=1           subject gets "[TEST]" and sent links are NOT recorded (so real recipients still get them)
  PREVIEW_ONLY=1        write preview.html, do not send the email
  ONLY_COMPETITORS=1    skip the General News section (fast test of Competitor Watch)
  RECIPIENTS=a@b.com    override who gets the email
"""

import base64
import json
import os
import smtplib
import time
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape
from urllib.parse import urlparse

import requests
from dotenv import load_dotenv

load_dotenv()

from ai import CALL_GAP_SECONDS, ask_claude_json, search_with_claude  # noqa: E402  (needs env loaded first)
from competitors import STATE_DIR, run_competitor_watch                # noqa: E402

GMAIL_USER     = os.environ.get("GMAIL_USER", "")
GMAIL_APP_PASS = os.environ.get("GMAIL_APP_PASS", "")
GMAIL_CLIENT_ID     = os.environ.get("GMAIL_CLIENT_ID", "")       # Gmail API (HTTPS); same keys as the bid-filter
GMAIL_CLIENT_SECRET = os.environ.get("GMAIL_CLIENT_SECRET", "")
GMAIL_REFRESH_TOKEN = os.environ.get("GMAIL_REFRESH_TOKEN", "")
RECIPIENTS     = [r.strip() for r in os.environ.get("RECIPIENTS", GMAIL_USER).split(",") if r.strip()]
PREVIEW_ONLY     = os.environ.get("PREVIEW_ONLY", "") == "1"
ONLY_COMPETITORS = os.environ.get("ONLY_COMPETITORS", "") == "1"
TEST_MODE        = os.environ.get("TEST_MODE", "") == "1"

TODAY    = datetime.now().strftime("%B %d, %Y")
WEEK_AGO = (datetime.now() - timedelta(days=7)).strftime("%B %d, %Y")
# Links already emailed in LIVE runs (test runs never write here). New file name = clean start on Railway.
SENT_URLS_LOG = os.path.join(STATE_DIR, "sent_urls_live.log")

# Diversity + quality guards (added after the window-film digest incident)
MAX_PER_DOMAIN = 2          # no single site may supply more than this many stories
DENY_DOMAINS = (            # SEO / installer marketing blogs that mimic our keywords
    "windowfilm", "window-film", "windowtint", "window-tint",
    "tinting", "solarfilm", "solar-film",
)

INOVUES_CONTEXT = """
INOVUES installs secondary window retrofit systems on commercial buildings in NYC and New England.
Their product overlays existing windows without full replacement, cutting energy loss and helping
buildings comply with NYC Local Law 97 carbon limits.
Key interests:
- LL97 fines, enforcement, compliance deadlines
- Utility rebate/incentive programs for window or facade upgrades
- Large commercial building renovation, retrofit, or conversion projects (especially NYC)
- Glazing industry and adjacent window tech (direct competitors are covered in a separate section)
- New building energy regulations or mandates
- Office-to-residential/hotel conversions (major retrofit opportunity)
- Any building upgrading facades, windows, or energy systems
- New England building energy policy and programs

IMPORTANT - what INOVUES is NOT: window film, window tint, and solar-control films are SUBSTITUTE
products that COMPETE with INOVUES; they are not INOVUES technology. Treat single-vendor marketing
or SEO pages (e.g. window-film installer blogs) as low value. Only surface film/tint items if they
are genuine competitor moves or market-shift news, and score promotional/SEO pages 1-3.
"""

SEARCH_QUERIES = [

    # -- CATEGORY 1: Industry & Adjacent Tech (direct competitors live in competitors.py) --
    {"category": "Industry & Adjacent Tech", "source": "Ubiquitous Energy",        "query": "site:ubiquitousenergy.com news 2026"},
    {"category": "Industry & Adjacent Tech", "source": "Andluca Technologies",     "query": "site:andluca.com smart window news 2026"},
    {"category": "Industry & Adjacent Tech", "source": "Facade Tectonics",         "query": "site:facadetectonics.com facade building news 2026"},
    {"category": "Industry & Adjacent Tech", "source": "FGIA",                     "query": "site:fgiaonline.org window door skylight industry news 2026"},
    {"category": "Industry & Adjacent Tech", "source": "National Glass Association","query": "site:glass.org commercial glazing window news 2026"},
    {"category": "Industry & Adjacent Tech", "source": "glassonweb",               "query": "site:glassonweb.com commercial window glazing news 2026"},
    {"category": "Industry & Adjacent Tech", "source": "IGS Magazine",             "query": "site:igsmag.com window glazing industry news 2026"},
    {"category": "Industry & Adjacent Tech", "source": "Secondary Window Market",  "query": "commercial secondary window retrofit system competitor 2026"},

    # -- CATEGORY 2: Market & Industry News --
    {"category": "Market & Industry News",  "source": "GreenBiz",                 "query": "site:greenbiz.com commercial building energy efficiency retrofit 2026"},
    {"category": "Market & Industry News",  "source": "ENR",                      "query": "site:enr.com building retrofit renovation energy efficiency 2026"},
    {"category": "Market & Industry News",  "source": "Commercial Property Exec", "query": "site:cpexecutive.com building energy retrofit renovation 2026"},
    {"category": "Market & Industry News",  "source": "Propmodo",                 "query": "site:propmodo.com building energy efficiency retrofit 2026"},
    {"category": "Market & Industry News",  "source": "Retrofit Magazine",        "query": "site:retrofitmag.com commercial building renovation 2026"},
    {"category": "Market & Industry News",  "source": "BuildingGreen",            "query": "site:buildinggreen.com commercial building retrofit energy 2026"},
    {"category": "Market & Industry News",  "source": "New Buildings Institute",  "query": "site:newbuildings.org commercial building energy policy 2026"},
    {"category": "Market & Industry News",  "source": "IMT",                      "query": "site:imt.org building energy efficiency policy 2026"},
    {"category": "Market & Industry News",  "source": "USGBC",                    "query": "site:usgbc.org commercial building green certification 2026"},
    {"category": "Market & Industry News",  "source": "Living Future Institute",  "query": "site:living-future.org building performance standard 2026"},
    {"category": "Market & Industry News",  "source": "Cleantech Group",          "query": "site:cleantech.com building energy efficiency startup 2026"},
    {"category": "Market & Industry News",  "source": "Greentown Labs",           "query": "site:greentownlabs.com building energy climatetech 2026"},
    {"category": "Market & Industry News",  "source": "Breakthrough Energy",      "query": "site:breakthroughenergy.org building decarbonization 2026"},
    {"category": "Market & Industry News",  "source": "Shadow Ventures",          "query": "site:shadowventures.com AEC built environment news 2026"},
    {"category": "Market & Industry News",  "source": "NAESCO",                   "query": "site:naesco.org energy service building retrofit 2026"},
    {"category": "Market & Industry News",  "source": "PACENation",               "query": "site:pacenation.us PACE financing commercial building 2026"},
    {"category": "Market & Industry News",  "source": "Alliance To Save Energy",  "query": "site:ase.org commercial building energy efficiency 2026"},
    {"category": "Market & Industry News",  "source": "Better Buildings DOE",     "query": "site:betterbuildingssolutioncenter.energy.gov commercial retrofit 2026"},
    {"category": "Market & Industry News",  "source": "BE-Ex NY",                 "query": "site:beexny.org building energy NYC 2026"},
    {"category": "Market & Industry News",  "source": "Urban Green Council",      "query": "site:urbangreencouncil.org NYC building energy 2026"},
    {"category": "Market & Industry News",  "source": "NESEA",                    "query": "site:nesea.org northeast building energy efficiency 2026"},
    {"category": "Market & Industry News",  "source": "Saint-Gobain NOVA",        "query": "site:sgnova.com building materials construction startup 2026"},
    {"category": "Market & Industry News",  "source": "Greenbuild",               "query": "site:greenbuildexpo.com green building news 2026"},
    {"category": "Market & Industry News",  "source": "Office Conversions",       "query": "NYC office to residential hotel conversion project 2026"},
    {"category": "Market & Industry News",  "source": "Facade Retrofits",         "query": "commercial building facade window energy retrofit NYC 2026"},
    {"category": "Market & Industry News",  "source": "Decarbonization",          "query": "commercial building decarbonization retrofit New York 2026"},

    # -- CATEGORY 3: Commercial Real Estate News --
    {"category": "Commercial Real Estate News", "source": "Bisnow",              "query": "site:bisnow.com commercial real estate NYC building 2026"},
    {"category": "Commercial Real Estate News", "source": "CoStar",              "query": "site:costar.com commercial real estate market NYC 2026"},
    {"category": "Commercial Real Estate News", "source": "The Real Deal",       "query": "site:therealdeal.com commercial building NYC 2026"},
    {"category": "Commercial Real Estate News", "source": "BOMA International",  "query": "site:boma.org commercial building owner manager news 2026"},
    {"category": "Commercial Real Estate News", "source": "BOMA New York",       "query": "site:bomany.org NYC commercial real estate building 2026"},
    {"category": "Commercial Real Estate News", "source": "JLL",                 "query": "site:jll.com commercial real estate market NYC office 2026"},
    {"category": "Commercial Real Estate News", "source": "CBRE",                "query": "site:cbre.com commercial real estate NYC market report 2026"},
    {"category": "Commercial Real Estate News", "source": "NYC Climate Office",  "query": "site:nyc.gov commercial building climate energy retrofit 2026"},

    # -- CATEGORY 4: Deals Announced --
    {"category": "Deals Announced", "source": "NYC Commercial Sales",            "query": "commercial building acquisition sale closed NYC 2026"},
    {"category": "Deals Announced", "source": "New England Commercial Sales",    "query": "commercial property sale deal closed New England 2026"},
    {"category": "Deals Announced", "source": "CRE Transactions",               "query": "commercial real estate transaction acquisition announced 2026"},

    # -- CATEGORY 5: Utility News --
    {"category": "Utility News", "source": "Con Edison",                         "query": "Con Edison commercial building energy rebate incentive 2026"},
    {"category": "Utility News", "source": "NYSERDA",                            "query": "NYSERDA commercial building energy efficiency incentive 2026"},
    {"category": "Utility News", "source": "National Grid",                      "query": "National Grid commercial building rebate energy program 2026"},
    {"category": "Utility News", "source": "Eversource",                         "query": "Eversource commercial building energy efficiency rebate 2026"},
    {"category": "Utility News", "source": "PSEG Long Island",                   "query": "PSEG Long Island commercial energy incentive program 2026"},
    {"category": "Utility News", "source": "NY Power Authority",                 "query": "NYPA commercial building clean energy program 2026"},
    {"category": "Utility News", "source": "Duke Energy",                        "query": "Duke Energy commercial building energy efficiency rebate 2026"},
    {"category": "Utility News", "source": "Southern Company",                   "query": "Southern Company commercial building energy efficiency 2026"},
    {"category": "Utility News", "source": "Dominion Energy",                    "query": "Dominion Energy commercial building rebate program 2026"},
    {"category": "Utility News", "source": "PG&E",                               "query": "PGE Pacific Gas Electric commercial building rebate 2026"},
    {"category": "Utility News", "source": "MassCEC",                            "query": "MassCEC Massachusetts commercial building clean energy 2026"},
    {"category": "Utility News", "source": "NEEP",                               "query": "NEEP northeast energy efficiency commercial building 2026"},
]


CATEGORY_EMOJI = {
    "Industry & Adjacent Tech": "\U0001F50D",
    "Market & Industry News": "\U0001F3D7️",
    "Commercial Real Estate News": "\U0001F3E2",
    "Deals Announced": "\U0001F91D",
    "Utility News": "⚡",
}
FALLBACK_EMOJI = "\U0001F4F0"
TEAL, TEAL_DARK, INK = "#1B9FAF", "#158c99", "#1a1a1a"


# ---------------------------------------------------------------------------
# SENT-URL LOG (no repeats across weeks)
# ---------------------------------------------------------------------------

def load_sent_urls() -> set:
    if os.path.exists(SENT_URLS_LOG):
        with open(SENT_URLS_LOG) as f:
            return {line.strip() for line in f if line.strip()}
    return set()


def log_sent_urls(urls: set) -> None:
    os.makedirs(os.path.dirname(SENT_URLS_LOG), exist_ok=True)
    with open(SENT_URLS_LOG, "a") as f:
        for url in sorted(urls):
            f.write(url + "\n")


# ---------------------------------------------------------------------------
# SECTION 1: GENERAL NEWS
# ---------------------------------------------------------------------------

def fetch_all(sent_urls: set) -> list[dict]:
    all_articles = []
    seen_urls = set(sent_urls)
    domain_counts = {}   # how many stories we've taken from each domain this run

    for target in SEARCH_QUERIES:
        print(f"  [{target['category']}] {target['source']}")
        results = search_with_claude(target["query"], WEEK_AGO)
        time.sleep(CALL_GAP_SECONDS)

        for res in results:
            url = res.get("url", "")
            if not url or url in seen_urls:
                continue
            domain = urlparse(url).netloc.lower()
            if domain.startswith("www."):
                domain = domain[4:]
            if any(bad in domain for bad in DENY_DOMAINS):   # SEO / vendor-marketing blogs
                continue
            if domain_counts.get(domain, 0) >= MAX_PER_DOMAIN:  # one site may not flood the digest
                continue
            seen_urls.add(url)
            domain_counts[domain] = domain_counts.get(domain, 0) + 1
            all_articles.append({
                "category":    target["category"],
                "source_name": target["source"],
                "title":       res.get("title", ""),
                "url":         url,
                "snippet":     (res.get("snippet", "") or "")[:600],
            })
        print(f"    -> {len(results)} results")

    print(f"  TOTAL: {len(all_articles)} unique articles")
    return all_articles


def curate_with_claude(articles: list[dict]) -> dict:
    # Cap inputs so an oversized prompt can't hit the model context limit (that was the silent 400 crash).
    capped = []
    for a in articles[:60]:
        a = dict(a)
        a["snippet"] = (a.get("snippet", "") or "")[:600]
        capped.append(a)
    names = list(CATEGORY_EMOJI)

    prompt = f"""You are the intelligence analyst for INOVUES.

{INOVUES_CONTEXT}

Here are articles found this week ({WEEK_AGO} to {TODAY}):
{json.dumps(capped, indent=2)}

Instructions:
1. Sort every article into EXACTLY one of these 5 categories (use these exact names):
   - "{names[0]}" - glazing/window/facade industry news, trade associations, adjacent window tech (smart/solar glass)
   - "{names[1]}" - building energy, decarbonization, retrofits, green building standards, policy, office conversions
   - "{names[2]}" - CRE market trends, vacancy, landlord/owner news, building transactions context
   - "{names[3]}" - commercial building sales and acquisitions only
   - "{names[4]}" - utility rebate programs, incentives, energy rate changes, utility company news
2. Prioritize QUALITY and relevance to INOVUES's actual product (secondary glazing / secondary window retrofits).
   Window film and tint are SUBSTITUTES, not INOVUES tech; include them only as genuine market-shift news, and score
   single-vendor marketing or SEO pages 1-3. Skip purely promotional pages.
3. For each article write a sharp "INOVUES angle": the business implication in 1-2 sentences.
4. Score 1-10: 10=direct sales lead or urgent action, 7-9=strong opportunity, 4-6=useful intel, 1-3=background awareness.
5. Write one punchy headline summary for the whole digest.
6. Aim for up to 8 of the strongest stories total. Only include a story if it scores 4 or higher. If fewer than 8
   qualify, include fewer and reflect the quiet week in the headline. NEVER pad with low-value or SEO content.
7. Only include categories that have at least 1 story.
8. Do not use em dashes.

Return ONLY valid JSON (no markdown fences):
{{
  "headline_summary": "one punchy sentence summarizing the week for INOVUES",
  "categories": [
    {{"name": "exact category name", "stories": [
      {{"source_name": "source", "title": "title", "url": "url", "insight": "INOVUES angle", "score": 7}}
    ]}}
  ]
}}"""
    result = ask_claude_json(prompt, max_tokens=4000)
    if not isinstance(result, dict):
        raise ValueError("could not parse curation JSON")
    return result


def build_fallback_digest(articles: list[dict]) -> dict:
    """If AI curation fails, still deliver the raw articles grouped by category."""
    by_cat: dict[str, list] = {}
    for a in articles:
        by_cat.setdefault(a.get("category", "Market & Industry News"), []).append({
            "source_name": a.get("source_name", ""), "title": a.get("title", ""), "url": a.get("url", ""),
            "insight": (a.get("snippet", "") or "")[:200], "score": 5,
        })
    return {
        "headline_summary": "Automated curation was unavailable this week; raw findings below.",
        "categories": [{"name": c, "stories": st} for c, st in by_cat.items() if st],
    }


# ---------------------------------------------------------------------------
# EMAIL
# ---------------------------------------------------------------------------

def _e(x) -> str:
    return escape(str(x or ""))


def _section_bar(title: str, subtitle: str) -> str:
    return f"""
  <tr><td style="background:{INK};padding:14px 40px;">
    <p style="margin:0;font-size:12px;font-weight:700;letter-spacing:2px;color:white;text-transform:uppercase;">{title}</p>
    <p style="margin:2px 0 0;font-size:11px;color:#9a9a9a;">{subtitle}</p>
  </td></tr>"""


def general_html(digest: dict) -> str:
    cats_html = ""
    for cat in digest.get("categories", []):
        stories = cat.get("stories", [])
        if not stories:
            continue
        rows = ""
        for s in sorted(stories, key=lambda x: x.get("score", 0), reverse=True):
            sc = s.get("score", 5)
            color = TEAL if sc >= 8 else "#5BB8C4" if sc >= 6 else "#9AD4DB"
            rows += f"""
            <tr><td style="padding:16px 0;border-bottom:1px solid #f4f4f4;">
              <table width="100%" cellpadding="0" cellspacing="0"><tr>
                <td width="8" style="vertical-align:top;padding-top:5px;"><div style="width:8px;height:8px;border-radius:50%;background:{color};"></div></td>
                <td style="padding-left:12px;">
                  <p style="margin:0 0 2px;font-size:10px;color:#bbb;text-transform:uppercase;letter-spacing:0.8px;">{_e(s.get('source_name'))}</p>
                  <a href="{_e(s.get('url') or '#')}" style="font-size:15px;font-weight:600;color:{INK};text-decoration:none;line-height:1.4;">{_e(s.get('title'))}</a>
                  <p style="margin:7px 0 0;font-size:13px;color:#555;line-height:1.6;border-left:2px solid {TEAL};padding-left:10px;font-style:italic;">{_e(s.get('insight'))}</p>
                </td>
                <td width="34" style="vertical-align:top;padding-left:8px;text-align:right;"><div style="background:{color};color:white;border-radius:4px;padding:3px 6px;font-size:11px;font-weight:700;display:inline-block;">{sc}</div></td>
              </tr></table>
            </td></tr>"""
        name = cat.get("name", "")
        cats_html += f"""
        <tr><td style="padding:24px 0 0;">
          <p style="margin:0 0 12px;font-size:10px;font-weight:700;letter-spacing:1.8px;color:{TEAL};text-transform:uppercase;">{CATEGORY_EMOJI.get(name, FALLBACK_EMOJI)} {_e(name)}</p>
          <table width="100%" cellpadding="0" cellspacing="0">{rows}</table>
        </td></tr>"""
    if not cats_html:
        cats_html = '<tr><td style="padding:24px 0;color:#aaa;font-size:14px;text-align:center;">No general news stories passed the quality bar this week.</td></tr>'
    return f"""
  <tr><td style="background:white;padding:4px 40px 28px;">
    <table width="100%" cellpadding="0" cellspacing="0">{cats_html}</table>
  </td></tr>"""


def _comp_row(label: str, body_html: str) -> str:
    return f"""
        <tr>
          <td width="74" style="vertical-align:top;padding:6px 0;font-size:10px;font-weight:700;letter-spacing:1px;color:#999;text-transform:uppercase;">{label}</td>
          <td style="vertical-align:top;padding:6px 0;font-size:13px;color:#333;line-height:1.55;">{body_html}</td>
        </tr>"""


def comp_active(r: dict) -> bool:
    """A competitor is shown only if something actually happened."""
    return bool(r.get("news") or r.get("linkedin") or r.get("website") or r.get("so_what"))


def competitor_html(results: list[dict]) -> str:
    blocks = ""
    for r in [r for r in results if comp_active(r)]:
        rows = ""
        if r.get("news"):
            news_html = "".join(
                f'<a href="{_e(n.get("url") or "#")}" style="color:{INK};font-weight:600;text-decoration:none;">{_e(n.get("title"))}</a>'
                f'<br><span style="color:#666;font-style:italic;">{_e(n.get("insight"))}</span><br>'
                for n in r["news"])
            rows += _comp_row("News", news_html)
        if r.get("linkedin"):
            rows += _comp_row("LinkedIn", _e(r["linkedin"]))
        if r.get("website"):
            rows += _comp_row("Website", _e(r["website"]))
        so_what = (f'<p style="margin:6px 0 4px;font-size:13px;color:#555;border-left:2px solid {TEAL};padding-left:10px;font-style:italic;">{_e(r["so_what"])}</p>'
                   if r.get("so_what") else "")
        blocks += f"""
    <tr><td style="padding:18px 0;border-bottom:1px solid #f0f0f0;">
      <p style="margin:0;font-size:15px;font-weight:700;color:{INK};"><span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:{TEAL};margin-right:8px;"></span>{_e(r['name'])}
        <span style="font-size:11px;font-weight:400;color:#bbb;">&nbsp;{_e(r.get('domain'))}</span></p>
      {so_what}
      <table width="100%" cellpadding="0" cellspacing="0" style="margin-top:4px;">{rows}
      </table>
    </td></tr>"""
    if not blocks:
        blocks = ('<tr><td style="padding:20px 0;color:#aaa;font-size:14px;text-align:center;">'
                  'No competitor activity in the last 7 days.</td></tr>')
    failed = [r["name"] for r in results if r.get("error")]
    if failed:
        blocks += (f'<tr><td style="padding:10px 0 0;color:#bbb;font-size:11px;">'
                   f'Could not check this week: {_e(", ".join(failed))} (see logs).</td></tr>')
    return f"""
  <tr><td style="background:white;padding:4px 40px 28px;">
    <table width="100%" cellpadding="0" cellspacing="0">{blocks}</table>
  </td></tr>"""


def build_html(digest: dict, comp_results: list[dict]) -> str:
    headline = digest.get("headline_summary", "Your weekly INOVUES intelligence briefing.")
    total = sum(len(c.get("stories", [])) for c in digest.get("categories", []))
    n_active = sum(1 for r in comp_results if comp_active(r))
    general = "" if ONLY_COMPETITORS else (
        _section_bar("General News", f"{total} stories &middot; relevance scored 1 to 10 by AI") + general_html(digest))
    comp = (_section_bar("Competitor Watch", f"Last 7 days &middot; {n_active} of {len(comp_results)} competitors with activity")
            + competitor_html(comp_results)) if comp_results else ""

    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0"></head>
<body style="margin:0;padding:0;background:#efefef;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;">
<table width="100%" cellpadding="0" cellspacing="0" style="background:#efefef;padding:32px 16px;">
<tr><td align="center"><table width="600" cellpadding="0" cellspacing="0" style="max-width:600px;width:100%;">

  <tr><td style="background:{TEAL};border-radius:12px 12px 0 0;padding:32px 40px;text-align:center;">
    <p style="margin:0;font-size:10px;letter-spacing:2.5px;color:rgba(255,255,255,0.6);text-transform:uppercase;font-weight:600;">Weekly Intelligence Digest</p>
    <p style="margin:8px 0 0;font-size:18px;font-weight:700;color:white;">Week of {WEEK_AGO} to {TODAY}</p>
  </td></tr>
  <tr><td style="background:{TEAL_DARK};padding:14px 40px;">
    <p style="margin:0;font-size:13px;color:rgba(255,255,255,0.9);line-height:1.6;font-style:italic;">"{_e(headline)}"</p>
  </td></tr>
{general}
{comp}
  <tr><td style="background:{INK};border-radius:0 0 12px 12px;padding:20px 40px;text-align:center;border-top:1px solid #333;">
    <p style="margin:0 0 4px;font-size:11px;color:#777;letter-spacing:1px;text-transform:uppercase;">INOVUES &middot; Adaptive Glazing Shields</p>
    <p style="margin:0;font-size:10px;color:#555;">Delivered every Monday at 8 AM Eastern &middot; Powered by Claude AI</p>
  </td></tr>

</table></td></tr></table>
</body></html>"""


def _gmail_api_send(msg) -> None:
    """Send with the Gmail API over HTTPS. The From address must be the account the refresh token belongs to."""
    tok = requests.post("https://oauth2.googleapis.com/token", timeout=20, data={
        "client_id": GMAIL_CLIENT_ID, "client_secret": GMAIL_CLIENT_SECRET,
        "refresh_token": GMAIL_REFRESH_TOKEN, "grant_type": "refresh_token"})
    if tok.status_code >= 400:
        print(f"Gmail token refresh failed {tok.status_code}: {tok.text[:300]}")
        tok.raise_for_status()
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    r = requests.post("https://gmail.googleapis.com/gmail/v1/users/me/messages/send", timeout=30,
                      headers={"Authorization": f"Bearer {tok.json()['access_token']}"}, json={"raw": raw})
    if r.status_code >= 400:
        print(f"Gmail API send failed {r.status_code}: {r.text[:300]}")
        r.raise_for_status()


def _smtp_send(msg) -> None:
    """Fallback: Gmail SMTP on port 587 with STARTTLS (works on Hetzner; blocked on Railway below Pro)."""
    print("Connecting to smtp.gmail.com:587 via STARTTLS")
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as server:
        server.ehlo("localhost")
        server.starttls()
        server.ehlo("localhost")
        server.login(GMAIL_USER, GMAIL_APP_PASS)
        server.sendmail(GMAIL_USER, RECIPIENTS, msg.as_string())


def send_email(html: str, subject: str):
    msg = MIMEMultipart("related")
    msg["From"] = f"INOVUES Intelligence <{GMAIL_USER}>"
    msg["To"] = ", ".join(RECIPIENTS)
    msg["Subject"] = subject
    alt = MIMEMultipart("alternative")
    msg.attach(alt)
    alt.attach(MIMEText(html, "html", "utf-8"))

    if GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET and GMAIL_REFRESH_TOKEN:
        print("Sending via Gmail API (HTTPS)")
        _gmail_api_send(msg)
    else:
        _smtp_send(msg)
    print(f"Sent to {', '.join(RECIPIENTS)}")


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------

def main():
    print(f"INOVUES Weekly Digest - {datetime.now().strftime('%Y-%m-%d %H:%M')}  (covering {WEEK_AGO} to {TODAY})")
    print(f"State dir: {STATE_DIR}  |  test_mode={TEST_MODE}  preview_only={PREVIEW_ONLY}  only_competitors={ONLY_COMPETITORS}")
    os.makedirs(STATE_DIR, exist_ok=True)
    sent_urls = load_sent_urls()

    # Section 1: General News
    digest = {"headline_summary": "", "categories": []}
    if not ONLY_COMPETITORS:
        print("\n== Section 1: General News ==")
        articles = fetch_all(sent_urls)
        try:
            digest = curate_with_claude(articles)
        except Exception as e:
            print(f"! Curation failed ({e}); sending raw fallback so recipients still get the news.")
            digest = build_fallback_digest(articles)

    # Section 2: Competitor Watch (a failure here must never block the General News email)
    print("\n== Section 2: Competitor Watch ==")
    try:
        comp_results = run_competitor_watch(WEEK_AGO, TODAY, INOVUES_CONTEXT, sent_urls)
    except Exception as e:
        print(f"! Competitor Watch failed: {e}")
        comp_results = []
    if not digest.get("headline_summary"):
        digest["headline_summary"] = "Weekly competitor watch."

    html = build_html(digest, comp_results)
    subject = f"INOVUES Weekly Intelligence - {datetime.now().strftime('%b %d, %Y')}"
    if TEST_MODE:
        subject = "[TEST] " + subject
    if PREVIEW_ONLY:
        out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "preview.html")
        with open(out, "w") as f:
            f.write(html)
        print(f"PREVIEW_ONLY: wrote {out}; email NOT sent, URLs NOT logged.")
        return

    send_email(html, subject)
    if TEST_MODE:
        print("TEST_MODE: links NOT recorded, so the real recipients still get these stories. Done.")
        return

    # Log every URL we just sent so it won't appear again in later weeks
    sent = {s["url"] for c in digest.get("categories", []) for s in c.get("stories", []) if s.get("url")}
    sent |= {n["url"] for r in comp_results for n in (r.get("news") or []) if n.get("url")}
    log_sent_urls(sent)
    print(f"Logged {len(sent)} URLs to prevent repeats. Done.")


if __name__ == "__main__":
    main()
