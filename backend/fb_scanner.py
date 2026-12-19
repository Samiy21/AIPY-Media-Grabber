"""Facebook Page Reels scanner using safe human-paced WebView2 browsing and cookie injection."""

from __future__ import annotations

import random
import re
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from backend.ig_session import FACEBOOK_COOKIE_DOMAINS, read_netscape_cookies_for_domains

_REEL_ID_RE = re.compile(r"/reel/(\d+)")
_VIEW_COMPACT_RE = re.compile(
    r"^\s*([\d.,]+)\s*([KMB]?)\s*(?:views?|plays?)?\s*$",
    re.IGNORECASE,
)
_VIEW_PHRASE_RE = re.compile(
    r"([\d.,]+)\s*([KMB]?)\s*(?:views?|plays?)\b",
    re.IGNORECASE,
)

# Runs inside the hidden Edge WebView2 scanner window to gather loaded Reels cards
_DOM_EXTRACT_JS = r"""
(() => {
  const seen = new Map();
  const anchors = Array.from(document.querySelectorAll('a[href*="/reel/"]')).sort((a, b) => {
    const ra = a.getBoundingClientRect();
    const rb = b.getBoundingClientRect();
    const rowDiff = Math.round(ra.top / 32) - Math.round(rb.top / 32);
    return rowDiff !== 0 ? rowDiff : ra.left - rb.left;
  });
  const viewTokenRe = /^\s*[\d.,]+\s*[KMB]?\s*(?:views?|plays?)?\s*$/i;
  const viewPhraseRe = /([\d.,]+\s*[KMB]?)\s*(?:views?|plays?)/i;
  const durRe = /^\s*\d{1,2}:\d{2}(?::\d{2})?\s*$/;

  const findCardScope = (anchor) => {
    let cur = anchor;
    for (let i = 0; i < 4 && cur && cur.parentElement; i++) {
      const parent = cur.parentElement;
      const reelLinks = new Set(
        Array.from(parent.querySelectorAll('a[href*="/reel/"]'))
          .map((a) => (a.getAttribute('href') || '').match(/\/reel\/(\d+)/)?.[1])
          .filter(Boolean)
      );
      if (reelLinks.size > 1) break;
      cur = parent;
    }
    return cur || anchor;
  };

  const placeholderRe = /^(reel\s*tile\s*preview|video|thumbnail|play|watch|open\s*reel|no\s*photo\s*description\s*available|may\s*be\s*an\s*image\s*of)/i;
  const isUsefulTitle = (t) => {
    const s = (t || '').trim();
    if (!s || s.length < 3) return false;
    if (placeholderRe.test(s)) return false;
    if (viewTokenRe.test(s) || durRe.test(s)) return false;
    return true;
  };

  const h1 = document.querySelector('h1');
  const pageHeading = (h1 && h1.innerText ? h1.innerText : '').trim().toLowerCase();

  for (const anchor of anchors) {
    const href = anchor.getAttribute('href') || anchor.href || '';
    const m = href.match(/\/reel\/(\d+)/);
    if (!m) continue;
    const id = m[1];
    const scope = findCardScope(anchor);

    let thumb = '';
    const imgs = Array.from(scope.querySelectorAll('img'));
    for (const img of imgs) {
      const src = img.currentSrc || img.src || '';
      if (src && !src.startsWith('data:image/svg')) {
        thumb = src;
        if (img.naturalWidth >= 100 || src.includes('fbcdn') || src.includes('scontent')) break;
      }
    }

    let viewsText = '';
    let durationText = '';
    const textNodes = Array.from(scope.querySelectorAll('span, div[dir="auto"], strong'));
    for (const node of textNodes) {
      if (node.children.length > 2) continue;
      const txt = (node.innerText || node.textContent || '').trim();
      if (!txt || txt.length > 28) continue;
      if (durRe.test(txt)) {
        if (!durationText) durationText = txt;
        continue;
      }
      if (viewTokenRe.test(txt) && !txt.includes(':')) {
        viewsText = txt;
      } else {
        const pm = txt.match(viewPhraseRe);
        if (pm && !viewsText) viewsText = pm[1];
      }
    }

    if (!viewsText) {
      const ariaAll = [
        anchor.getAttribute('aria-label') || '',
        ...Array.from(scope.querySelectorAll('[aria-label]')).map((n) => n.getAttribute('aria-label') || ''),
      ].join(' ');
      const pm = ariaAll.match(viewPhraseRe);
      if (pm) viewsText = pm[1];
    }

    let title = '';
    const candidateTexts = [
      anchor.getAttribute('aria-label') || '',
      ...Array.from(scope.querySelectorAll('[aria-label]')).map((n) => n.getAttribute('aria-label') || ''),
      ...imgs.map((i) => i.getAttribute('alt') || ''),
      ...textNodes.map((n) => n.innerText || n.textContent || ''),
    ];
    for (const rawCand of candidateTexts) {
      const cleaned = rawCand.replace(/\s+/g, ' ').trim();
      if (!isUsefulTitle(cleaned)) continue;
      if (pageHeading && cleaned.toLowerCase() === pageHeading) continue;
      title = cleaned;
      break;
    }
    if (!title) {
      title = `Reel #${id.slice(-6)}`;
    }

    const existing = seen.get(id);
    if (!existing || (!existing.views_text && viewsText) || (!existing.thumbnail && thumb)) {
      seen.set(id, {
        id,
        url: `https://www.facebook.com/reel/${id}/`,
        thumbnail: thumb || (existing && existing.thumbnail) || '',
        views_text: viewsText || (existing && existing.views_text) || '',
        duration_text: durationText || (existing && existing.duration_text) || '',
        title: title.slice(0, 140),
      });
    }
  }

  const badHeadingRe = /^(notifications?|chats?|menu|search|home|watch|reels?|facebook|video|messages?|messenger)$/i;
  const pickPageName = () => {
    const candidates = [
      ...Array.from(document.querySelectorAll('[role="main"] h1')),
      ...Array.from(document.querySelectorAll('h1')),
    ];
    for (const el of candidates) {
      const txt = (el && el.innerText ? el.innerText : '').trim();
      if (txt && !badHeadingRe.test(txt)) return txt;
    }
    const docTitle = String(document.title || '')
      .replace(/^\(\d+\)\s*/, '')
      .replace(/\s*\|\s*Facebook\s*$/i, '')
      .trim();
    return badHeadingRe.test(docTitle) ? '' : docTitle;
  };
  const rawTitle = pickPageName();
  const bodyText = (document.body && document.body.innerText ? document.body.innerText : '').slice(0, 1200);
  const hrefNow = String(window.location.href || '');
  const loginGate =
    hrefNow.includes('/login') ||
    hrefNow.includes('/checkpoint') ||
    (/log\s+into\s+facebook/i.test(bodyText) && seen.size === 0) ||
    (/see\s+more\s+from/i.test(bodyText) && /log\s+in/i.test(bodyText) && seen.size === 0);

  return {
    page_name: rawTitle.replace(/\s*\|\s*Facebook\s*$/i, '').slice(0, 100),
    login_gate: Boolean(loginGate),
    has_spinner: Boolean(document.querySelector('[role="progressbar"]')),
    scroll_height: document.documentElement ? document.documentElement.scrollHeight : 0,
    items: Array.from(seen.values()),
  };
})()
"""

