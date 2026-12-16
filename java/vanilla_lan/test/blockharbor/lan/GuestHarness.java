package blockharbor.lan;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.SecureRandom;
import java.util.Properties;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;

/** Direct join tests for the guest half, independent of any Steam installation. */
public final class GuestHarness {
    public static class Screen {}
    public static final class Browser extends Screen {}
    public static final class LanEntry {
        final String endpoint;
        final boolean lan;
        public LanEntry(String label, String endpoint, boolean lan) {
            this.endpoint = endpoint;
            this.lan = lan;
        }
    }
    public static final class Connecting extends Screen {
        public Connecting(Screen parent, Client client, LanEntry entry) {
            if (client.screen != parent || !entry.lan || !"127.0.0.1:51234".equals(entry.endpoint))
                throw new AssertionError();
            client.currentServer = entry;
            client.connections++;
        }
        public Connecting(Screen parent, Client client, String host, int port) {
            if (client.screen != parent || !"127.0.0.1".equals(host) || port != 51234)
                throw new AssertionError();
            client.connections++;
        }
    }
    public static final class Client {
        public Object level;
        LanEntry currentServer;
        boolean allowed = true;
        Screen screen = new Screen();
        int connections;
        public boolean multiplayer() { return allowed; }
        public void display(Screen current) { screen = current; }
    }

    private final byte[] key = new byte[32];
    private final SecureRandom random = new SecureRandom();
    private final Client client = new Client();
    private final GuestJoin guest;
    private final Path file;

    private final boolean lanEntry;

    GuestHarness(Path file, boolean lanEntry) throws Exception {
        this.lanEntry = lanEntry;
        this.file = file;
        random.nextBytes(key);
        Properties p = new Properties();
        p.setProperty("Screen", Screen.class.getName());
        p.setProperty("Minecraft", Client.class.getName());
        p.setProperty("JoinScreen", Browser.class.getName());
        p.setProperty("ConnectScreen", Connecting.class.getName());
        p.setProperty("levelType", Object.class.getName());
        p.setProperty("levelField", "level");
        p.setProperty("setScreen", "display");
        p.setProperty("allowsMultiplayer", "multiplayer");
        p.setProperty("joinMode", "constructor");
        if (lanEntry) p.setProperty("ServerData", LanEntry.class.getName());
        guest = new GuestJoin(p, Client.class.getClassLoader(), LanSession.hex(key));
    }

    void tick() { guest.tick(client, client.screen, client.screen.getClass() == Screen.class, random); }

    String signed(String nonce, String port, long offset) throws Exception {
        String body = nonce + " " + port + " " + (System.currentTimeMillis() + offset);
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(key, "HmacSHA256"));
        return body + " " + LanSession.hex(mac.doFinal(body.getBytes(StandardCharsets.US_ASCII)));
    }

    void offer(String data) throws Exception {
        Files.write(file, data.getBytes(StandardCharsets.US_ASCII));
        guest.read(file);
    }

    void check() throws Exception {
        tick();
        String first = guest.nonce();
        String correct = signed(first, "51234", 0);
        for (String bad : new String[]{correct.replace(" 51234 ", " 51235 "), correct + "x",
                signed(first, "0", 0), signed(first, "99999", 0), signed(first, "127.0.0.1", 0),
                signed(first, "51234", -10000), signed(first, "51234", 60000),
                signed(LanSession.hex(new byte[16]), "51234", 0)}) {
            offer(bad);
            tick();
            assert client.connections == 0 && first.equals(guest.nonce());
        }
        offer(correct);
        client.screen = new Browser();
        tick();
        assert client.connections == 0 && !first.equals(guest.nonce());
        offer(signed(guest.nonce(), "51234", 0));
        client.allowed = false;
        tick();
        assert guest.nonce() == null && client.connections == 0;
        client.allowed = true;
        tick();
        offer(signed(guest.nonce(), "51234", 0));
        client.level = new Object();
        tick();
        assert guest.nonce() == null && client.connections == 0;
        client.level = null;
        for (Screen screen : new Screen[]{new Screen(), new Browser()}) {
            client.screen = screen;
            client.currentServer = null;
            tick();
            int before = client.connections;
            String packet = signed(guest.nonce(), "51234", 0);
            offer(packet);
            tick();
            assert client.screen instanceof Connecting && client.connections == before + 1;
            assert lanEntry == (client.currentServer != null) : "LAN entry lost";
            client.screen = screen;
            tick();
            offer(packet);
            tick();
            assert client.connections == before + 1;
        }
        assert !Files.exists(file);
    }

    public static void main(String[] args) throws Exception {
        Path file = Files.createTempFile("bh-join-", ".test");
        try {
            new GuestHarness(file, false).check();
            new GuestHarness(file, true).check();
        } finally { Files.deleteIfExists(file); }
        System.out.println("PASS title and browser joins, active world, permissions, bad signatures, expiry, stale menu, replay");
    }
}
