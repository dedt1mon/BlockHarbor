package blockharbor.lan;

import java.lang.invoke.MethodHandle;
import java.lang.invoke.MethodHandles;
import java.lang.invoke.MethodType;
import java.util.Properties;

/** No server command, system URI or clipboard action is needed to open the picker. */
final class ClientBindings {
    private static final MethodHandles.Lookup PUBLIC = MethodHandles.publicLookup();
    private final Properties names;
    private final ClassLoader loader;
    private final MethodHandle literal, append, paint, underline, setStyle, withClick, getClick;
    private final MethodHandle newClick, getStyle, style, screen, gui, player, display;
    private final Object green;
    private final Class<?> title, chatScreen;
    private final MethodHandle keyDown;
    final MethodHandle server, published, port;
    final GuestJoin guest;

    private Class<?> type(String key) throws ClassNotFoundException {
        return Class.forName(names.getProperty(key), false, loader);
    }

    private MethodHandle method(String owner, String name, Class<?> result, Class<?>... params)
            throws ReflectiveOperationException {
        return PUBLIC.findVirtual(type(owner), names.getProperty(name), MethodType.methodType(result, params));
    }

    private MethodHandle field(String key, String name, Class<?> type) throws ReflectiveOperationException {
        return PUBLIC.findGetter(type(key), names.getProperty(name), type);
    }

    private Object constant(String key, String name) throws Throwable {
        return PUBLIC.findStaticGetter(type(key), names.getProperty(name), type(key)).invoke();
    }

    ClientBindings(Properties names, ClassLoader loader) throws Throwable {
        this.names = names;
        this.loader = loader;
        guest = GuestJoin.create(names, loader);
        Class<?> component = type("Component");
        title = type("TitleScreen");
        server = method("Minecraft", "server", type("IntegratedServer"));
        if (names.containsKey("share")) {
            // Older clients return a LAN address or a success flag instead of exposing getPort().
            published = port = null;
            player = MethodHandles.filterReturnValue(field("Minecraft", "hud", type("Hud")),
                    method("Hud", "chat", type("Chat")));
            display = method("Chat", "display", void.class, component);
        } else {
            player = field("Minecraft", "player", type("LocalPlayer"));
            published = method("IntegratedServer", "published", boolean.class);
            port = method("IntegratedServer", "port", int.class);
            display = names.containsKey("display")
                    ? MethodHandles.insertArguments(method("LocalPlayer", "display", void.class, component, boolean.class), 2, false)
                    : PUBLIC.findVirtual(type("LocalPlayer"), "sendSystemMessage", MethodType.methodType(void.class, component));
        }
        if (names.containsKey("screen")) {
            gui = null;
            screen = field("Minecraft", "screen", type("Screen"));
        } else {
            Class<?> hud = Class.forName("net.minecraft.client.gui.Gui", false, loader);
            gui = PUBLIC.findGetter(type("Minecraft"), "gui", hud);
            screen = PUBLIC.findVirtual(hud, "screen", MethodType.methodType(type("Screen")));
        }
        if (names.containsKey("ChatScreen")) {
            // Before 1.8 the chat has no generic handleComponentClicked method.
            chatScreen = type("ChatScreen");
            keyDown = PUBLIC.findStatic(Class.forName("org.lwjgl.input.Keyboard", false, loader),
                    "isKeyDown", MethodType.methodType(boolean.class, int.class));
            literal = component == String.class ? MethodHandles.identity(String.class)
                    : PUBLIC.findConstructor(type("TextComponent"), MethodType.methodType(void.class, String.class));
            append = paint = underline = setStyle = withClick = getClick = newClick = getStyle = style = null;
            green = null;
            return;
        }
        chatScreen = null;
        keyDown = null;
        type("clickOwner");
        Class<?> text = type("textType"), st = type("Style"), event = type("ClickEvent");
        literal = names.containsKey("literal")
                ? PUBLIC.findStatic(component, names.getProperty("literal"), MethodType.methodType(text, String.class))
                : PUBLIC.findConstructor(type("TextComponent"), MethodType.methodType(void.class, String.class));
        append = method("textType", "append", text, component);
        setStyle = method("textType", "setStyle", text, st);
        getStyle = names.containsKey("getStyle") ? method("Component", "getStyle", st) : null;
        style = getStyle == null ? MethodHandles.constant(st, constant("Style", "empty"))
                : PUBLIC.findConstructor(st, MethodType.methodType(void.class));
        green = constant("ChatFormatting", "green");
        paint = method("Style", "color", st, type("ChatFormatting"));
        underline = names.containsKey("underline") ? method("Style", "underline", st, Boolean.class) : null;
        withClick = method("Style", "withClick", st, event);
        getClick = method("Style", "getClick", event);
        newClick = names.containsKey("action")
                ? PUBLIC.findConstructor(event, MethodType.methodType(void.class, type("action"), String.class))
                        .bindTo(constant("action", "suggest"))
                : PUBLIC.findConstructor(type("suggestType"), MethodType.methodType(void.class, String.class));
    }

