// Facts about compiled Java code for nspace's execution graphs, read with IBM WALA (bytecode -> SSA IR).
//
//   java -cp <wala jars>:<this> Extract request.json
//
// request: {"app": [classes dirs or jars], "lib": [jars], "out": "facts.jsonl.gz", "skip_calls": [class prefixes]}
// out (gzip, one JSON object per line):
//   {"t":"class","n":"org/x/A","sup":"org/x/B","ifs":[...],"src":"A.java","flags":["interface","abstract"],
//    "ann":[{"t":"org/x/Ann","v":{"value":"..."}}]}
//   {"t":"method","id":"org/x/A.run(I)V","c":"org/x/A","n":"run","d":"(I)V","l":[first,last],"flags":[...],
//    "ann":[...],"ret":[origins of returned values],"calls":[[pc,line,target,kind,[origins of receiver+args],result?],...]}
//   {"t":"done","classes":N,"methods":N,"errors":N,"ms":N}
//
// An origin says where a value comes from, inside the method (SSA def): "L:<impl method>|<interface>" a lambda or
// method reference, "N:<type>" new, "C:<pc>" the result of the call at pc, "F:<class>.<field>" a field read,
// "P:<i>" parameter i (0 = this for instance methods), "K:<type>" a class literal, "S:<text>" a string constant,
// "T:<type>" a cast of something unknown, "0" null, "#" a number, "A" an array element, "?" unknown;
// a list of origins: a phi (one of them).
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.google.gson.stream.JsonWriter;
import com.ibm.wala.classLoader.BinaryDirectoryTreeModule;
import com.ibm.wala.classLoader.IBytecodeMethod;
import com.ibm.wala.classLoader.IClass;
import com.ibm.wala.classLoader.IMethod;
import com.ibm.wala.classLoader.PhantomClass;
import com.ibm.wala.classLoader.ShrikeClass;
import com.ibm.wala.ipa.callgraph.AnalysisScope;
import com.ibm.wala.ipa.callgraph.impl.Everywhere;
import com.ibm.wala.ipa.cha.ClassHierarchyFactory;
import com.ibm.wala.ipa.cha.IClassHierarchy;
import com.ibm.wala.ssa.DefUse;
import com.ibm.wala.ssa.DefaultIRFactory;
import com.ibm.wala.ssa.IR;
import com.ibm.wala.ssa.SSAAbstractInvokeInstruction;
import com.ibm.wala.ssa.SSAArrayLoadInstruction;
import com.ibm.wala.ssa.SSACheckCastInstruction;
import com.ibm.wala.ssa.SSAGetInstruction;
import com.ibm.wala.ssa.SSAInstruction;
import com.ibm.wala.ssa.SSAInvokeDynamicInstruction;
import com.ibm.wala.ssa.SSALoadMetadataInstruction;
import com.ibm.wala.ssa.SSANewInstruction;
import com.ibm.wala.ssa.SSAOptions;
import com.ibm.wala.ssa.SSAPhiInstruction;
import com.ibm.wala.ssa.SSAReturnInstruction;
import com.ibm.wala.ssa.SymbolTable;
import com.ibm.wala.shrike.shrikeCT.ConstantPoolParser;
import com.ibm.wala.types.ClassLoaderReference;
import com.ibm.wala.types.MethodReference;
import com.ibm.wala.types.TypeName;
import com.ibm.wala.types.TypeReference;
import com.ibm.wala.types.annotations.Annotation;

import java.io.BufferedWriter;
import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStreamWriter;
import java.io.StringWriter;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Collection;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.jar.JarFile;
import java.util.zip.GZIPOutputStream;

public class Extract {
  static List<String> skipCalls = new ArrayList<>();

