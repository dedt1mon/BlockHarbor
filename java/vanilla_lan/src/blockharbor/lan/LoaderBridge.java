package blockharbor.lan;

import java.io.InputStream;
import java.security.MessageDigest;
import java.util.Properties;
import org.objectweb.asm.ClassWriter;
import org.objectweb.asm.MethodVisitor;
import org.objectweb.asm.Opcodes;
import org.objectweb.asm.Type;

/** Keep the launch agent on the system loader, even when the game uses an isolated child. */
final class LoaderBridge implements Opcodes {
    private LoaderBridge() {}

    static boolean allowed(ClassLoader loader, Properties names, String key, byte[] bytes) throws Exception {
        String runtime = names.getProperty("loader");
        MessageDigest sha = MessageDigest.getInstance("SHA-256");
        if (runtime == null) {
            return loader == LanAgent.class.getClassLoader() &&
                    LanSession.hex(sha.digest(bytes)).equals(names.getProperty(key + "Hash"));
        }
        String kind = loader.getClass().getName();
        if ("forge".equals(runtime) && names.containsKey(key + "Source")) {
            if (!kind.equals("net.minecraft.launchwrapper.LaunchClassLoader")
                    && !kind.equals("cpw.mods.fml.relauncher.RelaunchClassLoader")) return false;
            // FML has already remapped the bytecode. Check the original input, not the patched class.
            String path = names.getProperty(key + "Source").replace('.', '/') + ".class";
            try (InputStream in = loader.getResourceAsStream(path)) {
                if (in == null) return false;
                byte[] block = new byte[8192];
                int size = 0;
                for (int n; (n = in.read(block)) != -1;) {
                    size += n;
                    if (n == 0 || size > 524288) return false;
                    sha.update(block, 0, n);
                }
            }
            return LanSession.hex(sha.digest()).equals(names.getProperty(key + "Hash"));
        }
        // Knot and ModLauncher consume a remapped game JAR. Match the selected
        // loader, exact runtime class and method descriptors (including return type).
        if ("fabric".equals(runtime) || "quilt".equals(runtime)) {
            return kind.equals("net.fabricmc.loader.impl.launch.knot.KnotClassLoader")
                    || kind.equals("net.fabricmc.loader.launch.knot.KnotClassLoader")
                    || kind.equals("org.quiltmc.loader.impl.launch.knot.KnotClassLoader");
        }
        return ("forge".equals(runtime) || "neoforge".equals(runtime))
                && (kind.equals("cpw.mods.modlauncher.TransformingClassLoader")
                || kind.equals("cpw.mods.cl.ModuleClassLoader")
                || kind.equals("net.minecraftforge.securemodules.SecureModuleClassLoader")
                || kind.equals("net.neoforged.fml.loading.classloading.TransformingClassLoader"));
    }

    static void add(ClassWriter writer, String name, String desc) {
        MethodVisitor mv = writer.visitMethod(ACC_PRIVATE | ACC_STATIC | ACC_SYNTHETIC,
                "blockharbor$lan$" + name, desc, null, null);
        mv.visitCode();
        mv.visitMethodInsn(INVOKESTATIC, "java/lang/invoke/MethodHandles", "publicLookup",
                "()Ljava/lang/invoke/MethodHandles$Lookup;", false);
        mv.visitMethodInsn(INVOKESTATIC, "java/lang/ClassLoader", "getSystemClassLoader",
                "()Ljava/lang/ClassLoader;", false);
        mv.visitLdcInsn("blockharbor.lan.LanAgent");
        mv.visitMethodInsn(INVOKEVIRTUAL, "java/lang/ClassLoader", "loadClass",
                "(Ljava/lang/String;)Ljava/lang/Class;", false);
        mv.visitLdcInsn(name);
        mv.visitLdcInsn(desc);
        mv.visitInsn(ACONST_NULL);
        mv.visitMethodInsn(INVOKESTATIC, "java/lang/invoke/MethodType", "fromMethodDescriptorString",
                "(Ljava/lang/String;Ljava/lang/ClassLoader;)Ljava/lang/invoke/MethodType;", false);
        mv.visitMethodInsn(INVOKEVIRTUAL, "java/lang/invoke/MethodHandles$Lookup", "findStatic",
                "(Ljava/lang/Class;Ljava/lang/String;Ljava/lang/invoke/MethodType;)Ljava/lang/invoke/MethodHandle;", false);
        int index = 0;
        for (Type arg : Type.getArgumentTypes(desc)) mv.visitVarInsn(arg.getOpcode(ILOAD), index++);
        mv.visitMethodInsn(INVOKEVIRTUAL, "java/lang/invoke/MethodHandle", "invokeExact", desc, false);
        mv.visitInsn(Type.getReturnType(desc).getOpcode(IRETURN));
        mv.visitMaxs(0, 0);
        mv.visitEnd();
    }
}
