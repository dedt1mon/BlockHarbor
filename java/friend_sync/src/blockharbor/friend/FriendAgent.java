package blockharbor.friend;

import bhv.chatpatch.asm.ClassReader;
import bhv.chatpatch.asm.ClassVisitor;
import bhv.chatpatch.asm.ClassWriter;
import bhv.chatpatch.asm.MethodVisitor;
import bhv.chatpatch.asm.Opcodes;
import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.security.ProtectionDomain;

/** Optional Development adapter for the launcher's verified e4steam 0.3.8 client. */
public final class FriendAgent implements ClassFileTransformer, Opcodes {
    private static final String CLIENT = "link/e4steam/E4steamClient";
    private static final String BRIDGE = "link/e4steam/steam/SteamClientBridge";
    private static final String OPEN = "(Llink/e4steam/steam/SteamAddress;)Ljava/net/InetSocketAddress;";
    private static volatile Session session;

    public static void premain(String unused, Instrumentation instrumentation) {
        try {
            Session active = new Session(System.getenv("BH_SYNC_PORT"), System.getenv("BH_SYNC_KEY"),
                    "1".equals(System.getenv("BH_SYNC_RESUME")));
            session = active;
            instrumentation.addTransformer(new FriendAgent());
        } catch (Exception | LinkageError ignored) {
            // A missing launcher channel must never prevent Minecraft from starting.
        }
    }

    @Override public byte[] transform(ClassLoader loader, String name, Class<?> prior,
                                       ProtectionDomain domain, byte[] bytes) {
        if (prior != null || loader == null || session == null) return null;
        try {
            if (CLIENT.equals(name)) session.observe(loader);
            if (!BRIDGE.equals(name)) return null;
            ClassReader reader = new ClassReader(bytes);
            if (!BRIDGE.equals(reader.getClassName())) return null;
            ClassWriter writer = new ClassWriter(reader, ClassWriter.COMPUTE_MAXS);
            boolean[] matched = {false};
            reader.accept(new ClassVisitor(ASM9, writer) {
                @Override public MethodVisitor visitMethod(int flags, String method, String desc,
                                                            String generic, String[] errors) {
                    MethodVisitor next = super.visitMethod(flags, method, desc, generic, errors);
                    if (!"open".equals(method) || !OPEN.equals(desc)
                            || (flags & (ACC_STATIC | ACC_PUBLIC | ACC_NATIVE | ACC_ABSTRACT))
                               != (ACC_STATIC | ACC_PUBLIC)) return next;
                    return new MethodVisitor(ASM9, next) {
                        @Override public void visitCode() {
                            super.visitCode();
                            // ModLauncher and Knot use isolated class loaders. As in LanAgent,
                            // resolve the one public callback on the launcher system loader.
                            String callback = "(Ljava/lang/Object;)V";
                            visitMethodInsn(INVOKESTATIC, "java/lang/invoke/MethodHandles", "publicLookup",
                                    "()Ljava/lang/invoke/MethodHandles$Lookup;", false);
                            visitMethodInsn(INVOKESTATIC, "java/lang/ClassLoader", "getSystemClassLoader",
                                    "()Ljava/lang/ClassLoader;", false);
                            visitLdcInsn("blockharbor.friend.FriendAgent");
                            visitMethodInsn(INVOKEVIRTUAL, "java/lang/ClassLoader", "loadClass",
                                    "(Ljava/lang/String;)Ljava/lang/Class;", false);
                            visitLdcInsn("beforeConnect");
                            visitLdcInsn(callback);
                            visitInsn(ACONST_NULL);
                            visitMethodInsn(INVOKESTATIC, "java/lang/invoke/MethodType", "fromMethodDescriptorString",
                                    "(Ljava/lang/String;Ljava/lang/ClassLoader;)Ljava/lang/invoke/MethodType;", false);
                            visitMethodInsn(INVOKEVIRTUAL, "java/lang/invoke/MethodHandles$Lookup", "findStatic",
                                    "(Ljava/lang/Class;Ljava/lang/String;Ljava/lang/invoke/MethodType;)Ljava/lang/invoke/MethodHandle;", false);
                            visitVarInsn(ALOAD, 0);
                            visitMethodInsn(INVOKEVIRTUAL, "java/lang/invoke/MethodHandle", "invokeExact", callback, false);
                            matched[0] = true;
                            // Preserve the complete original resolver, including its access checks.
                        }
                    };
                }
            }, 0);
            return matched[0] ? writer.toByteArray() : null;
        } catch (Exception | LinkageError ignored) {
            return null;
        }
    }

    public static void beforeConnect(Object address) {
        try {
            if (session != null) session.beforeConnect(address);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        } catch (Exception | LinkageError ignored) {
            // Unavailable optional preflight. Never expose an endpoint in a launcher log.
        }
    }
}
