package blockharbor.skin;

import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.security.MessageDigest;
import java.security.ProtectionDomain;
import java.util.Collections;
import java.util.HashMap;
import java.util.Map;
import java.util.UUID;

import org.objectweb.asm.ClassReader;
import org.objectweb.asm.ClassVisitor;
import org.objectweb.asm.ClassWriter;
import org.objectweb.asm.Label;
import org.objectweb.asm.MethodVisitor;
import org.objectweb.asm.Opcodes;

/**
 * Local Vanilla or early Forge client. Pin the renderer by its exact bytecode, then
 * supply cached textures for this offline player and admitted LAN peers.
 * No game files are changed. No network requests of its own and no changes to game profiles or authlib.
 */
public final class SkinAgent implements ClassFileTransformer, Opcodes {
    private static final String AGENT = "blockharbor/skin/SkinAgent";
    private static final String TEXTURE = "com.mojang.authlib.minecraft.MinecraftProfileTexture";
    private static final String RECORD = "com/mojang/authlib/minecraft/MinecraftProfileTextures";
    private static final String SERVICE = "com/mojang/authlib/minecraft/MinecraftSessionService";
    private static final String PROFILE = "Lcom/mojang/authlib/GameProfile;";
    private static final String FUTURE = "Ljava/util/concurrent/CompletableFuture;";
    private static final String UUID_RECORD = "(Ljava/util/UUID;L" + RECORD + ";)" + FUTURE;
    private static volatile SkinAgent active;
    private final UUID id;
    private final boolean forge;
    private final String url, model, target, checksum;

    SkinAgent(String parameters) {
        String[] spec = parameters.split(":", -1);
        forge = spec.length == 6 && "forge".equals(spec[5]);
        if ((!forge && spec.length != 5) || !spec[1].matches("classic|slim") || !spec[2].matches("[0-9a-f]{64}")
                || !spec[3].matches("[a-z]{2,4}(\\$3)?|net/minecraft/client/resources/SkinManager")
                || !spec[4].matches("[0-9a-f]{64}")) {
            throw new IllegalArgumentException();
        }
        id = UUID.fromString(spec[0]);
        model = "slim".equals(spec[1]) ? "slim" : "default";
        // Authlib uses the final path element as the cache key. The launcher
        // pre-populates the cache. A miss must never request any external URL.
        url = "file:/blockharbor-local/" + spec[2];
        target = spec[3];
        checksum = spec[4];
    }

    public static void premain(String parameters, Instrumentation instrumentation) {
        try {
            if ("retro".equals(parameters)) {
                instrumentation.addTransformer(new RetroSkins(), false);
                return;
            }
            if ("language-1.12".equals(parameters) || "language-1.16.2".equals(parameters)) {
                // No local profile or Steam adapter required for menu-only use.
                instrumentation.addTransformer(new LanguageReload(
                        "language-1.12".equals(parameters) ? "cev$3" : "ekk"), false);
                return;
            }
            SkinAgent agent = new SkinAgent(parameters);
            active = agent;
            instrumentation.addTransformer(agent, false);
        } catch (RuntimeException | LinkageError ignored) {
            // An unsupported client must still be able to start.
        }
    }

    private static final class Look {
        final String key, model;
        Look(String digest, String kind) {
            this.key = digest;
            this.model = kind;
        }
    }

    static Path localPNG(UUID player) throws Exception {
        SkinAgent owner = active;
        String file = owner.id.equals(player) ? "bh-skin.png" : "bh-peer-" + player + ".png";
        return directory().resolve(file);
    }

    static Path directory() throws Exception {
        return Paths.get(SkinAgent.class.getProtectionDomain().getCodeSource().getLocation().toURI()).getParent();
    }

    private Look lookup(UUID player) {
        if (id.equals(player)) {
            String key = url.substring(url.lastIndexOf('/') + 1);
            return key.matches("0{64}") ? null : new Look(key, model);
        }
        if (player == null || player.version() != 3) return null;
        try {
            // The launcher validated this offline ID and prepared the PNG before
            // the local, per-JVM pointer became visible. It cannot specify a URL.
            Path source = directory().resolve("bh-peer-" + player + ".skin");
            if (!Files.isRegularFile(source, LinkOption.NOFOLLOW_LINKS) || Files.size(source) > 72) return null;
            byte[] data = new byte[73];
            int n = 0;
            try (java.io.InputStream in = Files.newInputStream(source, LinkOption.NOFOLLOW_LINKS)) {
                int next;
                while (n < data.length && (next = in.read(data, n, data.length - n)) > 0) n += next;
            }
            String entry = new String(data, 0, n, StandardCharsets.US_ASCII);
            if (!entry.matches("(classic|slim):[0-9a-f]{64}")) return null;
            return new Look(entry.substring(entry.indexOf(':') + 1), entry.startsWith("slim:") ? "slim" : "default");
        } catch (Exception ignored) {
            return null;
        }
    }

