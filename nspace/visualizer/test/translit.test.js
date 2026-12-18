// Transliteration for the voice-over (tools/translit.py): English terms, letters and digits -> Russian-accent
// Cyrillic with Silero stress marks ('+' before the stressed vowel). Generic examples only.
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('path');
const { spawnSync } = require('child_process');

const ROOT = path.join(__dirname, '..');
const PY = (() => { for (const p of ['python3', 'python', 'py']) { try { if (spawnSync(p, ['--version']).status === 0) return p; } catch (e) { /* next */ } } return null; })();

// one Python run for every case: {cmu, out: {text: speakable(text)}, rules: {word: _by_rules(word)}}
function translit(texts, rulesWords = [], how = []) {
  const code = 'import sys, json; sys.path.insert(0, "tools"); import translit as t; a = json.loads(sys.stdin.read()); '
    + 'print(json.dumps({"cmu": bool(t._cmu()), "lex": bool(t._msk()), "how": {w: t.resolve(w)[1] for w in a.get("h", [])}, "out": {x: t.speakable(x) for x in a["t"]}, "rules": {w: t._by_rules(w) for w in a["r"]}}, ensure_ascii=False))';
  const r = spawnSync(PY, ['-c', code], { cwd: ROOT, input: JSON.stringify({ t: texts, r: rulesWords, h: how }), encoding: 'utf8' });
  assert.equal(r.status, 0, r.stderr);
  return JSON.parse(r.stdout);
}

const skip = PY ? false : 'python not found';

test('letters, acronyms and identifiers are spelled with English letter names', { skip }, () => {
  const cases = {
    'B': 'би', 'A': 'эй', 'x1': '+икс один', 'v12': 'ви двенадцать', 'XY+Z': 'экс уай плюс з+ет',
    'BBC': 'би би си', 'HTML': 'эйч ти эм эл', 'a cat': 'э кэт', 'a/b': 'э слэш би', 'x → y': '+икс в +игрек',
  };
  const { out, cmu } = translit(Object.keys(cases));
  if (!cmu) cases['a cat'] = 'э кат'; // the letter rules read "a" as in the spelling
  for (const [k, v] of Object.entries(cases)) assert.equal(out[k], v, k);
});

test('x, y, z alone are variable names: икс, игрек, зет (the IT lexicon); in an acronym they are letters', { skip }, () => {
  const cases = { 'ключ x': 'ключ +икс', 'x=7': '+икс равно семь', 'row y': 'р+оу +игрек', 'Z': 'з+ет', 'XY': 'экс уай' };
  const { out } = translit(Object.keys(cases));
  for (const [k, v] of Object.entries(cases)) assert.equal(out[k], v, k);
});

test('numbers are read in Russian; leading zeros digit by digit', { skip }, () => {
  const cases = { '42': 'сорок два', '007': 'ноль ноль семь', '2025': 'две тысячи двадцать пять', '1000000': 'один миллион', '50%': 'пятьдесят процентов' };
  const { out } = translit(Object.keys(cases));
  for (const [k, v] of Object.entries(cases)) assert.equal(out[k], v, k);
});

test('Russian text is left as it is; only the Latin part changes', { skip }, () => {
  const { out } = translit(['Солнце светит, а BBC молчит', 'Кот B спит.', 'Просто русский текст, без латиницы.']);
  assert.equal(out['Солнце светит, а BBC молчит'], 'Солнце светит, а би би си молчит');
  assert.equal(out['Кот B спит.'], 'Кот би спит.');
  assert.equal(out['Просто русский текст, без латиницы.'], 'Просто русский текст, без латиницы.');
});

test('camelCase, snake_case, kebab-case and dotted names are split into words', { skip }, () => {
  const { out } = translit(['getHTMLPage', 'red_green-blue.v2', 'fooBar']);
  assert.match(out.getHTMLPage, /^гет эйч ти эм эл /);
  assert.match(out['red_green-blue.v2'], /^ред грин .+ ви два$/);
  assert.equal(out.fooBar, 'фу бар');
});

test('words outside the dictionary: letter rules with a stress heuristic', { skip }, () => {
  const { rules } = translit([], ['foobarization', 'zorkify', 'blorptic']);
  assert.equal(rules.foobarization, 'фубариз+ашн');   // before -tion
  assert.equal(rules.blorptic, 'бл+орптик');          // before -ic
  assert.equal(rules.zorkify, 'з+оркифи');            // first syllable
});

test('dictionary words get the CMUdict stress; one-syllable words get none', { skip }, () => {
  const words = ['computer', 'banana', 'guitar', 'umbrella', 'morning', 'cat'];
  const r = translit(words);
  if (!r.cmu) return; // cmudict not installed here: the rule fallback is covered above
  assert.deepEqual(r.out, { computer: 'комп+ютер', banana: 'бан+эна', guitar: 'гит+ар', umbrella: 'амбр+ела', morning: 'м+орнинг', cat: 'кэт' });
});

