package blockharbor.lan;

import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.security.MessageDigest;
import java.util.Properties;
import java.util.jar.JarFile;
import java.util.zip.ZipEntry;

/** Local renderer integration only. Never starts a second graphics window. */
final class GameOverlay {
    interface Driver { int update(int major, int minor, int patch); }
    private static final String SDK = "steam_api64.dll";
    private static final String BRIDGE = "blockharbor-steam-overlay.dll";
    private final int major, minor, patch;
    private Driver driver;
    private boolean waiting;

    public static native boolean init();
    public static native int step(int major, int minor, int patch);
    public static native void shutdown();

    GameOverlay(String selector, Driver driver) {
        String[] parts = selector.split("\\+", 2)[0].split("\\.");
        major = Integer.parseInt(parts[0]);
        minor = Integer.parseInt(parts[1]);
        patch = parts.length == 3 ? Integer.parseInt(parts[2]) : -1;
        this.driver = driver;
    }

    static GameOverlay start(Path base, String selector) {
        GameOverlay result = new GameOverlay(selector, null);
        try {
            if (!System.getProperty("os.name", "").startsWith("Windows")
                    || !"480".equals(System.getenv("SteamAppId"))
                    || !"480".equals(System.getenv("SteamGameId"))) return result;
            Path folder = base.resolve("bh-overlay");
            if (!Files.isDirectory(folder, LinkOption.NOFOLLOW_LINKS) || !folder.equals(folder.toRealPath()))
                return result;
            Properties hashes = new Properties();
            try (JarFile own = new JarFile(base.resolve("bh-lan.jar").toFile())) {
                ZipEntry entry = own.getEntry("META-INF/lan-overlay.properties");
                if (entry == null || entry.getSize() > 512) return result;
                try (InputStream in = own.getInputStream(entry)) { hashes.load(in); }
            }
            Path sdk = checked(folder, SDK, hashes);
            Path bridge = checked(folder, BRIDGE, hashes);
            // Pin both modules before loading either one. The game's search
            // path, user mods and current directory cannot select these paths.
            System.load(sdk.toString());
            System.load(bridge.toString());
            if (init()) {
                try {
                    Runtime.getRuntime().addShutdownHook(new Thread(GameOverlay::shutdown, "BlockHarbor-Overlay"));
                    result.driver = GameOverlay::step;
                } catch (RuntimeException | LinkageError ex) {
                    shutdown();
                }
            }
        } catch (Exception | LinkageError ignored) {
            // Let the user elect the manual roster if Steam cannot attach here.
        }
        return result;
    }

    private static Path checked(Path folder, String name, Properties hashes) throws Exception {
        Path file = folder.resolve(name);
        if (!Files.isRegularFile(file, LinkOption.NOFOLLOW_LINKS) || !file.equals(file.toRealPath()))
            throw new IOException("Unexpected overlay path");
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        byte[] buffer = new byte[16384];
        int total = 0;
        try (InputStream in = Files.newInputStream(file, LinkOption.NOFOLLOW_LINKS)) {
            for (int n; (n = in.read(buffer)) >= 0;) {
                total += n;
                if (total > 4 * 1024 * 1024) throw new IOException("Oversized overlay");
                digest.update(buffer, 0, n);
            }
        }
        if (total == 0 || !LanSession.hex(digest.digest()).equals(hashes.getProperty(name)))
            throw new IOException("Invalid overlay bytes");
        return file;
    }

    // Invalidate a delayed activation when the world or its lease changes.
    // An already open Steam overlay belongs to the user and stays untouched.
    void cancel() {
        if (!waiting) return;
        waiting = false;
        try {
            driver.update(0, 0, -1);
        } catch (RuntimeException | LinkageError unavailable) {
            driver = null;
        }
    }

    // The game thread pumps Steam even in menus. Only a new local request or
    // a timeout of that request can offer a manual fallback.
    boolean tick(boolean clicked) {
        if (driver == null) return clicked;
        boolean send = clicked && !waiting;
        int state;
        try {
            state = send ? driver.update(major, minor, patch) : driver.update(0, 0, 0);
        } catch (RuntimeException | LinkageError unavailable) {
            driver = null;
            state = -1;
        }
        boolean failed = state < 0 && (waiting || send);
        waiting = state == 1;
        return failed;
    }
}
