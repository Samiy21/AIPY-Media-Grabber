"""Instagram Profile Reels scanner using off-screen WebView2 and connected Instagram session cookies."""

from __future__ import annotations

import random
import re
import threading
import time
import urllib.parse
from typing import Any, Callable

from backend.fb_scanner import (
    _get_core_webview2,
    format_compact_views,
    parse_view_count,
)
from backend.ig_session import (
    INSTAGRAM_COOKIE_DOMAINS,
    get_ig_cookies_file,
    read_netscape_cookies_for_domains,
)

_IG_REEL_CODE_RE = re.compile(r"/reel/([A-Za-z0-9_-]+)")

_IG_DOM_EXTRACT_JS = r"""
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

  for (const anchor of anchors) {
    const href = anchor.getAttribute('href') || anchor.href || '';
    const m = href.match(/\/reel\/([A-Za-z0-9_-]+)/);
    if (!m) continue;
    const id = m[1];
    const scope = anchor.closest('div') || anchor;

    let scopeRoot = anchor;
    for (let step = 0; step < 4; step += 1) {
      const parent = scopeRoot.parentElement;
      if (!parent || parent === document.body) break;
      if (parent.querySelectorAll('a[href*="/reel/"]').length === 1) {
        scopeRoot = parent;
      } else {
        break;
      }
    }

    const pickSrcset = (ss) => {
      if (!ss) return '';
      const parts = String(ss).split(',').map((s) => s.trim()).filter(Boolean);
      for (let i = parts.length - 1; i >= 0; i -= 1) {
        const u = parts[i].split(/\s+/)[0] || '';
        if (/^https?:\/\//i.test(u)) return u;
      }
      return '';
    };

    let thumb = '';
    const imgs = Array.from(scopeRoot.querySelectorAll('img'));
    let fallbackImg = '';
    for (const img of imgs) {
      const src =
        img.currentSrc ||
        img.src ||
        img.getAttribute('src') ||
        pickSrcset(img.getAttribute('srcset')) ||
        '';
      if (!src || src.startsWith('data:image/svg')) continue;
      const w = img.naturalWidth || img.width || 0;
      const h = img.naturalHeight || img.height || 0;
      if ((w > 0 && w < 48) && (h > 0 && h < 48)) {
        if (!fallbackImg) fallbackImg = src;
        continue;
      }
      thumb = src;
      break;
    }
    if (!thumb && fallbackImg) thumb = fallbackImg;

    if (!thumb) {
      const vid = scopeRoot.querySelector('video');
      const poster = vid ? (vid.getAttribute('poster') || '') : '';
      if (poster && !poster.startsWith('data:image/svg')) thumb = poster;
    }
    if (!thumb) {
      const inlineBgEls = Array.from(scopeRoot.querySelectorAll('[style*="background"]'));
      for (const el of [scopeRoot, anchor, ...inlineBgEls]) {
        try {
          const bg = el.style && el.style.backgroundImage ? el.style.backgroundImage : '';
          const bm = bg.match(/url\(["']?(https?:\/\/[^"')]+)["']?\)/i);
          if (bm && bm[1]) {
            thumb = bm[1];
            break;
          }
        } catch (_) {}
      }
    }
    if (!thumb) {
      const bgEls = [scopeRoot, anchor, ...Array.from(scopeRoot.querySelectorAll('div, span')).slice(0, 60)];
      for (const el of bgEls) {
        try {
          const bg = getComputedStyle(el).backgroundImage || '';
          const bm = bg.match(/url\(["']?(https?:\/\/[^"')]+)["']?\)/i);
          if (bm && bm[1]) {
            thumb = bm[1];
            break;
          }
        } catch (_) {}
      }
    }

    let viewsText = '';
    const spans = Array.from(anchor.querySelectorAll('span'));
    for (const sp of spans) {
      if (sp.children.length > 1) continue;
      const txt = (sp.innerText || sp.textContent || '').trim();
      if (!txt || txt.length > 24) continue;
      if (viewTokenRe.test(txt) && !txt.includes(':')) {
        viewsText = txt;
      } else {
        const pm = txt.match(viewPhraseRe);
        if (pm && !viewsText) viewsText = pm[1];
      }
    }

    let title = '';
    const alt = imgs.map((i) => (i.getAttribute('alt') || '').trim()).find((a) => a && a.length > 4);
    const aria = (anchor.getAttribute('aria-label') || '').trim();
    const cand = alt || aria;
    if (cand && !/^photo by |^video by /i.test(cand)) {
      title = cand.replace(/\s+/g, ' ').slice(0, 140);
    }
    if (!title) title = `IG Reel ${id}`;

    const prevSeen = seen.get(id);
    if (!prevSeen) {
      seen.set(id, {
        id,
        url: `https://www.instagram.com/reel/${id}/`,
        thumbnail: thumb,
        views_text: viewsText,
        duration_text: '',
        title,
      });
    } else {
      if (!prevSeen.thumbnail && thumb) prevSeen.thumbnail = thumb;
      if (!prevSeen.views_text && viewsText) prevSeen.views_text = viewsText;
      if (prevSeen.title.startsWith('IG Reel ') && title && !title.startsWith('IG Reel ')) {
        prevSeen.title = title;
      }
    }
  }

  const h = document.querySelector('header h2, header h1, h1');
  const rawName = (h && h.innerText ? h.innerText : document.title || '').trim();
  const bodyText = (document.body && document.body.innerText ? document.body.innerText : '').slice(0, 1200);
  const hrefNow = String(window.location.href || '');
  const loginGate =
    hrefNow.includes('/accounts/login') ||
    (/log\s+in\s+to\s+instagram/i.test(bodyText) && seen.size === 0);

  return {
    page_name: rawName.replace(/\s*\(@[^)]+\).*$/i, '').replace(/\s*[•|]\s*Instagram.*$/i, '').slice(0, 80),
    login_gate: Boolean(loginGate),
    has_spinner: Boolean(document.querySelector('[role="progressbar"], svg[aria-label*="Loading"]')),
    scroll_height: document.documentElement ? document.documentElement.scrollHeight : 0,
    items: Array.from(seen.values()),
  };
})()
"""

