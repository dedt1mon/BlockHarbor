package blockharbor.execution.world.bridge;

import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Ordered manager input occurrences, not resource winners or complete composition. */
public record SelectedInputs(String status, List<Integer> indices) {
    public static final int MAX_PACKS = 128, MAX_SELECTED = 32;
    public static final SelectedInputs UNAVAILABLE = new SelectedInputs("unavailable", null);

    public SelectedInputs {
        if (indices != null) indices = List.copyOf(indices);
    }

    public static boolean valid(SelectedInputs value) {
        if (value == null) return false;
        if ("unavailable".equals(value.status())) return value.indices() == null;
        if (!"observed".equals(value.status()) || value.indices() == null || value.indices().size() > MAX_PACKS) return false;
        for (Object item : value.indices()) if (!(item instanceof Integer index) || index < -1 || index >= MAX_SELECTED) return false;
        return true;
    }

    public Map<String, Object> diagnostic() {
        Map<String, Object> value = new LinkedHashMap<>();
        value.put("status", status); value.put("indices", indices);
        return Collections.unmodifiableMap(value);
    }
}
