package blockharbor.join.bridge;

import java.io.ByteArrayInputStream;
import java.io.DataInputStream;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/** Verifies that NeoForge actually merged the pinned Quick Skin consumer into PlayerInfo. */
final class AppearanceConsumer {
    private final String[] strings;
    private final int[] tags, first, second;
    private final Map<String, byte[]> methods = new HashMap<>();
    private final String owner;
    private record Ref(String owner, String name, String descriptor) { }
    private AppearanceConsumer(byte[] bytes) throws Exception {
        if (bytes == null || bytes.length < 20 || bytes.length > 1024 * 1024) throw bad();
        try (DataInputStream in = new DataInputStream(new ByteArrayInputStream(bytes))) {
            if (in.readInt() != 0xcafebabe || in.readUnsignedShort() != 0 || in.readUnsignedShort() != 65) throw bad();
            int count = in.readUnsignedShort(); strings = new String[count]; tags = new int[count]; first = new int[count]; second = new int[count];
            for (int i = 1; i < count; i++) {
                int tag = in.readUnsignedByte(); tags[i] = tag;
                switch (tag) {
                    case 1 -> strings[i] = in.readUTF(); case 3,4 -> in.readInt(); case 5,6 -> { in.readLong(); i++; }
                    case 7,8,16,19,20 -> first[i] = in.readUnsignedShort();
                    case 9,10,11,12,17,18 -> { first[i] = in.readUnsignedShort(); second[i] = in.readUnsignedShort(); }
                    case 15 -> { in.readUnsignedByte(); in.readUnsignedShort(); } default -> throw bad();
                }
            }
            in.readUnsignedShort(); owner = strings[first[in.readUnsignedShort()]]; in.readUnsignedShort(); in.skipNBytes(in.readUnsignedShort() * 2L);
            members(in, false); members(in, true);
        }
    }
    private void members(DataInputStream in, boolean keep) throws Exception {
        for (int i = in.readUnsignedShort(); i > 0; i--) {
            in.readUnsignedShort(); String name = strings[in.readUnsignedShort()], descriptor = strings[in.readUnsignedShort()];
            for (int n = in.readUnsignedShort(); n > 0; n--) {
                String kind = strings[in.readUnsignedShort()]; int size = in.readInt(); if (size < 0 || size > in.available()) throw bad(); byte[] raw = in.readNBytes(size);
                if (keep && kind.equals("Code")) {
                    if (size < 12) throw bad(); int length = java.nio.ByteBuffer.wrap(raw, 4, 4).getInt(); if (length < 1 || length > size - 12) throw bad();
                    if (methods.put(name + descriptor, java.util.Arrays.copyOfRange(raw, 8, 8 + length)) != null) throw bad();
                }
            }
        }
    }
    private List<Ref> calls(byte[] code) { return references(code, false); }
    private List<Ref> references(byte[] code, boolean fields) {
        if (code == null) throw bad(); List<Ref> calls = new ArrayList<>();
        for (int at = 0; at < code.length;) {
            int op = code[at] & 255, size = 1;
            if (op == 16 || op == 18 || op >= 21 && op <= 25 || op >= 54 && op <= 58 || op == 169 || op == 188) size = 2;
            else if (op == 17 || op == 19 || op == 20 || op == 132 || op >= 153 && op <= 168 || op >= 178 && op <= 184 || op == 187 || op == 189 || op == 192 || op == 193 || op == 198 || op == 199) size = 3;
            else if (op == 197) size = 4;
            else if (op == 185 || op == 186 || op == 200 || op == 201) size = 5;
            else if (op == 196) { if (at + 1 >= code.length) throw bad(); size = (code[at + 1] & 255) == 132 ? 6 : 4; }
            else if (op == 170 || op == 171) {
                int aligned = (at + 4) & ~3; if (aligned + 8 > code.length) throw bad();
                if (op == 170) { if (aligned + 12 > code.length) throw bad(); long low = i4(code, aligned + 4), high = i4(code, aligned + 8); long n = high - low + 1; if (n < 0 || n > 65536) throw bad(); size = (int) (aligned + 12L + n * 4 - at); }
                else { int n = i4(code, aligned + 4); if (n < 0 || n > 65536) throw bad(); size = aligned + 8 + n * 8 - at; }
            }
            if (size <= 0 || size > code.length - at) throw bad();
            if (fields ? op == 181 : op >= 182 && op <= 185) {
                int index = (code[at + 1] & 255) << 8 | code[at + 2] & 255;
                if (index <= 0 || index >= tags.length || (fields ? tags[index] != 9 : tags[index] != 10 && tags[index] != 11)) throw bad();
                int nt = second[index]; calls.add(new Ref(strings[first[first[index]]], strings[first[nt]], strings[second[nt]]));
            }
            at += size;
        }
        return calls;
    }
    static void verify(byte[] bytes) throws Exception {
        AppearanceConsumer c = new AppearanceConsumer(bytes); if (!c.owner.equals(AppearanceBridge.PLAYER_INFO)) throw bad();
        String desc = "(Lorg/spongepowered/asm/mixin/injection/callback/CallbackInfoReturnable;)V";
        List<String> hooks = c.methods.keySet().stream().filter(n -> n.contains("quickskin$overrideSkinTail") && n.endsWith(desc)).toList(); if (hooks.size() != 1) throw bad();
        String hook = hooks.getFirst(), name = hook.substring(0, hook.length() - desc.length()); List<Ref> calls = c.calls(c.methods.get(hook));
        String service = AppearancePatcher.PREFIX + "client/services/PlayerAppearanceService";
        for (Ref ref : List.of(new Ref(service, "hasActiveSkin", "(Ljava/util/UUID;)Z"), new Ref(service, "getSkinLocation", "(Ljava/util/UUID;)Lnet/minecraft/resources/ResourceLocation;"),
                new Ref(service, "getModelName", "(Ljava/util/UUID;)Ljava/lang/String;"), new Ref("com/mojang/authlib/GameProfile", "getId", "()Ljava/util/UUID;"),
                new Ref("org/spongepowered/asm/mixin/injection/callback/CallbackInfoReturnable", "setReturnValue", "(Ljava/lang/Object;)V"))) if (!calls.contains(ref)) throw bad();
        if (!c.calls(c.methods.get("getSkin()Lnet/minecraft/client/resources/PlayerSkin;")).contains(new Ref(c.owner, name, desc))) throw bad();
        byte[] refresh = c.methods.get("quickskin$refreshSkinLookup()V");
        if (!c.calls(refresh).contains(new Ref(c.owner, "createSkinLookup", "(Lcom/mojang/authlib/GameProfile;)Ljava/util/function/Supplier;"))) throw bad();
        for (Ref ref : List.of(new Ref(c.owner, "skinLookup", "Ljava/util/function/Supplier;"), new Ref(c.owner, "quickskin$cachedSkin", "Lnet/minecraft/client/resources/PlayerSkin;"),
                new Ref(c.owner, "quickskin$cachedOriginalTexture", "Lnet/minecraft/resources/ResourceLocation;"))) if (!c.references(refresh, true).contains(ref)) throw bad();
    }
    private static int i4(byte[] code, int at) { return java.nio.ByteBuffer.wrap(code, at, 4).getInt(); }
    private static IllegalArgumentException bad() { return new IllegalArgumentException("Actual private skin render consumer absent"); }
}
