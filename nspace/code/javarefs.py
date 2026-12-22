"""Java references, our own index (as IDEA's): what each file declares and what each name in its code refers to, read
from the syntax tree - code only, never comments, strings or other files - and resolved at query time across the
project (types through imports, the package and nesting; members through the receiver's type and its bases).

extract(path, text) -> {"ctx": {"pkg", "imports"}, "types": [...], "refs": {name: [[line, col, kind, argc, recv, ci]]}}

A type of the file: {"k": "Outer.Inner" | "Outer$1", "o": outer index or -1, "kind", "b": [base texts],
"line", "col", "f": {field: [desc, line, col]}, "m": {method: [[argc, varargs, desc, line, col]]}}; constructors are
the methods "<init>".

A reference: kind "call" | "read" | "write" | "type" | "new" | "mref" | "import" | "case"; argc: arguments of a call
(-1: any - a method reference); recv: the descriptor of what the name is looked up in; ci: the class it is in.

Descriptors, what a type is made of, resolved at query time - kept once per file in its table "d" (refs, fields,
methods and other descriptors name them by their index there: a chain of calls is not written again in each):
  ["T", text]          a type as written ("Map.Entry", "a.b.C", "int[]")
  ["#", name]          a primitive ("int", "boolean") or an array of them ("int[]"): no members of ours
  ["?"]                not known (an untyped lambda parameter, a type variable)
  ["S"], ["P"]         this / super of the reference's class
  ["U"]                an unqualified name: the class, its outer classes, their bases, static imports
  ["N", name]          a name not local: a field seen from the class, else a type, else a package
  ["F", d, name]       the type of a field of d;  ["R", d, name, argc]  the return type of a method of d
  ["E", d]             the element of an array d
"""
from __future__ import annotations

VERSION = 1

PRIM = {"integral_type", "floating_point_type", "boolean_type", "void_type"}
DECLS = {"class_declaration": "class", "interface_declaration": "interface", "enum_declaration": "enum",
         "record_declaration": "record", "annotation_type_declaration": "annotation"}
COMMENTS = {"line_comment", "block_comment"}
SCOPES = {"block", "switch_block", "constructor_body", "for_statement", "switch_block_statement_group",
          "switch_rule", "catch_clause", "try_with_resources_statement"}
SKIP = {"string_literal", "text_block", "character_literal", "line_comment", "block_comment", "decimal_integer_literal",
        "hex_integer_literal", "octal_integer_literal", "binary_integer_literal", "decimal_floating_point_literal",
        "hex_floating_point_literal", "true", "false", "null_literal", "modifiers_keywords"}
MAX_DEPTH = 40


def _strip(text: str) -> str:
    """A type's text without generics, annotations and spaces: "Map.Entry<K, V>[]" -> "Map.Entry[]"."""
    out, depth, i = [], 0, 0
    while i < len(text):
        ch = text[i]
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
        elif ch == "@" and depth == 0:                     # an annotation: @Foo or @Foo(...)
            i += 1
            while i < len(text) and (text[i].isalnum() or text[i] in "_$."):
                i += 1
            if i < len(text) and text[i] == "(":
                d = 0
                while i < len(text):
                    d += text[i] == "("
                    d -= text[i] == ")"
                    i += 1
                    if d == 0:
                        break
            continue
        elif depth == 0 and not ch.isspace():
            out.append(ch)
        i += 1
    return "".join(out)


class _Scope:
    __slots__ = ("parent", "vars", "tvars")

    def __init__(self, parent=None, tvars=None):
        self.parent = parent
        self.vars: dict[str, list] = {}
        self.tvars: set[str] = tvars if tvars is not None else (parent.tvars if parent else set())

    def get(self, name):
        s = self
        while s is not None:
            if name in s.vars:
                return s.vars[name]
            s = s.parent
        return None


