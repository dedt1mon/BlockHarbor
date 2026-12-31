// Test-only stand-in for the directory accessor used by the provider.
// Never packaged into a mod or placed in a Minecraft installation.
package net.minecraft.client;

import java.io.File;

public final class Minecraft {
    public final File gameDirectory = new File(".");
    public static Minecraft getInstance() {
        return new Minecraft();
    }
}
