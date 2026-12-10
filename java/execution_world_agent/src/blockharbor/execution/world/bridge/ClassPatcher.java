package blockharbor.execution.world.bridge;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.util.Arrays;

/** Adds a non-throwing observer after one exact, branchless upstream constructor. */
public final class ClassPatcher {
    private static final String BRIDGE = "blockharbor/execution/world/bridge/WorldBridge";
    private static final String EVENTS = "net/neoforged/neoforge/client/event/";
    private static final String PLAYER = "(Lnet/minecraft/client/multiplayer/MultiPlayerGameMode;"
            + "Lnet/minecraft/client/player/LocalPlayer;Lnet/minecraft/network/Connection;)V";

    private ClassPatcher() { }

    public static byte[] rewrite(byte[] original, String target) throws Exception {
        String callback, parent, descriptor;
        boolean connection;
        switch (target) {
            case EVENTS + "ClientTickEvent$Post" -> {
                callback = "tick"; parent = EVENTS + "ClientTickEvent"; descriptor = "()V"; connection = false;
            }
            case EVENTS + "ClientPlayerNetworkEvent$LoggingIn" -> {
                callback = "login"; parent = EVENTS + "ClientPlayerNetworkEvent"; descriptor = PLAYER; connection = true;
            }
            case EVENTS + "ClientPlayerNetworkEvent$LoggingOut" -> {
                callback = "logout"; parent = EVENTS + "ClientPlayerNetworkEvent"; descriptor = PLAYER; connection = false;
            }
            default -> throw new IllegalArgumentException("Unsupported world-observer target");
        }
        try (DataInputStream input = new DataInputStream(new ByteArrayInputStream(original))) {
            if (input.readInt() != 0xCAFEBABE || input.readUnsignedShort() != 0 || input.readUnsignedShort() != 65) {
                throw new IllegalArgumentException("Unsupported class version");
            }
            int count = input.readUnsignedShort();
            if (count < 1 || count + 6 > 65535) throw new IllegalArgumentException("Constant-pool bound");
            String[] strings = new String[count];
            int[] tags = new int[count], left = new int[count], right = new int[count];
            for (int i = 1; i < count; i++) {
                int tag = input.readUnsignedByte(); tags[i] = tag;
                switch (tag) {
                    case 1 -> strings[i] = input.readUTF();
                    case 3, 4 -> input.readInt();
                    case 5, 6 -> { input.readLong(); i++; }
                    case 7, 8, 16, 19, 20 -> left[i] = input.readUnsignedShort();
                    case 9, 10, 11, 12, 17, 18 -> { left[i] = input.readUnsignedShort(); right[i] = input.readUnsignedShort(); }
                    case 15 -> { input.readUnsignedByte(); input.readUnsignedShort(); }
                    default -> throw new IllegalArgumentException("Unsupported constant");
                }
            }
            int poolEnd = original.length - input.available();
            byte[] bodyBytes = input.readAllBytes();
            int offset = -1, oldLength = -1;
            byte[] changed = null;
            try (DataInputStream body = new DataInputStream(new ByteArrayInputStream(bodyBytes))) {
                body.readUnsignedShort();
                if (!target.equals(strings[left[body.readUnsignedShort()]])) throw new IllegalArgumentException("Wrong class");
                if (!parent.equals(strings[left[body.readUnsignedShort()]])) throw new IllegalArgumentException("Wrong superclass");
                body.skipNBytes(2L * body.readUnsignedShort());
                int fields = body.readUnsignedShort();
                for (int i = 0; i < fields; i++) skipMember(body);
                int methods = body.readUnsignedShort();
                for (int i = 0; i < methods; i++) {
                    int flags = body.readUnsignedShort();
                    String name = strings[body.readUnsignedShort()], desc = strings[body.readUnsignedShort()];
                    int attributes = body.readUnsignedShort();
                    for (int k = 0; k < attributes; k++) {
                        String attribute = strings[body.readUnsignedShort()];
                        int length = body.readInt();
                        if (length < 0 || length > body.available()) throw new IllegalArgumentException("Invalid attribute");
                        int start = bodyBytes.length - body.available();
                        if ("<init>".equals(name) && descriptor.equals(desc) && "Code".equals(attribute)) {
                            if (offset != -1 || flags != 1) throw new IllegalArgumentException("Unexpected constructor");
                            byte[] code = Arrays.copyOfRange(bodyBytes, start, start + length);
                            changed = code(code, count + 5, parent, descriptor, connection, strings, tags, left, right);
                            offset = start; oldLength = length;
                        }
                        body.skipNBytes(length);
                    }
                }
            }
            if (offset < 0 || changed == null) throw new IllegalArgumentException("Missing exact constructor");
            try (ByteArrayOutputStream buffer = new ByteArrayOutputStream(original.length + 256);
                 DataOutputStream output = new DataOutputStream(buffer)) {
                output.write(original, 0, 8); output.writeShort(count + 6); output.write(original, 10, poolEnd - 10);
                utf(output, BRIDGE); output.writeByte(7); output.writeShort(count);
                utf(output, callback); utf(output, connection ? "(Ljava/lang/Object;)V" : "()V");
                pair(output, 12, count + 2, count + 3); pair(output, 10, count + 1, count + 4);
                output.write(bodyBytes, 0, offset - 4); output.writeInt(changed.length); output.write(changed);
                output.write(bodyBytes, offset + oldLength, bodyBytes.length - offset - oldLength);
                return buffer.toByteArray();
            }
        }
    }

