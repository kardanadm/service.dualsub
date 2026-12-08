import json
import os
import re
import threading
import time
from urllib.parse import unquote
import xbmc
import xbmcaddon
import xbmcgui
import xbmcvfs

from languages import (
    detect_file_lang,
    detect_lang_from_bytes,
    get_encodings_for,
    resolve_setting_lang,
)
from mkv_extract import extract_embedded_subtitles
from mp4_extract import extract_mp4_subtitles

COLORS = {
    '0': '&H00FFFFFF',  # White
    '1': '&H0000FFFF',  # Yellow
    '2': '&H00FFFF80',  # Light Blue
    '3': '&H0080FF80',  # Light Green
    '4': '&H0000A5FF',  # Orange
    '5': '&H00FF99FF',  # Pink
    '6': '&H00CCCCCC',  # Light Gray
}

BACKUP_VFS_PATH = 'special://profile/addon_data/service.dualsub/kodi_backup.json'


def log(msg, level=xbmc.LOGINFO):
    xbmc.log(f'[DualSub] {msg}', level)


def _loc(string_id):
    return xbmcaddon.Addon().getLocalizedString(string_id)


def notify(msg, duration=3500):
    xbmcgui.Dialog().notification('DualSub', msg, xbmcgui.NOTIFICATION_INFO, duration, False)


def _dirname_vfs(path):
    if '://' in path:
        return path.rsplit('/', 1)[0] + '/'
    return os.path.dirname(path)


def _basename_vfs(path):
    if '://' in path:
        return path.rsplit('/', 1)[-1]
    return os.path.basename(path)


def _join_vfs(directory, filename):
    if directory.endswith('/') or directory.endswith('\\'):
        return directory + filename
    sep = '\\' if ('\\' in directory and '://' not in directory) else '/'
    return directory + sep + filename


def get_kodi_setting(setting_id, default=None):
    try:
        rpc = json.dumps({
            'jsonrpc': '2.0',
            'method': 'Settings.GetSettingValue',
            'params': {'setting': setting_id},
            'id': 1
        })
        resp = json.loads(xbmc.executeJSONRPC(rpc))
        if 'error' in resp:
            return default
        val = resp.get('result', {}).get('value', default)
        return val if val is not None else default
    except Exception:
        return default


def set_kodi_setting(setting_id, value):
    try:
        rpc = json.dumps({
            'jsonrpc': '2.0',
            'method': 'Settings.SetSettingValue',
            'params': {'setting': setting_id, 'value': value},
            'id': 1
        })
        resp = json.loads(xbmc.executeJSONRPC(rpc))
        if 'error' in resp:
            return False
        return True
    except Exception as exc:
        log(f'Failed to set {setting_id}: {exc}', xbmc.LOGWARNING)
        return False


def _detect_override_setting_key():
    for candidate in ('subtitles.overridestyles', 'subtitles.overrideassstyles'):
        if get_kodi_setting(candidate, None) is not None:
            return candidate
    return None


def _load_kodi_backup():
    if not xbmcvfs.exists(BACKUP_VFS_PATH):
        return None
    try:
        f = xbmcvfs.File(BACKUP_VFS_PATH)
        try:
            raw = bytes(f.readBytes(65536)).decode('utf-8', errors='replace')
        finally:
            f.close()
        return json.loads(raw) if raw.strip() else None
    except Exception:
        return None


def _save_kodi_backup(data):
    try:
        xbmcvfs.mkdirs('special://profile/addon_data/service.dualsub/')
        f = xbmcvfs.File(BACKUP_VFS_PATH, 'w')
        try:
            f.write(json.dumps(data).encode('utf-8'))
        finally:
            f.close()
    except Exception as exc:
        log(f'Backup save error: {exc}', xbmc.LOGWARNING)


def _delete_kodi_backup():
    try:
        if xbmcvfs.exists(BACKUP_VFS_PATH):
            xbmcvfs.delete(BACKUP_VFS_PATH)
    except Exception:
        pass


