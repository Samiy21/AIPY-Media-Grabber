"""Single-reel and background batch metadata enricher (caption, date, likes, comments) via yt-dlp + FB watch/WebView2."""

from __future__ import annotations

import http.cookiejar
import re
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from backend.fb_scanner import format_compact_views, parse_view_count
from backend.ig_session import (
    get_webview_storage_dir,
    is_account_rate_limit_or_checkpoint,
    resolve_cookie_options,
)
from backend.utils import EDGE_WEBVIEW_UA, format_duration

_REEL_ID_RE = re.compile(r"/(?:reel|videos)/(\d+)", re.IGNORECASE)


def _format_posted_time(info: dict[str, Any]) -> str:
    ts = info.get("release_timestamp") or info.get("timestamp")
    if isinstance(ts, (int, float)) and ts > 0:
        try:
            return datetime.fromtimestamp(float(ts)).strftime("%b %d, %Y • %I:%M %p")
        except Exception:
            pass
    ud = str(info.get("upload_date") or "").strip()
    if len(ud) == 8 and ud.isdigit():
        try:
            return datetime.strptime(ud, "%Y%m%d").strftime("%b %d, %Y")
        except Exception:
            return f"{ud[:4]}-{ud[4:6]}-{ud[6:8]}"
    return ""


def _extract_fb_reel_id(url: str) -> str:
    m = _REEL_ID_RE.search(url or "")
    return m.group(1) if m else ""


def _fetch_fb_watch_counts(url: str, fb_cookies_file: str = "") -> dict[str, Any]:
    """Fast SSR fetch from facebook.com/watch/?v=<id> (tries anonymous first, cookies only as fallback)."""
    reel_id = _extract_fb_reel_id(url)
    if not reel_id:
        return {}

    def _try_fetch(use_cookies: bool) -> dict[str, Any]:
        handlers: list[Any] = []
        if use_cookies and fb_cookies_file and Path(fb_cookies_file).is_file():
            cj = http.cookiejar.MozillaCookieJar()
            try:
                cj.load(fb_cookies_file, ignore_discard=True, ignore_expires=True)
                handlers.append(urllib.request.HTTPCookieProcessor(cj))
            except Exception:
                return {}
        opener = urllib.request.build_opener(*handlers)
        opener.addheaders = [
            ("User-Agent", EDGE_WEBVIEW_UA),
            ("Accept", "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"),
            ("Accept-Language", "en-US,en;q=0.9"),
            ("Sec-Fetch-Dest", "document"),
            ("Sec-Fetch-Mode", "navigate"),
        ]
        try:
            html = opener.open(f"https://www.facebook.com/watch/?v={reel_id}", timeout=12).read().decode("utf-8", "ignore")
        except Exception:
            return {}
        res_counts: dict[str, Any] = {}
        anchor = html.find(f'"id":"{reel_id}"')
        if anchor == -1:
            return res_counts
        window = html[max(0, anchor - 5000): anchor + 1500]
        m_react = re.search(r'"reaction_count":\s*\{\s*"count"\s*:\s*(\d+)', window)
        if m_react:
            likes = int(m_react.group(1))
            res_counts["likes"] = likes
            res_counts["likes_text"] = format_compact_views(likes)
        m_cmt = re.search(r'"total_comment_count"\s*:\s*(\d+)', window)
        if m_cmt:
            res_counts["comments_count"] = int(m_cmt.group(1))
        return res_counts

    # Account Safety Shield: try public anonymous fetch first to spare FB session cookies
    anon = _try_fetch(use_cookies=False)
    if anon.get("likes") and anon.get("comments_count") is not None:
        return anon
    if fb_cookies_file and Path(fb_cookies_file).is_file():
        authed = _try_fetch(use_cookies=True)
        merged = dict(anon)
        merged.update(authed)
        return merged
    return anon


