"""
INOVUES Competitor Watch.

For each competitor, every week:
  1. NEWS      - Claude web search for news from the last 7 days.
  2. LINKEDIN  - Apollo company data (headcount, open jobs, funding, description), compared to last week,
                 plus a Claude web search for public LinkedIn posts from the last 7 days.
  3. WEBSITE   - the sitemap (list of all pages) and the text of a few key pages, compared to last week.
                 Sites that block bots get a web search for new pages instead (we never bypass a block).

State (last week's copy of everything) lives in STATE_DIR/competitors/<slug>.json.
On Railway, STATE_DIR is a mounted volume so it survives between runs.
"""

import difflib
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib import robotparser
from urllib.parse import urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup

from ai import CALL_GAP_SECONDS, ask_claude_json, search_with_claude

# ---------------------------------------------------------------------------
# CONFIG
# ---------------------------------------------------------------------------

# To add a competitor: copy one block. "pages" = key pages to watch (the homepage is always watched).
# Leave "pages" out and the bot picks pages from the homepage menu by itself.
COMPETITORS = [
    {"name": "LuxWall",
     "domain": "luxwall.com",
     "site": "https://www.luxwall.com/",
     "pages": ["/resources/news", "/commercial-solutions", "/resources/case-studies", "/office"],
     "about": "vacuum insulating glass (Enthermal), glass-only retrofits of existing windows, LL97 pitch in NYC"},
    {"name": "Alpen (WinSert)",
     "domain": "thinkalpen.com",
     "site": "https://www.thinkalpen.com/",
     "pages": ["/winsert", "/secondary-glazing", "/alpen-commercial-solutions", "/blog"],
     "about": "Alpen High Performance Products, WinSert commercial secondary window inserts, thin glass"},
    {"name": "Indow (IndowPRO)",
     "domain": "indowwindows.com",
     "site": "https://indowwindows.com/",
     "pages": ["/solutions/commercial-window-inserts", "/resources/case-studies", "/about-indow/media",
               "/commercial-storm-windows/office-soundproofing"],
     "about": "acrylic window inserts, IndowPRO commercial dealer program for glazing contractors"},
    {"name": "State Energy Group (NovaVu)",
     "domain": "stateenergygroup.com",
     "site": "https://stateenergygroup.com/",
     "pages": ["/calculator", "/financing-options", "/faq"],
     "about": "NovaVu interior polycarbonate window insert, NYC; formerly Intelligent Energy Group (ienergy-group.com)"},
    {"name": "WexEnergy (WexWindows)",
     "domain": "wexenergy.com",
     "site": "https://wexenergy.com/",
     "pages": ["/blog-2", "/building-owners-and-managers", "/the-technology"],
     "about": "WexWindows interior window inserts, NYC DOB approved without permit"},
    {"name": "Thermolite (RetroWAL)",
     "domain": "thermolitewindows.com",
     "site": "https://thermolitewindows.com/",
     "pages": ["/supplemental-window-systems/curtainwall-retrofits", "/supplemental-window-systems/interior-windows",
               "/past-projects", "/category/case-studies"],
     "about": "Thermolite / RetroWAL interior secondary window and curtain wall retrofit system"},
    {"name": "QUANTA Technologies",
     "domain": "quantapanel.com",
     "site": "https://www.quantapanel.com/",
     "pages": ["/interior-low-e-storm-windows", "/product-comparison", "/quantapanel-700-series"],
     "about": "QUANTAPANEL interior and exterior architectural low-e storm windows, AERC certified"},
    {"name": "Larson (Commercial Insider)",
     "domain": "larsondoors.com",
     "site": "https://larsondoors.com/",
     "about": "Larson Manufacturing storm windows; only its commercial secondary window line (Commercial Insider) matters"},
]

BOT_UA = "INOVUES-Digest-Bot/1.0"          # honest bot name; we obey robots.txt and never fake a browser
HTTP_TIMEOUT = 20
MAX_SITEMAP_URLS = 5000                   # cap for very large sites
MAX_CHILD_SITEMAPS = 25
MAX_EXTRA_PAGES = 4                       # key pages to watch besides the homepage
PAGE_TEXT_CAP = 60_000                    # chars kept per page
KEY_PAGE_WORDS = ["news", "press", "blog", "media", "insight", "product", "commercial",
                  "solution", "project", "case-stud", "resource"]

