// Standalone compatibility fixture. No Minecraft libraries or game account.
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.util.regex.*;

class LanReceiver {
    @SuppressWarnings("deprecation")
    public static void main(String[] args) throws Exception {
        // A temporary wildcard socket avoids disrupting a running game.
        try (MulticastSocket listen = new MulticastSocket(0)) {
            InetAddress group = InetAddress.getByName("224.0.2.60");
            try {
                listen.joinGroup(group);
            } catch (SocketException noRoute) {
                // A network-isolated test machine can have only a loopback NIC.
                NetworkInterface local = NetworkInterface.getByInetAddress(InetAddress.getByName("127.0.0.1"));
                listen.joinGroup(new InetSocketAddress(group, listen.getLocalPort()), local);
                System.err.println("Using loopback as the multicast interface");
            }
            listen.setSoTimeout(3500);
            System.out.println(listen.getLocalPort());
            byte[] buf = new byte[512];
            DatagramPacket packet = new DatagramPacket(buf, buf.length);
            listen.receive(packet);
            String text = new String(buf, 0, packet.getLength(), StandardCharsets.UTF_8);
            Matcher game = Pattern.compile("\\[MOTD]BlockHarbor \\u00B7 Steam\\[/MOTD]\\[AD]([0-9]{1,5})\\[/AD]").matcher(text);
            String ip = packet.getAddress().getHostAddress();
            if (!game.matches() || !"127.0.0.1".equals(ip)) throw new IllegalStateException();
            try (Socket client = new Socket()) {
                int port = Integer.parseInt(game.group(1));
                client.connect(new InetSocketAddress(packet.getAddress(), port), 1500);
                client.getOutputStream().write(73);
                System.out.println(ip + ":" + port);
            }
        }
    }
}
