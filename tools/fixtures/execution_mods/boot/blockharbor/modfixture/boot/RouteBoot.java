package blockharbor.modfixture.boot;

import cpw.mods.cl.ModuleClassLoader;
import cpw.mods.cl.JarModuleFinder;
import cpw.mods.jarhandling.SecureJar;
import java.lang.module.ModuleFinder;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/** Owned harness, using the genuine pinned SecureJarHandler modular loader. */
public final class RouteBoot {
    private RouteBoot() {}

    public static void main(String[] args) throws Exception {
        var jars = new ArrayList<SecureJar>();
        for (String line : Files.readAllLines(Path.of(args[0]))) {
            if (line.isEmpty()) throw new IllegalArgumentException("Empty layer input");
            jars.add(SecureJar.from(Path.of(line)));
        }
        var finder = JarModuleFinder.of(jars.toArray(SecureJar[]::new));
        var configuration = ModuleLayer.boot().configuration().resolveAndBind(
                finder, ModuleFinder.ofSystem(), jars.stream().map(SecureJar::name).toList());
        var loader = new ModuleClassLoader("MC-BOOTSTRAP", configuration,
                List.of(ModuleLayer.boot()), ClassLoader.getSystemClassLoader());
        var layer = ModuleLayer.defineModules(configuration, List.of(ModuleLayer.boot()), ignored -> loader).layer();
        Thread.currentThread().setContextClassLoader(loader);
        Class<?> probe = Class.forName("blockharbor.modfixture.probe.RouteProbe", true, loader);
        if (probe.getModule().getLayer() != layer) throw new IllegalStateException("Wrong fixture module layer");
        probe.getMethod("run", String[].class).invoke(null, (Object) Arrays.copyOfRange(args, 1, args.length));
    }
}
