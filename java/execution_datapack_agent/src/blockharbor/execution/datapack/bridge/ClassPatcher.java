package blockharbor.execution.datapack.bridge;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.util.Arrays;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.Set;

/** Prepends a path-only hook to one exact, unmodified upstream Paxi factory. */
public final class ClassPatcher {
    public static final String TARGET = "com/yungnickyoung/minecraft/paxi/PaxiRepositorySource";
    public static final String METHOD = "createPackResourcesSupplier";
    public static final String DESCRIPTOR = "(Ljava/nio/file/Path;)Lnet/minecraft/server/packs/repository/Pack$ResourcesSupplier;";
    public static final String SHA256 = "37505946b5cfb488c7f861d2f330b58c29df9ccf9c05bb5c5d0d2878ef9350da";
    public static final int SIZE = 12399;
    private static final String BRIDGE = "blockharbor/execution/datapack/bridge/DatapackBridge";
    private static final String ROUTE = "(Ljava/lang/Object;Ljava/nio/file/Path;)Ljava/nio/file/Path;";
    private static final byte[] FACTORY = HexFormat.of().parseHex(
            "2bb9002501004d2cb600349900192cb600e0130131b6013399000cbb0137592bb70139b0"
            + "2cb6002b99001dbb002c592c13013cb700beb6003499000cbb013e592bb70140b0"
            + "bb0141592cb80143ba01470000b7014bbf");
    private static final byte[] STACK_MAP = HexFormat.of().parseHex("0002fc002407002c20");

    private ClassPatcher() { }

    public static byte[] rewrite(byte[] original) throws Exception {
        if (original == null || original.length != SIZE || !DatapackBridge.sha256(original).equals(SHA256)) throw invalid();
        try (DataInputStream input = new DataInputStream(new ByteArrayInputStream(original))) {
            if (input.readInt() != 0xCAFEBABE || input.readUnsignedShort() != 0 || input.readUnsignedShort() != 65) throw invalid();
            int count = input.readUnsignedShort();
            if (count < 1 || count + 6 > 65535) throw invalid();
            String[] strings = new String[count];
            int[] classes = new int[count];
            for (int i = 1; i < count; i++) {
                switch (input.readUnsignedByte()) {
                    case 1 -> strings[i] = input.readUTF();
                    case 3, 4 -> input.readInt();
                    case 5, 6 -> { input.readLong(); i++; }
                    case 7 -> classes[i] = input.readUnsignedShort();
                    case 8, 16, 19, 20 -> input.readUnsignedShort();
                    case 9, 10, 11, 12, 17, 18 -> { input.readUnsignedShort(); input.readUnsignedShort(); }
                    case 15 -> { input.readUnsignedByte(); input.readUnsignedShort(); }
                    default -> throw invalid();
                }
            }
            int poolEnd = original.length - input.available();
            byte[] bodyBytes = input.readAllBytes(), changed = null;
            int offset = -1, oldLength = -1;
            try (DataInputStream body = new DataInputStream(new ByteArrayInputStream(bodyBytes))) {
                body.readUnsignedShort();
                if (!TARGET.equals(strings[classes[body.readUnsignedShort()]])) throw invalid();
                body.readUnsignedShort();
                body.skipNBytes(2L * body.readUnsignedShort());
                int fields = body.readUnsignedShort();
                for (int i = 0; i < fields; i++) skipMember(body);
                int methods = body.readUnsignedShort();
                for (int i = 0; i < methods; i++) {
                    int flags = body.readUnsignedShort();
                    String name = strings[body.readUnsignedShort()], descriptor = strings[body.readUnsignedShort()];
                    int attributes = body.readUnsignedShort();
                    for (int j = 0; j < attributes; j++) {
                        String attribute = strings[body.readUnsignedShort()];
                        int length = body.readInt();
                        if (length < 0 || length > body.available()) throw invalid();
                        int start = bodyBytes.length - body.available();
                        if (METHOD.equals(name) && DESCRIPTOR.equals(descriptor) && "Code".equals(attribute)) {
                            if (offset >= 0 || flags != 2) throw invalid();
                            changed = code(Arrays.copyOfRange(bodyBytes, start, start + length), count + 5, strings);
                            offset = start; oldLength = length;
                        }
                        body.skipNBytes(length);
                    }
                }
            }
            if (offset < 0 || changed == null) throw invalid();
            try (ByteArrayOutputStream buffer = new ByteArrayOutputStream(original.length + 256);
                 DataOutputStream output = new DataOutputStream(buffer)) {
                output.write(original, 0, 8); output.writeShort(count + 6); output.write(original, 10, poolEnd - 10);
                utf(output, BRIDGE); output.writeByte(7); output.writeShort(count);
                utf(output, "route"); utf(output, ROUTE);
                pair(output, 12, count + 2, count + 3); pair(output, 10, count + 1, count + 4);
                output.write(bodyBytes, 0, offset - 4); output.writeInt(changed.length); output.write(changed);
                output.write(bodyBytes, offset + oldLength, bodyBytes.length - offset - oldLength);
                return buffer.toByteArray();
            }
        }
    }

