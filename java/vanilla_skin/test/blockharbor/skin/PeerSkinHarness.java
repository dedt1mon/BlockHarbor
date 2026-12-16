package blockharbor.skin;

import java.util.Collections;
import java.util.Map;
import java.util.UUID;

/** Run using the adapter and application-produced peer pointer, with the release's authlib. */
public final class PeerSkinHarness {
    public static void main(String[] args) throws Exception {
        UUID player = UUID.fromString(args[0]);
        String model = args[1], hash = args[2], name = args[3];
        String base = "com.mojang.authlib.minecraft.MinecraftProfileTexture";
        Object skin;
        try {
            Class<?> type = Class.forName(base + "s");
            Object empty = type.getField("EMPTY").get(null);
            if (SkinAgent.local(UUID.randomUUID(), empty) != empty) throw new AssertionError();
            Object result = SkinAgent.local(player, empty);
            skin = type.getMethod("skin").invoke(result);
            if (skin == null || !type.getMethod("signatureState").invoke(result).toString().equals("UNSIGNED"))
                throw new AssertionError();
            if (SkinAgent.local(player, result) != result) throw new AssertionError("replaced existing skin");
        } catch (ClassNotFoundException old) {
            java.lang.reflect.Constructor<?> make = Class.forName("com.mojang.authlib.GameProfile")
                    .getConstructor(UUID.class, String.class);
            Object peer = make.newInstance(player, name);
            Object wrongName = make.newInstance(player, name + "1");
            Map<?, ?> original = Collections.emptyMap();
            if (SkinAgent.legacy(wrongName, true, original) != original) throw new AssertionError();
            Object key = Class.forName(base + "$Type").getField("SKIN").get(null);
            Map<?, ?> displayed = SkinAgent.legacy(peer, true, original);
            skin = displayed.get(key);
            if (skin == null || !original.isEmpty() || SkinAgent.legacy(peer, true, displayed) != displayed)
                throw new AssertionError("missing peer or changed authenticated texture");
        }
        if (!skin.getClass().getMethod("getHash").invoke(skin).equals(hash)) throw new AssertionError();
        if (!skin.getClass().getMethod("getMetadata", String.class).invoke(skin, "model").equals(model))
            throw new AssertionError();
        System.out.println("PASS offline peer " + name + " " + model + ", texture hash and original binding verified");
    }
}
