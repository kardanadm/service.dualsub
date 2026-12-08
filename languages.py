import os
import re
from urllib.parse import unquote

# Ordered to match settings.xml enum indices 0..28 (29 = custom)
LANGUAGE_LIST = [
    ('en', {'en', 'eng', 'english', 'ingilizce'}, ['cp1252']),
    ('tr', {'tr', 'tur', 'trk', 'turkish', 'turkce', 'türkçe'}, ['cp1254', 'iso-8859-9']),
    ('ru', {'ru', 'rus', 'russian', 'рус', 'русский', 'rusca'}, ['cp1251', 'koi8-r']),
    ('de', {'de', 'deu', 'ger', 'german', 'deutsch', 'almanca'}, ['cp1252']),
    ('fr', {'fr', 'fra', 'fre', 'french', 'francais', 'français', 'fransizca'}, ['cp1252']),
    ('es', {'es', 'spa', 'esp', 'spanish', 'espanol', 'español', 'latino', 'castellano'}, ['cp1252']),
    ('it', {'it', 'ita', 'italian', 'italiano'}, ['cp1252']),
    ('pt', {'pt', 'por', 'pob', 'ptbr', 'pt-br', 'portuguese', 'portugues', 'português', 'brazilian'}, ['cp1252']),
    ('ar', {'ar', 'ara', 'arabic', 'عربي', 'العربية'}, ['cp1256']),
    ('pl', {'pl', 'pol', 'polish', 'polski'}, ['cp1250']),
    ('nl', {'nl', 'nld', 'dut', 'dutch', 'nederlands'}, ['cp1252']),
    ('uk', {'uk', 'ukr', 'ukrainian', 'українська', 'укр'}, ['cp1251']),
    ('az', {'az', 'aze', 'azerbaijani', 'azeri', 'azərbaycanca'}, ['cp1254', 'cp1251']),
    ('fa', {'fa', 'fas', 'per', 'persian', 'farsi', 'فارسی'}, ['cp1256']),
    ('el', {'el', 'ell', 'gre', 'greek', 'ελληνικά'}, ['cp1253']),
    ('ro', {'ro', 'ron', 'rum', 'romanian', 'romana', 'română'}, ['cp1250']),
    ('cs', {'cs', 'ces', 'cze', 'czech', 'cestina', 'čeština'}, ['cp1250']),
    ('hu', {'hu', 'hun', 'hungarian', 'magyar'}, ['cp1250']),
    ('sv', {'sv', 'swe', 'swedish', 'svenska'}, ['cp1252']),
    ('no', {'no', 'nor', 'nob', 'nno', 'norwegian', 'norsk'}, ['cp1252']),
    ('da', {'da', 'dan', 'danish', 'dansk'}, ['cp1252']),
    ('fi', {'fi', 'fin', 'finnish', 'suomi'}, ['cp1252']),
    ('sr', {'sr', 'srp', 'scc', 'serbian', 'srpski', 'српски'}, ['cp1250', 'cp1251']),
    ('bg', {'bg', 'bul', 'bulgarian', 'български'}, ['cp1251']),
    ('ja', {'ja', 'jpn', 'jap', 'japanese', '日本語'}, ['shift_jis', 'euc_jp']),
    ('ko', {'ko', 'kor', 'korean', '한국어'}, ['cp949', 'euc_kr']),
    ('zh', {'zh', 'zho', 'chi', 'chs', 'cht', 'chinese', 'mandarin', '中文'}, ['gb18030', 'big5']),
    ('hi', {'hi', 'hin', 'hindi', 'हिन्दी'}, ['utf-8']),
    ('id', {'id', 'ind', 'indonesian', 'bahasa'}, ['cp1252']),
]

