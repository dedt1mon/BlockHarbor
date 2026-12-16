package blockharbor.join.bridge;

import java.lang.instrument.Instrumentation;
import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.function.Predicate;

/** Genuine client-thread texture registration and unchanged UUID-keyed Quick Skin views. */
final class AppearanceAccess {
    private final Class<?> serviceType, appearanceType;
    private final Method singleton, onThread, textureManager, nativeRead, nativeClose, location, register, release, textureClose;
    private final Method repositoryGet, repositorySet, repositoryRemove, reference, skinLocationSet, skinId, modelName, ownAppearance;
    private final Method modelGet, modelSet, modelClear, sourcePath, playerUuid, playerName, execute;
    private final Method capeId, capeLocation, capeSet, elytraId, elytraLocation, elytraIdSet, elytraSet;
    private final Method clearAssignedSkin, connection, playerInfo, refreshLookup;
    private final Constructor<?> textureConstructor, appearanceConstructor;
    private final Object repository, models, assets, service;
    private final Field networkUpdate, transparencyReload, assignedUpdate;
    private final Map<UUID, Installed> installed = new HashMap<>();
    private final JoinFiles guard;
    private final String sessionId;
    private record Installed(Object previous, String previousModel, Object appearance, Object location, AppearanceCommands.Skin skin, byte[] bytes) { }
    record Selection(byte[] bytes, String model) { }

