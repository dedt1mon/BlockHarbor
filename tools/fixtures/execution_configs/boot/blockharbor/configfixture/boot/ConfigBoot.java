package blockharbor.configfixture.boot;

import cpw.mods.cl.JarModuleFinder;
import cpw.mods.cl.ModuleClassLoader;
import cpw.mods.jarhandling.SecureJar;
import cpw.mods.jarhandling.JarContents;
import cpw.mods.jarhandling.JarMetadata;
import java.lang.module.ModuleDescriptor;
import java.lang.module.ModuleFinder;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/** Genuine pinned module/union loader; only the consumer driver is owned. */
public final class ConfigBoot {
    private ConfigBoot() { }
    public static void main(String[] args) throws Exception {
        var jars = new ArrayList<SecureJar>();
        for (String line : Files.readAllLines(Path.of(args[0]))) {
            Path path = Path.of(line);
            if (path.getFileName().toString().equals("neoforge-21.1.267-universal.jar")) {
                // Production FML assigns the mod-id module name with its
                // ModJarMetadata. This bounded driver supplies that name to
                // the real SecureJarHandler without altering any JAR bytes.
                JarContents contents = JarContents.of(path);
                JarMetadata original = JarMetadata.from(contents);
                var descriptor = ModuleDescriptor.newAutomaticModule("neoforge")
                        .packages(contents.getPackages()).version("21.1.267");
                for (var provider : original.descriptor().provides()) descriptor.provides(provider.service(), provider.providers());
                ModuleDescriptor built = descriptor.build();
                jars.add(SecureJar.from(contents, new JarMetadata() {
                    @Override public String name() { return "neoforge"; }
                    @Override public String version() { return "21.1.267"; }
                    @Override public ModuleDescriptor descriptor() { return built; }
                }));
            } else jars.add(SecureJar.from(path));
        }
        var finder = JarModuleFinder.of(jars.toArray(SecureJar[]::new));
        var configuration = ModuleLayer.boot().configuration().resolveAndBind(
                finder, ModuleFinder.ofSystem(), jars.stream().map(SecureJar::name).toList());
        var loader = new ModuleClassLoader("MC-BOOTSTRAP", configuration,
                List.of(ModuleLayer.boot()), ClassLoader.getSystemClassLoader());
        var controller = ModuleLayer.defineModules(configuration, List.of(ModuleLayer.boot()), ignored -> loader);
        var layer = controller.layer();
        Thread.currentThread().setContextClassLoader(loader);
        Class<?> probe = Class.forName("blockharbor.configfixture.probe.ConfigProbe", true, loader);
        if (probe.getModule().getLayer() != layer) throw new IllegalStateException("Wrong module layer");
        Module consumer = layer.modules().stream().filter(module -> module.getPackages().contains("net.neoforged.neoforge.common"))
                .findFirst().orElseThrow(() -> new IllegalStateException("No consumer module: " + jars.stream().map(SecureJar::name).toList()));
        System.out.println("Owned config fixture consumer module: " + consumer.getName());
        controller.addOpens(consumer, "net.neoforged.neoforge.common", probe.getModule());
        probe.getMethod("run", String[].class).invoke(null, (Object) Arrays.copyOfRange(args, 1, args.length));
    }
}
