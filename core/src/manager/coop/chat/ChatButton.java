package org.blockharbor.widget;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.lang.reflect.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.Executor;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * A native Minecraft Button inside the active host or invited guest chat.
 * No transformers, agents, input hooks, chat reads, commands or network calls.
 * The extension is optional. The normal client runs even on an unknown GUI.
 */
public final class ChatButton {
    private static final String LABEL = "Пригласить друга";
    private static final String MC = "net.minecraft.client.";
    private static final String GUI = MC + "gui.";
    private static final String BTN = GUI + "components.Button";
    private static final String SCREEN = GUI + "screens.Screen";
    private static final String CHAT = GUI + "screens.ChatScreen";
    private static final String EVENT = GUI + "components.events.GuiEventListener";
    private static final String COMPONENT = "net.minecraft.network.chat.Component";
    private static final String FAB = "net.minecraft.class_";
    // Same columns as screen.tsv, in runtime (not development) namespaces.
    static final String[] NAMED = {
        "official", MC+"Minecraft", "getInstance", "hasSingleplayerServer", "screen",
        SCREEN, CHAT, "width", "children", "addRenderableWidget", EVENT, "removeWidget",
        BTN, BTN+"$OnPress", COMPONENT, "literal", "-", "builder", "bounds", "build"
    };
    static final String[] SRG = {
        "srg", MC+"Minecraft", "m_91087_", "m_91090_", "f_91080_",
        SCREEN, CHAT, "f_96543_", "m_6702_", "m_142416_", EVENT, "m_169411_",
        BTN, BTN+"$OnPress", COMPONENT, "m_237113_", "-", "m_253074_", "m_252987_", "m_253136_"
    };
    static final String[] INTERMEDIARY = {
        "intermediary", FAB+"310", "method_1551", "method_1496", "field_1755",
        FAB+"437", FAB+"408", "field_22789", "method_25396", "method_37063",
        FAB+"364", "method_37066", FAB+"4185", FAB+"4185$class_4241",
        FAB+"2561", "method_43470", "-", "method_46430", "method_46434", "method_46431"
    };

    private static boolean knownEntry(String name) {
        switch (name) {
            case "net.minecraft.client.main.Main":
            case "net.fabricmc.loader.impl.launch.knot.KnotClient":
            case "net.fabricmc.loader.launch.knot.KnotClient":
            case "org.quiltmc.loader.impl.launch.knot.KnotClient":
            case "cpw.mods.modlauncher.Launcher":
            case "cpw.mods.bootstraplauncher.BootstrapLauncher":
            case "net.minecraftforge.bootstrap.ForgeBootstrap":
            case "net.minecraftforge.bootstrap.BootstrapLauncher":
            case "net.neoforged.fml.startup.Client":
                return true;
            default: return false;
        }
    }

    public static void main(String[] args) throws Throwable {
        if (args.length < 2 || !knownEntry(args[0])) throw new IllegalArgumentException("Entry");
        String version = args[1];
        String folder = System.getProperty("blockharbor.steam.chat", "");
        if (!folder.isEmpty()) {
            Thread launch = Thread.currentThread();
            if (args[0].equals("net.minecraft.client.main.Main"))
                LegacySkins.start(launch, version, folder);
            else if (Files.isRegularFile(Paths.get(folder, "local-player"), LinkOption.NOFOLLOW_LINKS))
                LegacySkins.start(launch, "loader", folder);
            try { WardrobeMenu.start(launch, version, folder); }
            catch (RuntimeException | LinkageError ignored) { /* optional menu */ }
            // On 1.9–1.12 the native LAN observer presents the host picker.
            // 1.12.2 also has a verified in-menu connector for the guest.
            boolean nativePicker = version.matches("1[.](9|10|11|12)([.][0-9]+)?");
            if (!nativePicker || version.equals("1.12.2")) LiveJoin.start(launch, version, folder);
            if (!nativePicker) {
                Thread helper = new Thread(() -> {
                    try {
                        watch(launch, version, Paths.get(folder));
                    } catch (Exception | LinkageError e) {
                        unavailable();
                    }
                }, "BlockHarbor chat button");
                helper.setDaemon(true);
                helper.start();
            }
        }
        // Forward the exact original game arguments. Never log or retain them.
        try {
            Class.forName(args[0]).getMethod("main", String[].class)
                .invoke(null, (Object) Arrays.copyOfRange(args, 2, args.length));
        } catch (InvocationTargetException e) {
            throw e.getCause();
        }
    }

    private static void unavailable() {
        System.err.println("[BlockHarbor] Chat button unavailable. Use Ctrl+Shift+I.");
    }

    private static String current(Path folder) {
        String host=decimal(folder.resolve("ready"),20);
        if (!host.isEmpty()) return host;
        String guest=decimal(folder.resolve("guest-invite"),20);
        // Keep the role in the local binding so a stale button is invalidated
        // even if the same lobby reopens in a different role.
        return guest.isEmpty() ? "" : "g"+guest;
    }