    int publishedPort(Object world) throws Throwable {
        if (world == null) return 0;
        if (published == null) return LanAgent.publishedPort(world);
        return (boolean) published.invoke(world) ? (int) port.invoke(world) : 0;
    }

    boolean inviteKey(Object client, boolean backup) throws Throwable {
        return chatScreen != null && chatScreen.isInstance(screen.invoke(client)) && (boolean) keyDown.invoke(backup ? 65 : 66);
    }

    Object currentScreen(Object client) throws Throwable {
        return screen.invoke(gui == null ? client : gui.invoke(client));
    }

    boolean title(Object current) { return title.isInstance(current); }

    Object player(Object client) throws Throwable { return player.invoke(client); }

    Object event(Object clicked) throws Throwable {
        return getClick.invoke(getStyle == null ? clicked : getStyle.invoke(clicked));
    }

    // A receipt can select a built-in message, never supply text for the chat.
    enum Problem {
        UNKNOWN("", "Нет связи со Steam.", "Cannot reach Steam."),
        LOGIN("login-required", "Войди в Steam.", "Sign in to Steam."),
        CLIENT("steam-client-not-running", "BlockHarbor не видит клиент Steam.",
                "BlockHarbor cannot detect the Steam client."),
        INIT("initialization-failed", "Не удалось установить соединение со Steam.",
                "Could not establish a Steam connection."),
        MISSING("helper-missing", "Отсутствует компонент связи со Steam.", "The Steam connector is missing."),
        INTEGRITY("integrity-error", "Компонент связи со Steam не прошёл проверку.",
                "The Steam connector failed its integrity check."),
        DISCONNECTED("disconnected", "Связь со Steam прервалась.", "The Steam connection was lost."),
        BUSY("helper-busy", "Компонент связи со Steam занят.", "The Steam connector is busy."),
        UNSUPPORTED("unsupported-platform", "Эта платформа не поддерживает подключение через Steam.",
                "Steam connections are unavailable on this platform.");

        final String code, ru, en;
        Problem(String code, String ru, String en) {
            this.code = code;
            this.ru = ru;
            this.en = en;
        }

        static Problem forCode(String code) {
            for (Problem reason : values()) if (reason.code.equals(code)) return reason;
            return null;
        }
    }

    Object show(Object target, int portNumber, boolean russian, Problem problem) throws Throwable {
        if (problem != null) {
            String warning = russian
                    ? "Мир пока доступен только в локальной сети. " + problem.ru + " BlockHarbor повторит попытку автоматически."
                    : "The world is currently open to LAN only. " + problem.en + " BlockHarbor will retry automatically.";
            display.invoke(target, literal.invoke(warning));
            return null;
        }
        String label = russian ? "[Пригласить друзей Steam]" : "[Invite Steam friends]";
        String prefix = (russian ? "Мир открыт для друзей Steam · порт " : "Open to Steam friends · port ")
                + portNumber + "  ";
        if (chatScreen != null) {
            String key = russian ? "§a[F8 в чате · Пригласить друзей Steam]" : "§a[F8 in chat · Invite Steam friends]";
            display.invoke(target, literal.invoke(prefix + key));
            return null;
        }
        return link(target, prefix, label);
    }

    Object showBackup(Object target, boolean russian) throws Throwable {
        String prefix = russian ? "Оверлей Steam недоступен. Включи его в Steam и перезапусти игру. "
                : "Steam overlay unavailable. Enable it in Steam and restart the game. ";
        if (chatScreen != null) {
            String key = russian ? "§a[F7 в чате · Список BlockHarbor]" : "§a[F7 in chat · BlockHarbor friends]";
            display.invoke(target, literal.invoke(prefix + key));
            return null;
        }
        return link(target, prefix, russian ? "[Список BlockHarbor]" : "[BlockHarbor friends]");
    }

    private Object link(Object target, String prefix, String label) throws Throwable {
        Object link = literal.invoke(label);
        // An inert empty suggestion. Only this exact event instance is accepted.
        Object event = newClick.invoke("");
        Object paintStyle = paint.invoke(style.invoke(), green);
        if (underline != null) paintStyle = underline.invoke(paintStyle, Boolean.TRUE);
        setStyle.invoke(link, withClick.invoke(paintStyle, event));
        Object line = append.invoke(literal.invoke(prefix), link);
        display.invoke(target, line);
        return event;
    }
}