def restore_kodi_subtitle_settings():
    """
    Restores Kodi's original subtitle settings saved prior to Letterbox playback.
    Ensures Kodi's subtitle menu is never left altered when playback stops or Letterbox is off.
    """
    backup = _load_kodi_backup()
    if not backup:
        return
    for key, orig_val in backup.items():
        if orig_val is not None:
            cur = get_kodi_setting(key, None)
            if cur != orig_val:
                set_kodi_setting(key, orig_val)
                log(f'Restored Kodi setting {key} -> {orig_val}')
    _delete_kodi_backup()


def apply_black_bar_alignment(enabled):
    """
    When Letterbox mode is active during playback:
      - Saves user's original Kodi subtitle settings (once, before altering)
      - Sets subtitles.overridestyles = 1 (Positions) and subtitles.align = 2 (Below video)
        so libass maps 0..720 across the full screen including top & bottom black bars.
    When Letterbox mode is disabled:
      - Immediately restores the user's exact original Kodi subtitle settings.
    """
    if not enabled:
        restore_kodi_subtitle_settings()
        return

    override_key = _detect_override_setting_key()
    cur_align = get_kodi_setting('subtitles.align', None)
    cur_ov = get_kodi_setting(override_key, None) if override_key else None

    if _load_kodi_backup() is None:
        backup = {}
        if override_key is not None:
            backup[override_key] = cur_ov
        if cur_align is not None:
            backup['subtitles.align'] = cur_align
        if backup:
            _save_kodi_backup(backup)
            log(f'Saved original Kodi subtitle settings: {backup}')

    if override_key is not None and cur_ov != 1:
        set_kodi_setting(override_key, 1)
        log(f'Set {override_key} -> 1 (Positions / Full-screen canvas)')
    if cur_align is not None and cur_align != 2:
        set_kodi_setting('subtitles.align', 2)
        log('Set subtitles.align -> 2 (Below video / Black bars)')


def get_kodi_custom_sub_dir():
    val = get_kodi_setting('subtitles.custompath', '')
    return val if val else 'special://subtitles'


def read_vfs_bytes(path):
    f = xbmcvfs.File(path)
    chunks = []
    try:
        while True:
            data = f.readBytes(65536)
            if not data:
                break
            chunks.append(bytes(data))
    finally:
        f.close()
    return b''.join(chunks)


def detect_container_type(video_path):
    low = video_path.lower().split('?', 1)[0]
    if low.endswith(('.mkv', '.webm')):
        return 'mkv'
    if low.endswith(('.mp4', '.m4v', '.mov')):
        return 'mp4'
    try:
        f = xbmcvfs.File(video_path)
        try:
            head = bytes(f.readBytes(16))
        finally:
            f.close()
        if head.startswith(b'\x1a\x45\xdf\xa3'):
            return 'mkv'
        if len(head) >= 8 and head[4:8] in (b'ftyp', b'moov', b'mdat', b'free', b'wide'):
            return 'mp4'
    except Exception as exc:
        log(f'Container sniff error: {exc}', xbmc.LOGWARNING)
    return None


def decode_sub_bytes(raw, lang_hint='en'):
    for enc in get_encodings_for(lang_hint):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', errors='replace')


def _ts_to_ms(ts_str):
    ts_str = ts_str.strip().replace(',', '.')
    parts = ts_str.split(':')
    if len(parts) == 3:
        h, m, s = int(parts[0]), int(parts[1]), float(parts[2])
        return int(round((h * 3600 + m * 60 + s) * 1000))
    if len(parts) == 2:
        m, s = int(parts[0]), float(parts[1])
        return int(round((m * 60 + s) * 1000))
    return 0