    private static String decimal(Path file, int digits) {
        if (!Files.isRegularFile(file, LinkOption.NOFOLLOW_LINKS)) return "";
        try (InputStream in = Files.newInputStream(file, LinkOption.NOFOLLOW_LINKS)) {
            // Read the bounded IPC field in bulk. Some Windows providers
            // otherwise make one synchronous filesystem call per digit.
            byte[] bytes = new byte[digits + 1];
            int used = 0;
            while (used <= digits) {
                int n = in.read(bytes, used, bytes.length - used);
                if (n <= 0) break;
                used += n;
            }
            if (used == 0 || used > digits || bytes[0] == '0') return "";
            for (int i = 0; i < used; ++i)
                if (bytes[i] < '0' || bytes[i] > '9') return "";
            return new String(bytes, 0, used, StandardCharsets.US_ASCII);
        } catch (IOException e) {
            return "";
        }
    }

    static String[] vanilla(String table, String version) throws IOException {
        try (BufferedReader reader = new BufferedReader(new InputStreamReader(
                ChatButton.class.getResourceAsStream(table), StandardCharsets.US_ASCII))) {
            for (String line; (line = reader.readLine()) != null;) {
                if (line.startsWith(version + "\t")) return line.split("\t");
            }
        }
        throw new IOException("Unknown release");
    }

    // Called only on the dedicated bridge daemons. They were created
    // before ModLauncher/Knot installed the game's loader, and therefore
    // inherited the bootstrap TCCL. Forge's event transformer consults the
    // thread context when resolving parent event classes during reflection.
    static ClassLoader clientLoader(Thread launch) {
        ClassLoader loader=launch.getContextClassLoader();
        if (loader==null) loader=ChatButton.class.getClassLoader();
        Thread own=Thread.currentThread();
        if (own!=launch && own.isDaemon() && own.getContextClassLoader()!=loader)
            own.setContextClassLoader(loader);
        return loader;
    }

    private static ChatButton connect(Thread launch, String version, Path folder) throws Exception {
        ClassLoader loader = clientLoader(launch);
        if (version.equals("1.8") || version.startsWith("1.8.")) {
            LegacyChat gui = new LegacyChat(loader, vanilla("legacy.tsv", version));
            return gui.ready() ? new ChatButton(gui, folder) : null;
        }
        if (version.startsWith("1.")) return new ChatButton(loader, vanilla("screen.tsv", version), folder);
        // Use the launcher's active loader only after the LAN world is ready.
        // Do not load a second copy of Minecraft on the system class path.
        for (String[] names : new String[][]{NAMED, SRG, INTERMEDIARY}) {
            try {
                return new ChatButton(loader, names, folder);
            } catch (ReflectiveOperationException | LinkageError ignored) {}
        }
        throw new ClassNotFoundException("Unknown GUI");
    }

    private static void watch(Thread launch, String version, Path folder) throws Exception {
        ChatButton button = null;
        while (Files.isDirectory(folder, LinkOption.NOFOLLOW_LINKS)) {
            String id = current(folder);
            String guest = "1.8.9".equals(version) && id.isEmpty()
                ? decimal(folder.resolve("lan"), 5) : "";
            if (!guest.isEmpty()) {
                int port = Integer.parseInt(guest);
                if (port < 1024 || port > 65535) guest = "";
            }
            boolean idle = id.isEmpty() && guest.isEmpty();
            if (!idle && button == null) button = connect(launch, version, folder);
            if (button != null && !button.refresh(id, guest)) return;
            Thread.sleep(idle ? 400 : button == null ? 250 : 80);
        }
        if (button != null) button.refresh("", "");
    }

    private final Path folder;
    private final LegacyChat legacy;
    private final String[] n;
    private final Executor minecraft;
    private final Method hosting, children, add, remove, getScreen;
    private final Field screen, width, oldButtons;
    private final Class<?> chat, button, click, component, oldLabel;
    private final AtomicBoolean queued = new AtomicBoolean();
    private volatile String room = "", guestPort = "";
    private volatile boolean failed;
    // Below this point, mutable GUI state is owned by the game thread.
    private Object attachedTo, widget;
    private String bound = "";

    private ChatButton(LegacyChat legacy, Path directory) {
        this.legacy = legacy;
        folder = directory;
        n = null;
        minecraft = null;
        hosting = children = add = remove = getScreen = null;
        screen = width = oldButtons = null;
        chat = button = click = component = oldLabel = null;
    }