    static String localDigest(UUID id) {
        SkinAgent owner = active;
        Look look = owner == null ? null : owner.lookup(id);
        return look == null ? null : look.key;
    }

    static String sha256(byte[] data) throws java.security.NoSuchAlgorithmException {
        StringBuilder hash = new StringBuilder();
        for (byte b : MessageDigest.getInstance("SHA-256").digest(data)) {
            hash.append(Character.forDigit((b & 255) >>> 4, 16)).append(Character.forDigit(b & 15, 16));
        }
        return hash.toString();
    }

    private Object texture(Class<?> type, Look look) throws ReflectiveOperationException {
        String url = "file:/blockharbor-local/" + look.key;
        String model = look.model;
        try {
            return type.getConstructor(String.class, Map.class).newInstance(url, Collections.singletonMap("model", model));
        } catch (NoSuchMethodException classicOnly) {
            // Authlib 1.5.6 predates slim model metadata.
            return type.getConstructor(String.class).newInstance(url);
        }
    }

    /** For the unmodified pre-1.20.3 renderer after its normal texture lookup. */
    public static Map<?, ?> legacy(Object profile, boolean secure, Map<?, ?> original) {
        SkinAgent owner = active;
        if (owner == null || profile == null) return original;
        try {
            UUID player = (UUID) profile.getClass().getMethod("getId").invoke(profile);
            if (secure && owner.id.equals(player)) return original;
            UUID localId = player;
            if (!owner.id.equals(player)) {
                String name = (String) profile.getClass().getMethod("getName").invoke(profile);
                if (name == null || player == null || player.version() != 3) return original;
                localId = UUID.nameUUIDFromBytes(("OfflinePlayer:" + name).getBytes(StandardCharsets.UTF_8));
                // Forge 1.7.10 can use the UUID assigned to a guest by Retro.
                // Require the launcher's binding to BOTH this bridge and name.
                if (owner.id.equals(localId) || (!player.equals(localId) &&
                        !(owner.forge && RetroSkins.matches(player, name)))) return original;
            }
            Look look = owner.lookup(localId);
            if (look == null) return original;
            ClassLoader loader = profile.getClass().getClassLoader();
            Object key = Class.forName(TEXTURE + "$Type", false, loader).getField("SKIN").get(null);
            // Never replace an authenticated remote texture.
            if (!owner.id.equals(player) && original != null && original.containsKey(key)) return original;
            Map<Object, Object> copy = new HashMap<>();
            if (original != null) copy.putAll(original);
            copy.put(key, owner.texture(Class.forName(TEXTURE, false, loader), look));
            return copy;
        } catch (ReflectiveOperationException | RuntimeException | LinkageError ex) {
            return original;
        }
    }

    /** Newer clients keep the skin, cape and elytra in a texture record. */
    public static Object local(UUID id, Object original) {
        SkinAgent owner = active;
        if (owner == null || original == null) return original;
        Look look = owner.lookup(id);
        if (look == null) return original;
        try {
            Class<?> type = original.getClass();
            if (!owner.id.equals(id) && type.getMethod("skin").invoke(original) != null) return original;
            Class<?> texture = type.getMethod("skin").getReturnType();
            Class<?> state = type.getMethod("signatureState").getReturnType();
            return type.getConstructor(texture, texture, texture, state).newInstance(
                    owner.texture(texture, look), type.getMethod("cape").invoke(original),
                    type.getMethod("elytra").invoke(original), state.getField("UNSIGNED").get(null));
        } catch (ReflectiveOperationException | RuntimeException | LinkageError ex) {
            return original;
        }
    }

