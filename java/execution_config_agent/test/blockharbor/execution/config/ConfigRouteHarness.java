package blockharbor.execution.config;

import blockharbor.execution.config.bridge.ClassPatcher;
import blockharbor.execution.config.bridge.ConfigBridge;
import blockharbor.execution.config.bridge.ReadGuardHarness;
import blockharbor.execution.config.bridge.SelectedConfigHarness;
import blockharbor.execution.config.bridge.SelectedConfigPublicationHarness;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.List;

/** Owned deterministic contracts; no FML classes or implementation stubs. */
public final class ConfigRouteHarness {
    private static int checks;
    private ConfigRouteHarness() { }

    public static void main(String[] args) throws Exception {
        Map<String, Object> values = new LinkedHashMap<>();
        values.put("attributeAdvancedTooltipDebugInfo", false);
        values.put("logLegacyTagWarnings", "prod_short");
        values.put("logUntranslatedItemTagWarnings", "DEV_VERBOSE");
        values.put("maxAdhocChannelLimit", 4096L);
        values.put("splitPacketMaxSizeLimitMb", 256);
        byte[] seed = ConfigBridge.canonical(values);
        check(Arrays.equals(seed, ConfigBridge.canonicalSeed(seed)));
        check(new String(seed, StandardCharsets.US_ASCII).contains("\"PROD_SHORT\""));
        for (Object invalid : new Object[] {true, 0, 2049, 1.0, "128"}) {
            Map<String, Object> bad = new LinkedHashMap<>(values);
            bad.put("splitPacketMaxSizeLimitMb", invalid);
            reject(() -> ConfigBridge.canonical(bad));
        }
        Map<String, Object> extra = new LinkedHashMap<>(values);
        extra.put("secret", "private");
        reject(() -> ConfigBridge.canonical(extra));
        reject(() -> ConfigBridge.canonicalSeed((new String(seed, StandardCharsets.US_ASCII) + "\n").getBytes(StandardCharsets.US_ASCII)));
        reject(() -> ClassPatcher.rewrite(new byte[] {0, 1, 2}));

        Path nativeSource = Path.of(args[0]).resolve("config-route.jar").toAbsolutePath();
        Files.write(nativeSource, new byte[] {1});
        String nativeArgument = "-javaagent:" + nativeSource + "=config64/1:YWJj";
        check(ConfigRouteAgent.nativeJar(nativeSource, "config64/1:YWJj", List.of(nativeArgument), true).equals(nativeSource));
        check(ConfigRouteAgent.nativeJar(nativeSource, "unused", List.of(), false).equals(nativeSource));
        reject(() -> ConfigRouteAgent.nativeJar(nativeSource, "wrong", List.of(nativeArgument), true));
        reject(() -> ConfigRouteAgent.nativeJar(nativeSource, "config64/1:YWJj", List.of(nativeArgument, nativeArgument), true));

        Path root = Path.of(args[0]).resolve("Д x 😀").toAbsolutePath();
        Path instance = root.resolve("slot"), lease = root.resolve("run");
        Path file = lease.resolve("inputs/a/config-route.conf");
        Path original = lease.resolve("inputs/q/neoforge-common.toml");
        Path working = lease.resolve("config-work/neoforge-common.toml");
        Files.createDirectories(instance.resolve("config"));
        Files.createDirectories(file.getParent());
        Files.createDirectories(original.getParent());
        Files.createDirectories(working.getParent());
        Files.write(original, seed);
        Files.write(working, seed);
        String sha = ConfigBridge.sha256(seed);
        String text = "BlockHarborExecutionConfigs/1\nloader=" + encode(lease.resolve("inputs/j/loader-4.0.45.jar"))
                + "\nconsumerJar=" + encode(lease.resolve("inputs/j/neoforge-client.jar"))
                + "\nconsumerSHA=" + "0".repeat(64) + "\ninstance=" + encode(instance)
                + "\nseed=" + encode(original) + "\nseedSHA=" + sha + "\nworking=" + encode(working)
                + "\nreceipt=" + encode(lease.resolve("config-route.receipt")) + "\n";
        Files.writeString(file, text, StandardCharsets.US_ASCII);
        String option = "config64/1:" + encode(file);
        check(ConfigBridge.readDescriptor(option).seedSHA().equals(sha));
        check(ConfigBridge.readDescriptor(option).instance().equals(instance));
        reject(() -> ConfigBridge.readDescriptor(file.toString()));
        reject(() -> ConfigBridge.readDescriptor(option + "="));
        Files.writeString(file, text + "\n", StandardCharsets.US_ASCII);
        reject(() -> ConfigBridge.readDescriptor(option));
        Files.writeString(file, text.replace(encode(working), encode(root.resolve("outside.toml"))), StandardCharsets.US_ASCII);
        reject(() -> ConfigBridge.readDescriptor(option));
        Files.writeString(file, text, StandardCharsets.US_ASCII);
        Files.writeString(working, "changed", StandardCharsets.US_ASCII);
        reject(() -> ConfigBridge.readDescriptor(option));
        var guard = ReadGuardHarness.run(Path.of(args[0]).toRealPath());
        checks += guard.checks();
        checks += SelectedConfigHarness.run(Path.of(args[0]).toRealPath());
        var publication = SelectedConfigPublicationHarness.run(Path.of(args[0]).toRealPath());
        checks += publication.checks();
        System.out.println("PASS: " + checks + " owned config-agent contracts; nativeWindowsReadGuard=" + guard.nativeWindowsReadGuard()
                + "; nativeWindowsPublication=" + publication.nativeWindowsPublication());
    }

    private static String encode(Path path) { return Base64.getEncoder().encodeToString(path.toString().getBytes(StandardCharsets.UTF_8)); }
    private static void check(boolean value) { if (!value) throw new AssertionError("Contract failed"); checks++; }
    private static void reject(Throwing action) throws Exception {
        try { action.run(); } catch (Exception expected) { checks++; return; }
        throw new AssertionError("Malformed contract accepted");
    }
    @FunctionalInterface private interface Throwing { void run() throws Exception; }
}
