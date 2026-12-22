// The diff of two texts by lines, as git's and IDEA's: what changed is whole lines, found by the lines that stay
// (patience: the lines met once on each side are the anchors, the gaps between them compared exactly), then each
// changed block refined by characters (the merge view's own diff, on that block only). The merge view's own diff
// is by characters over the whole file: past a few hundred changed characters it gives up and marks everything from
// the first change to the last as one block (a file with twenty small insertions: the rest of it all blue), and
// without that limit it takes seconds to minutes on a big file.

// [a0, a1, b0, b1]: lines a0..a1 of a became lines b0..b1 of b (ends exclusive)
export function lineDiff(a, b) {
  const out = [];
  walk(a, b, 0, a.length, 0, b.length, out);
  return out;
}

const EXACT = 1e6;        // the gap compared line by line when it has no anchors and is at most this many cells (as linediff.py)

function walk(a, b, a0, a1, b0, b1, out) {
  while (a0 < a1 && b0 < b1 && a[a0] === b[b0]) { a0++; b0++; }
  while (a1 > a0 && b1 > b0 && a[a1 - 1] === b[b1 - 1]) { a1--; b1--; }
  if (a0 === a1 && b0 === b1) return;
  if (a0 === a1 || b0 === b1) { out.push([a0, a1, b0, b1]); return; }
  const anchors = uniqueCommon(a, b, a0, a1, b0, b1);
  if (anchors.length) {
    let pa = a0, pb = b0;
    for (const [i, j] of anchors) { walk(a, b, pa, i, pb, j, out); pa = i + 1; pb = j + 1; }
    walk(a, b, pa, a1, pb, b1, out);
    return;
  }
  if ((a1 - a0) * (b1 - b0) <= EXACT) lcs(a, b, a0, a1, b0, b1, out);
  else out.push([a0, a1, b0, b1]);
}

// the lines met once on each side, in an order both keep (the longest such sequence)
function uniqueCommon(a, b, a0, a1, b0, b1) {
  const ca = new Map();
  for (let i = a0; i < a1; i++) { const e = ca.get(a[i]); if (e) e.n++; else ca.set(a[i], { n: 1, i, j: -1, m: 0 }); }
  for (let j = b0; j < b1; j++) { const e = ca.get(b[j]); if (e) { e.m++; e.j = j; } }
  const pairs = [];
  for (const e of ca.values()) if (e.n === 1 && e.m === 1) pairs.push([e.i, e.j]);
  if (!pairs.length) return pairs;
  pairs.sort((x, y) => x[0] - y[0]);
  // the longest increasing run of j (patience sorting)
  const tails = [], prev = new Array(pairs.length);
  for (let k = 0; k < pairs.length; k++) {
    const j = pairs[k][1];
    let lo = 0, hi = tails.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (pairs[tails[mid]][1] < j) lo = mid + 1; else hi = mid; }
    prev[k] = lo ? tails[lo - 1] : -1;
    tails[lo] = k;
  }
  const res = [];
  for (let k = tails[tails.length - 1]; k >= 0; k = prev[k]) res.push(pairs[k]);
  return res.reverse();
}

// a gap with no anchors, compared exactly (the longest common subsequence of its lines)
function lcs(a, b, a0, a1, b0, b1, out) {
  const n = a1 - a0, m = b1 - b0, w = m + 1;
  const len = new Uint32Array((n + 1) * w);
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      len[i * w + j] = a[a0 + i] === b[b0 + j] ? len[(i + 1) * w + j + 1] + 1 : Math.max(len[(i + 1) * w + j], len[i * w + j + 1]);
    }
  }
  let i = 0, j = 0, si = 0, sj = 0;
  const flush = () => { if (i > si || j > sj) out.push([a0 + si, a0 + i, b0 + sj, b0 + j]); };
  while (i < n && j < m) {
    if (a[a0 + i] === b[b0 + j]) { flush(); i++; j++; si = i; sj = j; }
    else if (len[(i + 1) * w + j] >= len[i * w + j + 1]) i++;
    else j++;
  }
  i = n; j = m;
  flush();
}

// the merge view's diff (DiffConfig.override): changes in characters, built from the line diff and refined inside
// each changed block by `charDiff` (the package's own, given the block alone)
export function makeDiff(Change, charDiff) {
  return (sa, sb) => {
    const a = sa.split('\n'), b = sb.split('\n');
    const offA = offsets(a), offB = offsets(b);
    const out = [];
    for (const [a0, a1, b0, b1] of lineDiff(a, b)) {
      // the block's text with the line breaks it takes: a block of whole lines, so the line before stays whole
      let fa = a0 < a.length ? offA[a0] : sa.length, fb = b0 < b.length ? offB[b0] : sb.length;
      if (a0 === a.length) fb--;       // lines added after a's last line (no line break after it): b's break is new
      if (b0 === b.length) fa--;
      const ta = a1 < a.length ? offA[a1] : sa.length, tb = b1 < b.length ? offB[b1] : sb.length;
      const ba = sa.slice(fa, ta), bb = sb.slice(fb, tb);
      if (ba.length + bb.length <= 20000) {
        for (const c of charDiff(ba, bb, { scanLimit: 500 })) out.push(new Change(fa + c.fromA, fa + c.toA, fb + c.fromB, fb + c.toB));
      } else out.push(new Change(fa, ta, fb, tb));
    }
    return out;
  };
}

function offsets(lines) {
  const o = new Array(lines.length);
  let p = 0;
  for (let i = 0; i < lines.length; i++) { o[i] = p; p += lines[i].length + 1; }
  return o;
}
