package blockharbor.join.bridge;

import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.net.SocketAddress;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Predicate;

/** Reflection over the one unchanged, pinned e4steam producer. No transport or identity substitute. */
final class RuntimeAccess {
    final Class<?> runtimeType, clientType, bridgeType, keyType;
    private final Class<?> namedType;
    final Object runtime;
    private final Method originalOpen, originalSend, steamId, address, token, port, accessMode;
    private final Method remote, localPort, hostSide, hostedBy, closed, close, get, keyPeer, keyId, reset, invite, authenticated;
    private final Field session, state, registry, started, peerReady, status, display;
    RuntimeAccess(ClassLoader loader, Predicate<Class<?>> trusted) throws Exception {
        runtimeType = type(loader, trusted, "link.e4steam.steam.SteamRuntime");
        clientType = type(loader, trusted, "link.e4steam.E4steamClient");
        bridgeType = type(loader, trusted, "link.e4steam.steam.SteamConnectionBridge");
        keyType = type(loader, trusted, "link.e4steam.steam.SteamBridgeRegistry$Key");
        Class<?> sessionType = type(loader, trusted, "link.e4steam.steam.SteamSession");
        Class<?> registryType = type(loader, trusted, "link.e4steam.steam.SteamBridgeRegistry");
        Class<?> addressType = type(loader, trusted, "link.e4steam.steam.SteamAddress");
        namedType = type(loader, trusted, "link.e4steam.steam.SteamNamedAddress");
        display = JoinFiles.field(namedType, "DISPLAY");
        runtime = runtimeType.getMethod("get").invoke(null);
        if (runtime == null || runtime.getClass() != runtimeType) throw bad();
        originalOpen = JoinFiles.declared(runtimeType, "blockharbor$original$handleOpen", long.class, keyType, byte[].class);
        originalSend = JoinFiles.declared(runtimeType, "blockharbor$original$sendOpen", bridgeType, byte[].class);
        steamId = runtimeType.getMethod("steamId"); session = clientType.getField("session"); state = sessionType.getField("state");
        address = sessionType.getMethod("address"); token = addressType.getMethod("token"); port = sessionType.getMethod("localPort"); accessMode = sessionType.getMethod("accessMode");
        remote = JoinFiles.declared(bridgeType, "remoteSteamId"); localPort = JoinFiles.declared(bridgeType, "localPort");
        hostSide = JoinFiles.declared(bridgeType, "isHostSide"); hostedBy = JoinFiles.declared(bridgeType, "isHostedBy", Object.class);
        closed = JoinFiles.declared(bridgeType, "isClosed"); close = JoinFiles.declared(bridgeType, "close", boolean.class);
        registry = JoinFiles.field(runtimeType, "bridgeRegistry"); get = JoinFiles.declared(registryType, "get", keyType);
        keyPeer = JoinFiles.declared(keyType, "remoteSteamId"); keyId = JoinFiles.declared(keyType, "connectionId");
        reset = JoinFiles.declared(runtimeType, "sendStandaloneReset", long.class, int.class);
        invite = clientType.getMethod("acceptDirectSteamInvite", String.class, String.class);
        authenticated = runtimeType.getMethod("authenticatedMinecraftPeer", SocketAddress.class);
        started = JoinFiles.field(bridgeType, "started"); peerReady = JoinFiles.field(bridgeType, "peerReady");
        status = JoinFiles.field(runtimeType, "status");
    }
    String steamId() throws Exception {
        if (!"RUNNING".equals(String.valueOf(status.get(runtime)))) return null;
        String value = (String) steamId.invoke(runtime); try { return JoinDescriptor.steamId(value); } catch (IllegalArgumentException ignored) { return null; }
    }
    Object session() throws Exception { return session.get(null); }
    String state(Object s) throws Exception { return String.valueOf(state.get(s)); }
    String accessMode(Object s) throws Exception { return String.valueOf(accessMode.invoke(s)); }
    byte[] token(Object s) throws Exception { Object a = address.invoke(s); return a == null ? null : ((byte[]) token.invoke(a)).clone(); }
    int port(Object s) throws Exception { return (int) port.invoke(s); }
    void originalOpen(Object owner, long peer, Object key, byte[] bytes) throws Exception { originalOpen.invoke(owner, peer, key, bytes); }
    boolean originalSend(Object owner, Object bridge, byte[] bytes) throws Exception { return Boolean.TRUE.equals(originalSend.invoke(owner, bridge, bytes)); }
    boolean key(Object k, long peer) throws Exception { return k != null && k.getClass() == keyType && (long) keyPeer.invoke(k) == peer && (int) keyId.invoke(k) != 0; }
    void reset(long peer, Object key) throws Exception { if (key(key, peer)) reset.invoke(runtime, peer, (int) keyId.invoke(key)); }
    Object bridge(Object key) throws Exception { return get.invoke(registry.get(runtime), key); }
    boolean isBridge(Object value) { return value != null && value.getClass() == bridgeType; }
    long peer(Object value) throws Exception { return (long) remote.invoke(value); }
    int localPort(Object value) throws Exception { return (int) localPort.invoke(value); }
    boolean host(Object value, Object owner) throws Exception { return isBridge(value) && Boolean.TRUE.equals(hostSide.invoke(value)) && Boolean.TRUE.equals(hostedBy.invoke(value, owner)); }
    boolean guest(Object value) throws Exception { return isBridge(value) && Boolean.FALSE.equals(hostSide.invoke(value)); }
    boolean live(Object value) throws Exception { return isBridge(value) && Boolean.FALSE.equals(closed.invoke(value)); }
    boolean transport(Object value) throws Exception { return live(value) && ((AtomicBoolean) started.get(value)).get() && ((AtomicBoolean) peerReady.get(value)).get(); }
    void close(Object value) { try { if (isBridge(value)) close.invoke(value, true); } catch (Throwable ignored) { } }
    long authenticated(SocketAddress remoteAddress) throws Exception { return (long) authenticated.invoke(runtime, remoteAddress); }
    @SuppressWarnings("unchecked")
    void connect(Commands.Command c) throws Exception {
        String endpoint = "e4steam-" + c.peer() + "-" + c.alias() + ".steam";
        JoinPrivacy.remember(c);
        synchronized (namedType) {
            Object raw = display.get(null); if (!(raw instanceof java.util.Map<?, ?>)) throw bad();
            JoinPrivacy.displayThen((java.util.Map<Object, Object>) raw, endpoint, () -> invite.invoke(null, endpoint, "BlockHarbor"));
        }
    }
    private static Class<?> type(ClassLoader loader, Predicate<Class<?>> trusted, String name) throws Exception { Class<?> c = Class.forName(name, false, loader); if (!trusted.test(c)) throw bad(); return c; }
    private static IllegalStateException bad() { return new IllegalStateException("Pinned e4steam producer unavailable"); }
}
