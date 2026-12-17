'use strict';
const test = require('node:test');
const assert = require('node:assert');
const { capture, relocate, shift } = require('../src/anchors');

const file = ['class A {', '  void f() {', '    int x = 1;', '    return;', '  }', '', '  void g() {', '    int x = 1;', '    return;', '  }', '}'];

test('stays where it was', () => {
  const a = capture(file, 7, 8);
  assert.deepStrictEqual(relocate(file, a).start, { line: 7 });
});

test('moves with lines inserted above, picks the occurrence with matching context', () => {
  const a = capture(file, 7, 8);                       // the snippet occurs twice (f and g); the anchor is in g
  const edited = ['// header', '// more', ...file];
  const r = relocate(edited, a);
  assert.strictEqual(r.start.line, 9);
  assert.strictEqual(r.how, 'exact');
});

test('second occurrence is chosen by context even when the first is closer', () => {
  const a = capture(file, 7, 8);
  const edited = file.slice(0, 6).concat(file.slice(6));
  edited.splice(5, 0, 'x', 'y', 'z');                  // shift g down by 3
  assert.strictEqual(relocate(edited, a).start.line, 10);
});

test('fuzzy when the discussed line itself changed a little', () => {
  const a = capture(file, 2, 2);
  const edited = file.slice();
  edited[2] = '    int x = 2;';
  const r = relocate(edited, a);
  assert.ok(r && r.fuzzy);
  assert.strictEqual(r.start.line, 2);
});

test('gone -> null', () => {
  const a = capture(['completely', 'different'], 0, 0);
  assert.strictEqual(relocate(file, a), null);
});

test('shift', () => {
  const r = { start: { line: 10 }, end: { line: 12 } };
  assert.deepStrictEqual(shift(r, 2, 2, 4), { start: { line: 13 }, end: { line: 15 }, dirty: false });
  assert.deepStrictEqual(shift(r, 20, 21, 0), { ...r, dirty: false });
  assert.strictEqual(shift(r, 11, 11, 2).dirty, true);
});
