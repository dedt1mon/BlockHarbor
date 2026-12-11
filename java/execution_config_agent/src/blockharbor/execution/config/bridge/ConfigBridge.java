package blockharbor.execution.config.bridge;

import java.io.InputStream;
import java.lang.instrument.ClassFileTransformer;
import java.lang.instrument.Instrumentation;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.net.URI;
import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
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
import java.util.Arrays;
import java.util.Base64;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Function;
import java.util.zip.ZipFile;

/** JDK-only bootstrap bridge for one exact, initial NeoForge COMMON consumer. */
public final class ConfigBridge implements ClassFileTransformer {
    public static final String TARGET = "net/neoforged/fml/config/ConfigTracker";
    public static final String TARGET_SHA = "e8680453a8ecf0e273194a091f4dfbc64f55bf4ada948cc48846aae069b85fca";
    public static final String LOADER_SHA = "8390398e67df23e72d85ed809685be2752c8ec545b7cbb6ad4b70fdc81e4dcd4";
    public static final String CONSUMER = "net/neoforged/neoforge/common/";
    public static final Map<String, String> CONSUMER_CLASSES = Map.of(
            CONSUMER + "NeoForgeMod", "98dc057e7bc44f959c9b8587e4f978230385a31ac20e8aa73a6991b279f874c4",
            CONSUMER + "NeoForgeConfig", "dc6eb1c536846294d6ee8e986a85491f93d4d241b6166ff014f54c6ba259e23c",
            CONSUMER + "NeoForgeConfig$Common", "272b6222ac121285f90272374ff4d9a3f83eac145808f6085d3d1abf3c314c27",
            CONSUMER + "TagConventionLogWarning$LogWarningMode", "9a91688c33d8996c9adeaa2e1c25ad8a994a5dec52329bfbc82d2e10d0717b42");
    private static final String NAME = "neoforge-common.toml";
    private static final String MOD_CONFIG = "net.neoforged.fml.config.ModConfig";
    private static final String LOADED_CONFIG = "net.neoforged.fml.config.LoadedConfig";
    private static final Set<String> MODES = Set.of("SILENCED", "DEV_SHORT", "DEV_VERBOSE", "PROD_SHORT", "PROD_VERBOSE");
    private static final String[] KEYS = {"attributeAdvancedTooltipDebugInfo", "logLegacyTagWarnings",
            "logUntranslatedItemTagWarnings", "maxAdhocChannelLimit", "splitPacketMaxSizeLimitMb"};
    private static final AtomicBoolean STARTED = new AtomicBoolean();
    private static final int MAX_CONFIG = 32768;
    private static final long MAX_CONSUMER = 512L * 1024 * 1024;
    private static final byte[] POISON = {0};
    private static volatile ConfigBridge active;

    private final Descriptor descriptor;
    private final Instrumentation instrumentation;
    private final SelectedConfigBridge selectedConfigs;
    private final Set<String> defined = new HashSet<>();
    private Object selected;
    private boolean consumed;

    private ConfigBridge(Descriptor descriptor, Instrumentation instrumentation, SelectedConfigBridge selectedConfigs) {
        this.descriptor = descriptor;
        this.instrumentation = instrumentation;
        this.selectedConfigs = selectedConfigs;
    }

    public static void start(String options, Instrumentation instrumentation, Path agent) {
        try {
            if (!STARTED.compareAndSet(false, true)) throw failure("DUPLICATE");
            if (ConfigBridge.class.getClassLoader() != null) throw failure("BOOTSTRAP");
            for (Class<?> type : instrumentation.getAllLoadedClasses()) {
                String name = type.getName().replace('.', '/');
                if (TARGET.equals(name) || CONSUMER_CLASSES.containsKey(name)) throw failure("LATE");
            }
            boolean selectedOnly = options != null && options.startsWith("selected64/1:");
            String companion = System.getProperty("blockharbor.selectedConfigs64");
            if (selectedOnly && companion != null) throw failure("DUPLICATE");
            Descriptor descriptor = selectedOnly ? null : readDescriptor(options);
            if (descriptor != null && !agent.equals(descriptor.file().getParent().resolve("config-route.jar"))) throw failure("SOURCE");
            ordinary(agent, false);
            if (descriptor != null) {
                verifyFile(descriptor.loader(), LOADER_SHA, 4L * 1024 * 1024);
                verifyConsumer(descriptor);
            }
            SelectedConfigBridge observer = selectedOnly || companion != null
                    ? SelectedConfigBridge.start(selectedOnly ? options : "selected64/1:" + companion, instrumentation, agent) : null;
            ConfigBridge bridge = new ConfigBridge(descriptor, instrumentation, observer);
            active = bridge;
            instrumentation.addTransformer(bridge, false);
            if (observer != null) observer.beginHeartbeat();
        } catch (Failure error) {
            refuse(error.reason);
        } catch (Throwable error) {
            refuse("BOOTSTRAP");
        }
    }

