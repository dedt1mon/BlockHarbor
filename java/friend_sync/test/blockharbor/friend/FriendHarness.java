package blockharbor.friend;

import java.io.BufferedReader;
import java.io.File;
import java.io.InputStreamReader;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.net.URLClassLoader;
import java.nio.charset.StandardCharsets;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import link.e4steam.E4steamClient;
import link.e4steam.steam.SteamAddress;
import link.e4steam.steam.SteamClientBridge;
import link.e4steam.steam.SteamResolverContext;
import link.e4steam.steam.SteamSession;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.screens.ConnectScreen;
import net.minecraft.client.gui.screens.TitleScreen;

/** Runs a real premain agent against minimal standalone public-API fixtures in an isolated loader. */
public final class FriendHarness {
    private static void check(boolean value) { if (!value) throw new AssertionError(); }

    public static void main(String[] args) throws Exception {
        if ("child".equals(args[0])) {
            URL here = FriendHarness.class.getProtectionDomain().getCodeSource().getLocation();
            try (URLClassLoader loader = new URLClassLoader(new URL[]{here}, null)) {
                loader.loadClass(FriendHarness.class.getName()).getMethod("exercise", boolean.class)
                        .invoke(null, Boolean.valueOf(args[1]));
            }
            return;
        }
        for (boolean cancel : new boolean[]{false, true}) run(args[0], cancel);
        System.out.println("PASS isolated e4steam fixture, WAIT, title return, cancellation, pings, active host");
    }

    static void run(String agent, boolean cancel) throws Exception {
        try (ServerSocket server = new ServerSocket(0, 4, InetAddress.getByName("127.0.0.1"))) {
            String key = (UUID.randomUUID().toString() + UUID.randomUUID()).replace("-", "");
            ProcessBuilder launch = new ProcessBuilder(new File(System.getProperty("java.home"), "bin/java").getPath(),
                    "-javaagent:" + agent, "-cp", System.getProperty("java.class.path"),
                    FriendHarness.class.getName(), "child", Boolean.toString(cancel)).inheritIO();
            launch.environment().put("BH_SYNC_KEY", key);
            launch.environment().put("BH_SYNC_PORT", String.valueOf(server.getLocalPort()));
            launch.environment().put("BH_SYNC_RESUME", "1");
            Process child = launch.start();
            int titles = 0, hosts = 0, joins = 0, revoked = 0;
            String first = null, second = null;
            try {
                server.setSoTimeout(250);
                long limit = System.nanoTime() + TimeUnit.SECONDS.toNanos(22);
                while (child.isAlive() && System.nanoTime() < limit) {
                    try (Socket socket = server.accept()) {
                        socket.setSoTimeout(1500);
                        String raw = new BufferedReader(new InputStreamReader(
                                socket.getInputStream(), StandardCharsets.US_ASCII)).readLine();
                        check(raw.startsWith(key + " "));
                        String msg = raw.substring(65), response;
                        if ("TITLE".equals(msg)) {
                            check(++titles <= 2);
                            response = titles == 1 ? "WAIT" : "JOIN " + SteamAddress.TEST;
                        } else if (msg.equals("HOST " + SteamAddress.TEST)) {
                            check(!cancel && ++hosts <= 3);
                            response = "PASS";
                        } else if (msg.startsWith("CANCEL ")) {
                            check(second != null && msg.equals("CANCEL " + second.substring(5, 37)));
                            revoked++;
                            response = "PASS";
                        } else {
                            check(!cancel && hosts > 0 && msg.matches("JOIN [0-9a-f]{32} .*")
                                    && msg.substring(38).equals(SteamAddress.TEST));
                            if (++joins == 1) first = msg;
                            if (joins < 3) check(msg.equals(first));
                            else {
                                if (second == null) second = msg;
                                check(!msg.equals(first) && msg.equals(second));
                            }
                            response = joins == 2 ? "PASS" : "WAIT";
                        }
                        socket.getOutputStream().write((response + "\n").getBytes(StandardCharsets.US_ASCII));
                    } catch (SocketTimeoutException idle) { /* Wait for the child's next event. */ }
                }
                check(!child.isAlive() && child.exitValue() == 0 && titles == 2);
                if (!cancel) check(hosts > 0 && joins >= 3 && revoked == 1);
            } finally {
                if (child.isAlive()) child.destroyForcibly();
            }
        }
    }

    public static void exercise(boolean cancel) throws Exception {
        Minecraft mc = Minecraft.m_91087_();
        mc.screen = new TitleScreen();
        E4steamClient.session = null;
        for (int i = 0; mc.task == null && i < 100; i++) Thread.sleep(100);
        check(mc.task != null);
        if (cancel) mc.screen = new Object();
        mc.task.run();
        check(E4steamClient.invitations == (cancel ? 0 : 1));
        if (cancel) return;
        SteamAddress address = new SteamAddress();
        SteamClientBridge.open(address); // not connecting
        mc.screen = new ConnectScreen();
        SteamResolverContext.probing = true;
        SteamClientBridge.open(address);
        SteamResolverContext.probing = false;
        mc.f_91073_ = new Object();
        SteamClientBridge.open(address);
        mc.f_91073_ = null;
        E4steamClient.session = new SteamSession();
        Thread.sleep(1150);
        E4steamClient.session.state = SteamSession.State.STARTED;
        Thread.sleep(1450);
        E4steamClient.session.state = SteamSession.State.STOPPING;
        Thread.sleep(1050);
        check(SteamClientBridge.open(address).getPort() == 12345);
        Thread worker = new Thread(() -> SteamClientBridge.open(address));
        worker.start();
        Thread.sleep(550);
        mc.screen = new ConnectScreen(); // user cancelled and opened a new screen
        worker.join(2000);
        check(!worker.isAlive() && SteamClientBridge.calls == 5 && E4steamClient.invitations == 1);
    }
}