class _Extractor:
    def __init__(self, data: bytes):
        self.data = data
        self.lines = data.split(b"\n")
        self.pkg = ""
        self.imports: list[list] = []          # [path, static, wildcard]
        self.types: list[dict] = []
        self.refs: dict[str, list] = {}
        self.anon = 0
        self.lam: dict[int, list] = {}         # a lambda passed to a call -> [receiver, method, argument, arguments]
        self.dt: list = []                      # the descriptors' table
        self._dk: dict = {}                    # a descriptor's content -> its index
        self._did: dict[int, tuple] = {}       # id(a descriptor list) -> (it, its index): one conversion each
        self._tm: dict = {}                    # (node, scope) -> its type: each expression's type found once
        self._ls: dict[int, _Scope] = {}       # a lambda's scope, by its node

    def intern(self, d) -> int:
        """A descriptor (nested lists) -> its index in the file's table; its parts that are descriptors too."""
        hit = self._did.get(id(d))
        if hit is not None and hit[0] is d:
            return hit[1]
        k = d[0]
        if k in ("F", "E", "L"):
            row = [k, self.intern(d[1]), *d[2:]]
        elif k == "R":
            row = [k, self.intern(d[1]), d[2], d[3], *[self.intern(x) for x in d[4:]]]
        elif k == "G":
            row = [k, d[1], [self.intern(x) for x in d[2]]]
        else:
            row = list(d)
        key = repr(row)
        i = self._dk.get(key)
        if i is None:
            i = self._dk[key] = len(self.dt)
            self.dt.append(row)
        self._did[id(d)] = (d, i)
        return i

    # ---------------------------------------------------------------- helpers
    def text(self, n) -> str:
        return self.data[n.start_byte:n.end_byte].decode("utf-8", "replace")

    def pos(self, n) -> tuple[int, int]:
        r, c = n.start_point
        line = self.lines[r] if r < len(self.lines) else b""
        if c and not line[:c].isascii():
            s = line[:c].decode("utf-8", "replace")
            c = sum(2 if ord(x) > 0xFFFF else 1 for x in s)
        return r + 1, c + 1

    def ref(self, name_node, kind, recv, ci, argc=0, name=None, args=None):
        line, col = self.pos(name_node)
        r = [line, col, kind, argc, self.intern(recv), ci]
        if args:
            r.append([self.intern(a) for a in args])
        self.refs.setdefault(name or self.text(name_node), []).append(r)

    def lambdas(self, args, recv, method):
        real = [a for a in args.named_children if a.type not in COMMENTS]
        for i, a in enumerate(real):
            if a.type == "lambda_expression":
                self.lam[a.start_byte] = [recv, method, i, len(real)]

    def args(self, args, scope) -> list:
        """The types of a call's arguments (descriptors): overloads of the same arity are told apart by them."""
        return [] if args is None else [self.type_of(a, scope) for a in args.named_children if a.type not in COMMENTS]

    def tdesc(self, node, scope) -> list:
        if node is None:
            return ["?"]
        if node.type in PRIM:
            return ["#", self.text(node)]
        t = _strip(self.text(node))
        if not t or t == "var":
            return ["?"]
        if t.endswith("[]"):
            return ["#", t] if t.rstrip("[]") in ("int", "long", "short", "byte", "char", "boolean", "double", "float") \
                else ["T", t]
        if t.split(".", 1)[0] in scope.tvars:
            return ["?"]
        if node.type == "generic_type":                  # List<X>: its arguments kept (the elements, the values)
            args = next((c for c in node.named_children if c.type == "type_arguments"), None)
            ds = [self.targ(a, scope) for a in args.named_children if a.type not in COMMENTS] if args is not None else []
            if ds and any(d[0] != "?" for d in ds):
                return ["G", t, ds]
        return ["T", t]

    def targ(self, a, scope) -> list:
        """A type argument: `? extends X` -> X, `?` -> not known."""
        if a.type == "wildcard":
            b = [c for c in a.named_children if c.type not in COMMENTS and c.type not in ("annotation", "marker_annotation")]
            sup = any(c.type == "super" for c in a.children)
            return self.tdesc(b[-1], scope) if b and not sup else ["?"]
        return self.tdesc(a, scope)

    def lambda_scope(self, n, scope, at) -> _Scope:
        """A lambda's parameters: typed, or from what it is passed to (at: [receiver, method, argument, arguments])."""
        hit = self._ls.get(n.id)
        if hit is not None:
            return hit
        ls = self._ls[n.id] = _Scope(scope)
        ps = n.child_by_field_name("parameters")
        if ps is None:
            return ls
        if ps.type == "identifier":
            ls.vars[self.text(ps)] = ["L", *at, 0] if at else ["?"]
            return ls
        for j, p in enumerate(x for x in ps.named_children if x.type not in COMMENTS):
            if p.type == "identifier":
                ls.vars[self.text(p)] = ["L", *at, j] if at else ["?"]
            elif p.type == "formal_parameter":
                pn, pt = p.child_by_field_name("name"), p.child_by_field_name("type")
                if pn is not None:
                    ls.vars[self.text(pn)] = self.tdesc(pt, scope)
        return ls

    def lambda_body(self, n, scope, at, depth=0) -> list:
        """The type of what a lambda returns, when its body is an expression."""
        body = n.child_by_field_name("body")
        if body is None or body.type == "block":
            return ["?"]
        return self.type_of(body, self.lambda_scope(n, scope, at), depth + 1)

    @staticmethod
    def argc(args) -> int:
        return 0 if args is None else sum(1 for a in args.named_children if a.type not in COMMENTS)

    def type_of(self, n, scope, depth=0) -> list:
        if n is None or depth > MAX_DEPTH:
            return ["?"]
        key = (n.id, id(scope))
        hit = self._tm.get(key)
        if hit is None:
            hit = self._tm[key] = self._type_of(n, scope, depth)
        return hit

    def _type_of(self, n, scope, depth) -> list:
        t = n.type
        if t == "identifier":
            v = scope.get(self.text(n))
            return v if v is not None else ["N", self.text(n)]
        if t == "this":
            return ["S"]
        if t == "super":
            return ["P"]
        if t == "field_access":
            obj = n.child_by_field_name("object")
            return ["F", self.type_of(obj, scope, depth + 1), self.text(n.child_by_field_name("field"))]
        if t == "method_invocation":
            obj = n.child_by_field_name("object")
            recv = self.type_of(obj, scope, depth + 1) if obj is not None else ["U"]
            name = self.text(n.child_by_field_name("name"))
            args = n.child_by_field_name("arguments")
            real = [a for a in args.named_children if a.type not in COMMENTS] if args is not None else []
            d = ["R", recv, name, len(real)]
            a0 = self.type_of(real[0], scope, depth + 1) if real and real[0].type != "lambda_expression" else ["?"]
            lam = next(((i, a) for i, a in enumerate(real) if a.type == "lambda_expression"), None)
            lb = self.lambda_body(lam[1], scope, [recv, name, lam[0], len(real)], depth + 1) if lam else ["?"]
            if lb[0] != "?":
                d += [a0, lb]
            elif a0[0] != "?":
                d.append(a0)
            return d
        if t == "object_creation_expression":
            return self.tdesc(n.child_by_field_name("type"), scope)
        if t == "cast_expression":
            return self.tdesc(n.child_by_field_name("type"), scope)
        if t == "parenthesized_expression":
            inner = next((c for c in n.named_children if c.type not in COMMENTS), None)
            return self.type_of(inner, scope, depth + 1)
        if t == "array_access":
            return ["E", self.type_of(n.child_by_field_name("array"), scope, depth + 1)]
        if t == "ternary_expression":
            return self.type_of(n.child_by_field_name("consequence"), scope, depth + 1)
        if t == "assignment_expression":
            return self.type_of(n.child_by_field_name("left"), scope, depth + 1)
        if t in ("string_literal", "text_block"):
            return ["T", "String"]
        if t == "class_literal":
            return ["T", "Class"]
        if t in ("decimal_integer_literal", "hex_integer_literal", "octal_integer_literal", "binary_integer_literal"):
            return ["#", "long" if self.text(n)[-1:] in "lL" else "int"]
        if t in ("decimal_floating_point_literal", "hex_floating_point_literal"):
            return ["#", "float" if self.text(n)[-1:] in "fF" else "double"]
        if t in ("true", "false"):
            return ["#", "boolean"]
        if t == "character_literal":
            return ["#", "char"]
        if t == "array_creation_expression":
            ty = n.child_by_field_name("type")
            return ["T", _strip(self.text(ty)) + "[]"] if ty is not None and ty.type not in PRIM else ["#", "[]"]
        if t in ("binary_expression",):
            op = next((c.type for c in n.children if not c.is_named), "")
            if op in ("==", "!=", "<", ">", "<=", ">=", "&&", "||", "instanceof"):
                return ["#", "boolean"]
            left = self.type_of(n.child_by_field_name("left"), scope, depth + 1)
            return left if op != "+" or left[0] != "?" else ["?"]
        if t == "unary_expression":
            return self.type_of(n.child_by_field_name("operand"), scope, depth + 1)
        return ["?"]

    def add_type(self, kind, key, outer, bases, node, name_node, tvars) -> int:
        line, col = self.pos(name_node) if name_node is not None else self.pos(node)
        self.types.append({"k": key, "o": outer, "kind": kind, "b": bases, "line": line, "col": col, "f": {}, "m": {},
                           "tv": sorted(tvars)})
        return len(self.types) - 1

    def type_refs(self, n, ci, scope):
        """The types a type node names: "Map.Entry<K, V>" -> Map, Entry (and K, V when not type variables)."""
        stack = [n]
        while stack:
            x = stack.pop()
            t = x.type
            if t == "type_identifier":
                name = self.text(x)
                if name != "var" and name not in scope.tvars:
                    self.ref(x, "type", ["T", name], ci)
            elif t == "scoped_type_identifier":
                parts, y, rest = [], x, []
                while y is not None and y.type == "scoped_type_identifier":
                    kids = [c for c in y.named_children if c.type not in COMMENTS and c.type not in ("annotation", "marker_annotation")]
                    rest.extend(k for k in kids[1:-1])
                    parts.insert(0, kids[-1])
                    y = kids[0] if kids else None
                if y is not None:
                    if y.type == "generic_type":
                        stack.extend(c for c in y.named_children if c.type == "type_arguments")
                        y = y.named_children[0] if y.named_children else None
                    if y is not None:
                        parts.insert(0, y)
                names = [self.text(p) for p in parts]
                for i, p in enumerate(parts):
                    if p.type == "generic_type":
                        stack.extend(c for c in p.named_children if c.type == "type_arguments")
                        p = p.named_children[0]
                        names[i] = self.text(p)
                    if i == 0 and names[0] in scope.tvars:
                        break
                    self.ref(p, "type", ["T", ".".join(_strip(s) for s in names[:i + 1])], ci, name=_strip(names[i]))
            elif t in ("annotation", "marker_annotation"):
                self.annotation(x, ci, scope)
            elif t not in COMMENTS:
                stack.extend(reversed(x.named_children))

    def annotation(self, n, ci, scope):
        name = n.child_by_field_name("name")
        if name is not None:
            text = self.text(name)
            last = name if name.type == "identifier" else name.child_by_field_name("name") or name
            self.ref(last, "type", ["T", text], ci, name=text.rsplit(".", 1)[-1])
        args = n.child_by_field_name("arguments")
        return args

    # ---------------------------------------------------------------- the walk
    def run(self, root):
        top = _Scope()
        stack = [(root, -1, top, None)]
        while stack:
            n, ci, scope, sw = stack.pop()
            t = n.type
            if t in SKIP:
                continue
            push = []                                     # (node, ci, scope, sw) children to walk, in order
            if t == "package_declaration":
                p = next((c for c in n.named_children if c.type in ("scoped_identifier", "identifier")), None)
                self.pkg = self.text(p) if p is not None else ""
                continue
            if t == "import_declaration":
                p = next((c for c in n.named_children if c.type in ("scoped_identifier", "identifier")), None)
                if p is None:
                    continue
                static = any(c.type == "static" for c in n.children)
                wild = any(c.type == "asterisk" for c in n.children)
                path = self.text(p).replace(" ", "")
                self.imports.append([path, static, wild])
                if static and not wild and p.type == "scoped_identifier":
                    owner = path.rsplit(".", 1)[0]
                    self.ref(p.child_by_field_name("name"), "import", ["T", owner], ci)
                    q = p.child_by_field_name("scope")
                    if q is not None:
                        self.ref(q.child_by_field_name("name") or q, "import", ["T", owner], ci, name=owner.rsplit(".", 1)[-1])
                else:
                    last = p.child_by_field_name("name") if p.type == "scoped_identifier" else p
                    self.ref(last, "import", ["T", path], ci, name=path.rsplit(".", 1)[-1])
                continue
            if t in DECLS:
                name = n.child_by_field_name("name")
                key = self.text(name) if name is not None else "?"
                if ci >= 0:
                    key = self.types[ci]["k"] + "." + key
                tv = set(scope.tvars)
                tp = n.child_by_field_name("type_parameters")
                if tp is not None:
                    tv |= {self.text(c.named_children[0]) for c in tp.named_children if c.type == "type_parameter" and c.named_children}
                bases = []
                for f in ("superclass", "interfaces"):
                    h = n.child_by_field_name(f)
                    if h is not None:
                        for c in h.named_children:
                            if c.type == "type_list":
                                bases += [_strip(self.text(x)) for x in c.named_children if x.type not in COMMENTS]
                            elif c.type not in COMMENTS:
                                bases.append(_strip(self.text(c)))
                for c in n.named_children:
                    if c.type == "extends_interfaces":
                        for tl in c.named_children:
                            bases += [_strip(self.text(x)) for x in tl.named_children if x.type not in COMMENTS]
                nci = self.add_type(DECLS[t], key, ci, bases, n, name, tv)
                sc = n.child_by_field_name("superclass")
                if sc is not None and sc.named_children:
                    self.types[nci]["sc"] = _strip(self.text(sc.named_children[-1]))
                cs = _Scope(scope, tv)
                if t == "record_declaration":
                    params = n.child_by_field_name("parameters")
                    comps = [c for c in params.named_children if c.type == "formal_parameter"] if params is not None else []
                    for c in comps:
                        cn = c.child_by_field_name("name")
                        d = self.tdesc(c.child_by_field_name("type"), cs)
                        line, col = self.pos(cn)
                        self.types[nci]["f"][self.text(cn)] = [d, line, col]
                        self.types[nci]["m"].setdefault(self.text(cn), []).append([0, 0, d, [], line, col])
                    self.types[nci]["m"].setdefault("<init>", []).append(
                        [len(comps), 0, ["#"], [self.tdesc(c.child_by_field_name("type"), cs) for c in comps], *self.pos(name)])
                for c in n.named_children:
                    if c.type in ("modifiers",):
                        push += [(a, ci, scope, None) for a in c.named_children if a.type in ("annotation", "marker_annotation")]
                    elif c in (name,) or c.type == "type_parameters":
                        if c.type == "type_parameters":
                            for tpn in c.named_children:
                                push += [(b, nci, cs, None) for b in tpn.named_children if b.type == "type_bound"]
                    elif c.type in ("class_body", "interface_body", "enum_body", "annotation_type_body"):
                        push += [(b, nci, cs, None) for b in c.named_children]
                    elif c.type == "formal_parameters":
                        push += [(p.child_by_field_name("type"), nci, cs, None) for p in c.named_children
                                 if p.type == "formal_parameter" and p.child_by_field_name("type") is not None]
                    else:
                        push.append((c, nci, cs, None))
                stack.extend(reversed(push))
                continue
            if t == "enum_body_declarations":
                stack.extend(reversed([(c, ci, scope, None) for c in n.named_children]))
                continue
            if t == "enum_constant":
                name = n.child_by_field_name("name")
                if ci >= 0 and name is not None:
                    line, col = self.pos(name)
                    self.types[ci]["f"][self.text(name)] = [["T", self.types[ci]["k"].rsplit(".", 1)[-1]], line, col]
                eargs = n.child_by_field_name("arguments")
                if eargs is not None and ci >= 0:
                    self.lambdas(eargs, ["T", self.types[ci]["k"].rsplit(".", 1)[-1]], "<init>")
                for c in n.named_children:
                    if c.type == "class_body":
                        k = self.types[ci]["k"] + "$" + str(self._anon())
                        nci = self.add_type("anon", k, ci, [self.types[ci]["k"].rsplit(".", 1)[-1]], c, None, scope.tvars)
                        push += [(b, nci, _Scope(scope), None) for b in c.named_children]
                    elif c is not name:
                        push.append((c, ci, scope, None))
                stack.extend(reversed(push))
                continue
            if t == "field_declaration" or t == "constant_declaration":
                ty = n.child_by_field_name("type")
                d = self.tdesc(ty, scope)
                for c in n.named_children:
                    if c.type == "variable_declarator":
                        cn = c.child_by_field_name("name")
                        dims = c.child_by_field_name("dimensions")
                        line, col = self.pos(cn)
                        if ci >= 0:
                            self.types[ci]["f"][self.text(cn)] = [["#", "[]"] if dims is not None else d, line, col]
                        v = c.child_by_field_name("value")
                        if v is not None:
                            push.append((v, ci, scope, None))
                    elif c.type == "modifiers":
                        push += [(a, ci, scope, None) for a in c.named_children if a.type in ("annotation", "marker_annotation")]
                    elif c is ty:
                        self.type_refs(c, ci, scope)
                stack.extend(reversed(push))
                continue
            if t in ("method_declaration", "constructor_declaration", "compact_constructor_declaration",
                     "annotation_type_element_declaration"):
                name = n.child_by_field_name("name")
                tv = set(scope.tvars)
                tp = n.child_by_field_name("type_parameters")
                if tp is not None:
                    tv |= {self.text(c.named_children[0]) for c in tp.named_children if c.type == "type_parameter" and c.named_children}
                ms = _Scope(scope, tv)
                params = n.child_by_field_name("parameters")
                plist = [p for p in params.named_children if p.type in ("formal_parameter", "spread_parameter")] if params is not None else []
                va = 1 if plist and plist[-1].type == "spread_parameter" else 0
                pds = []                                  # the parameters' types (a varargs one: its element's)
                for p in plist:
                    if p.type == "formal_parameter":
                        pn, pt = p.child_by_field_name("name"), p.child_by_field_name("type")
                        dims = p.child_by_field_name("dimensions")
                        pd = ["#", "[]"] if dims is not None else self.tdesc(pt, ms)
                        pds.append(pd)
                        if pn is not None:
                            ms.vars[self.text(pn)] = pd
                        if pt is not None:
                            self.type_refs(pt, ci, ms)
                    else:
                        pt = next((c for c in p.named_children if c.type not in ("variable_declarator", "modifiers") and c.type not in COMMENTS), None)
                        vd = next((c for c in p.named_children if c.type == "variable_declarator"), None)
                        ed = self.tdesc(pt, ms)
                        pds.append(ed)
                        if vd is not None and vd.child_by_field_name("name") is not None:
                            ms.vars[self.text(vd.child_by_field_name("name"))] = \
                                ["T", ed[1] + "[]"] if ed[0] == "T" else ["#", "[]"]
                        if pt is not None:
                            self.type_refs(pt, ci, ms)
                    for m in p.named_children:
                        if m.type == "modifiers":
                            push += [(a, ci, ms, None) for a in m.named_children if a.type in ("annotation", "marker_annotation")]
                if ci >= 0 and name is not None:
                    line, col = self.pos(name)
                    if t == "method_declaration" or t == "annotation_type_element_declaration":
                        rt = n.child_by_field_name("type")
                        d = self.tdesc(rt, ms)
                        if n.child_by_field_name("dimensions") is not None:
                            d = ["#", "[]"]
                        self.types[ci]["m"].setdefault(self.text(name), []).append([len(plist), va, d, pds, line, col])
                    elif t == "constructor_declaration":
                        self.types[ci]["m"].setdefault("<init>", []).append([len(plist), va, ["#"], pds, line, col])
                for c in n.named_children:
                    if c.type == "modifiers":
                        push += [(a, ci, scope, None) for a in c.named_children if a.type in ("annotation", "marker_annotation")]
                    elif c.type in ("formal_parameters", "identifier", "type_parameters") or c is name:
                        if c.type == "type_parameters":
                            for tpn in c.named_children:
                                push += [(b, ci, ms, None) for b in tpn.named_children if b.type == "type_bound"]
                    elif c is n.child_by_field_name("type"):
                        self.type_refs(c, ci, ms)
                    elif c.type in ("block", "constructor_body"):
                        push += [(b, ci, ms, None) for b in c.named_children]
                    else:
                        push.append((c, ci, ms, None))
                stack.extend(reversed(push))
                continue
            if t == "local_variable_declaration":
                ty = n.child_by_field_name("type")
                d = self.tdesc(ty, scope)
                isvar = ty is not None and self.text(ty) == "var"
                for c in n.named_children:
                    if c.type == "variable_declarator":
                        cn = c.child_by_field_name("name")
                        v = c.child_by_field_name("value")
                        dims = c.child_by_field_name("dimensions")
                        if cn is not None:
                            scope.vars[self.text(cn)] = ["#", "[]"] if dims is not None else (self.type_of(v, scope) if isvar else d)
                        if v is not None:
                            push.append((v, ci, scope, None))
                    elif c is ty:
                        self.type_refs(c, ci, scope)
                    elif c.type == "modifiers":
                        push += [(a, ci, scope, None) for a in c.named_children if a.type in ("annotation", "marker_annotation")]
                stack.extend(reversed(push))
                continue
            if t in ("enhanced_for_statement",):
                fs = _Scope(scope)
                ty, cn, v = n.child_by_field_name("type"), n.child_by_field_name("name"), n.child_by_field_name("value")
                if ty is not None:
                    self.type_refs(ty, ci, scope)
                if cn is not None:
                    fs.vars[self.text(cn)] = (["E", self.type_of(v, scope)] if ty is not None and self.text(ty) == "var"
                                              else self.tdesc(ty, scope))
                if v is not None:
                    push.append((v, ci, scope, None))
                body = n.child_by_field_name("body")
                if body is not None:
                    push.append((body, ci, fs, None))
                stack.extend(reversed(push))
                continue
            if t == "lambda_expression":
                ls = self.lambda_scope(n, scope, self.lam.pop(n.start_byte, None))
                ps = n.child_by_field_name("parameters")
                if ps is not None and ps.type != "identifier":
                    for p in ps.named_children:
                        if p.type == "formal_parameter" and p.child_by_field_name("type") is not None:
                            self.type_refs(p.child_by_field_name("type"), ci, scope)
                body = n.child_by_field_name("body")
                if body is not None:
                    stack.append((body, ci, ls, None))
                continue
            if t == "catch_formal_parameter":
                cn = n.child_by_field_name("name")
                ct = next((c for c in n.named_children if c.type == "catch_type"), None)
                if ct is not None:
                    self.type_refs(ct, ci, scope)
                    first = next((c for c in ct.named_children if c.type not in COMMENTS), None)
                    if cn is not None:
                        scope.vars[self.text(cn)] = self.tdesc(first, scope)
                continue
            if t == "resource":
                cn, ty, v = n.child_by_field_name("name"), n.child_by_field_name("type"), n.child_by_field_name("value")
                if ty is not None:
                    self.type_refs(ty, ci, scope)
                if cn is not None:
                    scope.vars[self.text(cn)] = (self.type_of(v, scope) if ty is None or self.text(ty) == "var"
                                                 else self.tdesc(ty, scope))
                    if v is not None:
                        stack.append((v, ci, scope, None))
                else:
                    stack.extend(reversed([(c, ci, scope, None) for c in n.named_children]))
                continue
            if t in ("instanceof_expression",):
                left, ty, cn = n.child_by_field_name("left"), n.child_by_field_name("right"), n.child_by_field_name("name")
                if ty is not None:
                    self.type_refs(ty, ci, scope)
                    if cn is not None:
                        scope.vars[self.text(cn)] = self.tdesc(ty, scope)
                if left is not None:
                    stack.append((left, ci, scope, None))
                for c in n.named_children:
                    if c.type in ("record_pattern", "type_pattern"):
                        stack.append((c, ci, scope, None))
                continue
            if t == "type_pattern":
                kids = [c for c in n.named_children if c.type not in COMMENTS]
                if kids:
                    self.type_refs(kids[0], ci, scope)
                    if len(kids) > 1 and kids[-1].type == "identifier":
                        scope.vars[self.text(kids[-1])] = self.tdesc(kids[0], scope)
                continue
            if t == "method_invocation":
                obj, name, args = n.child_by_field_name("object"), n.child_by_field_name("name"), n.child_by_field_name("arguments")
                if name is not None:
                    recv = self.type_of(obj, scope) if obj is not None else ["U"]
                    self.ref(name, "call", recv, ci, self.argc(args), args=self.args(args, scope))
                    if args is not None:                  # a lambda's parameters: from what it is passed to
                        self.lambdas(args, recv, self.text(name))
                if obj is not None:
                    push.append((obj, ci, scope, None))
                for c in n.named_children:
                    if c.type == "type_arguments":
                        self.type_refs(c, ci, scope)
                if args is not None:
                    push += [(a, ci, scope, None) for a in args.named_children]
                stack.extend(reversed(push))
                continue
            if t == "field_access":
                obj, f = n.child_by_field_name("object"), n.child_by_field_name("field")
                if f is not None and f.type == "identifier":
                    self.ref(f, "write" if _written(n) else "read", self.type_of(obj, scope), ci)
                if obj is not None:
                    stack.append((obj, ci, scope, None))
                continue
            if t == "identifier":
                name = self.text(n)
                if scope.get(name) is None:
                    self.ref(n, "write" if _written(n) else "read", ["U"], ci)
                continue
            if t == "object_creation_expression":
                ty, args = n.child_by_field_name("type"), n.child_by_field_name("arguments")
                if ty is not None:
                    tt = _strip(self.text(ty))
                    last = ty
                    while last.type in ("generic_type", "scoped_type_identifier", "annotated_type") and last.named_children:
                        kids = [c for c in last.named_children if c.type not in ("type_arguments", "annotation", "marker_annotation")]
                        last = kids[-1] if last.type != "generic_type" else kids[0]
                        if last.type == "scoped_type_identifier":
                            continue
                    self.ref(last, "new", ["T", tt], ci, self.argc(args), name=tt.rsplit(".", 1)[-1], args=self.args(args, scope))
                    if args is not None:
                        self.lambdas(args, ["T", tt], "<init>")
                    for c in ty.named_children:
                        if c.type == "type_arguments":
                            self.type_refs(c, ci, scope)
                        elif ty.type == "scoped_type_identifier":
                            pass
                obj = n.child_by_field_name("object") if hasattr(n, "child_by_field_name") else None
                if obj is not None:
                    push.append((obj, ci, scope, None))
                if args is not None:
                    push += [(a, ci, scope, None) for a in args.named_children]
                body = next((c for c in n.named_children if c.type == "class_body"), None)
                if body is not None:
                    owner = self.types[ci]["k"] if ci >= 0 else ""
                    k = owner + "$" + str(self._anon())
                    nci = self.add_type("anon", k, ci, [_strip(self.text(ty))] if ty is not None else [], body, None, scope.tvars)
                    push += [(b, nci, _Scope(scope), None) for b in body.named_children]
                stack.extend(reversed(push))
                continue
            if t == "explicit_constructor_invocation":
                ctor, args = n.child_by_field_name("constructor"), n.child_by_field_name("arguments")
                if ctor is not None and ci >= 0:
                    if ctor.type == "super":
                        base = self.types[ci].get("sc")
                        if base:
                            self.ref(ctor, "new", ["T", base], ci, self.argc(args), name=base.rsplit(".", 1)[-1], args=self.args(args, scope))
                    else:
                        self.ref(ctor, "new", ["S"], ci, self.argc(args), name=self.types[ci]["k"].rsplit(".", 1)[-1],
                                 args=self.args(args, scope))
                if args is not None:
                    stack.extend(reversed([(a, ci, scope, None) for a in args.named_children]))
                continue
            if t == "method_reference":
                kids = [c for c in n.children if c.type not in COMMENTS]
                left = kids[0] if kids else None
                right = kids[-1] if len(kids) >= 3 else None
                if left is not None and right is not None:
                    if left.type in ("type_identifier", "scoped_type_identifier", "generic_type", "array_type"):
                        recv = self.tdesc(left, scope)
                        self.type_refs(left, ci, scope)
                    else:
                        recv = self.type_of(left, scope)
                        stack.append((left, ci, scope, None))
                    if right.type == "new":
                        tt = recv[1] if recv[0] == "T" else None
                        if tt:
                            self.ref(right, "new", recv, ci, -1, name=tt.rsplit(".", 1)[-1])
                    elif right.type == "identifier":
                        self.ref(right, "mref", recv, ci, -1)
                continue
            if t in ("switch_expression", "switch_statement"):
                cond, body = n.child_by_field_name("condition"), n.child_by_field_name("body")
                sel = self.type_of(cond, scope)
                if cond is not None:
                    push.append((cond, ci, scope, None))
                if body is not None:
                    push.append((body, ci, _Scope(scope), sel))
                stack.extend(reversed(push))
                continue
            if t == "switch_label":
                for c in n.named_children:
                    if c.type == "identifier" and sw is not None:
                        self.ref(c, "case", sw, ci)
                    elif c.type != "identifier":
                        stack.append((c, ci, scope, None))
                continue
            if t in ("annotation", "marker_annotation"):
                args = self.annotation(n, ci, scope)
                if args is not None:
                    for a in args.named_children:
                        if a.type == "element_value_pair":
                            v = a.child_by_field_name("value")
                            if v is not None:
                                stack.append((v, ci, scope, None))
                        else:
                            stack.append((a, ci, scope, None))
                continue
            if t in ("type_identifier", "scoped_type_identifier", "generic_type", "array_type", "annotated_type"):
                self.type_refs(n, ci, scope)
                continue
            if t in ("labeled_statement", "break_statement", "continue_statement"):
                stack.extend(reversed([(c, ci, scope, sw) for c in n.named_children if c.type != "identifier"]))
                continue
            if t in ("scoped_identifier",):               # a module declaration's names and such: not code to resolve
                continue
            ns = _Scope(scope) if t in SCOPES else scope
            stack.extend(reversed([(c, ci, ns, sw if t in ("switch_block", "switch_block_statement_group", "switch_rule") else None)
                                   for c in n.named_children]))

    def _anon(self) -> int:
        self.anon += 1
        return self.anon


