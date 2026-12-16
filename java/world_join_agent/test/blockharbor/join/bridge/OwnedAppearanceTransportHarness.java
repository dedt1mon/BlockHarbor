package blockharbor.join.bridge;

import java.net.URL;
import java.net.URLClassLoader;
import java.nio.file.Path;

/** Executes genuine patched transport methods against an owned, throwing API boundary. */
public final class OwnedAppearanceTransportHarness {
    private OwnedAppearanceTransportHarness() { }
    public static void main(String[] args) throws Exception {
        URL[] urls = {Path.of(args[0]).toUri().toURL(), Path.of(args[1]).toUri().toURL(), Path.of(args[2]).toUri().toURL()};
        try (URLClassLoader loader = new URLClassLoader(urls, ClassLoader.getPlatformClassLoader())) {
            Class<?> type = Class.forName("com.quickskin.mod.networking.PayloadNetworkTransport", true, loader);
            Class<?> payload = Class.forName("net.minecraft.network.protocol.common.custom.CustomPacketPayload", false, loader);
            Class<?> payloadType = Class.forName("net.minecraft.network.protocol.common.custom.CustomPacketPayload$Type", false, loader);
            Class<?> player = Class.forName("net.minecraft.server.level.ServerPlayer", false, loader); Object transport = type.getConstructor().newInstance();
            type.getMethod("sendToServer", payload).invoke(transport, new Object[]{null});
            type.getMethod("sendToPlayer", player, payload).invoke(transport, new Object[]{null, null});
            if (!Boolean.FALSE.equals(type.getMethod("canServerReceive", payloadType).invoke(transport, new Object[]{null}))
                    || !Boolean.FALSE.equals(type.getMethod("canPlayerReceive", player, payloadType).invoke(transport, new Object[]{null, null}))) throw new AssertionError("Network capability exposed");
            Class<?> tripwire = Class.forName("dev.architectury.networking.NetworkManager", true, loader);
            if (tripwire.getField("calls").getInt(null) != 0) throw new AssertionError("Network boundary called");
        }
        System.out.println("PASS: 4 genuine Quick Skin transport wrappers; owned network boundary calls=0; minecraft=NOT_RUN");
    }
}
