"""The semantics pack "java.concurrent" (nspace.semantics/1): CompletableFuture as futures (static.md's table),
executors, threads and timers as tasks, java.util collections as containers, functional interfaces, and the JDK
calls that mean nothing for the order of execution."""

CF = r"java/util/concurrent/(CompletableFuture|CompletionStage)"
COLL = r"java/util/(concurrent/)?[A-Za-z]*(List|Set|Map|Queue|Deque|Collection|Vector|Stack|Iterable)"
A = "(Async)?"

PACK = {
    "schema": "nspace.semantics/1",
    "name": "java.concurrent",
    "language": "java",
    "description": "java.util.concurrent: CompletableFuture stages, executors, threads, timers; java.util collections",
    "analyze": {
        "functional": [r"java/lang/Runnable", r"java/util/concurrent/Callable", r"java/util/function/[A-Za-z]+",
                       r"java/util/Comparator"],
        "ignore": [r"org/slf4j/.*", r"java/util/logging/.*", r"java/lang/System\.Logger.*", r"java/lang/(String|StringBuilder|StringBuffer)\..*",
                   r"java/lang/(Integer|Long|Short|Byte|Boolean|Double|Float|Character|Math|StrictMath)\..*",
                   r"java/lang/Object\.(toString|hashCode|equals|getClass)", r"java/util/Objects\.(toString|hash|hashCode|equals)",
                   r"java/lang/Throwable\..*", r"java/lang/Thread\.(start|join|interrupt|interrupted|isInterrupted|isAlive|setDaemon|setName|getName|setPriority|setUncaughtExceptionHandler|currentThread|sleep|onSpinWait|yield)", r"java/lang/(System)\.(nanoTime|currentTimeMillis|identityHashCode)"],
    },
    "futures": {
        "types": [r"java/util/concurrent/(CompletableFuture|CompletionStage|Future)"],
        "ops": [
            {"id": "cf.complete", "call": CF + r"\.(complete|obtrudeValue)", "op": "complete", "value": 0},
            {"id": "cf.completeAsync", "call": CF + r"\.completeAsync", "op": "async", "fn": 0, "note": "completes the receiver with the supplier's result"},
            {"id": "cf.fail", "call": CF + r"\.(completeExceptionally|obtrudeException|cancel)", "op": "fail"},
            {"id": "cf.completed", "call": CF + r"\.(completedFuture|completedStage)", "op": "completed"},
            {"id": "cf.failed", "call": CF + r"\.(failedFuture|failedStage)", "op": "failed"},
            {"id": "cf.timeout", "call": CF + r"\.(orTimeout|completeOnTimeout)", "op": "timeout"},
            {"id": "cf.then", "call": CF + rf"\.(thenApply|thenAccept|thenRun){A}", "op": "callback", "fn": 0, "on": "normal", "result": "value"},
            {"id": "cf.handle", "call": CF + rf"\.handle{A}", "op": "callback", "fn": 0, "on": "any", "result": "value", "failure_param": 1},
            {"id": "cf.whenComplete", "call": CF + rf"\.whenComplete{A}", "op": "callback", "fn": 0, "on": "any", "result": "same", "failure_param": 1},
            {"id": "cf.exceptionally", "call": CF + rf"\.exceptionally{A}", "op": "callback", "fn": 0, "on": "failure", "result": "value"},
            {"id": "cf.compose", "call": CF + rf"\.thenCompose{A}", "op": "callback", "fn": 0, "on": "normal", "result": "compose"},
            {"id": "cf.exceptionallyCompose", "call": CF + rf"\.exceptionallyCompose{A}", "op": "callback", "fn": 0, "on": "failure", "result": "compose"},
            {"id": "cf.both", "call": CF + rf"\.(thenCombine|thenAcceptBoth|runAfterBoth){A}", "op": "callback", "fn": 1, "on": "normal", "result": "value", "other": 0},
            {"id": "cf.either", "call": CF + rf"\.(applyToEither|acceptEither|runAfterEither){A}", "op": "either", "fn": 1, "other": 0},
            {"id": "cf.allOf", "call": CF + r"\.allOf", "op": "all", "array": 0},
            {"id": "cf.anyOf", "call": CF + r"\.anyOf", "op": "any", "array": 0},
            {"id": "cf.async", "call": CF + r"\.(supplyAsync|runAsync)", "op": "async", "fn": 0},
            {"id": "cf.join", "call": r"java/util/concurrent/(CompletableFuture|Future)\.(join|get)", "op": "join"},
            {"id": "cf.query", "call": r"java/util/concurrent/(CompletableFuture|Future)\.(isDone|getNow|state|isCompletedExceptionally|isCancelled|resultNow|exceptionNow|getNumberOfDependents)", "op": "none"},
            {"id": "cf.same", "call": CF + r"\.(toCompletableFuture|minimalCompletionStage|copy)", "op": "same"},
        ],
    },
    "tasks": [
        {"id": "jdk.executor", "call": r"java/util/concurrent/(Executor|ExecutorService|ScheduledExecutorService|ThreadPoolExecutor|ScheduledThreadPoolExecutor|ForkJoinPool|AbstractExecutorService)\.(execute|submit|schedule)", "task": 0},
        {"id": "jdk.periodic", "call": r"java/util/concurrent/(ScheduledExecutorService|ScheduledThreadPoolExecutor)\.(scheduleAtFixedRate|scheduleWithFixedDelay)", "task": 0, "periodic": True},
        {"id": "jdk.thread", "call": r"java/lang/Thread\.<init>", "task": {"type": r"java/lang/Runnable"}},
        {"id": "jdk.thread.virtual", "call": r"java/lang/Thread\.startVirtualThread", "task": 0},
        {"id": "jdk.timer", "call": r"java/util/Timer\.schedule", "task": 0},
        {"id": "jdk.timer.periodic", "call": r"java/util/Timer\.scheduleAtFixedRate", "task": 0, "periodic": True},
    ],
    "containers": [
        {"id": "coll.new", "call": COLL + r"\.<init>", "op": "new"},
        {"id": "coll.of", "call": r"java/util/(List|Set|Map|Arrays|Collections)\.(of|ofEntries|copyOf|asList|singletonList|singleton|singletonMap|unmodifiable[A-Za-z]+|synchronized[A-Za-z]+)", "op": "new"},
        {"id": "coll.put", "call": COLL + r"\.(add|addFirst|addLast|offer|offerFirst|offerLast|push|put|putIfAbsent|set|addElement)", "op": "put"},
        {"id": "coll.addAll", "call": COLL + r"\.(addAll|putAll)", "op": "copy", "args": [0]},
        {"id": "coll.get", "call": COLL + r"\.(get|poll|pollFirst|pollLast|peek|peekFirst|peekLast|remove|removeFirst|removeLast|take|first|last|pop|element|firstElement|lastElement|elementAt|getFirst|getLast)", "op": "get"},
        {"id": "coll.getOrDefault", "call": COLL + r"\.getOrDefault", "op": "get", "args": [1]},
        {"id": "coll.compute", "call": COLL + r"\.(computeIfAbsent|compute|computeIfPresent|merge)", "op": "get"},
        {"id": "coll.view", "call": COLL + r"\.(iterator|listIterator|values|keySet|entrySet|stream|parallelStream|subList|toArray|descendingIterator|spliterator|headMap|tailMap|subMap|descendingMap|navigableKeySet)", "op": "view"},
        {"id": "coll.iter", "call": r"java/util/(Iterator|ListIterator|Enumeration|Map\$Entry)\.(next|previous|nextElement|getValue|getKey)", "op": "get"},
        {"id": "coll.each", "call": COLL + r"\.(forEach|removeIf|replaceAll)", "op": "each", "fn": 0},
        {"id": "stream.each", "call": r"java/util/stream/Stream\.(forEach|forEachOrdered|map|filter|flatMap|peek|anyMatch|allMatch|noneMatch)", "op": "each", "fn": 0},
        {"id": "stream.view", "call": r"java/util/stream/(Stream|Collectors)\.(collect|toList|findFirst|findAny|sorted|distinct|limit|skip|toArray|map|filter|peek|flatMap)", "op": "view"},
        {"id": "optional.view", "call": r"java/util/Optional\.(of|ofNullable|get|orElse|orElseThrow|orElseGet)", "op": "view"},
        {"id": "objects.same", "call": r"java/util/Objects\.(requireNonNull|requireNonNullElse)", "op": "view", "args": [0]},
    ],
}
