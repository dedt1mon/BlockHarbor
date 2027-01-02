package org.blockharbor.widget;

import java.awt.image.BufferedImage;
import java.io.BufferedInputStream;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.DataInputStream;
import java.io.IOException;
import java.lang.invoke.MethodHandle;
import java.lang.invoke.MethodHandles;
import java.lang.invoke.MethodType;
import java.lang.reflect.Constructor;
import java.nio.ByteBuffer;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashMap;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;

/** Vanilla 1.8–1.12.2. A skin belongs to one listed player, never a shared
 * Steve/Alex slot. Only raw, bounded pixels from the launcher are read.
 * No PNG parser, remote URL, game file, identity or session changes. */
final class LegacySkins {
    private static final int PIXELS = 64 * 64;
    private static final int MAGIC = 0x42485331; // BHS1
    private static final int MAGIC_HD = 0x42485332; // BHS2
    private static final int HD_LIMIT = 64 * 1024 * 1024;
    private static final int LIMIT = HD_LIMIT + 5 + 64 * (20 + 4 * PIXELS + 4 * 2048);
    private final Method schedule, connection, lookup, manager, register, release;
    private final Field skin, model, textures, cloak;
    private final Object skinKey, capeKey;
    private final Field entity;
    private final Method cached, profile, profileName;
    private Binding localCopy;
    private volatile boolean bound;
    private final Constructor<?> dynamic;
    private final Object client;
    private final Map<String,Binding> applied = new HashMap<>();
    private final AtomicBoolean pending = new AtomicBoolean();
    private volatile boolean failed;

    static final class Pixels {
        final int[] pixels;
        final String type;
        final int[] cape;
        final int width, capeWidth;

        // Both readers run on the watcher thread. Detect bad dimensions before
        // allocating, enforce a single room budget and read big-endian ARGB
        // in batches. The game never decodes a peer PNG or receives a path.
        private static int edge(DataInputStream in, boolean hd) throws IOException {
            int scale = hd ? in.readUnsignedByte() : 1;
            if (scale < 1 || scale > 32) throw new IOException();
            return scale * 64;
        }
        private static int[] readPixels(DataInputStream in, int count,
                                        int[] available, byte[] block) throws IOException {
            if (count > PIXELS && (available[0] -= 4 * count) < 0) throw new IOException();
            int[] data = new int[count];
            for (int i=0; i<count; i+=block.length/4) {
                int n = Math.min(block.length/4, count-i);
                in.readFully(block, 0, 4*n);
                ByteBuffer.wrap(block,0,4*n).asIntBuffer().get(data,i,n);
            }
            return data;
        }
        Pixels(DataInputStream in, boolean hd, int[] available, byte[] block) throws IOException {
            int slim = in.readUnsignedByte();
            if (slim > 3) throw new IOException();
            type = (slim & 1) == 1 ? "slim" : "default";
            width = edge(in,hd);
            pixels = readPixels(in,width*width,available,block);
            capeWidth = (slim & 2) == 0 ? 0 : edge(in,hd);
            cape = capeWidth == 0 ? null : readPixels(in,capeWidth*capeWidth/2,available,block);
        }
        boolean large() {
            return width >= 512 || capeWidth >= 512;
        }

        // Resolve once per texture, not once per texel. Primitive arguments
        // avoid millions of reflective varargs arrays and boxed pixel values.
        static void fill(Method setter, Object image, int width, int[] data,
                         boolean abgr) throws ReflectiveOperationException {
            MethodHandle write = MethodHandles.lookup().unreflect(setter).bindTo(image)
                    .asType(MethodType.methodType(void.class,int.class,int.class,int.class));
            try {
                for (int i=0,y=0; i<data.length; ++y) {
                    for (int x=0; x<width; ++x) {
                        int c=data[i++];
                        if (abgr) c=(c&0xff00ff00)|((c&255)<<16)|((c>>16)&255);
                        write.invokeExact(x,y,c);
                    }
                }
            } catch (RuntimeException | Error problem) {
                throw problem;
            } catch (Throwable problem) {
                throw new ReflectiveOperationException(problem);
            }
        }
        boolean matches(Pixels other) {
            return this == other || other != null && type.equals(other.type)
                && Arrays.equals(pixels, other.pixels) && Arrays.equals(cape, other.cape);
        }
    }