    private ChatButton(ClassLoader loader, String[] names, Path directory)
            throws ReflectiveOperationException {
        n = names;
        folder = directory;
        legacy = null;
        Class<?> client = loader.loadClass(n[1]);
        Method instance = client.getMethod(n[2]);
        hosting = client.getMethod(n[3]);
        Class<?> base = loader.loadClass(n[5]);
        chat = loader.loadClass(n[6]);
        width = base.getField(n[7]);
        children = base.getMethod(n[8]);
        Class<?> listener = loader.loadClass(n[10]);
        add = base.getDeclaredMethod(n[9], listener);
        add.setAccessible(true);
        if (n[0].startsWith("1.14") || n[0].startsWith("1.15") || n[0].startsWith("1.16")) {
            oldButtons = base.getDeclaredField(n[11]);
            oldButtons.setAccessible(true);
            remove = null;
        } else {
            remove = base.getDeclaredMethod(n[11], listener);
            remove.setAccessible(true);
            oldButtons = null;
        }
        button = loader.loadClass(n[12]);
        click = loader.loadClass(n[13]);
        component = loader.loadClass(n[14]);
        oldLabel = n[16].equals("-") ? null : loader.loadClass(n[16]);
        Field field;
        Method getter;
        try {
            field = client.getField(n[4]);
            getter = null;
        } catch (NoSuchFieldException e) {
            // New named clients own the screen through Gui.
            field = client.getField("gui");
            getter = field.getType().getMethod("screen");
        }
        screen = field;
        getScreen = getter;
        minecraft = (Executor) instance.invoke(null);
        if (minecraft == null) throw new IllegalStateException("Client not ready");
    }

    private Object activeChat() throws ReflectiveOperationException {
        boolean guest = room.startsWith("g");
        if (legacy != null) return legacy.active(guest);
        Object current = screen.get(minecraft);
        if (getScreen != null) current = getScreen.invoke(current);
        return chat.isInstance(current) && Boolean.TRUE.equals(hosting.invoke(minecraft)) != guest
                ? current : null;
    }

    private boolean refresh(String lobby, String guest) throws ReflectiveOperationException {
        if (failed) return false;
        if (lobby.isEmpty() && guest.isEmpty() && room.isEmpty() && guestPort.isEmpty()
                && (legacy == null || !legacy.observingGuestScreen())) return true;
        room = lobby;
        guestPort = guest;
        if (queued.compareAndSet(false, true)) {
            Runnable task = () -> {
                try {
                    update();
                } catch (Exception | LinkageError e) {
                    failed = true;
                    unavailable();
                } finally {
                    queued.set(false);
                }
            };
            if (legacy == null) minecraft.execute(task);
            else legacy.execute(task);
        }
        return true;
    }

    private void request(Object source, String id) {
        try {
            if (!failed && source == widget && !id.isEmpty() && id.equals(room)
                    && attachedTo == activeChat() && id.equals(current(folder))) {
                Files.createFile(folder.resolve("invite." + (id.startsWith("g") ? id.substring(1) : id)));
            }
        } catch (Exception | LinkageError ignored) {}
    }

    private Object make(int x, String id) throws ReflectiveOperationException {
        Object onPress = Proxy.newProxyInstance(click.getClassLoader(), new Class<?>[]{click},
            (proxy, method, args) -> {
                if (method.getDeclaringClass() == Object.class) {
                    if ("equals".equals(method.getName())) return proxy == args[0];
                    if ("hashCode".equals(method.getName())) return System.identityHashCode(proxy);
                    return "BlockHarbor invite";
                }
                if (method.getReturnType() == void.class && args != null && args.length == 1)
                    request(args[0], id);
                return null;
            });
        Class<?> i = int.class;
        if (n[0].startsWith("1.14") || n[0].startsWith("1.15")) {
            return button.getConstructor(i, i, i, i, String.class, click)
                .newInstance(x, 4, 104, 16, LABEL, onPress);
        }
        Object text = oldLabel == null
            ? component.getMethod(n[15], String.class).invoke(null, LABEL)
            : oldLabel.getConstructor(String.class).newInstance(LABEL);
        if (n[17].equals("-")) {
            return button.getConstructor(i, i, i, i, component, click)
                .newInstance(x, 4, 104, 16, text, onPress);
        }
        Method builder = button.getMethod(n[17], component, click);
        Object b = builder.invoke(null, text, onPress);
        Class<?> type = builder.getReturnType();
        type.getMethod(n[18], i, i, i, i).invoke(b, x, 4, 104, 16);
        return type.getMethod(n[19]).invoke(b);
    }

    private void update() throws ReflectiveOperationException {
        Object target = activeChat();
        String id = room;
        if (legacy != null) {
            legacy.guest(id.isEmpty() ? guestPort : "");
            legacy.notice(id);
        }
        if (widget != null) {
            List<?> controls = legacy != null ? legacy.controls(attachedTo)
                                               : (List<?>) children.invoke(attachedTo);
            if (target == attachedTo && id.equals(bound) && controls.contains(widget)) return;
            if (controls.contains(widget)) {
                if (legacy != null) controls.remove(widget);
                else if (remove != null) remove.invoke(attachedTo, widget);
                else {
                    ((List<?>) oldButtons.get(attachedTo)).remove(widget);
                    controls.remove(widget);
                }
            }
            widget = null;
            attachedTo = null;
        }
        if (target == null || id.isEmpty()) return;
        Object fresh;
        if (legacy != null) {
            fresh = legacy.add(target, LABEL, source -> request(source, id));
        } else {
            fresh = make(Math.max(4, width.getInt(target) - 108), id);
            add.invoke(target, fresh);
        }
        bound = id;
        attachedTo = target;
        widget = fresh;
    }
}
