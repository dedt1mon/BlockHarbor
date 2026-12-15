package blockharbor.execution;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.net.URI;
import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileSystem;
import java.nio.file.FileSystems;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.security.CodeSource;
import java.security.MessageDigest;
import java.security.ProtectionDomain;
import java.util.Base64;
import java.util.HexFormat;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * One load-time adapter for the pinned NeoForge 1.21.1 / FML 4.0.45 recipe.
 *
 * The original FMLPaths class has one UTF8 constant "mods", used solely for
 * MODSDIR's constructor argument. An absolute replacement makes both FML's
 * early service discovery and its later ModsFolderLocator use the private
 * execution directory. GAMEDIR, CONFIGDIR, application arguments and cwd are
 * unchanged. This is not a filesystem sandbox for arbitrary mod code.
 *
 * There are deliberately no FML, ASM or other third-party dependencies. The
 * actual incoming class bytes are checked before changing their constant pool.
 */
public final class ModRouteAgent implements ClassFileTransformer {
    static final String TARGET = "net/neoforged/fml/loading/FMLPaths";
    static final String TARGET_SHA256 = "a1256c2f348cccb538eb340425edbfb4d1773019567186f3916d3d17f1f985b8";
    static final String LOADER_SHA256 = "8390398e67df23e72d85ed809685be2752c8ec545b7cbb6ad4b70fdc81e4dcd4";
    static final int EXIT_CODE = 86;
    static final int MAX_CONFIG = 32768;
    private static final long MAX_LOADER = 4L * 1024 * 1024;
    private static final Runtime RUNTIME = Runtime.getRuntime();
    private static final byte[] INVALID_CLASS = new byte[] {0};
    private static final AtomicBoolean STARTED = new AtomicBoolean();

    private final Config config;
    private final AtomicBoolean defined = new AtomicBoolean();

    private ModRouteAgent(Config config) {
        this.config = config;
    }

    @SuppressWarnings("removal")
    public static void premain(String options, Instrumentation instrumentation) {
        try {
            if (!STARTED.compareAndSet(false, true)) throw failure(Code.DUPLICATE);
            if (instrumentation == null || System.getSecurityManager() != null) throw failure(Code.BOOTSTRAP);
            for (Class<?> loaded : instrumentation.getAllLoadedClasses()) {
                if (loaded.getName().equals(TARGET.replace('/', '.'))) throw failure(Code.LATE);
            }
            Config config = readConfig(options);
            verifyAgentSource(config);
            verifyLoader(config.loader());
            instrumentation.addTransformer(new ModRouteAgent(config), false);
        } catch (Failure error) {
            refuse(error.code);
            throw new IllegalStateException("BlockHarbor mod route refused");
        } catch (Throwable error) {
            refuse(Code.BOOTSTRAP);
            throw new IllegalStateException("BlockHarbor mod route refused");
        }
    }

    /** No late attach contract is advertised by the shipped manifest. */
    public static void agentmain(String options, Instrumentation instrumentation) {
        refuse(Code.LATE);
        throw new IllegalStateException("BlockHarbor mod route refused");
    }

    @Override
    public byte[] transform(Module module, ClassLoader loader, String className,
                            Class<?> classBeingRedefined, ProtectionDomain domain, byte[] bytes) {
        if (!TARGET.equals(className)) return null;
        try {
            if (classBeingRedefined != null || !defined.compareAndSet(false, true)) throw failure(Code.DUPLICATE);
            if (bytes == null || !sha256(bytes).equals(TARGET_SHA256)) throw failure(Code.TARGET);
            if (!sourcePath(module, domain).equals(config.loader())) throw failure(Code.SOURCE);
            verifyLoader(config.loader());
            ordinary(config.mods(), true);
            byte[] rewritten = rewrite(bytes, config.mods().toString());
            writeReceipt(config);
            return rewritten;
        } catch (Failure error) {
            return refuse(error.code);
        } catch (Throwable error) {
            return refuse(Code.TARGET);
        }
    }

    /**
     * Exceptions from ClassFileTransformer are treated as "no change" by the
     * JVM. Stop explicitly instead. The preallocated invalid result also keeps
     * the original class from being defined if a security manager blocks halt.
     */
    private static byte[] refuse(Code code) {
        try {
            System.err.println("BlockHarbor mod route refused (" + code.name() + ").");
        } catch (Throwable ignored) {
            // Failure to report must not permit the original class to load.
        }
        try {
            RUNTIME.halt(EXIT_CODE);
        } catch (Throwable ignored) {
            // A transformer exception is not fail-closed; return poison bytes.
        }
        return INVALID_CLASS;
    }

