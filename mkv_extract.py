import re
import struct
import time
import zlib
import xbmc
import xbmcvfs

from languages import classify_track_lang, is_forced_track

LEVEL1_IDS = {
    0x114D9B74,  # SeekHead
    0x1549A966,  # Info
    0x1654AE6B,  # Tracks
    0x1F43B675,  # Cluster
    0x1C53BB6B,  # Cues
    0x1941A469,  # Attachments
    0x1043A770,  # Chapters
    0x1254C367,  # Tags
}


def _log(msg, level=xbmc.LOGINFO):
    xbmc.log(f'[DualSub MKV] {msg}', level)


class BufferedVfsStream:
    def __init__(self, path, buf_size=524288):
        self.path = path
        self.f = xbmcvfs.File(path)
        self.buf_size = buf_size
        self.buf = b''
        self.buf_start = 0
        self.pos = 0
        self.bytes_read = 0
        self.is_http = path.lower().startswith(('http://', 'https://', 'dav://', 'davs://'))
        sz = 0
        try:
            sz = self.f.size()
        except Exception:
            sz = 0
        if not sz or sz <= 0:
            try:
                sz = xbmcvfs.Stat(path).st_size()
            except Exception:
                sz = 0
        self.total_size = sz if sz and sz > 0 else (1 << 60)
        self.has_known_size = bool(sz and sz > 0)
        self.file_pos = 0

    def _reopen_and_seek(self, target_pos):
        try:
            self.f.close()
        except Exception:
            pass
        self.f = xbmcvfs.File(self.path)
        self.buf = b''
        self.buf_start = 0
        res = self.f.seek(target_pos, 0)
        if res is not None and res >= 0:
            self.file_pos = res
        else:
            self.file_pos = target_pos

    def read(self, n):
        if n <= 0:
            return b''
        out = bytearray()
        while len(out) < n:
            buf_end = self.buf_start + len(self.buf)
            if self.buf_start <= self.pos < buf_end:
                offset = self.pos - self.buf_start
                take = min(n - len(out), len(self.buf) - offset)
                out.extend(self.buf[offset:offset + take])
                self.pos += take
            else:
                gap = self.pos - self.file_pos
                max_drain = 2097152 if self.is_http else 65536
                if 0 < gap <= max_drain:
                    rem = gap
                    while rem > 0:
                        chunk = bytes(self.f.readBytes(min(rem, self.buf_size)))
                        if not chunk:
                            self._reopen_and_seek(self.pos)
                            break
                        self.file_pos += len(chunk)
                        self.bytes_read += len(chunk)
                        rem -= len(chunk)
                elif gap != 0:
                    res = self.f.seek(self.pos, 0)
                    if res is not None and res < 0:
                        self._reopen_and_seek(self.pos)
                    else:
                        self.file_pos = self.pos

                to_read = max(self.buf_size, n - len(out))
                chunk = bytes(self.f.readBytes(to_read))
                if not chunk and self.pos < self.total_size - 64:
                    # CurlFile/WebDAV occasionally returns empty after backward seek; reopen fresh once
                    self._reopen_and_seek(self.pos)
                    chunk = bytes(self.f.readBytes(to_read))
                if not chunk:
                    break
                self.buf_start = self.pos
                self.buf = chunk
                self.file_pos = self.pos + len(chunk)
                self.bytes_read += len(chunk)
        return bytes(out)

    def seek(self, offset, whence=0):
        if whence == 0:
            target = offset
        elif whence == 1:
            target = self.pos + offset
        else:
            target = self.total_size + offset
        self.pos = max(0, target)

    def tell(self):
        return self.pos

    def close(self):
        try:
            self.f.close()
        except Exception:
            pass


