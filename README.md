# AIPY Media Grabber

Fast, ad-free Windows desktop video and audio downloader powered by **Python**, **PyWebView** (Edge WebView2), **yt-dlp**, and **FFmpeg**.

## Features
- **Smart Link & Playlist Analyzer:** Inspects YouTube, Shorts, Playlists, Instagram, TikTok, and Facebook links for real available qualities (`4K / 2K / 1080p / 720p / 480p / 360p MP4`, `MP3 320k / M4A / WAV`), bitrate/codec/FPS telemetry, and subtitle languages.
- **Frameless Dark Desktop UI:** Custom frameless titlebar with drag region, Minimize/Maximize/Close controls, clipboard auto-detect banner, drag-and-drop URL support, bulk import modal, and keyboard shortcuts (`?` or `Ctrl+/`).
- **Multi-Item Queue & Live Phases:** Parallel downloads (`1–3`) with live `%`, speed, ETA, `Fetching -> Downloading -> Merging FFmpeg -> Done` phase stepper, Cancel, Retry, and Open Folder.
- **Clip Trimmer:** Optional `From` / `To` timestamp range downloading (`yt-dlp` `download_ranges` with FFmpeg post-trim fallback).
- **Subtitles & Clean Transcripts:** Export `.srt` subtitles or clean, deduplicated `.txt` transcripts.
- **Browser Cookies Mode:** Optional Chrome / Edge cookie session support for login-gated media.
- **History, Engine Updater & AIPY Studio Bridge:** Filterable download history by platform, 1-click `yt-dlp` updater, and direct asset copy to **AIPY Video Studio** projects.

## Requirements
- Windows 10/11 with Microsoft Edge WebView2 Runtime
- Python 3.11+
- `ffmpeg` and `ffprobe` on `PATH` (or at `C:\ffmpeg\bin\ffmpeg.exe`)

## Quick Start
```powershell
pip install -r requirements.txt
python app.py
```

## Run Tests
```powershell
python -m unittest discover -s tests -v
```
