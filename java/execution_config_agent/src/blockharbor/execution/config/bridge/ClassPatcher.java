package blockharbor.execution.config.bridge;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.util.Arrays;

/** Two fixed-size call-site changes in one hash-checked upstream class. */
public final class ClassPatcher {
    private static final String BRIDGE = "blockharbor/execution/config/bridge/ConfigBridge";
    private static final String OPEN = "(Lnet/neoforged/fml/config/ModConfig;Ljava/nio/file/Path;Ljava/nio/file/Path;)V";
    private static final String LOAD = "(Lnet/neoforged/fml/config/ModConfig;Ljava/nio/file/Path;Ljava/util/function/Function;)V";

    private ClassPatcher() { }

    public static byte[] rewrite(byte[] original) throws Exception {
        try (DataInputStream input = new DataInputStream(new ByteArrayInputStream(original))) {
            if (input.readInt() != 0xCAFEBABE || input.readUnsignedShort() != 0 || input.readUnsignedShort() != 65) {
                throw new IllegalArgumentException("Unsupported class version");
            }
            int count = input.readUnsignedShort();
            String[] strings = new String[count];
            int[] tags = new int[count], left = new int[count], right = new int[count];
            for (int i = 1; i < count; i++) {
                int tag = input.readUnsignedByte();
                tags[i] = tag;
                switch (tag) {
                    case 1 -> strings[i] = input.readUTF();
                    case 3, 4 -> input.readInt();
                    case 5, 6 -> { input.readLong(); i++; }
                    case 7, 8, 16, 19, 20 -> left[i] = input.readUnsignedShort();
                    case 9, 10, 11, 12, 17, 18 -> {
                        left[i] = input.readUnsignedShort();
                        right[i] = input.readUnsignedShort();
                    }
                    case 15 -> { input.readUnsignedByte(); input.readUnsignedShort(); }
                    default -> throw new IllegalArgumentException("Unsupported constant");
                }
            }
            int endPool = original.length - input.available();
            byte[] remainder = input.readAllBytes();
            int resolve = reference(tags, left, right, strings, 11, "java/nio/file/Path", "resolve",
                    "(Ljava/lang/String;)Ljava/nio/file/Path;");
            int installed = reference(tags, left, right, strings, 10, "net/neoforged/fml/config/ModConfig", "setConfig",
                    "(Lnet/neoforged/fml/config/LoadedConfig;Ljava/util/function/Function;)V");
            int resolveNew = count + 5;
            int installedNew = count + 9;
            int patches = 0;
            try (DataInputStream body = new DataInputStream(new ByteArrayInputStream(remainder))) {
                body.skipNBytes(6);
                body.skipNBytes(2L * body.readUnsignedShort());
                int fields = body.readUnsignedShort();
                for (int i = 0; i < fields; i++) skipMember(body);
                int methods = body.readUnsignedShort();
                for (int i = 0; i < methods; i++) {
                    int flags = body.readUnsignedShort();
                    String name = strings[body.readUnsignedShort()];
                    String descriptor = strings[body.readUnsignedShort()];
                    int attributes = body.readUnsignedShort();
                    for (int j = 0; j < attributes; j++) {
                        String attribute = strings[body.readUnsignedShort()];
                        int size = body.readInt();
                        if (size < 0 || size > body.available()) throw new IllegalArgumentException("Invalid attribute");
                        int start = remainder.length - body.available();
                        if ("Code".equals(attribute) && "openConfig".equals(name) && OPEN.equals(descriptor)) {
                            if ((flags & 8) == 0 || u2(remainder, start) != 7 || u2(remainder, start + 2) != 5
                                    || u4(remainder, start + 4) != 158) throw new IllegalArgumentException("Unexpected open code");
                            int site = start + 8 + 75;
                            require(remainder, site, new byte[] {(byte) 185, (byte) (resolve >>> 8), (byte) resolve, 2, 0});
                            remainder[site] = 42; // aload_0: actual ModConfig identity
                            remainder[site + 1] = (byte) 184;
                            put2(remainder, site + 2, resolveNew);
                            remainder[site + 4] = 0;
                            patches++;
                        } else if ("Code".equals(attribute) && "loadConfig".equals(name) && LOAD.equals(descriptor)) {
                            if ((flags & 8) == 0 || u4(remainder, start + 4) != 203) throw new IllegalArgumentException("Unexpected load code");
                            int site = start + 8 + 199;
                            require(remainder, site, new byte[] {(byte) 182, (byte) (installed >>> 8), (byte) installed});
                            remainder[site] = (byte) 184;
                            put2(remainder, site + 1, installedNew);
                            patches++;
                        }
                        body.skipNBytes(size);
                    }
                }
            }
            if (patches != 2 || count + 10 > 65535) throw new IllegalArgumentException("Missing exact call sites");
            try (ByteArrayOutputStream bytes = new ByteArrayOutputStream(original.length + 300);
                 DataOutputStream output = new DataOutputStream(bytes)) {
                output.write(original, 0, 8);
                output.writeShort(count + 10);
                output.write(original, 10, endPool - 10);
                utf(output, BRIDGE);                         // count
                output.writeByte(7); output.writeShort(count); // +1 class
                utf(output, "resolve");                     // +2
                utf(output, "(Ljava/nio/file/Path;Ljava/lang/String;Ljava/lang/Object;)Ljava/nio/file/Path;"); // +3
                pair(output, 12, count + 2, count + 3);      // +4 name+type
                pair(output, 10, count + 1, count + 4);      // +5 method
                utf(output, "installed");                   // +6
                utf(output, "(Ljava/lang/Object;Ljava/lang/Object;Ljava/util/function/Function;)V"); // +7
                pair(output, 12, count + 6, count + 7);      // +8
                pair(output, 10, count + 1, count + 8);      // +9
                output.write(remainder);
                return bytes.toByteArray();
            }
        }
    }

