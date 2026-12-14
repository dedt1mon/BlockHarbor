package blockharbor.tcpworld.bridge;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/** Five straight-line wrappers; every original Code attribute remains intact. */
public final class ClientPatcher {
    public static final String TARGET = "fgo";
    public static final String SHA256 = "81b000661c1cc805209d409115897067cfe44987cc452c43767a26f8468748eb";
    private static final String HELPER = "blockharbor/tcpworld/bridge/TcpWorldBridge";
    private ClientPatcher() { }

    public static byte[] rewrite(byte[] original) throws Exception {
        if (!ObserverFiles.hash(original).equals(SHA256)) throw bad();
        return rewriteShape(original, TARGET, "fod");
    }

    static byte[] rewriteShape(byte[] original, String target, String screen) throws Exception {
        if (original.length < 20 || original.length > 256 * 1024) throw bad();
        try (DataInputStream in = new DataInputStream(new ByteArrayInputStream(original))) {
            if (in.readInt() != 0xcafebabe || in.readUnsignedShort() != 0 || in.readUnsignedShort() != 65) throw bad();
            int count = in.readUnsignedShort(); if (count < 1 || count > 65000) throw bad();
            String[] strings = new String[count]; int[] links = new int[count];
            for (int i = 1; i < count; i++) {
                switch (in.readUnsignedByte()) {
                    case 1 -> strings[i] = in.readUTF();
                    case 3, 4 -> in.readInt();
                    case 5, 6 -> { in.readLong(); i++; }
                    case 7, 8, 16, 19, 20 -> links[i] = in.readUnsignedShort();
                    case 9, 10, 11, 12, 17, 18 -> in.skipNBytes(4);
                    case 15 -> in.skipNBytes(3);
                    default -> throw bad();
                }
            }
            int poolEnd = original.length - in.available(); byte[] body = in.readAllBytes();
            try (DataInputStream b = new DataInputStream(new ByteArrayInputStream(body)); Pool pool = new Pool(count)) {
                b.readUnsignedShort(); int owner = b.readUnsignedShort();
                if (!target.equals(strings[links[owner]])) throw bad();
                b.readUnsignedShort(); b.skipNBytes(b.readUnsignedShort() * 2L);
                int fields = b.readUnsignedShort(); for (int i = 0; i < fields; i++) skipMember(b);
                int methodOffset = body.length - b.available(), methodCount = b.readUnsignedShort();
                int helper = pool.type(HELPER), code = index(strings, "Code"), found = 0;
                List<byte[]> kept = new ArrayList<>(), wrappers = new ArrayList<>();
                boolean[] seen = new boolean[5];
                for (int i = 0; i < methodCount; i++) {
                    int start = body.length - b.available();
                    int flags = b.readUnsignedShort(), name = b.readUnsignedShort(), desc = b.readUnsignedShort();
                    int attributes = b.readUnsignedShort(); for (int j = 0; j < attributes; j++) skipAttribute(b);
                    byte[] member = Arrays.copyOfRange(body, start, body.length - b.available());
                    if (strings[name] != null && strings[name].startsWith("blockharbor$")) throw bad();
                    int selection = selection(strings[name], strings[desc], screen);
                    if (selection >= 0) {
                        if (seen[selection] || flags != (selection == 0 ? 2 : 1)) throw bad();
                        seen[selection] = true; found++;
                        int renamed = pool.utf("blockharbor$original$" + strings[name] + "$" + selection);
                        member[0] = 0; member[1] = 2; member[2] = (byte) (renamed >>> 8); member[3] = (byte) renamed;
                        int originalRef = pool.method(owner, renamed, desc);
                        int callback = pool.method(helper, pool.utf(selection == 0 ? "frame" : "depart"), pool.utf("(Ljava/lang/Object;)V"));
                        wrappers.add(wrapper(flags, name, desc, code, originalRef, callback, selection));
                    }
                    kept.add(member);
                }
                if (found != 5 || methodCount + 5 > 65535 || pool.next > 65535) throw bad();
                byte[] suffix = b.readAllBytes();
                try (ByteArrayOutputStream bytes = new ByteArrayOutputStream(original.length + 1000); DataOutputStream out = new DataOutputStream(bytes)) {
                    out.write(original, 0, 8); out.writeShort(pool.next); out.write(original, 10, poolEnd - 10); out.write(pool.bytes.toByteArray());
                    out.write(body, 0, methodOffset); out.writeShort(methodCount + 5);
                    for (byte[] member : kept) out.write(member);
                    for (byte[] member : wrappers) out.write(member);
                    out.write(suffix); return bytes.toByteArray();
                }
            }
        }
    }

