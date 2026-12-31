package org.blockharbor.widget;

import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.util.HashMap;
import java.util.Iterator;
import java.util.Map;
import java.util.concurrent.Executor;
import java.util.concurrent.atomic.AtomicBoolean;
import org.blockharbor.widget.LegacySkins.Pixels;

/** Official Vanilla 1.14.4–1.21.11 and named 26.x clients. Client-side texture selection,
 * never profile, connection, signature or session state. */
final class Skins1201 {
    private final NamedSkins named;
    private final Executor client;
    private final Method connection, lookup, manager, register, release, pixel;
    private final Field skinMap, model;
    private final Constructor<?> dynamic, image;
    private final Object skinKey, capeKey;
    private final Map<String,Binding> applied = new HashMap<>();
    private final AtomicBoolean pending = new AtomicBoolean();
    private volatile boolean failed;

    Skins1201(Class<?> game, Object instance, String[] map) throws ReflectiveOperationException {
        client = (Executor)instance;
        ClassLoader loader = game.getClassLoader();
        if (map.length==3 || map.length==18) {
            boolean readable=map.length==3;
            connection=game.getMethod(readable ? "getConnection" : map[2]);
            manager=game.getMethod(readable ? "getTextureManager" : map[6]);
            lookup=connection.getReturnType().getMethod(readable ? "getPlayerInfo" : map[3],String.class);
            named=new NamedSkins(lookup.getReturnType(), manager.getReturnType(),map);
            skinMap=model=null;
            skinKey=capeKey=null;
            dynamic=image=null;
            pixel=register=release=null;
            return;
        }
        named=null;
        connection = game.getMethod(map[2]);
        lookup = connection.getReturnType().getMethod(map[3], String.class);
        skinMap = lookup.getReturnType().getDeclaredField(map[4]);
        model = lookup.getReturnType().getDeclaredField(map[5]);
        if (skinMap.getType() != Map.class || model.getType() != String.class)
            throw new NoSuchFieldException();
        skinMap.setAccessible(true);
        model.setAccessible(true);
        skinKey = loader.loadClass("com.mojang.authlib.minecraft.MinecraftProfileTexture$Type")
                .getField("SKIN").get(null);
        capeKey = skinKey.getClass().getField("CAPE").get(null);
        manager = game.getMethod(map[6]);
        Class<?> tex = loader.loadClass(map[7]);
        Class<?> nativeImage = loader.loadClass(map[8]);
        image = nativeImage.getConstructor(int.class, int.class, boolean.class);
        dynamic = tex.getConstructor(nativeImage);
        pixel = nativeImage.getMethod(map[9], int.class, int.class, int.class);
        register = manager.getReturnType().getMethod(map[10], String.class, tex);
        release = manager.getReturnType().getMethod(map[11], register.getReturnType());
    }

    private Object upload(Object tm, int[] data, int width) throws ReflectiveOperationException {
        Object owned = image.newInstance(width,data.length/width,false);
        try {
            Pixels.fill(pixel,owned,width,data,true);
            owned = dynamic.newInstance(owned);
            Object key = register.invoke(tm,"blockharbor",owned);
            owned = null; // TextureManager now owns the texture and its NativeImage.
            return key;
        } finally {
            if (owned != null) owned.getClass().getMethod("close").invoke(owned);
        }
    }

    private final class Binding {
        final NamedSkins.Entry entry;
        final Pixels data;
        final Object info, textureManager, texture, cape;
        final Map<Object,Object> locations;
        Object previous, previousModel, previousCape;
        @SuppressWarnings("unchecked")
        Binding(Object player, Object tm, Pixels value) throws ReflectiveOperationException {
            info = player;
            textureManager = tm;
            data = value;
            if (named!=null) {
                entry=named.new Entry(player,tm,value);
                locations=null;
                texture=cape=null;
                return;
            }
            entry=null;
            locations = (Map<Object,Object>)skinMap.get(player);
            texture = upload(tm, value.pixels,value.width);
            try {
                cape = value.cape==null ? null : upload(tm,value.cape,value.capeWidth);
            } catch (ReflectiveOperationException | RuntimeException err) {
                release.invoke(tm,texture);
                throw err;
            }
            bind();
        }
        void bind() throws IllegalAccessException {
            if (entry!=null) { entry.bind(); return; }
            if (cape!=null && locations.get(capeKey)!=cape) {
                previousCape=locations.put(capeKey,cape);
            }
            Object existing = locations.get(skinKey);
            if (existing == texture) return;
            previous = existing;
            previousModel = model.get(info);
            locations.put(skinKey,texture);
            model.set(info, data.type);
        }
        void close() throws ReflectiveOperationException {
            if (entry!=null) { entry.close(); return; }
            if (locations.get(skinKey) == texture) {
                if (previous == null) locations.remove(skinKey);
                else locations.put(skinKey,previous);
                model.set(info, previousModel);
            }
            if (cape!=null && locations.get(capeKey)==cape) {
                if (previousCape==null) locations.remove(capeKey);
                else locations.put(capeKey,previousCape);
            }
            try { release.invoke(textureManager, texture); }
            finally { if (cape!=null) release.invoke(textureManager,cape); }
        }
    }

    private void render(Map<String,Pixels> next) throws ReflectiveOperationException {
        Object net = connection.invoke(client);
        Object tm = manager.invoke(client);
        Iterator<Map.Entry<String,Binding>> entries = applied.entrySet().iterator();
        while (entries.hasNext()) {
            Map.Entry<String,Binding> e = entries.next();
            Binding value = e.getValue();
            if (net == null || tm != value.textureManager ||
                    value.data!=next.get(e.getKey()) ||
                    value.info != lookup.invoke(net, e.getKey())) {
                value.close();
                entries.remove();
            } else {
                value.bind();
            }
        }
        if (net == null || tm == null) return;
        int uploads = 0;
        for (Map.Entry<String,Pixels> entry : next.entrySet()) {
            if (applied.containsKey(entry.getKey())) continue;
            Object player = lookup.invoke(net, entry.getKey());
            if (player != null) {
                applied.put(entry.getKey(), new Binding(player, tm, entry.getValue()));
                if (++uploads >= 2 || entry.getValue().large()) break;
            }
        }
    }

    boolean submit(Map<String,Pixels> value) {
        if (failed) return false;
        if (!pending.compareAndSet(false, true)) return true;
        client.execute(() -> {
            try {
                render(value);
            } catch (ReflectiveOperationException | RuntimeException | LinkageError e) {
                failed = true;
                System.err.println("[BlockHarbor] Vanilla player skin display unavailable.");
            } finally {
                pending.set(false);
            }
        });
        return true;
    }
}
