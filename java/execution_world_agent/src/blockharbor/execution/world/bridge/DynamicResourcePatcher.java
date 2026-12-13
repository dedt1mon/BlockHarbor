package blockharbor.execution.world.bridge;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/** Small exact wrappers. Original consumers, callbacks and exception objects run once. */
public final class DynamicResourcePatcher {
    static final String DATA = "dev/latvian/mods/kubejs/script/data/GeneratedData";
    static final String VIRTUAL = "dev/latvian/mods/kubejs/script/data/VirtualResourcePack";
    static final String VIRTUAL_DATA = "dev/latvian/mods/kubejs/script/data/VirtualDataPack";
    static final String FILE = "dev/latvian/mods/kubejs/script/data/KubeFileResourcePack";
    static final String LAZY = "dev/latvian/mods/kubejs/util/Lazy";
    static final String RESOURCE = "net/minecraft/server/packs/resources/Resource";
    static final String MANAGER = "net/minecraft/server/packs/resources/MultiPackResourceManager";
    static final String LOCATION = "Lnet/minecraft/resources/ResourceLocation;";
    static final String PACK_LOOKUP = "(Lnet/minecraft/server/packs/PackType;" + LOCATION
            + ")Lnet/minecraft/server/packs/resources/IoSupplier;";
    private static final String HOOK = "blockharbor/execution/world/bridge/DynamicResourceHooks";
    private static final String PREFIX = "blockharbor$dynamic$";
    private static final String OBJECT = "java/lang/Object";
    private record Spec(String name, String descriptor, int kind, int arguments, boolean isStatic) { }
    // 1..4 manager lookups; 5 pack lookup; 6 generated map; 7 mutation;
    // 8 actual resource open; 9 real file supplier; 10 manager close.
    private static List<Spec> specs(String name) {
        return switch (name) {
            case MANAGER -> List.of(
                    new Spec("getResource", "(" + LOCATION + ")Ljava/util/Optional;", 1, 1, false),
                    new Spec("getResourceStack", "(" + LOCATION + ")Ljava/util/List;", 2, 1, false),
                    new Spec("listResources", "(Ljava/lang/String;Ljava/util/function/Predicate;)Ljava/util/Map;", 3, 2, false),
                    new Spec("listResourceStacks", "(Ljava/lang/String;Ljava/util/function/Predicate;)Ljava/util/Map;", 4, 2, false),
                    new Spec("close", "()V", 10, 0, false));
            case RESOURCE -> List.of(new Spec("open", "()Ljava/io/InputStream;", 8, 0, false));
            case VIRTUAL -> List.of(
                    new Spec("getResource", PACK_LOOKUP, 5, 2, false),
                    new Spec("add", "(L" + DATA + ";)V", 7, 1, false),
                    new Spec("reset", "()V", 7, 0, false),
                    new Spec("close", "()V", 7, 0, false));
            case FILE -> List.of(
                    new Spec("getResource", PACK_LOOKUP, 5, 2, false),
                    new Spec("getGenerated", "()Ljava/util/Map;", 6, 0, false),
                    new Spec("close", "()V", 7, 0, false),
                    new Spec("lambda$getGenerated$4", "(Ljava/nio/file/Path;)[B", 9, 1, true));
            case DATA -> List.of(new Spec("get", "()Ljava/io/InputStream;", 0, 0, false),
                    new Spec("<clinit>", "()V", 11, 0, true));
            default -> throw invalid();
        };
    }

    private DynamicResourcePatcher() { }

