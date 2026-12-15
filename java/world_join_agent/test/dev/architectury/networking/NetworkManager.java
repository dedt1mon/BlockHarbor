package dev.architectury.networking;

import net.minecraft.network.protocol.common.custom.CustomPacketPayload;
import net.minecraft.server.level.ServerPlayer;

/** Tripwire only: a genuine patched Quick Skin transport must never reach this boundary. */
public final class NetworkManager {
    public static int calls;
    private NetworkManager() { }
    public static boolean canServerReceive(CustomPacketPayload.Type<?> type) { calls++; throw new AssertionError("Unscoped network capability"); }
    public static boolean canPlayerReceive(ServerPlayer player, CustomPacketPayload.Type<?> type) { calls++; throw new AssertionError("Unscoped network capability"); }
    public static void sendToServer(CustomPacketPayload payload) { calls++; throw new AssertionError("Private PNG sent to game server"); }
    public static void sendToPlayer(ServerPlayer player, CustomPacketPayload payload) { calls++; throw new AssertionError("Private PNG broadcast to game player"); }
}