  public static void main(String[] argv) throws Exception {
    long t0 = System.currentTimeMillis();
    JsonObject req = JsonParser.parseString(Files.readString(new File(argv[0]).toPath())).getAsJsonObject();
    for (JsonElement e : arr(req, "skip_calls")) skipCalls.add(e.getAsString());

    AnalysisScope scope = AnalysisScope.createJavaAnalysisScope();
    scope.addJDKModuleToScope("java.base");
    ClassLoaderReference app = scope.getApplicationLoader();
    for (JsonElement e : arr(req, "app")) add(scope, app, new File(e.getAsString()));
    for (JsonElement e : arr(req, "lib")) add(scope, scope.getExtensionLoader(), new File(e.getAsString()));
    IClassHierarchy cha = ClassHierarchyFactory.makeWithPhantom(scope);
    System.err.println("hierarchy: " + cha.getNumberOfClasses() + " classes, " + (System.currentTimeMillis() - t0) + " ms");

    DefaultIRFactory irf = new DefaultIRFactory();
    SSAOptions opts = SSAOptions.defaultOptions();
    int classes = 0, methods = 0, errors = 0;
    try (Writer out = new BufferedWriter(new OutputStreamWriter(new GZIPOutputStream(
        new FileOutputStream(req.get("out").getAsString()), 1 << 16), StandardCharsets.UTF_8), 1 << 16)) {
      for (IClass c : cha) {
        if (!c.getClassLoader().getReference().equals(app) || c instanceof PhantomClass) continue;
        classes++;
        StringWriter sw = new StringWriter();
        JsonWriter w = new JsonWriter(sw);
        w.beginObject();
        w.name("t").value("class");
        w.name("n").value(name(c.getReference().getName()));
        // the names as written in the class file: a superclass from a library that is not in the scope stays known
        String sup = null;
        String[] ifs = new String[0];
        if (c instanceof ShrikeClass sc) {
          try { sup = sc.getReader().getSuperName(); ifs = sc.getReader().getInterfaceNames(); } catch (Exception ex) { /* none */ }
        } else {
          try { IClass s = c.getSuperclass(); if (s != null) sup = name(s.getReference().getName()); } catch (Exception ex) { /* missing */ }
        }
        if (sup != null) w.name("sup").value(sup);
        w.name("ifs").beginArray();
        for (String i : ifs) w.value(i);
        w.endArray();
        try { String src = c.getSourceFileName(); if (src != null) w.name("src").value(src); } catch (Exception ex) { /* none */ }
        w.name("flags").beginArray();
        if (c.isInterface()) w.value("interface");
        if (c.isAbstract()) w.value("abstract");
        if (c.isSynthetic()) w.value("synthetic");
        w.endArray();
        annotations(w, safeAnn(c));
        w.endObject();
        w.flush();
        out.write(sw.toString());
        out.write('\n');
        Collection<? extends IMethod> ms;
        try { ms = c.getDeclaredMethods(); } catch (Exception ex) { errors++; continue; }
        for (IMethod m : ms) {
          methods++;
          try {
            StringWriter mw = new StringWriter();
            method(new JsonWriter(mw), m, irf, opts);
            out.write(mw.toString());
            out.write('\n');
          } catch (Throwable ex) {
            errors++;
            if (errors < 20) System.err.println("method " + m.getSignature() + ": " + ex);
          }
        }
      }
      out.write("{\"t\":\"done\",\"classes\":" + classes + ",\"methods\":" + methods + ",\"errors\":" + errors
          + ",\"ms\":" + (System.currentTimeMillis() - t0) + "}\n");
    }
    System.err.println("facts: " + classes + " classes, " + methods + " methods, " + errors + " errors, "
        + (System.currentTimeMillis() - t0) + " ms");
  }

  static JsonArray arr(JsonObject o, String k) { return o.has(k) ? o.getAsJsonArray(k) : new JsonArray(); }

  static void add(AnalysisScope scope, ClassLoaderReference l, File f) throws Exception {
    if (f.isDirectory()) scope.addToScope(l, new BinaryDirectoryTreeModule(f));
    else if (f.getName().endsWith(".jar")) scope.addToScope(l, new JarFile(f));
  }

  static String name(TypeName n) {
    String s = n.toString();
    return s.startsWith("L") ? s.substring(1) : s;
  }

  static String type(TypeReference t) { return t == null ? "?" : name(t.getName()); }

