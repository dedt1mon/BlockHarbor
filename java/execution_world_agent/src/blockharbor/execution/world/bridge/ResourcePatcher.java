package blockharbor.execution.world.bridge;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/** Exact wrappers retain original method code, branch targets, and exception tables. */
public final class ResourcePatcher {
    public static final String SERVER = "net/minecraft/server/MinecraftServer";
    public static final String LOAD = "net/minecraft/server/ReloadableServerResources";
    public static final String STARTED = "net/neoforged/neoforge/event/server/ServerStartedEvent";
    public static final String STOPPED = "net/neoforged/neoforge/event/server/ServerStoppedEvent";
    public static final String RELOAD_DESCRIPTOR = "(Ljava/util/Collection;)Ljava/util/concurrent/CompletableFuture;";
    public static final String LOAD_DESCRIPTOR = "(Lnet/minecraft/server/packs/resources/ResourceManager;"
            + "Lnet/minecraft/core/LayeredRegistryAccess;Lnet/minecraft/world/flag/FeatureFlagSet;"
            + "Lnet/minecraft/commands/Commands$CommandSelection;ILjava/util/concurrent/Executor;"
            + "Ljava/util/concurrent/Executor;)Ljava/util/concurrent/CompletableFuture;";
    public static final String RELOAD_DELEGATE = "blockharbor$reloadResources$original";
    public static final String LOAD_DELEGATE = "blockharbor$loadResources$original";
    private static final String HOOK = "blockharbor/execution/world/bridge/ResourceHooks";
    private static final String FUTURE = "java/util/concurrent/CompletableFuture";
    private static final String ACCEPT = "(Ljava/util/function/Consumer;Ljava/util/concurrent/Executor;)Ljava/util/concurrent/CompletableFuture;";
    private static final String OBSERVED_ACCEPT = "(Ljava/util/concurrent/CompletableFuture;Ljava/util/function/Consumer;"
            + "Ljava/util/concurrent/Executor;)Ljava/util/concurrent/CompletableFuture;";
    private static final String EVENT_DESCRIPTOR = "(Lnet/minecraft/server/MinecraftServer;)V";

    private ResourcePatcher() { }

    public static byte[] rewrite(byte[] original, String target) throws Exception {
        return rewrite(original, target, false);
    }

    static byte[] rewrite(byte[] original, String target, boolean kube) throws Exception {
        boolean load = target.equals(LOAD), reload = target.equals(SERVER);
        boolean event = target.equals(STARTED) || target.equals(STOPPED);
        if (!load && !reload && !event) throw invalid();
        try (DataInputStream input = new DataInputStream(new ByteArrayInputStream(original))) {
            if (input.readInt() != 0xCAFEBABE || input.readUnsignedShort() != 0 || input.readUnsignedShort() != 65) throw invalid();
            Pool pool = new Pool(input);
            int poolEnd = original.length - input.available();
            byte[] body = input.readAllBytes();
            try (DataInputStream data = new DataInputStream(new ByteArrayInputStream(body))) {
                data.readUnsignedShort();
                if (!target.equals(pool.className(data.readUnsignedShort()))) throw invalid();
                int parent = data.readUnsignedShort();
                if (event && !"net/neoforged/neoforge/event/server/ServerLifecycleEvent".equals(pool.className(parent))) throw invalid();
                data.skipNBytes(2L * data.readUnsignedShort());
                int fields = data.readUnsignedShort();
                for (int i = 0; i < fields; i++) member(data);
                int methodsOffset = body.length - data.available();
                int count = data.readUnsignedShort();
                if (count < 1 || count >= 65535) throw invalid();
                List<Member> methods = new ArrayList<>();
                String name = load ? "loadResources" : reload ? "reloadResources" : "<init>";
                String descriptor = load ? LOAD_DESCRIPTOR : reload ? RELOAD_DESCRIPTOR : EVENT_DESCRIPTOR;
                String delegate = load ? LOAD_DELEGATE : RELOAD_DELEGATE;
                boolean found = false;
                for (int i = 0; i < count; i++) {
                    Member value = member(data);
                    if (pool.string(value.name()).equals(delegate)) throw invalid();
                    if (pool.string(value.name()).equals(name) && pool.string(value.descriptor()).equals(descriptor)) {
                        if (found || value.flags() != (load ? 9 : 1)) throw invalid();
                        found = true;
                        Attribute code = value.code(pool);
                        if (event) {
                            byte[] changed = eventCode(code.bytes(), pool, target.equals(STARTED) ? "started" : "stopped");
                            methods.add(value.withCode(code.name(), changed));
                        } else {
                            byte[] changed = delegateCode(code.bytes(), pool, reload, kube);
                            methods.add(new Member(0x1002 | (load ? 8 : 0), pool.utf(delegate), value.descriptor(),
                                    value.withCode(code.name(), changed).attributes()));
                            byte[] wrapper = load ? loadWrapper(pool) : reloadWrapper(pool);
                            methods.add(value.withCode(code.name(), wrapper));
                        }
                    } else methods.add(value);
                }
                if (!found) throw invalid();
                byte[] suffix = data.readAllBytes();
                // Validate class attributes before preserving their unmodified bytes.
                try (DataInputStream attributes = new DataInputStream(new ByteArrayInputStream(suffix))) {
                    int number = attributes.readUnsignedShort();
                    for (int i = 0; i < number; i++) attribute(attributes);
                    if (attributes.available() != 0) throw invalid();
                }
                try (ByteArrayOutputStream buffer = new ByteArrayOutputStream(original.length + 2048);
                     DataOutputStream out = new DataOutputStream(buffer)) {
                    out.write(original, 0, 8); out.writeShort(pool.size());
                    out.write(original, 10, poolEnd - 10); out.write(pool.added.toByteArray());
                    out.write(body, 0, methodsOffset); out.writeShort(methods.size());
                    for (Member method : methods) method.write(out);
                    out.write(suffix); return buffer.toByteArray();
                }
            }
        }
    }

