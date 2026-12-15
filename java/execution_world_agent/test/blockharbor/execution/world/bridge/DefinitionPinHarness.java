package blockharbor.execution.world.bridge;

import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.function.BiPredicate;

/** Hash admission policy only; actual official AT bytes are tested by the genuine pipeline. */
public final class DefinitionPinHarness {
    private static int checks;
    private DefinitionPinHarness() { }

    public static int run() {
        checks = 0;
        check(ResourceObservation.ACCESS_TRANSFORMED_PINS.keySet().equals(Set.of(
                ResourcePatcher.SERVER, ResourceObservation.BUNDLE, ResourceObservation.LOOP)),
                "Resource AT alternatives expanded beyond measured targets");
        check(InputOriginObservation.ACCESS_TRANSFORMED_PINS.keySet().equals(Set.of(
                InputOriginObservation.FILE, InputOriginObservation.SHARED)),
                "Input origin AT alternatives expanded beyond measured targets");
        exercise(ResourceObservation.PINS, ResourceObservation.ACCESS_TRANSFORMED_PINS,
                ResourceObservation::acceptsDefinition);
        exercise(InputOriginObservation.PINS, InputOriginObservation.ACCESS_TRANSFORMED_PINS,
                InputOriginObservation::acceptsDefinition);
        for (String digest : InputOriginObservation.ACCESS_TRANSFORMED_PINS.values()) {
            for (String type : ResourceObservation.PINS.keySet()) {
                check(!ResourceObservation.acceptsDefinition(type, digest), "Input AT proof accepted as a resource consumer");
            }
        }
        for (String digest : ResourceObservation.ACCESS_TRANSFORMED_PINS.values()) {
            for (String type : InputOriginObservation.PINS.keySet()) {
                check(!InputOriginObservation.acceptsDefinition(type, digest), "Resource AT proof accepted as a ZIP provider");
            }
        }
        return checks;
    }

    private static void exercise(Map<String, String> original, Map<String, String> transformed,
                                 BiPredicate<String, String> accepts) {
        check(!accepts.test(null, null) && !accepts.test("unknown/Type", "0".repeat(64)),
                "Absent/unknown class authority accepted");
        check(original.keySet().containsAll(transformed.keySet()), "A runtime alternative lacked original archive authority");
        for (Map.Entry<String, String> entry : original.entrySet()) {
            String name = entry.getKey(), digest = entry.getValue();
            check(accepts.test(name, digest), "Reviewed original definition lost compatibility");
            check(!accepts.test(name, null) && !accepts.test(name, digest.toUpperCase(Locale.ROOT)),
                    "Null or noncanonical hash acquired definition authority");
            check(!accepts.test(name + ".class", digest) && !accepts.test("foreign/" + name, digest),
                    "Correct bytes acquired another class identity");
            for (String other : original.keySet()) {
                if (!other.equals(name)) check(!accepts.test(other, digest), "Original hash accepted for another class");
            }
        }
        for (Map.Entry<String, String> entry : transformed.entrySet()) {
            String name = entry.getKey(), digest = entry.getValue();
            check(digest.matches("[0-9a-f]{64}") && !digest.equals(original.get(name)),
                    "AT alternative does not identify a distinct exact definition");
            check(accepts.test(name, digest), "Exact official AT definition rejected");
            String changed = (digest.charAt(0) == '0' ? "1" : "0") + digest.substring(1);
            check(!accepts.test(name, changed) && !accepts.test(name, digest + "0")
                    && !accepts.test(name, digest.substring(1)), "Altered AT bytes were admitted by a partial hash");
            for (String other : original.keySet()) {
                if (!other.equals(name)) check(!accepts.test(other, digest), "AT definition hash accepted for another class");
            }
        }
    }

    private static void check(boolean value, String message) {
        if (!value) throw new AssertionError(message);
        checks++;
    }
}
