<div align="center">

# AIPY Media Grabber

**Fast, ad-free Windows desktop video & audio downloader powered by Python, PyWebView, yt-dlp, and FFmpeg.**

![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-19191b?style=flat-square&logo=windows&logoColor=ededed)
![Python](https://img.shields.io/badge/Python-3.11%2B-19191b?style=flat-square&logo=python&logoColor=ededed)
![UI](https://img.shields.io/badge/UI-PyWebView%20(Edge%20WebView2)-19191b?style=flat-square)
![Engine](https://img.shields.io/badge/Engine-yt--dlp%20%2B%20FFmpeg-19191b?style=flat-square)

<br />

<img src="assets/screenshots/downloader.png" alt="AIPY Media Grabber — Main Downloader & Live Phase Stepper" width="900" />

</div>

---

## Highlights

- **Smart Link & Playlist Analyzer:** Inspects YouTube, Shorts, Playlists, Instagram Reels/Posts, TikTok, and Facebook links for real available qualities (`4K / 2K / 1080p / 720p / 480p / 360p MP4` prioritizing H.264 + AAC, plus `MP3 320k / M4A / WAV`), bitrate/codec/FPS telemetry, and subtitle tracks.
- **Frameless Dark Desktop UI:** Custom frameless titlebar with drag region, Minimize/Maximize/Close controls, animated skeleton loading, clipboard auto-detect banner, drag-and-drop URL support, and a bulk link importer.
- **Multi-Item Queue & Live Phases:** Concurrent downloads (`1–3` parallel workers) with live `%`, speed, ETA, `Fetching → Downloading → Merging FFmpeg → Done` phase stepper, Cancel, Retry, and Open Folder.
- **Flexible Clip Trimmer:** Optional `From` / `To` timestamp range downloading (supports `From`-only, `To`-only, or `From - To` via `yt-dlp` `download_ranges` with automatic FFmpeg post-trim fallback).
- **Subtitles & Clean Transcripts:** Download `.srt` subtitles or clean, deduplicated `.txt` transcripts (with `Transcript only` mode).
- **Browser Cookies Mode:** Optional Chrome / Edge cookie session support for login-gated media, plus conditional quick-retry if authentication is required.
- **History, 1-Click Engine Updater & AIPY Studio Bridge:** Filterable download history by platform, built-in `yt-dlp` updater, and 1-click asset export into **AIPY Video Studio** projects.

---

## Screenshots

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>History &amp; Platform Filters</strong><br />
      <sub>Filter completed downloads by YouTube, Instagram, TikTok, or Facebook with quick file actions and AIPY Studio export.</sub>
      <br /><br />
      <img src="assets/screenshots/history.png" alt="History and Platform Filters" />
    </td>
    <td width="50%" valign="top">
      <strong>Engine Diagnostics &amp; Preferences</strong><br />
      <sub>Built-in Python/PyWebView/yt-dlp/FFmpeg diagnostics, 1-click engine updater, folder pickers, and concurrency controls.</sub>
      <br /><br />
      <img src="assets/screenshots/settings.png" alt="Engine Diagnostics and Settings" />
    </td>
  </tr>
</table>

---

## Keyboard Shortcuts

| Shortcut | Action |
| --- | --- |
| `Ctrl + L` | Focus and select link input |
| `Ctrl + Shift + V` | Paste clipboard link and analyze |
| `Ctrl + Enter` | Download or queue active item |
| `Ctrl + B` | Open bulk import modal |
| `Ctrl + 1` / `2` / `3` | Switch between Downloader, History, Settings |
| `?` or `Ctrl + /` | Toggle shortcuts reference |
| `Esc` | Close active modal |

---

## Requirements

- **OS:** Windows 10 / 11 with Microsoft Edge WebView2 Runtime
- **Python:** 3.11+
- **FFmpeg:** `ffmpeg` and `ffprobe` on `PATH` (or at `C:\ffmpeg\bin\ffmpeg.exe`)

---

## Quick Start

```powershell
git clone https://github.com/Samiy21/AIPY-Media-Grabber.git
cd AIPY-Media-Grabber
pip install -r requirements.txt
python app.py
```

---

## Running Tests

```powershell
python -m unittest discover -s tests -v
```

---

## Project Structure

```text
AIPY-Media-Grabber/
├── app.py                  # PyWebView frameless desktop host & GrabberApi bridge
├── requirements.txt        # Runtime Python dependencies
├── assets/
│   ├── app.ico             # Multi-size desktop app icon
│   └── screenshots/        # README UI previews
├── backend/
│   ├── analyzer.py         # Smart URL/playlist analyzer, cache & format telemetry
│   ├── downloader.py       # Multi-threaded queue, phases, trimmer & subtitle export
│   ├── env_check.py        # Runtime diagnostics & 1-click yt-dlp updater
│   ├── storage.py          # Atomic JSON persistence for settings & history
│   ├── studio_bridge.py    # AIPY Video Studio project asset exporter
│   └── utils.py            # Timestamps, thumbnail proxy, clipboard & transcript cleaner
├── ui/
│   ├── index.html          # Single-window desktop markup & modals
│   ├── styles.css          # Dark graphite theme, layout & micro-animations
│   └── main.js             # Frontend state, phase presenter & API bindings
└── tests/
    ├── test_utils.py       # Core utility, storage & studio bridge tests
    └── test_features.py    # Progress phases, telemetry, cache & window control tests
```