def _written(n) -> bool:
    p = n.parent
    if p is None:
        return False
    if p.type == "assignment_expression":
        return p.child_by_field_name("left") == n
    return p.type == "update_expression"


def extract_tree(root, data: bytes) -> dict:
    x = _Extractor(data)
    # the superclass of each class: super(...) calls are the constructor of the class it extends
    x.run(root)
    for t in x.types:                                  # the members' types: indexes in the table too
        for name, e in t["f"].items():
            e[0] = x.intern(e[0])
        for es in t["m"].values():
            for e in es:
                e[2] = x.intern(e[2])
                e[3] = [x.intern(p) for p in e[3]]
    return {"ctx": {"pkg": x.pkg, "imports": x.imports}, "types": x.types, "d": x.dt, "refs": x.refs}


def extract(path: str, text: str) -> dict | None:
    from nspace.code.treesitter import _parser
    p = _parser(".java")
    if p is None:
        return None
    data = text.encode("utf-8")
    return extract_tree(p.parse(data).root_node, data)


# ---------------------------------------------------------------------------------------------- resolving
LANG = "java"
EXTS = (".java",)
JAVA_LANG = {"Object", "String", "Class", "Enum", "Record", "Integer", "Long", "Short", "Byte", "Character", "Boolean",
             "Double", "Float", "Number", "Math", "System", "Thread", "Runnable", "Iterable", "Comparable", "Exception",
             "RuntimeException", "Error", "Throwable", "StringBuilder", "CharSequence", "AutoCloseable", "Void",
             "Override", "Deprecated", "SuppressWarnings", "FunctionalInterface", "SafeVarargs", "Cloneable",
             "IllegalArgumentException", "IllegalStateException", "UnsupportedOperationException", "InterruptedException",
             "NullPointerException", "IndexOutOfBoundsException", "ClassCastException", "ArithmeticException"}