_SCROLL_STEP_JS = r"""
(() => {
  const anchors = Array.from(document.querySelectorAll('a[href*="/reel/"]')).sort((a, b) => {
    const ra = a.getBoundingClientRect();
    const rb = b.getBoundingClientRect();
    const rowDiff = Math.round(ra.top / 32) - Math.round(rb.top / 32);
    return rowDiff !== 0 ? rowDiff : ra.left - rb.left;
  });
  const lastAnchor = anchors.length ? anchors[anchors.length - 1] : null;
  if (lastAnchor && typeof lastAnchor.scrollIntoView === 'function') {
    try {
      lastAnchor.scrollIntoView({ block: 'end', behavior: 'instant' });
    } catch (_) {}
  }
  const se = document.scrollingElement || document.documentElement || document.body;
  if (se) {
    se.scrollTop = se.scrollHeight;
  }
  window.scrollTo(0, (se ? se.scrollHeight : 999999));
  window.dispatchEvent(new Event('scroll'));
  return se ? se.scrollHeight : 0;
})()
"""


def normalize_facebook_reels_url(url: str) -> str:
    """Normalize a Facebook Page/Profile URL to its canonical /reels/ destination."""
    raw = (url or "").strip()
    if not raw:
        raise ValueError("Please enter a Facebook Page link.")
    if not re.match(r"^https?://", raw, re.IGNORECASE):
        raw = f"https://{raw}"

    parsed = urllib.parse.urlparse(raw)
    host = (parsed.hostname or "").lower()
    if not any(d in host for d in ("facebook.com", "fb.com")):
        raise ValueError("Please enter a valid Facebook Page URL (facebook.com/...).")

    path = parsed.path or "/"
    qs = urllib.parse.parse_qs(parsed.query)

    if path.rstrip("/").lower() == "/profile.php" and "id" in qs and qs["id"]:
        pid = qs["id"][0].strip()
        return f"https://www.facebook.com/profile.php?id={urllib.parse.quote(pid)}&sk=reels_tab"

    if "/reel/" in path.lower():
        raise ValueError(
            "That looks like a single Reel link. Paste a Facebook Page link (e.g. facebook.com/pagename/reels) to scan a full page."
        )

    clean_path = "/" + path.strip("/")
    segments = [seg for seg in clean_path.split("/") if seg]
    if not segments:
        raise ValueError("Please enter a specific Facebook Page URL (e.g. facebook.com/pagename).")

    if segments[-1].lower() in ("reels", "videos", "posts", "about", "photos", "mentions"):
        segments = segments[:-1]
    if not segments:
        raise ValueError("Could not detect a Facebook Page name from that URL.")

    page_slug = "/".join(segments)
    return f"https://www.facebook.com/{page_slug}/reels/"


