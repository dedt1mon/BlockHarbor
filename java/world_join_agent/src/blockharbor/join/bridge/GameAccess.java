package blockharbor.join.bridge;

import java.lang.instrument.Instrumentation;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.net.InetSocketAddress;
import java.net.SocketAddress;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.Predicate;

/** Actual game objects from the M1 producer; server membership is read on its own thread. */
final class GameAccess {
    private final Class<?> minecraft, integrated, connection, player, listener, playerList;
    private final Method singleton, currentServer, serverPort, execute, serverThread, players, playerListMethod, remote, connected, memory;
    private final Field playerConnection, networkConnection, level;
    private final Method uuid, username;
    GameAccess(ClassLoader loader, Predicate<Class<?>> trusted, Instrumentation instrumentation) throws Exception {
        minecraft = type(loader, trusted, "net.minecraft.client.Minecraft");
        integrated = type(loader, trusted, "net.minecraft.client.server.IntegratedServer");
        connection = type(loader, trusted, "net.minecraft.network.Connection");
        player = type(loader, trusted, "net.minecraft.server.level.ServerPlayer");
        listener = type(loader, trusted, "net.minecraft.server.network.ServerGamePacketListenerImpl");
        Class<?> common = type(loader, trusted, "net.minecraft.server.network.ServerCommonPacketListenerImpl");
        playerList = type(loader, trusted, "net.minecraft.server.players.PlayerList");
        Class<?> gamePlayer = type(loader, trusted, "net.minecraft.world.entity.player.Player");
        Module helper = GameAccess.class.getModule(), module = minecraft.getModule();
        Set<Module> target = Set.of(helper); Map<String, Set<Module>> packages = Map.of(
                "net.minecraft.server.level", target, "net.minecraft.server.network", target, "net.minecraft.server.players", target,
                "net.minecraft.server", target, "net.minecraft.util.thread", target, "net.minecraft.world.entity", target, "net.minecraft.world.entity.player", target);
        instrumentation.redefineModule(module, target, packages, packages, Set.of(), Map.of());
        singleton = minecraft.getMethod("getInstance"); currentServer = minecraft.getMethod("getSingleplayerServer"); level = minecraft.getField("level");
        serverPort = integrated.getMethod("getPort"); execute = integrated.getMethod("execute", Runnable.class); serverThread = integrated.getMethod("isSameThread");
        playerListMethod = integrated.getMethod("getPlayerList"); players = playerList.getMethod("getPlayers");
        playerConnection = player.getField("connection"); networkConnection = JoinFiles.field(common, "connection");
        remote = connection.getMethod("getRemoteAddress"); connected = connection.getMethod("isConnected"); memory = connection.getMethod("isMemoryConnection");
        uuid = gamePlayer.getMethod("getUUID"); username = gamePlayer.getMethod("getScoreboardName");
        for (Method m : List.of(singleton, currentServer, serverPort, execute, serverThread, playerListMethod, players, remote, connected, memory)) if (!trusted.test(m.getDeclaringClass())) throw bad();
        for (Field f : List.of(playerConnection, networkConnection, level)) if (!trusted.test(f.getDeclaringClass())) throw bad();
        if (!trusted.test(uuid.getDeclaringClass()) || !trusted.test(username.getDeclaringClass())) throw bad();
        if (playerConnection.getType() != listener || networkConnection.getType() != connection) throw bad();
    }
    boolean current(Object expected) throws Exception { return expected != null && integrated.isInstance(expected) && currentServer.invoke(singleton.invoke(null)) == expected; }
    boolean menu() throws Exception { Object mc = singleton.invoke(null); return currentServer.invoke(mc) == null && level.get(mc) == null; }
    int port(Object server) throws Exception { return (int) serverPort.invoke(server); }
    void execute(Object server, Runnable task) throws Exception { execute.invoke(server, task); }
    InetSocketAddress remote(Object value) throws Exception {
        if (value == null || !connection.isInstance(value) || !Boolean.TRUE.equals(connected.invoke(value)) || Boolean.TRUE.equals(memory.invoke(value))) return null;
        Object result = remote.invoke(value);
        return result instanceof InetSocketAddress a && a.getAddress() != null && a.getAddress().isLoopbackAddress() && a.getPort() > 0 ? a : null;
    }
    boolean player(Object server, Object bridge, RuntimeAccess e4, long peer) throws Exception {
        return gameProfile(server, bridge, e4, peer) != null;
    }
    Map<String, Object> localProfile(Object value) throws Exception {
        if (value == null) return null; Object id = uuid.invoke(value); Object name = username.invoke(value);
        if (!(id instanceof java.util.UUID identity) || !(name instanceof String text) || !text.matches("[A-Za-z0-9_]{1,16}")) throw bad();
        return Map.of("uuid", identity.toString(), "name", text);
    }
    Map<String, Object> gameProfile(Object server, Object bridge, RuntimeAccess e4, long peer) throws Exception {
        if (!current(server) || !Boolean.TRUE.equals(serverThread.invoke(server)) || !e4.live(bridge)) return null;
        Object list = playerListMethod.invoke(server); if (list == null || !playerList.isInstance(list)) throw bad();
        Object raw = players.invoke(list); if (!(raw instanceof List<?> values) || values.size() > 2048) throw bad();
        Map<String, Object> result = null;
        for (Object value : values) {
            if (!player.isInstance(value)) throw bad(); Object packet = playerConnection.get(value); if (packet == null || !listener.isInstance(packet)) continue;
            Object connectionValue = networkConnection.get(packet); InetSocketAddress endpoint = remote(connectionValue);
            if (endpoint != null && endpoint.getPort() == e4.localPort(bridge) && e4.authenticated(endpoint) == peer) {
                if (result != null) throw bad(); result = localProfile(value);
            }
        }
        return result;
    }
    private static Class<?> type(ClassLoader loader, Predicate<Class<?>> trusted, String name) throws Exception { Class<?> c = Class.forName(name, false, loader); if (!trusted.test(c)) throw bad(); return c; }
    private static IllegalStateException bad() { return new IllegalStateException("Actual Minecraft join producer unavailable"); }
}
