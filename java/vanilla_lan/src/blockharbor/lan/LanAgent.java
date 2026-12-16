package blockharbor.lan;

import java.io.InputStream;
import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.lang.ref.WeakReference;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.security.ProtectionDomain;
import java.util.Properties;
import java.util.jar.JarEntry;
import java.util.jar.JarFile;

import org.objectweb.asm.ClassReader;
import org.objectweb.asm.ClassVisitor;
import org.objectweb.asm.ClassWriter;
import org.objectweb.asm.Label;
import org.objectweb.asm.MethodVisitor;
import org.objectweb.asm.Opcodes;

/** Launch-scoped chat integration for verified clients and explicitly selected mod loaders. */
public final class LanAgent implements ClassFileTransformer {
    private static final String OWNER = "blockharbor/lan/LanAgent";
    private static LanAgent active;
    private final Properties names;
    private final Path base;
    private volatile ClassLoader clickLoader, shareLoader;
    private volatile WeakReference<Object> published = new WeakReference<>(null);
    private volatile int port;
    private boolean disabled;
    private LanSession session;
    private GameOverlay overlay;

    LanAgent(Path base, Properties names) {
        this.base = base;
        this.names = names;
    }

    public static void premain(String version, Instrumentation instrumentation) {
        if (version == null || !version.matches("[0-9]{1,3}(\\.[0-9]{1,3}){1,2}(\\+(forge|fabric|quilt|neoforge))?")) return;
        try {
            Path jar = Paths.get(LanAgent.class.getProtectionDomain().getCodeSource().getLocation().toURI());
            Path dir = jar.getParent();
            if (!jar.getFileName().toString().equals("bh-lan.jar") || !jar.equals(jar.toRealPath())
                    || !dir.getFileName().toString().startsWith("launch-")
                    || !dir.getParent().getFileName().toString().equals(".blockharbor-natives")) return;
            Properties names = new Properties();
            try (JarFile source = new JarFile(jar.toFile())) {
                JarEntry entry = source.getJarEntry("META-INF/lan/" + version + ".properties");
                if (entry == null) return;
                try (InputStream in = source.getInputStream(entry)) { names.load(in); }
                JarEntry join = source.getJarEntry("META-INF/join/" + version + ".properties");
                if (join != null) {
                    try (InputStream in = source.getInputStream(join)) { names.load(in); }
                }
            }
            active = new LanAgent(dir, names);
            instrumentation.addTransformer(active);
            active.overlay = GameOverlay.start(dir, version);
        } catch (Exception | LinkageError ignored) {
            // Minecraft's own Open to LAN remains available without the adapter.
        }
    }