    public static byte[] rewrite(byte[] original, String target) throws Exception {
        List<Spec> expected = specs(target);
        try (DataInputStream input = new DataInputStream(new ByteArrayInputStream(original))) {
            if (input.readInt() != 0xCAFEBABE || input.readUnsignedShort() != 0 || input.readUnsignedShort() != 65) throw invalid();
            Pool pool = new Pool(input); int poolEnd = original.length - input.available();
            byte[] body = input.readAllBytes();
            try (DataInputStream data = new DataInputStream(new ByteArrayInputStream(body))) {
                data.readUnsignedShort();
                if (!target.equals(pool.className(data.readUnsignedShort()))) throw invalid();
                data.readUnsignedShort(); data.skipNBytes(2L * data.readUnsignedShort());
                int fields = data.readUnsignedShort(); for (int i = 0; i < fields; i++) member(data);
                int methodsOffset = body.length - data.available(), count = data.readUnsignedShort();
                if (count < 1 || count + expected.size() >= 65535) throw invalid();
                List<Member> methods = new ArrayList<>(); List<Spec> found = new ArrayList<>();
                for (int i = 0; i < count; i++) {
                    Member value = member(data); String name = pool.string(value.name());
                    if (name.startsWith(PREFIX)) throw invalid();
                    Spec spec = expected.stream().filter(row -> row.name().equals(name)
                            && row.descriptor().equals(pool.string(value.descriptor()))).findFirst().orElse(null);
                    if (spec == null) { methods.add(value); continue; }
                    if (found.contains(spec) || value.flags() != (spec.kind() == 11 ? 8 : spec.isStatic() ? 0x100a : 1)) throw invalid();
                    found.add(spec); Attribute code = value.code(pool);
                    if (spec.kind() == 0) methods.add(value.withCode(code.name(), generated(code.bytes(), pool)));
                    else if (spec.kind() == 11) methods.add(value.withCode(code.name(), controlInitializer(code.bytes(), pool)));
                    else {
                        methods.add(new Member(0x1002 | (spec.isStatic() ? 8 : 0), pool.utf(delegate(spec)),
                                value.descriptor(), value.attributes()));
                        methods.add(value.withCode(code.name(), wrapper(pool, target, spec)));
                    }
                }
                if (found.size() != expected.size()) throw invalid();
                byte[] suffix = data.readAllBytes();
                try (DataInputStream attributes = new DataInputStream(new ByteArrayInputStream(suffix))) {
                    int number = attributes.readUnsignedShort(); for (int i = 0; i < number; i++) attribute(attributes);
                    if (attributes.available() != 0) throw invalid();
                }
                try (ByteArrayOutputStream bytes = new ByteArrayOutputStream(original.length + 4096);
                     DataOutputStream out = new DataOutputStream(bytes)) {
                    out.write(original, 0, 8); out.writeShort(pool.size());
                    out.write(original, 10, poolEnd - 10); out.write(pool.added.toByteArray());
                    out.write(body, 0, methodsOffset); out.writeShort(methods.size());
                    for (Member method : methods) method.write(out); out.write(suffix); return bytes.toByteArray();
                }
            }
        }
    }

    private static String delegate(Spec spec) { return PREFIX + spec.name() + "$original"; }

    /** Observe the real pure constant recipe without evaluating its Supplier. */
    private static byte[] controlInitializer(byte[] original, Pool pool) throws Exception {
        try (DataInputStream in = new DataInputStream(new ByteArrayInputStream(original))) {
            int stack = in.readUnsignedShort(), locals = in.readUnsignedShort(), length = in.readInt();
            byte[] old = in.readNBytes(length);
            if (stack != 4 || locals != 0 || length != 67 || old.length != length
                    || old[14] != (byte) 184 || !pool.reference(u2(old, 15), 10, LAZY, "of",
                            "(Ljava/util/function/Supplier;)L" + LAZY + ";")
                    || old[17] != (byte) 183 || !pool.reference(u2(old, 18), 10, DATA, "<init>",
                            "(" + LOCATION + "Ljava/util/function/Supplier;)V")
                    || old[20] != (byte) 179 || !pool.reference(u2(old, 21), 9, DATA, "INTERNAL_RELOAD", "L" + DATA + ";")
                    || old[66] != (byte) 177 || in.readUnsignedShort() != 0) throw invalid();
            int attributes = in.readUnsignedShort();
            for (int i = 0; i < attributes; i++) attribute(in);
            if (in.available() != 0) throw invalid();
            try (ByteArrayOutputStream bytes = new ByteArrayOutputStream(); DataOutputStream out = new DataOutputStream(bytes)) {
                out.write(old, 0, 17); out.writeByte(89);
                invoke(out, 184, pool.methodRef(HOOK, "controlLazy", "(Ljava/lang/Object;)V"));
                out.write(old, 17, 49);
                invoke(out, 178, u2(old, 21));
                invoke(out, 184, pool.methodRef(HOOK, "control", "(Ljava/lang/Object;)V"));
                out.writeByte(177);
                // Keep final-field writes in the real <clinit>. Moving this body
                // into a renamed delegate would change JVM final-field rules.
                return code(5, 0, bytes.toByteArray(), new byte[] {0, 0}, List.of());
            }
        }
    }

