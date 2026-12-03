"""
Shared Claude helpers for the INOVUES digest.

anthropic_post()      - one call to the Anthropic Messages API, with 429 backoff.
search_with_claude()  - Claude + web_search tool, returns [{title, url, snippet}].
ask_claude_json()     - plain Claude call that must return a JSON object.
"""

import json
import os
import re
import time

import requests

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
# Some Anthropic keys are not scoped to one workspace; then the API needs this header.
ANTHROPIC_WORKSPACE_ID = os.environ.get("ANTHROPIC_WORKSPACE_ID", "")

MODEL = os.environ.get("DIGEST_MODEL", "claude-haiku-4-5")
CALL_GAP_SECONDS = int(os.environ.get("CALL_GAP_SECONDS", "15"))  # gap between web searches (avoids 429s)


def anthropic_post(payload: dict, timeout: int = 60, max_retries: int = 4) -> requests.Response:
    """POST to the Anthropic Messages API with 429 backoff and error-body logging.

    On a 429 it waits (increasing) and retries. On any other 4xx/5xx it prints the
    real error body (the API tells you exactly what's wrong, e.g. 'prompt is too long')
    then raises, instead of swallowing it.
    """
    headers = {
        "x-api-key": ANTHROPIC_API_KEY,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    if ANTHROPIC_WORKSPACE_ID:
        headers["anthropic-workspace-id"] = ANTHROPIC_WORKSPACE_ID

    last = None
    for attempt in range(max_retries):
        r = requests.post("https://api.anthropic.com/v1/messages", headers=headers, json=payload, timeout=timeout)
        if r.status_code == 429:
            wait = 20 * (attempt + 1)
            print(f"    Rate limited (429) - waiting {wait}s (attempt {attempt + 1}/{max_retries})")
            time.sleep(wait)
            last = r
            continue
        if r.status_code >= 400:
            print(f"    API error {r.status_code}: {r.text[:800]}")
            r.raise_for_status()
        return r
    print(f"    Still rate limited after {max_retries} attempts.")
    if last is not None:
        last.raise_for_status()
    raise RuntimeError("anthropic_post: no successful response")


def _text_blocks(resp_json: dict) -> list[str]:
    return [b.get("text", "") for b in resp_json.get("content", []) if b.get("type") == "text"]


def _first_json(text: str, opener: str):
    """Find and parse the first JSON array ('[') or object ('{') in a text."""
    closer = "]" if opener == "[" else "}"
    # 1) fenced ```json blocks
    if "```" in text:
        for part in text.split("```"):
            part = part.strip()
            if part.startswith("json"):
                part = part[4:].strip()
            if part.startswith(opener):
                try:
                    return json.loads(part)
                except json.JSONDecodeError:
                    pass
    # 2) outermost brackets
    if opener in text and closer in text:
        chunk = text[text.index(opener): text.rindex(closer) + 1]
        try:
            return json.loads(chunk)
        except json.JSONDecodeError:
            # repair the common issues: trailing commas, raw newlines
            fixed = re.sub(r",\s*([}\]])", r"\1", chunk).replace("\n", " ")
            try:
                return json.loads(fixed)
            except json.JSONDecodeError:
                pass
    return None


def search_with_claude(query: str, week_ago: str, extra_rules: str = "", max_results: int = 5) -> list[dict]:
    """Use Claude with the web_search tool. Returns a list of {title, url, snippet}."""
    prompt = (
        f"Search the web for: {query}\n\n"
        f"IMPORTANT: Only include results published within the last 7 days (after {week_ago}). "
        "Skip anything older. Skip vendor marketing, SEO, and promotional pages.\n"
        f"{extra_rules}\n"
        f"List the top {max_results} recent results as a JSON array with fields: title, url, snippet. "
        "If nothing qualifies, return []. Return ONLY the JSON array, nothing else."
    )
    try:
        r = anthropic_post({
            "model": MODEL,
            "max_tokens": 1500,
            "tools": [{"type": "web_search_20250305", "name": "web_search"}],
            "messages": [{"role": "user", "content": prompt}],
        }, timeout=60)
        for text in _text_blocks(r.json()):
            data = _first_json(text.strip(), "[")
            if isinstance(data, list):
                return [d for d in data if isinstance(d, dict) and d.get("url")]
    except Exception as e:  # never let one search kill the digest
        print(f"    ! search error: {e}")
    return []


def ask_claude_json(prompt: str, max_tokens: int = 2000, timeout: int = 90):
    """Plain Claude call (no tools). Returns the parsed JSON object, or None."""
    r = anthropic_post(
        {"model": MODEL, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]},
        timeout=timeout,
    )
    text = "\n".join(_text_blocks(r.json())).strip()
    return _first_json(text, "{")