BOXES = {"int": "Integer", "long": "Long", "short": "Short", "byte": "Byte", "char": "Character", "boolean": "Boolean",
         "double": "Double", "float": "Float"}
NUMERIC = {"int", "long", "short", "byte", "char", "double", "float"}
ANY = {"Object", "Serializable", "Comparable", "Number", "CharSequence", "Constable"}


# The JDK's generic types, as far as the types of what they hold go: a family's methods -> the type they return (an
# int: the receiver's type argument; a tuple: a family with those arguments), and the parameters of the lambdas they
# take ({argument: [parameter types]}). Enough to follow elements of collections, maps, streams, optionals and futures.
FAMILY = {}
for _fam, _names in {
    "List": "List ArrayList LinkedList CopyOnWriteArrayList Vector Stack AbstractList",
    "Set": "Set HashSet LinkedHashSet TreeSet SortedSet NavigableSet ConcurrentSkipListSet EnumSet CopyOnWriteArraySet AbstractSet",
    "Collection": "Collection AbstractCollection",
    "Iterable": "Iterable",
    "Map": "Map HashMap LinkedHashMap TreeMap SortedMap NavigableMap ConcurrentMap ConcurrentHashMap ConcurrentNavigableMap"
           " ConcurrentSkipListMap WeakHashMap IdentityHashMap EnumMap Hashtable AbstractMap",
    "Entry": "Entry Map.Entry SimpleEntry SimpleImmutableEntry",
    "Queue": "Queue Deque ArrayDeque BlockingQueue BlockingDeque LinkedBlockingQueue LinkedBlockingDeque ArrayBlockingQueue"
             " PriorityQueue PriorityBlockingQueue ConcurrentLinkedQueue ConcurrentLinkedDeque DelayQueue TransferQueue"
             " LinkedTransferQueue",
    "Iterator": "Iterator ListIterator",
    "Optional": "Optional",
    "Stream": "Stream",
    "Future": "CompletableFuture CompletionStage Future ScheduledFuture FutureTask RunnableFuture",
    "Ref": "AtomicReference ThreadLocal WeakReference SoftReference Supplier Callable",
    "Arrays": "Arrays", "Collections": "Collections",
}.items():
    for _n in _names.split():
        FAMILY[_n] = _fam