    static Config readConfig(String options) throws Exception {
        // Windows passes native -javaagent options through its ANSI code page.
        // Carry the exact UTF-8 path in ASCII before the JVM creates this String.
        if (options == null || options.length() > MAX_CONFIG) throw failure(Code.CONFIG);
        Path file = field(options, "config64/1:");
        ordinary(file, false);
        byte[] bytes;
        try (InputStream input = Files.newInputStream(file, LinkOption.NOFOLLOW_LINKS)) {
            bytes = input.readNBytes(MAX_CONFIG + 1);
        }
        if (bytes.length == 0 || bytes.length > MAX_CONFIG) throw failure(Code.CONFIG);
        String[] lines = utf8(bytes).split("\n", -1);
        if (lines.length != 5 || !lines[0].equals("BlockHarborExecutionMods/1") || !lines[4].isEmpty()) {
            throw failure(Code.CONFIG);
        }
        Path mods = field(lines[1], "mods=");
        Path loader = field(lines[2], "loader=");
        Path receipt = field(lines[3], "receipt=");
        Path agentDir = file.getParent();
        Path inputs = agentDir == null ? null : agentDir.getParent();
        Path lease = inputs == null ? null : inputs.getParent();
        if (lease == null || !file.getFileName().toString().equals("route.conf")
                || !agentDir.getFileName().toString().equals("a")
                || !inputs.getFileName().toString().equals("inputs")
                || !mods.equals(inputs.resolve("m"))
                || !loader.startsWith(inputs) || loader.startsWith(mods) || loader.startsWith(agentDir)
                || !loader.getFileName().toString().equals("loader-4.0.45.jar")
                || !receipt.equals(lease.resolve("mod-route.receipt"))) {
            throw failure(Code.OWNER);
        }
        ordinary(mods, true);
        ordinary(loader, false);
        ordinary(receipt.getParent(), true);
        if (Files.exists(receipt, LinkOption.NOFOLLOW_LINKS)) throw failure(Code.RECEIPT);
        return new Config(file, mods, loader, receipt);
    }

    private static Path field(String line, String prefix) throws Exception {
        if (!line.startsWith(prefix)) throw failure(Code.CONFIG);
        String encoded = line.substring(prefix.length());
        byte[] bytes;
        try {
            bytes = Base64.getDecoder().decode(encoded);
        } catch (IllegalArgumentException error) {
            throw failure(Code.CONFIG);
        }
        if (!Base64.getEncoder().encodeToString(bytes).equals(encoded)) throw failure(Code.CONFIG);
        return canonicalPath(utf8(bytes));
    }

    static Path canonicalPath(String value) throws Failure {
        if (value == null || value.isEmpty() || value.length() > MAX_CONFIG
                || value.codePoints().anyMatch(code -> code < 32 || code == 127)) {
            throw failure(Code.CONFIG);
        }
        try {
            Path path = Path.of(value);
            if (!path.isAbsolute() || !path.normalize().equals(path) || !path.toString().equals(value)
                    || path.getFileSystem() != FileSystems.getDefault()) throw failure(Code.CONFIG);
            return path;
        } catch (IllegalArgumentException error) {
            throw failure(Code.CONFIG);
        }
    }