def _read_vint_id(stream):
    first = stream.read(1)
    if not first:
        return None
    b = first[0]
    if b == 0:
        return None
    lz = 0
    mask = 0x80
    while lz < 8 and not (b & mask):
        lz += 1
        mask >>= 1
    if lz >= 4:
        return None
    val = b
    if lz > 0:
        rest = stream.read(lz)
        if len(rest) < lz:
            return None
        for rb in rest:
            val = (val << 8) | rb
    return val


def _read_vint_size(stream):
    first = stream.read(1)
    if not first:
        return None
    b = first[0]
    if b == 0:
        return None
    lz = 0
    mask = 0x80
    while lz < 8 and not (b & mask):
        lz += 1
        mask >>= 1
    if lz >= 8:
        return None
    val = b & ((1 << (7 - lz)) - 1)
    all_ones = (val == ((1 << (7 - lz)) - 1))
    if lz > 0:
        rest = stream.read(lz)
        if len(rest) < lz:
            return None
        for rb in rest:
            val = (val << 8) | rb
            if rb != 0xFF:
                all_ones = False
    if all_ones:
        return -1
    return val


def _read_uint(stream, size):
    if size <= 0:
        return 0
    data = stream.read(size)
    val = 0
    for b in data:
        val = (val << 8) | b
    return val


def _read_str(stream, size, encoding='utf-8'):
    if size <= 0:
        return ''
    return stream.read(size).decode(encoding, errors='ignore').rstrip('\x00').strip()


def _clean_mkv_sub_text(raw_bytes, track_info):
    comp_algo = track_info.get('comp_algo')
    comp_settings = track_info.get('comp_settings', b'')
    codec_id = track_info.get('codec', '')

    if comp_algo == 3 and comp_settings:
        raw_bytes = comp_settings + raw_bytes
    elif comp_algo == 0:
        try:
            raw_bytes = zlib.decompress(raw_bytes)
        except zlib.error:
            pass
    elif len(raw_bytes) >= 2 and raw_bytes[0] == 0x78 and raw_bytes[1] in (0x01, 0x5E, 0x9C, 0xDA):
        try:
            raw_bytes = zlib.decompress(raw_bytes)
        except zlib.error:
            pass

    text = raw_bytes.decode('utf-8', errors='replace').replace('\r\n', '\n').replace('\r', '\n').strip()
    if 'ASS' in codec_id or 'SSA' in codec_id:
        parts = text.split(',', 8)
        if len(parts) == 9:
            text = parts[8]
    text = re.sub(r'\{[^}]*\}', '', text)
    text = text.replace('\\N', '\n').replace('\\n', '\n')
    text = re.sub(r'<[^>]+>', '', text)
    return text.strip()


def _parse_seekhead(stream, end_pos):
    seeks = []
    while stream.tell() < end_pos:
        eid = _read_vint_id(stream)
        esize = _read_vint_size(stream)
        if eid is None or esize is None or esize < 0:
            break
        elem_end = min(end_pos, stream.tell() + esize)
        if eid == 0x4DBB:  # Seek
            seek_id = None
            seek_pos = None
            while stream.tell() < elem_end:
                cid = _read_vint_id(stream)
                csize = _read_vint_size(stream)
                if cid is None or csize is None or csize < 0:
                    break
                cend = min(elem_end, stream.tell() + csize)
                if cid == 0x53AB:
                    seek_id = _read_uint(stream, csize)
                elif cid == 0x53AC:
                    seek_pos = _read_uint(stream, csize)
                stream.seek(cend, 0)
            if seek_id is not None and seek_pos is not None:
                seeks.append((seek_id, seek_pos))
        stream.seek(elem_end, 0)
    return seeks


def _parse_info(stream, end_pos):
    ts_scale = 1000000
    while stream.tell() < end_pos:
        cid = _read_vint_id(stream)
        csize = _read_vint_size(stream)
        if cid is None or csize is None or csize < 0:
            break
        cend = min(end_pos, stream.tell() + csize)
        if cid == 0x2AD7B1:
            ts_scale = _read_uint(stream, csize) or 1000000
        stream.seek(cend, 0)
    return ts_scale


