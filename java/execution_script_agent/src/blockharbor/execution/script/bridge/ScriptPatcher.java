package blockharbor.execution.script.bridge;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/** Fixed original-class wrappers retain all KubeJS exception and ordering behavior. */
public final class ScriptPatcher {
    public static final String FILE = "dev/latvian/mods/kubejs/script/ScriptFile";
    public static final String MANAGER = "dev/latvian/mods/kubejs/script/ScriptManager";
    public static final String CONTEXT = "dev/latvian/mods/kubejs/script/KubeJSContext";
    public static final String LOAD = "(L" + CONTEXT + ";)V";
    public static final String CONSTRUCTOR = "(Ldev/latvian/mods/kubejs/script/ScriptPack;Ldev/latvian/mods/kubejs/script/ScriptFileInfo;)V";
    private static final String HOOK = "blockharbor/execution/script/bridge/ScriptHooks";
    private static final String BRIDGE = "blockharbor/execution/script/bridge/ScriptBridge";
    private static final String PREFIX = "blockharbor$script$original$";

    private ScriptPatcher() { }

    public static byte[] rewrite(byte[] original, String target) throws Exception {
        if (!target.equals(FILE) && !target.equals(MANAGER)) throw invalid();
        try (DataInputStream input = new DataInputStream(new ByteArrayInputStream(original))) {
            if (input.readInt() != 0xCAFEBABE || input.readUnsignedShort() != 0 || input.readUnsignedShort() != 65) throw invalid();
            Pool pool = new Pool(input); int poolEnd = original.length - input.available(); byte[] body = input.readAllBytes();
            try (DataInputStream data = new DataInputStream(new ByteArrayInputStream(body))) {
                data.readUnsignedShort(); if (!target.equals(pool.className(data.readUnsignedShort()))) throw invalid();
                data.readUnsignedShort(); data.skipNBytes(2L * data.readUnsignedShort());
                int fields = data.readUnsignedShort(); for (int i = 0; i < fields; i++) member(data);
                int methodsOffset = body.length - data.available(), count = data.readUnsignedShort();
                if (count < 1 || count > 65530) throw invalid();
                List<Member> methods = new ArrayList<>(); int rewritten = 0;
                for (int i = 0; i < count; i++) {
                    Member value = member(data); String name = pool.string(value.name()), desc = pool.string(value.descriptor());
                    if (name.startsWith(PREFIX)) throw invalid();
                    if (target.equals(FILE) && name.equals("<init>") && desc.equals(CONSTRUCTOR)) {
                        Attribute code = value.code(pool); byte[] changed = code.bytes().clone();
                        int offset = 8 + 63;
                        if (u4(changed, 4) != 351 || changed[offset] != (byte) 184
                                || !pool.method(u2(changed, offset + 1), "java/nio/file/Files", "readAllLines", "(Ljava/nio/file/Path;)Ljava/util/List;")) throw invalid();
                        int replacement = pool.methodRef(BRIDGE, "readLines", "(Ljava/nio/file/Path;)Ljava/util/List;");
                        changed[offset + 1] = (byte) (replacement >>> 8); changed[offset + 2] = (byte) replacement;
                        methods.add(value.withCode(code.name(), changed)); rewritten++;
                    } else if (target.equals(FILE) && (name.equals("load") && desc.equals(LOAD)
                            || name.equals("skipLoading") && desc.equals("()Ljava/lang/String;"))
                            || target.equals(MANAGER) && (name.equals("reload") || name.equals("unload")) && desc.equals("()V")) {
                        if (value.flags() != 1) throw invalid();
                        Attribute code = value.code(pool);
                        methods.add(new Member(0x1002, pool.utf(PREFIX + name), value.descriptor(), value.attributes()));
                        methods.add(value.withCode(code.name(), name.equals("skipLoading") ? skipWrapper(pool) : wrapper(pool, target, name, desc)));
                        rewritten++;
                    } else methods.add(value);
                }
                if (rewritten != (target.equals(FILE) ? 3 : 2)) throw invalid();
                byte[] suffix = data.readAllBytes();
                try (DataInputStream attrs = new DataInputStream(new ByteArrayInputStream(suffix))) {
                    int n = attrs.readUnsignedShort(); for (int i = 0; i < n; i++) attribute(attrs);
                    if (attrs.available() != 0) throw invalid();
                }
                try (ByteArrayOutputStream bytes = new ByteArrayOutputStream(original.length + 2048); DataOutputStream out = new DataOutputStream(bytes)) {
                    out.write(original, 0, 8); out.writeShort(pool.size()); out.write(original, 10, poolEnd - 10); out.write(pool.added.toByteArray());
                    out.write(body, 0, methodsOffset); out.writeShort(methods.size());
                    for (Member method : methods) method.write(out); out.write(suffix); return bytes.toByteArray();
                }
            }
        }
    }