STATE_DIR = os.environ.get("STATE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "state"))
APOLLO_API_KEY = os.environ.get("APOLLO_API_KEY", "")
APOLLO_FIELDS = {                          # Apollo field -> label in the email
    "estimated_num_employees": "Headcount",
    "short_description": "Company description",
    "latest_funding_stage": "Latest funding stage",
    "latest_funding_round_date": "Latest funding date",
    "total_funding_printed": "Total funding",
    "linkedin_url": "LinkedIn URL",
    "city": "HQ city",
}


# ---------------------------------------------------------------------------
# STATE
# ---------------------------------------------------------------------------

def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def state_path(comp: dict) -> str:
    return os.path.join(STATE_DIR, "competitors", f"{slugify(comp['name'])}.json")


def load_state(comp: dict) -> dict:
    p = state_path(comp)
    if os.path.exists(p):
        with open(p) as f:
            return json.load(f)
    return {}


def save_state(comp: dict, state: dict) -> None:
    p = state_path(comp)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=1)
    os.replace(tmp, p)   # atomic: a crash mid-write never leaves a broken file


# ---------------------------------------------------------------------------
# WEBSITE: fetch (polite), sitemap, page text, diff
# ---------------------------------------------------------------------------

_session = requests.Session()
_session.headers.update({"User-Agent": BOT_UA})
_robots_cache: dict[str, robotparser.RobotFileParser | None] = {}


def _robots(site: str):
    """Return a robots.txt parser, or None if the site blocks us outright (403 on robots.txt)."""
    host = urlparse(site).netloc
    if host in _robots_cache:
        return _robots_cache[host]
    rp = robotparser.RobotFileParser()
    try:
        r = _session.get(urljoin(site, "/robots.txt"), timeout=HTTP_TIMEOUT)
        if r.status_code in (401, 403):
            rp = None
        elif r.status_code >= 400:
            rp.parse([])                      # no robots.txt = everything allowed
        else:
            rp.parse(r.text.splitlines())
    except requests.RequestException:
        rp.parse([])
    _robots_cache[host] = rp
    return rp


def polite_get(url: str):
    """GET a URL only if robots.txt allows it. Returns (status_code, text) or (None, reason)."""
    rp = _robots(url)
    if rp is None:
        return None, "blocked"
    if not rp.can_fetch(BOT_UA, url):
        return None, "disallowed by robots.txt"
    try:
        r = _session.get(url, timeout=HTTP_TIMEOUT)
        return r.status_code, r.text
    except requests.RequestException as e:
        return None, f"error: {e.__class__.__name__}"


def norm_url(u: str) -> str:
    p = urlparse(u.strip())
    host = p.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = p.path.rstrip("/") or "/"
    return urlunparse(("https", host, path, "", "", ""))


def _sitemap_roots(site: str) -> list[list[str]]:
    """Sitemaps named in robots.txt (read all of them), else common guesses (stop at the first that works)."""
    rp = _robots(site)
    if rp is not None and rp.site_maps():
        return [list(rp.site_maps())]
    return [[urljoin(site, p)] for p in ("/sitemap.xml", "/sitemap_index.xml", "/wp-sitemap.xml")]


def _parse_sitemap(xml_text: str):
    """Return (page_urls, child_sitemap_urls) from one sitemap XML."""
    pages, children = [], []
    try:
        root = ET.fromstring(xml_text.encode("utf-8", "ignore"))
    except ET.ParseError:
        return pages, children
    tag = root.tag.split("}")[-1]
    for loc in root.iter():
        if loc.tag.split("}")[-1] == "loc" and loc.text:
            (children if tag == "sitemapindex" else pages).append(loc.text.strip())
    return pages, children


def get_sitemap_urls(site: str):
    """All page URLs from the site's sitemap(s). Returns a sorted list, or None if no sitemap was readable."""
    for roots in _sitemap_roots(site):
        queue, seen_maps, urls, read_any = list(roots), set(), set(), False
        while queue and len(seen_maps) < MAX_CHILD_SITEMAPS and len(urls) < MAX_SITEMAP_URLS:
            sm = queue.pop(0)
            if sm in seen_maps:
                continue
            seen_maps.add(sm)
            code, text = polite_get(sm)
            if code != 200 or "<" not in (text or ""):
                continue
            pages, children = _parse_sitemap(text)
            read_any = read_any or bool(pages or children)
            urls.update(norm_url(u) for u in pages)
            queue.extend(c for c in children if c not in seen_maps)
        if read_any:
            return sorted(urls)[:MAX_SITEMAP_URLS]
    return None


