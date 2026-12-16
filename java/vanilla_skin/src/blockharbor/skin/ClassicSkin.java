package blockharbor.skin;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.Proxy;
import java.net.URL;
import java.net.URLConnection;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.util.UUID;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/** Only the pinned 1.0–1.7.5 image thread asks for obsolete per-name URLs. */
public final class ClassicSkin extends HttpURLConnection {
    private static final Pattern REQUEST = Pattern.compile(
            "http://(?:s3\\.amazonaws\\.com|skins\\.minecraft\\.net)/MinecraftSkins/([A-Za-z0-9_]{3,16})\\.png");
    private final byte[] image;

    private ClassicSkin(URL url, byte[] image) {
        super(url);
        this.image = image;
    }

    public static URLConnection skin(URL url) throws IOException {
        return skin(url, null);
    }

    public static URLConnection skin(URL url, Proxy proxy) throws IOException {
        Matcher request = REQUEST.matcher(url.toExternalForm());
        if (request.matches()) {
            UUID id = UUID.nameUUIDFromBytes(("OfflinePlayer:" + request.group(1)).getBytes(StandardCharsets.UTF_8));
            String digest = SkinAgent.localDigest(id);
            if (digest != null) {
                try {
                    Path source = SkinAgent.localPNG(id);
                    if (Files.isRegularFile(source, LinkOption.NOFOLLOW_LINKS) && Files.size(source) <= 16384) {
                        byte[] pixels = Files.readAllBytes(source);
                        if (digest.equals(SkinAgent.sha256(pixels))) return new ClassicSkin(url, pixels);
                    }
                } catch (Exception ignored) {
                    // Preserve the client's own handler if the local copy vanished.
                }
            }
        }
        return proxy != null ? url.openConnection(proxy) : url.openConnection();
    }

    @Override public void connect() { connected = true; }
    @Override public void disconnect() { connected = false; }
    @Override public boolean usingProxy() { return false; }
    @Override public int getResponseCode() { return HTTP_OK; }
    @Override public int getContentLength() { return image.length; }
    @Override public String getContentType() { return "image/png"; }
    @Override public InputStream getInputStream() { return new ByteArrayInputStream(image); }
}
