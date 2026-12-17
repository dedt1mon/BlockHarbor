package link.e4steam.steam;

import java.net.InetSocketAddress;

public final class SteamClientBridge {
    public static int calls;
    public static InetSocketAddress open(SteamAddress address) {
        calls++;
        return new InetSocketAddress("127.0.0.1", 12345);
    }
}
