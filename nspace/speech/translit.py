"""Copied from exec-visualizer (viewer/tools/translit.py) together with it-lexicon.txt; keep them in sync by hand.


Deterministic Russian-accent reading of mixed Russian/English text, for a Russian TTS voice.
No LLM and no product-specific word lists: only general rules plus the CMU Pronouncing Dictionary.

    x1, v2    -> экс один, ви два   (letters by their English names, digits in Russian)
    B, XY     -> би, экс уай        (single letters and short consonant runs are spelled)
    HELLO     -> хел+оу             (capitalised words are read as words)
    computer  -> комп+ютер          (CMUdict phonemes -> Cyrillic, vowels nudged towards the spelling;
                                     '+' before the stressed vowel, from CMUdict's primary stress, as Silero reads it)
    42, 2025  -> сорок два, две тысячи двадцать пять

A word is resolved, in this order, by general means only (no word lists of our own):
  1. lexicon: CMUdict (`pip install cmudict`, BSD), then the larger US English lexicon of misaki (installed with
     kokoro; read as plain JSON, no model): timestamp, async, resolver...
  2. split: a word neither knows is cut into lexicon words and common English suffixes, fewest parts first
     (leaseholder -> lease+holder, vacuumized -> vacuum+ized, upserts -> up+sert+s when the parts exist);
  3. letter rules, with the silent final e of English spelling (time -> тайм).
Identifiers are split first (camelCase, snake_case, digits). Short all-caps runs (RW, PD, TX) are spelled with the
English letter names. Run `python tools/translit.py "some text"` to try it, `--explain word` to see how it resolves.
"""
import os
import re

LETTER = {
    'a': 'эй', 'b': 'би', 'c': 'си', 'd': 'ди', 'e': 'и', 'f': 'эф', 'g': 'джи', 'h': 'эйч', 'i': 'ай',
    'j': 'джей', 'k': 'кей', 'l': 'эл', 'm': 'эм', 'n': 'эн', 'o': 'оу', 'p': 'пи', 'q': 'кью', 'r': 'ар',
    's': 'эс', 't': 'ти', 'u': 'ю', 'v': 'ви', 'w': 'дабл ю', 'x': 'экс', 'y': 'уай', 'z': 'зед',
}
SYMBOL = {'+': ' плюс ', '=': ' равно ', '%': ' процентов ', '&': ' энд ', '@': ' эт ', '#': ' номер ',
          '→': ' в ', '->': ' в ', '<': ' меньше ', '>': ' больше ', '/': ' слэш '}

# ---------------------------------------------------------------- numbers
_ONES = ['ноль', 'один', 'два', 'три', 'четыре', 'пять', 'шесть', 'семь', 'восемь', 'девять',
         'десять', 'одиннадцать', 'двенадцать', 'тринадцать', 'четырнадцать', 'пятнадцать',
         'шестнадцать', 'семнадцать', 'восемнадцать', 'девятнадцать']
_TENS = ['', '', 'двадцать', 'тридцать', 'сорок', 'пятьдесят', 'шестьдесят', 'семьдесят', 'восемьдесят', 'девяносто']
_HUND = ['', 'сто', 'двести', 'триста', 'четыреста', 'пятьсот', 'шестьсот', 'семьсот', 'восемьсот', 'девятьсот']