    private static byte[] delegateCode(byte[] code, Pool pool, boolean reload, boolean kube) throws Exception {
        byte[] changed = code.clone();
        try (DataInputStream in = new DataInputStream(new ByteArrayInputStream(code))) {
            int stack = in.readUnsignedShort(), locals = in.readUnsignedShort(), size = in.readInt();
            if (size != (reload ? kube ? 62 : 56 : kube ? 39 : 25) || locals != (reload ? 3 : 7)
                    || stack < (reload ? 3 : kube ? 8 : 7)) throw invalid();
            byte[] instructions = in.readNBytes(size);
            if (instructions.length != size || instructions[size - 1] != (byte) 176) throw invalid();
            if (reload) {
                if (instructions[28] != (byte) 182 || instructions[31] != 77 || instructions[54] != 44
                        || instructions[36] != (byte) 153 || instructions[37] != 0 || instructions[38] != 18
                        || !pool.method(u2(instructions, 29), FUTURE, "thenAcceptAsync", ACCEPT)) throw invalid();
                if (kube && (instructions[55] != 42 || instructions[56] != 43 || instructions[57] != 1 || instructions[58] != (byte) 183
                        || !(pool.method(u2(instructions, 59), SERVER, "handler$zba000$kjs$endResourceReload",
                                "(Ljava/util/Collection;Lorg/spongepowered/asm/mixin/injection/callback/CallbackInfoReturnable;)V")
                            || pool.method(u2(instructions, 59), SERVER, "handler$zzp000$kjs$endResourceReload",
                                "(Ljava/util/Collection;Lorg/spongepowered/asm/mixin/injection/callback/CallbackInfoReturnable;)V")))) throw invalid();
                int reference = pool.methodRef(HOOK, "thenAccept", OBSERVED_ACCEPT);
                changed[8 + 28] = (byte) 184;
                changed[8 + 29] = (byte) (reference >>> 8); changed[8 + 30] = (byte) reference;
            } else {
                int offset = kube ? 35 : 21;
                if (instructions[offset] != (byte) 182 || !pool.method(u2(instructions, offset + 1), FUTURE, "thenCompose",
                        "(Ljava/util/function/Function;)Ljava/util/concurrent/CompletableFuture;")) throw invalid();
                String injected = LOAD_DESCRIPTOR.replace(")Ljava/util/concurrent/CompletableFuture;",
                        "Lorg/spongepowered/asm/mixin/injection/callback/CallbackInfoReturnable;)V");
                if (kube && (instructions[10] != 1 || instructions[11] != (byte) 184
                        || !(pool.method(u2(instructions, 12), LOAD, "handler$zbc000$injectKubeJSPacks", injected)
                            || pool.method(u2(instructions, 12), LOAD, "handler$zbb000$injectKubeJSPacks", injected)))) throw invalid();
            }
        }
        return changed;
    }

