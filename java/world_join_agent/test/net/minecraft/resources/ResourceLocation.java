package net.minecraft.resources;

/** Owned value boundary only; no game texture manager or renderer is simulated. */
public record ResourceLocation(String namespace, String path) {
    public static ResourceLocation fromNamespaceAndPath(String namespace, String path) { return new ResourceLocation(namespace, path); }
    public static ResourceLocation withDefaultNamespace(String path) { return new ResourceLocation("minecraft", path); }
    public String getNamespace() { return namespace; }
    public String getPath() { return path; }
}