    private static void skipMember(DataInputStream input) throws Exception {
        input.skipNBytes(6);
        int count = input.readUnsignedShort();
        for (int i = 0; i < count; i++) {
            input.readUnsignedShort();
            int length = input.readInt();
            if (length < 0 || length > input.available()) throw new IllegalArgumentException("Invalid member");
            input.skipNBytes(length);
        }
    }

    private static int reference(int[] tags, int[] left, int[] right, String[] strings, int tag,
                                 String owner, String name, String descriptor) {
        int result = -1;
        for (int i = 1; i < tags.length; i++) {
            if (tags[i] == tag && owner.equals(strings[left[left[i]]])
                    && name.equals(strings[left[right[i]]]) && descriptor.equals(strings[right[right[i]]])) {
                if (result != -1) throw new IllegalArgumentException("Duplicate reference");
                result = i;
            }
        }
        if (result < 0) throw new IllegalArgumentException("Missing reference");
        return result;
    }

    private static void require(byte[] value, int offset, byte[] expected) {
        if (!Arrays.equals(Arrays.copyOfRange(value, offset, offset + expected.length), expected)) {
            throw new IllegalArgumentException("Call site differs");
        }
    }

    private static int u2(byte[] bytes, int offset) { return (bytes[offset] & 255) << 8 | bytes[offset + 1] & 255; }
    private static int u4(byte[] bytes, int offset) { return u2(bytes, offset) << 16 | u2(bytes, offset + 2); }
    private static void put2(byte[] bytes, int offset, int value) { bytes[offset] = (byte) (value >>> 8); bytes[offset + 1] = (byte) value; }
    private static void utf(DataOutputStream output, String value) throws Exception { output.writeByte(1); output.writeUTF(value); }
    private static void pair(DataOutputStream output, int tag, int left, int right) throws Exception {
        output.writeByte(tag); output.writeShort(left); output.writeShort(right);
    }
}