_FB_COMMENTS_EXTRACT_JS = r"""
(() => {
  const articles = Array.from(document.querySelectorAll('[role="article"]'));
  const comments = [];
  const skipLines = new Set(['like', 'reply', 'share', 'top fan', 'author', 'edited', 'see translation', 'hide or report this']);
  for (const art of articles.slice(0, 20)) {
    const label = (art.getAttribute('aria-label') || '').trim();
    if (!/comment/i.test(label) && articles.length > 1) continue;
    let author = '';
    const mAuthor = label.match(/^(?:Comment|Reply)\s+by\s+(.+?)\s+(?:\d+\s+\w+\s+ago|just now|yesterday)/i);
    if (mAuthor) author = mAuthor[1].trim();

    const rawLines = (art.innerText || '')
      .split(/\n+/)
      .map(s => s.replace(/\u00a0/g, ' ').trim())
      .filter(Boolean);

    const bodyLines = [];
    for (const ln of rawLines) {
      const low = ln.toLowerCase();
      if (skipLines.has(low)) continue;
      if (ln === '·' || /^\d+[hdwmy]$/i.test(ln)) continue;
      if (!author && bodyLines.length === 0 && ln.length <= 45) {
        author = ln;
        continue;
      }
      if (author && ln === author) continue;
      if (/^(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),\s/i.test(ln)) continue;
      bodyLines.push(ln);
    }
    const text = bodyLines.join(' ').trim();
    if (text) {
      comments.push({ author: author || 'Facebook User', text: text.slice(0, 280), likes: 0 });
    }
  }

  let likesText = '';
  let commentsCountText = '';
  const btns = Array.from(document.querySelectorAll('[role="button"], button, span'));
  for (const b of btns) {
    const lbl = (b.getAttribute && b.getAttribute('aria-label')) || '';
    if (!commentsCountText) {
      const mc = lbl.match(/([\d.,]+[KMB]?)\s+comments?/i);
      if (mc) commentsCountText = mc[1];
    }
    if (!likesText) {
      const ml = lbl.match(/([\d.,]+[KMB]?)\s+(?:likes?|reactions?)/i);
      if (ml) likesText = ml[1];
    }
  }
  return { comments, likesText, commentsCountText };
})()
"""


def _fetch_fb_comments_via_webview(url: str, fb_cookies_file: str = "", timeout_sec: float = 12.0) -> dict[str, Any]:
    """Open an off-screen Edge WebView2 child window (requires running GUI) to click Comments and scrape articles."""
    try:
        import webview  # type: ignore
        from backend.fb_scanner import _inject_facebook_cookies_into_webview
    except Exception:
        return {}

    if not getattr(webview, "windows", None):
        return {}

    done = threading.Event()
    result: dict[str, Any] = {}
    win: Any = None

    try:
        win = webview.create_window(
            "AIPY Reel Comments",
            url="about:blank",
            x=-3200,
            y=-3200,
            width=1024,
            height=900,
            hidden=False,
        )
    except Exception:
        return {}

    def _scrape() -> None:
        try:
            time.sleep(0.9)
            if fb_cookies_file and Path(fb_cookies_file).is_file():
                _inject_facebook_cookies_into_webview(win, fb_cookies_file)
            win.load_url(url)

            deadline = time.time() + timeout_sec
            clicked_comments = False
            while time.time() < deadline:
                time.sleep(1.1)
                try:
                    arts_count = win.evaluate_js("document.querySelectorAll('[role=\"article\"]').length") or 0
                except Exception:
                    arts_count = 0

                if not clicked_comments and arts_count == 0:
                    try:
                        clicked = win.evaluate_js("""
                            (() => {
                              const btns = Array.from(document.querySelectorAll('[role="button"], button'))
                                .filter(b => /comment/i.test((b.getAttribute('aria-label') || b.innerText || '')));
                              if (btns.length) { btns[0].click(); return true; }
                              return false;
                            })()
                        """)
                        if clicked:
                            clicked_comments = True
                            time.sleep(1.8)
                    except Exception:
                        pass

                try:
                    data = win.evaluate_js(_FB_COMMENTS_EXTRACT_JS)
                except Exception:
                    data = None
                if isinstance(data, dict) and data.get("comments"):
                    result.update(data)
                    break
                if clicked_comments and time.time() + 1.5 > deadline:
                    if isinstance(data, dict):
                        result.update(data)
                    break
        except Exception:
            pass
        finally:
            try:
                win.destroy()
            except Exception:
                pass
            done.set()

    threading.Thread(target=_scrape, daemon=True, name="fb-reel-comments").start()
    done.wait(timeout=timeout_sec + 4.0)
    return result


