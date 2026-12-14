package blockharbor.tcpworld.bridge;

import java.util.UUID;

/** Only a current exact server object and its published port retain an epoch. */
final class WorldState {
    record View(String state, String world, Integer port, long sampled) { }
    private Object server, suppressed;
    private String world;
    private Integer port;
    private View view = new View("waiting-game", null, null, System.nanoTime());

    synchronized void observe(Object current, boolean running, boolean published, int listening, long now) {
        if (current == null) {
            server = suppressed = null; world = null; port = null;
            view = new View("waiting-game", null, null, now);
            return;
        }
        if (current == suppressed || !running) {
            server = null; world = null; port = null;
            view = new View("closed", null, null, now);
            return;
        }
        if (!published || listening < 1 || listening > 65535) {
            server = null; world = null; port = null;
            view = new View("open-lan-required", null, null, now);
            return;
        }
        if (current != server || port == null || port.intValue() != listening) {
            server = current; suppressed = null; port = listening;
            world = UUID.randomUUID().toString().replace("-", "");
        }
        view = new View("ready", world, port, now);
    }

    synchronized void depart(long now) {
        if (server != null) suppressed = server;
        server = null; world = null; port = null;
        view = new View("closed", null, null, now);
    }

    synchronized void nonlocal(String observed, long now) {
        if (!observed.equals("menu") && !observed.equals("remote") && !observed.equals("waiting-game")) throw new IllegalArgumentException();
        server = suppressed = null; world = null; port = null;
        view = new View(observed, null, null, now);
    }

    synchronized void unavailable(long now) {
        server = null; world = null; port = null;
        view = new View("adapter-unavailable", null, null, now);
    }

    synchronized View snapshot(long now) {
        if (now - view.sampled() > 4_000_000_000L) {
            // A stalled render thread cannot issue fresh authority forever.
            server = null; world = null; port = null;
            view = new View("closed", null, null, now);
        }
        return view;
    }
}