def _parse_content_encodings(stream, end_pos):
    comp_algo = None
    comp_settings = b''
    while stream.tell() < end_pos:
        eid = _read_vint_id(stream)
        esize = _read_vint_size(stream)
        if eid is None or esize is None or esize < 0:
            break
        elem_end = min(end_pos, stream.tell() + esize)
        if eid == 0x6240:  # ContentEncoding
            while stream.tell() < elem_end:
                cid = _read_vint_id(stream)
                csize = _read_vint_size(stream)
                if cid is None or csize is None or csize < 0:
                    break
                cend = min(elem_end, stream.tell() + csize)
                if cid == 0x5034:  # ContentCompression
                    comp_algo = 0
                    while stream.tell() < cend:
                        aid = _read_vint_id(stream)
                        asize = _read_vint_size(stream)
                        if aid is None or asize is None or asize < 0:
                            break
                        aend = min(cend, stream.tell() + asize)
                        if aid == 0x4254:
                            comp_algo = _read_uint(stream, asize)
                        elif aid == 0x4255:
                            comp_settings = stream.read(asize)
                        stream.seek(aend, 0)
                stream.seek(cend, 0)
        stream.seek(elem_end, 0)
    return comp_algo, comp_settings


def _parse_tracks(stream, end_pos, needed_langs):
    tracks = {}
    all_sub_count = 0
    while stream.tell() < end_pos:
        eid = _read_vint_id(stream)
        esize = _read_vint_size(stream)
        if eid is None or esize is None or esize < 0:
            break
        elem_end = min(end_pos, stream.tell() + esize)
        if eid == 0xAE:  # TrackEntry
            t_num = None
            t_type = None
            codec = ''
            lang = ''
            lang_bcp = ''
            name = ''
            flag_forced = False
            comp_algo = None
            comp_settings = b''
            while stream.tell() < elem_end:
                cid = _read_vint_id(stream)
                csize = _read_vint_size(stream)
                if cid is None or csize is None or csize < 0:
                    break
                cend = min(elem_end, stream.tell() + csize)
                if cid == 0xD7:
                    t_num = _read_uint(stream, csize)
                elif cid == 0x83:
                    t_type = _read_uint(stream, csize)
                elif cid == 0x86:
                    codec = _read_str(stream, csize, 'ascii')
                elif cid == 0x22B59C:
                    lang = _read_str(stream, csize, 'ascii')
                elif cid == 0x22B59D:
                    lang_bcp = _read_str(stream, csize, 'ascii')
                elif cid == 0x536E:
                    name = _read_str(stream, csize, 'utf-8')
                elif cid == 0x55AA:
                    flag_forced = bool(_read_uint(stream, csize))
                elif cid == 0x6D80:
                    comp_algo, comp_settings = _parse_content_encodings(stream, cend)
                stream.seek(cend, 0)

            if t_type == 0x11 and t_num is not None:
                all_sub_count += 1
                eff_lang = lang_bcp or lang or 'eng'
                is_text = codec.startswith(('S_TEXT/', 'D_WEBVTT/', 'S_TTXT'))
                if is_text:
                    norm_lang = classify_track_lang(eff_lang, name, needed_langs)
                    if not norm_lang and lang and lang != eff_lang:
                        norm_lang = classify_track_lang(lang, name, needed_langs)
                    if norm_lang:
                        tracks[t_num] = {
                            'lang': norm_lang,
                            'codec': codec,
                            'forced': is_forced_track(name, flag_forced),
                            'comp_algo': comp_algo,
                            'comp_settings': comp_settings,
                        }
        stream.seek(elem_end, 0)

    _log(f'Tracks parsed: total_sub={all_sub_count}, matched={tracks}')
    return tracks, all_sub_count