    private static Map<String,Pixels> read(Path file, Map<String,Pixels> prior) throws IOException {
        // The launcher writes the local player first. Preserve that order
        // even in a full lobby with a four-upload budget per render task.
        Map<String,Pixels> next = new LinkedHashMap<>();
        try (DataInputStream in = new DataInputStream(new BufferedInputStream(
                Files.newInputStream(file, LinkOption.NOFOLLOW_LINKS)))) {
            int magic=in.readInt();
            if (magic!=MAGIC && magic!=MAGIC_HD) throw new IOException();
            int[] available={HD_LIMIT};
            byte[] block=new byte[65536];
            int size = in.readUnsignedByte();
            if (size > 64) throw new IOException();
            for (int i=0; i<size; ++i) {
                int length = in.readUnsignedByte();
                if (length < 3 || length > 16) throw new IOException();
                byte[] bytes = new byte[length];
                in.readFully(bytes);
                String name = new String(bytes, StandardCharsets.US_ASCII);
                if (!name.matches("[A-Za-z0-9_]+") || next.containsKey(name)) throw new IOException();
                Pixels row = new Pixels(in,magic==MAGIC_HD,available,block);
                Pixels old = prior.get(name);
                // Reuse an unchanged binding. Array comparisons are done on
                // this worker instead of on subsequent render ticks.
                next.put(name, row.matches(old) ? old : row);
            }
            if (in.read() != -1) throw new IOException();
        }
        return next;
    }

    private static Field field(Class<?> cls, String name) throws ReflectiveOperationException {
        Field f = cls.getDeclaredField(name);
        f.setAccessible(true);
        return f;
    }

    private LegacySkins(Class<?> game, Object instance, String[] map) throws ReflectiveOperationException {
        client = instance;
        schedule = game.getMethod("a", Runnable.class);
        connection = game.getMethod(map[2]);
        lookup = connection.getReturnType().getMethod("a", String.class);
        // During integrated-server world entry, the client player can keep
        // an older PlayerInfo even after a fresh one replaces it in the roster.
        // Its own renderer reads that cached instance, not the name lookup.
        Field player=null;
        Method cachedInfo=null, getProfile=null, getName=null;
        try {
            player=game.getField("h");
            cachedInfo=player.getType().getSuperclass().getDeclaredMethod("b");
            if (cachedInfo.getReturnType()!=lookup.getReturnType()) throw new NoSuchMethodException();
            cachedInfo.setAccessible(true);
            getProfile=lookup.getReturnType().getMethod("a");
            getName=getProfile.getReturnType().getMethod("getName");
        } catch (ReflectiveOperationException | SecurityException ignored) { player=null; }
        entity=player; cached=cachedInfo; profile=getProfile; profileName=getName;
        // 1.9 introduced a per-profile map, including capes and elytra.
        // The optional cloak belongs to the local player only. Leave elytra alone.
        boolean mapped = map.length == 6;
        skin = field(lookup.getReturnType(), mapped ? "a" : "e");
        model = field(lookup.getReturnType(), mapped ? "f" : "g");
        skinKey = mapped ? game.getClassLoader()
                .loadClass("com.mojang.authlib.minecraft.MinecraftProfileTexture$Type")
                .getField("SKIN").get(null) : null;
        capeKey = mapped ? skinKey.getClass().getField("CAPE").get(null) : null;
        Field capeField=null;
        if (!mapped) {
            // Keep the old skin path available on builds without a cape field.
            try {
                Field f=field(lookup.getReturnType(),"f");
                if (f.getType()==skin.getType()) capeField=f;
            } catch (NoSuchFieldException ignored) { }
        }
        cloak=capeField;
        manager = game.getMethod(map[3]);
        Class<?> tex = game.getClassLoader().loadClass(map[4]);
        dynamic = tex.getConstructor(BufferedImage.class);
        register = manager.getReturnType().getMethod("a", String.class, tex);
        release = manager.getReturnType().getMethod("c", register.getReturnType());
        textures = field(manager.getReturnType(), mapped ? map[5] : "b");
        if (model.getType() != String.class || textures.getType() != Map.class ||
                skin.getType() != (mapped ? Map.class : register.getReturnType()))
            throw new NoSuchFieldException();
    }

