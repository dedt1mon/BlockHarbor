package blockharbor.m1fixture;

import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
import java.nio.file.FileAlreadyExistsException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.nio.file.attribute.BasicFileAttributes;

/** Fresh immutable fixture signals; never replace a checkpoint held by a reader. */
final class CheckpointFiles {
    private CheckpointFiles() { }

    static synchronized void writeNew(Path path, byte[] bytes) throws Exception {
        if (bytes == null || bytes.length == 0 || bytes.length > 1024 * 1024) throw new IllegalArgumentException("Invalid checkpoint bytes");
        absent(path);
        Path temporary = path.resolveSibling(path.getFileName() + ".tmp");
        try (FileChannel channel = FileChannel.open(temporary, StandardOpenOption.CREATE_NEW,
                StandardOpenOption.WRITE, LinkOption.NOFOLLOW_LINKS)) {
            ByteBuffer buffer = ByteBuffer.wrap(bytes);
            while (buffer.hasRemaining()) channel.write(buffer);
            channel.force(true);
        }
        absent(path);
        Files.move(temporary, path, StandardCopyOption.ATOMIC_MOVE);
    }

    private static void absent(Path path) throws Exception {
        try { Files.readAttributes(path, BasicFileAttributes.class, LinkOption.NOFOLLOW_LINKS); }
        catch (NoSuchFileException missing) { return; }
        throw new FileAlreadyExistsException(path.toString());
    }
}
