package blockharbor.lan;

import java.io.IOException;
import java.io.InputStream;
import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/** Per-menu view of verified 1.8 worlds. Never edit the native LAN scanner or servers.dat. */
final class LegacyWorlds {
    private final Field scanner, view;
    private final Method snapshot, label, refresh, select;
    private final Constructor<?> row;
    private volatile Listing received;
    private long next;
    private String renderedMenu;
    private Map<Integer,String> rendered = Collections.emptyMap();
    private List<?> physical = Collections.emptyList();

    private static final class Listing {
        final String nonce;
        final long time;
        final Map<Integer,String> rows;
        Listing(String nonce, long time, Map<Integer,String> rows) {
            this.nonce = nonce;
            this.time = time;
            this.rows = rows;
        }
        boolean fresh(String current) {
            long age = System.currentTimeMillis() - time;
            return nonce.equals(current) && age >= -1000 && age < 4000;
        }
    }

    static LegacyWorlds create(Class<?> browser, Class<?> game) {
        // Exact Vanilla selectors only. Missing/changed fields leave the
        // independent accepted-invitation path available.
        String row;
        if (game.getName().equals("bsu") && browser.getName().equals("bzp")) row = "cyq";
        else if (game.getName().equals("ave") && browser.getName().equals("azh")) row = "bpq$a";
        else return null;
        try {
            return new LegacyWorlds(browser, Class.forName(row, false, browser.getClassLoader()));
        } catch (ReflectiveOperationException | RuntimeException | LinkageError ignored) {
            return null;
        }
    }

    LegacyWorlds(Class<?> browser, Class<?> entry) throws ReflectiveOperationException {
        scanner = browser.getDeclaredField("A");
        view = browser.getDeclaredField("h");
        scanner.setAccessible(true);
        view.setAccessible(true);
        snapshot = scanner.getType().getMethod("c");
        refresh = view.getType().getMethod("a", List.class);
        select = browser.getMethod("b", int.class);
        label = entry.getMethod("a");
        row = entry.getConstructor(String.class, String.class);
    }

    // File worker. A remote friend never chooses a local port or an address.
    void read(Path path, String nonce, SecretKeySpec secret) {
        if (!Files.isRegularFile(path, LinkOption.NOFOLLOW_LINKS)) return;
        try {
            byte[] raw = new byte[4608];
            int size = 0;
            try (InputStream stream = Files.newInputStream(path, LinkOption.NOFOLLOW_LINKS)) {
                while (size < raw.length) {
                    int n = stream.read(raw, size, raw.length - size);
                    if (n < 0) break;
                    size += n;
                }
            }
            if (size == raw.length || size <= 65 || raw[size - 65] != '\n') return;
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(secret);
            mac.update(raw, 0, size - 65);
            byte[] expected = LanSession.hex(mac.doFinal()).getBytes(StandardCharsets.US_ASCII);
            if (!MessageDigest.isEqual(expected, Arrays.copyOfRange(raw, size - 64, size))) return;
            String[] lines = new String(raw, 0, size - 65, StandardCharsets.UTF_8).split("\\n");
            String start = "BH18 " + nonce + " ";
            if (lines.length > 17 || !lines[0].startsWith(start) || lines[0].length() != start.length() + 13) return;
            Map<Integer,String> rows = new LinkedHashMap<>();
            for (int i = 1; i < lines.length; i++) {
                int sep = lines[i].indexOf(' ');
                if (sep < 4 || sep > 5) return;
                int port = Integer.parseInt(lines[i].substring(0, sep));
                String title = lines[i].substring(sep + 1);
                if (port < 1024 || port > 65535 || title.isEmpty() || !clean(title).equals(title)
                        || rows.put(port, title) != null) return;
            }
            Listing list = new Listing(nonce, Long.parseLong(lines[0].substring(start.length())), rows);
            if (list.fresh(nonce)) received = list;
        } catch (IOException | GeneralSecurityException | RuntimeException ignored) {
            // Expire the old view even if the launcher has stopped.
        }
    }

    private static String clean(String text) {
        StringBuilder out = new StringBuilder();
        int n = 0;
        for (int i = 0; i < text.length() && n < 64; n++) {
            int c = text.codePointAt(i);
            i += Character.charCount(c);
            out.appendCodePoint(Character.isLetterOrDigit(c) || c == '.' || c == '_' || c == '-' ? c : ' ');
        }
        return out.toString().trim().replaceAll(" +", " ");
    }

    // Client thread. Never replace a matching native LAN world with a Steam
    // tunnel. Rebuild only the visible widget, clearing stale row selection.
    void tick(Object screen, String nonce) {
        if (!nonce.equals(renderedMenu)) {
            renderedMenu = nonce;
            rendered = Collections.emptyMap();
            physical = Collections.emptyList();
            next = 0;
        }
        long now = System.nanoTime();
        if (next != 0 && now - next < 0) return;
        next = now + 200_000_000L;
        Listing list = received;
        Map<Integer,String> rows = list != null && list.fresh(nonce) ? list.rows : Collections.emptyMap();
        if (rows.isEmpty() && rendered.isEmpty()) return;
        try {
            Object source = scanner.get(screen), widget = view.get(screen);
            if (source == null || widget == null) return;
            List<Object> local;
            synchronized (source) {
                local = new ArrayList<>((List<?>) snapshot.invoke(source));
            }
            if (rendered.equals(rows) && physical.equals(local)) return;
            List<Object> all = new ArrayList<>(local);
            Set<String> titles = new HashSet<>();
            for (Object entry : local) titles.add(clean((String) label.invoke(entry)));
            for (Map.Entry<Integer,String> item : rows.entrySet()) {
                if (!titles.contains(item.getValue()))
                    all.add(row.newInstance(item.getValue(), "127.0.0.1:" + item.getKey()));
            }
            if (!rendered.isEmpty()) select.invoke(screen, -1);
            refresh.invoke(widget, all);
            physical = local;
            rendered = rows;
        } catch (ReflectiveOperationException | RuntimeException | LinkageError ignored) {
            // A skin or menu plugin must not stop chat and invitation hooks.
        }
    }
}