def page_text(html: str) -> str:
    """Visible text of a page, one line per block, without scripts, styles and cookie banners."""
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "noscript", "svg", "iframe", "template"]):
        t.decompose()
    for t in soup.select('[id*="cookie" i], [class*="cookie" i], [id*="consent" i], [class*="consent" i]'):
        t.decompose()
    lines, last = [], None
    for raw in soup.get_text("\n").splitlines():
        line = re.sub(r"\s+", " ", raw).strip()
        if len(line) < 2 or line == last:
            continue
        lines.append(line)
        last = line
    return "\n".join(lines)[:PAGE_TEXT_CAP]


NON_HTML = (".pdf", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".zip", ".mp4", ".doc", ".docx", ".xls", ".xlsx")


def looks_html(text: str) -> bool:
    head = (text or "")[:2000].lower()
    return "<html" in head or "<!doctype html" in head or "<body" in head


def pick_key_pages(comp: dict, home_html: str) -> list[str]:
    """Homepage + the hand-picked pages. If none are set: up to MAX_EXTRA_PAGES top-level menu links
    that look like news/product pages (short paths win, so we get list pages, not single articles)."""
    site = comp["site"]
    home = norm_url(site)
    if comp.get("pages"):
        return [home] + [norm_url(urljoin(site, p)) for p in comp["pages"]]
    host = urlparse(home).netloc
    soup = BeautifulSoup(home_html or "", "html.parser")
    scored = {}
    for a in soup.find_all("a", href=True):
        u = norm_url(urljoin(site, a["href"]))
        path = urlparse(u).path.lower()
        if urlparse(u).netloc != host or u == home or path.endswith(NON_HTML):
            continue
        label = (path + " " + a.get_text(" ")).lower()
        for rank, word in enumerate(KEY_PAGE_WORDS):
            if word in label:
                scored[u] = min(scored.get(u, 9999), path.count("/") * 100 + rank)
                break
    extra = sorted(scored, key=lambda u: (scored[u], u))[:MAX_EXTRA_PAGES]
    return [home] + extra


def diff_lines(old: str, new: str, cap: int = 40):
    """Lines added and removed between two page texts (order-aware)."""
    added, removed = [], []
    for line in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0):
        if line.startswith(("+++", "---", "@@")):
            continue
        if line.startswith("+"):
            added.append(line[1:][:300])
        elif line.startswith("-"):
            removed.append(line[1:][:300])
    return added[:cap], removed[:cap]


def check_website(comp: dict, state: dict) -> dict:
    """Snapshot the site and compare to last week. Returns a dict of raw changes for Claude to summarize."""
    site = comp["site"]
    out = {"blocked": False, "baseline": False, "new_pages": [], "removed_pages": [],
           "page_changes": [], "sitemap_count": None, "notes": []}

    code, home = polite_get(site)
    if code is None and home in ("blocked", "disallowed by robots.txt"):
        out["blocked"] = True
        out["notes"].append(f"site {home} for bots; used web search for new pages instead")
        return out
    if code != 200:
        out["notes"].append(f"homepage returned {code or home}")
        home = ""

    # 1) sitemap = list of all public pages
    urls = get_sitemap_urls(site)
    old_urls = state.get("sitemap")
    if urls is not None:
        out["sitemap_count"] = len(urls)
        if old_urls is None:
            out["baseline"] = True
        else:
            out["new_pages"] = sorted(set(urls) - set(old_urls))[:25]
            out["removed_pages"] = sorted(set(old_urls) - set(urls))[:25]
        state["sitemap"] = urls
    else:
        out["notes"].append("no readable sitemap")

    # 2) text of key pages
    pages = pick_key_pages(comp, home)
    old_pages = state.get("pages", {})
    new_pages = {}
    for url in pages:
        if url == norm_url(site):
            if not looks_html(home):
                continue
            text = page_text(home)
        else:
            c, html = polite_get(url)
            if c == 404 and not url.endswith("/"):
                c, html = polite_get(url + "/")      # some sites (WordPress) need the trailing slash
            if c != 200 or not looks_html(html):
                if old_pages:
                    out["notes"].append(f"could not read {url} ({c or html})")
                continue
            text = page_text(html)
        new_pages[url] = text
        if url in old_pages:
            added, removed = diff_lines(old_pages[url], text)
            if added or removed:
                out["page_changes"].append({"url": url, "added": added, "removed": removed})
        elif old_pages:
            out["notes"].append(f"started watching {url}")
    if not old_pages and new_pages:
        out["baseline"] = True
    # keep last week's copy of pages we could not fetch today, so a blip does not reset the baseline
    for url, text in old_pages.items():
        new_pages.setdefault(url, text)
    state["pages"] = new_pages
    out["watched_pages"] = pages
    return out


# ---------------------------------------------------------------------------
# LINKEDIN PROXY: Apollo company data + open jobs
# ---------------------------------------------------------------------------

