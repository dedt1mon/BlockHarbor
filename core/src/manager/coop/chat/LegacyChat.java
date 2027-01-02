package org.blockharbor.widget;

import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.net.InetAddress;
import java.util.ArrayList;
import java.util.List;
import java.util.HashSet;
import java.util.Set;
import java.util.function.Consumer;

/** Vanilla 1.8 has a GuiButton list and a Runnable scheduler, not an Executor. */
final class LegacyChat {
    private final Object client;
    private final Method schedule, server;
    private final Field screen, width, buttons;
    private final Constructor<?> button;
    private final Class<?> chat;
    private final ClassLoader loader;
    private final String[] names;
    private String announced = "";
    private static final String TITLE = "BlockHarbor · Steam";
    // 1.8.9 uses the platform charset to read LAN datagrams. In particular,
    // on a Russian Windows JVM the UTF-8 middle dot can become two glyphs.
    // A loopback endpoint is ours only after the launcher has confirmed it.
    private static final String PLATFORM_TITLE = new String(
        TITLE.getBytes(java.nio.charset.StandardCharsets.UTF_8), java.nio.charset.Charset.defaultCharset());
    private final Set<String> verified = new HashSet<>();
    private Object guestScreen, guestSelector;
    private List<?> rendered;
    private volatile boolean watching;
    private String drawnPort = "", lastVerified = "";

    // legacy.tsv contains version, client, instance, integrated server, screen,
    // chat, button, IChatComponent and ChatComponentText. The remaining names
    // below are shared by every 1.8 release.
    LegacyChat(ClassLoader loader, String[] names) throws ReflectiveOperationException {
        this.loader = loader;
        this.names = names;
        Class<?> game = loader.loadClass(names[1]);
        client = game.getMethod(names[2]).invoke(null);
        server = game.getMethod(names[3]);
        schedule = game.getMethod("a", Runnable.class);
        screen = game.getField("m");
        Class<?> base = loader.loadClass(names[4]);
        chat = loader.loadClass(names[5]);
        width = base.getField("l");
        buttons = base.getDeclaredField("n");
        buttons.setAccessible(true);
        button = loader.loadClass("org.blockharbor.widget.LegacyButton_" + names[1])
                .getConstructor(int.class, String.class, Consumer.class);
    }

    boolean ready() throws ReflectiveOperationException {
        // A guest can accept the invite before starting Minecraft. The game
        // publishes its singleton first, the playable GUI later.
        return client != null && client.getClass().getField("q").get(client) != null;
    }

    void execute(Runnable task) throws ReflectiveOperationException {
        schedule.invoke(client, task);
    }

    Object active(boolean guest) throws ReflectiveOperationException {
        Object current = screen.get(client);
        return chat.isInstance(current) && (server.invoke(client) != null) != guest ? current : null;
    }

    void notice(String id) throws ReflectiveOperationException {
        if (id.isEmpty()) {
            announced = "";
            return;
        }
        if (id.equals(announced) || (server.invoke(client) == null) != id.startsWith("g")) return;
        // Local HUD only. No chat command, network packet or server-side text.
        try {
            Object hud = client.getClass().getField("q").get(client);
            if (hud == null) return;
            Object log = hud.getClass().getMethod("d").invoke(hud);
            if (log == null) return;
            Object text = loader.loadClass(names[8]).getConstructor(String.class).newInstance(
                "§bBlockHarbor§r · Открой чат и нажми «Пригласить друга».");
            log.getClass().getMethod("a", loader.loadClass(names[7])).invoke(log, text);
        } catch (ReflectiveOperationException | LinkageError ignored) {
            // A replaced HUD must not suppress the actual chat button.
        }
        announced = id;
    }

    boolean observingGuestScreen() { return watching; }

    // The detector may be absent, slow or still listing an expired tunnel.
    // Only reconcile rows that belong to this JVM's verified loopback ports.
    // No listener, remote address, saved entry or automatic connection.
    void guest(String port) {
        if (!"1.8.9".equals(names[0]) || (port.isEmpty() && guestScreen == null)) return;
        try {
            if (!port.isEmpty() && !port.equals(lastVerified)) {
                verified.add("127.0.0.1:" + port);
                lastVerified = port;
            }
            Object page = screen.get(client);
            if (page != null && !page.getClass().getName().equals("azh")) page = null;
            Object selector = page == null ? null : member(page, "h");
            if (guestScreen != page || guestSelector != selector) {
                if (guestScreen != null && guestSelector == member(guestScreen, "h"))
                    reconcile(guestScreen, guestSelector, "");
                guestScreen = null;
                guestSelector = null;
                rendered = null;
                watching = false;
            }
            if (selector == null || (port.isEmpty() && guestScreen == null)) return;
            guestScreen = page;
            guestSelector = selector;
            watching = true;
            reconcile(page, selector, port);
        } catch (ReflectiveOperationException | java.io.IOException | RuntimeException | LinkageError ignored) {
            // An incompatible screen must not disable the host's chat UI.
            watching = false;
        }
    }

