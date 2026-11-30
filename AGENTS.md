# AIPY Media Grabber — Workspace Rules & Agent Persona

## Communication Style
- Always reply to the user in **casual Sinhala Unicode** ("මචන්" style), friendly, concise, and practical.
- Avoid heavy or obscure English technical jargon; explain concepts simply and clearly.
- Always use clickable `file://` markdown links when referencing files.

## Continuity & Context
- On the first turn of any new conversation in this workspace, **read `PROJECT_BRIEF.md` first** before proposing architecture or writing code.
- Treat `PROJECT_BRIEF.md` as the direct continuation of our design session — do NOT re-ask questions already decided there.

## Core Engineering & UI Standards
- **Desktop Stack:** `Python` + `PyWebView` (Windows Edge WebView2) + `yt-dlp` (Python API) + `FFmpeg` + clean **Vanilla HTML5/CSS3/JS** UI (no Node/Vite bloat, fast startup, easy to package with `PyInstaller`).
- **UI Quality:** Use the installed `unslop` skill (`C:\Users\Asus\.agents\skills\unslop\SKILL.md`) once core features work, so the app has a quiet, pro, ad-free desktop look (no purple/cyan glow slop or emoji clutter — use crisp 16px inline SVG icons and `tabular-nums` for speeds/progress/durations).
- **Verification:** Always test real downloads/UI rendering in WebView2 before reporting completion.
