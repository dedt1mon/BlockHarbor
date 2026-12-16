package blockharbor.tcpworld.bridge;

/** One ordering point for regular frames, synchronous departures and failure. */
final class WorldPublisher {
    interface Sink {
        void publish(WorldState.View view, long sequence) throws Exception;
        void invalidate();
    }
    private final WorldState state;
    private final Sink sink;
    private long sequence, sampled = Long.MIN_VALUE;
    private boolean failed;

    WorldPublisher(WorldState state, Sink sink) { this.state = state; this.sink = sink; }

    synchronized void publish() throws Exception {
        if (failed) return;
        // Capture INSIDE the serialization boundary. A delayed writer may not
        // retain an earlier READY snapshot across a synchronous departure.
        WorldState.View view = state.snapshot(System.nanoTime());
        if (sampled == view.sampled()) return;
        try {
            if (sequence >= 9_007_199_254_740_991L) throw new IllegalStateException("World publication sequence exhausted");
            sink.publish(view, ++sequence); sampled = view.sampled();
        } catch (Exception | Error failure) {
            invalidate();
            throw failure;
        }
    }

    synchronized void depart() throws Exception {
        state.depart(System.nanoTime());
        publish();
    }

    synchronized void invalidate() {
        failed = true;
        state.unavailable(System.nanoTime());
        sink.invalidate();
    }
}
