# DualSub for Kodi

[![Kodi](https://img.shields.io/badge/Kodi-20%20%7C%2021%2B-17B2E7?logo=kodi&logoColor=white)](https://kodi.tv/)
[![Python](https://img.shields.io/badge/Python-3-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

**DualSub** is a lightweight, zero-dependency Kodi service add-on that displays **any two subtitle languages simultaneously** during playback — working seamlessly across **external files**, **embedded MKV tracks**, and **embedded MP4/M4V (TTXT / `tx3g`) tracks**, without requiring `ffmpeg` or any external binaries.

> Built for bilingual households, language learners, and anyone who wants two subtitles on screen at once — on Android, Linux, ARM64 SBCs, Windows, or macOS, locally or over SMB/WebDAV.

---

## Features

* **All Subtitle Source Combinations:**
  * **External + External** (`.srt`, `.ass`, `.ssa`, `.vtt`)
  * **Embedded + Embedded** (MKV `SubRip`/`ASS`/`WebVTT` & MP4/M4V `TTXT`/`tx3g`/`wvtt`)
  * **Embedded + External** (e.g., embedded track combined automatically with a freshly downloaded subtitle)
* **Live Detection on Download:** Download a missing language via OpenSubtitles, a4kSubtitles, or SubDL while watching — DualSub detects it within seconds and merges it live.
* **Two Layout Modes:**
  * **Top + Bottom (Split):** One language at the top, one at the bottom.
  * **Both at Bottom (Stacked):** Time-sliced collision-free stacking so multi-line dialogue never overlaps.
* **Black Bar (Letterbox) Placement:** Renders top and bottom subtitles cleanly inside widescreen letterbox bars, with independent vertical margin sliders (`0–240`) and automatic restoration of your original Kodi subtitle settings when playback stops.
* **Universal Language Support:** 29 built-in languages plus **Custom ISO 639** code entry for any language worldwide, with automatic encoding detection (`UTF-8`, `CP1251`, `CP1254`, `CP1250`, `CP1252`, `CP1256`, `Shift-JIS`, `GB18030`, etc.).
* **Smart Embedded Extraction:**
  * Pure-Python MKV & MP4 parsers over Kodi's native VFS (`smb://`, `dav://`, `davs://`, local storage).
  * Progressive background MKV scanning: starts displaying subtitles in seconds from your current playback position and follows mid-movie seeks.
  * Automatically skips *Forced* / sign-only tracks in favor of full dialogue tracks.
* **Independent Styling:** Separate font sizes, 7 colors per language, and secondary subtitle time offset (`±5000 ms`).
* **Localized UI:** English, Turkish (`tr_TR`), and Russian (`ru_RU`).

---

## Installation

1. Download **`service.dualsub-v2.4.0.zip`** from the [Releases](https://github.com/kardanadm/service.dualsub/releases) page.
2. In Kodi, enable **Settings → System → Add-ons → Unknown sources**.
3. Go to **Settings → Add-ons → Install from zip file** and select `service.dualsub-v2.4.0.zip`.
4. **Restart Kodi** once so the background service starts cleanly.
5. Configure your preferred languages and appearance under **My add-ons → Services → DualSub → Configure**.

---

## Configuration

| Tab | Setting | Description |
| :--- | :--- | :--- |
| **Languages** | Auto-activate when video starts | Automatically merges matching subtitles on playback |
| **Languages** | Bottom / Top Subtitle Language | Choose from 29 languages or select `Custom (ISO)` to enter any ISO 639 code |
| **Appearance & Position** | Layout Mode | `Top + Bottom (Split)` or `Both at Bottom (Stacked)` |
| **Appearance & Position** | Place Subtitles in Black Bars (Letterbox) | Places subtitles in top & bottom letterbox bars and restores Kodi settings on stop |
| **Appearance & Position** | Bottom / Top Vertical Margin | Distance from the screen edge (`0` = edge, higher = closer to picture) |
| **Appearance & Position** | Bottom / Top Font Size & Color | Independent font size (`14–72`) and 7 colors per language |
| **Appearance & Position** | Top Subtitle Time Offset (ms) | Fine-tune sync difference between two subtitle sources (`-5000` to `+5000 ms`) |

---

## Notes & Limitations

* **Text-based subtitles only:** Works with `SRT`, `ASS/SSA`, `WebVTT`, MKV `SubRip`/`ASS`, and MP4 `TTXT`/`tx3g`. Image-based Blu-ray/DVD subtitles (`PGS` / `VobSub`) cannot be merged as text.
* **Kodi ASS style override:** When *Letterbox* mode is turned off, keep Kodi's **Override ASS/SSA subtitle styles** set to *Disabled* so your custom colors and positions are preserved. When *Letterbox* mode is enabled, DualSub manages and restores this automatically.
* **Manual refresh:** Running the DualSub add-on (or mapping `RunScript(service.dualsub)` to a remote/controller button) during playback forces an immediate subtitle refresh.

---

## License

Licensed under the [MIT License](LICENSE).