def _apollo(method: str, path: str, **kw):
    r = requests.request(method, f"https://api.apollo.io/api/v1{path}",
                         headers={"x-api-key": APOLLO_API_KEY, "Content-Type": "application/json",
                                  "Cache-Control": "no-cache"},
                         timeout=30, **kw)
    r.raise_for_status()
    return r.json()


def apollo_bulk_enrich(domains: list[str]) -> dict:
    """{domain: organization dict} for up to 10 domains. 1 Apollo credit per company."""
    if not APOLLO_API_KEY:
        return {}
    try:
        data = _apollo("POST", "/organizations/bulk_enrich", params=[("domains[]", d) for d in domains])
    except Exception as e:
        print(f"    ! Apollo enrich failed: {e}")
        return {}
    orgs = {}
    for org in data.get("organizations") or []:
        if not org:
            continue
        dom = (org.get("primary_domain") or org.get("website_url") or "").lower()
        for d in domains:
            if d in dom:
                orgs[d] = org
    return orgs


def apollo_jobs(org_id: str) -> list[dict] | None:
    """Open job postings (first page). 1 Apollo credit per page. None = could not read."""
    if not APOLLO_API_KEY or not org_id:
        return None
    try:
        data = _apollo("GET", f"/organizations/{org_id}/job_postings", params={"per_page": 50})
    except Exception as e:
        print(f"    ! Apollo jobs failed: {e}")
        return None
    jobs = data.get("organization_job_postings") or data.get("job_postings") or []
    return [{"title": j.get("title", ""), "url": j.get("url", ""), "city": j.get("city") or ""} for j in jobs]


def check_apollo(org: dict | None, state: dict) -> dict:
    """Compare Apollo company fields and open jobs to last week."""
    out = {"available": bool(org), "baseline": False, "field_changes": [], "new_jobs": [],
           "closed_jobs": [], "snapshot": {}}
    if not org:
        return out
    snap = {k: org.get(k) for k in APOLLO_FIELDS}
    out["snapshot"] = snap
    old = state.get("apollo")
    if old is None:
        out["baseline"] = True
    else:
        for k, label in APOLLO_FIELDS.items():
            if old.get(k) != snap.get(k) and snap.get(k) not in (None, ""):
                out["field_changes"].append({"field": label, "old": old.get(k), "new": snap.get(k)})
    state["apollo"] = snap

    jobs = apollo_jobs(org.get("id"))
    if jobs is not None:
        old_jobs = state.get("jobs")
        titles = sorted({j["title"] for j in jobs if j["title"]})
        out["open_jobs"] = titles
        if old_jobs is not None:
            out["new_jobs"] = sorted(set(titles) - set(old_jobs))
            out["closed_jobs"] = sorted(set(old_jobs) - set(titles))
        state["jobs"] = titles
    return out


def headcount_line(change: dict) -> str:
    """'Headcount 54 -> 61 (+7, +13%)' with the math shown."""
    try:
        old, new = int(change["old"]), int(change["new"])
        delta = new - old
        pct = (delta / old * 100) if old else 0
        return f"Headcount {old} -> {new} ({delta:+d}; {delta:+d} / {old} = {pct:+.0f}%)"
    except (TypeError, ValueError):
        return f"Headcount {change['old']} -> {change['new']}"


# ---------------------------------------------------------------------------
# CLAUDE: search + summarize
# ---------------------------------------------------------------------------

def _web_searches(comp: dict, week_ago: str, site_blocked: bool) -> dict:
    name, about = comp["name"], comp["about"]
    res = {}
    res["news"] = search_with_claude(
        f'"{name.split(" (")[0]}" {comp["domain"]} news announcement',
        week_ago,
        extra_rules=f"Only results that are actually about this company ({about}). Ignore other companies with similar names.",
    )
    time.sleep(CALL_GAP_SECONDS)
    res["linkedin"] = search_with_claude(
        f'site:linkedin.com {name.split(" (")[0]} posts',
        week_ago,
        extra_rules=("Only public LinkedIn posts or articles by this company's page or its employees "
                     f"about the company ({about}). Use the post date, not the profile date."),
    )
    time.sleep(CALL_GAP_SECONDS)
    if site_blocked:
        res["site_pages"] = search_with_claude(
            f"site:{comp['domain']}",
            week_ago,
            extra_rules="List pages on this website that were published or updated in the last 7 days.",
        )
        time.sleep(CALL_GAP_SECONDS)
    return res


