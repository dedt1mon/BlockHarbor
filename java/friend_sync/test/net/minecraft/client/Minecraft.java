package net.minecraft.client;

import java.util.concurrent.Executor;

public final class Minecraft implements Executor {
    private static final Minecraft CLIENT = new Minecraft();
    public static Minecraft m_91087_() { return CLIENT; }
    public volatile Object f_91073_, screen;
    public volatile Runnable task;
    public void execute(Runnable action) { task = action; }
}