def parse_view_count(raw_text: str) -> tuple[int, str]:
    """Parse view text ('753K', '2.8K', '1.2M views', '4,520') -> (int_count, compact_label)."""
    text = str(raw_text or "").strip()
    if not text:
        return 0, "0"

    m = _VIEW_COMPACT_RE.match(text) or _VIEW_PHRASE_RE.search(text)
    if not m:
        return 0, text

    num_str = m.group(1).replace(",", "")
    suffix = (m.group(2) or "").upper()
    try:
        base = float(num_str)
    except ValueError:
        return 0, text

    mult = {"": 1, "K": 1_000, "M": 1_000_000, "B": 1_000_000_000}.get(suffix, 1)
    count = max(0, int(round(base * mult)))
    return count, format_compact_views(count)


def format_compact_views(count: int) -> str:
    """Format integer view count neatly for 9:16 card badges ('753K', '2.8K', '1.2M')."""
    n = max(0, int(count or 0))
    if n >= 1_000_000_000:
        val = n / 1_000_000_000
        return f"{val:.1f}B".replace(".0B", "B")
    if n >= 1_000_000:
        val = n / 1_000_000
        return f"{val:.1f}M".replace(".0M", "M")
    if n >= 1_000:
        val = n / 1_000
        return f"{val:.1f}K".replace(".0K", "K")
    return str(n)