  static String sig(MethodReference r) {
    return type(r.getDeclaringClass()) + "." + r.getName() + r.getDescriptor();
  }

  static Collection<Annotation> safeAnn(IClass c) { try { return c.getAnnotations(); } catch (Exception e) { return List.of(); } }

  static void annotations(JsonWriter w, Collection<Annotation> anns) throws Exception {
    if (anns == null || anns.isEmpty()) return;
    w.name("ann").beginArray();
    for (Annotation a : anns) {
      w.beginObject().name("t").value(type(a.getType()));
      Map<String, ?> args = a.getNamedArguments();
      if (args != null && !args.isEmpty()) {
        w.name("v").beginObject();
        for (Map.Entry<String, ?> e : args.entrySet()) {
          String v = String.valueOf(e.getValue());
          w.name(e.getKey()).value(v.length() > 200 ? v.substring(0, 200) : v);
        }
        w.endObject();
      }
      w.endObject();
    }
    w.endArray();
  }

  static void method(JsonWriter w, IMethod m, DefaultIRFactory irf, SSAOptions opts) throws Exception {
    w.beginObject();
    w.name("t").value("method");
    w.name("id").value(sig(m.getReference()));
    w.name("c").value(type(m.getDeclaringClass().getReference()));
    w.name("n").value(m.getName().toString());
    w.name("d").value(m.getDescriptor().toString());
    w.name("flags").beginArray();
    if (m.isStatic()) w.value("static");
    if (m.isAbstract()) w.value("abstract");
    if (m.isNative()) w.value("native");
    if (m.isSynthetic()) w.value("synthetic");
    if (m.isPrivate()) w.value("private");
    if (m.isBridge()) w.value("bridge");
    w.endArray();
    if (m instanceof IBytecodeMethod<?> bm) {
      try { annotations(w, bm.getAnnotations(true)); } catch (Exception e) { /* none */ }
    }
    if (m.isAbstract() || m.isNative() || !(m instanceof IBytecodeMethod<?>)) { w.endObject(); w.flush(); return; }
    IBytecodeMethod<?> bm = (IBytecodeMethod<?>) m;
    IR ir = irf.makeIR(m, Everywhere.EVERYWHERE, opts);
    DefUse du = new DefUse(ir);
    SymbolTable st = ir.getSymbolTable();
    int first = Integer.MAX_VALUE, last = -1;
    List<SSAAbstractInvokeInstruction> calls = new ArrayList<>();
    List<SSAReturnInstruction> rets = new ArrayList<>();
    for (SSAInstruction ins : ir.getInstructions()) {
      if (ins == null) continue;
      int line = line(bm, ins);
      if (line > 0) { first = Math.min(first, line); last = Math.max(last, line); }
      if (ins instanceof SSAAbstractInvokeInstruction inv && !(ins instanceof SSAInvokeDynamicInstruction)) calls.add(inv);
      if (ins instanceof SSAReturnInstruction r && r.getNumberOfUses() > 0) rets.add(r);
    }
    if (last > 0) w.name("l").beginArray().value(first).value(last).endArray();
    if (!rets.isEmpty() && !m.getReturnType().isPrimitiveType()) {
      w.name("ret").beginArray();
      Set<String> seen = new LinkedHashSet<>();
      for (SSAReturnInstruction r : rets) {
        Object o = origin(bm, du, st, r.getUse(0), 2);
        if (seen.add(String.valueOf(o))) write(w, o);
      }
      w.endArray();
    }
    w.name("calls").beginArray();
    for (SSAAbstractInvokeInstruction inv : calls) {
      MethodReference t = inv.getDeclaredTarget();
      String target = sig(t);
      w.beginArray();
      w.value(pc(bm, inv)).value(line(bm, inv)).value(target);
      w.value(inv.isStatic() ? "static" : inv.isDispatch() ? (inv.getCallSite().isInterface() ? "interface" : "virtual") : "special");
      boolean skip = false;
      for (String p : skipCalls) if (target.startsWith(p)) { skip = true; break; }
      w.beginArray();
      if (!skip) for (int i = 0; i < inv.getNumberOfUses(); i++) write(w, origin(bm, du, st, inv.getUse(i), 3));
      w.endArray();
      w.endArray();
    }
    w.endArray();
    w.endObject();
    w.flush();
  }

