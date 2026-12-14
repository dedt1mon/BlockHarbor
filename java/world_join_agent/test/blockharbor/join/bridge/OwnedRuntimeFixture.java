package blockharbor.join.bridge;

/** Exercises the wrapper operand/return types under JVM verification. */
public final class OwnedRuntimeFixture {
    public int opens, sends;
    public OwnedRuntimeFixture() { }
    private void handleOpen(long peer, link.e4steam.steam.SteamBridgeRegistry.Key key, byte[] token) { opens++; }
    boolean sendOpen(link.e4steam.steam.SteamConnectionBridge bridge, byte[] token) { sends++; return true; }
    public void dispatch(long peer, link.e4steam.steam.SteamBridgeRegistry.Key key, byte[] token) { handleOpen(peer, key, token); }
}
