package org.blockharbor.chat;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;

import com.mojang.brigadier.builder.LiteralArgumentBuilder;
import net.minecraft.client.Minecraft;
import net.minecraft.commands.CommandSourceStack;
import net.minecraft.network.chat.ClickEvent;
import net.minecraft.network.chat.Component;
import net.minecraft.network.chat.Style;
import net.neoforged.api.distmarker.Dist;
import net.neoforged.neoforge.client.event.RegisterClientCommandsEvent;
import net.neoforged.neoforge.client.event.ScreenEvent;
import net.minecraft.client.gui.screens.ChatScreen;
import net.neoforged.neoforge.client.event.ClientTickEvent;
import net.neoforged.fml.common.EventBusSubscriber;
import net.neoforged.bus.api.SubscribeEvent;
import net.neoforged.fml.common.Mod;

// Client-only NeoForge 21.1 / 1.21.1. Official runtime names.
// No socket, no server commands, no network channels and no world writes.
@Mod(value="blockharbor_invite", dist=Dist.CLIENT)
@EventBusSubscriber(modid="blockharbor_invite", value=Dist.CLIENT)
public final class NeoInvite {
    private static final String COMMAND = "blockharborinvite";
    private static final String folder = System.getProperty("blockharbor.steam.chat", "");
    private static int ticks;
    private static ClickEvent button;
    private static String shown = "";

    private static String current() {
        if (folder.isEmpty()) return "";
        Minecraft client = Minecraft.getInstance();
        if (client.player == null || !client.hasSingleplayerServer()) return "";
        // The launcher writes the lobby ID only after it verifies the owner's
        // JVM, the LAN port and the Steam lobby. Cap the local read as well.
        Path file = Path.of(folder, "ready");
        if (Files.isRegularFile(file, LinkOption.NOFOLLOW_LINKS)) {
            try (var in = Files.newInputStream(file, LinkOption.NOFOLLOW_LINKS)) {
                String id = new String(in.readNBytes(21), java.nio.charset.StandardCharsets.US_ASCII);
                if (id.matches("[1-9][0-9]{0,19}")) return id;
            } catch (IOException ignored) {}
        }
        return "";
    }

    @SubscribeEvent
    public static void commands(RegisterClientCommandsEvent event) {
        if (folder.isEmpty()) return;
        event.getDispatcher().register(LiteralArgumentBuilder.<CommandSourceStack>literal(COMMAND)
            .executes(context -> request()));
    }

    private static int request() {
        String lobby = current();
        if (lobby.isEmpty() || !lobby.equals(shown)) return 0;
        try {
            Files.createFile(Path.of(folder, "invite." + lobby));
            return 1;
        } catch (IOException ignored) {
            return 0;
        }
    }

    // A RUN_COMMAND click can take the unsigned server packet path. Handle
    // our own chat style locally before vanilla sees it. SUGGEST_COMMAND
    // also provides a safe manual fallback if another UI intercepts clicks.
    @SubscribeEvent
    public static void click(ScreenEvent.MouseButtonPressed.Pre event) {
        if (button == null || event.getButton() != 0 || !(event.getScreen() instanceof ChatScreen)) return;
        var chat = Minecraft.getInstance().gui.getChat();
        var style = chat.getClickedComponentStyleAt(event.getMouseX(), event.getMouseY());
        if (style != null && style.getClickEvent() == button) {
            event.setCanceled(true);
            request();
        }
    }

    @SubscribeEvent
    public static void tick(ClientTickEvent.Post event) {
        if (folder.isEmpty() || ++ticks % 20 != 0) return;
        String lobby = current();
        if (lobby.equals(shown)) return;
        shown = lobby;
        button = null;
        if (lobby.isEmpty()) return;
        button = new ClickEvent(ClickEvent.Action.SUGGEST_COMMAND, "/" + COMMAND);
        var style = Style.EMPTY.withColor(0x7bd8fa).withUnderlined(true)
                .withClickEvent(button);
        Minecraft.getInstance().player.displayClientMessage(
            Component.literal("[Пригласить друга]").setStyle(style), false);
    }
}
