package blockharbor.tcpworld.bridge;

/** Clearly controlled methods for verifier/order/exception checks, never game evidence. */
public final class FixtureClient {
    public static final class Screen { }
    public int calls;
    public void run(boolean okay) { c(okay); }
    private void c(boolean okay) { calls += 1; if (!okay) throw new IllegalArgumentException("fixture"); }
    public void a(Screen screen, boolean okay) { calls += okay ? 10 : 20; }
    public void c(Screen screen) { calls += 100; }
    public void n() { calls += 1000; }
    public void close() { calls += 10000; }
}
