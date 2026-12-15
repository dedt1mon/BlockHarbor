package blockharbor.execution.world.bridge;

import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.util.List;
import java.util.function.Predicate;

/** Cached public memory access on the actual Minecraft main thread; no world IO. */
final class WorldAccess {
    private final Class<?> minecraft, title, clientLevel, localPlayer, connectionType, integratedServer;
    private final Method singleton, mainThread, listener, server, playerLevel, connection, memory, connected;
    private final Field level, player, screen, playerListener;

    WorldAccess(ClassLoader loader, Predicate<Class<?>> trusted) throws Exception {
        minecraft = type(loader, trusted, "net.minecraft.client.Minecraft");
        title = type(loader, trusted, "net.minecraft.client.gui.screens.TitleScreen");
        clientLevel = type(loader, trusted, "net.minecraft.client.multiplayer.ClientLevel");
        localPlayer = type(loader, trusted, "net.minecraft.client.player.LocalPlayer");
        connectionType = type(loader, trusted, "net.minecraft.network.Connection");
        integratedServer = type(loader, trusted, "net.minecraft.client.server.IntegratedServer");
        Class<?> packetListener = type(loader, trusted, "net.minecraft.client.multiplayer.ClientPacketListener");
        singleton = minecraft.getMethod("getInstance"); mainThread = minecraft.getMethod("isSameThread");
        listener = minecraft.getMethod("getConnection"); server = minecraft.getMethod("getSingleplayerServer");
        playerLevel = localPlayer.getMethod("level"); connection = packetListener.getMethod("getConnection");
        memory = connectionType.getMethod("isMemoryConnection"); connected = connectionType.getMethod("isConnected");
        level = minecraft.getField("level"); player = minecraft.getField("player"); screen = minecraft.getField("screen");
        playerListener = localPlayer.getField("connection");
        for (Method method : List.of(singleton, mainThread, listener, server, playerLevel, connection, memory, connected)) {
            if (!trusted.test(method.getDeclaringClass())) throw invalid();
        }
        for (Field field : List.of(level, player, screen, playerListener)) {
            if (!trusted.test(field.getDeclaringClass())) throw invalid();
        }
    }

    WorldState.View view() throws Exception {
        Object instance = singleton.invoke(null);
        if (instance == null || !Boolean.TRUE.equals(mainThread.invoke(instance))) return null;
        Object currentLevel = level.get(instance), currentPlayer = player.get(instance), currentScreen = screen.get(instance);
        Object currentListener = listener.invoke(instance), currentServer = server.invoke(instance);
        if (currentLevel != null && !clientLevel.isInstance(currentLevel)
                || currentPlayer != null && !localPlayer.isInstance(currentPlayer)
                || currentServer != null && !integratedServer.isInstance(currentServer)) throw invalid();
        Object currentConnection = currentListener == null ? null : connection.invoke(currentListener);
        if (currentConnection != null && !connectionType.isInstance(currentConnection)) throw invalid();
        Object entityLevel = currentPlayer == null ? null : playerLevel.invoke(currentPlayer);
        Object entityListener = currentPlayer == null ? null : playerListener.get(currentPlayer);
        boolean isLocal = currentServer != null && currentConnection != null
                && Boolean.TRUE.equals(memory.invoke(currentConnection));
        boolean isConnected = currentConnection != null && Boolean.TRUE.equals(connected.invoke(currentConnection));
        return new WorldState.View(currentScreen != null && currentScreen.getClass() == title,
                currentLevel, currentPlayer, entityLevel, currentListener, entityListener,
                currentConnection, currentServer, isLocal, isConnected);
    }

    private static Class<?> type(ClassLoader loader, Predicate<Class<?>> trusted, String name) throws Exception {
        Class<?> type = Class.forName(name, false, loader);
        if (!trusted.test(type)) throw invalid();
        return type;
    }
    private static IllegalStateException invalid() { return new IllegalStateException("World-observer client unavailable"); }
}
