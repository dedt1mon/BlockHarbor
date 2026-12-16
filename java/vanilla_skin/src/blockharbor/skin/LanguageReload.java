package blockharbor.skin;

import org.objectweb.asm.ClassReader;
import org.objectweb.asm.ClassVisitor;
import org.objectweb.asm.ClassWriter;
import org.objectweb.asm.Label;
import org.objectweb.asm.MethodVisitor;
import org.objectweb.asm.Opcodes;

/**
 * Language selection used to rebuild every atlas, model and sound bank.
 * Replace just that call in two verified Vanilla screens, leaving all
 * resource-pack changes, language selection, font settings and saves alone.
 */
final class LanguageReload implements Opcodes, java.lang.instrument.ClassFileTransformer {
    private static final String BRIDGE = "blockharbor$reloadLanguage";
    private static final String FUTURE = "Ljava/util/concurrent/CompletableFuture;";

    private final String target;

    LanguageReload(String target) { this.target = target; }

    @Override public byte[] transform(ClassLoader loader, String name, Class<?> previous,
                                      java.security.ProtectionDomain domain, byte[] bytes) {
        if (loader == null || previous != null || !("doc".equals(name) || "bla$a".equals(name))) return null;
        try {
            return patch(target, name, bytes);
        } catch (Exception | LinkageError ignored) {
            return null;
        }
    }

    static byte[] patch(String target, String name, byte[] original) throws Exception {
        boolean newer = "ekk".equals(target) && "doc".equals(name);
        if (!newer && !("cev$3".equals(target) && "bla$a".equals(name))) return null;
        String hash = newer ? "c49c78082b1cb821468a186bc1d3523c64ca3b7037539b0d4b67f06df85bf1df"
                            : "edff8be5d00303a4bbd20cbf24c39d052a398c9965e7a071f509827410c62efb";
        if (!hash.equals(SkinAgent.sha256(original))) return null;
        String client = newer ? "djw" : "bhz";
        String manager = newer ? "ekr" : "cey";
        String resources = newer ? "acf" : "cen";
        String reload = newer ? "j" : "f";
        String result = newer ? FUTURE : "V";
        String bridge = "(L" + client + ";)" + result;
        int[] sites = {0};
        ClassReader reader = new ClassReader(original);
        ClassWriter writer = new ClassWriter(reader, ClassWriter.COMPUTE_MAXS);
        reader.accept(new ClassVisitor(ASM9, writer) {
            @Override public MethodVisitor visitMethod(int flags, String method, String desc, String signature, String[] errors) {
                MethodVisitor base = super.visitMethod(flags, method, desc, signature, errors);
                if (!"a".equals(method) || !(newer ? "(Ldlg;)V" : "(IZII)V").equals(desc)) return base;
                return new MethodVisitor(ASM9, base) {
                    @Override public void visitMethodInsn(int op, String owner, String called, String type, boolean itf) {
                        if (op == INVOKEVIRTUAL && client.equals(owner) && reload.equals(called)
                                && ("()" + result).equals(type)) {
                            super.visitMethodInsn(INVOKESTATIC, name, BRIDGE, bridge, false);
                            sites[0]++;
                        } else super.visitMethodInsn(op, owner, called, type, itf);
                    }
                };
            }
        }, 0);
        if (sites[0] != 1) return null;
        MethodVisitor mv = writer.visitMethod(ACC_PRIVATE | ACC_STATIC | ACC_SYNTHETIC, BRIDGE, bridge, null, null);
        mv.visitCode();
        Label start = new Label(), end = new Label(), fallback = new Label();
        mv.visitTryCatchBlock(start, end, fallback, "java/lang/RuntimeException");
        mv.visitTryCatchBlock(start, end, fallback, "java/lang/LinkageError");
        mv.visitLabel(start);
        mv.visitVarInsn(ALOAD, 0);
        mv.visitMethodInsn(INVOKEVIRTUAL, client, "Q", "()L" + manager + ";", false);
        mv.visitVarInsn(ALOAD, 0);
        mv.visitMethodInsn(INVOKEVIRTUAL, client, newer ? "M" : "O", "()L" + resources + ";", false);
        mv.visitMethodInsn(INVOKEVIRTUAL, manager, "a", "(L" + resources + ";)V", false);
        mv.visitLabel(end);
        if (newer) {
            mv.visitInsn(ACONST_NULL);
            mv.visitMethodInsn(INVOKESTATIC, "java/util/concurrent/CompletableFuture", "completedFuture",
                    "(Ljava/lang/Object;)" + FUTURE, false);
        }
        mv.visitInsn(newer ? ARETURN : RETURN);
        // If a pack rejects the partial reload, retain the game's original
        // recovery behaviour including its fallback to default resources.
        mv.visitLabel(fallback);
        mv.visitFrame(F_SAME1, 0, null, 1, new Object[]{"java/lang/Throwable"});
        mv.visitInsn(POP);
        mv.visitVarInsn(ALOAD, 0);
        mv.visitMethodInsn(INVOKEVIRTUAL, client, reload, "()" + result, false);
        mv.visitInsn(newer ? ARETURN : RETURN);
        mv.visitMaxs(0, 0);
        mv.visitEnd();
        return writer.toByteArray();
    }
}