    private static byte[] wrapper(Pool pool, String target, String name, String descriptor) throws Exception {
        int args = name.equals("load") ? 1 : 0, kind = name.equals("load") ? 1 : name.equals("unload") ? 2 : 0;
        int token = args + 1, exception = token + 1;
        try (ByteArrayOutputStream bytes = new ByteArrayOutputStream(); DataOutputStream out = new DataOutputStream(bytes)) {
            out.writeByte(42); out.writeByte(3 + kind); invoke(out, 184, pool.methodRef(HOOK, "enter", "(Ljava/lang/Object;I)Ljava/lang/Object;"));
            out.writeByte(75 + token); int start = bytes.size(); out.writeByte(42); if (args == 1) out.writeByte(43);
            invoke(out, 183, pool.methodRef(target, PREFIX + name, descriptor)); int end = bytes.size();
            out.writeByte(42 + token); out.writeByte(42); out.writeByte(4);
            invoke(out, 184, pool.methodRef(HOOK, "finish", "(Ljava/lang/Object;Ljava/lang/Object;Z)V")); out.writeByte(177);
            int handler = bytes.size(); out.writeByte(75 + exception); out.writeByte(42 + token); out.writeByte(42); out.writeByte(3);
            invoke(out, 184, pool.methodRef(HOOK, "finish", "(Ljava/lang/Object;Ljava/lang/Object;Z)V"));
            out.writeByte(42 + exception); out.writeByte(191);
            ByteArrayOutputStream table = new ByteArrayOutputStream(), frames = new ByteArrayOutputStream();
            try (DataOutputStream exceptions = new DataOutputStream(table); DataOutputStream frame = new DataOutputStream(frames)) {
                exceptions.writeShort(1); exceptions.writeShort(start); exceptions.writeShort(end); exceptions.writeShort(handler);
                exceptions.writeShort(pool.clazz("java/lang/Throwable"));
                frame.writeShort(1); frame.writeByte(255); frame.writeShort(handler); frame.writeShort(token + 1);
                frame.writeByte(7); frame.writeShort(pool.clazz(target));
                if (args == 1) { frame.writeByte(7); frame.writeShort(pool.clazz(CONTEXT)); }
                frame.writeByte(7); frame.writeShort(pool.clazz("java/lang/Object"));
                frame.writeShort(1); frame.writeByte(7); frame.writeShort(pool.clazz("java/lang/Throwable"));
            }
            return code(3, exception + 1, bytes.toByteArray(), table.toByteArray(), List.of(new Attribute(pool.utf("StackMapTable"), frames.toByteArray())));
        }
    }

    private static byte[] skipWrapper(Pool pool) throws Exception {
        try (ByteArrayOutputStream bytes = new ByteArrayOutputStream(); DataOutputStream out = new DataOutputStream(bytes)) {
            out.writeByte(42); invoke(out, 183, pool.methodRef(FILE, PREFIX + "skipLoading", "()Ljava/lang/String;"));
            out.writeByte(76); out.writeByte(42); out.writeByte(43);
            invoke(out, 184, pool.methodRef(HOOK, "skipped", "(Ljava/lang/Object;Ljava/lang/String;)V"));
            out.writeByte(43); out.writeByte(176);
            return code(2, 2, bytes.toByteArray(), new byte[]{0, 0}, List.of());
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
    private static int u4(byte[] code, int offset) { return u2(code, offset) << 16 | u2(code, offset + 2); }
    private static void invoke(DataOutputStream out, int opcode, int reference) throws Exception {
        out.writeByte(opcode); out.writeShort(reference);
    }
    private static IllegalArgumentException invalid() { return new IllegalArgumentException("Unsupported script consumer class shape"); }
}