    private static String utf8(byte[] bytes) throws CharacterCodingException {
        return StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(bytes)).toString();
    }

    /** Python also checks Windows FILE_ATTRIBUTE_REPARSE_POINT before spawn. */
    private static void ordinary(Path path, boolean directory) throws Exception {
        Path current = path.getRoot();
        if (current == null || path.getFileSystem() != FileSystems.getDefault()) throw failure(Code.OWNER);
        for (Path component : path) {
            current = current.resolve(component);
            BasicFileAttributes attributes = Files.readAttributes(current, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
            boolean last = current.equals(path);
            if (attributes.isSymbolicLink() || attributes.isOther()
                    || (!(last && !directory) && !attributes.isDirectory())
                    || (last && !directory && !attributes.isRegularFile())
                    || !current.toRealPath().equals(current.toRealPath(LinkOption.NOFOLLOW_LINKS))) {
                throw failure(Code.OWNER);
            }
        }
    }

    private static void verifyAgentSource(Config config) throws Exception {
        CodeSource source = ModRouteAgent.class.getProtectionDomain().getCodeSource();
        if (source == null || source.getLocation() == null) throw failure(Code.SOURCE);
        URI location = source.getLocation().toURI();
        if (!location.getScheme().equals("file")) throw failure(Code.SOURCE);
        Path expected = config.file().getParent().resolve("mod-route.jar");
        ordinary(expected, false);
        if (!Path.of(location).toRealPath().equals(expected.toRealPath())) throw failure(Code.SOURCE);
    }

    static Path sourcePath(Module module, ProtectionDomain domain) throws Exception {
        CodeSource source = domain == null ? null : domain.getCodeSource();
        if (source == null || source.getLocation() == null) throw failure(Code.SOURCE);
        URI uri = source.getLocation().toURI();
        Path path;
        if ("file".equals(uri.getScheme())) {
            // Also exercises the exact official class in small classpath fixtures.
            if (module != null && module.isNamed() && !module.getName().equals("fml_loader")) throw failure(Code.SOURCE);
            path = Path.of(uri);
        } else if ("union".equals(uri.getScheme())) {
            if (module == null || !"fml_loader".equals(module.getName())) throw failure(Code.SOURCE);
            Path unionPath = Path.of(uri);
            FileSystem filesystem = unionPath.getFileSystem();
            Class<?> type = filesystem.getClass();
            if (!type.getName().equals("cpw.mods.niofs.union.UnionFileSystem")
                    || !"cpw.mods.securejarhandler".equals(type.getModule().getName())
                    || !filesystem.provider().getClass().getName().equals("cpw.mods.niofs.union.UnionFileSystemProvider")
                    || filesystem.provider().getClass().getModule() != type.getModule()
                    || !unionPath.getClass().getName().equals("cpw.mods.niofs.union.UnionPath")
                    || unionPath.getClass().getModule() != type.getModule()) throw failure(Code.SOURCE);
            Object primary = type.getMethod("getPrimaryPath").invoke(filesystem);
            if (!(primary instanceof Path)) throw failure(Code.SOURCE);
            path = (Path) primary;
        } else {
            throw failure(Code.SOURCE);
        }
        ordinary(path, false);
        return path.toRealPath();
    }

    private static void verifyLoader(Path path) throws Exception {
        ordinary(path, false);
        long size = Files.size(path);
        if (size <= 0 || size > MAX_LOADER) throw failure(Code.LOADER);
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        long count = 0;
        try (InputStream input = Files.newInputStream(path, LinkOption.NOFOLLOW_LINKS)) {
            byte[] buffer = new byte[16384];
            int length;
            while ((length = input.read(buffer)) != -1) {
                count += length;
                if (count > MAX_LOADER) throw failure(Code.LOADER);
                digest.update(buffer, 0, length);
            }
        }
        if (count != size || !HexFormat.of().formatHex(digest.digest()).equals(LOADER_SHA256)) throw failure(Code.LOADER);
    }

    private static String sha256(byte[] bytes) throws Exception {
        return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
    }

    static byte[] rewrite(byte[] bytes, String mods) throws Exception {
        try (DataInputStream input = new DataInputStream(new ByteArrayInputStream(bytes));
             ByteArrayOutputStream buffer = new ByteArrayOutputStream(bytes.length + mods.length() * 3);
             DataOutputStream output = new DataOutputStream(buffer)) {
            int magic = input.readInt();
            int minor = input.readUnsignedShort();
            int major = input.readUnsignedShort();
            int constants = input.readUnsignedShort();
            if (magic != 0xCAFEBABE || minor != 0 || major != 65 || constants < 2) throw failure(Code.TARGET);
            output.writeInt(magic);
            output.writeShort(minor);
            output.writeShort(major);
            output.writeShort(constants);
            int replacements = 0;
            for (int index = 1; index < constants; index++) {
                int tag = input.readUnsignedByte();
                output.writeByte(tag);
                int length;
                switch (tag) {
                    case 1 -> {
                        String value = input.readUTF();
                        if (value.equals("mods")) {
                            value = mods;
                            replacements++;
                        }
                        output.writeUTF(value);
                        continue;
                    }
                    case 3, 4, 9, 10, 11, 12, 17, 18 -> length = 4;
                    case 5, 6 -> {
                        length = 8;
                        if (++index >= constants) throw failure(Code.TARGET);
                    }
                    case 7, 8, 16, 19, 20 -> length = 2;
                    case 15 -> length = 3;
                    default -> throw failure(Code.TARGET);
                }
                byte[] value = input.readNBytes(length);
                if (value.length != length) throw failure(Code.TARGET);
                output.write(value);
            }
            if (replacements != 1) throw failure(Code.TARGET);
            byte[] rest = input.readAllBytes();
            if (rest.length < 14) throw failure(Code.TARGET);
            output.write(rest);
            return buffer.toByteArray();
        }
    }

    private static void writeReceipt(Config config) throws Exception {
        ordinary(config.receipt().getParent(), true);
        String content = "BlockHarborExecutionModsReceipt/1\nmods=" + encode(config.mods())
                + "\nloader=" + encode(config.loader()) + "\n";
        try (FileChannel channel = FileChannel.open(config.receipt(), StandardOpenOption.CREATE_NEW,
                StandardOpenOption.WRITE, LinkOption.NOFOLLOW_LINKS)) {
            ByteBuffer bytes = ByteBuffer.wrap(content.getBytes(StandardCharsets.US_ASCII));
            while (bytes.hasRemaining()) channel.write(bytes);
            channel.force(true);
        } catch (IOException error) {
            throw failure(Code.RECEIPT);
        }
    }

    private static String encode(Path path) {
        return Base64.getEncoder().encodeToString(path.toString().getBytes(StandardCharsets.UTF_8));
    }

    private static Failure failure(Code code) {
        return new Failure(code);
    }

    enum Code { CONFIG, OWNER, LOADER, TARGET, SOURCE, DUPLICATE, LATE, BOOTSTRAP, RECEIPT }

    static final class Failure extends Exception {
        private static final long serialVersionUID = 1L;
        final Code code;

        Failure(Code code) {
            super(code.name(), null, false, false);
            this.code = code;
        }
    }

    record Config(Path file, Path mods, Path loader, Path receipt) { }
}