test('every output: no Latin letters or digits left, at most one stress mark per word, + only before a vowel', { skip }, () => {
  const texts = ['hello world from fooBar_v2 at x12 → {A, B, C}; sunny morning, 50%',
    'Кот B ловит red_ball и спит 30 минут', 'quick brown fox, ABC, getHTMLPage()'];
  const { out } = translit(texts);
  for (const t of texts) {
    const s = out[t];
    assert.ok(!/[A-Za-z0-9]/.test(s), s);
    for (const w of s.split(/[\s,.;:!?—-]+/)) assert.ok((w.match(/\+/g) || []).length <= 1, w);
    assert.ok(!/\+(?![аеёиоуыэюяАЕЁИОУЫЭЮЯ])/.test(s), s);
  }
});

test('English reading rules: lexicon words keep their real pronunciation (time -> тайм, not тиме)', { skip }, () => {
  const cases = { write: 'райт', intent: 'инт+ент', lease: 'лис', cleanup: 'кл+инап', future: 'ф+ючер', replica: 'р+еплика',
    primary: 'пр+аймери', partition: 'парт+ишн', recovery: 'рек+овери', scan: 'скэн', lock: 'лок', time: 'тайм', state: 'стэйт' };
  const r = translit(Object.keys(cases));
  if (!r.cmu) return;
  for (const [k, v] of Object.entries(cases)) assert.equal(r.out[k], v, k);
});

test('words the dictionaries lack whole: the larger lexicon, then a split into words and English endings', { skip }, () => {
  const words = ['timestamp', 'vacuumized', 'elapses', 'retries', 'upserted', 'writeIntent', 'leaseholders'];
  const r = translit(words, [], words);
  if (!r.cmu || !r.lex) return; // cmudict or misaki not installed here
  assert.equal(r.out.timestamp, 'т+аймстэмп');           // lexicon: t AY1 m s t AE2 m p
  assert.equal(r.how.vacuumized, 'split:vacuum+ized');
  assert.equal(r.out.vacuumized, 'в+экюмайзд');
  assert.equal(r.out.elapses, 'эл+эпсиз');              // after s: -es is said "из"
  assert.equal(r.how.retries, 'split:re+tries');
  assert.equal(r.out.retries, 'р+итрайз');              // the prefix is unstressed, the stem leads
  assert.equal(r.how.upserted, 'split:up+sert+ed');
  assert.match(r.out.upserted, /тед$/);                  // after t: -ed is a syllable, as in committed
  assert.equal(r.out.writeIntent, 'райт инт+ент');
  assert.match(r.how.leaseholders, /^(lexicon|split:leasehold(er)?\+(ers|s))$/);
});

test('short all-caps runs are spelled, a three-letter word the lexicon knows is read; ng before k is н', { skip }, () => {
  const r = translit(['RW', 'PD', 'RO', 'ERR', 'sync', 'thinking']);
  assert.equal(r.out.RW, 'ар дабл ю');
  assert.equal(r.out.PD, 'пи ди');
  assert.equal(r.out.RO, 'ар оу');
  if (!r.cmu) return;
  assert.equal(r.out.ERR, 'эр');
  assert.equal(r.out.sync, 'синк');
  assert.equal(r.out.thinking, 'с+инкинг');
});

test('the letter rules know the silent final e', { skip }, () => {
  const { rules } = translit([], ['zime', 'blate', 'frote']);
  assert.equal(rules.zime, 'займ');
  assert.equal(rules.blate, 'блэйт');
  assert.equal(rules.frote, 'фр+оут');
});

test('a homograph takes the variant nearest the other lexicon\'s default reading (read: рид, not ред)', { skip }, () => {
  const r = translit(['read', 'lead', 'intent', 'commit']);
  if (!r.cmu || !r.lex) return;
  assert.equal(r.out.read, 'рид');
  assert.equal(r.out.lead, 'лид');
  assert.equal(r.out.intent, 'инт+ент');
  assert.equal(r.out.commit, 'ком+ит');
});

test('the general IT lexicon (tools/it-lexicon.txt) comes before the dictionaries, any case', { skip }, () => {
  const r = translit(['id', 'ID', 'txId', 'json', 'stdout', 'mutex'], [], ['id', 'regex']);
  assert.equal(r.out.id, 'ай+ди');
  assert.equal(r.out.ID, 'ай+ди');
  assert.equal(r.out.txId, 'ти экс ай+ди');
  assert.equal(r.out.json, 'дж+ейсон');
  assert.equal(r.out.stdout, 'эс ти ди +аут');
  assert.equal(r.out.mutex, 'м+ьютекс');
  assert.equal(r.how.id, 'it-lexicon');
});
