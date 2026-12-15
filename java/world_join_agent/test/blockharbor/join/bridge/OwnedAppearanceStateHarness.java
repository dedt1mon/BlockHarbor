package blockharbor.join.bridge;

import java.io.ByteArrayOutputStream;
import java.io.DataOutputStream;
import java.net.URL;
import java.net.URLClassLoader;
import java.nio.file.Path;
import java.lang.reflect.Proxy;
import java.util.Map;
import java.util.UUID;

/** Genuine Quick Skin pure memory methods, with explicit owned game-type boundaries. */
public final class OwnedAppearanceStateHarness {
    private OwnedAppearanceStateHarness() { }
    public static void main(String[] args) throws Exception {
        URL[] urls = {Path.of(args[0]).toUri().toURL(), Path.of(args[1]).toUri().toURL()};
        try (Boundary loader = new Boundary(urls)) {
            Class<?> service = loader.loadClass("com.quickskin.mod.client.services.PlayerAppearanceService");
            Class<?> repo = loader.loadClass("com.quickskin.mod.common.data.PlayerAppearanceRepository");
            Class<?> appearance = loader.loadClass("com.quickskin.mod.common.data.PlayerAppearance");
            Class<?> model = loader.loadClass("com.quickskin.mod.client.services.ModelService");
            Class<?> models = loader.loadClass("com.quickskin.mod.client.services.IModelService");
            Class<?> skins = loader.loadClass("com.quickskin.mod.client.services.ISkinService");
            Class<?> capes = loader.loadClass("com.quickskin.mod.client.services.ICapeService");
            Class<?> bus = loader.loadClass("com.quickskin.mod.common.event.InternalEventBus");
            Object repository = repo.getMethod("getInstance").invoke(null), modelService = model.getMethod("getInstance").invoke(null);
            Object skinStub = Proxy.newProxyInstance(loader, new Class<?>[]{skins}, (p, m, a) -> { throw new AssertionError("No skin IO allowed in pure-state contract"); });
            Object capeStub = Proxy.newProxyInstance(loader, new Class<?>[]{capes}, (p, m, a) -> { throw new AssertionError("No cape IO allowed in pure-state contract"); });
            Object object = service.getConstructor(repo, skins, capes, models, bus).newInstance(repository, skinStub, capeStub, modelService, bus.getConstructor().newInstance());
            UUID player = UUID.fromString("12345678-1234-4234-8234-123456789abc");
            Class<?> own = loader.loadClass("com.quickskin.mod.client.services.PlayerAppearanceService$OwnLook");
            var constructor = own.getDeclaredConstructor(UUID.class, String.class, String.class); constructor.setAccessible(true);
            var field = service.getDeclaredField("ownLook"); field.setAccessible(true); field.set(object, constructor.newInstance(player, "old-assigned", "classic"));
            Class<?> location = loader.loadClass("net.minecraft.resources.ResourceLocation");
            Class<?> textures = loader.loadClass("com.quickskin.mod.platform.MinecraftTextures");
            Class<?> reference = loader.loadClass("com.quickskin.mod.platform.TextureReference");
            int checks = 0;
            for (String choice : new String[]{"launcher-a", "game-b", "game-c", "launcher-d"}) {
                String body = choice.endsWith("a") || choice.endsWith("d") ? "slim" : "classic";
                service.getMethod("clearAssignedSkin").invoke(object);
                Object texture = location.getMethod("fromNamespaceAndPath", String.class, String.class).invoke(null, "owned_test", choice);
                Object selected = appearance.getConstructor(UUID.class, String.class, String.class, String.class).newInstance(player, "blockharbor_room:" + choice, "", body);
                appearance.getMethod("setSkinLocation", reference).invoke(selected, textures.getMethod("reference", location).invoke(null, texture));
                model.getMethod("setModelOverride", UUID.class, String.class).invoke(modelService, player, body);
                repo.getMethod("setAppearance", appearance).invoke(repository, selected);
                if (service.getMethod("ownAppearance", UUID.class).invoke(object, player) != selected
                        || !texture.equals(service.getMethod("getSkinLocation", UUID.class).invoke(object, player))
                        || !body.equals(service.getMethod("getModelName", UUID.class).invoke(object, player))) throw new AssertionError("Stale owner/render/model state");
                checks += 3;
            }
            service.getMethod("clearAssignedSkin").invoke(object); repo.getMethod("removeAppearance", UUID.class).invoke(repository, player);
            model.getMethod("clearModelOverride", UUID.class).invoke(modelService, player);
            if (service.getMethod("ownAppearance", UUID.class).invoke(object, player) != null
                    || service.getMethod("getSkinLocation", UUID.class).invoke(object, player) != null
                    || service.getMethod("getModelName", UUID.class).invoke(object, player) != null) throw new AssertionError("Withdrawal retained private state");
            checks += 3;
            System.out.println("PASS: " + checks + " genuine Quick Skin pure-state checks; owned type boundaries; minecraft=NOT_RUN");
        }
    }
    private static final class Boundary extends URLClassLoader {
        Boundary(URL[] urls) { super(urls, ClassLoader.getPlatformClassLoader()); }
        @Override protected Class<?> findClass(String name) throws ClassNotFoundException {
            try { return super.findClass(name); }
            catch (ClassNotFoundException absent) {
                if (!name.startsWith("net.minecraft.")) throw absent;
                try { byte[] bytes = empty(name); return defineClass(name, bytes, 0, bytes.length); }
                catch (Exception failure) { throw new ClassNotFoundException("Owned boundary unavailable: " + name, failure); }
            }
        }
    }
    private static byte[] empty(String name) throws Exception {
        Map<String, String> parents = Map.of("net.minecraft.client.player.LocalPlayer", "net.minecraft.client.player.AbstractClientPlayer",
                "net.minecraft.client.player.AbstractClientPlayer", "net.minecraft.world.entity.player.Player",
                "net.minecraft.world.entity.player.Player", "net.minecraft.world.entity.LivingEntity",
                "net.minecraft.world.entity.LivingEntity", "net.minecraft.world.entity.Entity",
                "net.minecraft.client.multiplayer.ClientLevel", "net.minecraft.world.level.Level");
        String parent = parents.getOrDefault(name, "java.lang.Object").replace('.', '/');
        try (ByteArrayOutputStream bytes = new ByteArrayOutputStream(); DataOutputStream out = new DataOutputStream(bytes)) {
            out.writeInt(0xcafebabe); out.writeShort(0); out.writeShort(65); out.writeShort(10);
            utf(out, name.replace('.', '/')); out.writeByte(7); out.writeShort(1); utf(out, parent); out.writeByte(7); out.writeShort(3);
            utf(out, "<init>"); utf(out, "()V"); utf(out, "Code"); out.writeByte(12); out.writeShort(5); out.writeShort(6);
            out.writeByte(10); out.writeShort(4); out.writeShort(8);
            out.writeShort(33); out.writeShort(2); out.writeShort(4); out.writeShort(0); out.writeShort(0); out.writeShort(1);
            out.writeShort(1); out.writeShort(5); out.writeShort(6); out.writeShort(1); out.writeShort(7); out.writeInt(17);
            out.writeShort(1); out.writeShort(1); out.writeInt(5); out.write(new byte[]{42,(byte)183,0,9,(byte)177}); out.writeShort(0); out.writeShort(0); out.writeShort(0); return bytes.toByteArray();
        }
    }
    private static void utf(DataOutputStream out, String text) throws Exception { out.writeByte(1); out.writeUTF(text); }
}
