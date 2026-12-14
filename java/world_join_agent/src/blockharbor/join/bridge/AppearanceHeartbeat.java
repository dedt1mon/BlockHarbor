package blockharbor.join.bridge;

/** A stopped launcher cannot keep remote textures alive through a durable last command. */
final class AppearanceHeartbeat {
    static final long FRESH_NS = 5_000_000_000L;
    private long sequence, received;
    synchronized void observe(long value, long now) {
        if (value <= sequence || value < 1) throw new IllegalArgumentException("Replayed appearance heartbeat"); sequence = value; received = now;
    }
    synchronized boolean fresh(long now) { long age = now - received; return sequence > 0 && age >= 0 && age <= FRESH_NS; }
}
