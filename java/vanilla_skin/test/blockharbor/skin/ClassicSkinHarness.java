package blockharbor.skin;

import java.io.InputStream;
import java.net.Proxy;
import java.net.URL;
import java.net.URI;
import java.util.Arrays;
import javax.imageio.ImageIO;

/** Verify exact legacy requests; never initiate a remote connection. */
public final class ClassicSkinHarness {
    public static void main(String[] args) throws Exception {
        for (String host : Arrays.asList("skins.minecraft.net", "s3.amazonaws.com")) {
            URL owner = URI.create("http://" + host + "/MinecraftSkins/LocalSteve.png").toURL();
            var connection = ClassicSkin.skin(owner, Proxy.NO_PROXY);
            if (!(connection instanceof ClassicSkin) || !(ClassicSkin.skin(owner) instanceof ClassicSkin))
                throw new AssertionError();
            connection.setDoInput(true);
            connection.setDoOutput(true);
            connection.connect();
            try (InputStream stream = connection.getInputStream()) {
                var image = ImageIO.read(stream);
                if (image.getWidth() != 64 || image.getHeight() != 32 || image.getRGB(0, 0) != 0xffff0000)
                    throw new AssertionError();
            } finally {
                ((ClassicSkin) connection).disconnect();
            }
            for (String path : Arrays.asList("MinecraftSkins/Other.png", "MinecraftSkins/LocalSteve.png?test=1",
                                             "MinecraftCloaks/LocalSteve.png", "MinecraftSkins/localsteve.png")) {
                if (ClassicSkin.skin(URI.create("http://" + host + "/" + path).toURL()) instanceof ClassicSkin)
                    throw new AssertionError();
            }
        }
        System.out.println("PASS classic only offline self, 64x32");
    }
}