EXTRA_ISO_ALIASES = {
    'he': {'he', 'heb', 'iw', 'hebrew', 'עברית'},
    'vi': {'vi', 'vie', 'vietnamese', 'tiengviet'},
    'th': {'th', 'tha', 'thai', 'ไทย'},
    'ka': {'ka', 'kat', 'geo', 'georgian', 'ქართული'},
    'hr': {'hr', 'hrv', 'scr', 'croatian', 'hrvatski'},
    'sk': {'sk', 'slk', 'slo', 'slovak', 'slovenčina'},
    'sl': {'sl', 'slv', 'slovenian', 'slovenščina'},
    'et': {'et', 'est', 'estonian', 'eesti'},
    'lv': {'lv', 'lav', 'latvian', 'latviešu'},
    'lt': {'lt', 'lit', 'lithuanian', 'lietuvių'},
    'ms': {'ms', 'msa', 'may', 'malay', 'melayu'},
    'ca': {'ca', 'cat', 'catalan', 'català'},
    'is': {'is', 'isl', 'ice', 'icelandic', 'íslenska'},
    'sq': {'sq', 'sqi', 'alb', 'albanian', 'shqip'},
    'mk': {'mk', 'mkd', 'mac', 'macedonian', 'македонски'},
    'bs': {'bs', 'bos', 'bosnian', 'bosanski'},
    'kk': {'kk', 'kaz', 'kazakh', 'қазақша'},
    'uz': {'uz', 'uzb', 'uzbek', 'oʻzbekcha'},
    'hy': {'hy', 'hye', 'arm', 'armenian', 'հայերեն'},
    'ur': {'ur', 'urd', 'urdu', 'اردو'},
    'bn': {'bn', 'ben', 'bengali', 'বাংলা'},
    'ta': {'ta', 'tam', 'tamil', 'தமிழ்'},
    'tl': {'tl', 'tgl', 'fil', 'tagalog', 'filipino'},
}

EXTRA_ENCODINGS = {
    'he': ['cp1255'],
    'vi': ['cp1258'],
    'th': ['cp874'],
    'hr': ['cp1250'],
    'sk': ['cp1250'],
    'sl': ['cp1250'],
    'et': ['cp1257'],
    'lv': ['cp1257'],
    'lt': ['cp1257'],
    'mk': ['cp1251'],
    'kk': ['cp1251'],
    'ur': ['cp1256'],
}

LANG_BY_CODE = {code: aliases for code, aliases, _ in LANGUAGE_LIST}
ENC_BY_CODE = {code: encs for code, _, encs in LANGUAGE_LIST}

ALIAS_TO_CANONICAL = {}
for _code, _aliases, _ in LANGUAGE_LIST:
    for _a in _aliases:
        ALIAS_TO_CANONICAL[_a] = _code
for _code, _aliases in EXTRA_ISO_ALIASES.items():
    for _a in _aliases:
        ALIAS_TO_CANONICAL.setdefault(_a, _code)


def resolve_setting_lang(enum_value, custom_text=''):
    try:
        idx = int(enum_value)
    except (TypeError, ValueError):
        idx = 0
    if 0 <= idx < len(LANGUAGE_LIST):
        return LANGUAGE_LIST[idx][0]
    cleaned = re.sub(r'[^a-zA-Z0-9_-]', '', (custom_text or '').strip().lower())
    if not cleaned:
        return 'en'
    return ALIAS_TO_CANONICAL.get(cleaned, cleaned)


def get_aliases_for(lang_code):
    code = lang_code.lower()
    if code in LANG_BY_CODE:
        return LANG_BY_CODE[code]
    if code in EXTRA_ISO_ALIASES:
        return EXTRA_ISO_ALIASES[code]
    return {code}


def get_encodings_for(lang_code):
    code = lang_code.lower()
    base = ['utf-8-sig', 'utf-8']
    extra = ENC_BY_CODE.get(code) or EXTRA_ENCODINGS.get(code) or ['cp1252']
    return base + list(extra) + ['latin1']


def classify_track_lang(lang_code, track_name, target_langs):
    raw_code = (lang_code or '').strip().lower()
    base_code = raw_code.split('-', 1)[0].split('_', 1)[0]
    name_tokens = set(re.split(r'[.\-_()\[\]/,:;\s]+', (track_name or '').lower()))

    for target in target_langs:
        aliases = get_aliases_for(target)
        if raw_code in aliases or base_code in aliases:
            return target

    for target in target_langs:
        aliases = get_aliases_for(target)
        if name_tokens & aliases:
            return target

    return None


def is_forced_track(track_name, flag_forced=False):
    if flag_forced:
        return True
    low = (track_name or '').lower()
    tokens = set(re.split(r'[.\-_()\[\]/,:;\s]+', low))
    return bool(tokens & {'forced', 'force', 'signs', 'songs', 'sign'})


