import re
import struct
import xbmcvfs

from languages import classify_track_lang, is_forced_track


class Mp4VfsReader:
    def __init__(self, path):
        self.f = xbmcvfs.File(path)
        self.size = self.f.size()

    def read_at(self, offset, length):
        if length <= 0 or offset < 0:
            return b''
        self.f.seek(offset, 0)
        out = bytearray()
        while len(out) < length:
            chunk = bytes(self.f.readBytes(length - len(out)))
            if not chunk:
                break
            out.extend(chunk)
        return bytes(out)

    def close(self):
        self.f.close()


def _iter_boxes_vfs(reader, start, end):
    pos = start
    while pos + 8 <= end:
        hdr = reader.read_at(pos, 8)
        if len(hdr) < 8:
            break
        size, btype = struct.unpack('>I4s', hdr)
        hdr_len = 8
        if size == 1:
            ext = reader.read_at(pos + 8, 8)
            if len(ext) < 8:
                break
            size = struct.unpack('>Q', ext)[0]
            hdr_len = 16
        elif size == 0:
            size = end - pos
        if size < hdr_len or pos + size > end:
            break
        yield btype, pos + hdr_len, pos + size
        pos += size


def _iter_boxes_mem(buf, start=0, end=None):
    if end is None:
        end = len(buf)
    pos = start
    while pos + 8 <= end:
        size, btype = struct.unpack_from('>I4s', buf, pos)
        hdr_len = 8
        if size == 1:
            if pos + 16 > end:
                break
            size = struct.unpack_from('>Q', buf, pos + 8)[0]
            hdr_len = 16
        elif size == 0:
            size = end - pos
        if size < hdr_len or pos + size > end:
            break
        yield btype, pos + hdr_len, pos + size
        pos += size


def _decode_mp4_lang(lang_bits):
    c1 = ((lang_bits >> 10) & 0x1F) + 0x60
    c2 = ((lang_bits >> 5) & 0x1F) + 0x60
    c3 = (lang_bits & 0x1F) + 0x60
    if all(97 <= c <= 122 for c in (c1, c2, c3)):
        return chr(c1) + chr(c2) + chr(c3)
    return ''


def _parse_mdhd(buf, start, end):
    if end - start < 24:
        return 1000, ''
    version = buf[start]
    if version == 0:
        if end - start < 24:
            return 1000, ''
        timescale = struct.unpack_from('>I', buf, start + 12)[0]
        lang_bits = struct.unpack_from('>H', buf, start + 20)[0]
    elif version == 1:
        if end - start < 36:
            return 1000, ''
        timescale = struct.unpack_from('>I', buf, start + 20)[0]
        lang_bits = struct.unpack_from('>H', buf, start + 32)[0]
    else:
        return 1000, ''
    return (timescale or 1000), _decode_mp4_lang(lang_bits)


def _parse_hdlr(buf, start, end):
    if end - start < 24:
        return b'', ''
    handler_type = buf[start + 8:start + 12]
    raw_name = buf[start + 24:end]
    name = raw_name.split(b'\x00', 1)[0].decode('utf-8', errors='ignore').strip()
    return handler_type, name


def _parse_stsd_codec(buf, start, end):
    if end - start < 16:
        return b''
    return buf[start + 12:start + 16]


def _parse_stts(buf, start, end):
    if end - start < 8:
        return []
    count = struct.unpack_from('>I', buf, start + 4)[0]
    entries = []
    pos = start + 8
    for _ in range(count):
        if pos + 8 > end:
            break
        sc, sd = struct.unpack_from('>II', buf, pos)
        entries.append((sc, sd))
        pos += 8
    return entries


def _parse_stsc(buf, start, end):
    if end - start < 8:
        return []
    count = struct.unpack_from('>I', buf, start + 4)[0]
    entries = []
    pos = start + 8
    for _ in range(count):
        if pos + 12 > end:
            break
        fc, spc, sdi = struct.unpack_from('>III', buf, pos)
        entries.append((fc, spc, sdi))
        pos += 12
    return entries


def _parse_stsz(buf, start, end):
    if end - start < 12:
        return []
    sample_size, sample_count = struct.unpack_from('>II', buf, start + 4)
    if sample_size != 0:
        return [sample_size] * sample_count
    sizes = []
    pos = start + 12
    for _ in range(sample_count):
        if pos + 4 > end:
            break
        sizes.append(struct.unpack_from('>I', buf, pos)[0])
        pos += 4
    return sizes


