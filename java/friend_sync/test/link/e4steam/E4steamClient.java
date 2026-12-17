package link.e4steam;

import link.e4steam.steam.SteamSession;

public final class E4steamClient {
    public static volatile SteamSession session;
    public static int invitations;
    public static void acceptDirectSteamInvite(String target, String name) {
        if (!"Steam".equals(name) || !target.equals(link.e4steam.steam.SteamAddress.TEST)) throw new AssertionError();
        invitations++;
    }
}
