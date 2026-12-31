package org.blockharbor.chat;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import net.minecraft.class_310;       // MinecraftClient
import net.minecraft.class_2558;      // ClickEvent
import net.minecraft.class_2561;      // Text
import net.minecraft.class_2583;      // Style

// Runtime intermediary names. No Fabric API, packets or server command.
// This class must remain outside the mixin package.
public final class FabricInvite {
    private static final String folder = System.getProperty("blockharbor.steam.chat", "");
    private static String shown = "";
    private static class_2558 button;
    private static int ticks;

    private static String current() {
        var client = class_310.method_1551();
        if (folder.isEmpty() || client.field_1724 == null || !client.method_1496()) return "";
        Path file = Path.of(folder, "ready");
        if (Files.isRegularFile(file, LinkOption.NOFOLLOW_LINKS)) {
            try (var in = Files.newInputStream(file, LinkOption.NOFOLLOW_LINKS)) {
                String id = new String(in.readNBytes(21), StandardCharsets.US_ASCII);
                if (id.matches("[1-9][0-9]{0,19}")) return id;
            } catch (IOException ignored) {}
        }
        return "";
    }

    public static void tick() {
        if (folder.isEmpty() || ++ticks % 20 != 0) return;
        String lobby = current();
        if (lobby.equals(shown)) return;
        shown = lobby;
        button = null;
        if (lobby.isEmpty()) return;
        // Empty suggestion is inert when another mod intercepts the click.
        button = new class_2558(class_2558.class_2559.field_11745, "");
        var style = class_2583.field_24360.method_36139(0x7bd8fa)
            .method_30938(true).method_10958(button);
        var text = class_2561.method_43470("[Пригласить друга]").method_10862(style);
        class_310.method_1551().field_1724.method_7353(text, false);
    }

    public static boolean click(class_2583 style) {
        // Use object identity. A remote chat component with identical text
        // or style must never be allowed to request an invitation.
        if (style == null || button == null || style.method_10970() != button) return false;
        String lobby = current();
        if (!lobby.isEmpty() && lobby.equals(shown)) {
            try {
                Files.createFile(Path.of(folder, "invite." + lobby));
            } catch (IOException ignored) {}
        }
        return true;
    }
}