    @Override
    public byte[] transform(ClassLoader loader, String name, Class<?> prior, ProtectionDomain domain, byte[] original) {
        if (prior != null || loader == null) return null;
        try {
            if (!forge && ("bla$a".equals(name) || "doc".equals(name)))
                return LanguageReload.patch(target, name, original);
            if (forge ? !LegacyForge.matches(target, name) : !target.equals(name)) return null;
            if (forge ? !LegacyForge.verify(loader, target, checksum) : !checksum.equals(sha256(original))) return null;
            ClassReader reader = new ClassReader(original);
            if (!name.equals(reader.getClassName())) return null;
            ClassWriter writer = new ClassWriter(reader, ClassWriter.COMPUTE_MAXS);
            final int[] sites = {0};
            final String[] bridge = {null};
            reader.accept(new ClassVisitor(ASM9, writer) {
                @Override
                public MethodVisitor visitMethod(int access, String methodName, String desc, String signature, String[] errors) {
                    if (forge && LegacyForge.METHOD.equals(methodName)) throw new IllegalArgumentException();
                    MethodVisitor mv = super.visitMethod(access, methodName, desc, signature, errors);
                    if (forge && (!"run".equals(methodName) || !"()V".equals(desc))) return mv;
                    return new MethodVisitor(ASM9, mv) {
                        @Override
                        public void visitCode() {
                            super.visitCode();
                            if ((access & ACC_STATIC) != 0) return;
                            if (UUID_RECORD.equals(desc)) {
                                super.visitVarInsn(ALOAD, 1);
                                super.visitVarInsn(ALOAD, 2);
                                super.visitMethodInsn(INVOKESTATIC, AGENT, "local",
                                        "(Ljava/util/UUID;Ljava/lang/Object;)Ljava/lang/Object;", false);
                                super.visitTypeInsn(CHECKCAST, RECORD);
                                super.visitVarInsn(ASTORE, 2);
                                sites[0]++;
                            } else if ("gaf".equals(target) && ("(" + PROFILE + "Lgaf$c;)" + FUTURE).equals(desc)) {
                                // 1.20.2 alone has a package-private texture record with a
                                // Map factory. Supply its own unsigned instance only for self.
                                Label keep = new Label();
                                Label ready = new Label();
                                super.visitVarInsn(ALOAD, 1);
                                super.visitInsn(ICONST_0);
                                super.visitInsn(ACONST_NULL);
                                if (forge && !"brm".equals(target)) throw new IllegalArgumentException();
                                bridge[0] = "(Ljava/lang/Object;ZLjava/util/Map;)Ljava/util/Map;";
                                super.visitMethodInsn(INVOKESTATIC, forge ? name : AGENT,
                                        forge ? LegacyForge.METHOD : "legacy", bridge[0], false);
                                super.visitInsn(DUP);
                                super.visitJumpInsn(IFNULL, keep);
                                super.visitInsn(ICONST_0);
                                super.visitMethodInsn(INVOKESTATIC, "gaf$c", "a", "(Ljava/util/Map;Z)Lgaf$c;", false);
                                super.visitVarInsn(ASTORE, 2);
                                super.visitJumpInsn(GOTO, ready);
                                super.visitLabel(keep);
                                super.visitFrame(F_SAME1, 0, null, 1, new Object[]{"java/util/Map"});
                                super.visitInsn(POP);
                                super.visitLabel(ready);
                                super.visitFrame(F_SAME, 0, null, 0, null);
                                sites[0]++;
                            }
                        }

                        @Override
                        public void visitMethodInsn(int op, String owner, String method, String type, boolean itf) {
                            if ("run".equals(methodName) && "()V".equals(desc)
                                    && op == INVOKEVIRTUAL && "java/net/URL".equals(owner) && "openConnection".equals(method)
                                    && ("()Ljava/net/URLConnection;".equals(type) || "(Ljava/net/Proxy;)Ljava/net/URLConnection;".equals(type))) {
                                if (forge && "brm".equals(target)) throw new IllegalArgumentException();
                                bridge[0] = "(Ljava/net/URL;" + type.substring(1);
                                super.visitMethodInsn(INVOKESTATIC, forge ? name : "blockharbor/skin/ClassicSkin",
                                        forge ? LegacyForge.METHOD : "skin", bridge[0], false);
                                sites[0]++;
                            } else if (op == INVOKEINTERFACE && SERVICE.equals(owner) && "getTextures".equals(method)
                                    && ("(" + PROFILE + "Z)Ljava/util/Map;").equals(type)) {
                                // Preserve profile and request kind under the original call.
                                super.visitInsn(DUP2_X1);
                                super.visitMethodInsn(op, owner, method, type, itf);
                                if (forge && !"brm".equals(target)) throw new IllegalArgumentException();
                                bridge[0] = "(Ljava/lang/Object;ZLjava/util/Map;)Ljava/util/Map;";
                                super.visitMethodInsn(INVOKESTATIC, forge ? name : AGENT,
                                        forge ? LegacyForge.METHOD : "legacy", bridge[0], false);
                                sites[0]++;
                            } else {
                                super.visitMethodInsn(op, owner, method, type, itf);
                            }
                        }
                    };
                }
            }, 0);
            if (forge) {
                boolean map = "brm".equals(target);
                if (sites[0] != (map ? 2 : 1) || bridge[0] == null) return null;
                LegacyForge.bridge(writer, bridge[0], map);
            }
            return sites[0] > 0 && sites[0] <= 3 ? writer.toByteArray() : null;
        } catch (Exception | LinkageError ignored) {
            return null;
        }
    }
}