    @Override
    public byte[] transform(Module module, ClassLoader loader, String name, Class<?> redefined,
                            ProtectionDomain domain, byte[] bytes) {
        if (selectedConfigs != null && selectedConfigs.interested(name)) {
            selectedConfigs.defined(module, loader, name, redefined, domain, bytes);
        }
        if (descriptor == null) {
            if (!TARGET.equals(name) || selectedConfigs == null || !selectedConfigs.usable()) return null;
            try { return SelectedConfigPatcher.rewrite(ClassPatcher.rewrite(bytes)); }
            catch (Throwable ignored) { selectedConfigs.unavailable(); return null; }
        }
        if (!TARGET.equals(name) && !CONSUMER_CLASSES.containsKey(name)) return null;
        try {
            synchronized (this) {
                if (redefined != null || !defined.add(name)) throw failure("DUPLICATE");
            }
            String expected = TARGET.equals(name) ? TARGET_SHA : CONSUMER_CLASSES.get(name);
            if (bytes == null || !sha256(bytes).equals(expected)) throw failure("TARGET");
            Path wanted = TARGET.equals(name) ? descriptor.loader() : descriptor.consumer();
            String moduleName = TARGET.equals(name) ? "fml_loader" : "neoforge";
            if (!sourcePath(module, domain, moduleName).equals(wanted)) throw failure("SOURCE");
            if (TARGET.equals(name)) {
                verifyFile(wanted, LOADER_SHA, 4L * 1024 * 1024);
                access(module, "net.neoforged.fml.config");
                byte[] result = ClassPatcher.rewrite(bytes);
                if (selectedConfigs != null && selectedConfigs.usable()) {
                    try { result = SelectedConfigPatcher.rewrite(result); }
                    catch (Throwable ignored) { selectedConfigs.unavailable(); }
                }
                return result;
            }
            access(module, "net.neoforged.neoforge.common");
            return null;
        } catch (Failure error) {
            return refuse(error.reason);
        } catch (Throwable error) {
            return refuse("TARGET");
        }
    }

    private void access(Module module, String packageName) {
        if (module == null || !module.isNamed()) return;
        Module helper = ConfigBridge.class.getModule();
        instrumentation.redefineModule(module, Set.of(helper), Map.of(packageName, Set.of(helper)),
                Map.of(packageName, Set.of(helper)), Set.of(), Map.of());
    }

    /** Called only at ConfigTracker.openConfig's exact filename resolution. */
    public static Path resolve(Path base, String name, Object config) {
        ConfigBridge bridge = active;
        if (bridge == null) return stopped("BOOTSTRAP");
        try {
            Path selectedPath = SelectedConfigBridge.resolve(base, name, config);
            if (selectedPath != null) return selectedPath;
            if (bridge.descriptor == null) return base.resolve(name);
            if (!bridge.isConsumer(config)) return base.resolve(name);
            synchronized (bridge) {
                Descriptor d = bridge.descriptor;
                if (!NAME.equals(name) || !base.equals(d.instance().resolve("config"))) throw failure("OWNER");
                ordinary(base, true);
                if (bridge.selected != null && bridge.selected != config) throw failure("DUPLICATE");
                bridge.checkSpec(config);
                verifyFile(d.seed(), d.seedSHA(), MAX_CONFIG);
                ordinary(d.working(), false);
                if (Files.isSameFile(d.seed(), d.working())) throw failure("OWNER");
                if (!bridge.consumed && !sha256(read(d.working(), MAX_CONFIG)).equals(d.seedSHA())) throw failure("SEED");
                bridge.selected = config;
                return d.working();
            }
        } catch (Failure error) {
            return stopped(error.reason);
        } catch (Throwable error) {
            return stopped("ROUTE");
        }
    }