    private boolean managed(Object row) throws ReflectiveOperationException {
        if (!verified.contains(row.getClass().getMethod("b").invoke(row))) return false;
        String name = (String) row.getClass().getMethod("a").invoke(row);
        return TITLE.equals(name) || PLATFORM_TITLE.equals(name)
            || (name != null && name.length() == TITLE.length() + 1
                && name.startsWith("BlockHarbor ") && name.endsWith(" Steam"));
    }

    private void reconcile(Object page, Object selector, String port)
            throws ReflectiveOperationException, java.io.IOException {
        // Minecraft replaces the visible LAN controls when its detector
        // updates. An unchanged set of controls needs no redraw.
        List<?> controls = (List<?>) member(selector, "w");
        if (drawnPort.equals(port) && rendered != null && rendered.equals(controls)) return;
        Object nativeList = member(page, "A");
        if (nativeList == null) return;
        Class<?> rows = nativeList.getClass();
        Method snapshot = rows.getMethod("c");
        // c() returns an unmodifiable view backed by a list that the UDP
        // receiver can extend. Snapshot under the detector's own lock.
        List<?> originals;
        synchronized (nativeList) {
            originals = new ArrayList<>((List<?>) snapshot.invoke(nativeList));
        }
        List<Object> shown = new ArrayList<>();
        String active = "127.0.0.1:" + port;
        boolean found = false;
        for (Object original : originals) {
            if (!managed(original)) {
                shown.add(original);
            } else if (!found && active.equals(original.getClass().getMethod("b").invoke(original))
                    && TITLE.equals(original.getClass().getMethod("a").invoke(original))) {
                // Prefer the original detector row, preserving mouse selection.
                shown.add(original);
                found = true;
            }
        }
        if (!port.isEmpty() && !found) {
            Object extra = rows.getConstructor().newInstance();
            String advert = "[MOTD]" + TITLE + "[/MOTD][AD]" + port + "[/AD]";
            InetAddress local = InetAddress.getByAddress(new byte[]{127, 0, 0, 1});
            rows.getMethod("a", String.class, InetAddress.class).invoke(extra, advert, local);
            List<?> result = (List<?>) snapshot.invoke(extra);
            if (result.size() != 1) return;
            shown.addAll(result);
        }
        // An ordinary native update with one clean row needs no rewrite.
        boolean unchanged = controls.size() == shown.size();
        for (int i = 0; unchanged && i < shown.size(); ++i) {
            Object control = controls.get(i);
            unchanged = control.getClass().getMethod("a").invoke(control) == shown.get(i);
        }
        if (unchanged) {
            rendered = new ArrayList<>(controls);
            drawnPort = port;
            return;
        }
        int index = (Integer) selector.getClass().getMethod("e").invoke(selector);
        if (index >= 0) {
            Object selected = selector.getClass().getMethod("b", int.class).invoke(selector, index);
            if (selected != null && "azj".equals(selected.getClass().getName())) {
                Object row = selected.getClass().getMethod("a").invoke(selected);
                int position = controls.indexOf(selected);
                // Never leave Join pointed at another world after a removal.
                if (position < 0 || position >= shown.size()
                        || (shown.get(position) != row && !(managed(row) && managed(shown.get(position))
                            && active.equals(row.getClass().getMethod("b").invoke(row)))))
                    page.getClass().getMethod("b", int.class).invoke(page, -1);
            }
        }
        selector.getClass().getMethod("a", List.class).invoke(selector, shown);
        rendered = new ArrayList<>(controls);
        drawnPort = port;
    }

    private static Object member(Object source, String name) throws ReflectiveOperationException {
        Field attribute = source.getClass().getDeclaredField(name);
        attribute.setAccessible(true);
        return attribute.get(source);
    }

    @SuppressWarnings("unchecked")
    List<Object> controls(Object page) throws IllegalAccessException {
        return (List<Object>) buttons.get(page);
    }

    Object add(Object page, String label, Consumer<Object> click) throws ReflectiveOperationException {
        Object control = button.newInstance(Math.max(4, width.getInt(page) - 116), label, click);
        controls(page).add(control);
        return control;
    }
}