    private static int selection(String name, String desc, String screen) {
        if ("c".equals(name) && "(Z)V".equals(desc)) return 0;
        if ("a".equals(name) && ("(L" + screen + ";Z)V").equals(desc)) return 1;
        if ("c".equals(name) && ("(L" + screen + ";)V").equals(desc)) return 2;
        if ("n".equals(name) && "()V".equals(desc)) return 3;
        if ("close".equals(name) && "()V".equals(desc)) return 4;
        return -1;
    }

    private static byte[] wrapper(int flags, int name, int desc, int code, int original, int callback, int selection) throws Exception {
        try (ByteArrayOutputStream instructions = new ByteArrayOutputStream(); DataOutputStream bytecode = new DataOutputStream(instructions);
             ByteArrayOutputStream bytes = new ByteArrayOutputStream(); DataOutputStream out = new DataOutputStream(bytes)) {
            bytecode.writeByte(42); bytecode.writeByte(184); bytecode.writeShort(callback);
            bytecode.writeByte(42);
            if (selection == 0) bytecode.writeByte(27);
            if (selection == 1 || selection == 2) bytecode.writeByte(43);
            if (selection == 1) bytecode.writeByte(28);
            bytecode.writeByte(183); bytecode.writeShort(original); bytecode.writeByte(177);
            byte[] body = instructions.toByteArray(); int locals = selection == 1 ? 3 : selection <= 2 ? 2 : 1;
            out.writeShort(flags); out.writeShort(name); out.writeShort(desc); out.writeShort(1); out.writeShort(code);
            out.writeInt(body.length + 12); out.writeShort(locals); out.writeShort(locals);
            out.writeInt(body.length); out.write(body); out.writeShort(0); out.writeShort(0);
            return bytes.toByteArray();
        }
    }

    private static final class Pool implements AutoCloseable {
        private final ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        private final DataOutputStream out = new DataOutputStream(bytes);
        private int next;
        Pool(int start) { next = start; }
        int utf(String value) throws Exception { int index = next++; out.writeByte(1); out.writeUTF(value); return index; }
        int type(String name) throws Exception { int utf = utf(name), index = next++; out.writeByte(7); out.writeShort(utf); return index; }
        int method(int owner, int name, int desc) throws Exception {
            int pair = next++; out.writeByte(12); out.writeShort(name); out.writeShort(desc);
            int method = next++; out.writeByte(10); out.writeShort(owner); out.writeShort(pair); return method;
        }
        @Override public void close() throws java.io.IOException { out.close(); }
    }
    private static int index(String[] values, String wanted) { for (int i = 1; i < values.length; i++) if (wanted.equals(values[i])) return i; throw bad(); }
    private static void skipMember(DataInputStream in) throws Exception { in.skipNBytes(6); int n = in.readUnsignedShort(); for (int i = 0; i < n; i++) skipAttribute(in); }
    private static void skipAttribute(DataInputStream in) throws Exception { in.readUnsignedShort(); int n = in.readInt(); if (n < 0 || n > in.available()) throw bad(); in.skipNBytes(n); }
    private static IllegalArgumentException bad() { return new IllegalArgumentException("Unsupported Vanilla client producer"); }
}