def _ms_to_ass_ts(ms):
    ms = max(0, int(ms))
    h = ms // 3600000
    ms %= 3600000
    m = ms // 60000
    ms %= 60000
    s = ms // 1000
    cs = (ms % 1000) // 10
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def parse_srt_or_ass_text(content, is_ass=False):
    cues = []
    if is_ass:
        for line in content.splitlines():
            if line.startswith('Dialogue:'):
                parts = line.split(',', 9)
                if len(parts) == 10:
                    st = _ts_to_ms(parts[1])
                    en = _ts_to_ms(parts[2])
                    txt = re.sub(r'\{[^}]*\}', '', parts[9])
                    txt = txt.replace('\\N', '\n').replace('\\n', '\n').strip()
                    if txt and en > st:
                        cues.append((st, en, txt))
        return cues

    blocks = re.split(r'\r?\n\s*\r?\n', content.strip())
    time_re = re.compile(
        r'(\d{1,2}:\d{2}:\d{2}[,.]\d{2,3}|\d{1,2}:\d{2}[,.]\d{2,3})\s*-->\s*'
        r'(\d{1,2}:\d{2}:\d{2}[,.]\d{2,3}|\d{1,2}:\d{2}[,.]\d{2,3})'
    )
    for blk in blocks:
        lines = [l.strip() for l in blk.splitlines() if l.strip()]
        if len(lines) < 2:
            continue
        t_idx = -1
        for i in range(min(3, len(lines))):
            if '-->' in lines[i]:
                t_idx = i
                break
        if t_idx == -1:
            continue
        m = time_re.search(lines[t_idx])
        if not m:
            continue
        st = _ts_to_ms(m.group(1))
        en = _ts_to_ms(m.group(2))
        txt = '\n'.join(lines[t_idx + 1:])
        txt = re.sub(r'<[^>]+>', '', txt)
        txt = re.sub(r'\{[^}]*\}', '', txt).strip()
        if txt and en > st:
            cues.append((st, en, txt))
    return cues


def find_external_subtitles(video_path, session_start_ts, target_langs):
    found = {}
    video_dir = _dirname_vfs(video_path)
    video_stem = os.path.splitext(unquote(_basename_vfs(video_path)))[0].lower()
    prefix = video_stem[:min(len(video_stem), 20)]

    search_dirs = [video_dir]
    custom_dir = get_kodi_custom_sub_dir()
    if custom_dir and custom_dir not in search_dirs:
        search_dirs.append(custom_dir)
    temp_dir = 'special://temp/'
    if temp_dir not in search_dirs:
        search_dirs.append(temp_dir)

    candidates = {lang: [] for lang in target_langs}

    for d in search_dirs:
        if not d:
            continue
        check_d = d if d.endswith('/') else d + '/'
        if not xbmcvfs.exists(check_d):
            continue
        try:
            _, files = xbmcvfs.listdir(d)
        except Exception:
            continue

        is_video_dir = (d == video_dir)
        is_temp_dir = (d == temp_dir)
        for fname in files:
            low = unquote(fname).lower()
            if low.startswith('dualsub_') or 'dualsub_active' in low:
                continue
            if not low.endswith(('.srt', '.ass', '.ssa', '.vtt')):
                continue

            full_path = _join_vfs(d, fname)
            try:
                mtime = xbmcvfs.Stat(full_path).st_mtime()
            except Exception:
                mtime = 0

            matches_name = low.startswith(video_stem) or (len(prefix) >= 8 and low.startswith(prefix))
            if is_temp_dir:
                recently_downloaded = (mtime >= session_start_ts - 10)
            else:
                recently_downloaded = (not is_video_dir) and (mtime >= session_start_ts - 120)

            if not (matches_name or recently_downloaded):
                continue

            lang = detect_file_lang(fname, target_langs)
            if not lang:
                try:
                    lang = detect_lang_from_bytes(read_vfs_bytes(full_path), target_langs)
                except Exception:
                    lang = None
            if not lang or lang not in candidates:
                continue

            score = (2 if low.startswith(video_stem) else (1 if matches_name else 0), mtime)
            candidates[lang].append((score, full_path))

    used_paths = set()
    for lang in target_langs:
        if candidates[lang]:
            candidates[lang].sort(key=lambda x: x[0], reverse=True)
            for _sc, path in candidates[lang]:
                if path not in used_paths:
                    found[lang] = path
                    used_paths.add(path)
                    break

    return found