def _summarize(comp: dict, signals: dict, week_ago: str, today: str, inovues_context: str) -> dict:
    prompt = f"""You are the competitive-intelligence analyst for INOVUES.
{inovues_context}

Competitor: {comp['name']} ({comp['domain']}): {comp['about']}
Period: {week_ago} to {today}.

Raw signals collected this week (JSON):
{json.dumps(signals, indent=1, default=str)[:24000]}

Rules:
- "news": only real news from this period that is about THIS company. Drop duplicates, old items, unrelated
  companies, and pure SEO. For each: title, url, and a 1-sentence "insight" (what it means for INOVUES).
- "linkedin": 1-2 plain sentences on what changed on their LinkedIn/company profile: headcount, new or closed
  job openings, funding, description, notable posts. Use the numbers given (keep any math exactly as given).
  If it is a baseline week, state the current numbers. Empty string if nothing to report.
- "website": 1-2 plain sentences on what changed on their website: new or removed pages (say what the pages are
  about), and real content changes on key pages (new product, new claim, new project, price, partner).
  IGNORE noise: dates, counters, rotating testimonials, cookie text, tiny wording edits. If it is a baseline
  week, say "Baseline saved; changes show from next week." Empty string if nothing meaningful changed.
- "so_what": one short sentence on the business meaning for INOVUES, or empty string if nothing happened.
- Plain words. No em dashes. Do not invent facts that are not in the signals.

Return ONLY JSON:
{{"news": [{{"title": "", "url": "", "insight": ""}}], "linkedin": "", "website": "", "so_what": ""}}"""
    try:
        data = ask_claude_json(prompt, max_tokens=1500)
        if isinstance(data, dict):
            return data
    except Exception as e:
        print(f"    ! summary failed for {comp['name']}: {e}")
    return {}


def _has_signal(s: dict) -> bool:
    w, a = s["website"], s["apollo"]
    return bool(
        s["search"].get("news") or s["search"].get("linkedin") or s["search"].get("site_pages")
        or w.get("new_pages") or w.get("removed_pages") or w.get("page_changes") or w.get("baseline")
        or a.get("field_changes") or a.get("new_jobs") or a.get("closed_jobs") or a.get("baseline")
    )


# ---------------------------------------------------------------------------
# MAIN ENTRY
# ---------------------------------------------------------------------------

def run_competitor_watch(week_ago: str, today: str, inovues_context: str, sent_urls: set) -> list[dict]:
    """Run all checks for all competitors. Returns one result dict per competitor for the email."""
    print(f"  Apollo: {'on' if APOLLO_API_KEY else 'OFF (no APOLLO_API_KEY)'}  |  state: {STATE_DIR}")
    orgs = apollo_bulk_enrich([c["domain"] for c in COMPETITORS])
    results = []
    for comp in COMPETITORS:
        print(f"  [Competitor] {comp['name']}")
        state = load_state(comp)
        first_run = not state
        result = {"name": comp["name"], "domain": comp["domain"], "news": [], "linkedin": "",
                  "website": "", "so_what": "", "error": ""}
        try:
            website = check_website(comp, state)
            apollo = check_apollo(orgs.get(comp["domain"]), state)
            search = _web_searches(comp, week_ago, website["blocked"])
            # drop news we already sent in earlier weeks
            search["news"] = [n for n in search.get("news", []) if n.get("url") not in sent_urls]

            # headcount math is done here in Python, not by the model
            for ch in apollo.get("field_changes", []):
                if ch["field"] == "Headcount":
                    ch["math"] = headcount_line(ch)

            signals = {"first_run": first_run, "website": website, "apollo": apollo, "search": search}
            if _has_signal(signals):
                summary = _summarize(comp, signals, week_ago, today, inovues_context)
                time.sleep(CALL_GAP_SECONDS)
            else:
                summary = {}
            result.update({k: summary.get(k) or result[k] for k in ("news", "linkedin", "website", "so_what")})
            # facts we can state without the model, in case the summary call failed
            if not result["website"] and website.get("baseline"):
                result["website"] = "Baseline saved; changes show from next week."
            if not result["website"] and website.get("blocked"):
                result["website"] = "Site blocks bots. No new pages found by web search."
            if not result["linkedin"] and apollo.get("baseline") and apollo.get("snapshot", {}).get("estimated_num_employees"):
                n_jobs = len(apollo.get("open_jobs", []))
                result["linkedin"] = (f"Baseline: {apollo['snapshot']['estimated_num_employees']} employees, "
                                      f"{n_jobs} open jobs. Changes show from next week.")
            state["last_run"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            save_state(comp, state)
        except Exception as e:
            print(f"    ! {comp['name']} failed: {e}")
            result["error"] = "Check failed this week; see logs."
        results.append(result)
    return results
