package blockharbor.join.bridge;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Map;

/** Owned straight-line M5 wrappers. No upstream code is compiled or distributed. */
public final class AppearancePatcher {
    static final String PREFIX = "com/quickskin/mod/";
    static final String HELPER = "blockharbor/join/bridge/AppearanceBridge";
    static final Map<String, String> PINS = Map.of(
            PREFIX + "networking/PayloadNetworkTransport", "25b4cd30c307345a19ffc35f992af6dea71c4e427d62621b75c9fe34bc936b85",
            PREFIX + "client/services/PlayerAppearanceService", "985a48bbc5357c33dbce3f5cc2cb2d03ef4769e9e1abe3f43b25d62a65dd1b6e",
            PREFIX + "client/util/MojangSkinUploader", "4a5d515e8803d5e51d69c4c1769de224c46628053334c1ff1390ce5dcd3af8f1",
            PREFIX + "config/ClientConfig", "402b8579449595af13a6c75641c8aeba6203ea0a7930d3e9e29286bcb9c43dec",
            PREFIX + "client/storage/LocalAppearanceStorage", "a9377dcd815bbba6f7ec611fc627160bb7849f4149059ee3bf2351bb420ba354",
            PREFIX + "client/services/LocalAssetManager", "d6adfc29bc0eaa3336d2c6aa3a7242b97e2d2dc65bdef0e7ee76750ba0f981b4");
    private record Hook(String name, String descriptor, int flags, String kind, int locals) { }
    private AppearancePatcher() { }
    private static List<Hook> hooks(String target) {
        String payload = "Lnet/minecraft/network/protocol/common/custom/CustomPacketPayload;";
        if (target.equals(PREFIX + "networking/PayloadNetworkTransport")) return List.of(
                new Hook("sendToServer", "(" + payload + ")V", 1, "void", 2),
                new Hook("sendToPlayer", "(Lnet/minecraft/server/level/ServerPlayer;" + payload + ")V", 1, "void", 3),
                new Hook("canServerReceive", "(Lnet/minecraft/network/protocol/common/custom/CustomPacketPayload$Type;)Z", 1, "false", 2),
                new Hook("canPlayerReceive", "(Lnet/minecraft/server/level/ServerPlayer;Lnet/minecraft/network/protocol/common/custom/CustomPacketPayload$Type;)Z", 1, "false", 3));
        if (target.equals(PREFIX + "client/services/PlayerAppearanceService")) return List.of(new Hook("syncIfLocal", "(Ljava/util/UUID;)V", 2, "selection", 2));
        if (target.equals(PREFIX + "client/util/MojangSkinUploader")) return List.of(new Hook("uploadSkin", "(L" + PREFIX + "common/data/AssetMetadata;)L" + PREFIX + "client/util/MojangSkinUploader$UploadResult;", 9, "upload", 1));
        if (target.equals(PREFIX + "config/ClientConfig")) return List.of(new Hook("save", "()Z", 33, "false", 1), new Hook("save", "(Ljava/nio/file/Path;)Z", 32, "false", 2));
        if (target.equals(PREFIX + "client/storage/LocalAppearanceStorage")) return List.of(
                new Hook("savePlayerPreferences", "(Ljava/util/UUID;Ljava/lang/String;Ljava/lang/String;)V", 33, "void", 4),
                new Hook("savePreferencesData", "(L" + PREFIX + "client/storage/LocalAppearanceStorage$PreferencesData;)Z", 2, "false", 2));
        if (target.equals(PREFIX + "client/services/LocalAssetManager")) return List.of(new Hook("savePreferences", "()V", 2, "void", 1));
        throw bad();
    }
    public static byte[] rewrite(byte[] original, String target) throws Exception {
        if (!PINS.containsKey(target) || !PINS.get(target).equals(JoinFiles.hash(original))) throw bad();
        return shape(original, target, hooks(target));
    }
    private static byte[] shape(byte[] original, String target, List<Hook> hooks) throws Exception {
        if (original.length < 20 || original.length > 1024 * 1024) throw bad();
        try (DataInputStream in = new DataInputStream(new ByteArrayInputStream(original))) {
            int expectedVersion = target.equals(PREFIX + "config/ClientConfig")
                    || target.equals(PREFIX + "client/storage/LocalAppearanceStorage") ? 61 : 65;
            if (in.readInt() != 0xcafebabe || in.readUnsignedShort() != 0 || in.readUnsignedShort() != expectedVersion) throw bad();
            int count = in.readUnsignedShort(); if (count < 1 || count > 64000) throw bad();
            String[] strings = new String[count]; int[] links = new int[count];
            for (int i = 1; i < count; i++) {
                switch (in.readUnsignedByte()) {
                    case 1 -> strings[i] = in.readUTF(); case 3, 4 -> in.readInt(); case 5, 6 -> { in.readLong(); i++; }
                    case 7, 8, 16, 19, 20 -> links[i] = in.readUnsignedShort(); case 9, 10, 11, 12, 17, 18 -> in.skipNBytes(4);
                    case 15 -> in.skipNBytes(3); default -> throw bad();
                }
            }
            int poolEnd = original.length - in.available(); byte[] body = in.readAllBytes();
            try (DataInputStream b = new DataInputStream(new ByteArrayInputStream(body))) {
                b.readUnsignedShort(); if (!target.equals(strings[links[b.readUnsignedShort()]])) throw bad(); b.readUnsignedShort();
                b.skipNBytes(b.readUnsignedShort() * 2L); for (int i = b.readUnsignedShort(); i > 0; i--) skipMember(b);
                int offset = body.length - b.available(), methods = b.readUnsignedShort();
                Pool pool = new Pool(count); int helper = pool.type(HELPER), code = index(strings, "Code");
                List<byte[]> kept = new ArrayList<>(), wrappers = new ArrayList<>();
                for (int i = 0; i < methods; i++) {
                    int start = body.length - b.available(); int flags = b.readUnsignedShort(), name = b.readUnsignedShort(), descriptor = b.readUnsignedShort();
                    for (int n = b.readUnsignedShort(); n > 0; n--) skipAttribute(b);
                    byte[] member = Arrays.copyOfRange(body, start, body.length - b.available());
                    if (strings[name].startsWith("blockharbor$")) throw bad();
                    Hook hook = hooks.stream().filter(h -> h.name().equals(strings[name]) && h.descriptor().equals(strings[descriptor])).findFirst().orElse(null);
                    if (hook != null) {
                        if (flags != hook.flags()) throw bad(); int renamed = pool.utf("blockharbor$original$" + hook.name());
                        int privateFlags = (flags & ~5) | 2; member[0] = (byte) (privateFlags >>> 8); member[1] = (byte) privateFlags;
                        member[2] = (byte) (renamed >>> 8); member[3] = (byte) renamed;
                        wrappers.add(wrapper(hook, name, descriptor, code, helper, pool));
                    }
                    kept.add(member);
                }
                if (wrappers.size() != hooks.size()) throw bad(); byte[] suffix = b.readAllBytes();
                try (ByteArrayOutputStream raw = new ByteArrayOutputStream(original.length + 1500); DataOutputStream out = new DataOutputStream(raw)) {
                    out.write(original, 0, 8); out.writeShort(pool.next); out.write(original, 10, poolEnd - 10); out.write(pool.bytes.toByteArray());
                    out.write(body, 0, offset); out.writeShort(methods + wrappers.size());
                    for (byte[] member : kept) out.write(member); for (byte[] member : wrappers) out.write(member); out.write(suffix); return raw.toByteArray();
                }
            }
        }
    }
    private static byte[] wrapper(Hook h, int name, int desc, int code, int helper, Pool p) throws Exception {
        byte[] instructions; int stack;
        switch (h.kind()) {
            case "void" -> { instructions = new byte[]{(byte)177}; stack = 0; }
            case "false" -> { instructions = new byte[]{3, (byte)172}; stack = 1; }
            case "selection" -> {
                int ref = p.method(helper, "selection", "(Ljava/lang/Object;Ljava/lang/Object;)V");
                instructions = new byte[]{42,43,(byte)184,(byte)(ref >>> 8),(byte)ref,(byte)177}; stack = 2;
            }
            case "upload" -> {
                int result = p.type(PREFIX + "client/util/MojangSkinUploader$UploadResult");
                int message = p.string("This BlockHarbor window uses private room skins. Public upload is disabled.");
                int ctor = p.method(result, "<init>", "(ZLjava/lang/String;I)V");
                instructions = new byte[]{(byte)187,(byte)(result >>> 8),(byte)result,89,3,19,(byte)(message >>> 8),(byte)message,17,1,(byte)147,
                        (byte)183,(byte)(ctor >>> 8),(byte)ctor,(byte)176}; stack = 5;
            }
            default -> throw bad();
        }
        try (ByteArrayOutputStream raw = new ByteArrayOutputStream(); DataOutputStream out = new DataOutputStream(raw)) {
            out.writeShort(h.flags()); out.writeShort(name); out.writeShort(desc); out.writeShort(1); out.writeShort(code);
            out.writeInt(instructions.length + 12); out.writeShort(stack); out.writeShort(h.locals()); out.writeInt(instructions.length);
            out.write(instructions); out.writeShort(0); out.writeShort(0); return raw.toByteArray();
        }
    }
    private static final class Pool {
        final ByteArrayOutputStream bytes = new ByteArrayOutputStream(); final DataOutputStream out = new DataOutputStream(bytes); int next;
        Pool(int next) { this.next = next; }
        int utf(String value) throws Exception { int n = next++; out.writeByte(1); out.writeUTF(value); return n; }
        int type(String name) throws Exception { int s = utf(name), n = next++; out.writeByte(7); out.writeShort(s); return n; }
        int string(String text) throws Exception { int s = utf(text), n = next++; out.writeByte(8); out.writeShort(s); return n; }
        int method(int owner, String name, String desc) throws Exception {
            int a = utf(name), b = utf(desc), nt = next++; out.writeByte(12); out.writeShort(a); out.writeShort(b);
            int ref = next++; out.writeByte(10); out.writeShort(owner); out.writeShort(nt); return ref;
        }
    }
    private static int index(String[] values, String value) { for (int i = 1; i < values.length; i++) if (value.equals(values[i])) return i; throw bad(); }
    private static void skipMember(DataInputStream in) throws Exception { in.skipNBytes(6); for (int i = in.readUnsignedShort(); i > 0; i--) skipAttribute(in); }
    private static void skipAttribute(DataInputStream in) throws Exception { in.readUnsignedShort(); int n = in.readInt(); if (n < 0 || n > in.available()) throw bad(); in.skipNBytes(n); }
    private static IllegalArgumentException bad() { return new IllegalArgumentException("Unsupported pinned appearance producer"); }
}
