# AIPY Media Grabber — Project Brief & Blueprint

## 1. Vision
Build **AIPY Media Grabber**: a fast, 100% ad-free, local Windows Desktop Video & Audio Downloader for **YouTube, Instagram, TikTok, Facebook** (and 1,000+ `yt-dlp` supported sites), replacing sketchy ad-filled online downloader websites.

## 2. Agreed Tech Stack
- **Desktop Window:** `PyWebView` (Windows Edge WebView2, lightweight native window, packageable to `.exe` via `PyInstaller`).
- **Core Engine:** Python `yt-dlp` library (`YoutubeDL` API with real-time progress hooks) + `FFmpeg` (for merging best video+audio, MP3/M4A extraction, and clip trimming).
- **Frontend UI:** Clean, fast Vanilla HTML5 + CSS3 + Modern JS (zero `node_modules` build overhead), polished with the `unslop` skill (`C:\Users\Asus\.agents\skills\unslop\SKILL.md`).

## 3. Core Features (Agreed with User)
1. **Instant Link Preview & Format Picker:**
   - Paste any YouTube / Instagram / TikTok / Facebook URL -> fetch thumbnail, title, duration, and available qualities (`4K / 1080p / 720p MP4`, `Audio Only MP3/M4A`).
2. **Browser Cookies Toggle (`cookies-from-browser`):**
   - Optional Chrome/Edge cookie toggle so Instagram / Facebook / TikTok links that trigger login walls or rate-limits can still download smoothly using the user's logged-in browser session.
3. **Download Queue & Live Progress:**
   - Multi-item queue with live `%` progress bar, speed (`MB/s`), ETA, Cancel/Retry, and 1-click "Open Folder".
4. **Clip Trimmer (`From` – `To`):**
   - Optional start/end timestamps (`--download-sections` / FFmpeg cut) to download only a specific 20–60s segment from a longer video.
5. **1-Click "Update Engine" (`yt-dlp`):**
   - Built-in button to update `yt-dlp` when platforms change their extractors.
6. **Subtitles / Transcript & `AIPY Video Studio` Bridge (Optional/Phase 2):**
   - Download `.srt` / `.txt` captions, and 1-click copy/send downloaded clips to a project folder for `AIPY Video Studio` (`C:\Users\Asus\Desktop\AIPY-Video-Studio`).

## 4. Local Host Environment (Already Verified)
- OS: Windows
- `ffmpeg` 8.0 and `yt-dlp` 2026.11.23 are already installed on the machine.
- `unslop` skill is already installed at `C:\Users\Asus\.agents\skills\unslop\SKILL.md`.
