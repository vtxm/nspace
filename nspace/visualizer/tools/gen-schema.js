// Generates schema/execviz.schema.json (JSON Schema 2020-12) from the vocabulary in src/dsl.js.
// Usage: node tools/gen-schema.js            (write)
//        node tools/gen-schema.js --check    (exit 1 if the file is out of date)
const fs = require('fs');
const path = require('path');
const dsl = require('../src/dsl.js');

const ID = { type: 'string', pattern: '^[A-Za-z][A-Za-z0-9_\\-]*$', description: 'scenario-local identifier' };
const REF = { $ref: '#/$defs/id' };
const text = (d) => ({ type: 'string', minLength: 1, description: d });
const attrs = { type: 'object', description: 'free key/value badges (term, timestamp, timeout...)', additionalProperties: { type: ['string', 'number', 'boolean'] } };

const FIELD_SCHEMA = {
  id: REF, at: REF, to: REF, from: REF, by: REF, on: REF, lock: REF,
  type: { type: 'string' },
  name: text('display name'),
  state: { type: 'string', description: 'free text state of an object; actors use actorState' },
  attrs,
  tone: { enum: dsl.TONES, description: 'override of the colour derived from state: neutral (blue-grey), ok (cyan: healthy, holding), good (green: done, committed), progress (yellow: under way), warn (orange: waiting, suspect), bad (red: failed, lost)' },
  volatile: { type: 'boolean', description: 'lost when its node crashes, stops or restarts' },
  text: text('explanation'),
  label: text('label'),
  kind: { enum: ['request', 'response', 'event'] },
  arrive: { type: 'boolean', description: 'false: message stays in flight until deliver/drop' },
  mode: text('lock mode'),
  keep: { type: 'array', items: REF, description: 'children that survive a wipe' },
  jump: { type: 'string', description: 'clock jump, e.g. "-5s"' },
  lost: { type: 'boolean', description: 'destroyed as a data loss (drawn red)' },
  ev: { type: 'string', minLength: 1, description: 'names this op as an event of the execution graph, for claims and "after"' },
  after: { oneOf: [{ type: 'string' }, { type: 'array', items: { type: 'string' }, minItems: 1 }], description: 'happens-before edges from earlier named events to this one (a future continuation, a callback, a barrier)' }
};

function opSchema(name, spec) {
  const props = { op: { const: name } };
  for (const k of [...spec.req, ...spec.opt]) props[k] = FIELD_SCHEMA[k] || { type: 'string' };
  if (name === 'create') props.type = { $ref: '#/$defs/objectType' };
  if (name === 'link' || name === 'unlink') props.type = { $ref: '#/$defs/relationType' };
  if (name === 'set' || name === 'complete' || name === 'fail' || name === 'timeout' || name === 'move') props.state = { type: 'string' };
  if (name === 'violation' || name === 'success') props.at = { oneOf: [REF, { type: 'array', items: REF, minItems: 1 }] };
  if (name === 'unlink') props.id = { type: 'string' };
  if (name === 'deliver' || name === 'drop' || name === 'send') props.id = { type: 'string' };
  if (name === 'request') props.id = { type: 'string', minLength: 1, description: 'the request\'s id; its response names it in "re"' };
  if (name === 'response') { props.re = { type: 'string', minLength: 1, description: 'the id of the request this answers' }; props.id = { type: 'string' }; }
  return { type: 'object', required: ['op', ...spec.req], properties: props, additionalProperties: false };
}