def _get_out_dir_vfs():
    out_dir = 'special://profile/addon_data/service.dualsub/out/'
    xbmcvfs.mkdirs(out_dir)
    return out_dir


def _cleanup_old_ass(out_dir_vfs, keep_name):
    try:
        _, files = xbmcvfs.listdir(out_dir_vfs)
        for fname in files:
            if fname.startswith('dualsub_') and fname.endswith('.ass') and fname != keep_name:
                xbmcvfs.delete(out_dir_vfs + fname)
    except Exception:
        pass


def _read_safe_margin(addon, setting_id, default_val=18):
    try:
        val = int(float(addon.getSetting(setting_id) or str(default_val)))
    except (TypeError, ValueError):
        val = default_val
    # Auto-migrate negative values left over from v2.3.0
    if val < 0:
        val = default_val
        try:
            addon.setSetting(setting_id, str(default_val))
        except Exception:
            pass
    return max(0, min(240, val))


def build_dual_ass(bot_cues, top_cues, out_vfs_path, black_bar_mode=False):
    addon = xbmcaddon.Addon()
    layout_mode = addon.getSetting('layout_mode')  # '0': Top+Bottom, '1': Stacked at Bottom
    bot_size = int(float(addon.getSetting('bot_size') or '34'))
    top_size = int(float(addon.getSetting('top_size') or '30'))
    bot_margin_v = _read_safe_margin(addon, 'bot_margin_v', 18)
    top_margin_v = _read_safe_margin(addon, 'top_margin_v', 18)
    bot_color = COLORS.get(addon.getSetting('bot_color'), '&H00FFFFFF')
    top_color = COLORS.get(addon.getSetting('top_color'), '&H0000FFFF')
    offset_ms = int(float(addon.getSetting('secondary_offset_ms') or '0'))

    if offset_ms != 0:
        top_cues = [(max(0, st + offset_ms), max(0, en + offset_ms), txt) for st, en, txt in top_cues]

    # When black_bar_mode is ON (overridestyles=1, align=2), Kodi maps PlayResY=720 across the
    # ENTIRE screen (0 = top edge of screen / top black bar, 720 = bottom edge of screen / bottom black bar).
    # Using explicit inline {n2\pos(640, 720 - bot_margin_v)} and {n8\pos(640, top_margin_v)}
    # places both subtitles directly inside the top and bottom black bars and keeps them safely on-screen!
    if black_bar_mode:
        bot_y = max(360, min(720, 720 - bot_margin_v))
        top_y = max(0, min(360, top_margin_v))
        bot_tag = f'{{\\an2\\pos(640,{bot_y})}}'
        top_tag = f'{{\\an8\\pos(640,{top_y})}}'
        style_bot_margin = 0
        style_top_margin = 0
        top_alignment = '8' if layout_mode == '0' else '2'
    else:
        bot_tag = ''
        top_tag = ''
        style_bot_margin = bot_margin_v
        style_top_margin = top_margin_v if layout_mode == '0' else bot_margin_v
        top_alignment = '8' if layout_mode == '0' else '2'

    header = (
        "[Script Info]\r\n"
        "Title: DualSub\r\n"
        "ScriptType: v4.00+\r\n"
        "WrapStyle: 0\r\n"
        "PlayResX: 1280\r\n"
        "PlayResY: 720\r\n"
        "ScaledBorderAndShadow: yes\r\n"
        "\r\n"
        "[V4+ Styles]\r\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\r\n"
        f"Style: BotStyle,DejaVu Sans,{bot_size},{bot_color},&H000000FF,&H00000000,&H80000000,"
        f"0,0,0,0,100,100,0,0,1,2,1,2,28,28,{style_bot_margin},1\r\n"
        f"Style: TopStyle,DejaVu Sans,{top_size},{top_color},&H000000FF,&H00000000,&H80000000,"
        f"0,0,0,0,100,100,0,0,1,2,1,{top_alignment},28,28,{style_top_margin},1\r\n"
        "\r\n"
        "[Events]\r\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r\n"
    )

    if layout_mode == '0':
        events = []
        for st, en, txt in bot_cues:
            clean = txt.replace('\n', '\\N')
            events.append((st, f"Dialogue: 0,{_ms_to_ass_ts(st)},{_ms_to_ass_ts(en)},BotStyle,,0,0,0,,{bot_tag}{clean}"))
        for st, en, txt in top_cues:
            clean = txt.replace('\n', '\\N')
            events.append((st, f"Dialogue: 1,{_ms_to_ass_ts(st)},{_ms_to_ass_ts(en)},TopStyle,,0,0,0,,{top_tag}{clean}"))
        events.sort(key=lambda x: x[0])
        dialogue_lines = [e[1] for e in events]
    else:
        points = set()
        for st, en, _ in bot_cues:
            points.add(st)
            points.add(en)
        for st, en, _ in top_cues:
            points.add(st)
            points.add(en)

        sorted_pts = sorted(points)
        merged_slices = []

        for i in range(len(sorted_pts) - 1):
            s_t = sorted_pts[i]
            e_t = sorted_pts[i + 1]
            if e_t - s_t < 30:
                continue
            mid = (s_t + e_t) // 2
            b_texts = [txt.replace('\n', '\\N') for st, en, txt in bot_cues if st <= mid < en]
            t_texts = [txt.replace('\n', '\\N') for st, en, txt in top_cues if st <= mid < en]

            if not b_texts and not t_texts:
                continue

            b_str = '\\N'.join(b_texts)
            t_str = '\\N'.join(t_texts)

            if t_str and b_str:
                combined = f"{bot_tag}{{\\rTopStyle}}{t_str}\\N{{\\rBotStyle}}{b_str}"
            elif b_str:
                combined = f"{bot_tag}{b_str}"
            else:
                combined = f"{bot_tag}{{\\rTopStyle}}{t_str}"

            if merged_slices and merged_slices[-1][2] == combined and abs(merged_slices[-1][1] - s_t) <= 35:
                merged_slices[-1][1] = e_t
            else:
                merged_slices.append([s_t, e_t, combined])

        dialogue_lines = [
            f"Dialogue: 0,{_ms_to_ass_ts(st)},{_ms_to_ass_ts(en)},BotStyle,,0,0,0,,{txt}"
            for st, en, txt in merged_slices
        ]

    full_ass = header + '\r\n'.join(dialogue_lines) + '\r\n'
    raw_bytes = full_ass.encode('utf-8-sig')
    f = xbmcvfs.File(out_vfs_path, 'w')
    try:
        f.write(raw_bytes)
    finally:
        f.close()
    return len(dialogue_lines)