PARENT = {"List": "Collection", "Set": "Collection", "Queue": "Collection", "Collection": "Iterable"}
_E = ("Entry", 0, 1)
RET = {
    "Iterable": {"iterator": ("Iterator", 0)},
    "Collection": {"stream": ("Stream", 0), "parallelStream": ("Stream", 0)},
    "List": {"of": ("List", "a0"), "copyOf": ("List", "a0e"), "get": 0, "remove": 0, "getFirst": 0, "getLast": 0, "set": 0, "removeFirst": 0, "removeLast": 0,
             "subList": ("List", 0), "listIterator": ("Iterator", 0), "reversed": ("List", 0)},
    "Set": {"of": ("Set", "a0"), "copyOf": ("Set", "a0e"), "first": 0, "last": 0, "pollFirst": 0, "pollLast": 0, "floor": 0, "ceiling": 0, "higher": 0, "lower": 0,
            "headSet": ("Set", 0), "tailSet": ("Set", 0), "subSet": ("Set", 0), "descendingSet": ("Set", 0)},
    "Queue": {"poll": 0, "peek": 0, "element": 0, "remove": 0, "take": 0, "pollFirst": 0, "pollLast": 0, "peekFirst": 0,
              "peekLast": 0, "getFirst": 0, "getLast": 0, "pop": 0, "removeFirst": 0, "removeLast": 0},
    "Map": {"get": 1, "getOrDefault": 1, "remove": 1, "put": 1, "putIfAbsent": 1, "computeIfAbsent": 1,
            "computeIfPresent": 1, "compute": 1, "merge": 1, "replace": 1, "keySet": ("Set", 0),
            "navigableKeySet": ("Set", 0), "values": ("Collection", 1), "entrySet": ("Set", _E), "firstEntry": _E,
            "lastEntry": _E, "floorEntry": _E, "ceilingEntry": _E, "higherEntry": _E, "lowerEntry": _E,
            "pollFirstEntry": _E, "pollLastEntry": _E, "firstKey": 0, "lastKey": 0, "floorKey": 0, "ceilingKey": 0,
            "higherKey": 0, "lowerKey": 0, "headMap": ("Map", 0, 1), "tailMap": ("Map", 0, 1), "subMap": ("Map", 0, 1),
            "descendingMap": ("Map", 0, 1)},
    "Entry": {"getKey": 0, "getValue": 1, "setValue": 1},
    "Iterator": {"next": 0, "previous": 0},
    "Optional": {"get": 0, "orElse": 0, "orElseThrow": 0, "orElseGet": 0, "filter": ("Optional", 0),
                 "or": ("Optional", 0), "stream": ("Stream", 0), "map": ("Optional", "λ"), "flatMap": ("Optional", "λλ"),
                 "of": ("Optional", "a0"), "ofNullable": ("Optional", "a0")},
    "Stream": {"findFirst": ("Optional", 0), "findAny": ("Optional", 0), "min": ("Optional", 0), "max": ("Optional", 0),
               "filter": ("Stream", 0), "sorted": ("Stream", 0), "distinct": ("Stream", 0), "limit": ("Stream", 0),
               "skip": ("Stream", 0), "peek": ("Stream", 0), "iterator": ("Iterator", 0), "takeWhile": ("Stream", 0),
               "dropWhile": ("Stream", 0), "toList": ("List", 0), "parallel": ("Stream", 0), "sequential": ("Stream", 0),
               "unordered": ("Stream", 0), "onClose": ("Stream", 0), "map": ("Stream", "λ"), "flatMap": ("Stream", "λλ"),
               "of": ("Stream", "a0"), "concat": ("Stream", "a0e"), "ofNullable": ("Stream", "a0")},
    "Future": {"get": 0, "join": 0, "getNow": 0, "resultNow": 0, "toCompletableFuture": ("Future", 0),
               "whenComplete": ("Future", 0), "whenCompleteAsync": ("Future", 0), "exceptionally": ("Future", 0),
               "exceptionallyAsync": ("Future", 0), "orTimeout": ("Future", 0), "completeOnTimeout": ("Future", 0),
               "copy": ("Future", 0), "minimalCompletionStage": ("Future", 0), "thenApply": ("Future", "λ"),
               "thenApplyAsync": ("Future", "λ"), "handle": ("Future", "λ"), "handleAsync": ("Future", "λ"),
               "thenCompose": ("Future", "λλ"), "thenComposeAsync": ("Future", "λλ"), "completedFuture": ("Future", "a0"),
               "completedStage": ("Future", "a0"), "supplyAsync": ("Future", "λ")},
    "Arrays": {"stream": ("Stream", "a0e"), "asList": ("List", "a0")},
    "Collections": {"unmodifiableList": ("List", "a0e"), "synchronizedList": ("List", "a0e"),
                    "unmodifiableCollection": ("Collection", "a0e"), "unmodifiableSet": ("Set", "a0e"),
                    "singletonList": ("List", "a0"), "singleton": ("Set", "a0"), "nCopies": None},
    "Ref": {"get": 0, "getAndSet": 0, "getPlain": 0, "getAcquire": 0, "getOpaque": 0, "updateAndGet": 0,
            "getAndUpdate": 0, "accumulateAndGet": 0, "getAndAccumulate": 0, "call": 0, "compareAndExchange": 0},
}
_T = ("lib", "Throwable")
_ONE = {0: [0]}
LAM = {
    "Iterable": {"forEach": _ONE},
    "Collection": {"removeIf": _ONE},
    "List": {"replaceAll": _ONE, "sort": {0: [0, 0]}},
    "Map": {"forEach": {0: [0, 1]}, "computeIfAbsent": {1: [0]}, "computeIfPresent": {1: [0, 1]}, "compute": {1: [0, 1]},
            "merge": {2: [1, 1]}, "replaceAll": {0: [0, 1]}},
    "Stream": {**{m: _ONE for m in ("map", "filter", "forEach", "forEachOrdered", "anyMatch", "allMatch", "noneMatch",
                                    "peek", "flatMap", "mapToInt", "mapToLong", "mapToDouble", "takeWhile", "dropWhile",
                                    "mapMulti")},
               "sorted": {0: [0, 0]}, "min": {0: [0, 0]}, "max": {0: [0, 0]}, "reduce": {1: [0, 0], 0: [0, 0]}},
    "Optional": {m: _ONE for m in ("map", "ifPresent", "filter", "flatMap", "ifPresentOrElse")},
    "Future": {**{m: _ONE for m in ("thenApply", "thenAccept", "thenCompose", "thenApplyAsync", "thenAcceptAsync",
                                    "thenComposeAsync")},
               **{m: {0: [0, _T]} for m in ("whenComplete", "handle", "whenCompleteAsync", "handleAsync")},
               **{m: {0: [_T]} for m in ("exceptionally", "exceptionallyAsync", "exceptionallyCompose")},
               "thenCombine": {1: [0, None]}, "thenAcceptBoth": {1: [0, None]}},
    "Iterator": {"forEachRemaining": _ONE},
    "Ref": {"updateAndGet": _ONE, "getAndUpdate": _ONE},
}
# functional interfaces: the types of their lambdas' parameters, by the interface's type arguments
FUNCTIONAL = {"Consumer": [0], "BiConsumer": [0, 1], "Function": [0], "BiFunction": [0, 1], "Predicate": [0],
              "BiPredicate": [0, 1], "UnaryOperator": [0], "BinaryOperator": [0, 0], "Comparator": [0, 0],
              "ToIntFunction": [0], "ToLongFunction": [0], "ToDoubleFunction": [0], "ToIntBiFunction": [0, 1],
              "ObjIntConsumer": [0], "Supplier": [], "Callable": [], "Runnable": []}


