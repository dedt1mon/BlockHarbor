import java.nio.file.Path;
import net.minecraftforge.srgutils.IMappingFile;

// Use the very same srgutils version that Forge selected for DOWNLOAD_MOJMAPS.
class BhMappings {
    public static void main(String[] args) throws Exception {
        var mappings = IMappingFile.load(Path.of(args[0]).toFile());
        mappings.write(Path.of(args[1]), IMappingFile.Format.TSRG, false);
    }
}