    private Object upload(Object tm, int[] pixels, int width) throws ReflectiveOperationException {
        int height=pixels.length / width;
        BufferedImage img = new BufferedImage(width, height, BufferedImage.TYPE_INT_ARGB);
        img.setRGB(0, 0, width, height, pixels, 0, width);
        return register.invoke(tm, "blockharbor", dynamic.newInstance(img));
    }

    private final class Binding {
        final Pixels data;
        final Object info, textureManager, texture, cape;
        Object previous, previousModel, previousCape;
        Binding(Object player, Object tm, Pixels value) throws ReflectiveOperationException {
            info = player;
            textureManager = tm;
            data = value;
            texture = upload(tm,value.pixels,value.width);
            try {
                cape = value.cape != null && (capeKey != null || cloak != null)
                        ? upload(tm,value.cape,value.capeWidth) : null;
            } catch (ReflectiveOperationException | RuntimeException error) {
                free(texture);
                throw error;
            }
            bind();
        }
        Object current(boolean back) throws IllegalAccessException {
            if (skinKey == null) return (back ? cloak : skin).get(info);
            return ((Map<?,?>)skin.get(info)).get(back ? capeKey : skinKey);
        }
        @SuppressWarnings("unchecked")
        void set(boolean back, Object key) throws IllegalAccessException {
            if (skinKey == null) (back ? cloak : skin).set(info, key);
            else {
                Map<Object,Object> locations = (Map<Object,Object>)skin.get(info);
                Object target=back ? capeKey : skinKey;
                if (key == null) locations.remove(target);
                else locations.put(target, key);
            }
        }
        void bind() throws IllegalAccessException {
            if (cape!=null && current(true)!=cape) {
                previousCape=current(true);
                set(true,cape);
            }
            Object existing = current(false);
            if (existing != texture) {
                previous = existing;
                previousModel = model.get(info);
                set(false,texture);
            }
            if (!data.type.equals(model.get(info))) model.set(info,data.type);
        }
        void free(Object key) throws ReflectiveOperationException {
            // 1.8 removes the GPU object but retains the map entry.
            release.invoke(textureManager, key);
            ((Map<?,?>)textures.get(textureManager)).remove(key);
        }
        void close() throws ReflectiveOperationException {
            try {
                if (current(false) == texture) {
                    set(false,previous);
                    model.set(info, previousModel);
                }
                if (cape!=null && current(true)==cape) set(true,previousCape);
            } finally {
                try { free(texture); } finally { if (cape!=null) free(cape); }
            }
        }
    }

    boolean intact(Binding binding) throws IllegalAccessException {
        Map<?,?> live=(Map<?,?>)textures.get(binding.textureManager);
        return live.containsKey(binding.texture) && (binding.cape==null || live.containsKey(binding.cape));
    }

    // Keep the host's entity and tab-list textures in sync. No player object,
    // identity, cached PlayerInfo pointer or connection is replaced.
    private void local(Object net, Object tm, Map<String,Pixels> next) throws ReflectiveOperationException {
        if (entity == null) return;
        Object player = net == null || tm == null ? null : entity.get(client);
        Object info = player == null ? null : cached.invoke(player);
        String name = info == null ? null : (String)profileName.invoke(profile.invoke(info));
        Pixels data = name == null ? null : next.get(name);
        // If the entity refers to the current roster row, that binding owns it.
        if (data != null && lookup.invoke(net,name) == info) data = null;
        if (localCopy != null && (localCopy.info != info || localCopy.textureManager != tm ||
                localCopy.data!=data || !intact(localCopy))) {
            localCopy.close();
            localCopy=null;
        }
        if (data == null) return;
        if (localCopy == null) localCopy = new Binding(info,tm,data);
        else localCopy.bind();
    }