const schema = {
  $schema: 'https://json-schema.org/draft/2020-12/schema',
  $id: 'execviz.schema.json',
  title: 'execviz scenario (' + dsl.VERSION + ')',
  description: 'Execution scenario of a distributed system: a bug (kind "bug", must contain a violation) or a normal run (kind "normal", must contain a success) or a proof (kind "proof": a correct design with happens-before claims checked by the compiler). Only types are fixed here; names live in scenarios. Generated from src/dsl.js; do not edit by hand.',
  type: 'object',
  required: ['dsl', 'kind', 'title', 'actors', 'steps'],
  additionalProperties: false,
  properties: {
    dsl: { const: dsl.VERSION },
    id: text('ticket or scenario id'),
    kind: { enum: dsl.KINDS.concat('diff'), description: 'diff: a change: the baseline is the code before it, the alternative "after" the code after it (each run with its own kind); bug: shows where it breaks, needs at least one "violation" op; normal: a run that works, needs at least one "success" op and no violation; proof: a correct design, needs "claims" that all hold and no violation' },
    title: text('one-line title'),
    summary: text('optional summary'),
    initial: text('initial conditions in prose'),
    intro: { type: 'object', description: 'what the intro says about each top-level actor before step 1 (actor id -> phrase; "" leaves the actor out). Default: the actor\'s part of `initial` ("A — ..."), else a phrase from its type and contents', additionalProperties: { type: 'string' } },
    pronounce: { type: 'object', description: 'voice-over only: how to say a word that the automatic transliteration gets wrong, e.g. {"queue": "кью"}', additionalProperties: { type: 'string', minLength: 1 } },
    invariants: { type: 'array', items: { type: 'object', required: ['id', 'text'], additionalProperties: false, properties: { id: REF, text: text('invariant') } } },
    claims: {
      type: 'array',
      description: 'happens-before facts checked on the execution graph (lanes = actors; edges: program order, send -> receipt, release -> acquire, completion -> wake, "after")',
      items: {
        type: 'object', required: ['text'], additionalProperties: false,
        properties: {
          id: { type: 'string' }, text: text('the claim in words'),
          before: { type: 'array', items: { type: 'string' }, minItems: 2, maxItems: 2, description: '[a, b]: event a happens before event b' },
          concurrent: { type: 'array', items: { type: 'string' }, minItems: 2, maxItems: 2, description: '[a, b]: nothing orders a and b' },
          expect: { enum: ['holds', 'fails'], description: 'fails: a bug breaks this claim (default holds)' }
        }
      }
    },
    actors: { type: 'array', minItems: 1, items: { $ref: '#/$defs/actor' } },
    objects: { type: 'array', items: { $ref: '#/$defs/object' } },
    links: { type: 'array', items: { $ref: '#/$defs/link' } },
    steps: { type: 'array', items: { oneOf: [{ $ref: '#/$defs/step' }, { $ref: '#/$defs/row' }] }, description: 'the run; with alternatives: rows, each a step common to all runs or {"baseline": step | null, "<alternative id>": step | null} (a run without its key has the baseline\'s step; null: the run has no such step)' },
    baseline: {
      type: 'object', additionalProperties: false, description: 'with alternatives: the baseline run (a bug: what the code does now; normal / proof: the main design; diff: before the change)',
      properties: { name: text('chip name, e.g. "master"'), kind: { enum: dsl.DIFF_KINDS, description: 'diff only (else the scenario\'s kind)' }, title: text('optional title of this run'), claims: null }
    },
    alternatives: { type: 'array', minItems: 1, maxItems: 2, items: { $ref: '#/$defs/alternative' }, description: 'up to two other runs of the same story: a fix of a bug, a design variant, the code after a change (diff: id "after")' },
    narration: {
      type: 'object', additionalProperties: false, description: 'how the alternatives are told by default: with blocks inline (after the baseline\'s steps from..to, the intro, the alternative\'s from..to, the outro, back to the baseline); without it sequential (the whole baseline, then each alternative from step 1). The player\'s user may pick the other mode',
      properties: { mode: { enum: ['inline', 'sequential'], description: 'optional: default inline with blocks, else sequential' }, blocks: { type: 'array', items: { $ref: '#/$defs/narrationBlock' } } }
    },
    source: {
      type: 'object', additionalProperties: false, required: ['mode'],
      description: 'diff only: where the code comes from (resolved by tools/diffsrc.js): worktree (repo: everything not committed), staged (repo: what is about to be committed), commit (repo, commit), commits (repo, base, head: two commits as they are), branches (repo, base, head: what head adds, from their merge base), patch (repo, patch, base), files (root + patch), pr (repo + pr, or github + pr)',
      properties: { mode: { enum: ['worktree', 'staged', 'commit', 'commits', 'branches', 'patch', 'files', 'pr'] }, commit: text('commit: the commit'), root: text('files: the folder with the files before the change'), patch: text('files: the unified diff'), repo: text('git repository folder'), base: text('commits: base revision'), head: text('commits: head revision'), pr: { type: ['integer', 'string'], description: 'pull request number' }, remote: text('pr: git remote (origin)'), into: text('pr: target branch (main)'), github: text('pr without a clone: owner/repo'), dir: text('pr without a clone: where to keep the download'), files: { type: 'array', items: { type: 'string' }, description: 'files to show (default: the ones the steps point at)' }, title: text('the change, e.g. the commit title') }
    },
    runs: {
      type: 'object', additionalProperties: false, required: ['now', 'after'], description: 'diff only, the old form of "baseline" / "alternatives": the kind of each run',
      properties: { now: { $ref: '#/$defs/branch' }, after: { $ref: '#/$defs/branch' } }
    }
  },
  $defs: {
    id: ID,
    actorType: { enum: Object.keys(dsl.ACTOR_TYPES), description: Object.entries(dsl.ACTOR_TYPES).map(([k, v]) => `${k}: ${v}`).join('; ') },
    objectType: { enum: Object.keys(dsl.OBJECT_TYPES), description: Object.entries(dsl.OBJECT_TYPES).map(([k, v]) => `${k}: ${v}`).join('; ') },
    relationType: { enum: Object.keys(dsl.RELATION_TYPES), description: Object.entries(dsl.RELATION_TYPES).map(([k, v]) => `${k}: ${v}`).join('; ') },
    actorState: { enum: dsl.ACTOR_STATES },
    actor: {
      type: 'object', required: ['id', 'type'], additionalProperties: false,
      properties: { id: REF, type: { $ref: '#/$defs/actorType' }, name: text('display name'), in: { $ref: '#/$defs/id', description: 'parent actor' }, state: { $ref: '#/$defs/actorState' }, attrs }
    },
    object: {
      type: 'object', required: ['id', 'type', 'at'], additionalProperties: false,
      properties: { id: REF, type: { $ref: '#/$defs/objectType' }, name: text('display name'), at: { $ref: '#/$defs/id', description: 'owner: actor or object' }, state: { type: 'string' }, attrs, volatile: FIELD_SCHEMA.volatile, tone: FIELD_SCHEMA.tone }
    },
    link: {
      type: 'object', required: ['type', 'from', 'to'], additionalProperties: false,
      properties: { id: { type: 'string' }, type: { $ref: '#/$defs/relationType' }, from: REF, to: REF, label: text('label') }
    },
    step: {
      type: 'object', required: ['text', 'ops'], additionalProperties: false,
      properties: { at: { type: 'string', description: 'moment label: t1, t2...' }, text: text('what happens'), result: { type: 'boolean', description: 'the final, observed result' }, code: { type: 'array', items: { oneOf: [{ type: 'string', description: '"File.java:120-140" or "File.java@after:120-140"' }, { type: 'object', required: ['file'], additionalProperties: false, properties: { file: text('changed file: its path or the end of it'), side: { enum: ['before', 'after', 'now'] }, lines: { oneOf: [{ type: 'integer' }, { type: 'array', items: { type: 'integer' }, minItems: 2, maxItems: 2 }] } } }] }, description: 'diff: the code this step runs: lines of a changed file, before (now) or after the change' }, transition: { type: 'object', required: ['line', 'text'], additionalProperties: false, description: 'diff: the call on this step\'s code that leads to the next step; lit at the end of the step before the code view moves on', properties: { line: { type: 'integer', minimum: 1, description: 'line number on the side of this step' }, text: text('the call as written on that line, e.g. resolveTxState'), file: text('default: the file of the step\'s first code reference') } }, ops: { type: 'array', items: { $ref: '#/$defs/op' } } }
    },
    branch: {
      type: 'object', required: ['kind'], additionalProperties: false, description: 'diff only: one run (now or after the change)',
      properties: { kind: { enum: dsl.DIFF_KINDS }, title: text('e.g. "with the fix"'), claims: null }
    },
    row: {
      type: 'object', description: 'with alternatives: a step with a variant per run, keyed "baseline" or an alternative\'s id ("now": the old name of "baseline"); null: that run has no such step',
      additionalProperties: { oneOf: [{ $ref: '#/$defs/step' }, { type: 'null' }] }
    },
    alternative: {
      type: 'object', required: ['id', 'name'], additionalProperties: false, description: 'another run of the same story',
      properties: {
        id: { type: 'string', pattern: '^[A-Za-z][A-Za-z0-9_-]{0,23}$', description: 'the key of its variants in the steps; a diff\'s is "after"' },
        name: text('chip name, e.g. "fix: lock" or "after the PR"'), kind: { enum: dsl.DIFF_KINDS, description: 'default: normal for a bug\'s alternative, else the baseline\'s kind' },
        title: text('optional title of this run'), claims: null,
        actors: { type: 'array', items: { $ref: '#/$defs/actor' }, description: 'actors only this run has' },
        objects: { type: 'array', items: { $ref: '#/$defs/object' }, description: 'objects only this run has' },
        links: { type: 'array', items: { $ref: '#/$defs/link' }, description: 'links only this run has' },
        without: { type: 'array', items: { type: 'string' }, description: 'ids of declared actors / objects / links this run does not have' }
      }
    },
    narrationBlock: {
      type: 'object', required: ['alternative', 'from', 'to'], additionalProperties: false, description: 'inline: after the baseline\'s steps from..to, the alternative\'s steps from..to between the intro and the outro',
      properties: { alternative: text('the alternative\'s id'), from: { type: 'integer', minimum: 1, description: 'first step (1-based, as in "steps")' }, to: { type: 'integer', minimum: 1, description: 'last step' }, intro: text('the phrase before it, spoken'), outro: text('the phrase after it, spoken') }
    },
    op: { oneOf: Object.entries(dsl.OPS).map(([name, spec]) => ({ $ref: '#/$defs/op_' + name })) }
  }
};
for (const [name, spec] of Object.entries(dsl.OPS)) schema.$defs['op_' + name] = opSchema(name, spec);

// a diff's runs take the same claims as a scenario
schema.$defs.branch.properties.claims = schema.properties.claims;
schema.properties.baseline.properties.claims = schema.properties.claims;
schema.$defs.alternative.properties.claims = schema.properties.claims;
const out = path.join(__dirname, '..', 'schema', 'execviz.schema.json');
const body = JSON.stringify(schema, null, 2) + '\n';
if (process.argv.includes('--check')) {
  const cur = fs.existsSync(out) ? fs.readFileSync(out, 'utf8') : '';
  if (cur !== body) { console.error('schema is out of date: run node tools/gen-schema.js'); process.exit(1); }
  console.log('schema is up to date');
} else {
  fs.mkdirSync(path.dirname(out), { recursive: true });
  fs.writeFileSync(out, body);
  console.log('wrote', out);
}
module.exports = { schema };