_IG_SCROLL_JS = r"""
(() => {
  const anchors = Array.from(document.querySelectorAll('a[href*="/reel/"]'));
  if (anchors.length) {
    try { anchors[anchors.length - 1].scrollIntoView({ block: 'end', behavior: 'instant' }); } catch (_) {}
  }
  const se = document.scrollingElement || document.documentElement || document.body;
  if (se) se.scrollTop = se.scrollHeight;
  window.scrollTo(0, se ? se.scrollHeight : 999999);
  window.dispatchEvent(new Event('scroll'));
  return se ? se.scrollHeight : 0;
})()
"""


def normalize_instagram_reels_url(url: str) -> str:
    """Normalize an Instagram Profile URL (or @username) to its canonical /reels/ tab."""
    raw = (url or "").strip()
    if not raw:
        raise ValueError("Please enter an Instagram Profile link.")
    if raw.startswith("@") and "/" not in raw:
        username = raw.lstrip("@").strip()
        if username:
            return f"https://www.instagram.com/{username}/reels/"
    if not re.match(r"^https?://", raw, re.IGNORECASE):
        raw = f"https://{raw}"

    parsed = urllib.parse.urlparse(raw)
    host = (parsed.hostname or "").lower()
    if "instagram.com" not in host and "instagr.am" not in host:
        raise ValueError("Please enter a valid Instagram Profile URL (instagram.com/username).")

    path = (parsed.path or "/").strip("/")
    segments = [s for s in path.split("/") if s]
    if not segments:
        raise ValueError("Please enter a specific Instagram username URL (e.g. instagram.com/natgeo).")
    if segments[0].lower() in ("reel", "reels", "p", "tv", "stories", "explore"):
        raise ValueError("That looks like a single post/reel link. Paste an Instagram profile link (e.g. instagram.com/username/reels).")

    username = segments[0]
    return f"https://www.instagram.com/{username}/reels/"


