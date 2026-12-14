package blockharbor.join.bridge;

import java.nio.ByteBuffer;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Bounded JSON for one private IPC channel; duplicate members are rejected. */
final class Json {
    private final String text;
    private int index, values;
    private Json(String text) { this.text = text; }
    static Map<String, Object> object(byte[] raw) throws Exception {
        return object(raw, 32768);
    }
    static Map<String, Object> object(byte[] raw, int maximum) throws Exception {
        if (maximum < 1 || maximum > 65536 || raw.length == 0 || raw.length > maximum) throw bad();
        String s = StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT).decode(ByteBuffer.wrap(raw)).toString();
        Json p = new Json(s); Object value = p.value(0); p.space();
        if (p.index != s.length()) throw bad();
        return map(value);
    }
    static Map<String, Object> map(Object value) {
        if (!(value instanceof Map<?, ?> raw)) throw bad();
        Map<String, Object> result = new LinkedHashMap<>();
        for (Map.Entry<?, ?> entry : raw.entrySet()) {
            if (!(entry.getKey() instanceof String key)) throw bad(); result.put(key, entry.getValue());
        }
        return result;
    }
    static String string(Object value) { if (!(value instanceof String text)) throw bad(); return text; }
    static long number(Object value) { if (!(value instanceof Long number)) throw bad(); return number; }
    private Object value(int depth) {
        space(); if (++values > 1024 || depth > 8 || index == text.length()) throw bad();
        char c = text.charAt(index);
        if (c == '"') return string();
        if (c == '{') {
            index++; space(); Map<String, Object> result = new LinkedHashMap<>();
            if (take('}')) return result;
            do {
                space(); if (index == text.length() || text.charAt(index) != '"') throw bad();
                String key = string(); space(); if (!take(':') || result.containsKey(key)) throw bad();
                result.put(key, value(depth + 1)); space(); if (take('}')) return result;
            } while (take(',')); throw bad();
        }
        if (c == '[') {
            index++; space(); List<Object> result = new ArrayList<>(); if (take(']')) return result;
            do { result.add(value(depth + 1)); space(); if (take(']')) return result; } while (take(',')); throw bad();
        }
        if (text.startsWith("true", index)) { index += 4; return Boolean.TRUE; }
        if (text.startsWith("false", index)) { index += 5; return Boolean.FALSE; }
        if (text.startsWith("null", index)) { index += 4; return null; }
        int start = index; if (take('-') && index == text.length()) throw bad();
        if (take('0')) { if (index < text.length() && Character.isDigit(text.charAt(index))) throw bad(); }
        else { int digits = index; while (index < text.length() && text.charAt(index) >= '0' && text.charAt(index) <= '9') index++; if (digits == index) throw bad(); }
        try { return Long.valueOf(text.substring(start, index)); } catch (NumberFormatException e) { throw bad(); }
    }
    private String string() {
        index++; StringBuilder b = new StringBuilder();
        while (index < text.length()) {
            char c = text.charAt(index++); if (c == '"') {
                for (int i = 0; i < b.length(); i++) {
                    char x = b.charAt(i);
                    if (Character.isHighSurrogate(x)) { if (++i == b.length() || !Character.isLowSurrogate(b.charAt(i))) throw bad(); }
                    else if (Character.isLowSurrogate(x)) throw bad();
                }
                return b.toString();
            }
            if (c < 32) throw bad();
            if (c == '\\') {
                if (index == text.length()) throw bad(); c = text.charAt(index++);
                c = switch (c) {
                    case '"', '\\', '/' -> c; case 'b' -> '\b'; case 'f' -> '\f'; case 'n' -> '\n'; case 'r' -> '\r'; case 't' -> '\t';
                    case 'u' -> { if (index + 4 > text.length()) throw bad(); String hex = text.substring(index, index + 4); if (!hex.matches("[0-9a-fA-F]{4}")) throw bad(); index += 4; yield (char) Integer.parseInt(hex, 16); }
                    default -> throw bad();
                };
            }
            b.append(c); if (b.length() > 8192) throw bad();
        }
        throw bad();
    }
    private void space() { while (index < text.length() && " \n\r\t".indexOf(text.charAt(index)) >= 0) index++; }
    private boolean take(char c) { if (index < text.length() && text.charAt(index) == c) { index++; return true; } return false; }
    static byte[] encode(Object value) { return write(value).getBytes(StandardCharsets.UTF_8); }
    static String write(Object value) {
        if (value == null) return "null";
        if (value instanceof Boolean || value instanceof Number) return value.toString();
        if (value instanceof String s) {
            StringBuilder b = new StringBuilder("\"");
            for (int i = 0; i < s.length(); i++) { char c = s.charAt(i); if (c == '"' || c == '\\') b.append('\\').append(c); else if (c < 32) b.append(String.format("\\u%04x", (int) c)); else b.append(c); }
            return b.append('"').toString();
        }
        if (value instanceof Map<?, ?> m) { List<String> result = new ArrayList<>(); for (Map.Entry<?, ?> e : m.entrySet()) result.add(write(e.getKey()) + ":" + write(e.getValue())); return "{" + String.join(",", result) + "}"; }
        if (value instanceof List<?> list) { List<String> result = new ArrayList<>(); for (Object x : list) result.add(write(x)); return "[" + String.join(",", result) + "]"; }
        throw bad();
    }
    private static IllegalArgumentException bad() { return new IllegalArgumentException("Invalid private join JSON"); }
}