def _parse_cues(stream, end_pos, ts_scale, seg_data_start, target_tnums):
    cluster_map = {}
    sub_cue_clusters = {}

    while stream.tell() < end_pos:
        eid = _read_vint_id(stream)
        esize = _read_vint_size(stream)
        if eid is None or esize is None or esize < 0:
            break
        elem_end = min(end_pos, stream.tell() + esize)
        if eid == 0xBB:  # CuePoint
            cue_time = None
            positions = []
            while stream.tell() < elem_end:
                cid = _read_vint_id(stream)
                csize = _read_vint_size(stream)
                if cid is None or csize is None or csize < 0:
                    break
                cend = min(elem_end, stream.tell() + csize)
                if cid == 0xB3:
                    cue_time = _read_uint(stream, csize)
                elif cid == 0xB7:
                    c_track = None
                    c_cpos = None
                    while stream.tell() < cend:
                        pid = _read_vint_id(stream)
                        psize = _read_vint_size(stream)
                        if pid is None or psize is None or psize < 0:
                            break
                        pend = min(cend, stream.tell() + psize)
                        if pid == 0xF7:
                            c_track = _read_uint(stream, psize)
                        elif pid == 0xF1:
                            c_cpos = _read_uint(stream, psize)
                        stream.seek(pend, 0)
                    if c_cpos is not None:
                        positions.append((c_track, seg_data_start + c_cpos))
                stream.seek(cend, 0)

            if cue_time is not None and positions:
                time_ms = int((cue_time * ts_scale) // 1000000)
                for c_track, abs_pos in positions:
                    if abs_pos not in cluster_map or time_ms < cluster_map[abs_pos]:
                        cluster_map[abs_pos] = time_ms
                    if c_track in target_tnums:
                        sub_cue_clusters.setdefault(c_track, set()).add(abs_pos)
        stream.seek(elem_end, 0)

    cluster_index = sorted((t_ms, off) for off, t_ms in cluster_map.items())
    return cluster_index, sub_cue_clusters


def _scan_cluster_at(stream, seg_end, ts_scale, sub_tracks, cues_by_tnum):
    start_pos = stream.tell()
    if start_pos >= seg_end:
        return None, None

    eid = _read_vint_id(stream)
    esize = _read_vint_size(stream)
    if eid is None or esize is None:
        return None, None

    if eid != 0x1F43B675:
        if esize >= 0:
            return min(seg_end, stream.tell() + esize), None
        return None, None

    unknown_size = (esize < 0)
    elem_end = seg_end if unknown_size else min(seg_end, stream.tell() + esize)
    cluster_ts = 0
    cluster_ms = 0

    while stream.tell() < elem_end:
        block_pos = stream.tell()
        cid = _read_vint_id(stream)
        if cid is None:
            break
        if unknown_size and cid in LEVEL1_IDS:
            stream.seek(block_pos, 0)
            return block_pos, cluster_ms
        csize = _read_vint_size(stream)
        if csize is None or csize < 0:
            break
        cend = min(elem_end, stream.tell() + csize)

        if cid == 0xE7:  # Cluster Timestamp
            cluster_ts = _read_uint(stream, csize)
            cluster_ms = int((cluster_ts * ts_scale) // 1000000)

        elif cid == 0xA3:  # SimpleBlock
            t_num = _read_vint_size(stream)
            if t_num in sub_tracks:
                hdr = stream.read(3)
                if len(hdr) == 3:
                    rel_ts = struct.unpack('>h', hdr[:2])[0]
                    payload = stream.read(cend - stream.tell())
                    start_ms = int(((cluster_ts + rel_ts) * ts_scale) // 1000000)
                    txt = _clean_mkv_sub_text(payload, sub_tracks[t_num])
                    if txt:
                        cues_by_tnum[t_num].append([max(0, start_ms), None, txt])
            stream.seek(cend, 0)

        elif cid == 0xA0:  # BlockGroup
            blk_tnum = None
            blk_rel_ts = 0
            blk_payload = None
            blk_dur = None
            while stream.tell() < cend:
                gid = _read_vint_id(stream)
                gsize = _read_vint_size(stream)
                if gid is None or gsize is None or gsize < 0:
                    break
                gend = min(cend, stream.tell() + gsize)
                if gid == 0xA1:  # Block
                    t_num = _read_vint_size(stream)
                    if t_num in sub_tracks:
                        hdr = stream.read(3)
                        if len(hdr) == 3:
                            blk_tnum = t_num
                            blk_rel_ts = struct.unpack('>h', hdr[:2])[0]
                            blk_payload = stream.read(gend - stream.tell())
                elif gid == 0x9B:  # BlockDuration
                    blk_dur = _read_uint(stream, gsize)
                stream.seek(gend, 0)

            if blk_tnum is not None and blk_payload:
                start_ms = int(((cluster_ts + blk_rel_ts) * ts_scale) // 1000000)
                end_ms = None
                if blk_dur is not None:
                    end_ms = start_ms + int((blk_dur * ts_scale) // 1000000)
                txt = _clean_mkv_sub_text(blk_payload, sub_tracks[blk_tnum])
                if txt:
                    cues_by_tnum[blk_tnum].append([max(0, start_ms), end_ms, txt])
            stream.seek(cend, 0)
        else:
            stream.seek(cend, 0)

    return elem_end, cluster_ms


def _finalize_lang_cues(sub_tracks, cues_by_tnum, needed_langs):
    results = {}
    for lang in needed_langs:
        best_tnum = None
        best_score = (-1, -1)
        for t_num, info in sub_tracks.items():
            if info['lang'] != lang:
                continue
            raw_list = cues_by_tnum.get(t_num)
            if not raw_list:
                continue
            score = (0 if info['forced'] else 1, len(raw_list))
            if score > best_score:
                best_score = score
                best_tnum = t_num

        if best_tnum is None:
            continue

        raw_list = cues_by_tnum[best_tnum]
        seen = set()
        deduped = []
        for st, en, txt in sorted(raw_list, key=lambda x: x[0]):
            key = (st, txt)
            if key in seen:
                continue
            seen.add(key)
            deduped.append([st, en, txt])

        finalized = []
        for idx, (st, en, txt) in enumerate(deduped):
            if en is None or en <= st:
                next_st = deduped[idx + 1][0] if idx + 1 < len(deduped) else st + 4000
                en = min(st + 4000, max(st + 800, next_st - 40))
            finalized.append((st, en, txt))
        results[lang] = finalized

    return results


def _find_cluster_offset_for_time(cluster_index, target_ms):
    if not cluster_index:
        return None
    chosen = cluster_index[0][1]
    for t_ms, off in cluster_index:
        if t_ms <= target_ms:
            chosen = off
        else:
            break
    return chosen


def _fmt_mmss(ms):
    sec = max(0, int(ms) // 1000)
    return f'{sec // 60:02d}:{sec % 60:02d}'


def extract_embedded_subtitles(
    video_path,
    needed_langs,
    should_stop=None,
    get_playback_ms=None,
    on_progress=None,
    on_status=None,
):
    needed_langs = set(needed_langs)
    stream = BufferedVfsStream(video_path)
    try:
        seg_data_start = 0
        seg_end = stream.total_size
        found_segment = False
        while stream.tell() < min(stream.total_size, 1024 * 1024):
            eid = _read_vint_id(stream)
            esize = _read_vint_size(stream)
            if eid is None or esize is None:
                break
            if eid == 0x18538067:  # Segment
                found_segment = True
                seg_data_start = stream.tell()
                if esize > 0:
                    seg_end = min(stream.total_size, seg_data_start + esize)
                break
            if esize < 0:
                break
            stream.seek(esize, 1)

        if not found_segment:
            msg = 'MKV baslik okunamadi (Segment yok)'
            _log(msg, xbmc.LOGWARNING)
            if on_status:
                on_status(msg, is_error=True)
            return {}

        ts_scale = 1000000
        sub_tracks = {}
        total_sub_count = 0
        tracks_parsed = False
        info_parsed = False
        cues_offset = None
        first_cluster_pos = None
        seek_entries = []
        visited_seekheads = set()

        while stream.tell() < seg_end:
            elem_pos = stream.tell()
            eid = _read_vint_id(stream)
            esize = _read_vint_size(stream)
            if eid is None or esize is None:
                break
            if eid == 0x1F43B675:  # First Cluster
                first_cluster_pos = elem_pos
                break
            if esize < 0:
                break
            elem_end = min(seg_end, stream.tell() + esize)

            if eid == 0x114D9B74:  # SeekHead
                visited_seekheads.add(elem_pos)
                seek_entries.extend(_parse_seekhead(stream, elem_end))
            elif eid == 0x1549A966:  # Info
                ts_scale = _parse_info(stream, elem_end)
                info_parsed = True
            elif eid == 0x1654AE6B:  # Tracks
                sub_tracks, total_sub_count = _parse_tracks(stream, elem_end, needed_langs)
                tracks_parsed = True
            elif eid == 0x1C53BB6B:  # Cues at start of file
                cues_offset = elem_pos

            stream.seek(elem_end, 0)

        # Follow secondary SeekHeads only if Info or Tracks were missing at start
        if not (info_parsed and tracks_parsed):
            idx = 0
            while idx < len(seek_entries) and idx < 256:
                sid, spos = seek_entries[idx]
                idx += 1
                abs_pos = seg_data_start + spos
                if sid == 0x114D9B74 and abs_pos not in visited_seekheads and abs_pos < seg_end:
                    visited_seekheads.add(abs_pos)
                    stream.seek(abs_pos, 0)
                    if _read_vint_id(stream) == 0x114D9B74:
                        sz = _read_vint_size(stream)
                        if sz and sz > 0:
                            seek_entries.extend(_parse_seekhead(stream, min(seg_end, stream.tell() + sz)))

        seek_map = {}
        for sid, spos in seek_entries:
            seek_map.setdefault(sid, seg_data_start + spos)

        if not info_parsed and 0x1549A966 in seek_map:
            stream.seek(seek_map[0x1549A966], 0)
            if _read_vint_id(stream) == 0x1549A966:
                sz = _read_vint_size(stream)
                if sz and sz > 0:
                    ts_scale = _parse_info(stream, min(seg_end, stream.tell() + sz))

        if not tracks_parsed and 0x1654AE6B in seek_map:
            stream.seek(seek_map[0x1654AE6B], 0)
            if _read_vint_id(stream) == 0x1654AE6B:
                sz = _read_vint_size(stream)
                if sz and sz > 0:
                    sub_tracks, total_sub_count = _parse_tracks(stream, min(seg_end, stream.tell() + sz), needed_langs)

        if not sub_tracks:
            langs_str = '/'.join(sorted(l.upper() for l in needed_langs))
            msg = f'MKV: {langs_str} metin izi bulunamadi ({total_sub_count} iz tarandi)'
            _log(msg)
            if on_status:
                on_status(msg, is_error=True)
            return {}

        cur_ms = 0
        if get_playback_ms:
            try:
                cur_ms = max(0, int(get_playback_ms()))
            except Exception:
                cur_ms = 0

        # IMPORTANT: Only seek to end-of-file Cues immediately if resuming mid-movie (> 60s),
        # or if Cues is already at the start of the file. Avoids unnecessary EOF range seeks on WebDAV!
        cluster_index = []
        sub_cue_clusters = {}
        cues_loaded = False

        def _ensure_cues_loaded():
            nonlocal cluster_index, sub_cue_clusters, cues_loaded, cues_offset
            if cues_loaded:
                return
            cues_loaded = True
            if cues_offset is None and 0x1C53BB6B in seek_map:
                cues_offset = seek_map[0x1C53BB6B]
            if cues_offset is not None and cues_offset < seg_end:
                saved_pos = stream.tell()
                stream.seek(cues_offset, 0)
                if _read_vint_id(stream) == 0x1C53BB6B:
                    csz = _read_vint_size(stream)
                    if csz and csz > 0:
                        cluster_index, sub_cue_clusters = _parse_cues(
                            stream,
                            min(seg_end, stream.tell() + csz),
                            ts_scale,
                            seg_data_start,
                            set(sub_tracks.keys()),
                        )
                        _log(f'Cues loaded: {len(cluster_index)} clusters, sub_cues={len(sub_cue_clusters)}')
                stream.seek(saved_pos, 0)

        if cues_offset is not None or cur_ms >= 60000:
            _ensure_cues_loaded()

        cues_by_tnum = {t_num: [] for t_num in sub_tracks}

        # FAST PATH A: Direct subtitle cues in Cues element
        indexed_langs = {sub_tracks[t]['lang'] for t, offs in sub_cue_clusters.items() if offs}
        if needed_langs.issubset(indexed_langs):
            all_offsets = sorted({off for offs in sub_cue_clusters.values() for off in offs})
            _log(f'Fast Path A: Direct subtitle cues ({len(all_offsets)} clusters)')
            for i, off in enumerate(all_offsets):
                if should_stop and (i % 20 == 0) and should_stop():
                    return {}
                stream.seek(off, 0)
                _scan_cluster_at(stream, seg_end, ts_scale, sub_tracks, cues_by_tnum)
            final = _finalize_lang_cues(sub_tracks, cues_by_tnum, needed_langs)
            if on_progress and final:
                on_progress(final, True)
            return final

        # FAST PATH B: Instant progressive windowed scan
        if first_cluster_pos is None:
            first_cluster_pos = cluster_index[0][1] if cluster_index else seg_data_start

        start_offset = first_cluster_pos
        if cur_ms >= 60000 and cluster_index:
            cand_off = _find_cluster_offset_for_time(cluster_index, max(0, cur_ms - 15000))
            if cand_off is not None and cand_off >= first_cluster_pos:
                start_offset = cand_off

        scanned_clusters = set()
        first_emission_done = False
        last_emitted_cluster_ms = -1
        window_start_ms = cur_ms
        emitted_count = 0
        scan_start_wall = time.time()
        last_status_wall = scan_start_wall

        def _maybe_emit(cluster_ms, force_emit=False):
            nonlocal first_emission_done, last_emitted_cluster_ms, emitted_count, last_status_wall
            if not on_progress:
                return
            partial = _finalize_lang_cues(sub_tracks, cues_by_tnum, needed_langs)
            has_all = all(bool(partial.get(l)) for l in needed_langs)
            total_cues = sum(len(v) for v in partial.values())

            if not first_emission_done:
                # Emit as soon as BOTH languages have at least 1 cue (near-instant start!)
                # Or if forced at end of pass
                if (has_all and total_cues >= 2) or (force_emit and has_all):
                    first_emission_done = True
                    last_emitted_cluster_ms = cluster_ms or 0
                    emitted_count = total_cues
                    _log(f'Instant first emit at {_fmt_mmss(last_emitted_cluster_ms)} ({total_cues} cues, {stream.bytes_read // 1048576} MB)')
                    on_progress(partial, False)
                else:
                    now = time.time()
                    if on_status and (now - last_status_wall >= 12.0):
                        last_status_wall = now
                        mb = stream.bytes_read / 1048576.0
                        counts = ' '.join(f'{l.upper()}:{len(partial.get(l, []))}' for l in sorted(needed_langs))
                        on_status(f'MKV taraniyor {_fmt_mmss(cluster_ms or 0)} ({mb:.0f} MB | {counts})', is_error=False)
            else:
                near_frontier = False
                if get_playback_ms and last_emitted_cluster_ms > 0:
                    try:
                        p_ms = int(get_playback_ms())
                        if p_ms > last_emitted_cluster_ms - 45000:
                            near_frontier = True
                    except Exception:
                        pass
                # Refresh every ~90s of newly scanned video (or sooner if playback is catching up)
                if force_emit or (total_cues > emitted_count and ((cluster_ms or 0) - last_emitted_cluster_ms >= 90000 or near_frontier)):
                    last_emitted_cluster_ms = max(last_emitted_cluster_ms, cluster_ms or 0)
                    emitted_count = total_cues
                    _log(f'Progressive update up to {_fmt_mmss(last_emitted_cluster_ms)} ({total_cues} cues)')
                    on_progress(partial, False)

        stream.seek(start_offset, 0)
        clusters_step = 0
        last_seek_check_ms = cur_ms

        while stream.tell() < seg_end:
            if should_stop and should_stop():
                return {}

            pos = stream.tell()
            if pos in scanned_clusters:
                eid = _read_vint_id(stream)
                esize = _read_vint_size(stream)
                if eid is None or esize is None or esize < 0:
                    break
                stream.seek(min(seg_end, stream.tell() + esize), 0)
                continue

            next_pos, c_ms = _scan_cluster_at(stream, seg_end, ts_scale, sub_tracks, cues_by_tnum)
            if next_pos is None or next_pos <= pos:
                break

            if c_ms is not None:
                scanned_clusters.add(pos)
                clusters_step += 1
                # Check immediately after EVERY cluster before first emit, then every 4 clusters
                if (not first_emission_done) or (clusters_step % 4 == 0):
                    _maybe_emit(c_ms, force_emit=False)

                if get_playback_ms and (clusters_step % 6 == 0):
                    try:
                        live_ms = int(get_playback_ms())
                        if abs(live_ms - last_seek_check_ms) > 90000 and (live_ms > c_ms + 30000 or live_ms < window_start_ms - 30000):
                            _ensure_cues_loaded()
                            jump_off = _find_cluster_offset_for_time(cluster_index, max(0, live_ms - 15000))
                            if jump_off is not None and jump_off not in scanned_clusters:
                                _log(f'User seek ({_fmt_mmss(live_ms)}) -> jumping scanner to {jump_off}')
                                last_seek_check_ms = live_ms
                                window_start_ms = live_ms
                                first_emission_done = False
                                stream.seek(jump_off, 0)
                                continue
                        last_seek_check_ms = live_ms
                    except Exception:
                        pass

            stream.seek(next_pos, 0)

        _maybe_emit(last_emitted_cluster_ms + 600000, force_emit=True)

        if start_offset > first_cluster_pos:
            stream.seek(first_cluster_pos, 0)
            while stream.tell() < start_offset:
                if should_stop and should_stop():
                    return {}
                pos = stream.tell()
                if pos in scanned_clusters:
                    eid = _read_vint_id(stream)
                    esize = _read_vint_size(stream)
                    if eid is None or esize is None or esize < 0:
                        break
                    stream.seek(min(start_offset, stream.tell() + esize), 0)
                    continue
                next_pos, c_ms = _scan_cluster_at(stream, start_offset, ts_scale, sub_tracks, cues_by_tnum)
                if next_pos is None or next_pos <= pos:
                    break
                if c_ms is not None:
                    scanned_clusters.add(pos)
                stream.seek(next_pos, 0)

        final = _finalize_lang_cues(sub_tracks, cues_by_tnum, needed_langs)
        _log('MKV scan complete: ' + ', '.join(f'{k}={len(v)}' for k, v in final.items()))
        if not final and on_status:
            on_status(f'MKV altyazi verisi cikmadi ({stream.bytes_read // 1048576} MB okundu)', is_error=True)
        elif on_progress and final:
            on_progress(final, True)
        return final

    finally:
        stream.close()
