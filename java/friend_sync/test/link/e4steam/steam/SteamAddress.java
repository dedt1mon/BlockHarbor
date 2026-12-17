package link.e4steam.steam;

public final class SteamAddress {
    public static final String TEST = "s-" + Long.toString(76561198000000001L, 36) + "-5.steam";
    public String inviteString() { return TEST; }
}