def normalize_scanned_ig_items(
    raw_items: list[dict[str, Any]],
    existing_by_id: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Deduplicate and normalize Instagram Reels preserving Newest -> Oldest discovery order."""
    merged: dict[str, dict[str, Any]] = dict(existing_by_id or {})
    next_order = len(merged)

    for item in raw_items or []:
        rid = str(item.get("id") or "").strip()
        if not rid and item.get("url"):
            m = _IG_REEL_CODE_RE.search(str(item["url"]))
            if m:
                rid = m.group(1)
        if not rid:
            continue

        canonical_url = f"https://www.instagram.com/reel/{rid}/"
        views_int, views_label = parse_view_count(item.get("views_text", ""))
        if views_int == 0 and isinstance(item.get("views"), int) and item["views"] > 0:
            views_int = item["views"]
            views_label = format_compact_views(views_int)

        prev = merged.get(rid)
        if prev is None:
            merged[rid] = {
                "id": rid,
                "url": canonical_url,
                "platform": "Instagram",
                "title": str(item.get("title") or f"IG Reel {rid}").strip(),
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
            if item.get("thumbnail"):
                prev["thumbnail"] = str(item["thumbnail"]).strip()
            if (not prev.get("title") or prev["title"].startswith("IG Reel ")) and item.get("title"):
                prev["title"] = str(item["title"]).strip()

    return list(merged.values())


def _inject_ig_cookies(window: Any, cookies_file: str) -> int:
    rows = read_netscape_cookies_for_domains(cookies_file, INSTAGRAM_COOKIE_DOMAINS)
    if not rows:
        return 0
    try:
        from webview.platforms.winforms import BrowserView  # type: ignore
        import System  # type: ignore
    except Exception:
        return 0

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
                    if not domain.startswith(".") and domain.lower() == "instagram.com":
                        domain = ".instagram.com"
                    c = cm.CreateCookie(row["name"], row["value"], domain, row["path"])
                    exp_ts = int(row.get("expires") or 0)
                    if exp_ts > 0:
                        try:
                            c.Expires = System.DateTimeOffset.FromUnixTimeSeconds(exp_ts).UtcDateTime
                        except Exception:
                            pass
                    c.IsSecure = bool(row.get("secure", True))
                    cm.AddOrUpdateCookie(c)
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


def scan_instagram_profile_reels(
    profile_url: str,
    max_reels: int = 50,
    ig_cookies_file: str = "",
    existing_items: list[dict[str, Any]] | None = None,
    stop_event: threading.Event | None = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Scan an Instagram profile's /reels tab in Newest -> Oldest order with continuation support."""
    import webview  # type: ignore

    target_url = normalize_instagram_reels_url(profile_url)
    cap = max(1, min(1000, int(max_reels or 50)))
    stop = stop_event or threading.Event()
    cookie_path = (ig_cookies_file or "").strip() or str(get_ig_cookies_file())

    scan_win = webview.create_window(
        title="IG Reels Scanner",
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
                "platform": "Instagram",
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
        emit("Preparing Instagram scanner...", scanning=True)
        _inject_ig_cookies(scan_win, cookie_path)
        emit("Opening Instagram Reels...", scanning=True)
        scan_win.load_url(target_url)

        for _ in range(28):
            if stop.is_set():
                break
            try:
                snap = scan_win.evaluate_js(_IG_DOM_EXTRACT_JS)
                if isinstance(snap, dict) and (snap.get("items") or snap.get("login_gate")):
                    break
            except Exception:
                pass
            stop.wait(timeout=0.35)

        no_new_rounds = 0
        max_rounds = max(18, min(200, (cap // 4) + 18))

        for round_idx in range(max_rounds):
            if stop.is_set():
                break
            try:
                snap = scan_win.evaluate_js(_IG_DOM_EXTRACT_JS)
            except Exception:
                snap = None

            if isinstance(snap, dict):
                if snap.get("page_name") and not page_name:
                    page_name = str(snap["page_name"]).strip()
                login_gate = bool(snap.get("login_gate"))
                has_spinner = bool(snap.get("has_spinner"))
                before_count = len(items_by_id)
                updated_list = normalize_scanned_ig_items(snap.get("items") or [], items_by_id)
                items_by_id = {it["id"]: it for it in updated_list}
                after_count = len(items_by_id)

                if after_count > cap:
                    capped = updated_list[:cap]
                    items_by_id = {it["id"]: it for it in capped}
                    emit(f"Reached limit ({cap} reels)", scanning=False)
                    break

                if after_count > before_count:
                    no_new_rounds = 0
                    emit(f"Scanning... {after_count} IG reels found", scanning=True)
                else:
                    no_new_rounds += 1
                    emit(f"Loading more IG reels... ({after_count} found)", scanning=True)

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

            try:
                scan_win.evaluate_js(_IG_SCROLL_JS)
            except Exception:
                pass
            stop.wait(timeout=random.uniform(1.5, 2.3))

        final_items = list(items_by_id.values())
        if len(final_items) == 0 and login_gate:
            return {
                "ok": False,
                "platform": "Instagram",
                "login_required": True,
                "error": "Instagram asked to log in. Connect Instagram in Settings > Accounts & Cookies and scan again.",
                "page_name": page_name,
                "target_url": target_url,
                "items": [],
            }
        if len(final_items) == 0:
            return {
                "ok": False,
                "platform": "Instagram",
                "login_required": False,
                "error": "No Instagram Reels found on that profile. Verify the profile has Reels or reconnect Instagram.",
                "page_name": page_name,
                "target_url": target_url,
                "items": [],
            }

        total_views = sum(int(i.get("views") or 0) for i in final_items)
        emit(
            f"{'Stopped early' if stop.is_set() else 'Scan complete'} — {len(final_items)} IG reels ready",
            scanning=False,
        )
        return {
            "ok": True,
            "platform": "Instagram",
            "stopped": stop.is_set(),
            "page_name": page_name or "Instagram Profile",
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
