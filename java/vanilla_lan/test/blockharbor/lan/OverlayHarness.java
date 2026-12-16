package blockharbor.lan;

/** Run with assertions enabled. No live Steam account or device is required. */
public final class OverlayHarness {
    private static final class Fixture implements GameOverlay.Driver {
        int expected, state, requests, ticks, cancellations;

        @Override public int update(int a, int b, int c) {
            ++ticks;
            if (a == 0) {
                assert b == 0 && (c == 0 || c == -1);
                if (c == -1) ++cancellations;
            } else {
                assert a == 1 && b == (expected == -1 ? 12 : 16) && c == expected;
                ++requests;
            }
            if (state == -2) throw new UnsatisfiedLinkError();
            return state;
        }
    }

    public static void main(String[] args) {
        Fixture device = new Fixture();
        device.expected = -1;
        GameOverlay overlay = new GameOverlay("1.12+forge", device);
        assert !overlay.tick(false) && device.ticks == 1 && device.requests == 0;
        device.state = 1;
        assert !overlay.tick(true) && device.requests == 1;
        assert !overlay.tick(true) && device.requests == 1;
        device.state = 2;
        assert !overlay.tick(false);
        device.state = 0;
        assert !overlay.tick(false);
        device.expected = 2;
        overlay = new GameOverlay("1.16.2", device);
        device.state = 1;
        assert !overlay.tick(true) && device.requests == 2;
        device.state = -1;
        assert overlay.tick(false);
        assert !overlay.tick(false);
        device.state = -2;
        assert overlay.tick(true);
        assert !overlay.tick(false);
        assert overlay.tick(true);
        assert device.requests == 3;
        device.expected = 0;
        device.state = 2;
        assert !new GameOverlay("1.16.0+fabric", device).tick(true);
        device.state = 1;
        overlay = new GameOverlay("1.16.0", device);
        assert !overlay.tick(true);
        overlay.cancel();
        overlay.cancel();
        device.state = -1;
        assert !overlay.tick(false) && device.cancellations == 1;
        System.out.println("PASS idle, duplicate, active, close, timeout, missing driver and version dispatch");
    }
}