    /** Keep the one original Supplier.get, including its original cast and exception. */
    private static byte[] generated(byte[] original, Pool pool) throws Exception {
        try (DataInputStream in = new DataInputStream(new ByteArrayInputStream(original))) {
            int stack = in.readUnsignedShort(), locals = in.readUnsignedShort(), length = in.readInt();
            byte[] old = in.readNBytes(length);
            if (stack != 3 || locals != 1 || length != 20 || old.length != length
                    || old[0] != (byte) 187 || !pool.className(u2(old, 1)).equals("java/io/ByteArrayInputStream")
                    || old[3] != 89 || old[4] != 42 || old[5] != (byte) 180
                    || !pool.reference(u2(old, 6), 9, DATA, "data", "Ljava/util/function/Supplier;")
                    || old[8] != (byte) 185
                    || !pool.reference(u2(old, 9), 11, "java/util/function/Supplier", "get", "()Ljava/lang/Object;")
                    || old[11] != 1 || old[12] != 0 || old[13] != (byte) 192
                    || !pool.className(u2(old, 14)).equals("[B") || old[16] != (byte) 183
                    || !pool.reference(u2(old, 17), 10, "java/io/ByteArrayInputStream", "<init>", "([B)V")
                    || old[19] != (byte) 176 || in.readUnsignedShort() != 0) throw invalid();
            int attributes = in.readUnsignedShort();
            for (int i = 0; i < attributes; i++) attribute(in);
            if (in.available() != 0) throw invalid();
            try (ByteArrayOutputStream bytes = new ByteArrayOutputStream(); DataOutputStream out = new DataOutputStream(bytes)) {
                out.writeByte(42); out.write(old, 4, 12);
                invoke(out, 184, pool.methodRef(HOOK, "generated", "(Ljava/lang/Object;[B)Ljava/io/InputStream;"));
                out.writeByte(176); return code(2, 1, bytes.toByteArray(), new byte[] {0, 0}, List.of());
            }
        }
    }

    private static byte[] wrapper(Pool pool, String target, Spec spec) throws Exception {
        if (spec.kind() == 7 || spec.kind() == 8) return guarded(pool, target, spec);
        try (ByteArrayOutputStream bytes = new ByteArrayOutputStream(); DataOutputStream out = new DataOutputStream(bytes)) {
            int first = spec.isStatic() ? 0 : 1, result = first + spec.arguments();
            if (spec.kind() == 10) {
                load(out, 0); invoke(out, 184, pool.methodRef(HOOK, "managerClosed", "(Ljava/lang/Object;)V"));
            }
            if (!spec.isStatic()) load(out, 0);
            for (int i = 0; i < spec.arguments(); i++) load(out, first + i);
            invoke(out, spec.isStatic() ? 184 : 183, pool.methodRef(target, delegate(spec), spec.descriptor()));
            if (spec.kind() == 10) {
                out.writeByte(177); return code(1, 1, bytes.toByteArray(), new byte[] {0, 0}, List.of());
            }
            save(out, result);
            if (spec.kind() <= 4) {
                load(out, 0); load(out, 1); load(out, result); out.writeByte(3 + spec.kind());
                invoke(out, 184, pool.methodRef(HOOK, "lookup", "(Ljava/lang/Object;Ljava/lang/Object;Ljava/lang/Object;I)V"));
            } else if (spec.kind() == 5) {
                load(out, 0); load(out, 1); load(out, 2); load(out, result);
                invoke(out, 184, pool.methodRef(HOOK, "owned", "(Ljava/lang/Object;Ljava/lang/Object;Ljava/lang/Object;Ljava/lang/Object;)V"));
            } else if (spec.kind() == 6) {
                load(out, 0); load(out, result);
                invoke(out, 184, pool.methodRef(HOOK, "ownedMap", "(Ljava/lang/Object;Ljava/lang/Object;)V"));
            } else if (spec.kind() == 9) {
                load(out, 0); load(out, result);
                invoke(out, 184, pool.methodRef(HOOK, "fileRead", "(Ljava/lang/Object;[B)V"));
            } else throw invalid();
            load(out, result); out.writeByte(176);
            return code(4, result + 1, bytes.toByteArray(), new byte[] {0, 0}, List.of());
        }
    }

