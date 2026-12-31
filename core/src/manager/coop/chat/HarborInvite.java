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
import net.minecraftforge.api.distmarker.Dist;
import net.minecraftforge.client.event.RegisterClientCommandsEvent;
import net.minecraftforge.client.event.ScreenEvent;
import net.minecraft.client.gui.screens.ChatScreen;
import net.minecraftforge.event.TickEvent;
import net.minecraftforge.eventbus.api.SubscribeEvent;
import net.minecraftforge.fml.common.Mod;

// Client-only Forge 47 / 1.20.1. Production SRG names, verified against MCP.
// No socket, no server commands, no network channels and no world writes.
@Mod("blockharbor_invite")
@Mod.EventBusSubscriber(modid="blockharbor_invite", value=Dist.CLIENT)
public final class HarborInvite {
    private static final String COMMAND = "blockharborinvite";
    private static final String folder = System.getProperty("blockharbor.steam.chat", "");
    private static int ticks;
    private static ClickEvent button;
    private static String shown = "";

    private static String current() {
        if (folder.isEmpty()) return "";
        Minecraft client = Minecraft.m_91087_();
        if (client.f_91074_ == null || !client.m_91090_()) return "";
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
        var chat = Minecraft.m_91087_().f_91065_.m_93076_();
        var style = chat.m_93800_(event.getMouseX(), event.getMouseY());
        if (style != null && style.m_131182_() == button) {
            event.setCanceled(true);
            request();
        }
    }

    @SubscribeEvent
    public static void tick(TickEvent.ClientTickEvent event) {
        if (folder.isEmpty() || event.phase != TickEvent.Phase.END || ++ticks % 20 != 0) return;
        String lobby = current();
        if (lobby.equals(shown)) return;
        shown = lobby;
        button = null;
        if (lobby.isEmpty()) return;
        button = new ClickEvent(ClickEvent.Action.SUGGEST_COMMAND, "/" + COMMAND);
        var style = Style.f_131099_.m_178520_(0x7bd8fa).m_131162_(true)
                .m_131142_(button);
        Minecraft.m_91087_().f_91074_.m_5661_(
            Component.m_237113_("[Пригласить друга]").m_6270_(style), false);
    }
}
