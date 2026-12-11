package blockharbor.execution.world.bridge;

import java.util.Map;
import java.util.Set;

/** A bounded reference to one immutable effective SERVER_DATA catalog. */
public record EffectiveResources(String status, String digest, Integer resourceCount, Integer stackCount,
                                 Integer providerCount, Integer unknownProviders) {
    public static final String FORMAT = "BlockHarborEffectiveResources/2";
    public static final String POLICY = "minecraft-1.21.1-neoforge-21.1.267-server-data-v1";
    public static final int MAX_PROVIDERS = 256, MAX_RESOURCES = 32768, MAX_STACKS = 131072;
    public static final int MAX_BLOBS = 65536, MAX_CONTAINER_BYTES = 8 * 1024 * 1024;
    public static final int MAX_RESOURCE_BYTES = 8 * 1024 * 1024, MAX_CATALOG_BYTES = 16 * 1024 * 1024;
    public static final long MAX_CONTENT_BYTES = 256L * 1024 * 1024;
    public static final EffectiveResources UNAVAILABLE = new EffectiveResources("unavailable", null, null, null, null, null);

    public static boolean valid(EffectiveResources value) {
        if (value == null || value.status == null || !Set.of("observed", "partial", "unavailable").contains(value.status)) return false;
        if (value.status.equals("unavailable")) return value.equals(UNAVAILABLE);
        return value.digest != null && value.digest.matches("[0-9a-f]{64}")
                && bounded(value.resourceCount, MAX_RESOURCES) && bounded(value.stackCount, MAX_STACKS)
                && bounded(value.providerCount, MAX_PROVIDERS) && bounded(value.unknownProviders, MAX_PROVIDERS)
                && value.unknownProviders <= value.providerCount
                && (value.status.equals("observed") == (value.unknownProviders == 0))
                && value.resourceCount <= value.stackCount
                && (value.resourceCount == 0 || value.providerCount > 0);
    }
    private static boolean bounded(Integer value, int maximum) { return value != null && value >= 0 && value <= maximum; }
    Map<String, Object> diagnostic() {
        Map<String, Object> result = new java.util.LinkedHashMap<>();
        result.put("status", status); result.put("digest", digest); result.put("resourceCount", resourceCount);
        result.put("stackCount", stackCount); result.put("providerCount", providerCount); result.put("unknownProviders", unknownProviders);
        return java.util.Collections.unmodifiableMap(result);
    }
}