def _family(t):
    """A library type's family in the JDK model, and its type arguments."""
    if t is None or t[0] != "lib":
        return None, ()
    return FAMILY.get(t[1]), (t[2] if len(t) > 2 else ())


def _elem(t):
    """The element of an array or of a library's container (its first type argument)."""
    if t is None:
        return None
    if t[0] == "lib" and len(t) > 2 and t[2]:
        return t[2][0]
    return None


def _spec(spec, args, extra=None):
    """A model's type spec with the receiver's type arguments: 0 -> args[0]; ("Set", 0) -> ("lib", "Set", (args[0],));
    "λ": what the lambda returns, "λλ": the element of that (thenCompose, flatMap), "a0": the first argument's type,
    "a0e": its element."""
    if spec is None:
        return None
    if isinstance(spec, int):
        return args[spec] if spec < len(args) else None
    if isinstance(spec, str):
        extra = extra or {}
        if spec == "λλ":
            return _elem(extra.get("λ"))
        if spec == "a0e":
            a = extra.get("a0")
            return extra.get("a0elem") if a is not None and a[0] == "arr" else _elem(a)
        return extra.get(spec)
    if spec[0] == "lib":
        return spec
    return ("lib", spec[0], tuple(_spec(x, args, extra) for x in spec[1:]))


def _model(table, fam, method):
    while fam:
        hit = table.get(fam, {}).get(method)
        if hit is not None:
            return hit
        fam = PARENT.get(fam)
    return None


def qnames(out: dict) -> list[tuple[str, int]]:
    """The types a file declares by qualified name (not anonymous ones): [(qname, index)]."""
    pkg = out["ctx"]["pkg"]
    return [((pkg + "." if pkg else "") + t["k"], i) for i, t in enumerate(out["types"]) if t["kind"] != "anon"]


def proj(t) -> bool:
    """A type of the project: (oid, index in the file's types)."""
    return isinstance(t, tuple) and len(t) == 2 and isinstance(t[1], int)


def _lib(text: str):
    return ("lib", text.rsplit(".", 1)[-1])