    private static byte[] guarded(Pool pool, String target, Spec spec) throws Exception {
        boolean open = spec.kind() == 8;
        int token = spec.arguments() + 1, result = token + 1;
        try (ByteArrayOutputStream bytes = new ByteArrayOutputStream(); DataOutputStream out = new DataOutputStream(bytes)) {
            load(out, 0); invoke(out, 184, pool.methodRef(HOOK, open ? "begin" : "mutation", "(Ljava/lang/Object;)Ljava/lang/Object;"));
            save(out, token); int start = bytes.size();
            load(out, 0); for (int i = 1; i <= spec.arguments(); i++) load(out, i);
            invoke(out, 183, pool.methodRef(target, delegate(spec), spec.descriptor()));
            if (open) save(out, result);
            int end = bytes.size();
            load(out, token);
            if (open) load(out, result);
            invoke(out, 184, pool.methodRef(HOOK, open ? "returned" : "mutated",
                    open ? "(Ljava/lang/Object;Ljava/lang/Object;)V" : "(Ljava/lang/Object;)V"));
            if (open) load(out, result);
            out.writeByte(open ? 176 : 177);
            int handler = bytes.size();
            save(out, result); load(out, token);
            if (open) load(out, result);
            invoke(out, 184, pool.methodRef(HOOK, open ? "failed" : "mutated",
                    open ? "(Ljava/lang/Object;Ljava/lang/Object;)V" : "(Ljava/lang/Object;)V"));
            load(out, result); out.writeByte(191);
            ByteArrayOutputStream table = new ByteArrayOutputStream(), frames = new ByteArrayOutputStream();
            try (DataOutputStream exceptions = new DataOutputStream(table); DataOutputStream frame = new DataOutputStream(frames)) {
                exceptions.writeShort(1); exceptions.writeShort(start); exceptions.writeShort(end);
                exceptions.writeShort(handler); exceptions.writeShort(pool.clazz("java/lang/Throwable"));
                frame.writeShort(1); frame.writeByte(255); frame.writeShort(handler); frame.writeShort(token + 1);
                object(frame, pool, target);
                if (spec.arguments() == 1) object(frame, pool, DATA);
                object(frame, pool, OBJECT);
                frame.writeShort(1); object(frame, pool, "java/lang/Throwable");
            }
            return code(2, result + 1, bytes.toByteArray(), table.toByteArray(),
                    List.of(new Attribute(pool.utf("StackMapTable"), frames.toByteArray())));
        }
    }

