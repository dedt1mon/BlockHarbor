// Offline harness. Only the working directory is stubbed. Config parsing,
// profile lookup, model selection and path resolution use the real mod JAR.
import com.mojang.authlib.GameProfile;
import customskinloader.CustomSkinLoader;
import customskinloader.utils.HttpTextureUtil;
import java.io.File;
import java.util.UUID;
import javax.imageio.ImageIO;

public final class Check {
    public static void main(String[] args) throws Exception {
        var config = CustomSkinLoader.config;
        if (config.loadlist.size() != 1 || config.enableLocalProfileCache)
            throw new IllegalStateException("unexpected provider list");
        var site = config.loadlist.get(0);
        if (!"CustomSkinAPI".equals(site.type) || !"BlockHarbor/".equals(site.root))
            throw new IllegalStateException("unexpected provider");
        check("HarborFriend", "slim", args[0]);
        check("GuestPlayer", "default", args[1]);
        System.exit(0);
    }

    private static void check(String nick, String model, String hash) throws Exception {
        var player = new GameProfile(UUID.randomUUID(), nick);
        var skin = CustomSkinLoader.loadProfile(player);
        var info = HttpTextureUtil.toHttpTextureInfo(skin.skinUrl);
        var expected = new File("CustomSkinLoader/BlockHarbor/textures", hash + ".png");
        if (!model.equals(skin.model) || (info.url != null && !info.url.isEmpty())
                || !expected.getCanonicalFile().equals(info.cacheFile.getCanonicalFile()))
            throw new IllegalStateException("unexpected texture");
        var png = ImageIO.read(info.cacheFile);
        if (png.getWidth() != 64 || png.getHeight() != 64)
            throw new IllegalStateException("bad dimensions");
        System.out.println("CustomSkinLoader local lookup passed " + nick + " " + model);
    }
}