def _under_1000(n, fem=False):
    out = []
    if n >= 100:
        out.append(_HUND[n // 100]); n %= 100
    if n >= 20:
        out.append(_TENS[n // 10]); n %= 10
        if n == 0:
            return ' '.join(out)
    if n or not out:
        w = _ONES[n]
        if fem and n == 1: w = 'одна'
        if fem and n == 2: w = 'две'
        out.append(w)
    return ' '.join(x for x in out if x)


def number(s):
    """Russian words for a run of digits; long runs and leading zeros are read digit by digit."""
    if len(s) > 1 and s[0] == '0' or len(s) > 9:
        return ' '.join(_ONES[int(c)] for c in s)
    n = int(s)
    if n < 1000:
        return _under_1000(n)
    parts = []
    for div, forms, fem in ((10 ** 6, ('миллион', 'миллиона', 'миллионов'), False), (1000, ('тысяча', 'тысячи', 'тысяч'), True)):
        q, n = divmod(n, div)
        if q:
            last2, last = q % 100, q % 10
            form = forms[2] if 11 <= last2 <= 14 else forms[0] if last == 1 else forms[1] if 2 <= last <= 4 else forms[2]
            parts.append(_under_1000(q, fem) + ' ' + form)
    if n:
        parts.append(_under_1000(n))
    return ' '.join(parts)


# ---------------------------------------------------------------- CMUdict phonemes -> Cyrillic
_CMU = None


def _cmu():
    global _CMU
    if _CMU is None:
        try:
            import cmudict
            _CMU = cmudict.dict()
        except Exception:  # not installed: letter rules only
            _CMU = {}
    return _CMU


# ---------------------------------------------------------------- the misaki US lexicon (IPA-like) -> ARPAbet
_MSK = None
_MSK_V = {'A': ['EY'], 'I': ['AY'], 'O': ['OW'], 'W': ['AW'], 'Y': ['OY'], 'i': ['IY'], 'u': ['UW'], 'æ': ['AE'],
          'ɑ': ['AA'], 'ɔ': ['AO'], 'ə': ['AH'], 'ɛ': ['EH'], 'ɜ': ['ER'], 'ɪ': ['IH'], 'ʊ': ['UH'], 'ʌ': ['AH'],
          'ᵊ': ['AH'], 'ᵻ': ['IH']}
_MSK_C = {'b': 'B', 'd': 'D', 'f': 'F', 'h': 'HH', 'j': 'Y', 'k': 'K', 'l': 'L', 'm': 'M', 'n': 'N', 'p': 'P',
          's': 'S', 't': 'T', 'v': 'V', 'w': 'W', 'z': 'Z', 'ð': 'DH', 'ŋ': 'NG', 'ɡ': 'G', 'ɹ': 'R', 'ɾ': 'T',
          'ʃ': 'SH', 'ʒ': 'ZH', 'ʤ': 'JH', 'ʧ': 'CH', 'θ': 'TH'}


def _msk():
    global _MSK
    if _MSK is None:
        _MSK = {}
        try:
            import json
            import os
            import misaki
            d = os.path.join(os.path.dirname(misaki.__file__), 'data')
            for name in ('us_silver.json', 'us_gold.json'):      # gold wins
                with open(os.path.join(d, name), encoding='utf-8') as f:
                    for w, v in json.load(f).items():
                        if isinstance(v, dict):
                            v = v.get('DEFAULT') or next((x for x in v.values() if isinstance(x, str)), None)
                        if isinstance(v, str) and w.isalpha() and w.islower():
                            _MSK[w] = v
        except Exception:  # not installed: CMUdict and the rules only
            _MSK = {}
    return _MSK


def _msk_phones(ipa):
    """misaki phonemes -> ARPAbet with CMUdict-style stress digits (ˈ primary, ˌ secondary)."""
    out, stress, i = [], '0', 0
    while i < len(ipa):
        ch = ipa[i]
        if ch in 'ˈˌ':
            stress = '1' if ch == 'ˈ' else '2'
        elif ch in _MSK_V:
            v = _MSK_V[ch][0]
            if v in ('AH', 'ER') and ch in 'əɜ' and ipa[i + 1:i + 2] == 'ɹ':
                v = 'ER'; i += 1                      # əɹ, ɜɹ -> ER
            out.append(v + (stress if ch not in 'ᵊᵻ' else '0'))
            stress = '0'
        elif ch in _MSK_C:
            out.append(_MSK_C[ch])
        i += 1
    return out


def _distance(a, b):
    """Edit distance between two phoneme lists (a stress digit counts as part of the vowel)."""
    d = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, d[0] = d[0], i
        for j, y in enumerate(b, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (x != y))
    return d[len(b)]


def _lexicon(low):
    """Phonemes of a whole word from a pronunciation lexicon, and which one; or (None, None)."""
    prons = _cmu().get(low)
    if prons:
        fit = [p for p in prons if _groups_for(low, _nvow(p)) is not None] or prons
        ipa = _msk().get(low) if len(fit) > 1 else None
        ref = _msk_phones(ipa) if ipa else None
        if ref:   # a homograph (read: R EH1 D / R IY1 D): the variant nearest the other lexicon's default reading
            return min(fit, key=lambda p: _distance(p, ref)), 'cmudict'
        return fit[0], 'cmudict'
    ipa = _msk().get(low)
    if ipa:
        ph = _msk_phones(ipa)
        if ph:
            return ph, 'lexicon'
    return None, None


# common English endings, for words the lexicons have only without them (vacuum+ized, lease+holder+s)
SUFFIX = {'s': ['Z'], 'es': ['IH0', 'Z'], 'ed': ['D'], 'd': ['D'], 'er': ['ER0'], 'ers': ['ER0', 'Z'],
          'ing': ['IH0', 'NG'], 'ings': ['IH0', 'NG', 'Z'], 'ize': ['AY2', 'Z'], 'izes': ['AY2', 'Z', 'IH0', 'Z'],
          'ized': ['AY2', 'Z', 'D'], 'izer': ['AY2', 'Z', 'ER0'], 'izers': ['AY2', 'Z', 'ER0', 'Z'], 'izing': ['AY2', 'Z', 'IH0', 'NG'], 'ization': ['AH0', 'Z', 'EY1', 'SH', 'AH0', 'N'],
          'able': ['AH0', 'B', 'AH0', 'L'], 'ness': ['N', 'AH0', 'S'], 'ment': ['M', 'AH0', 'N', 'T'], 'ly': ['L', 'IY0']}
# common English prefixes, unstressed (re+tries, un+locked, pre+fetch)
PREFIX = {'re': ['R', 'IY0'], 'un': ['AH0', 'N'], 'pre': ['P', 'R', 'IY0'], 'de': ['D', 'IY0'], 'non': ['N', 'AA0', 'N'],
          'sub': ['S', 'AH0', 'B'], 'mis': ['M', 'IH0', 'S'], 'dis': ['D', 'IH0', 'S'], 'multi': ['M', 'AH0', 'L', 'T', 'IY0']}
MIN_PART = 3                                          # shorter lexicon words make silly splits (a+sync)


def _segment(low):
    """Fewest parts that are lexicon words (>= MIN_PART letters, or 2-letter ones at the start) or a final suffix;
    among those, the parts both lexicons know (common words, not rare entries), then the longest parts.
    Returns [(part, phones)] or None."""
    n = len(low)
    best = [None] * (n + 1)
    best[0] = (0, 0, 0, [])
    for i in range(n):
        if best[i] is None:
            continue
        for j in range(i + 1, n + 1):
            part = low[i:j]
            ph = None
            if j == n and i > 0 and part in SUFFIX:
                ph = SUFFIX[part]
            elif i == 0 and j < n and part in PREFIX:
                ph = PREFIX[part]
            elif len(part) < 2:
                continue
            elif len(part) >= MIN_PART or (i == 0 and len(part) == 2 and j < n):
                ph = _lexicon(part)[0]
            if ph is None:
                continue
            rare = 0 if part in SUFFIX or part in PREFIX or (part in _cmu() and part in _msk()) else 1
            cand = (best[i][0] + 1, best[i][1] + rare, best[i][2] - len(part) ** 2, best[i][3] + [(part, ph)])
            if best[j] is None or cand[:3] < best[j][:3]:
                best[j] = cand
    parts = best[n][3] if best[n] and len(best[n][3]) > 1 else None
    if parts and parts[-1][0] in ('s', 'es', 'ed', 'd'):
        parts[-1] = (parts[-1][0], _inflection(parts[-1][0], parts[-2][1][-1].rstrip('012')))
    return parts


VOICELESS = {'P', 'T', 'K', 'F', 'TH'}
SIBILANT = {'S', 'Z', 'SH', 'ZH', 'CH', 'JH'}


def _inflection(end, last):
    """The plural / past ending after a stem ending in phoneme `last`, by the general English rules."""
    if end in ('s', 'es'):
        return ['IH0', 'Z'] if last in SIBILANT else ['S'] if last in VOICELESS else ['Z']
    return ['IH0', 'D'] if last in ('T', 'D') else ['T'] if last in VOICELESS | {'S', 'SH', 'CH'} else ['D']


VOWELS = {'AA', 'AE', 'AH', 'AO', 'AW', 'AY', 'EH', 'ER', 'EY', 'IH', 'IY', 'OW', 'OY', 'UH', 'UW'}
CONS = {'B': 'б', 'CH': 'ч', 'D': 'д', 'DH': 'з', 'F': 'ф', 'G': 'г', 'HH': 'х', 'JH': 'дж', 'K': 'к', 'L': 'л',
        'M': 'м', 'N': 'н', 'NG': 'нг', 'P': 'п', 'R': 'р', 'S': 'с', 'SH': 'ш', 'T': 'т', 'TH': 'с', 'V': 'в',
        'W': 'у', 'Y': 'й', 'Z': 'з', 'ZH': 'ж'}
# vowel letter of the spelling -> how a Russian reader says that vowel when the dictionary has a reduced one
SPELL_V = {'a': 'а', 'e': 'е', 'i': 'и', 'o': 'о', 'u': 'а', 'y': 'и'}
IOTATED = {'а': 'я', 'э': 'е', 'е': 'е', 'у': 'ю', 'о': 'ё', 'и': 'и'}


def _vowel_groups(word):
    return re.findall(r'[aeiouy]+', word)


def _vowel(ph, stress, letters, after_cons):
    """Cyrillic for one vowel phoneme; `letters` is the matching vowel group of the spelling (or None)."""
    first = letters[0] if letters else ''
    if ph == 'AH':
        if stress == '0' and letters:
            if len(letters) > 1:          # -tion, -ious: reduced, almost silent
                return ''
            return SPELL_V.get(first, 'а')
        return 'о' if first == 'o' else 'а'
    if ph == 'AA':
        return 'о' if first == 'o' else 'а'
    if ph == 'IH' and stress == '0' and first in ('e', 'a'):
        return 'е' if after_cons else 'э'
    if ph == 'ER':
        if first in ('o', 'a'):
            return SPELL_V[first] + 'р'             # -tor, -lar: as written
        return ('е' if after_cons else 'э') + 'р'
    if ph == 'OW' and stress == '0':
        return 'о'
    if ph == 'EH':
        return 'е' if after_cons else 'э'
    return {'AE': 'э', 'AO': 'о', 'AW': 'ау', 'AY': 'ай', 'EY': 'эй', 'IH': 'и', 'IY': 'и',
            'OW': 'оу', 'OY': 'ой', 'UH': 'у', 'UW': 'у'}[ph]


def _groups_for(word, nvow):
    """Vowel letter groups of the spelling, lined up with the dictionary vowels when possible."""
    groups = _vowel_groups(word)
    if len(groups) == nvow + 1 and re.search(r'e[sd]?$', word):
        groups = groups[:-1]                         # silent final -e, -ed, -es
    return groups if len(groups) == nvow else None


def _nvow(phones):
    return sum(1 for p in phones if p.rstrip('012') in VOWELS)


RU_VOWELS = 'аеёиоуыэюя'


def _mark(parts, k):
    """Silero stress: '+' before the first vowel letter of parts[k], when the word has two or more vowels."""
    if k is None or sum(ch in RU_VOWELS for p in parts for ch in p) < 2:
        return ''.join(parts)
    p = parts[k]
    i = next((j for j, ch in enumerate(p) if ch in RU_VOWELS), None)
    if i is not None:
        parts[k] = p[:i] + '+' + p[i:]
    return ''.join(parts)


def _from_phones(word, phones, after_cons=False):
    groups = _groups_for(word, _nvow(phones))
    use_spelling = groups is not None
    out, vi, prev_cons = [], 0, after_cons
    stressed = None                                  # index in `out` of the primary-stressed vowel (CMUdict '1')
    for i, p in enumerate(phones):
        base, stress = p.rstrip('012'), p[len(p.rstrip('012')):]
        if base in VOWELS:
            letters = groups[vi] if use_spelling and vi < len(groups) else None
            vi += 1
            v = _vowel(base, stress, letters, prev_cons)
            if out and out[-1] == 'й' and v and v[0] in IOTATED:   # Y + vowel -> я, ю, е
                out[-1] = IOTATED[v[0]] + v[1:]
            else:
                out.append(v)
            if stress == '1' and stressed is None and v:
                stressed = len(out) - 1
            prev_cons = False
        else:
            # W after a consonant is said as в (quick -> квик), elsewhere as у (wait -> уэйт)
            nxt = phones[i + 1].rstrip('012') if i + 1 < len(phones) else ''
            if base == 'NG' and nxt in ('K', 'G'):
                out.append('н')                      # think, sync: the k / g is said anyway
            else:
                out.append('в' if base == 'W' and prev_cons else CONS[base])
            prev_cons = True
    if out and out[0].startswith('ё'):
        out[0] = 'йо' + out[0][1:]
    return _mark(out, stressed)


# ---------------------------------------------------------------- letter-rule fallback
_RULES = [
    ('tion', 'шн'), ('sion', 'жн'), ('ough', 'ау'), ('igh', 'ай'), ('sch', 'ск'), ('tch', 'ч'),
    ('sh', 'ш'), ('ch', 'ч'), ('th', 'т'), ('ph', 'ф'), ('ck', 'к'), ('qu', 'кв'), ('wh', 'у'), ('kn', 'н'),
    ('oo', 'у'), ('ee', 'и'), ('ea', 'и'), ('ou', 'ау'), ('ow', 'оу'), ('ai', 'эй'), ('ay', 'эй'), ('ey', 'эй'),
    ('oa', 'оу'), ('oi', 'ой'), ('oy', 'ой'), ('au', 'о'), ('aw', 'о'), ('ew', 'ю'), ('ie', 'и'), ('ng', 'нг'),
    ('x', 'кс'), ('j', 'дж'), ('w', 'у'), ('q', 'к'), ('h', 'х'),
    ('a', 'а'), ('b', 'б'), ('d', 'д'), ('e', 'е'), ('f', 'ф'), ('g', 'г'), ('i', 'и'), ('k', 'к'), ('l', 'л'),
    ('m', 'м'), ('n', 'н'), ('o', 'о'), ('p', 'п'), ('r', 'р'), ('s', 'с'), ('t', 'т'), ('u', 'а'), ('v', 'в'),
    ('y', 'и'), ('z', 'з'),
]


def _by_rules(word):
    w = word.lower()
    if len(w) > 3 and w.endswith('e') and w[-2] not in 'aeiouy':
        w = w[:-1]                                   # silent final e
    out, i = [], 0
    # the silent final e of English spelling makes the vowel before it long: time, state, note, cute
    m = re.search(r'([aeiou])([bcdfgklmnprstvz])$', w) if word.lower().endswith('e') and len(word) > 3 else None
    while i < len(w):
        if m and i == m.start(1):
            out.append({'a': 'эй', 'e': 'и', 'i': 'ай', 'o': 'оу', 'u': 'ю'}[w[i]]); i += 1; continue
        if w[i] == 'c' and not w.startswith('ck', i) and not w.startswith('ch', i):
            out.append('с' if i + 1 < len(w) and w[i + 1] in 'eiy' else 'к'); i += 1; continue
        if w[i] == 'y' and i == 0:
            out.append('й'); i += 1; continue
        for a, b in _RULES:
            if w.startswith(a, i):
                out.append(b); i += len(a); break
        else:
            i += 1
    if out and out[0].startswith('е'):
        out[0] = 'э' + out[0][1:]
    # stress for words CMUdict does not know: before -tion/-sion/-ic endings, else the first syllable
    vi = [k for k, p in enumerate(out) if any(ch in RU_VOWELS for ch in p)]
    if not vi:
        return ''.join(out)
    k = vi[0]
    if re.search(r'(tion|sion|ic|ity)s?$', w) and len(vi) >= 2:
        k = vi[-2] if not re.search(r'(tion|sion)s?$', w) else vi[-1] if out[-1] in ('шн', 'жн') else vi[-2]
    return _mark(out, k)


# ---------------------------------------------------------------- words and text
def _spell(letters):
    return ' '.join(LETTER[c] for c in letters.lower())


_IT = None


def _it():
    """it-lexicon.txt (next to this file): general IT words read the way developers say them (id -> ай+ди); above the dictionaries."""
    global _IT
    if _IT is None:
        _IT = {}
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'it-lexicon.txt')
        if os.path.exists(path):
            for line in open(path, encoding='utf-8'):
                line = line.split('#', 1)[0].strip()
                if line:
                    word, say = line.split(None, 1)
                    _IT[word.lower()] = say.strip()
    return _IT


def english_word(w):
    """One run of Latin letters (no digits) -> Cyrillic."""
    low = w.lower()
    if w == 'a':
        return 'э'                                   # the article; a capital A is the letter
    if len(w) == 1:
        return _it().get(low) or LETTER[low]         # a letter the IT lexicon names (x -> икс) is read that way
    if low in _it():
        return _it()[low]
    # acronyms: short all-caps runs, or anything without a vowel (XY, BBC, HTML)
    # short all-caps runs are abbreviations (RW, PD, ID), spelled; a three-letter one a lexicon knows as a word
    # is read as that word (ERR, GET, NEW)
    if (w.isupper() and (len(w) <= 2 or len(w) == 3 and _lexicon(low)[0] is None)) or not re.search(r'[aeiouy]', low):
        return _spell(w)
    return resolve(low)[0]


def resolve(low):
    """(Cyrillic, how): how = it-lexicon | cmudict | lexicon | split:a+b | rules."""
    if low in _it():
        return _it()[low], 'it-lexicon'
    ph, src = _lexicon(low)
    if ph:
        return _from_phones(low, ph), src
    parts = _segment(low)
    if parts:
        out = []
        lead = 1 if parts[0][0] in PREFIX and len(parts) > 1 else 0     # an unstressed prefix: the stem after it leads
        for k, (part, phs) in enumerate(parts):
            if k != lead:   # only the leading part keeps its primary stress: TIMEstamp, LEASEholder, reTRIES
                phs = [p[:-1] + '2' if p.endswith('1') else p for p in phs]
            ac = k > 0 and parts[k - 1][1][-1].rstrip('012') not in VOWELS    # a stem's consonant before an ending
            s = _from_phones(part, phs, ac)
            out.append(s.replace('+', '') if k != lead else s)
        word = ''.join(out)
        if '+' not in word:
            word = _mark([word], 0)
        return word, 'split:' + '+'.join(p for p, _ in parts)
    return _by_rules(low), 'rules'


def _split_identifier(tok):
    """camelCase, snake_case, kebab-case, dotted.names, letters+digits -> parts."""
    parts = []
    for chunk in re.split(r'[_.\-]+', tok):
        parts += re.findall(r'[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+', chunk)
    return parts


def speakable(text):
    """Text for a Russian voice: every Latin word, letter and digit is replaced by Cyrillic."""
    s = text
    for k in sorted(SYMBOL, key=len, reverse=True):
        s = s.replace(k, SYMBOL[k])
    s = re.sub(r'[{}\[\]()"«»`]', ' ', s)

    def repl(m):
        tok = m.group(0)
        words = []
        for part in _split_identifier(tok):
            words.append(number(part) if part.isdigit() else english_word(part))
        out = ' '.join(w for w in words if w)
        return out[:1].upper() + out[1:] if tok[:1].isupper() and len(tok) > 1 and not tok.isupper() else out

    s = re.sub(r'[A-Za-z0-9]+(?:[_.\-][A-Za-z0-9]+)*', repl, s)
    return re.sub(r'\s+', ' ', s).replace(' ,', ',').replace(' .', '.').strip()


def _selftest():
    cases = {'x1': 'экс один', 'v2': 'ви два', 'B': 'би', 'XY+Z': 'экс уай плюс зед', 'BBC': 'би би си',
             '42': 'сорок два', '007': 'ноль ноль семь', '2025': 'две тысячи двадцать пять'}
    for src, want in cases.items():
        got = speakable(src)
        assert got == want, f'{src!r}: {got!r} != {want!r}'
    # stress: '+' before the stressed vowel, none in one-syllable words; Russian words are left as they are
    assert _by_rules('foobarization').endswith('+ашн'), _by_rules('foobarization')
    assert '+' not in speakable('cat') and speakable('Солнце светит') == 'Солнце светит'
    if _cmu():
        for w, want in {'computer': 'комп+ютер', 'guitar': 'гит+ар', 'banana': 'бан+эна'}.items():
            assert speakable(w) == want, f'{w!r}: {speakable(w)!r} != {want!r}'
    sample = 'hello world from fooBar_v2 at x12 → {A, B, C}; sunny morning, 50%'
    out = speakable(sample)
    assert not re.search(r'[A-Za-z0-9]', out), out
    print('translit ok:', out)


if __name__ == '__main__':
    import sys
    if sys.argv[1:2] == ['--explain']:
        for w in sys.argv[2:]:
            for part in _split_identifier(w):
                how = 'number' if part.isdigit() else resolve(part.lower())[1]
                print(part, '->', number(part) if part.isdigit() else english_word(part), '|', how)
        sys.exit(0)
    if sys.argv[1:] == ['--selftest']:
        _selftest()
        sys.exit(0)
    for arg in sys.argv[1:] or ['hello world from fooBar_v2 at x12; XY+Z, 42, sunny morning']:
        print(speakable(arg))