    private static byte[] loadWrapper(Pool pool) throws Exception {
        try (ByteArrayOutputStream code = new ByteArrayOutputStream(); DataOutputStream out = new DataOutputStream(code)) {
            for (int opcode : new int[] {42, 43, 44, 45, 21, 4, 25, 5, 25, 6}) out.writeByte(opcode);
            invoke(out, 184, pool.methodRef(LOAD, LOAD_DELEGATE, LOAD_DESCRIPTOR));
            out.writeByte(89); out.writeByte(42);
            invoke(out, 184, pool.methodRef(HOOK, "loaded", "(Ljava/util/concurrent/CompletableFuture;Ljava/lang/Object;)V"));
            out.writeByte(176);
            return code(7, 7, code.toByteArray(), new byte[] {0, 0}, List.of());
        }
    }

    private static byte[] reloadWrapper(Pool pool) throws Exception {
        try (ByteArrayOutputStream code = new ByteArrayOutputStream(); DataOutputStream out = new DataOutputStream(code)) {
            out.writeByte(42); invoke(out, 184, pool.methodRef(HOOK, "enter", "(Ljava/lang/Object;)Ljava/lang/Object;"));
            out.writeByte(77); out.writeByte(42); out.writeByte(43);
            invoke(out, 183, pool.methodRef(SERVER, RELOAD_DELEGATE, RELOAD_DESCRIPTOR));
            out.writeByte(78); out.writeByte(44); out.writeByte(45);
            invoke(out, 184, pool.methodRef(HOOK, "returned", "(Ljava/lang/Object;Ljava/lang/Object;)V"));
            out.writeByte(44); invoke(out, 184, pool.methodRef(HOOK, "exit", "(Ljava/lang/Object;)V"));
            out.writeByte(45); out.writeByte(176);
            int handler = code.size();
            if (handler != 22) throw invalid();
            out.writeByte(78); out.writeByte(44); out.writeByte(45);
            invoke(out, 184, pool.methodRef(HOOK, "thrown", "(Ljava/lang/Object;Ljava/lang/Object;)V"));
            out.writeByte(44); invoke(out, 184, pool.methodRef(HOOK, "exit", "(Ljava/lang/Object;)V"));
            out.writeByte(45); out.writeByte(191);
            ByteArrayOutputStream table = new ByteArrayOutputStream(), frames = new ByteArrayOutputStream();
            try (DataOutputStream exceptions = new DataOutputStream(table); DataOutputStream frame = new DataOutputStream(frames)) {
                exceptions.writeShort(1); exceptions.writeShort(5); exceptions.writeShort(11);
                exceptions.writeShort(handler); exceptions.writeShort(pool.clazz("java/lang/Throwable"));
                frame.writeShort(1); frame.writeByte(255); frame.writeShort(handler); frame.writeShort(3);
                for (String local : List.of(SERVER, "java/util/Collection", "java/lang/Object")) {
                    frame.writeByte(7); frame.writeShort(pool.clazz(local));
                }
                frame.writeShort(1); frame.writeByte(7); frame.writeShort(pool.clazz("java/lang/Throwable"));
            }
            return code(2, 4, code.toByteArray(), table.toByteArray(),
                    List.of(new Attribute(pool.utf("StackMapTable"), frames.toByteArray())));
        }
    }