    /**
     * Original ModConfig.setConfig still runs, including spec acceptance and
     * Loading/Reloading events. Receipt creation follows actual successful
     * initial acceptance; a later reload never rewrites that historical proof.
     */
    public static void installed(Object config, Object loaded, Function<?, ?> event) {
        ConfigBridge bridge = active;
        if (bridge == null) { refuse("BOOTSTRAP"); return; }
        boolean selected = false;
        try {
            selected = bridge.descriptor != null && bridge.isConsumer(config);
            if (selected && bridge.selected != config) throw failure("ROUTE");
            Class<?> type = config.getClass();
            if (!MOD_CONFIG.equals(type.getName()) || loaded == null || !LOADED_CONFIG.equals(loaded.getClass().getName())) {
                throw failure("TARGET");
            }
            Method original = type.getDeclaredMethod("setConfig", loaded.getClass(), Function.class);
            original.setAccessible(true);
            try {
                original.invoke(config, loaded, event);
            } catch (InvocationTargetException error) {
                if (selected) throw failure("LOAD");
                Throwable cause = error.getCause();
                if (cause instanceof Error fatal) throw fatal;
                if (cause instanceof RuntimeException runtime) throw runtime;
                ConfigBridge.<RuntimeException>rethrow(cause);
            }
            SelectedConfigBridge.accepted(config, loaded);
            if (!selected) return;
            synchronized (bridge) {
                Descriptor d = bridge.descriptor;
                if (call(config, "getLoadedConfig") != loaded || !d.working().equals(call(config, "getFullPath"))) {
                    throw failure("LOAD");
                }
                ordinary(d.working(), false);
                Class<?> api = Class.forName("net.neoforged.fml.config.IConfigSpec$ILoadedConfig", false, type.getClassLoader());
                Object parsed = api.getMethod("config").invoke(loaded);
                Class<?> view = Class.forName("com.electronwill.nightconfig.core.UnmodifiableConfig", false, type.getClassLoader());
                Object values = view.getMethod("valueMap").invoke(parsed);
                if (!(values instanceof Map<?, ?> map)) throw failure("VALUES");
                byte[] canonical = canonical(map);
                if (!bridge.consumed) {
                    if (!sha256(canonical).equals(d.seedSHA())) throw failure("VALUES");
                    verifyFile(d.seed(), d.seedSHA(), MAX_CONFIG);
                    bridge.writeReceipt();
                    bridge.consumed = true;
                }
            }
        } catch (Failure error) {
            refuse(error.reason);
        } catch (RuntimeException | Error error) {
            if (!selected) throw error;
            refuse("LOAD");
        } catch (Throwable error) {
            if (!selected) ConfigBridge.<RuntimeException>rethrow(error);
            refuse("LOAD");
        }
    }

    @SuppressWarnings("unchecked")
    private static <T extends Throwable> void rethrow(Throwable error) throws T { throw (T) error; }

    private boolean isConsumer(Object config) throws Exception {
        if (config == null || !MOD_CONFIG.equals(config.getClass().getName())) throw failure("TARGET");
        if (!"neoforge".equals(call(config, "getModId")) || !NAME.equals(call(config, "getFileName"))) return false;
        Object type = call(config, "getType");
        return type instanceof Enum<?> enumeration && "COMMON".equals(enumeration.name());
    }

    private void checkSpec(Object config) throws Exception {
        Object spec = call(config, "getSpec");
        if (spec == null || !"net.neoforged.neoforge.common.ModConfigSpec".equals(spec.getClass().getName())) throw failure("CONSUMER");
        ClassLoader loader = spec.getClass().getClassLoader();
        Class<?> owner = Class.forName((CONSUMER + "NeoForgeConfig").replace('/', '.'), false, loader);
        var common = owner.getDeclaredField("commonSpec");
        common.setAccessible(true);
        if (common.get(null) != spec) throw failure("CONSUMER");
        for (String name : CONSUMER_CLASSES.keySet()) {
            Class<?> type = Class.forName(name.replace('/', '.'), false, loader);
            if (!defined.contains(name) || !sourcePath(type.getModule(), type.getProtectionDomain(), "neoforge")
                    .equals(descriptor.consumer())) throw failure("SOURCE");
        }
    }