    @Override
    public byte[] transform(ClassLoader loader, String name, Class<?> previous, ProtectionDomain domain, byte[] bytes) {
        if (name == null || previous != null || loader == null) return null;
        boolean tick = name.equals(names.getProperty("Minecraft").replace('.', '/'));
        boolean share = names.containsKey("share") && name.equals(names.getProperty("IntegratedServer").replace('.', '/'));
        if (!tick && !share && !name.equals(names.getProperty("clickOwner", "").replace('.', '/'))) return null;
        try {
            String key = tick ? "Minecraft" : share ? "IntegratedServer" : "clickOwner";
            if (!LoaderBridge.allowed(loader, names, key, bytes)) return null;
            ClassReader reader = new ClassReader(bytes);
            if (!name.equals(reader.getClassName())) return null;
            ClassWriter writer = new ClassWriter(reader, ClassWriter.COMPUTE_MAXS);
            String target = names.getProperty(tick ? "tick" : share ? "share" : "click");
            String signature = tick ? "()V" : names.getProperty(share ? "shareDesc" : "clickDesc");
            boolean modernShare = share && signature.endsWith(")Z");
            String hook = tick ? "tick" : share ? "published" : "click";
            String descHook = tick ? "(Ljava/lang/Object;)V" : !share ? "(Ljava/lang/Object;)Z" :
                    modernShare ? "(ZILjava/lang/Object;)V" : "(Ljava/lang/String;Ljava/lang/Object;)V";
            boolean bridge = names.containsKey("loader");
            String owner = bridge ? name : OWNER;
            String methodHook = bridge ? "blockharbor$lan$" + hook : hook;
            boolean[] found = {false};
            reader.accept(new ClassVisitor(Opcodes.ASM9, writer) {
                @Override
                public MethodVisitor visitMethod(int access, String method, String desc, String generic, String[] exceptions) {
                    MethodVisitor next = super.visitMethod(access, method, desc, generic, exceptions);
                    if (!method.equals(target) || !desc.equals(signature) || (access & Opcodes.ACC_STATIC) != 0) return next;
                    found[0] = true;
                    return new MethodVisitor(Opcodes.ASM9, next) {
                        @Override
                        public void visitCode() {
                            super.visitCode();
                            if (share) return;
                            if (tick) {
                                super.visitVarInsn(Opcodes.ALOAD, 0);
                                super.visitMethodInsn(Opcodes.INVOKESTATIC, owner, methodHook, descHook, false);
                            } else {
                                Label vanilla = new Label();
                                super.visitVarInsn(Opcodes.ALOAD, 1);
                                super.visitMethodInsn(Opcodes.INVOKESTATIC, owner, methodHook, descHook, false);
                                super.visitJumpInsn(Opcodes.IFEQ, vanilla);
                                super.visitInsn(Opcodes.ICONST_1);
                                super.visitInsn(Opcodes.IRETURN);
                                super.visitLabel(vanilla);
                                super.visitFrame(Opcodes.F_SAME, 0, null, 0, null);
                            }
                        }

                        @Override
                        public void visitInsn(int opcode) {
                            if (share && opcode == (modernShare ? Opcodes.IRETURN : Opcodes.ARETURN)) {
                                // Pass a duplicate of Minecraft's return value. Never alter its success, port or world.
                                super.visitInsn(Opcodes.DUP);
                                if (modernShare) super.visitVarInsn(Opcodes.ILOAD, 3);
                                super.visitVarInsn(Opcodes.ALOAD, 0);
                                super.visitMethodInsn(Opcodes.INVOKESTATIC, owner, methodHook, descHook, false);
                            }
                            super.visitInsn(opcode);
                        }
                    };
                }

                @Override public void visitEnd() {
                    if (bridge && found[0]) LoaderBridge.add(writer, hook, descHook);
                    super.visitEnd();
                }
            }, 0);
            if (!found[0]) return null;
            byte[] output = writer.toByteArray();
            if (share) shareLoader = loader;
            else if (!tick) clickLoader = loader;
            return output;
        } catch (Exception | LinkageError ignored) {
            return null;
        }
    }

    public static void published(String endpoint, Object server) {
        if (endpoint == null) return;
        try {
            published(true, Integer.parseInt(endpoint.substring(endpoint.lastIndexOf(':') + 1)), server);
        } catch (NumberFormatException ignored) { /* No LAN endpoint. */ }
    }

    public static void published(boolean success, int port, Object server) {
        LanAgent agent = active;
        if (agent == null || !success || port <= 0 || port > 65535 || server == null) return;
        agent.port = port;
        agent.published = new WeakReference<>(server);
    }

    static int publishedPort(Object server) {
        LanAgent agent = active;
        return agent != null && agent.published.get() == server ? agent.port : 0;
    }

    /** Invoked exclusively from the Minecraft client thread. */
    public static void tick(Object client) {
        LanAgent agent = active;
        if (agent == null || agent.disabled) return;
        try {
            if (agent.session == null) {
                ClassLoader loader = client.getClass().getClassLoader();
                ClientBindings api = new ClientBindings(agent.names, loader);
                if ((agent.names.containsKey("click") && agent.clickLoader != loader)
                        || (agent.names.containsKey("share") && agent.shareLoader != loader)) {
                    agent.disabled = true;
                    return;
                }
                agent.session = new LanSession(agent.base, api, agent.overlay);
                agent.session.start();
            }
            agent.session.tick(client);
        } catch (Throwable failure) {
            if (failure instanceof VirtualMachineError) throw (VirtualMachineError) failure;
            agent.disabled = true;
            if (agent.session != null) agent.session.stop();
        }
    }

    public static boolean click(Object value) {
        LanAgent agent = active;
        if (value == null || agent == null || agent.disabled || agent.session == null) return false;
        try {
            return agent.session.click(value);
        } catch (Throwable failure) {
            if (failure instanceof VirtualMachineError) throw (VirtualMachineError) failure;
            return false;
        }
    }
}