    private static byte[] eventCode(byte[] original, Pool pool, String callback) throws Exception {
        try (DataInputStream in = new DataInputStream(new ByteArrayInputStream(original))) {
            int stack = in.readUnsignedShort(), locals = in.readUnsignedShort(), size = in.readInt();
            byte[] before = in.readNBytes(size);
            if (size != 6 || stack != 2 || locals != 2 || before.length != 6
                    || before[0] != 42 || before[1] != 43 || before[2] != (byte) 183 || before[5] != (byte) 177
                    || !pool.method(u2(before, 3), "net/neoforged/neoforge/event/server/ServerLifecycleEvent", "<init>", EVENT_DESCRIPTOR)
                    || in.readUnsignedShort() != 0) throw invalid();
            int count = in.readUnsignedShort();
            if (count > 32) throw invalid();
            List<Attribute> attributes = new ArrayList<>();
            for (int i = 0; i < count; i++) {
                Attribute attribute = attribute(in);
                boolean line = pool.string(attribute.name()).equals("LineNumberTable");
                boolean variable = List.of("LocalVariableTable", "LocalVariableTypeTable").contains(pool.string(attribute.name()));
                if (!line && !variable) throw invalid();
                try (DataInputStream rows = new DataInputStream(new ByteArrayInputStream(attribute.bytes()));
                     ByteArrayOutputStream buffer = new ByteArrayOutputStream(); DataOutputStream changed = new DataOutputStream(buffer)) {
                    int entries = rows.readUnsignedShort();
                    if (attribute.bytes().length != 2 + entries * (line ? 4 : 10)) throw invalid();
                    changed.writeShort(entries);
                    for (int row = 0; row < entries; row++) {
                        int start = rows.readUnsignedShort();
                        if (start >= 6) throw invalid();
                        int shifted = start == 5 ? 9 : start;
                        changed.writeShort(shifted);
                        if (line) changed.writeShort(rows.readUnsignedShort());
                        else {
                            int end = start + rows.readUnsignedShort();
                            if (end > 6) throw invalid();
                            changed.writeShort((end > 5 ? end + 4 : end) - shifted);
                            changed.writeShort(rows.readUnsignedShort()); changed.writeShort(rows.readUnsignedShort());
                            changed.writeShort(rows.readUnsignedShort());
                        }
                    }
                    attributes.add(new Attribute(attribute.name(), buffer.toByteArray()));
                }
            }
            if (in.available() != 0) throw invalid();
            try (ByteArrayOutputStream buffer = new ByteArrayOutputStream(); DataOutputStream changed = new DataOutputStream(buffer)) {
                changed.write(before, 0, 5); changed.writeByte(43);
                invoke(changed, 184, pool.methodRef(HOOK, callback, "(Ljava/lang/Object;)V")); changed.writeByte(177);
                return code(stack, locals, buffer.toByteArray(), new byte[] {0, 0}, attributes);
            }
        }
    }

    private static byte[] code(int stack, int locals, byte[] code, byte[] handlers, List<Attribute> attributes) throws Exception {
        try (ByteArrayOutputStream buffer = new ByteArrayOutputStream(); DataOutputStream out = new DataOutputStream(buffer)) {
            out.writeShort(stack); out.writeShort(locals); out.writeInt(code.length); out.write(code); out.write(handlers);
            out.writeShort(attributes.size()); for (Attribute attribute : attributes) attribute.write(out);
            return buffer.toByteArray();
        }
    }

    private record Attribute(int name, byte[] bytes) {
        void write(DataOutputStream out) throws Exception { out.writeShort(name); out.writeInt(bytes.length); out.write(bytes); }
    }
    private record Member(int flags, int name, int descriptor, List<Attribute> attributes) {
        Attribute code(Pool pool) {
            List<Attribute> matches = attributes.stream().filter(value -> pool.string(value.name()).equals("Code")).toList();
            if (matches.size() != 1) throw invalid();
            return matches.getFirst();
        }
        Member withCode(int index, byte[] changed) {
            return new Member(flags, name, descriptor, attributes.stream()
                    .map(value -> value.name() == index ? new Attribute(index, changed) : value).toList());
        }
        void write(DataOutputStream out) throws Exception {
            out.writeShort(flags); out.writeShort(name); out.writeShort(descriptor); out.writeShort(attributes.size());
            for (Attribute value : attributes) value.write(out);
        }
    }
    private static Member member(DataInputStream in) throws Exception {
        int flags = in.readUnsignedShort(), name = in.readUnsignedShort(), descriptor = in.readUnsignedShort();
        int count = in.readUnsignedShort(); List<Attribute> attributes = new ArrayList<>();
        for (int i = 0; i < count; i++) attributes.add(attribute(in));
        return new Member(flags, name, descriptor, attributes);
    }
    private static Attribute attribute(DataInputStream in) throws Exception {
        int name = in.readUnsignedShort(), size = in.readInt();
        if (size < 0 || size > in.available()) throw invalid();
        return new Attribute(name, in.readNBytes(size));
    }