    AppearanceAccess(ClassLoader loader, Predicate<Class<?>> game, Predicate<Class<?>> quick, Instrumentation instrumentation,
                     JoinFiles guard, String sessionId) throws Exception {
        this.guard = guard; this.sessionId = sessionId;
        Class<?> mc = type(loader, game, "net.minecraft.client.Minecraft"), image = type(loader, game, "com.mojang.blaze3d.platform.NativeImage");
        Class<?> texture = type(loader, game, "net.minecraft.client.renderer.texture.DynamicTexture");
        Class<?> abstractTexture = type(loader, game, "net.minecraft.client.renderer.texture.AbstractTexture");
        Class<?> manager = type(loader, game, "net.minecraft.client.renderer.texture.TextureManager");
        Class<?> resource = type(loader, game, "net.minecraft.resources.ResourceLocation");
        Class<?> player = type(loader, game, "net.minecraft.world.entity.player.Player");
        Class<?> listener = type(loader, game, "net.minecraft.client.multiplayer.ClientPacketListener");
        Class<?> info = type(loader, game, "net.minecraft.client.multiplayer.PlayerInfo");
        Set<Module> helper = Set.of(AppearanceAccess.class.getModule());
        Map<String, Set<Module>> exports = new HashMap<>();
        for (String p : List.of("com.mojang.blaze3d.platform", "net.minecraft.client.renderer.texture", "net.minecraft.resources", "net.minecraft.world.entity", "net.minecraft.world.entity.player", "net.minecraft.util.thread", "net.minecraft.client.multiplayer")) exports.put(p, helper);
        instrumentation.redefineModule(mc.getModule(), helper, exports, exports, Set.of(), Map.of());
        singleton = mc.getMethod("getInstance"); onThread = mc.getMethod("isSameThread"); execute = mc.getMethod("execute", Runnable.class);
        textureManager = mc.getMethod("getTextureManager"); nativeRead = image.getMethod("read", byte[].class); nativeClose = image.getMethod("close");
        textureConstructor = texture.getConstructor(image); textureClose = texture.getMethod("close");
        location = resource.getMethod("fromNamespaceAndPath", String.class, String.class);
        register = manager.getMethod("register", resource, abstractTexture); release = manager.getMethod("release", resource);
        playerUuid = player.getMethod("getUUID"); playerName = player.getMethod("getScoreboardName");
        connection = mc.getMethod("getConnection"); playerInfo = listener.getMethod("getPlayerInfo", UUID.class); refreshLookup = info.getMethod("quickskin$refreshSkinLookup");
        for (Method method : List.of(singleton, onThread, execute, textureManager, nativeRead, nativeClose, textureClose, location, register, release, playerUuid, playerName, connection, playerInfo, refreshLookup))
            if (!game.test(method.getDeclaringClass())) throw bad();
        serviceType = qs(loader, quick, "client.services.PlayerAppearanceService"); appearanceType = qs(loader, quick, "common.data.PlayerAppearance");
        Class<?> repoType = qs(loader, quick, "common.data.PlayerAppearanceRepository"), modelType = qs(loader, quick, "client.services.ModelService");
        Class<?> assetType = qs(loader, quick, "client.services.LocalAssetManager"), textures = qs(loader, quick, "platform.MinecraftTextures");
        Class<?> ref = qs(loader, quick, "platform.TextureReference"); qs(loader, quick, "platform.MinecraftTextures$Reference");
        Class<?> lookup = qs(loader, quick, "client.compat.QuickSkinSkinLookupAccess"); if (!lookup.isAssignableFrom(info)) throw bad();
        for (String name : AppearancePatcher.PINS.keySet()) type(loader, quick, name.replace('/', '.'));
        repository = repoType.getMethod("getInstance").invoke(null); models = modelType.getMethod("getInstance").invoke(null); assets = assetType.getMethod("getInstance").invoke(null);
        service = serviceType.getMethod("getInstance").invoke(null); clearAssignedSkin = serviceType.getMethod("clearAssignedSkin");
        repositoryGet = repoType.getMethod("getAppearance", UUID.class); repositorySet = repoType.getMethod("setAppearance", appearanceType); repositoryRemove = repoType.getMethod("removeAppearance", UUID.class);
        appearanceConstructor = appearanceType.getConstructor(UUID.class, String.class, String.class, String.class);
        reference = textures.getMethod("reference", resource); skinLocationSet = appearanceType.getMethod("setSkinLocation", ref);
        skinId = appearanceType.getMethod("getSkinId"); modelName = appearanceType.getMethod("getModel"); ownAppearance = serviceType.getMethod("ownAppearance", UUID.class);
        capeId = appearanceType.getMethod("getCapeId"); capeLocation = appearanceType.getMethod("getCapeLocation"); capeSet = appearanceType.getMethod("setCapeLocation", ref);
        elytraId = appearanceType.getMethod("getElytraId"); elytraLocation = appearanceType.getMethod("getElytraLocation");
        elytraIdSet = appearanceType.getMethod("setElytraId", String.class); elytraSet = appearanceType.getMethod("setElytraLocation", ref);
        modelGet = modelType.getMethod("getModelOverride", UUID.class); modelSet = modelType.getMethod("setModelOverride", UUID.class, String.class); modelClear = modelType.getMethod("clearModelOverride", UUID.class);
        sourcePath = assetType.getMethod("getSourcePath", String.class);
        networkUpdate = JoinFiles.field(serviceType, "applyingNetworkUpdate"); transparencyReload = JoinFiles.field(serviceType, "reloadingTransparency"); assignedUpdate = JoinFiles.field(serviceType, "applyingAssignedSkin");
        for (Method method : List.of(repositoryGet, repositorySet, repositoryRemove, reference, skinLocationSet, skinId, modelName, ownAppearance, modelGet, modelSet, modelClear, sourcePath,
                capeId, capeLocation, capeSet, elytraId, elytraLocation, elytraIdSet, elytraSet, clearAssignedSkin))
            if (!quick.test(method.getDeclaringClass())) throw bad();
    }
    private static Class<?> qs(ClassLoader loader, Predicate<Class<?>> trusted, String name) throws Exception { return type(loader, trusted, "com.quickskin.mod." + name); }
    private static Class<?> type(ClassLoader loader, Predicate<Class<?>> trusted, String name) throws Exception { Class<?> t = Class.forName(name, false, loader); if (!trusted.test(t)) throw bad(); return t; }
    boolean onThread() throws Exception { return Boolean.TRUE.equals(onThread.invoke(singleton.invoke(null))); }
    void execute(Runnable task) throws Exception { execute.invoke(singleton.invoke(null), task); }
    UUID uuid(Object player) throws Exception { return (UUID) playerUuid.invoke(player); }
    Map<String, Object> profile(Object player) throws Exception {
        if (player == null) return null; UUID id = uuid(player); String name = (String) playerName.invoke(player);
        if (id == null || name == null || !name.matches("[A-Za-z0-9_]{1,16}")) throw bad(); return Map.of("uuid", id.toString(), "name", name);
    }
    Selection selection(Object service, UUID player) throws Exception {
        if (!onThread() || service == null || service.getClass() != serviceType || Boolean.TRUE.equals(networkUpdate.get(service))
                || Boolean.TRUE.equals(transparencyReload.get(service)) || Boolean.TRUE.equals(assignedUpdate.get(service))) return null;
        Object appearance = ownAppearance.invoke(service, player); if (appearance == null || appearance.getClass() != appearanceType) return null;
        String id = (String) skinId.invoke(appearance), model = (String) modelName.invoke(appearance);
        if (id == null || id.isEmpty()) return new Selection(null, "classic");
        if (id.startsWith("blockharbor_room:")) {
            Installed current = installed.get(player);
            if (current == null || current.bytes() == null || !id.equals("blockharbor_room:" + current.skin().sha256()) || !Set.of("classic", "slim").contains(model)) throw bad();
            return new Selection(current.bytes().clone(), model);
        }
        if (!id.matches("local_skin:(?:[0-9a-f]{40}|sha256-[0-9a-f]{64})") || !Set.of("classic", "slim").contains(model)) throw bad();
        Object path = sourcePath.invoke(assets, id.substring("local_skin:".length())); if (!(path instanceof Path p) || !p.isAbsolute()) throw bad();
        return new Selection(AppearancePng.normalize(guard.read(p, 1024 * 1024)), model);
    }
    void apply(UUID player, AppearanceCommands.Skin skin, byte[] bytes, boolean local) throws Exception {
        if (!onThread()) throw bad(); Installed old = installed.get(player);
        if (local) clearAssignedSkin.invoke(service);
        Object previous = old == null ? repositoryGet.invoke(repository, player) : old.previous();
        String previousModel = old == null ? (String) modelGet.invoke(models, player) : old.previousModel();
        if (skin.sha256() == null) {
            Object appearance = appearance(player, "", skin.model());
            repositorySet.invoke(repository, appearance); modelClear.invoke(models, player);
            refresh(player);
            if (old != null && old.location() != null) release.invoke(textureManager.invoke(singleton.invoke(null)), old.location());
            installed.put(player, new Installed(previous, previousModel, appearance, null, skin, null)); return;
        }
        AppearancePng.validate(bytes); if (!skin.sha256().equals(JoinFiles.hash(bytes)) || bytes.length != skin.size()) throw bad();
        Object image = nativeRead.invoke(null, (Object) bytes), texture = null, target = null;
        try {
            texture = textureConstructor.newInstance(image); image = null;
            target = location.invoke(null, "blockharbor_room", sessionId + "/" + player.toString().replace("-", "") + "/" + skin.sha256());
            Object appearance = appearance(player, "blockharbor_room:" + skin.sha256(), skin.model());
            skinLocationSet.invoke(appearance, reference.invoke(null, target));
            register.invoke(textureManager.invoke(singleton.invoke(null)), target, texture); texture = null;
            modelSet.invoke(models, player, skin.model()); repositorySet.invoke(repository, appearance);
            refresh(player);
            installed.put(player, new Installed(previous, previousModel, appearance, target, skin, bytes.clone()));
            if (old != null && old.location() != null && !old.location().equals(target)) release.invoke(textureManager.invoke(singleton.invoke(null)), old.location());
        } catch (Throwable error) {
            if (target != null) try { release.invoke(textureManager.invoke(singleton.invoke(null)), target); } catch (Throwable ignored) { }
            if (texture != null) try { textureClose.invoke(texture); } catch (Throwable ignored) { }
            if (image != null) try { nativeClose.invoke(image); } catch (Throwable ignored) { }
            throw error;
        }
    }
    private Object appearance(UUID player, String skin, String model) throws Exception {
        Object current = repositoryGet.invoke(repository, player);
        Object appearance = appearanceConstructor.newInstance(player, skin, current == null ? "" : capeId.invoke(current), model);
        if (current != null) { capeSet.invoke(appearance, capeLocation.invoke(current)); elytraIdSet.invoke(appearance, elytraId.invoke(current)); elytraSet.invoke(appearance, elytraLocation.invoke(current)); }
        return appearance;
    }
    void remove(UUID player) throws Exception {
        if (!onThread()) throw bad(); Installed previous = installed.remove(player); if (previous == null) return;
        if (repositoryGet.invoke(repository, player) == previous.appearance()) {
            if (previous.previous() == null) repositoryRemove.invoke(repository, player); else repositorySet.invoke(repository, previous.previous());
            if (previous.previousModel() == null) modelClear.invoke(models, player); else modelSet.invoke(models, player, previous.previousModel());
        }
        refresh(player);
        if (previous.location() != null) release.invoke(textureManager.invoke(singleton.invoke(null)), previous.location());
    }
    private void refresh(UUID uuid) throws Exception {
        Object listener = connection.invoke(singleton.invoke(null)); if (listener == null) return;
        Object info = playerInfo.invoke(listener, uuid); if (info != null) refreshLookup.invoke(info);
    }
    void clear() throws Exception { for (UUID player : List.copyOf(installed.keySet())) remove(player); }
    private static IllegalStateException bad() { return new IllegalStateException("Genuine appearance consumer unavailable"); }
}
