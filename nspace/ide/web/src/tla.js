// TLA+ for CodeMirror (a stream mode): the spec, and PlusCal inside its (* --algorithm ... *) comment as code.
// Definitions (`Op(x) ==`, `f[x \in S] ==`) and module lines stand out; \* and (* *) are comments (nested).
const KEYWORDS = new Set(('MODULE EXTENDS CONSTANT CONSTANTS VARIABLE VARIABLES ASSUME ASSUMPTION AXIOM THEOREM LEMMA '
  + 'COROLLARY PROPOSITION LOCAL INSTANCE WITH LET IN IF THEN ELSE CASE OTHER CHOOSE EXCEPT DOMAIN SUBSET UNION ENABLED '
  + 'UNCHANGED RECURSIVE LAMBDA PROOF BY QED OBVIOUS OMITTED USE HIDE DEFINE DEF DEFS HAVE PICK SUFFICES TAKE WITNESS '
  + 'STATE ACTION TEMPORAL NEW ONLY PROVE SF_ WF_').split(' '));
const PCAL = new Set(('algorithm fair variables variable define macro procedure process begin end if then else elsif '
  + 'while do with either or await when skip goto call return print assert').split(' '));
const ATOMS = new Set(['TRUE', 'FALSE', 'BOOLEAN', 'STRING', 'self']);
const BUILTINS = new Set(('Nat Int Real Infinity Seq Len Head Tail Append SubSeq SelectSeq Cardinality IsFiniteSet '
  + 'Print PrintT Assert ToString JavaTime TLCGet TLCSet Permutations SortSeq RandomElement Any TLCEval').split(' '));
const DEF = /^[A-Za-z_][\w]*(?=\s*(\([^)]*\)|\[[^\]]*\])?\s*==(?!=))/;

function code(stream, state) {
  if (stream.match('\\*')) { stream.skipToEnd(); return 'comment'; }
  if (stream.match('(*')) { state.depth++; return comment(stream, state); }
  if (stream.sol() && stream.match(/^\s*-{4,}.*MODULE.*$/)) return 'meta';
  if (stream.sol() && stream.match(/^\s*(-{4,}|={4,})\s*$/)) return 'meta';
  if (stream.eatSpace()) return null;
  if (stream.match(/^"(?:[^"\\]|\\.)*"?/)) return 'string';
  if (stream.match(/^\\[bohBOH][0-9a-fA-F]+/) || stream.match(/^\d+(\.\d+)?/)) return 'number';
  if (stream.match(/^\\(A|E|AA|EE)\b/)) return 'keyword';
  if (stream.match(/^\\[A-Za-z]+/) || stream.match(/^(\/\\|\\\/|\|->|->|<-|<=>|=>|==|=<|>=|<<|>>|\[\]|<>|~>|-\+->|:=|\|\||[=#~'<>+\-*\/^&|.%@:])/)) return 'operator';
  if (state.pcal && /(^|[;{}])\s*$/.test(stream.string.slice(0, stream.pos))) {
    if (stream.match(/^\s*[A-Za-z_]\w*:(?!=)/)) return 'tag';          // a PlusCal label
  }
  const sol = stream.sol() || /^\s*((LOCAL|THEOREM|LEMMA|COROLLARY|PROPOSITION|AXIOM|ASSUME|ASSUMPTION)\s+)?$/.test(stream.string.slice(0, stream.pos));
  if (sol && stream.match(DEF)) return 'def';
  if (stream.match(/^[A-Za-z_][\w]*/)) {
    const w = stream.current();
    if (KEYWORDS.has(w) || /^(WF|SF)_/.test(w)) return 'keyword';
    if (ATOMS.has(w)) return 'atom';
    if (state.pcal && PCAL.has(w)) {
      if (w === 'end') state.ending = true;
      else if (w === 'algorithm' && state.ending) { state.pcal = false; state.ending = false; }
      return 'keyword';
    }
    state.ending = false;
    if (BUILTINS.has(w)) return 'builtin';
    return 'variable';
  }
  if (stream.match(/^[()[\]{},;]/)) return 'bracket';
  stream.next();
  return null;
}

function comment(stream, state) {
  while (!stream.eol()) {
    if (stream.match(/^\s*--(fair\s+)?algorithm\b/, false)) {     // PlusCal: code from here to `end algorithm`
      if (stream.pos === stream.start) { stream.match(/^\s*--(fair\s+)?algorithm/); state.pcal = true; return 'keyword'; }
      return 'comment';
    }
    if (stream.match('(*')) state.depth++;
    else if (stream.match('*)')) { if (--state.depth <= 0) { state.depth = 0; return 'comment'; } }
    else stream.next();
  }
  return 'comment';
}

export const tlaplus = {
  name: 'tlaplus',
  startState: () => ({ depth: 0, pcal: false, ending: false }),
  copyState: (s) => ({ ...s }),
  token(stream, state) {
    if (state.depth > 0 && !state.pcal) return comment(stream, state);
    if (state.depth > 0 && state.pcal && stream.match('*)')) { state.depth--; state.pcal = false; return 'comment'; }
    return code(stream, state);
  },
  languageData: { commentTokens: { line: '\\*', block: { open: '(*', close: '*)' } }, wordChars: '_' },
};