    private static final class Pool {
        private final String[] strings;
        private final int[] tags, left, right;
        private final ByteArrayOutputStream added = new ByteArrayOutputStream();
        private final DataOutputStream output = new DataOutputStream(added);
        private final Map<String, Integer> cache = new HashMap<>();
        private int size;
        Pool(DataInputStream in) throws Exception {
            size = in.readUnsignedShort(); if (size < 1) throw invalid();
            strings = new String[size]; tags = new int[size]; left = new int[size]; right = new int[size];
            for (int i = 1; i < size; i++) {
                int tag = tags[i] = in.readUnsignedByte();
                switch (tag) {
                    case 1 -> strings[i] = in.readUTF();
                    case 3, 4 -> in.readInt();
                    case 5, 6 -> { in.readLong(); if (++i == size) throw invalid(); }
                    case 7, 8, 16, 19, 20 -> left[i] = in.readUnsignedShort();
                    case 9, 10, 11, 12, 17, 18 -> { left[i] = in.readUnsignedShort(); right[i] = in.readUnsignedShort(); }
                    case 15 -> { in.readUnsignedByte(); in.readUnsignedShort(); }
                    default -> throw invalid();
                }
            }
        }
        String string(int index) {
            if (index <= 0 || index >= strings.length || tags[index] != 1) throw invalid();
            return strings[index];
        }
        String className(int index) {
            if (index <= 0 || index >= tags.length || tags[index] != 7) throw invalid();
            return string(left[index]);
        }
        boolean method(int index, String owner, String name, String descriptor) {
            if (index <= 0 || index >= tags.length || tags[index] != 10) return false;
            int pair = right[index];
            return pair > 0 && pair < tags.length && tags[pair] == 12 && owner.equals(className(left[index]))
                    && name.equals(string(left[pair])) && descriptor.equals(string(right[pair]));
        }
        int utf(String value) throws Exception {
            for (int i = 1; i < strings.length; i++) if (value.equals(strings[i])) return i;
            String key = "U:" + value; Integer previous = cache.get(key); if (previous != null) return previous;
            int index = allocate(); output.writeByte(1); output.writeUTF(value); cache.put(key, index); return index;
        }
        int clazz(String name) throws Exception {
            for (int i = 1; i < tags.length; i++) if (tags[i] == 7 && name.equals(className(i))) return i;
            String key = "C:" + name; Integer previous = cache.get(key); if (previous != null) return previous;
            int text = utf(name), index = allocate(); output.writeByte(7); output.writeShort(text); cache.put(key, index); return index;
        }
        int methodRef(String owner, String name, String descriptor) throws Exception {
            for (int i = 1; i < tags.length; i++) if (method(i, owner, name, descriptor)) return i;
            String key = "M:" + owner + ":" + name + ":" + descriptor;
            Integer previous = cache.get(key); if (previous != null) return previous;
            int type = clazz(owner), n = utf(name), d = utf(descriptor), pair = allocate();
            output.writeByte(12); output.writeShort(n); output.writeShort(d);
            int index = allocate(); output.writeByte(10); output.writeShort(type); output.writeShort(pair);
            cache.put(key, index); return index;
        }
        int allocate() { if (size >= 65535) throw invalid(); return size++; }
        int size() { return size; }
    }

    private static int u2(byte[] code, int offset) { return (code[offset] & 255) << 8 | code[offset + 1] & 255; }
    private static void invoke(DataOutputStream out, int opcode, int reference) throws Exception {
        out.writeByte(opcode); out.writeShort(reference);
    }
    private static IllegalArgumentException invalid() { return new IllegalArgumentException("Unsupported resource-observer class shape"); }
}
