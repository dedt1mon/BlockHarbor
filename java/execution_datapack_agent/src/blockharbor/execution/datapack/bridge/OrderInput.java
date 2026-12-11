package blockharbor.execution.datapack.bridge;

import java.nio.ByteBuffer;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/** Strict bounded JSON qualification; it neither resolves names nor changes Paxi discovery. */
public final class OrderInput {
    private final String text;
    private int cursor;

    private OrderInput(String text) { this.text = text; }

    public static List<String> names(byte[] raw, List<DatapackDescriptor.Pack> packs) throws Exception {
        if (raw == null || raw.length == 0 || raw.length > DatapackDescriptor.MAX_ORDER
                || packs == null || packs.isEmpty() || packs.size() > DatapackDescriptor.MAX_SELECTED) throw invalid();
        String text = StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(raw)).toString();
        Set<String> selected = new HashSet<>();
        for (DatapackDescriptor.Pack pack : packs) {
            if (!DatapackDescriptor.selectedPath(pack.relative())) throw invalid();
            selected.add(pack.relative().substring("config/paxi/datapacks/".length()));
        }
        OrderInput parser = new OrderInput(text);
        parser.take('{');
        if (!parser.string().equals("loadOrder")) throw invalid();
        parser.take(':'); parser.take('[');
        List<String> result = new ArrayList<>();
        Set<String> seen = new HashSet<>();
        if (!parser.at(']')) {
            for (;;) {
                String name = parser.string();
                if (!selected.contains(name) || !seen.add(name) || result.size() >= DatapackDescriptor.MAX_SELECTED) throw invalid();
                result.add(name);
                if (parser.at(']')) break;
                parser.take(',');
            }
        }
        parser.take(']'); parser.take('}'); parser.space();
        if (parser.cursor != text.length()) throw invalid();
        return List.copyOf(result);
    }

    private void space() {
        while (cursor < text.length() && " \t\r\n".indexOf(text.charAt(cursor)) >= 0) cursor++;
    }

    private boolean at(char value) { space(); return cursor < text.length() && text.charAt(cursor) == value; }

    private void take(char value) {
        if (!at(value)) throw invalid();
        cursor++;
    }

    private String string() {
        take('"');
        StringBuilder value = new StringBuilder();
        boolean ended = false;
        while (cursor < text.length()) {
            char current = text.charAt(cursor++);
            if (current == '"') { ended = true; break; }
            if (current < 32) throw invalid();
            if (current == '\\') {
                if (cursor >= text.length()) throw invalid();
                char escape = text.charAt(cursor++);
                current = switch (escape) {
                    case '"', '\\', '/' -> escape;
                    case 'b' -> '\b';
                    case 'f' -> '\f';
                    case 'n' -> '\n';
                    case 'r' -> '\r';
                    case 't' -> '\t';
                    case 'u' -> unicode();
                    default -> throw invalid();
                };
            }
            value.append(current);
            if (value.length() > 1024) throw invalid();
        }
        if (!ended) throw invalid();
        String result = value.toString();
        if (result.codePoints().anyMatch(c -> c >= 0xD800 && c <= 0xDFFF)) throw invalid();
        return result;
    }

    private char unicode() {
        if (text.length() - cursor < 4) throw invalid();
        int value = 0;
        for (int i = 0; i < 4; i++) {
            char c = text.charAt(cursor++);
            int digit = c >= '0' && c <= '9' ? c - '0' : c >= 'a' && c <= 'f' ? c - 'a' + 10
                    : c >= 'A' && c <= 'F' ? c - 'A' + 10 : -1;
            if (digit < 0) throw invalid();
            value = (value << 4) | digit;
        }
        return (char) value;
    }

    private static IllegalArgumentException invalid() { return new IllegalArgumentException("Unqualified Paxi ordering input"); }
}