    private static byte[] code(byte[] original, int reference, String[] strings) throws Exception {
        try (DataInputStream input = new DataInputStream(new ByteArrayInputStream(original));
             ByteArrayOutputStream buffer = new ByteArrayOutputStream(original.length + 6);
             DataOutputStream output = new DataOutputStream(buffer)) {
            int stack = input.readUnsignedShort(), locals = input.readUnsignedShort(), size = input.readInt();
            if (stack != 4 || locals != 3 || size != FACTORY.length || !Arrays.equals(input.readNBytes(size), FACTORY)
                    || input.readUnsignedShort() != 0) throw invalid();
            output.writeShort(stack); output.writeShort(locals); output.writeInt(size + 6);
            output.writeByte(42); output.writeByte(43); output.writeByte(184); output.writeShort(reference); output.writeByte(76);
            output.write(FACTORY); output.writeShort(0);
            int attributes = input.readUnsignedShort();
            if (attributes != 3) throw invalid();
            output.writeShort(attributes);
            Set<String> names = new HashSet<>();
            for (int i = 0; i < attributes; i++) {
                int index = input.readUnsignedShort(), length = input.readInt();
                if (index <= 0 || index >= strings.length || length < 2 || length > input.available()) throw invalid();
                String name = strings[index];
                if (!names.add(name)) throw invalid();
                byte[] raw = input.readNBytes(length), changed;
                if (name.equals("StackMapTable")) {
                    if (!Arrays.equals(raw, STACK_MAP)) throw invalid();
                    changed = raw.clone(); changed[4] = 42; // First append-frame offset 36 + the six-byte prefix.
                } else {
                    changed = debug(raw, name, size);
                }
                output.writeShort(index); output.writeInt(changed.length); output.write(changed);
            }
            if (input.available() != 0 || !names.equals(Set.of("LineNumberTable", "LocalVariableTable", "StackMapTable"))) throw invalid();
            return buffer.toByteArray();
        }
    }

    private static byte[] debug(byte[] raw, String name, int size) throws Exception {
        boolean lines = name.equals("LineNumberTable"), variables = name.equals("LocalVariableTable");
        if (!lines && !variables) throw invalid();
        try (DataInputStream input = new DataInputStream(new ByteArrayInputStream(raw));
             ByteArrayOutputStream buffer = new ByteArrayOutputStream(raw.length);
             DataOutputStream output = new DataOutputStream(buffer)) {
            int count = input.readUnsignedShort();
            if (raw.length != 2 + count * (lines ? 4 : 10)) throw invalid();
            output.writeShort(count);
            for (int i = 0; i < count; i++) {
                int start = input.readUnsignedShort();
                if (start >= size) throw invalid();
                output.writeShort(start + 6);
                if (lines) output.writeShort(input.readUnsignedShort());
                else {
                    int length = input.readUnsignedShort();
                    if (start + length > size) throw invalid();
                    output.writeShort(length); output.writeShort(input.readUnsignedShort());
                    output.writeShort(input.readUnsignedShort()); output.writeShort(input.readUnsignedShort());
                }
            }
            return buffer.toByteArray();
        }
    }

    private static void skipMember(DataInputStream input) throws Exception {
        input.readUnsignedShort(); input.readUnsignedShort(); input.readUnsignedShort();
        int count = input.readUnsignedShort();
        for (int i = 0; i < count; i++) {
            input.readUnsignedShort(); int length = input.readInt();
            if (length < 0 || length > input.available()) throw invalid();
            input.skipNBytes(length);
        }
    }

    private static void utf(DataOutputStream output, String value) throws Exception { output.writeByte(1); output.writeUTF(value); }
    private static void pair(DataOutputStream output, int tag, int left, int right) throws Exception {
        output.writeByte(tag); output.writeShort(left); output.writeShort(right);
    }
    private static IllegalArgumentException invalid() { return new IllegalArgumentException("Unreviewed Paxi factory"); }
}