class Resolver:
    """Resolves references of one worktree's Java. `types`: qname -> [(oid, idx)]; `load_facts(oids)` -> {oid: facts}.
    A type: (oid, idx) of the project; ("lib", name) not of the project; ("#", name) a primitive; ("arr", oid, ci,
    element text); ("pkg", name); None not known."""

    def __init__(self, types: dict[str, list[tuple[str, int]]], load_facts):
        self.types = types
        self._load = load_facts
        self.facts: dict[str, dict] = {}
        self._keys: dict[str, dict[str, int]] = {}
        self._memo: dict = {}

    # ---------------------------------------------------------------- facts
    def need(self, oids):
        miss = [o for o in set(oids) if o not in self.facts]
        if miss:
            self.facts.update(self._load(miss))

    def f(self, oid) -> dict:
        if oid not in self.facts:
            self.need([oid])
        return self.facts.get(oid) or {"ctx": {"pkg": "", "imports": []}, "types": [], "d": []}

    def D(self, oid, i) -> list:
        """A descriptor of a file by its index."""
        return self.f(oid)["d"][i]

    def ty(self, t) -> dict:
        return self.f(t[0])["types"][t[1]]

    def keys(self, oid) -> dict[str, int]:
        k = self._keys.get(oid)
        if k is None:
            k = self._keys[oid] = {t["k"]: i for i, t in enumerate(self.f(oid)["types"])}
        return k

    def _qn(self, qname):
        hit = self.types.get(qname)
        return hit[0] if hit else None

    def chain(self, oid, ci):
        ts = self.f(oid)["types"]
        while 0 <= ci < len(ts):
            yield ci
            ci = ts[ci]["o"]

    # ---------------------------------------------------------------- types
    def resolve_type(self, oid, ci, text: str):
        key = ("T", oid, ci, text)
        if key not in self._memo:
            self._memo[key] = self._resolve_type(oid, ci, text)
        return self._memo[key]

    def _resolve_type(self, oid, ci, text):
        if text.endswith("[]"):
            return ("arr", oid, ci, text[:-2])
        segs = text.split(".")
        first = segs[0]
        fx = self.f(oid)
        ts, keys, pkg = fx["types"], self.keys(oid), fx["ctx"]["pkg"]
        found = None
        for c in self.chain(oid, ci):                        # nested in the class or an outer one, or itself
            k = ts[c]["k"]
            if k + "." + first in keys:
                found = (oid, keys[k + "." + first])
                break
            if k.rsplit(".", 1)[-1] == first:
                found = (oid, c)
                break
        if found is None and first in keys:
            found = (oid, keys[first])
        if found is None:
            for path, static, wild in fx["ctx"]["imports"]:
                if not wild and (path == first or path.endswith("." + first)):
                    found = self._qn(path) or _lib(path)
                    break
        if found is None:
            found = self._qn((pkg + "." if pkg else "") + first)
        if found is None:
            for path, static, wild in fx["ctx"]["imports"]:
                if wild:
                    found = self._qn(path + "." + first)
                    if found:
                        break
        if found is None:
            if first in JAVA_LANG:
                return _lib(text)
            if first[:1].islower() and len(segs) > 1:             # a qualified name: the longest known prefix
                for i in range(len(segs), 1, -1):
                    hit = self._qn(".".join(segs[:i]))
                    if hit:
                        found, segs = hit, [segs[i - 1]] + segs[i:]
                        break
            if found is None:
                return _lib(text) if first[:1].isupper() or len(segs) > 1 else None
        if not proj(found) or len(segs) == 1:
            return found if proj(found) or len(segs) == 1 else _lib(text)
        o, c = found                                        # Outer.Inner: the nested ones
        for s in segs[1:]:
            nk = self.keys(o).get(self.f(o)["types"][c]["k"] + "." + s)
            if nk is None:
                return _lib(text)
            c = nk
        return (o, c)

    def bases(self, t) -> list:
        key = ("B", t)
        if key not in self._memo:
            ty = self.ty(t)
            ctx = ty["o"] if ty["o"] >= 0 else t[1]
            self._memo[key] = [self.resolve_type(t[0], ctx, b) for b in ty["b"]]
        return self._memo[key]

    def supertypes(self, t) -> set:
        key = ("U", t)
        if key not in self._memo:
            seen, todo = set(), [t]
            while todo:
                for b in self.bases(todo.pop()):
                    if proj(b) and b not in seen:
                        seen.add(b)
                        todo.append(b)
            self._memo[key] = seen
        return self._memo[key]

    def subtype(self, a, b) -> bool:
        return a == b or b in self.supertypes(a)

    # ---------------------------------------------------------------- calls: which overload
    def assignable(self, arg, param) -> bool:
        """An argument of type `arg` may be passed to a parameter of type `param` (False only when it surely may
        not: overloads of the same arity are told apart, an unknown type fits any)."""
        if arg is None or param is None:
            return True
        ak, pk = arg[0], param[0]
        if pk == "lib" and param[1] in ANY:
            return True
        if ak == "#" and pk == "#":
            a, p = arg[1], param[1]
            return a == p or (a in NUMERIC and p in NUMERIC) or "[]" in a or "[]" in p
        if ak == "#":
            if "[]" in arg[1]:
                return pk in ("arr",) or (pk == "lib" and param[1] in ANY)
            return pk == "lib" and param[1] in (BOXES.get(arg[1]), "Number", "Object")
        if pk == "#":
            if "[]" in param[1]:
                return ak == "arr"
            return ak == "lib" and arg[1] in (BOXES.get(param[1]), "Number") or (ak == "lib" and arg[1] in BOXES.values()
                                                                              and param[1] in NUMERIC)
        if proj(param):
            if proj(arg):
                return self.subtype(arg, param)
            return ak in ("pkg",)                             # a library's type never extends one of ours
        if proj(arg):
            return pk in ("lib",)                             # ours may implement a library's interface
        if ak == "lib" and pk == "lib":
            return arg[1] == param[1] or arg[1] not in ("String",) and param[1] != "String" or param[1] in ANY
        if ak == "arr" or pk == "arr":
            return ak == pk
        return True

    def fits(self, entry, decl, argc: int, argts) -> bool:
        """A method or constructor `entry` of type `decl` takes these arguments."""
        n, va = entry[0], entry[1]
        if argc >= 0 and not (argc == n or (va and argc >= n - 1)):
            return False
        if argts is None:
            return True
        ps = entry[3]
        for i, a in enumerate(argts):
            if i >= len(ps):
                break
            if va and i >= n - 1:
                p = ps[-1]                                 # a varargs' element (or its array, passed as is)
                pt = self.type_of(decl[0], decl[1], p)
                if not self.assignable(a, pt) and not (argc == n and a is not None and a[0] in ("arr", "#")):
                    return False
                continue
            if not self.assignable(a, self.type_of(decl[0], decl[1], ps[i])):
                return False
        return True

    # ---------------------------------------------------------------- members
    def lookup(self, t, name: str, member: str, argc: int = -1, argts=None):
        """The first type of t's hierarchy (t, then its bases) declaring `name` (member "m": a method these
        arguments fit, "f": a field) -> (type, [entries]); None: not one of the project's types."""
        key = ("L", t, name, member, argc, argts)
        if key in self._memo:
            return self._memo[key]
        self._memo[key] = None
        res, seen, todo = None, {t}, [t]
        while todo and res is None:
            nxt = []
            for x in todo:
                ty = self.ty(x)
                if member == "f":
                    e = ty["f"].get(name)
                    if e is not None:
                        res = (x, [e])
                        break
                else:
                    es = [e for e in ty["m"].get(name, ()) if self.fits(e, x, argc, argts)]
                    if es:
                        res = (x, es)
                        break
                for b in self.bases(x):
                    if proj(b) and b not in seen:
                        seen.add(b)
                        nxt.append(b)
            todo = nxt
        self._memo[key] = res
        return res

    def unqualified(self, oid, ci, name, member, argc=-1, argts=None):
        """A name used without a qualifier in class ci: the class and the outer ones (with their bases), then the
        static imports."""
        for c in self.chain(oid, ci):
            r = self.lookup((oid, c), name, member, argc, argts)
            if r:
                return r
        for path, static, wild in self.f(oid)["ctx"]["imports"]:
            if not static:
                continue
            owner = path if wild else (path.rsplit(".", 1)[0] if path.rsplit(".", 1)[-1] == name else None)
            t = self._qn(owner) if owner else None
            if t:
                r = self.lookup(t, name, member, argc, argts)
                if r:
                    return r
        return None

    def type_of(self, oid, ci, d):
        """The type a descriptor (its index in the file's table) stands for, seen from class ci of that file."""
        key = (oid, ci, d)
        if key in self._memo:
            return self._memo[key]
        self._memo[key] = None                          # a cycle: not known
        r = self._type_of(oid, ci, d)
        self._memo[key] = r
        return r

    def argtypes(self, oid, ci, args):
        return tuple(self.type_of(oid, ci, a) for a in args) if args is not None else None

    def _type_of(self, oid, ci, di):
        d = self.D(oid, di)
        k = d[0]
        if k == "T":
            return self.resolve_type(oid, ci, d[1])
        if k == "G":                                    # List<X>: a library type keeps its arguments
            t = self.resolve_type(oid, ci, d[1])
            if t is not None and t[0] == "lib":
                return ("lib", t[1], tuple(self.type_of(oid, ci, a) for a in d[2]))
            return t
        if k == "L":                                    # a lambda's parameter: from what the lambda is passed to
            recv, method, i, n, j = d[1:6]
            if self.D(oid, recv)[0] == "U":
                r = self.unqualified(oid, ci, method, "m", n)
            else:
                base = self.type_of(oid, ci, recv)
                fam, args = _family(base)
                if fam:
                    spec = _model(LAM, fam, method)
                    ps = spec.get(i) if spec else None
                    return _spec(ps[j], args) if ps and j < len(ps) else None
                if method == "<init>" and proj(base):          # a constructor's (an enum constant's) parameter
                    es = [e for e in self.ty(base)["m"].get("<init>", ()) if self.fits(e, base, n, None)]
                    r = (base, es) if es else None
                else:
                    r = self.lookup(base, method, "m", n) if proj(base) else None
            if not r:
                return None
            e, decl = r[1][0], r[0]                     # a method of ours: its parameter, a functional interface
            p = self.type_of(decl[0], decl[1], e[3][min(i, len(e[3]) - 1)]) if e[3] else None
            if p is not None and p[0] == "lib" and p[1] in FUNCTIONAL:
                idx = FUNCTIONAL[p[1]]
                args = p[2] if len(p) > 2 else ()
                return args[idx[j]] if j < len(idx) and idx[j] < len(args) else None
            return None
        if k == "#":
            return ("#", d[1] if len(d) > 1 else "")
        if k == "S":
            return (oid, ci) if ci >= 0 else None
        if k == "P":
            if ci < 0:
                return None
            ty = self.f(oid)["types"][ci]
            sc = ty.get("sc") or (ty["b"][0] if ty["kind"] == "anon" and ty["b"] else None)
            return self.resolve_type(oid, ty["o"] if ty["o"] >= 0 else ci, sc) if sc else ("lib", "Object")
        if k == "N":
            r = self.unqualified(oid, ci, d[1], "f")
            if r:
                return self.type_of(r[0][0], r[0][1], r[1][0][0])
            t = self.resolve_type(oid, ci, d[1])
            if t is not None and (proj(t) or d[1][:1].isupper()):
                return t
            return ("pkg", d[1])
        if k == "F":
            base = self.type_of(oid, ci, d[1])
            if base is None:
                return None
            if base[0] == "pkg":
                t = self._qn(base[1] + "." + d[2])
                return t if t else ("pkg", base[1] + "." + d[2])
            if proj(base):
                r = self.lookup(base, d[2], "f")
                if r:
                    return self.type_of(r[0][0], r[0][1], r[1][0][0])
                nk = self.keys(base[0]).get(self.ty(base)["k"] + "." + d[2])
                return (base[0], nk) if nk is not None else ("lib", "?")    # Outer.Inner written as a field access
            return ("#", "int") if base[0] == "arr" and d[2] == "length" else None
        if k == "R":
            argts = None
            if self.D(oid, d[1])[0] == "U":
                r = self.unqualified(oid, ci, d[2], "m", d[3])
            else:
                base = self.type_of(oid, ci, d[1])
                fam, args = _family(base)
                if fam:
                    extra = {}
                    if len(d) > 4:
                        a0 = self.type_of(oid, ci, d[4])
                        extra["a0"] = a0
                        if a0 is not None and a0[0] == "arr":
                            extra["a0elem"] = self.resolve_type(a0[1], a0[2], a0[3])
                    if len(d) > 5:
                        extra["λ"] = self.type_of(oid, ci, d[5])
                    return _spec(_model(RET, fam, d[2]), args, extra)
                if not proj(base):
                    return None
                r = self.lookup(base, d[2], "m", d[3], argts)
            if not r:
                return None
            e = r[1][0]
            return self.type_of(r[0][0], r[0][1], e[2])
        if k == "E":
            a = self.type_of(oid, ci, d[1])
            if a is not None and a[0] == "arr":
                return self.resolve_type(a[1], a[2], a[3])
            fam, args = _family(a)                      # for (X x : list): an Iterable's element
            if fam in ("List", "Set", "Collection", "Iterable", "Queue") and args:
                return args[0]
            return None
        return None

    # ---------------------------------------------------------------- what a reference is
    def target_of(self, oid, ref, name):
        """The declaration a reference names: ("m" | "f" | "t" | "c", type, [entries]); "lib": not the project's;
        None: not known."""
        line, col, role, argc, ri, ci = ref[:6]
        recv = self.D(oid, ri)
        args = ref[6] if len(ref) > 6 else ([] if role in ("call", "new") else None)
        if role in ("type", "import") and recv[0] == "T" and recv[1].rsplit(".", 1)[-1] == name:
            t = self.resolve_type(oid, ci, recv[1])
            return ("t", t, []) if proj(t) else ("lib" if t is not None else None)
        argts = self.argtypes(oid, ci, args)
        if role == "new":
            t = self.type_of(oid, ci, ri)
            if not proj(t):
                return "lib" if t is not None else None
            return ("c", t, [e for e in self.ty(t)["m"].get("<init>", ()) if self.fits(e, t, argc, argts)])
        if role == "import":                              # a static import of a member: a method or a field
            t = self.resolve_type(oid, ci, recv[1])
            if not proj(t):
                return "lib"
            r = self.lookup(t, name, "m")
            if r:
                return ("m", r[0], r[1])
            r = self.lookup(t, name, "f")
            return ("f", r[0], r[1]) if r else "lib"
        member = "m" if role in ("call", "mref") else "f"
        if recv[0] == "U":
            r = self.unqualified(oid, ci, name, member, argc, argts)
            if r is None and member == "f":               # a type's name: Foo.bar(), Foo.class
                t = self.resolve_type(oid, ci, name)
                if proj(t):
                    return ("t", t, [])
            return (member, r[0], r[1]) if r else "lib"
        t = self.type_of(oid, ci, ri)
        if t is None:
            return None
        if not proj(t):
            return "lib"
        r = self.lookup(t, name, member, argc, argts)
        return (member, r[0], r[1]) if r else "lib"

    def same_params(self, a, b, ta, tb) -> bool:
        """Two methods take the same parameters (an override): by their types' names."""
        if a[0] != b[0] or a[1] != b[1]:
            return False
        for x, y in zip(a[3], b[3]):
            tx, ty = self.type_of(ta[0], ta[1], x), self.type_of(tb[0], tb[1], y)
            if tx is None or ty is None:
                continue
            if proj(tx) and proj(ty):
                if tx != ty:
                    return False
            elif proj(tx) or proj(ty) or tx[:2] != ty[:2]:
                return False
        return True