    // All game state and GPU uploads stay on the Minecraft client thread.
    private void render(Map<String,Pixels> next) throws ReflectiveOperationException {
        Object net = connection.invoke(client);
        Object tm = manager.invoke(client);
        Iterator<Map.Entry<String,Binding>> entries = applied.entrySet().iterator();
        while (entries.hasNext()) {
            Map.Entry<String,Binding> e = entries.next();
            Binding value = e.getValue();
            if (net == null || tm != value.textureManager ||
                    value.data!=next.get(e.getKey()) || !intact(value) ||
                    value.info != lookup.invoke(net, e.getKey())) {
                value.close();
                entries.remove();
            } else {
                value.bind();
            }
        }
        local(net,tm,next);
        if (net == null || tm == null) {
            bound = false;
            return;
        }
        int uploads = 0;
        for (Map.Entry<String,Pixels> entry : next.entrySet()) {
            if (applied.containsKey(entry.getKey())) continue;
            Object player = lookup.invoke(net, entry.getKey());
            if (player != null) {
                applied.put(entry.getKey(), new Binding(player, tm, entry.getValue()));
                if (++uploads >= 4 || entry.getValue().large()) break;
            }
        }
        bound = !applied.isEmpty() && uploads < 4;
    }

    private void submit(Map<String,Pixels> value) throws ReflectiveOperationException {
        if (!pending.compareAndSet(false, true)) return;
        schedule.invoke(client, (Runnable) () -> {
            try {
                render(value);
            } catch (ReflectiveOperationException | RuntimeException | LinkageError e) {
                failed = true;
            } finally {
                pending.set(false);
            }
        });
    }

    static String[] mapping(String version) {
        switch (version) {
            case "loader": return new String[]{"loader"};
            case "srg": return new String[]{"net.minecraft.client.Minecraft","m_91087_","m_91403_",
                "m_104938_","f_105299_","f_105303_","m_91097_",
                "net.minecraft.client.renderer.texture.DynamicTexture","com.mojang.blaze3d.platform.NativeImage",
                "m_84988_","m_118490_","m_118513_"};
            case "intermediary": return new String[]{"net.minecraft.class_310","method_1551","method_1562",
                "method_2874","field_3742","field_3745","method_1531","net.minecraft.class_1043",
                "net.minecraft.class_1011","method_4305","method_4617","method_4615"};
            case "named": return new String[]{"net.minecraft.client.Minecraft","getInstance","getTextureManager"};
            case "1.8": return new String[]{"bsu","z","t","N","ctp"};
            case "1.8.1": return new String[]{"bss","z","t","O","ctp"};
            case "1.8.2": case "1.8.3": return new String[]{"avf","A","u","P","bma"};
            case "1.8.4": case "1.8.5": case "1.8.6": case "1.8.7": case "1.8.8": case "1.8.9":
                return new String[]{"ave","A","u","P","blz"};
            case "1.9": return new String[]{"bcf","z","v","N","bux","b"};
            case "1.9.1": case "1.9.2": return new String[]{"bcc","z","v","N","buu","b"};
            case "1.9.3": case "1.9.4": return new String[]{"bcd","z","v","N","buu","b"};
            case "1.10": case "1.10.1": case "1.10.2":
                return new String[]{"bcx","z","v","N","bvu","b"};
            case "1.11": return new String[]{"beq","z","v","N","bym","b"};
            case "1.11.1": case "1.11.2": return new String[]{"bes","z","v","N","byp","b"};
            case "1.12": return new String[]{"bhz","z","v","N","cde","c"};
            case "1.12.1": case "1.12.2": return new String[]{"bib","z","v","N","cdg","c"};
            default:
                try (BufferedReader reader=new BufferedReader(new InputStreamReader(
                        LegacySkins.class.getResourceAsStream("skins.tsv"), StandardCharsets.US_ASCII))) {
                    String line;
                    while ((line=reader.readLine())!=null) {
                        String[] keys=line.split("\t");
                        if ((keys.length==13 || keys.length==19) && keys[0].equals(version))
                            return Arrays.copyOfRange(keys,1,keys.length);
                    }
                } catch (IOException | RuntimeException ignored) { }
                return null;
        }
    }