    private static byte[] code(byte[] original, int reference, String parent, String descriptor, boolean connection,
                               String[] strings, int[] tags, int[] left, int[] right) throws Exception {
        try (DataInputStream input = new DataInputStream(new ByteArrayInputStream(original))) {
            int stack = input.readUnsignedShort(), locals = input.readUnsignedShort(), size = input.readInt();
            boolean tick = descriptor.equals("()V");
            if (size != (tick ? 5 : 8) || locals != (tick ? 1 : 4) || stack < (tick ? 1 : 4)) {
                throw new IllegalArgumentException("Unexpected constructor shape");
            }
            byte[] bytes = input.readNBytes(size);
            int call = tick ? 1 : 4;
            if (bytes[0] != 42 || !tick && (bytes[1] != 43 || bytes[2] != 44 || bytes[3] != 45)
                    || bytes[call] != (byte) 183 || bytes[size - 1] != (byte) 177) {
                throw new IllegalArgumentException("Constructor is not branchless");
            }
            int index = (bytes[call + 1] & 255) << 8 | (bytes[call + 2] & 255);
            if (index <= 0 || index >= tags.length || tags[index] != 10
                    || !parent.equals(strings[left[left[index]]]) || !"<init>".equals(strings[left[right[index]]])
                    || !descriptor.equals(strings[right[right[index]]])) throw new IllegalArgumentException("Wrong super call");
            if (input.readUnsignedShort() != 0) throw new IllegalArgumentException("Unexpected exception handler");
            int added = connection ? 4 : 3;
            byte[] suffix = debugAttributes(input, strings, size, added);
            try (ByteArrayOutputStream buffer = new ByteArrayOutputStream(original.length + 4);
                 DataOutputStream out = new DataOutputStream(buffer)) {
                out.writeShort(stack); out.writeShort(locals); out.writeInt(size + added);
                out.write(bytes, 0, size - 1);
                if (connection) out.writeByte(45);
                out.writeByte(184); out.writeShort(reference); out.writeByte(177);
                out.writeShort(0); out.write(suffix);
                return buffer.toByteArray();
            }
        }
    }

    private static byte[] debugAttributes(DataInputStream input, String[] strings, int size, int added) throws Exception {
        try (ByteArrayOutputStream buffer = new ByteArrayOutputStream(); DataOutputStream output = new DataOutputStream(buffer)) {
            int count = input.readUnsignedShort();
            if (count > 32) throw new IllegalArgumentException("Constructor debug attribute bound");
            output.writeShort(count);
            for (int i = 0; i < count; i++) {
                int name = input.readUnsignedShort(), length = input.readInt();
                if (name <= 0 || name >= strings.length || length < 2 || length > input.available()) {
                    throw new IllegalArgumentException("Invalid constructor debug attribute");
                }
                byte[] raw = input.readNBytes(length);
                try (DataInputStream table = new DataInputStream(new ByteArrayInputStream(raw));
                     ByteArrayOutputStream changed = new ByteArrayOutputStream(length);
                     DataOutputStream out = new DataOutputStream(changed)) {
                    int entries = table.readUnsignedShort(); out.writeShort(entries);
                    boolean lines = "LineNumberTable".equals(strings[name]);
                    boolean variables = "LocalVariableTable".equals(strings[name]) || "LocalVariableTypeTable".equals(strings[name]);
                    if ((!lines && !variables) || length != 2 + entries * (lines ? 4 : 10)) {
                        // The pinned branchless constructors need only these
                        // debug attributes; unknown offsets are never guessed.
                        throw new IllegalArgumentException("Unsupported constructor debug attribute");
                    }
                    for (int entry = 0; entry < entries; entry++) {
                        int start = table.readUnsignedShort();
                        if (start >= size) throw new IllegalArgumentException("Debug start outside constructor");
                        int shifted = start >= size - 1 ? start + added : start;
                        out.writeShort(shifted);
                        if (lines) out.writeShort(table.readUnsignedShort());
                        else {
                            int end = start + table.readUnsignedShort();
                            if (end > size) throw new IllegalArgumentException("Debug range outside constructor");
                            int shiftedEnd = end > size - 1 ? end + added : end;
                            if (shiftedEnd < shifted) throw new IllegalArgumentException("Invalid relocated debug range");
                            out.writeShort(shiftedEnd - shifted);
                            out.writeShort(table.readUnsignedShort()); out.writeShort(table.readUnsignedShort());
                            out.writeShort(table.readUnsignedShort());
                        }
                    }
                    output.writeShort(name); output.writeInt(length); output.write(changed.toByteArray());
                }
            }
            if (input.available() != 0) throw new IllegalArgumentException("Trailing constructor attribute bytes");
            return buffer.toByteArray();
        }
    }

    private static void skipMember(DataInputStream input) throws Exception {
        input.skipNBytes(6); int count = input.readUnsignedShort();
        for (int i = 0; i < count; i++) {
            input.readUnsignedShort(); int length = input.readInt();
            if (length < 0 || length > input.available()) throw new IllegalArgumentException("Invalid member");
            input.skipNBytes(length);
        }
    }
    private static void utf(DataOutputStream out, String s) throws Exception { out.writeByte(1); out.writeUTF(s); }
    private static void pair(DataOutputStream out, int tag, int a, int b) throws Exception {
        out.writeByte(tag); out.writeShort(a); out.writeShort(b);
    }
}
