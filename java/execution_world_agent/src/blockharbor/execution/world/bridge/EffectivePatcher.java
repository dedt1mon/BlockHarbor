package blockharbor.execution.world.bridge;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/** Keeps original supplier bodies and exceptions; only openFull gets a nonthrowing copy selection. */
public final class EffectivePatcher {
    static final String FILE_SUPPLIER = "net/minecraft/server/packs/FilePackResources$FileResourcesSupplier";
    static final String PATH_SUPPLIER = "net/minecraft/server/packs/PathPackResources$PathResourcesSupplier";
    static final String DESCRIPTOR = "(Lnet/minecraft/server/packs/PackLocationInfo;Lnet/minecraft/server/packs/repository/Pack$Metadata;)Lnet/minecraft/server/packs/PackResources;";
    static final String DELEGATE = "blockharbor$openFull$original";
    private static final String HOOK = "blockharbor/execution/world/bridge/EffectiveHooks";
    private EffectivePatcher() { }

    public static byte[] rewrite(byte[] original, String target) throws Exception {
        if (!target.equals(FILE_SUPPLIER) && !target.equals(PATH_SUPPLIER)) throw invalid();
        try (DataInputStream input = new DataInputStream(new ByteArrayInputStream(original))) {
            if (input.readInt() != 0xCAFEBABE || input.readUnsignedShort() != 0 || input.readUnsignedShort() != 65) throw invalid();
            Pool pool = new Pool(input); int poolEnd = original.length - input.available(); byte[] body = input.readAllBytes();
            try (DataInputStream data = new DataInputStream(new ByteArrayInputStream(body))) {
                data.readUnsignedShort();
                if (!target.equals(pool.className(data.readUnsignedShort()))) throw invalid();
                data.readUnsignedShort(); data.skipNBytes(2L * data.readUnsignedShort());
                int fields = data.readUnsignedShort(); for (int i = 0; i < fields; i++) member(data);
                int methodsOffset = body.length - data.available(), count = data.readUnsignedShort();
                if (count < 1 || count >= 65535) throw invalid();
                List<Member> methods = new ArrayList<>(); boolean found = false;
                for (int i = 0; i < count; i++) {
                    Member value = member(data);
                    if (pool.string(value.name()).equals(DELEGATE)) throw invalid();
                    if (pool.string(value.name()).equals("openFull") && pool.string(value.descriptor()).equals(DESCRIPTOR)) {
                        if (found || value.flags() != 1) throw invalid(); found = true;
                        Attribute code = value.code(pool);
                        methods.add(new Member(0x1002, pool.utf(DELEGATE), value.descriptor(), value.attributes()));
                        methods.add(value.withCode(code.name(), wrapper(pool, target)));
                    } else methods.add(value);
                }
                if (!found) throw invalid();
                byte[] suffix = data.readAllBytes();
                try (DataInputStream attributes = new DataInputStream(new ByteArrayInputStream(suffix))) {
                    int number = attributes.readUnsignedShort(); for (int i = 0; i < number; i++) attribute(attributes);
                    if (attributes.available() != 0) throw invalid();
                }
                try (ByteArrayOutputStream buffer = new ByteArrayOutputStream(original.length + 1024);
                     DataOutputStream out = new DataOutputStream(buffer)) {
                    out.write(original, 0, 8); out.writeShort(pool.size());
                    out.write(original, 10, poolEnd - 10); out.write(pool.added.toByteArray());
                    out.write(body, 0, methodsOffset); out.writeShort(methods.size());
                    for (Member method : methods) method.write(out); out.write(suffix); return buffer.toByteArray();
                }
            }
        }
    }

    private static byte[] wrapper(Pool pool, String target) throws Exception {
        try (ByteArrayOutputStream buffer = new ByteArrayOutputStream(); DataOutputStream out = new DataOutputStream(buffer)) {
            out.writeByte(42); invoke(out, 184, pool.methodRef(HOOK, "route", "(Ljava/lang/Object;)Ljava/lang/Object;"));
            invoke(out, 192, pool.clazz(target)); out.writeByte(78);
            out.writeByte(45); out.writeByte(43); out.writeByte(44);
            invoke(out, 183, pool.methodRef(target, DELEGATE, DESCRIPTOR)); out.writeByte(58); out.writeByte(4);
            out.writeByte(45); out.writeByte(25); out.writeByte(4);
            invoke(out, 184, pool.methodRef(HOOK, "opened", "(Ljava/lang/Object;Ljava/lang/Object;)V"));
            out.writeByte(25); out.writeByte(4); out.writeByte(176);
            return code(3, 5, buffer.toByteArray(), new byte[] {0, 0}, List.of());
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
    private static IllegalArgumentException invalid() { return new IllegalArgumentException("Unsupported effective-supplier class shape"); }
}
