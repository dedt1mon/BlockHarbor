package link.e4steam.steam;

public final class SteamSession {
    public enum State { STARTING, STARTED, STOPPING }
    public volatile State state = State.STARTING;
    public SteamAddress address() { return new SteamAddress(); }
}
