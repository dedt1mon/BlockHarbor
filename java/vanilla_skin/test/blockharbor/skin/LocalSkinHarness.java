package blockharbor.skin;

import java.util.Collections;
import java.util.Map;
import java.util.UUID;

/** Invoke with -javaagent and an official client's authlib and dependencies. */
public final class LocalSkinHarness {
    public static void main(String[] args) throws Exception {
        UUID player = UUID.fromString(args[0]);
        String model = args[1];
        String hash = args[2];
        String base = "com.mojang.authlib.minecraft.MinecraftProfileTexture";
        Object skin;
        try {
            Class<?> type = Class.forName(base + "s");
            Object original = type.getField("EMPTY").get(null);
            if (SkinAgent.local(UUID.randomUUID(), original) != original) throw new AssertionError();
            Object replacement = SkinAgent.local(player, original);
            skin = type.getMethod("skin").invoke(replacement);
            if (skin == null || !type.getMethod("signatureState").invoke(replacement).toString().equals("UNSIGNED"))
                throw new AssertionError();
        } catch (ClassNotFoundException older) {
            var constructor = Class.forName("com.mojang.authlib.GameProfile").getConstructor(UUID.class, String.class);
            var self = constructor.newInstance(player, "LocalSteve");
            var peer = constructor.newInstance(UUID.randomUUID(), "LocalSteve");
            Map<?, ?> original = Collections.emptyMap();
            if (SkinAgent.legacy(peer, false, original) != original || SkinAgent.legacy(self, true, original) != original)
                throw new AssertionError();
            Object key = Class.forName(base + "$Type").getField("SKIN").get(null);
            skin = SkinAgent.legacy(self, false, original).get(key);
            if (skin == null || !original.isEmpty()) throw new AssertionError();
        }
        if (!skin.getClass().getMethod("getHash").invoke(skin).equals(hash)) throw new AssertionError();
        try {
            if (!skin.getClass().getMethod("getMetadata", String.class).invoke(skin, "model").equals(model))
                throw new AssertionError();
        } catch (NoSuchMethodException classicOnly) {
            if (!model.equals("default")) throw new AssertionError();
        }
        System.out.println("PASS local-only, " + model + ", cache key matches.");
    }
}
