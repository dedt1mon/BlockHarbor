package blockharbor.reload.service;

import cpw.mods.modlauncher.api.IEnvironment;
import cpw.mods.modlauncher.api.IModuleLayerManager;
import cpw.mods.modlauncher.api.ITransformationService;
import cpw.mods.modlauncher.api.ITransformer;
import cpw.mods.jarhandling.JarContents;
import cpw.mods.jarhandling.JarMetadata;
import cpw.mods.jarhandling.SecureJar;
import java.lang.module.ModuleDescriptor;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.Set;

/** Supplies authenticated fixture GAME modules to the actual ModLauncher. */
public final class ReloadResources implements ITransformationService {
    @Override public String name() { return "blockharbor-reload-proof"; }
    @Override public void initialize(IEnvironment environment) { }
    @Override public void onLoad(IEnvironment environment, Set<String> others) {
        if (!others.contains("mixin")) throw new IllegalStateException("Missing genuine Mixin service");
        try {
            var plugin = environment.findLaunchPlugin("accesstransformer").orElseThrow();
            if (!plugin.getClass().getName().equals("net.neoforged.accesstransformer.ml.AccessTransformerService")) {
                throw new IllegalStateException("Wrong official access transformer service");
            }
            Object engine = plugin.getClass().getField("engine").get(plugin);
            Class<?> api = Class.forName("net.neoforged.accesstransformer.api.AccessTransformerEngine", false,
                    plugin.getClass().getClassLoader());
            api.getMethod("loadATFromPath", Path.class).invoke(engine, Path.of(System.getProperty("proof.official.at")));
            System.setProperty("proof.official.at.loaded", "true");
        } catch (Exception error) { throw new IllegalStateException("Genuine NeoForge access transformer setup failed", error); }
    }
    @Override public List<? extends ITransformer<?>> transformers() { return List.of(); }
    @Override public List<Resource> completeScan(IModuleLayerManager layers) {
        try {
            var jars = new ArrayList<SecureJar>();
            for (String line : Files.readAllLines(Path.of(System.getProperty("proof.game.paths")))) {
                String[] parts = line.split("\\|", -1);
                if (parts.length < 2) throw new IllegalArgumentException("Invalid owned game input");
                var contents = JarContents.of(Arrays.stream(parts).skip(1).map(Path::of).toList());
                if (parts[0].equals("-")) jars.add(SecureJar.from(contents));
                else {
                    var descriptor = ModuleDescriptor.newAutomaticModule(parts[0]).packages(contents.getPackages()).build();
                    jars.add(SecureJar.from(contents, new JarMetadata() {
                        @Override public String name() { return parts[0]; }
                        @Override public String version() { return null; }
                        @Override public ModuleDescriptor descriptor() { return descriptor; }
                    }));
                }
            }
            return List.of(new Resource(IModuleLayerManager.Layer.GAME, jars));
        } catch (Exception error) { throw new IllegalStateException("Owned discovery fixture layer failed", error); }
    }
}