def _parse_stco(buf, start, end, is_64=False):
    if end - start < 8:
        return []
    count = struct.unpack_from('>I', buf, start + 4)[0]
    offsets = []
    pos = start + 8
    step = 8 if is_64 else 4
    fmt = '>Q' if is_64 else '>I'
    for _ in range(count):
        if pos + step > end:
            break
        offsets.append(struct.unpack_from(fmt, buf, pos)[0])
        pos += step
    return offsets


def _parse_elst_offset_ms(buf, start, end, movie_timescale):
    if end - start < 8 or not movie_timescale:
        return 0
    version = buf[start]
    entry_count = struct.unpack_from('>I', buf, start + 4)[0]
    if entry_count < 1:
        return 0
    pos = start + 8
    if version == 0 and pos + 12 <= end:
        seg_dur, media_time = struct.unpack_from('>Ii', buf, pos)
        if media_time == -1:
            return int((seg_dur * 1000) // movie_timescale)
    elif version == 1 and pos + 20 <= end:
        seg_dur, media_time = struct.unpack_from('>Qq', buf, pos)
        if media_time == -1:
            return int((seg_dur * 1000) // movie_timescale)
    return 0


def _decode_sample_text(payload, codec):
    if not payload:
        return ''
    if codec == b'wvtt':
        texts = []
        for btype, s, e in _iter_boxes_mem(payload, 0, len(payload)):
            if btype == b'vttc':
                for cb, cs, ce in _iter_boxes_mem(payload, s, e):
                    if cb == b'payl':
                        texts.append(payload[cs:ce].decode('utf-8', errors='replace'))
            elif btype == b'payl':
                texts.append(payload[s:e].decode('utf-8', errors='replace'))
        text = '\n'.join(texts)
    else:
        if len(payload) < 2:
            return ''
        tlen = struct.unpack_from('>H', payload, 0)[0]
        if tlen == 0:
            return ''
        raw = payload[2:2 + tlen] if (2 + tlen <= len(payload)) else payload[2:]
        if raw.startswith(b'\xfe\xff'):
            text = raw[2:].decode('utf-16-be', errors='replace')
        elif raw.startswith(b'\xff\xfe'):
            text = raw[2:].decode('utf-16-le', errors='replace')
        else:
            text = raw.decode('utf-8', errors='replace')

    text = text.replace('\r\n', '\n').replace('\r', '\n')
    text = re.sub(r'<[^>]+>', '', text)
    text = re.sub(r'\{[^}]*\}', '', text)
    return text.strip()


def _build_sample_table(stts, stsc, stsz, chunk_offsets, timescale, edit_offset_ms):
    if not stsz or not chunk_offsets or not stsc:
        return []

    times = []
    cur_t = 0
    for sc, sd in stts:
        for _ in range(sc):
            st_ms = int((cur_t * 1000) // timescale) + edit_offset_ms
            en_ms = int(((cur_t + sd) * 1000) // timescale) + edit_offset_ms
            times.append((max(0, st_ms), max(0, en_ms)))
            cur_t += sd

    samples = []
    sample_idx = 0
    num_chunks = len(chunk_offsets)
    total_samples = len(stsz)

    for i, (first_chunk, spc, _sdi) in enumerate(stsc):
        next_first = stsc[i + 1][0] if i + 1 < len(stsc) else (num_chunks + 1)
        for chunk_num in range(first_chunk, min(next_first, num_chunks + 1)):
            if sample_idx >= total_samples:
                break
            byte_off = chunk_offsets[chunk_num - 1]
            for _ in range(spc):
                if sample_idx >= total_samples:
                    break
                sz = stsz[sample_idx]
                if sample_idx < len(times):
                    st_ms, en_ms = times[sample_idx]
                else:
                    st_ms, en_ms = 0, 0
                if sz > 2 and en_ms > st_ms:
                    samples.append((byte_off, sz, st_ms, en_ms))
                byte_off += sz
                sample_idx += 1

    return samples


def extract_mp4_subtitles(video_path, needed_langs, should_stop=None):
    needed_langs = set(needed_langs)
    reader = Mp4VfsReader(video_path)
    results = {}
    try:
        if reader.size < 16:
            return {}

        moov_range = None
        for btype, s, e in _iter_boxes_vfs(reader, 0, reader.size):
            if btype == b'moov':
                moov_range = (s, e)
                break

        if not moov_range:
            return {}

        moov_len = moov_range[1] - moov_range[0]
        if moov_len <= 0 or moov_len > 64 * 1024 * 1024:
            return {}

        moov_buf = reader.read_at(moov_range[0], moov_len)
        movie_timescale = 1000

        for btype, s, e in _iter_boxes_mem(moov_buf):
            if btype == b'mvhd' and e - s >= 20:
                ver = moov_buf[s]
                movie_timescale = struct.unpack_from('>I', moov_buf, s + (20 if ver == 1 else 12))[0] or 1000
                break

        candidates = {}

        for btype, ts, te in _iter_boxes_mem(moov_buf):
            if btype != b'trak':
                continue

            edit_offset_ms = 0
            timescale = 1000
            lang_code = ''
            handler_type = b''
            handler_name = ''
            codec = b''
            stts = []
            stsc = []
            stsz = []
            chunk_offsets = []

            for tb, s, e in _iter_boxes_mem(moov_buf, ts, te):
                if tb == b'edts':
                    for eb, es, ee in _iter_boxes_mem(moov_buf, s, e):
                        if eb == b'elst':
                            edit_offset_ms = _parse_elst_offset_ms(moov_buf, es, ee, movie_timescale)
                elif tb == b'mdia':
                    for mb, ms, me in _iter_boxes_mem(moov_buf, s, e):
                        if mb == b'mdhd':
                            timescale, lang_code = _parse_mdhd(moov_buf, ms, me)
                        elif mb == b'hdlr':
                            handler_type, handler_name = _parse_hdlr(moov_buf, ms, me)
                        elif mb == b'minf':
                            for ib, is_, ie in _iter_boxes_mem(moov_buf, ms, me):
                                if ib == b'stbl':
                                    for sb, ss, se in _iter_boxes_mem(moov_buf, is_, ie):
                                        if sb == b'stsd':
                                            codec = _parse_stsd_codec(moov_buf, ss, se)
                                        elif sb == b'stts':
                                            stts = _parse_stts(moov_buf, ss, se)
                                        elif sb == b'stsc':
                                            stsc = _parse_stsc(moov_buf, ss, se)
                                        elif sb == b'stsz':
                                            stsz = _parse_stsz(moov_buf, ss, se)
                                        elif sb == b'stco':
                                            chunk_offsets = _parse_stco(moov_buf, ss, se, is_64=False)
                                        elif sb == b'co64':
                                            chunk_offsets = _parse_stco(moov_buf, ss, se, is_64=True)

            is_text_sub = (handler_type in (b'sbtl', b'text', b'subt')) or (codec in (b'tx3g', b'text', b'wvtt'))
            if not is_text_sub:
                continue

            norm_lang = classify_track_lang(lang_code, handler_name, needed_langs)
            if not norm_lang or norm_lang not in needed_langs:
                continue

            samples = _build_sample_table(stts, stsc, stsz, chunk_offsets, timescale, edit_offset_ms)
            if not samples:
                continue

            forced = is_forced_track(handler_name, False)
            score = (0 if forced else 1, len(samples))
            prev = candidates.get(norm_lang)
            if prev is None or score > prev[0]:
                candidates[norm_lang] = (score, codec, samples)

        if not candidates:
            return {}

        read_jobs = []
        for lang, (_score, codec, samples) in candidates.items():
            for off, sz, st_ms, en_ms in samples:
                read_jobs.append((off, sz, lang, codec, st_ms, en_ms))
        read_jobs.sort(key=lambda x: x[0])

        cues_by_lang = {lang: [] for lang in candidates}
        idx = 0
        total_jobs = len(read_jobs)
        while idx < total_jobs:
            if should_stop and (idx % 50 == 0) and should_stop():
                return {}
            batch_start = read_jobs[idx][0]
            batch_end = batch_start + read_jobs[idx][1]
            j = idx + 1
            while j < total_jobs:
                next_off, next_sz = read_jobs[j][0], read_jobs[j][1]
                if next_off - batch_end <= 65536 and (next_off + next_sz - batch_start) <= 262144:
                    batch_end = max(batch_end, next_off + next_sz)
                    j += 1
                else:
                    break

            blob = reader.read_at(batch_start, batch_end - batch_start)
            for k in range(idx, j):
                off, sz, lang, codec, st_ms, en_ms = read_jobs[k]
                rel = off - batch_start
                payload = blob[rel:rel + sz]
                txt = _decode_sample_text(payload, codec)
                if txt:
                    cues_by_lang[lang].append((st_ms, en_ms, txt))
            idx = j

        for lang, cues in cues_by_lang.items():
            if cues:
                cues.sort(key=lambda x: x[0])
                results[lang] = cues

    finally:
        reader.close()

    return results