    private void writeReceipt() throws Exception {
        Descriptor d = descriptor;
        ordinary(d.receipt().getParent(), true);
        String text = "BlockHarborExecutionConfigReceipt/1\npolicy=neoforge-common-initial-v1\nconfig="
                + d.configSHA() + "\nseed=" + d.seedSHA() + "\nconsumer=" + d.consumerSHA() + "\n";
        try (FileChannel channel = FileChannel.open(d.receipt(), StandardOpenOption.CREATE_NEW,
                StandardOpenOption.WRITE, LinkOption.NOFOLLOW_LINKS)) {
            ByteBuffer value = ByteBuffer.wrap(text.getBytes(StandardCharsets.US_ASCII));
            while (value.hasRemaining()) channel.write(value);
            channel.force(true);
        } catch (Exception error) {
            throw failure("RECEIPT");
        }
    }

    public static Descriptor readDescriptor(String options) throws Exception {
        if (options == null || options.length() > MAX_CONFIG) throw failure("CONFIG");
        Path file = path(options, "config64/1:");
        byte[] bytes = read(file, MAX_CONFIG);
        String[] lines = utf8(bytes).split("\n", -1);
        if (lines.length != 10 || !lines[0].equals("BlockHarborExecutionConfigs/1") || !lines[9].isEmpty()) throw failure("CONFIG");
        Path loader = path(lines[1], "loader="), consumer = path(lines[2], "consumerJar=");
        String consumerSHA = hash(lines[3], "consumerSHA=");
        Path instance = path(lines[4], "instance="), seed = path(lines[5], "seed=");
        String seedSHA = hash(lines[6], "seedSHA=");
        Path working = path(lines[7], "working="), receipt = path(lines[8], "receipt=");
        Path agentDir = file.getParent(), inputs = agentDir == null ? null : agentDir.getParent();
        Path lease = inputs == null ? null : inputs.getParent();
        if (lease == null || !file.getFileName().toString().equals("config-route.conf")
                || !agentDir.getFileName().toString().equals("a") || !inputs.getFileName().toString().equals("inputs")
                || !seed.equals(inputs.resolve("q").resolve(NAME))
                || !working.equals(lease.resolve("config-work").resolve(NAME))
                || !receipt.equals(lease.resolve("config-route.receipt"))
                || !libraryPath(loader, inputs) || !libraryPath(consumer, inputs) || loader.equals(consumer)
                || !loader.getFileName().toString().equals("loader-4.0.45.jar")
                || instance.startsWith(lease) || lease.startsWith(instance)) throw failure("OWNER");
        ordinary(instance, true);
        ordinary(instance.resolve("config"), true);
        ordinary(working, false);
        ordinary(receipt.getParent(), true);
        if (Files.exists(receipt, LinkOption.NOFOLLOW_LINKS) || Files.isSameFile(seed, working)) throw failure("OWNER");
        byte[] initial = read(seed, MAX_CONFIG);
        if (!sha256(initial).equals(seedSHA) || !Arrays.equals(initial, canonicalSeed(initial))) throw failure("SEED");
        if (!Arrays.equals(initial, read(working, MAX_CONFIG))) throw failure("SEED");
        return new Descriptor(file, loader, consumer, consumerSHA, instance, seed, seedSHA,
                working, receipt, sha256(bytes));
    }

    private static boolean libraryPath(Path path, Path inputs) {
        if (!path.startsWith(inputs) || !path.getFileName().toString().endsWith(".jar")) return false;
        String first = inputs.relativize(path).getName(0).toString();
        return !Set.of("a", "q", "m", "r").contains(first);
    }

    public static byte[] canonicalSeed(byte[] raw) throws Exception {
        String[] lines = utf8(raw).split("\n", -1);
        if (lines.length != 6 || !lines[5].isEmpty()) throw failure("VALUES");
        Map<String, Object> values = new LinkedHashMap<>();
        for (int i = 0; i < KEYS.length; i++) {
            String prefix = KEYS[i] + " = ";
            if (!lines[i].startsWith(prefix)) throw failure("VALUES");
            String value = lines[i].substring(prefix.length());
            if (i == 0) {
                if (!value.equals("true") && !value.equals("false")) throw failure("VALUES");
                values.put(KEYS[i], Boolean.valueOf(value));
            } else if (i == 1 || i == 2) {
                if (!value.matches("\"[A-Z_]+\"")) throw failure("VALUES");
                values.put(KEYS[i], value.substring(1, value.length() - 1));
            } else {
                if (!value.matches("[1-9][0-9]{0,4}")) throw failure("VALUES");
                values.put(KEYS[i], Long.parseLong(value));
            }
        }
        return canonical(values);
    }