    private static void object(DataOutputStream out, Pool pool, String type) throws Exception { out.writeByte(7); out.writeShort(pool.clazz(type)); }
    private static void load(DataOutputStream out, int local) throws Exception { if (local < 4) out.writeByte(42 + local); else { out.writeByte(25); out.writeByte(local); } }
    private static void save(DataOutputStream out, int local) throws Exception { if (local < 4) out.writeByte(75 + local); else { out.writeByte(58); out.writeByte(local); } }
    private static void invoke(DataOutputStream out, int opcode, int reference) throws Exception { out.writeByte(opcode); out.writeShort(reference); }
    private static int u2(byte[] bytes, int offset) { return (bytes[offset] & 255) << 8 | bytes[offset + 1] & 255; }
    private static byte[] code(int stack, int locals, byte[] code, byte[] handlers, List<Attribute> attributes) throws Exception {
        try (ByteArrayOutputStream bytes = new ByteArrayOutputStream(); DataOutputStream out = new DataOutputStream(bytes)) {
            out.writeShort(stack); out.writeShort(locals); out.writeInt(code.length); out.write(code); out.write(handlers);
            out.writeShort(attributes.size()); for (Attribute attribute : attributes) attribute.write(out); return bytes.toByteArray();
        }
    }
    private record Attribute(int name, byte[] bytes) {
        void write(DataOutputStream out) throws Exception { out.writeShort(name); out.writeInt(bytes.length); out.write(bytes); }
    }
    private record Member(int flags, int name, int descriptor, List<Attribute> attributes) {
        Attribute code(Pool pool) {
            List<Attribute> values = attributes.stream().filter(value -> pool.string(value.name()).equals("Code")).toList();
            if (values.size() != 1) throw invalid(); return values.getFirst();
        }
        Member withCode(int index, byte[] changed) { return new Member(flags, name, descriptor, attributes.stream()
                .map(value -> value.name() == index ? new Attribute(index, changed) : value).toList()); }
        void write(DataOutputStream out) throws Exception {
            out.writeShort(flags); out.writeShort(name); out.writeShort(descriptor); out.writeShort(attributes.size());
            for (Attribute attribute : attributes) attribute.write(out);
        }
    }
    private static Member member(DataInputStream in) throws Exception {
        int flags = in.readUnsignedShort(), name = in.readUnsignedShort(), descriptor = in.readUnsignedShort();
        int count = in.readUnsignedShort(); List<Attribute> attributes = new ArrayList<>();
        for (int i = 0; i < count; i++) attributes.add(attribute(in)); return new Member(flags, name, descriptor, attributes);
    }
    private static Attribute attribute(DataInputStream in) throws Exception {
        int name = in.readUnsignedShort(), length = in.readInt();
        if (length < 0 || length > in.available()) throw invalid(); return new Attribute(name, in.readNBytes(length));
    }
    private static final class Pool {
        final ByteArrayOutputStream added = new ByteArrayOutputStream();
        private final DataOutputStream out = new DataOutputStream(added);
        private final String[] strings;
        private final int[] tags, left, right;
        private final Map<String, Integer> cache = new HashMap<>();
        private int size;
        Pool(DataInputStream in) throws Exception {
            size = in.readUnsignedShort(); if (size < 1) throw invalid();
            strings = new String[size]; tags = new int[size]; left = new int[size]; right = new int[size];
            for (int i = 1; i < size; i++) {
                switch (tags[i] = in.readUnsignedByte()) {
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
        String string(int index) { if (index <= 0 || index >= strings.length || tags[index] != 1) throw invalid(); return strings[index]; }
        String className(int index) { if (index <= 0 || index >= tags.length || tags[index] != 7) throw invalid(); return string(left[index]); }
        boolean reference(int index, int tag, String owner, String name, String descriptor) {
            if (index <= 0 || index >= tags.length || tags[index] != tag) return false;
            int pair = right[index];
            return pair > 0 && pair < tags.length && tags[pair] == 12 && owner.equals(className(left[index]))
                    && name.equals(string(left[pair])) && descriptor.equals(string(right[pair]));
        }
        int utf(String value) throws Exception {
            for (int i = 1; i < strings.length; i++) if (value.equals(strings[i])) return i;
            String key = "U:" + value; Integer old = cache.get(key); if (old != null) return old;
            int index = allocate(); out.writeByte(1); out.writeUTF(value); cache.put(key, index); return index;
        }
        int clazz(String name) throws Exception {
            for (int i = 1; i < tags.length; i++) if (tags[i] == 7 && name.equals(className(i))) return i;
            String key = "C:" + name; Integer old = cache.get(key); if (old != null) return old;
            int text = utf(name), index = allocate(); out.writeByte(7); out.writeShort(text); cache.put(key, index); return index;
        }
        int methodRef(String owner, String name, String descriptor) throws Exception {
            for (int i = 1; i < tags.length; i++) if (reference(i, 10, owner, name, descriptor)) return i;
            String key = "M:" + owner + ":" + name + ":" + descriptor; Integer old = cache.get(key); if (old != null) return old;
            int type = clazz(owner), n = utf(name), d = utf(descriptor), pair = allocate();
            out.writeByte(12); out.writeShort(n); out.writeShort(d); int index = allocate();
            out.writeByte(10); out.writeShort(type); out.writeShort(pair); cache.put(key, index); return index;
        }
        int allocate() { if (size >= 65535) throw invalid(); return size++; }
        int size() { return size; }
    }
    private static IllegalArgumentException invalid() { return new IllegalArgumentException("Unsupported dynamic-resource class shape"); }
}