    static void start(Thread launch, String version, String folder) {
        String[] map = mapping(version);
        if (map == null) return;
        Thread worker = new Thread(() -> {
            try {
                watch(launch, map, Paths.get(folder).resolve("skins"));
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            } catch (ReflectiveOperationException | RuntimeException | LinkageError e) {
                System.err.println("[BlockHarbor] Legacy skin display unavailable.");
            }
        }, "BlockHarbor local skins");
        worker.setDaemon(true);
        worker.start();
    }

    private static void watch(Thread launch, String[] map, Path file)
            throws InterruptedException, ReflectiveOperationException {
        LegacySkins ui = null;
        Skins1201 modern = null;
        BasicFileAttributes before = null;
        Map<String,Pixels> next = Collections.emptyMap();
        while (launch.isAlive()) {
            // During world entry retry only the in-memory binding every tick.
            // Keep disk checks and idle polling at a lower frequency.
            if (ui != null && !ui.bound && !next.isEmpty() && !ui.failed) {
                for (int i=0; i<3 && !ui.bound && !ui.failed; ++i) {
                    Thread.sleep(50);
                    ui.submit(next);
                }
                Thread.sleep(50);
            } else {
                Thread.sleep(next.isEmpty() ? 250 : 150);
            }
            try {
                BasicFileAttributes now = Files.readAttributes(file, BasicFileAttributes.class,
                        LinkOption.NOFOLLOW_LINKS);
                if (!now.isRegularFile() || now.size() > LIMIT) throw new IOException();
                if (before == null || before.size() != now.size() ||
                        !before.lastModifiedTime().equals(now.lastModifiedTime())
                        || !java.util.Objects.equals(before.fileKey(), now.fileKey())) {
                    next = read(file,next);
                    before = now;
                }
            } catch (IOException e) {
                next = Collections.emptyMap();
                before = null;
            }
            if (map.length==1) {
                // Don't resolve client classes before the game loader has installed its mappings.
                // The launcher opts in per JVM only if the independent provider is absent.
                if (next.isEmpty()) continue;
                for (StackTraceElement frame : launch.getStackTrace()) {
                    String game = frame.getClassName();
                    if (game.equals("net.minecraft.class_310")) {
                        map=mapping("intermediary");
                        break;
                    }
                    if (game.equals("net.minecraft.client.Minecraft")) {
                        Class<?> actual=ChatButton.clientLoader(launch).loadClass(game);
                        try { actual.getMethod("m_91087_"); map=mapping("srg"); }
                        catch (NoSuchMethodException namedClient) { map=mapping("named"); }
                        break;
                    }
                }
                if (map.length==1) continue;
            }
            if (map.length==12 || map.length==18 || map.length==3) {
                if (modern == null) {
                    if (next.isEmpty()) continue;
                    Class<?> game = ChatButton.clientLoader(launch).loadClass(map[0]);
                    Object client = game.getMethod(map[1]).invoke(null);
                    if (client == null || game.getMethod(map.length==3 ? map[2] : map[6]).invoke(client) == null) continue;
                    modern = new Skins1201(game, client, map);
                }
                if (!modern.submit(next)) return;
                continue;
            }
            if (ui == null) {
                if (next.isEmpty()) continue;
                Class<?> game = ChatButton.clientLoader(launch).loadClass(map[0]);
                Object client = game.getMethod(map[1]).invoke(null);
                if (client == null || game.getMethod(map[3]).invoke(client) == null) continue;
                ui = new LegacySkins(game, client, map);
            }
            if (ui.failed) {
                System.err.println("[BlockHarbor] Legacy skin display unavailable.");
                return;
            }
            ui.submit(next);
        }
    }
}
