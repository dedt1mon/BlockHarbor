package blockharbor.execution.config.bridge;

import java.io.ByteArrayOutputStream;
import java.io.DataOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Map;

/** A bounded typed digest of accepted selected values; never a public payload. */
public final class SelectedConfigValues {
    private SelectedConfigValues() { }
    public static String digest(Object value, Class<?> nightConfig) throws Exception {
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        try (DataOutputStream out = new DataOutputStream(bytes)) {
            new Encoder(out,bytes,nightConfig).value(value,0);
        }
        return ConfigBridge.sha256(bytes.toByteArray());
    }
    private static final class Encoder {
        final DataOutputStream out; final ByteArrayOutputStream bytes; final Class<?> nightConfig;
        final IdentityHashMap<Object,Boolean> active = new IdentityHashMap<>(); int nodes;
        Encoder(DataOutputStream out, ByteArrayOutputStream bytes, Class<?> nightConfig) {
            this.out=out; this.bytes=bytes; this.nightConfig=nightConfig;
        }
        void value(Object value, int depth) throws Exception {
            if (++nodes>4096 || depth>16 || bytes.size()>SelectedConfigDescriptor.MAX_FILE) throw SelectedConfigDescriptor.invalid();
            if (value instanceof Boolean bool) { out.writeByte(1);out.writeBoolean(bool); }
            else if (value instanceof String text) { out.writeByte(2); string(text); }
            else if (value instanceof Byte || value instanceof Short || value instanceof Integer || value instanceof Long) {
                out.writeByte(3);out.writeLong(((Number)value).longValue());
            } else if (value instanceof Float || value instanceof Double) {
                double d=((Number)value).doubleValue();if(!Double.isFinite(d))throw SelectedConfigDescriptor.invalid();
                out.writeByte(4);out.writeLong(Double.doubleToLongBits(d));
            } else {
                if(value==null || active.put(value,Boolean.TRUE)!=null)throw SelectedConfigDescriptor.invalid();
                try {
                    if(value instanceof List<?> list) {
                        if(list.size()>4096)throw SelectedConfigDescriptor.invalid();
                        out.writeByte(5);out.writeInt(list.size());for(Object item:list)value(item,depth+1);
                    } else {
                        Object raw = nightConfig!=null && nightConfig.isInstance(value)
                                ? nightConfig.getMethod("valueMap").invoke(value) : value;
                        if(!(raw instanceof Map<?,?> map) || map.size()>4096)throw SelectedConfigDescriptor.invalid();
                        List<String> keys=new ArrayList<>();
                        for(Object key:map.keySet()) { if(!(key instanceof String s))throw SelectedConfigDescriptor.invalid();keys.add(s); }
                        keys.sort(Comparator.naturalOrder());out.writeByte(6);out.writeInt(keys.size());
                        for(String key:keys) {string(key);value(map.get(key),depth+1);}
                    }
                } finally {active.remove(value);}
            }
            if(bytes.size()>SelectedConfigDescriptor.MAX_FILE)throw SelectedConfigDescriptor.invalid();
        }
        void string(String text)throws Exception {
            byte[] data=text.getBytes(StandardCharsets.UTF_8);
            if(data.length>65536 || !StandardCharsets.UTF_8.newDecoder().decode(java.nio.ByteBuffer.wrap(data)).toString().equals(text))throw SelectedConfigDescriptor.invalid();
            out.writeInt(data.length);out.write(data);
        }
    }
}
