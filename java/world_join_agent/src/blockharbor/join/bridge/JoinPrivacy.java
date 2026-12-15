package blockharbor.join.bridge;

import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** Redacts only registered private M4 aliases at the two normal connection log sinks. */
public final class JoinPrivacy {
    static final String DISPLAY = "blockharbor.invalid";
    private static final Set<String> TOKENS = new HashSet<>();
    private JoinPrivacy() { }
    static synchronized void remember(Commands.Command command) {
        if (TOKENS.size() >= 1024 && !TOKENS.contains(command.alias())) throw new IllegalStateException("Private join bound");
        TOKENS.add(command.alias());
    }
    static synchronized String redact(String value) {
        if (value == null) return null;
        String result = value;
        for (String token : TOKENS) {
            // The legacy endpoint is deliberately used by this adapter. Both
            // its full spelling and a nested exception's bare token are private.
            result = result.replaceAll("e4steam-[0-9]{17,20}-" + token + "\\.steam", DISPLAY);
            result = result.replace(token, "[private-world]");
        }
        return result;
    }
    @FunctionalInterface interface Invite { void run() throws Exception; }
    static void displayThen(Map<Object, Object> map, String endpoint, Invite invite) throws Exception {
        if (map.getClass() != java.util.LinkedHashMap.class || endpoint == null || map.size() > 64) throw new IllegalStateException("Pinned display cache unavailable");
        if (!map.containsKey(endpoint) && map.size() >= 64) map.remove(map.keySet().iterator().next());
        map.put(endpoint, DISPLAY);
        if (!DISPLAY.equals(map.get(endpoint))) throw new IllegalStateException("Private display unavailable");
        invite.run();
    }
    public static void info(Object logger, String message, Object host, Object port) {
        try {
            Object safeHost = host instanceof String value ? redact(value) : host;
            log(logger, "info", new Class<?>[]{String.class, Object.class, Object.class}, redact(message), safeHost, port);
        } catch (Throwable ignored) { /* A logging failure must never print the original arguments. */ }
    }
    public static void error(Object logger, String message, Throwable failure) {
        try { log(logger, "error", new Class<?>[]{String.class, Throwable.class}, redact(message), safe(failure)); }
        catch (Throwable ignored) { /* No fallback can re-expose the original Throwable. */ }
    }
    public static String message(Throwable failure) {
        try { return failure == null ? null : redact(failure.getMessage()); }
        catch (Throwable ignored) { return "Private world connection failed"; }
    }
    static Throwable safe(Throwable failure) {
        if (failure == null) return null;
        try {
            List<Throwable> queue = new ArrayList<>(); Set<Throwable> seen = java.util.Collections.newSetFromMap(new java.util.IdentityHashMap<>());
            queue.add(failure); boolean secret = false;
            for (int i = 0; i < queue.size(); i++) {
                if (i >= 32) { secret = true; break; }
                Throwable value = queue.get(i); if (!seen.add(value)) continue;
                String raw = value.getMessage();
                if (!java.util.Objects.equals(raw, redact(raw))) { secret = true; break; }
                if (value.getCause() != null) queue.add(value.getCause());
                for (Throwable extra : value.getSuppressed()) queue.add(extra);
            }
            if (!secret) return failure;
        } catch (Throwable ignored) { }
        // Keep useful caller locations without copying messages, causes or
        // suppressed exceptions into another persistent logging route.
        RuntimeException redacted = new RuntimeException("Private world connection failed");
        try { redacted.setStackTrace(failure.getStackTrace()); } catch (Throwable ignored) { redacted.setStackTrace(new StackTraceElement[0]); }
        return redacted;
    }
    private static void log(Object logger, String name, Class<?>[] parameters, Object... values) throws Exception {
        if (logger == null) return;
        Class<?> api = Class.forName("org.slf4j.Logger", false, logger.getClass().getClassLoader());
        if (!api.isInterface() || !api.isInstance(logger)) return;
        Method method = api.getMethod(name, parameters); method.invoke(logger, values);
    }
}