def _entry_key(e):
    return (e[-2], e[-1])                 # a member's declaration: its line and column


NOT_RESOLVED = "Not resolved (the receiver's type is not known)"


def match(res: Resolver, target: tuple, oid: str, name: str, ref: list) -> str | None:
    """The category of a reference to `target` ("m" | "f" | "t" | "c", type, entry) - None: not a reference to it."""
    kind, ttype, tentry = target
    role = ref[2]
    if kind in ("m", "c") and role in ("call", "new") and tentry is not None:     # an overload it cannot be
        args = ref[6] if len(ref) > 6 else []
        if not res.fits(tentry, ttype, ref[3], res.argtypes(oid, ref[5], args)):
            return None
    got = res.target_of(oid, ref, name)
    if got is None:
        if kind in ("t", "c") or (kind == "f" and role in ("call", "mref")) or (kind == "m" and role not in ("call", "mref")):
            return None
        return NOT_RESOLVED
    if not isinstance(got, tuple):
        return None
    gk, gtype, gentries = got
    if kind == "t":
        if gk == "t" and gtype == ttype:
            return {"import": "Imports and packages", "type": "Type references"}.get(role, "Reads and other references")
        if gk == "c" and gtype == ttype:
            return "New instances"
        return None
    if kind == "c":
        if gk == "c" and gtype == ttype and any(_entry_key(e) == _entry_key(tentry) for e in gentries):
            return "New instances"
        return None
    if gk != kind:
        return None
    hit = gtype == ttype and any(_entry_key(e) == _entry_key(tentry) for e in gentries)
    via = (not hit and kind == "m" and gtype in res.supertypes(ttype)
           and any(res.same_params(e, tentry, gtype, ttype) for e in gentries))   # a base method the target overrides
    over = (not hit and not via and kind == "m" and ttype in res.supertypes(gtype)
            and any(res.same_params(e, tentry, gtype, ttype) for e in gentries))  # a method overriding the target
    if not hit and not via and not over:
        return None
    if role == "import":
        return "Imports and packages"
    if kind == "m":
        if over:
            return "Calls of overriding methods"
        return ("Method references" if role == "mref" else "Calls") if hit else "Calls through a base type"
    return "Writes" if role == "write" else "Reads and other references"


def declaration_at(out: dict, line: int, col: int, word: str):
    """The declaration whose name is at (line, col) in a file's facts: ("t" | "m" | "f" | "c", idx, entry)."""
    for i, t in enumerate(out["types"]):
        if t["line"] == line and t["col"] <= col <= t["col"] + len(word) and t["k"].rsplit(".", 1)[-1] == word:
            return ("t", i, None)
        for fname, e in t["f"].items():
            if fname == word and e[-2] == line and e[-1] <= col <= e[-1] + len(word):
                return ("f", i, e)
        for mname, es in t["m"].items():
            for e in es:
                if e[-2] == line and e[-1] <= col <= e[-1] + len(word):
                    if mname == word:
                        return ("m", i, e)
                    if mname == "<init>":
                        return ("c", i, e)
    return None