class DualSubController:
    def __init__(self):
        self._lock = threading.Lock()
        self.embedded_cache_key = None
        self.embedded_cache_cues = {}
        self.embedded_version = 0
        self.last_signature = None
        self.notified_video = None
        self.session_start_ts = time.time()
        self.ready_after_ts = 0.0
        self._scan_stop_event = threading.Event()
        self._scan_thread = None

    def stop_background_scan(self):
        self._scan_stop_event.set()
        t = self._scan_thread
        if t and t.is_alive():
            t.join(timeout=1.5)
        self._scan_thread = None

    def cleanup_playback(self):
        self.stop_background_scan()
        restore_kodi_subtitle_settings()

    def reset_session(self, delay_sec=1.5):
        self.stop_background_scan()
        with self._lock:
            self.embedded_cache_key = None
            self.embedded_cache_cues = {}
            self.embedded_version = 0
            self.last_signature = None
            self.notified_video = None
            self.session_start_ts = time.time()
            self.ready_after_ts = time.time() + delay_sec

    def _get_selected_langs(self, addon):
        bot_lang = resolve_setting_lang(
            addon.getSetting('lang_bottom'),
            addon.getSetting('lang_bottom_custom')
        )
        top_lang = resolve_setting_lang(
            addon.getSetting('lang_top'),
            addon.getSetting('lang_top_custom')
        )
        return bot_lang, top_lang

    def _start_mkv_background_scan(self, player, video_path, target_langs, cache_key):
        self.stop_background_scan()
        stop_evt = threading.Event()
        self._scan_stop_event = stop_evt

        def _should_stop():
            if stop_evt.is_set():
                return True
            if not player.isPlayingVideo():
                return True
            try:
                return player.getPlayingFile() != video_path
            except Exception:
                return True

        def _get_playback_ms():
            try:
                if player.isPlayingVideo():
                    return int(player.getTime() * 1000)
            except Exception:
                pass
            return 0

        def _on_progress(partial_cues, is_final):
            if stop_evt.is_set():
                return
            with self._lock:
                if self.embedded_cache_key != cache_key:
                    return
                self.embedded_cache_cues = partial_cues
                self.embedded_version += 1

        def _on_status(msg, is_error=False):
            if stop_evt.is_set():
                return
            log(f'MKV status: {msg}', xbmc.LOGWARNING if is_error else xbmc.LOGINFO)
            notify(msg, 4500 if is_error else 2500)

        def _worker():
            try:
                extract_embedded_subtitles(
                    video_path,
                    set(target_langs),
                    should_stop=_should_stop,
                    get_playback_ms=_get_playback_ms,
                    on_progress=_on_progress,
                    on_status=_on_status,
                )
            except Exception as exc:
                log(f'MKV background scan error: {exc}', xbmc.LOGERROR)
                notify(f'MKV okuma hatasi: {exc}', 5000)

        notify(_loc(30303) or 'Reading embedded MKV subtitles...', 2500)
        t = threading.Thread(target=_worker, daemon=True)
        self._scan_thread = t
        t.start()

    def process_current_video(self, player, force=False, allow_async=True):
        if not player.isPlayingVideo():
            return
        if not force and time.time() < self.ready_after_ts:
            return

        video_path = player.getPlayingFile()
        if not video_path or video_path.startswith(('plugin://', 'pvr://', 'upnp://')):
            return

        addon = xbmcaddon.Addon()
        bottom_lang, top_lang = self._get_selected_langs(addon)
        if bottom_lang == top_lang:
            if force:
                notify(_loc(30306) or 'Bottom and Top languages must be different.')
            return

        target_langs = (bottom_lang, top_lang)
        ext_files = find_external_subtitles(video_path, self.session_start_ts, target_langs)
        missing_langs = set(target_langs) - set(ext_files.keys())
        cache_key = (video_path, tuple(sorted(target_langs)))

        need_start_scan = False
        with self._lock:
            if missing_langs and self.embedded_cache_key != cache_key:
                self.embedded_cache_key = cache_key
                self.embedded_cache_cues = {}
                self.embedded_version = 0
                need_start_scan = True

        if need_start_scan:
            ctype = detect_container_type(video_path)
            log(f'Container: {ctype}, targets: {target_langs}, path: {video_path}')
            if ctype == 'mp4':
                notify(_loc(30304) or 'Reading embedded MP4/TTXT subtitles...', 2500)
                cues = extract_mp4_subtitles(
                    video_path,
                    set(target_langs),
                    should_stop=lambda: not player.isPlayingVideo()
                )
                with self._lock:
                    self.embedded_cache_cues = cues
                    self.embedded_version += 1
            elif ctype == 'mkv':
                if allow_async:
                    self._start_mkv_background_scan(player, video_path, target_langs, cache_key)
                else:
                    notify(_loc(30303) or 'Reading embedded MKV subtitles...', 2500)
                    cues = extract_embedded_subtitles(
                        video_path,
                        set(target_langs),
                        should_stop=lambda: not player.isPlayingVideo(),
                        get_playback_ms=lambda: int(player.getTime() * 1000) if player.isPlayingVideo() else 0,
                        on_status=lambda msg, is_error=False: notify(msg, 4000),
                    )
                    with self._lock:
                        self.embedded_cache_cues = cues
                        self.embedded_version += 1

        with self._lock:
            emb_cues = dict(self.embedded_cache_cues)
            emb_ver = self.embedded_version

        cues_by_lang = {}
        sources_desc = []
        lbl_ext = _loc(30301) or 'External'
        lbl_emb = _loc(30302) or 'Embedded'

        for lang in target_langs:
            if lang in ext_files:
                path = ext_files[lang]
                is_ass = path.lower().endswith(('.ass', '.ssa'))
                raw = read_vfs_bytes(path)
                text = decode_sub_bytes(raw, lang_hint=lang)
                cues = parse_srt_or_ass_text(text, is_ass=is_ass)
                if cues:
                    cues_by_lang[lang] = cues
                    sources_desc.append(f"{lang.upper()}:{lbl_ext}({len(cues)})")
            elif lang in emb_cues and emb_cues[lang]:
                cues = emb_cues[lang]
                cues_by_lang[lang] = cues
                sources_desc.append(f"{lang.upper()}:{lbl_emb}({len(cues)})")

        if bottom_lang not in cues_by_lang or top_lang not in cues_by_lang:
            if force:
                missing_list = [l.upper() for l in target_langs if l not in cues_by_lang]
                tpl = _loc(30305) or 'Missing subtitle: {0}'
                notify(tpl.format(', '.join(missing_list)))
            return

        black_bar_mode = (addon.getSetting('black_bar_mode') == 'true')
        bot_margin_v = _read_safe_margin(addon, 'bot_margin_v', 18)
        top_margin_v = _read_safe_margin(addon, 'top_margin_v', 18)

        signature = (
            video_path,
            bottom_lang,
            top_lang,
            ext_files.get(bottom_lang, f'emb:{emb_ver}'),
            ext_files.get(top_lang, f'emb:{emb_ver}'),
            addon.getSetting('layout_mode'),
            black_bar_mode,
            bot_margin_v,
            top_margin_v,
            addon.getSetting('bot_size'),
            addon.getSetting('top_size'),
            addon.getSetting('bot_color'),
            addon.getSetting('top_color'),
            addon.getSetting('secondary_offset_ms'),
        )

        if not force and signature == self.last_signature:
            return

        apply_black_bar_alignment(black_bar_mode)

        out_dir_vfs = _get_out_dir_vfs()
        fname = f'dualsub_{int(time.time() * 1000) % 1000000}.ass'
        out_vfs = out_dir_vfs + fname
        out_local = xbmcvfs.translatePath(out_vfs)

        line_count = build_dual_ass(
            cues_by_lang[bottom_lang],
            cues_by_lang[top_lang],
            out_vfs,
            black_bar_mode=black_bar_mode,
        )
        _cleanup_old_ass(out_dir_vfs, fname)

        try:
            xbmcvfs.listdir(out_dir_vfs)
            xbmcvfs.listdir(xbmcvfs.translatePath(out_dir_vfs))
        except Exception:
            pass

        log(f'Applying ASS ({line_count} events, black_bar={black_bar_mode}, bot_m={bot_margin_v}, top_m={top_margin_v}): {out_local}')
        player.setSubtitles(out_local)
        xbmc.sleep(350)
        player.showSubtitles(True)

        is_first_for_video = (self.notified_video != (video_path, bottom_lang, top_lang))
        self.last_signature = signature
        self.notified_video = (video_path, bottom_lang, top_lang)

        if is_first_for_video or force:
            lbl_active = _loc(30300) or 'Active'
            notify(f"{lbl_active}: {' + '.join(sources_desc)}")


if __name__ == '__main__':
    player = xbmc.Player()
    if player.isPlayingVideo():
        xbmcgui.Window(10000).setProperty('DualSub.ForceRefresh', str(time.time()))
        notify('DualSub yenileniyor...', 2000)
    else:
        restore_kodi_subtitle_settings()
        xbmcaddon.Addon().openSettings()
