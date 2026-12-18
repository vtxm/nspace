// Minimal JSON Schema (2020-12 subset) validator used by the tests: $ref to
// local $defs, type, enum, const, required, properties, additionalProperties,
// items, minItems, minLength, pattern, oneOf. Enough for execviz.schema.json.
function validate(schema, data, root = schema, path = '$') {
  const errs = [];
  const typeOf = (v) => (Array.isArray(v) ? 'array' : v === null ? 'null' : typeof v === 'number' ? 'number' : typeof v);
  if (schema.$ref) {
    const name = schema.$ref.replace('#/$defs/', '');
    if (!root.$defs[name]) return [`${path}: unresolved $ref ${schema.$ref}`];
    errs.push(...validate(root.$defs[name], data, root, path));
  }
  if (schema.type) {
    const types = Array.isArray(schema.type) ? schema.type : [schema.type];
    if (!types.includes(typeOf(data)) && !(types.includes('integer') && Number.isInteger(data))) return errs.concat(`${path}: expected ${types.join('|')}, got ${typeOf(data)}`);
  }
  if ('const' in schema && data !== schema.const) errs.push(`${path}: must be ${JSON.stringify(schema.const)}`);
  if (schema.enum && !schema.enum.includes(data)) errs.push(`${path}: ${JSON.stringify(data)} not in [${schema.enum.join(', ')}]`);
  if (typeof data === 'string') {
    if (schema.minLength && data.length < schema.minLength) errs.push(`${path}: too short`);
    if (schema.pattern && !new RegExp(schema.pattern).test(data)) errs.push(`${path}: does not match ${schema.pattern}`);
  }
  if (Array.isArray(data)) {
    if (schema.minItems && data.length < schema.minItems) errs.push(`${path}: needs at least ${schema.minItems} items`);
    if (schema.items) data.forEach((v, i) => errs.push(...validate(schema.items, v, root, `${path}[${i}]`)));
  }
  if (typeOf(data) === 'object') {
    for (const r of schema.required || []) if (!(r in data)) errs.push(`${path}: missing "${r}"`);
    const props = schema.properties || {};
    for (const [k, v] of Object.entries(data)) {
      if (props[k]) errs.push(...validate(props[k], v, root, `${path}.${k}`));
      else if (schema.additionalProperties === false) errs.push(`${path}: unknown field "${k}"`);
      else if (typeof schema.additionalProperties === 'object') errs.push(...validate(schema.additionalProperties, v, root, `${path}.${k}`));
    }
  }
  if (schema.oneOf) {
    const results = schema.oneOf.map((s) => validate(s, data, root, path));
    const ok = results.filter((r) => r.length === 0).length;
    if (ok !== 1) {
      // report the closest branch to keep messages readable
      const best = results.slice().sort((a, b) => a.length - b.length)[0];
      errs.push(ok === 0 ? `${path}: matches no allowed variant (${best[0] || ''})` : `${path}: matches ${ok} variants`);
    }
  }
  return errs;
}
module.exports = { validate };
