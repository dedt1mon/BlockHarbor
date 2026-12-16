package blockharbor.skin;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import org.objectweb.asm.ClassWriter;
import org.objectweb.asm.MethodVisitor;
import org.objectweb.asm.Opcodes;
import org.objectweb.asm.Type;

/** Early Forge renames the image worker before its class reaches the JVM. */
final class LegacyForge implements Opcodes {
    private LegacyForge() {}

    static boolean matches(String target, String name) {
        if (name == null) return false;
        switch (target) {
            case "bfv":
                return name.equals(target) || name.equals("net/minecraft/client/renderer/ThreadDownloadImage");
            case "bhs": case "bia": case "bid":
                return name.equals("net/minecraft/client/renderer/ThreadDownloadImageDataINNER1");
            case "bpk":
                return name.equals("net/minecraft/client/renderer/ThreadDownloadImageData$1");
            case "brm":
                return name.equals("net/minecraft/client/resources/SkinManager$3");
            default:
                return false;
        }
    }

    static boolean verify(ClassLoader loader, String target, String digest) throws Exception {
        String kind = loader.getClass().getName();
        if (!"net.minecraft.launchwrapper.LaunchClassLoader".equals(kind)
                && !"cpw.mods.fml.relauncher.RelaunchClassLoader".equals(kind)) return false;
        // Only the six pinned, original input classes can opt into the SRG
        // adapter. Do not look up resources named by other mods or URLs.
        try (InputStream input = loader.getResourceAsStream(target + ".class")) {
            if (input == null) return false;
            ByteArrayOutputStream output = new ByteArrayOutputStream();
            byte[] block = new byte[4096];
            for (int n; (n = input.read(block)) >= 0;) {
                if (n == 0 || output.size() + n > 65536) return false;
                output.write(block, 0, n);
            }
            return digest.equals(SkinAgent.sha256(output.toByteArray()));
        }
    }

    static final String METHOD = "blockharbor$localSkin";
    // LaunchWrapper isolates the system loader. A private bridge avoids
    // changing its exclusions and keeps the agent's immutable per-JVM state.
    static void bridge(ClassWriter writer, String desc, boolean textureMap) {
        MethodVisitor mv = writer.visitMethod(ACC_PRIVATE | ACC_STATIC | ACC_SYNTHETIC, METHOD, desc, null, null);
        mv.visitCode();
        mv.visitMethodInsn(INVOKESTATIC, "java/lang/invoke/MethodHandles", "publicLookup",
                "()Ljava/lang/invoke/MethodHandles$Lookup;", false);
        mv.visitMethodInsn(INVOKESTATIC, "java/lang/ClassLoader", "getSystemClassLoader",
                "()Ljava/lang/ClassLoader;", false);
        mv.visitLdcInsn(textureMap ? "blockharbor.skin.SkinAgent" : "blockharbor.skin.ClassicSkin");
        mv.visitMethodInsn(INVOKEVIRTUAL, "java/lang/ClassLoader", "loadClass",
                "(Ljava/lang/String;)Ljava/lang/Class;", false);
        mv.visitLdcInsn(textureMap ? "legacy" : "skin");
        mv.visitLdcInsn(desc);
        mv.visitInsn(ACONST_NULL);
        mv.visitMethodInsn(INVOKESTATIC, "java/lang/invoke/MethodType", "fromMethodDescriptorString",
                "(Ljava/lang/String;Ljava/lang/ClassLoader;)Ljava/lang/invoke/MethodType;", false);
        mv.visitMethodInsn(INVOKEVIRTUAL, "java/lang/invoke/MethodHandles$Lookup", "findStatic",
                "(Ljava/lang/Class;Ljava/lang/String;Ljava/lang/invoke/MethodType;)Ljava/lang/invoke/MethodHandle;", false);
        int local = 0;
        for (Type arg : Type.getArgumentTypes(desc)) {
            mv.visitVarInsn(arg.getOpcode(ILOAD), local++);
        }
        mv.visitMethodInsn(INVOKEVIRTUAL, "java/lang/invoke/MethodHandle", "invokeExact", desc, false);
        mv.visitInsn(ARETURN);
        mv.visitMaxs(0, 0);
        mv.visitEnd();
    }
}