    public static byte[] canonical(Map<?, ?> values) throws Exception {
        if (!values.keySet().equals(Set.of(KEYS))) throw failure("VALUES");
        Object bool = values.get(KEYS[0]);
        if (!(bool instanceof Boolean)) throw failure("VALUES");
        StringBuilder text = new StringBuilder(KEYS[0]).append(" = ").append(bool).append('\n');
        for (int i = 1; i <= 2; i++) {
            Object raw = values.get(KEYS[i]);
            if (!(raw instanceof String value) || !value.matches("[A-Za-z_]+")) throw failure("VALUES");
            String mode = value.toUpperCase(Locale.ROOT);
            if (!MODES.contains(mode)) throw failure("VALUES");
            text.append(KEYS[i]).append(" = \"").append(mode).append("\"\n");
        }
        for (int i = 3; i < 5; i++) {
            Object raw = values.get(KEYS[i]);
            if (!(raw instanceof Integer || raw instanceof Long || raw instanceof Short || raw instanceof Byte)) throw failure("VALUES");
            long value = ((Number) raw).longValue();
            if (value < (i == 3 ? 1024 : 1) || value > (i == 3 ? 16384 : 2048)) throw failure("VALUES");
            text.append(KEYS[i]).append(" = ").append(value).append('\n');
        }
        return text.toString().getBytes(StandardCharsets.US_ASCII);
    }

    private static Object call(Object target, String name) throws Exception { return target.getClass().getMethod(name).invoke(target); }

    private static void verifyConsumer(Descriptor descriptor) throws Exception {
        verifyFile(descriptor.consumer(), descriptor.consumerSHA(), MAX_CONSUMER);
        try (ZipFile archive = new ZipFile(descriptor.consumer().toFile())) {
            for (Map.Entry<String, String> expected : CONSUMER_CLASSES.entrySet()) {
                var entry = archive.getEntry(expected.getKey() + ".class");
                if (entry == null || entry.getSize() <= 0 || entry.getSize() > 256 * 1024) throw failure("CONSUMER");
                byte[] bytes;
                try (InputStream input = archive.getInputStream(entry)) { bytes = input.readNBytes(256 * 1024 + 1); }
                if (bytes.length != entry.getSize() || !sha256(bytes).equals(expected.getValue())) throw failure("CONSUMER");
            }
        }
    }

    private static Path sourcePath(Module module, ProtectionDomain domain, String moduleName) throws Exception {
        CodeSource source = domain == null ? null : domain.getCodeSource();
        if (source == null || source.getLocation() == null) throw failure("SOURCE");
        URI uri = source.getLocation().toURI();
        Path path;
        if ("file".equals(uri.getScheme())) {
            if (module != null && module.isNamed() && !moduleName.equals(module.getName())) throw failure("SOURCE");
            path = Path.of(uri);
        } else if ("union".equals(uri.getScheme())) {
            if (module == null || !moduleName.equals(module.getName())) throw failure("SOURCE");
            Path union = Path.of(uri);
            FileSystem filesystem = union.getFileSystem();
            Class<?> type = filesystem.getClass();
            if (!type.getName().equals("cpw.mods.niofs.union.UnionFileSystem")
                    || !"cpw.mods.securejarhandler".equals(type.getModule().getName())
                    || !filesystem.provider().getClass().getName().equals("cpw.mods.niofs.union.UnionFileSystemProvider")
                    || filesystem.provider().getClass().getModule() != type.getModule()
                    || !union.getClass().getName().equals("cpw.mods.niofs.union.UnionPath")
                    || union.getClass().getModule() != type.getModule()) throw failure("SOURCE");
            Object primary = type.getMethod("getPrimaryPath").invoke(filesystem);
            if (!(primary instanceof Path)) throw failure("SOURCE");
            path = (Path) primary;
        } else throw failure("SOURCE");
        Path canonical = path.toRealPath();
        ordinary(canonical, false);
        return canonical;
    }

