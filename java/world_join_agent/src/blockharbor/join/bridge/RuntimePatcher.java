package blockharbor.join.bridge;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HexFormat;
import java.util.List;
import java.security.MessageDigest;

/** Two straight-line wrappers. Every upstream Code attribute remains byte-for-byte unchanged. */
public final class RuntimePatcher {
    public static final String TARGET = "link/e4steam/steam/SteamRuntime";
    public static final String SHA256 = "f023f95d887e041592f51453d31e24648b152041a3e88a14b3cd51520272edaf";
    private static final String HELPER = "blockharbor/join/bridge/JoinBridge";
    private RuntimePatcher() { }

    public static byte[] rewrite(byte[] original) throws Exception {
        if (!HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(original)).equals(SHA256)) throw bad();
        return rewriteShape(original, TARGET);
    }

    static byte[] rewriteShape(byte[] original, String target) throws Exception {
        if (original.length < 20 || original.length > 256 * 1024) throw bad();
        try (DataInputStream in = new DataInputStream(new ByteArrayInputStream(original))) {
            if (in.readInt() != 0xcafebabe || in.readUnsignedShort() != 0) throw bad();
            int major = in.readUnsignedShort(); if (major != 61 && major != 65) throw bad();
            int count = in.readUnsignedShort(); if (count < 1 || count > 65000) throw bad();
            String[] strings = new String[count]; int[] links = new int[count];
            for (int i = 1; i < count; i++) {
                switch (in.readUnsignedByte()) {
                    case 1 -> strings[i] = in.readUTF(); case 3, 4 -> in.readInt(); case 5, 6 -> { in.readLong(); i++; }
                    case 7, 8, 16, 19, 20 -> links[i] = in.readUnsignedShort(); case 9, 10, 11, 12, 17, 18 -> in.skipNBytes(4);
                    case 15 -> in.skipNBytes(3); default -> throw bad();
                }
            }
            int poolEnd = original.length - in.available();
            byte[] body = in.readAllBytes();
            try (DataInputStream b = new DataInputStream(new ByteArrayInputStream(body)); ByteArrayOutputStream added = new ByteArrayOutputStream(); DataOutputStream cp = new DataOutputStream(added)) {
                b.readUnsignedShort(); if (!target.equals(strings[links[b.readUnsignedShort()]])) throw bad(); b.readUnsignedShort();
                b.skipNBytes(b.readUnsignedShort() * 2L); int fields = b.readUnsignedShort();
                for (int i = 0; i < fields; i++) skipMember(b);
                int methodsOffset = body.length - b.available(); int methods = b.readUnsignedShort();
                List<byte[]> kept = new ArrayList<>(), wrappers = new ArrayList<>(); int next = count;
                utf(cp, HELPER); cp.writeByte(7); cp.writeShort(next); int helperClass = ++next; next++;
                int codeIndex = index(strings, "Code"), found = 0;
                for (int i = 0; i < methods; i++) {
                    int start = body.length - b.available(); int flags = b.readUnsignedShort(), name = b.readUnsignedShort(), desc = b.readUnsignedShort();
                    int attrs = b.readUnsignedShort(); for (int j = 0; j < attrs; j++) skipAttribute(b);
                    byte[] member = Arrays.copyOfRange(body, start, body.length - b.available());
                    if (strings[name] != null && strings[name].startsWith("blockharbor$")) throw bad();
                    boolean inbound = "handleOpen".equals(strings[name]) && "(JLlink/e4steam/steam/SteamBridgeRegistry$Key;[B)V".equals(strings[desc]);
                    boolean outbound = "sendOpen".equals(strings[name]) && "(Llink/e4steam/steam/SteamConnectionBridge;[B)Z".equals(strings[desc]);
                    if (inbound || outbound) {
                        if (flags != (inbound ? 2 : 0)) throw bad();
                        String callback = inbound ? "inbound" : "outbound";
                        int renamed = next++; utf(cp, "blockharbor$original$" + strings[name]);
                        member[0] = 0; member[1] = 2; member[2] = (byte) (renamed >>> 8); member[3] = (byte) renamed;
                        int hookName = next++; utf(cp, callback);
                        int hookDesc = next++; utf(cp, inbound ? "(Ljava/lang/Object;JLjava/lang/Object;[B)V" : "(Ljava/lang/Object;Ljava/lang/Object;[B)Z");
                        int nt = next++; pair(cp, 12, hookName, hookDesc); int ref = next++; pair(cp, 10, helperClass, nt);
                        wrappers.add(wrapper(flags, name, desc, codeIndex, ref, inbound)); found++;
                    }
                    kept.add(member);
                }
                if (found != 2 || methods + 2 > 65535) throw bad();
                byte[] suffix = b.readAllBytes();
                try (ByteArrayOutputStream raw = new ByteArrayOutputStream(original.length + 400); DataOutputStream out = new DataOutputStream(raw)) {
                    out.write(original, 0, 8); out.writeShort(next); out.write(original, 10, poolEnd - 10); out.write(added.toByteArray());
                    out.write(body, 0, methodsOffset); out.writeShort(methods + 2);
                    for (byte[] member : kept) out.write(member); for (byte[] member : wrappers) out.write(member); out.write(suffix);
                    return raw.toByteArray();
                }
            }
        }
    }
    private static byte[] wrapper(int flags, int name, int desc, int code, int ref, boolean inbound) throws Exception {
        try (ByteArrayOutputStream raw = new ByteArrayOutputStream(); DataOutputStream out = new DataOutputStream(raw)) {
            byte[] instructions = inbound ? new byte[]{42,31,45,25,4,(byte)184,(byte)(ref >>> 8),(byte)ref,(byte)177}
                    : new byte[]{42,43,44,(byte)184,(byte)(ref >>> 8),(byte)ref,(byte)172};
            out.writeShort(flags); out.writeShort(name); out.writeShort(desc); out.writeShort(1); out.writeShort(code);
            out.writeInt(instructions.length + 12); out.writeShort(inbound ? 5 : 3); out.writeShort(inbound ? 5 : 3);
            out.writeInt(instructions.length); out.write(instructions); out.writeShort(0); out.writeShort(0); return raw.toByteArray();
        }
    }
    private static int index(String[] values, String value) { for (int i = 1; i < values.length; i++) if (value.equals(values[i])) return i; throw bad(); }
    private static void skipMember(DataInputStream in) throws Exception { in.skipNBytes(6); int n = in.readUnsignedShort(); for (int i = 0; i < n; i++) skipAttribute(in); }
    private static void skipAttribute(DataInputStream in) throws Exception { in.readUnsignedShort(); int n = in.readInt(); if (n < 0 || n > in.available()) throw bad(); in.skipNBytes(n); }
    private static void utf(DataOutputStream out, String value) throws Exception { out.writeByte(1); out.writeUTF(value); }
    private static void pair(DataOutputStream out, int kind, int a, int b) throws Exception { out.writeByte(kind); out.writeShort(a); out.writeShort(b); }
    private static IllegalArgumentException bad() { return new IllegalArgumentException("Unsupported e4steam join producer"); }
}