def fetch_reel_metadata(
    url: str,
    fields: list[str] | None = None,
    cookies_browser: str = "none",
    cookies_file: str = "",
    fb_cookies_file: str = "",
) -> dict[str, Any]:
    """
    Fetch rich metadata for a single Facebook or Instagram Reel without downloading video.

    fields may include: 'caption', 'date', 'likes', 'comments'.
    """
    want = set(fields or ["caption", "date", "likes"])
    want_comments = "comments" in want

    try:
        import yt_dlp  # type: ignore
    except ImportError:
        return {"ok": False, "error": "yt-dlp is not installed."}

    cookie_opts, _ = resolve_cookie_options(
        url,
        cookies_browser=cookies_browser,
        cookies_file=cookies_file,
        fb_cookies_file=fb_cookies_file,
    )

    opts: dict[str, Any] = {
        "skip_download": True,
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 20,
    }
    if want_comments:
        opts["getcomments"] = True
        opts["max_comments"] = 15
    opts.update(cookie_opts)

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False) or {}
    except Exception as exc:
        err_str = str(exc)
        return {
            "ok": False,
            "error": err_str,
            "rate_limited": is_account_rate_limit_or_checkpoint(err_str),
        }

    title = str(info.get("title") or info.get("fulltitle") or "").strip()
    description = str(info.get("description") or "").strip()
    caption = description or title
    posted_at = _format_posted_time(info)
    likes = int(info.get("like_count") or 0)
    comments_cnt = int(info.get("comment_count") or 0)
    view_cnt = int(info.get("view_count") or 0)
    duration_sec = info.get("duration")
    duration_text = format_duration(duration_sec) if duration_sec else ""
    thumb_url = str(info.get("thumbnail") or "").strip()

    top_comments: list[dict[str, Any]] = []
    if want_comments and isinstance(info.get("comments"), list):
        for c in info["comments"][:15]:
            if not isinstance(c, dict):
                continue
            txt = str(c.get("text") or "").strip()
            if not txt:
                continue
            top_comments.append(
                {
                    "author": str(c.get("author") or "User").strip(),
                    "text": txt[:280],
                    "likes": int(c.get("like_count") or 0),
                }
            )

    # Facebook Watch SSR fallback for Likes & Comments Count
    is_fb = "facebook.com" in (url or "").lower() or "fb.watch" in (url or "").lower()
    if is_fb and (likes == 0 or comments_cnt == 0):
        watch_counts = _fetch_fb_watch_counts(url, fb_cookies_file=fb_cookies_file)
        if likes == 0 and watch_counts.get("likes"):
            likes = int(watch_counts["likes"])
        if comments_cnt == 0 and watch_counts.get("comments_count"):
            comments_cnt = int(watch_counts["comments_count"])

    # Facebook WebView2 DOM comments extraction when yt-dlp returns no comments
    if is_fb and want_comments and not top_comments:
        wv_data = _fetch_fb_comments_via_webview(url, fb_cookies_file=fb_cookies_file)
        if wv_data.get("comments"):
            top_comments = list(wv_data["comments"][:15])
        if likes == 0 and wv_data.get("likesText"):
            parsed_l, _ = parse_view_count(wv_data["likesText"])
            if parsed_l > 0:
                likes = parsed_l
        if comments_cnt == 0 and wv_data.get("commentsCountText"):
            parsed_c, _ = parse_view_count(wv_data["commentsCountText"])
            if parsed_c > 0:
                comments_cnt = parsed_c
        if comments_cnt == 0 and top_comments:
            comments_cnt = len(top_comments)

    patch: dict[str, Any] = {
        "metadata_loaded": True,
        "details_fetched": want_comments or (likes > 0 and bool(caption)),
    }
    if caption:
        patch["caption"] = caption
        if len(caption) > 3:
            patch["title"] = caption.splitlines()[0][:120]
    if posted_at:
        patch["posted_at"] = posted_at
    if likes > 0:
        patch["likes"] = likes
        patch["likes_text"] = format_compact_views(likes)
    if comments_cnt > 0:
        patch["comments_count"] = comments_cnt
    if duration_text and duration_text != "--:--":
        patch["duration_text"] = duration_text
    if view_cnt > 0:
        patch["views"] = view_cnt
        patch["views_text"] = format_compact_views(view_cnt)
    if thumb_url:
        patch["thumbnail"] = thumb_url
    if top_comments:
        patch["top_comments"] = top_comments

    return {"ok": True, "patch": patch}