  static int pc(IBytecodeMethod<?> m, SSAInstruction ins) {
    try { return m.getBytecodeIndex(ins.iIndex()); } catch (Exception e) { return -1; }
  }

  static int line(IBytecodeMethod<?> m, SSAInstruction ins) {
    if (ins.iIndex() < 0) return -1;
    try { return m.getLineNumber(m.getBytecodeIndex(ins.iIndex())); } catch (Exception e) { return -1; }
  }

  static void write(JsonWriter w, Object o) throws Exception {
    if (o instanceof List<?> l) { w.beginArray(); for (Object x : l) w.value(String.valueOf(x)); w.endArray(); }
    else w.value(String.valueOf(o));
  }

  // where SSA value v comes from (see the header); a phi becomes a list
  static Object origin(IBytecodeMethod<?> m, DefUse du, SymbolTable st, int v, int depth) {
    if (v < 0) return "?";
    if (st.isParameter(v)) {
      int[] ps = st.getParameterValueNumbers();
      for (int i = 0; i < ps.length; i++) if (ps[i] == v) return "P:" + i;
    }
    if (st.isConstant(v)) {
      if (st.isNullConstant(v)) return "0";
      if (st.isStringConstant(v)) { String s = st.getStringValue(v); return "S:" + (s.length() > 120 ? s.substring(0, 120) : s); }
      return "#";
    }
    SSAInstruction d = du.getDef(v);
    if (d == null) return "?";
    if (d instanceof SSAInvokeDynamicInstruction dyn) return lambda(dyn);
    if (d instanceof SSANewInstruction n) return "N:" + type(n.getConcreteType());
    if (d instanceof SSAAbstractInvokeInstruction c) return "C:" + pc(m, c);
    if (d instanceof SSAGetInstruction g) return "F:" + type(g.getDeclaredField().getDeclaringClass()) + "." + g.getDeclaredField().getName();
    if (d instanceof SSALoadMetadataInstruction k && k.getToken() instanceof TypeReference tr) return "K:" + type(tr);
    if (d instanceof SSACheckCastInstruction cc) {
      Object in = origin(m, du, st, cc.getUse(0), depth);
      if ("?".equals(in) || in instanceof String s && s.startsWith("P:")) {
        TypeReference[] ts = cc.getDeclaredResultTypes();
        return ts.length > 0 ? "T:" + type(ts[0]) : in;
      }
      return in;
    }
    if (d instanceof SSAArrayLoadInstruction) return "A";
    if (d instanceof SSAPhiInstruction phi && depth > 0) {
      Set<String> out = new LinkedHashSet<>();
      for (int i = 0; i < phi.getNumberOfUses(); i++) {
        Object o = origin(m, du, st, phi.getUse(i), depth - 1);
        if (o instanceof List<?> l) for (Object x : l) out.add(String.valueOf(x)); else out.add(String.valueOf(o));
      }
      out.remove("?");
      if (out.size() == 1) return out.iterator().next();
      return out.isEmpty() ? "?" : new ArrayList<>(out);
    }
    return "?";
  }

  static String lambda(SSAInvokeDynamicInstruction dyn) {
    String iface = type(dyn.getDeclaredResultType());
    try {
      var bs = dyn.getBootstrap();
      if (bs != null && bs.callArgumentCount() > 1 && bs.methodClass().contains("LambdaMetafactory")) {
        ConstantPoolParser cp = bs.getCP();
        int h = bs.callArgumentIndex(1);
        return "L:" + cp.getCPHandleClass(h) + "." + cp.getCPHandleName(h) + cp.getCPHandleType(h) + "|" + iface;
      }
    } catch (Exception e) { if (System.getenv("NSPACE_EXTRACT_DEBUG") != null) e.printStackTrace(); }
    return "D:" + iface;     // another invokedynamic (string concatenation, records, ...)
  }
}
