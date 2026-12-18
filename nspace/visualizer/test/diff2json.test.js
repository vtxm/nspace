'use strict';
// tools/diff2json.js: scopes of a diff, with constructors and method names that are also Object's own (constructor,
// toString, valueOf) -- a plain {} keyed by those names used to crash --list
const test = require('node:test');
const assert = require('node:assert');
const { execFileSync } = require('child_process');
const path = require('path');
const { parse, hunksOf, declOf } = require('../tools/diff2json.js');

const DIFF = `diff --git a/src/Bar.java b/src/Bar.java
--- a/src/Bar.java
+++ b/src/Bar.java
@@ -1,22 +1,22 @@ public class Bar<T> {
 public class Bar<T> {
     @Inject
     public Bar(Map<String, List<T>> m,
-               int a) {
+               int a, int b) {
         this(m);
     }
     Bar() { super(); }
-    private <K> Bar(K k) {}
+    private <K> Bar(K k) { x = 1; }
     static {
-        X = 1;
+        X = 2;
     }
     record P(int a) {
         P {
-            if (a < 0) throw new IllegalArgumentException();
+            if (a < 0) throw new IAE();
         }
     }
     enum E { A(1); E(int v) {
-      this.v = v; }
+      this.v = v + 1; }
     }
 }
diff --git a/src/Baz.ts b/src/Baz.ts
--- a/src/Baz.ts
+++ b/src/Baz.ts
@@ -1,10 +1,10 @@
 class Baz {
   public constructor(a: number) {
-    this.a = a;
+    this.a = a + 1;
   }
   toString(): string {
-    return 'a';
+    return 'b';
   }
   valueOf() {
-    return 1;
+    return 2;
   }
`;

test('diff2json --list: constructors and methods named like Object\'s own do not crash it', () => {
  const out = execFileSync(process.execPath, [path.join(__dirname, '..', 'tools', 'diff2json.js'), '-', '--list'], { input: DIFF, encoding: 'utf8' });
  for (const s of ['Bar.java :: Bar', 'Bar.java :: P', 'Bar.java :: E', 'Baz.ts :: constructor', 'Baz.ts :: toString', 'Baz.ts :: valueOf']) assert.ok(out.includes(s), `${s} in\n${out}`);
});

test('diff2json: declarations of constructors and methods', () => {
  assert.deepEqual(declOf('    public Bar(Map<String, List<T>> m,'), { kind: 'method', name: 'Bar' });
  assert.deepEqual(declOf('  constructor(private a: number) {'), { kind: 'method', name: 'constructor' });
  assert.deepEqual(declOf('  async load(id) {'), { kind: 'method', name: 'load' });
  assert.equal(declOf('    run(() -> {'), null);
  assert.equal(declOf('    if (a < 0) {'), null);
  assert.equal(declOf('    foo(a, b);'), null);
  const hs = parse(DIFF).flatMap((f) => hunksOf(f, 3));
  assert.ok(hs.every((h) => Object.values(h.byScope).every((v) => Array.isArray(v))));
});