    private static void verifyFile(Path path, String expected, long maximum) throws Exception {
        try (GuardedRead guarded = GuardedRead.open(path)) {
            BasicFileAttributes before = guarded.before();
            if (before.size() <= 0 || before.size() > maximum) throw failure("SOURCE");
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            long count = 0;
            InputStream input = guarded.input();
            byte[] buffer = new byte[16384];
            int length;
            while ((length = input.read(buffer)) >= 0) {
                count += length;
                if (count > maximum) throw failure("SOURCE");
                digest.update(buffer, 0, length);
            }
            guarded.verifyUnchanged();
            if (count != before.size() || !HexFormat.of().formatHex(digest.digest()).equals(expected)) throw failure("SOURCE");
        }
    }

    static byte[] read(Path path, int maximum) throws Exception {
        try (GuardedRead guarded = GuardedRead.open(path)) {
            BasicFileAttributes before = guarded.before();
            if (before.size() <= 0 || before.size() > maximum) throw failure("CONFIG");
            byte[] bytes = guarded.input().readNBytes(maximum + 1);
            guarded.verifyUnchanged();
            if (bytes.length != before.size()) throw failure("CONFIG");
            return bytes;
        }
    }

    static BasicFileAttributes ordinary(Path path, boolean directory) throws Exception {
        Path current = path.getRoot();
        if (current == null || path.getFileSystem() != FileSystems.getDefault() || !path.normalize().equals(path)) throw failure("OWNER");
        BasicFileAttributes result = null;
        for (Path component : path) {
            current = current.resolve(component);
            result = Files.readAttributes(current, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS);
            boolean last = current.equals(path);
            if (result.isSymbolicLink() || result.isOther() || (last && !directory ? !result.isRegularFile() : !result.isDirectory())
                    || !current.toRealPath().equals(current.toRealPath(LinkOption.NOFOLLOW_LINKS))) throw failure("OWNER");
        }
        if (result == null || !path.toRealPath().equals(path)) throw failure("OWNER");
        return result;
    }

    static Path path(String line, String prefix) throws Exception {
        if (!line.startsWith(prefix)) throw failure("CONFIG");
        String encoded = line.substring(prefix.length());
        byte[] bytes;
        try { bytes = Base64.getDecoder().decode(encoded); } catch (IllegalArgumentException error) { throw failure("CONFIG"); }
        if (!Base64.getEncoder().encodeToString(bytes).equals(encoded)) throw failure("CONFIG");
        String raw = utf8(bytes);
        if (raw.isEmpty() || raw.codePoints().anyMatch(value -> value < 32 || value == 127)) throw failure("CONFIG");
        Path path = Path.of(raw);
        if (!path.isAbsolute() || !path.normalize().equals(path) || !path.toString().equals(raw)
                || path.getFileSystem() != FileSystems.getDefault()) throw failure("CONFIG");
        return path;
    }

    private static String hash(String line, String prefix) throws Exception {
        if (!line.startsWith(prefix) || !line.substring(prefix.length()).matches("[0-9a-f]{64}")) throw failure("CONFIG");
        return line.substring(prefix.length());
    }

    static String utf8(byte[] bytes) throws Exception {
        return StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(bytes)).toString();
    }

    public static String sha256(byte[] bytes) throws Exception {
        return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
    }

    private static Path stopped(String reason) { refuse(reason); throw new IllegalStateException("Config route refused"); }
    private static byte[] refuse(String reason) {
        try { System.err.println("BlockHarbor config route refused (" + reason + ")."); } catch (Throwable ignored) { }
        try { Runtime.getRuntime().halt(86); } catch (Throwable ignored) { }
        return POISON;
    }
    private static Failure failure(String reason) { return new Failure(reason); }
    private static final class Failure extends Exception {
        private static final long serialVersionUID = 1L;
        final String reason;
        Failure(String reason) { super(reason, null, false, false); this.reason = reason; }
    }
    public record Descriptor(Path file, Path loader, Path consumer, String consumerSHA, Path instance,
                             Path seed, String seedSHA, Path working, Path receipt, String configSHA) { }
}
