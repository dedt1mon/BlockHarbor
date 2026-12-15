package blockharbor.execution.datapack.bridge;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.Set;

/** Adds bounded path hooks to exact, otherwise unchanged upstream Paxi methods. */
public final class ClassPatcher {
    public static final String TARGET = "com/yungnickyoung/minecraft/paxi/PaxiRepositorySource";
    public static final String METHOD = "createPackResourcesSupplier";
    public static final String DESCRIPTOR = "(Ljava/nio/file/Path;)Lnet/minecraft/server/packs/repository/Pack$ResourcesSupplier;";
    public static final String CONSTRUCTOR = "(Ljava/nio/file/Path;Lnet/minecraft/server/packs/PackType;Ljava/io/File;)V";
    public static final String SHA256 = "37505946b5cfb488c7f861d2f330b58c29df9ccf9c05bb5c5d0d2878ef9350da";
    public static final int SIZE = 12399;
    private static final String BRIDGE = "blockharbor/execution/datapack/bridge/DatapackBridge";
    private static final String ROUTE = "(Ljava/lang/Object;Ljava/nio/file/Path;)Ljava/nio/file/Path;";
    private static final String ORDER_ROUTE = "(Ljava/nio/file/Path;Ljava/lang/Object;Ljava/io/File;)Ljava/io/File;";
    private static final byte[] FACTORY = HexFormat.of().parseHex(
            "2bb9002501004d2cb600349900192cb600e0130131b6013399000cbb0137592bb70139b0"
            + "2cb6002b99001dbb002c592c13013cb700beb6003499000cbb013e592bb70140b0"
            + "bb0141592cb80143ba01470000b7014bbf");
    private static final byte[] STACK_MAP = HexFormat.of().parseHex("0002fc002407002c20");
    private static final byte[] CONSTRUCTOR_CODE = HexFormat.of().parseHex(
            "2a2b2cb2000101b700072abb000d59b7000fb500122abb000d59b7000fb500182a2db5001bb1");

    private record Mutation(int offset, int oldLength, byte[] changed) { }

    private ClassPatcher() { }

    public static byte[] rewrite(byte[] original) throws Exception {
        return rewrite(original, false);
    }

    public static byte[] rewrite(byte[] original, boolean ordering) throws Exception {
        if (original == null || original.length != SIZE || !DatapackBridge.sha256(original).equals(SHA256)) throw invalid();
        try (DataInputStream input = new DataInputStream(new ByteArrayInputStream(original))) {
            if (input.readInt() != 0xCAFEBABE || input.readUnsignedShort() != 0 || input.readUnsignedShort() != 65) throw invalid();
            int count = input.readUnsignedShort();
            int added = ordering ? 10 : 6;
            if (count < 1 || count + added > 65535) throw invalid();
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
            byte[] bodyBytes = input.readAllBytes();
            var mutations = new ArrayList<Mutation>();
            boolean factory = false, constructor = false;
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
                            if (factory || flags != 2) throw invalid();
                            mutations.add(new Mutation(start, length,
                                    code(Arrays.copyOfRange(bodyBytes, start, start + length), count + 5, strings, false)));
                            factory = true;
                        } else if (ordering && name.equals("<init>") && CONSTRUCTOR.equals(descriptor) && "Code".equals(attribute)) {
                            if (constructor || flags != 1) throw invalid();
                            mutations.add(new Mutation(start, length,
                                    code(Arrays.copyOfRange(bodyBytes, start, start + length), count + 9, strings, true)));
                            constructor = true;
                        }
                        body.skipNBytes(length);
                    }
                }
            }
            if (!factory || ordering != constructor || mutations.size() != (ordering ? 2 : 1)) throw invalid();
            try (ByteArrayOutputStream buffer = new ByteArrayOutputStream(original.length + 256);
                 DataOutputStream output = new DataOutputStream(buffer)) {
                output.write(original, 0, 8); output.writeShort(count + added); output.write(original, 10, poolEnd - 10);
                utf(output, BRIDGE); output.writeByte(7); output.writeShort(count);
                utf(output, "route"); utf(output, ROUTE);
                pair(output, 12, count + 2, count + 3); pair(output, 10, count + 1, count + 4);
                if (ordering) {
                    utf(output, "routeOrder"); utf(output, ORDER_ROUTE);
                    pair(output, 12, count + 6, count + 7); pair(output, 10, count + 1, count + 8);
                }
                int position = 0;
                for (Mutation mutation : mutations) {
                    if (mutation.offset() - 4 < position) throw invalid();
                    output.write(bodyBytes, position, mutation.offset() - 4 - position);
                    output.writeInt(mutation.changed().length); output.write(mutation.changed());
                    position = mutation.offset() + mutation.oldLength();
                }
                output.write(bodyBytes, position, bodyBytes.length - position);
                return buffer.toByteArray();
            }
        }
    }

    private static byte[] code(byte[] original, int reference, String[] strings, boolean constructor) throws Exception {
        int prefix = constructor ? 7 : 6;
        byte[] expected = constructor ? CONSTRUCTOR_CODE : FACTORY;
        try (DataInputStream input = new DataInputStream(new ByteArrayInputStream(original));
             ByteArrayOutputStream buffer = new ByteArrayOutputStream(original.length + prefix);
             DataOutputStream output = new DataOutputStream(buffer)) {
            int stack = input.readUnsignedShort(), locals = input.readUnsignedShort(), size = input.readInt();
            if (stack != (constructor ? 5 : 4) || locals != (constructor ? 4 : 3)
                    || size != expected.length || !Arrays.equals(input.readNBytes(size), expected)
                    || input.readUnsignedShort() != 0) throw invalid();
            output.writeShort(stack); output.writeShort(locals); output.writeInt(size + prefix);
            if (constructor) {
                // No uninitialized receiver escapes: only the three constructor
                // arguments enter the static hook, before the original super call.
                output.writeByte(43); output.writeByte(44); output.writeByte(45);
                output.writeByte(184); output.writeShort(reference); output.writeByte(78);
            } else {
                output.writeByte(42); output.writeByte(43); output.writeByte(184); output.writeShort(reference); output.writeByte(76);
            }
            output.write(expected); output.writeShort(0);
            int attributes = input.readUnsignedShort();
            if (attributes != (constructor ? 2 : 3)) throw invalid();
            output.writeShort(attributes);
            Set<String> names = new HashSet<>();
            for (int i = 0; i < attributes; i++) {
                int index = input.readUnsignedShort(), length = input.readInt();
                if (index <= 0 || index >= strings.length || length < 2 || length > input.available()) throw invalid();
                String name = strings[index];
                if (!names.add(name)) throw invalid();
                byte[] raw = input.readNBytes(length), changed;
                if (name.equals("StackMapTable")) {
                    if (constructor || !Arrays.equals(raw, STACK_MAP)) throw invalid();
                    changed = raw.clone(); changed[4] = 42; // First append-frame offset 36 + the six-byte prefix.
                } else {
                    changed = debug(raw, name, size, prefix);
                }
                output.writeShort(index); output.writeInt(changed.length); output.write(changed);
            }
            if (input.available() != 0 || !names.equals(constructor ? Set.of("LineNumberTable", "LocalVariableTable")
                    : Set.of("LineNumberTable", "LocalVariableTable", "StackMapTable"))) throw invalid();
            return buffer.toByteArray();
        }
    }

    private static byte[] debug(byte[] raw, String name, int size, int prefix) throws Exception {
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
                output.writeShort(start + prefix);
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