def normalize_scanned_reel_items(
    raw_items: list[dict[str, Any]],
    existing_by_id: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Merge, deduplicate, and normalize raw DOM-extracted reel items preserving discovery order."""
    merged: dict[str, dict[str, Any]] = dict(existing_by_id or {})
    next_order = len(merged)

    for item in raw_items or []:
        url = str(item.get("url") or "").strip()
        rid = str(item.get("id") or "").strip()
        if not rid and url:
            m = _REEL_ID_RE.search(url)
            if m:
                rid = m.group(1)
        if not rid:
            continue

        canonical_url = f"https://www.facebook.com/reel/{rid}/"
        views_int, views_label = parse_view_count(item.get("views_text", ""))
        if views_int == 0 and isinstance(item.get("views"), int) and item["views"] > 0:
            views_int = item["views"]
            views_label = format_compact_views(views_int)

        prev = merged.get(rid)
        if prev is None:
            merged[rid] = {
                "id": rid,
                "url": canonical_url,
                "title": str(item.get("title") or f"Facebook Reel {rid}").strip(),
                "thumbnail": str(item.get("thumbnail") or "").strip(),
                "views": views_int,
                "views_text": views_label,
                "duration_text": str(item.get("duration_text") or "").strip(),
                "order": next_order,
            }
            next_order += 1
        else:
            if views_int > prev.get("views", 0):
                prev["views"] = views_int
                prev["views_text"] = views_label
            if not prev.get("thumbnail") and item.get("thumbnail"):
                prev["thumbnail"] = str(item["thumbnail"]).strip()
            if (not prev.get("title") or prev["title"].startswith("Facebook Reel ")) and item.get("title"):
                prev["title"] = str(item["title"]).strip()
            if not prev.get("duration_text") and item.get("duration_text"):
                prev["duration_text"] = str(item["duration_text"]).strip()

    return list(merged.values())


def _get_core_webview2(browser: Any) -> Any:
    """Resolve Microsoft Edge CoreWebView2 object from pywebview BrowserView."""
    if browser is None:
        return None
    for cand in (
        getattr(browser, "webview", None),
        getattr(getattr(browser, "browser", None), "webview", None),
        getattr(getattr(browser, "webview", None), "webview", None),
    ):
        if cand is not None and getattr(cand, "CoreWebView2", None) is not None:
            return cand.CoreWebView2
    return None


def _inject_facebook_cookies_into_webview(window: Any, cookies_file: str) -> int:
    """Inject Facebook Netscape cookies into a WebView2 window's CookieManager safely."""
    rows = read_netscape_cookies_for_domains(cookies_file, FACEBOOK_COOKIE_DOMAINS)
    if not rows:
        return 0

    try:
        from webview.platforms.winforms import BrowserView  # type: ignore
        import System  # type: ignore
    except Exception:
        return 0

    # Wait briefly for BrowserView & CoreWebView2 readiness
    browser = None
    for _ in range(50):
        browser = BrowserView.instances.get(window.uid)
        if _get_core_webview2(browser) is not None:
            break
        time.sleep(0.12)

    if browser is None:
        return 0

    done = threading.Event()
    injected = {"count": 0}

    def _apply() -> None:
        try:
            core = _get_core_webview2(browser)
            if core is None:
                return
            cm = core.CookieManager
            for row in rows:
                try:
                    domain = row["domain"]
                    if not domain.startswith(".") and domain.lower() == "facebook.com":
                        domain = ".facebook.com"
                    cookie = cm.CreateCookie(row["name"], row["value"], domain, row["path"])
                    exp_ts = int(row.get("expires") or 0)
                    if exp_ts > 0:
                        try:
                            cookie.Expires = System.DateTimeOffset.FromUnixTimeSeconds(exp_ts).UtcDateTime
                        except Exception:
                            pass
                    cookie.IsSecure = bool(row.get("secure", True))
                    cm.AddOrUpdateCookie(cookie)
                    injected["count"] += 1
                except Exception:
                    pass
        finally:
            done.set()

    try:
        if getattr(browser, "IsDisposed", False) or not getattr(browser, "IsHandleCreated", False):
            return 0
        browser.Invoke(System.Action(_apply))
        done.wait(timeout=5.0)
    except Exception:
        return 0
    return injected["count"]


def scan_facebook_page_reels(
    page_url: str,
    max_reels: int = 100,
    fb_cookies_file: str = "",
    existing_items: list[dict[str, Any]] | None = None,
    stop_event: threading.Event | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """
    Scan a Facebook Page's Reels tab inside an off-screen WebView2 window using human-paced scrolling.

    Supports incremental continuation when existing_items is provided (e.g. Load +50 More).
    """
    import webview  # type: ignore

    target_url = normalize_facebook_reels_url(page_url)
    cap = max(1, min(1000, int(max_reels or 100)))
    stop = stop_event or threading.Event()

    scan_win = webview.create_window(
        title="FB Reels Scanner",
        url="about:blank",
        width=1280,
        height=920,
        x=-3200,
        y=-3200,
        hidden=False,
        focus=False,
        resizable=False,
        text_select=False,
    )

    items_by_id: dict[str, dict[str, Any]] = {
        str(it["id"]): dict(it) for it in (existing_items or []) if it.get("id")
    }
    page_name = ""
    login_gate = False

    def emit(status_msg: str, scanning: bool = True) -> None:
        if not on_progress:
            return
        ordered = list(items_by_id.values())
        total_views = sum(int(i.get("views") or 0) for i in ordered)
        on_progress(
            {
                "scanning": scanning,
                "status": status_msg,
                "page_name": page_name,
                "target_url": target_url,
                "count": len(ordered),
                "total_views": total_views,
                "total_views_text": format_compact_views(total_views),
                "items": ordered,
            }
        )

    try:
        emit("Preparing scanner session...", scanning=True)
        if fb_cookies_file:
            emit("Loading Facebook cookies...", scanning=True)
            _inject_facebook_cookies_into_webview(scan_win, fb_cookies_file)

        emit("Opening Facebook Page Reels...", scanning=True)
        scan_win.load_url(target_url)

        # Wait for initial Facebook DOM hydration (with stop check)
        for _ in range(28):
            if stop.is_set():
                break
            try:
                snap = scan_win.evaluate_js(_DOM_EXTRACT_JS)
                if isinstance(snap, dict) and (snap.get("items") or snap.get("login_gate")):
                    break
            except Exception:
                pass
            stop.wait(timeout=0.35)

        no_new_rounds = 0
        last_scroll_h = 0
        max_rounds = max(18, min(200, (cap // 4) + 18))

        for round_idx in range(max_rounds):
            if stop.is_set():
                break

            try:
                snap = scan_win.evaluate_js(_DOM_EXTRACT_JS)
            except Exception:
                snap = None

            if isinstance(snap, dict):
                if snap.get("page_name") and not page_name:
                    page_name = str(snap["page_name"]).strip()
                login_gate = bool(snap.get("login_gate"))
                has_spinner = bool(snap.get("has_spinner"))
                scroll_h = int(snap.get("scroll_height") or 0)
                before_count = len(items_by_id)
                updated_list = normalize_scanned_reel_items(snap.get("items") or [], items_by_id)
                items_by_id = {it["id"]: it for it in updated_list}
                after_count = len(items_by_id)

                if after_count > cap:
                    # Trim discovery list strictly to requested scan cap
                    capped = updated_list[:cap]
                    items_by_id = {it["id"]: it for it in capped}
                    emit(f"Reached limit ({cap} reels)", scanning=False)
                    break

                if after_count > before_count:
                    no_new_rounds = 0
                    emit(f"Scanning... {after_count} reels found", scanning=True)
                else:
                    if scroll_h > last_scroll_h or has_spinner:
                        no_new_rounds = max(0, no_new_rounds)
                    no_new_rounds += 1
                    emit(
                        f"Loading more reels... ({after_count} found)",
                        scanning=True,
                    )
                last_scroll_h = max(last_scroll_h, scroll_h)

                if after_count >= cap:
                    break
                if no_new_rounds >= (9 if has_spinner else 7):
                    break
                if login_gate and after_count == 0 and round_idx >= 1:
                    break
            else:
                no_new_rounds += 1
                if no_new_rounds >= 7:
                    break

            # Human-paced scroll step using scrollIntoView + bottom scroll
            try:
                scan_win.evaluate_js(_SCROLL_STEP_JS)
            except Exception:
                pass

            delay = random.uniform(1.6, 2.35) if no_new_rounds > 0 else random.uniform(1.25, 1.85)
            stop.wait(timeout=delay)

        final_items = list(items_by_id.values())
        if len(final_items) == 0 and login_gate:
            return {
                "ok": False,
                "login_required": True,
                "error": (
                    "Facebook asked to log in to view Reels on this page. "
                    "Add a secondary account's Facebook cookies.txt in Settings > Instagram & Cookies and scan again."
                ),
                "page_name": page_name,
                "target_url": target_url,
                "items": [],
            }

        if len(final_items) == 0:
            return {
                "ok": False,
                "login_required": False,
                "error": (
                    "No Reels were found on that page. Verify the page has a public Reels tab "
                    "or add Facebook cookies.txt in Settings > Instagram & Cookies."
                ),
                "page_name": page_name,
                "target_url": target_url,
                "items": [],
            }

        total_views = sum(int(i.get("views") or 0) for i in final_items)
        status_note = (
            f"Stopped early — {len(final_items)} reels ready"
            if stop.is_set()
            else f"Scan complete — {len(final_items)} reels ready"
        )
        emit(status_note, scanning=False)
        return {
            "ok": True,
            "stopped": stop.is_set(),
            "page_name": page_name or "Facebook Page",
            "target_url": target_url,
            "count": len(final_items),
            "total_views": total_views,
            "total_views_text": format_compact_views(total_views),
            "items": final_items,
        }
    finally:
        try:
            scan_win.destroy()
        except Exception:
            pass
