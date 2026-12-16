package blockharbor.join.bridge;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.util.ArrayList;
import java.util.List;

/** Same-length call substitutions; all branches, frames and ordinary logging remain intact. */
public final class PrivacyPatcher {
    public static final String SCREEN = "net/minecraft/client/gui/screens/ConnectScreen", WORKER = SCREEN + "$1";
    private static final String HELPER = "blockharbor/join/bridge/JoinPrivacy";
    private PrivacyPatcher() { }
    public static byte[] rewrite(byte[] original, String expectedName, boolean worker) throws Exception {
        if (original.length < 20 || original.length > 1024 * 1024) throw bad();
        try (DataInputStream in = new DataInputStream(new ByteArrayInputStream(original))) {
            if (in.readInt() != 0xcafebabe || in.readUnsignedShort() != 0 || in.readUnsignedShort() != 65) throw bad();
            int count = in.readUnsignedShort(); if (count < 1 || count > 65000) throw bad();
            String[] strings = new String[count]; int[] tags = new int[count], left = new int[count], right = new int[count];
            for (int i = 1; i < count; i++) {
                int tag = in.readUnsignedByte(); tags[i] = tag;
                switch (tag) {
                    case 1 -> strings[i] = in.readUTF(); case 3, 4 -> in.readInt(); case 5, 6 -> { in.readLong(); i++; }
                    case 7, 8, 16, 19, 20 -> left[i] = in.readUnsignedShort();
                    case 9, 10, 11, 12, 17, 18 -> { left[i] = in.readUnsignedShort(); right[i] = in.readUnsignedShort(); }
                    case 15 -> in.skipNBytes(3); default -> throw bad();
                }
            }
            int poolEnd = original.length - in.available(); byte[] body = in.readAllBytes();
            List<Integer> logs = new ArrayList<>(), messages = new ArrayList<>();
            try (DataInputStream b = new DataInputStream(new ByteArrayInputStream(body))) {
                b.readUnsignedShort(); if (!expectedName.equals(strings[left[b.readUnsignedShort()]])) throw bad(); b.readUnsignedShort();
                b.skipNBytes(b.readUnsignedShort() * 2L); int fields = b.readUnsignedShort(); for (int i = 0; i < fields; i++) skipMember(b);
                int methods = b.readUnsignedShort();
                for (int i = 0; i < methods; i++) {
                    b.readUnsignedShort(); String name = strings[b.readUnsignedShort()], descriptor = strings[b.readUnsignedShort()];
                    int attrs = b.readUnsignedShort();
                    for (int k = 0; k < attrs; k++) {
                        String attribute = strings[b.readUnsignedShort()]; int length = b.readInt(); if (length < 0 || length > b.available()) throw bad();
                        int start = body.length - b.available();
                        if (attribute.equals("Code")) scan(body, start, length, worker, name, descriptor, strings, tags, left, right, logs, messages);
                        b.skipNBytes(length);
                    }
                }
            }
            if (logs.size() != 1 || messages.size() != (worker ? 2 : 0)) throw bad();
            try (ByteArrayOutputStream extra = new ByteArrayOutputStream(); DataOutputStream cp = new DataOutputStream(extra)) {
                int next = count; utf(cp, HELPER); cp.writeByte(7); cp.writeShort(next); int helper = ++next; next++;
                int logRef = next + 3;
                utf(cp, worker ? "error" : "info"); utf(cp, worker ? "(Ljava/lang/Object;Ljava/lang/String;Ljava/lang/Throwable;)V"
                        : "(Ljava/lang/Object;Ljava/lang/String;Ljava/lang/Object;Ljava/lang/Object;)V");
                pair(cp, 12, next, next + 1); pair(cp, 10, helper, next + 2); next += 4;
                for (int at : logs) { body[at] = (byte) 184; body[at + 1] = (byte) (logRef >>> 8); body[at + 2] = (byte) logRef; body[at + 3] = 0; body[at + 4] = 0; }
                if (worker) {
                    int messageRef = next + 3; utf(cp, "message"); utf(cp, "(Ljava/lang/Throwable;)Ljava/lang/String;");
                    pair(cp, 12, next, next + 1); pair(cp, 10, helper, next + 2); next += 4;
                    for (int at : messages) { body[at] = (byte) 184; body[at + 1] = (byte) (messageRef >>> 8); body[at + 2] = (byte) messageRef; }
                }
                try (ByteArrayOutputStream result = new ByteArrayOutputStream(); DataOutputStream out = new DataOutputStream(result)) {
                    out.write(original, 0, 8); out.writeShort(next); out.write(original, 10, poolEnd - 10); out.write(extra.toByteArray()); out.write(body); return result.toByteArray();
                }
            }
        }
    }
    private static void scan(byte[] body, int start, int length, boolean worker, String method, String descriptor,
                             String[] strings, int[] tags, int[] left, int[] right, List<Integer> logs, List<Integer> messages) {
        if (length < 12) throw bad(); int size = integer(body, start + 4), begin = start + 8;
        if (size < 1 || size > length - 12) throw bad();
        int relevantLiteral = -100, instructions = 0;
        for (int offset = 0; offset < size; instructions++) {
            int at = begin + offset, op = body[at] & 255, step = 1;
            if (op == 18 || op == 19) {
                int ref = op == 18 ? body[at + 1] & 255 : unsigned(body, at + 1);
                String expected = worker ? "Couldn't connect to server" : "Connecting to {}, {}";
                if (ref > 0 && ref < tags.length && tags[ref] == 8 && expected.equals(strings[left[ref]])) relevantLiteral = instructions;
            }
            if (op >= 182 && op <= 185) {
                int ref = unsigned(body, at + 1); if (ref <= 0 || ref >= tags.length || tags[ref] != 10 && tags[ref] != 11 || op == 185 && tags[ref] != 11) throw bad();
                String owner = strings[left[left[ref]]], name = strings[left[right[ref]]], desc = strings[right[right[ref]]];
                if (owner.equals(HELPER)) throw bad();
                if (op == 185 && owner.equals("org/slf4j/Logger") && name.equals(worker ? "error" : "info")
                        && desc.equals(worker ? "(Ljava/lang/String;Ljava/lang/Throwable;)V" : "(Ljava/lang/String;Ljava/lang/Object;Ljava/lang/Object;)V")
                        && instructions - relevantLiteral <= 8 && (!worker || method.equals("run") && descriptor.equals("()V"))) logs.add(at);
                if (worker && method.equals("run") && descriptor.equals("()V") && op == 182 && owner.equals("java/lang/Exception")
                        && name.equals("getMessage") && desc.equals("()Ljava/lang/String;")) messages.add(at);
            }
            if (op == 16 || op == 18 || op >= 21 && op <= 25 || op >= 54 && op <= 58 || op == 169 || op == 188) step = 2;
            else if (op == 17 || op == 19 || op == 20 || op == 132 || op >= 153 && op <= 168 || op >= 178 && op <= 184
                    || op == 187 || op == 189 || op == 192 || op == 193 || op == 198 || op == 199) step = 3;
            else if (op == 197) step = 4;
            else if (op == 185 || op == 186 || op == 200 || op == 201) step = 5;
            else if (op == 196) step = (body[at + 1] & 255) == 132 ? 6 : 4;
            else if (op == 170 || op == 171) {
                int aligned = (offset + 4) & ~3;
                if (op == 170) { int low = integer(body, begin + aligned + 4), high = integer(body, begin + aligned + 8); step = aligned + 12 + Math.multiplyExact(4, Math.addExact(Math.subtractExact(high, low), 1)) - offset; }
                else step = aligned + 8 + Math.multiplyExact(8, integer(body, begin + aligned + 4)) - offset;
            }
            if (step <= 0 || offset + step > size) throw bad(); offset += step;
        }
    }
    private static int unsigned(byte[] data, int at) { return (data[at] & 255) << 8 | data[at + 1] & 255; }
    private static int integer(byte[] data, int at) { return (data[at] & 255) << 24 | (data[at + 1] & 255) << 16 | (data[at + 2] & 255) << 8 | data[at + 3] & 255; }
    private static void skipMember(DataInputStream in) throws Exception { in.skipNBytes(6); int n = in.readUnsignedShort(); for (int i = 0; i < n; i++) { in.readUnsignedShort(); int length = in.readInt(); if (length < 0 || length > in.available()) throw bad(); in.skipNBytes(length); } }
    private static void utf(DataOutputStream out, String value) throws Exception { out.writeByte(1); out.writeUTF(value); }
    private static void pair(DataOutputStream out, int kind, int a, int b) throws Exception { out.writeByte(kind); out.writeShort(a); out.writeShort(b); }
    private static IllegalArgumentException bad() { return new IllegalArgumentException("Unsupported Minecraft connection privacy sink"); }
}