def detect_file_lang(filename, target_langs):
    name = unquote(filename).lower()
    stem = os.path.splitext(name)[0]
    tokens = [t for t in re.split(r'[.\-_()\[\]\s]+', stem) if t]
    tail = tokens[-4:]
    for tok in reversed(tail):
        for target in target_langs:
            if tok in get_aliases_for(target):
                return target
    return None


SCRIPT_PATTERNS = {
    'cyrillic': (re.compile(r'[Ѐ-ӿ]'), {'ru', 'uk', 'bg', 'sr', 'mk', 'kk'}),
    'arabic': (re.compile(r'[؀-ۿ]'), {'ar', 'fa', 'ur'}),
    'greek': (re.compile(r'[Ͱ-Ͽ]'), {'el'}),
    'hebrew': (re.compile(r'[֐-׿]'), {'he'}),
    'cjk': (re.compile(r'[一-鿿]'), {'zh', 'ja'}),
    'hiragana': (re.compile(r'[぀-ヿ]'), {'ja'}),
    'hangul': (re.compile(r'[가-힯]'), {'ko'}),
    'devanagari': (re.compile(r'[ऀ-ॿ]'), {'hi'}),
    'thai': (re.compile(r'[฀-๿]'), {'th'}),
    'georgian': (re.compile(r'[Ⴀ-ჿ]'), {'ka'}),
    'turkish_chars': (re.compile(r'[ğĞşŞıİ]'), {'tr', 'az'}),
    'german_chars': (re.compile(r'[ßäöüÄÖÜ]'), {'de'}),
    'polish_chars': (re.compile(r'[łŁśŚźŹżŻćĆńŃąĄęĘ]'), {'pl'}),
    'spanish_chars': (re.compile(r'[ñÑ¿¡]'), {'es'}),
    'french_chars': (re.compile(r'[œŒçÇéèêëàù]'), {'fr'}),
}

NON_LATIN_LANGS = {
    'ru', 'uk', 'bg', 'sr', 'mk', 'kk', 'ar', 'fa', 'ur', 'el',
    'he', 'zh', 'ja', 'ko', 'hi', 'th', 'ka', 'hy', 'bn', 'ta'
}


def detect_lang_from_bytes(raw, target_langs):
    sample = raw[:16384]
    target_set = set(target_langs)

    try:
        txt = sample.decode('utf-8-sig')
        for key in ('hiragana', 'hangul', 'cyrillic', 'arabic', 'greek', 'hebrew', 'devanagari', 'thai', 'georgian', 'cjk'):
            pat, langs = SCRIPT_PATTERNS[key]
            overlap = target_set & langs
            if len(overlap) == 1 and len(pat.findall(txt)) >= 10:
                return next(iter(overlap))

        for key in ('turkish_chars', 'polish_chars', 'spanish_chars', 'german_chars', 'french_chars'):
            pat, langs = SCRIPT_PATTERNS[key]
            overlap = target_set & langs
            if len(overlap) == 1 and len(pat.findall(txt)) >= 2:
                return next(iter(overlap))

        latin_targets = [t for t in target_langs if t not in NON_LATIN_LANGS]
        non_latin_targets = [t for t in target_langs if t in NON_LATIN_LANGS]
        if len(latin_targets) == 1 and len(non_latin_targets) >= 1:
            if len(re.findall(r'[A-Za-z]', txt)) >= 40:
                return latin_targets[0]
        return None

    except UnicodeDecodeError:
        high_bytes = sum(1 for b in sample if b >= 0xC0)
        ascii_letters = sum(1 for b in sample if (65 <= b <= 90) or (97 <= b <= 122))
        total = high_bytes + ascii_letters
        if total < 20:
            return None
        cyr_targets = [t for t in target_langs if t in {'ru', 'uk', 'bg', 'sr', 'mk', 'kk'}]
        non_cyr_targets = [t for t in target_langs if t not in {'ru', 'uk', 'bg', 'sr', 'mk', 'kk'}]
        if (high_bytes / total) > 0.55 and len(cyr_targets) == 1:
            return cyr_targets[0]
        if (high_bytes / total) <= 0.55 and len(non_cyr_targets) == 1:
            return non_cyr_targets[0]
        return None
