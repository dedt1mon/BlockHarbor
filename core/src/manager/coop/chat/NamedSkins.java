package org.blockharbor.widget;

import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.util.function.Supplier;
import org.blockharbor.widget.LegacySkins.Pixels;

/** Vanilla 1.20.2 through 26.x. The dedicated PlayerInfo skin lookup belongs to one client
 * row. Each row gets its own texture, without replacing a default player
 * resource. No profile properties, session state or network URLs are used. */
final class NamedSkins {
    private final Field lookup;
    private final Method getSkin, cape, elytra, makeSkin, id, setPixel, register, release;
    private final Constructor<?> image, body, texture, oldKey, directRecord;
    private final boolean abgr, labelNeeded;
    private final Object slim, wide;
    private final Method fromImage;
    private int serial;

    NamedSkins(Class<?> info, Class<?> manager, String[] map) throws ReflectiveOperationException {
        ClassLoader loader=info.getClassLoader();
        final boolean readable=map.length==3;
        final boolean direct=!readable && map[17].equals("-");
        lookup=info.getDeclaredField(readable ? "skinLookup" : map[4]);
        if (lookup.getType()!=Supplier.class) throw new NoSuchFieldException();
        lookup.setAccessible(true);
        getSkin=info.getMethod(readable ? "getSkin" : map[5]);
        Class<?> skin=getSkin.getReturnType();
        cape=skin.getMethod(readable ? "cape" : direct ? "c" : "b");
        elytra=skin.getMethod(readable ? "elytra" : direct ? "d" : "c");
        Class<?> type=skin.getMethod(readable ? "model" : direct ? "e" : "d").getReturnType();
        slim=type.getField(readable ? "SLIM" : "a").get(null);
        wide=type.getField(readable ? "WIDE" : "b").get(null);
        Class<?> identifier=loader.loadClass(readable ? "net.minecraft.resources.Identifier" : map[13]);
        id=!readable && map[14].equals("-") ? null : identifier.getMethod(
                readable ? "fromNamespaceAndPath" : map[14],String.class,String.class);
        oldKey=id==null ? identifier.getConstructor(String.class,String.class) : null;
        if (direct) {
            // Before 1.21.9 a skin carried the texture identifier directly.
            // Leave its optional legacy URL empty, and always unsigned.
            directRecord=skin.getConstructor(identifier,String.class,identifier,identifier,type,boolean.class);
            makeSkin=null;
            body=null;
        } else {
            directRecord=null;
            Class<?> asset=skin.getMethod(readable ? "body" : "a").getReturnType();
            makeSkin=skin.getMethod(readable ? "insecure" : "a",asset,asset,asset,type);
            body=loader.loadClass(readable ? "net.minecraft.core.ClientAsset$ResourceTexture" : map[17])
                    .getConstructor(identifier,identifier);
        }
        Class<?> nativeImage=loader.loadClass(readable ? "com.mojang.blaze3d.platform.NativeImage" : map[8]);
        image=nativeImage.getConstructor(int.class,int.class,boolean.class);
        setPixel=nativeImage.getMethod(readable ? "setPixel" : map[9],int.class,int.class,int.class);
        abgr=!readable && map[15].equals("abgr");
        labelNeeded=readable || map[16].equals("label");
        release=manager.getMethod(readable ? "release" : map[11],identifier);
        String render="net.minecraft.client.renderer.texture.";
        Class<?> provider=null;
        if (readable) {
            try { provider=loader.loadClass(render+"ExternalTextureProvider"); }
            catch (ClassNotFoundException unavailable) { /* 26.1–26.3 */ }
        }
        if (provider!=null) {
            Class<?> resources=loader.loadClass(render+"TextureResources");
            fromImage=resources.getMethod("from2dImage",Supplier.class,nativeImage);
            texture=provider.getConstructor(resources);
            register=manager.getMethod("registerProvider",identifier,loader.loadClass(render+"TextureProvider"));
        } else {
            fromImage=null;
            Class<?> dynamic=loader.loadClass(readable ? render+"DynamicTexture" : map[7]);
            texture=labelNeeded ? dynamic.getConstructor(Supplier.class,nativeImage)
                    : dynamic.getConstructor(nativeImage);
            register=manager.getMethod(readable ? "register" : map[10],identifier,
                    loader.loadClass(readable ? render+"AbstractTexture" : map[12]));
        }
    }

    private static void dispose(Object obj) throws ReflectiveOperationException {
        if (obj!=null) obj.getClass().getMethod("close").invoke(obj);
    }

    final class Entry {
        private final Object key, tm, info, resources, capeKey, capeResources;
        private final Supplier<Object> selection;
        private Object previous;

        Entry(Object player, Object manager, Pixels pixels) throws ReflectiveOperationException {
            tm=manager;
            info=player;
            key=nextKey();
            capeKey=pixels.cape==null ? null : nextKey();
            // Preview entries belong to this temporary widget, never to PlayerInfo.
            Object original=info==null ? null : getSkin.invoke(info);
            Object wings=original==null ? null : elytra.invoke(original);
            // Apply only the cape assigned to this player. Retain the original
            // cape for other players and preserve independent elytra assets.
            Object back=capeKey==null ? (original==null ? null : cape.invoke(original)) : directRecord!=null
                    ? capeKey : body.newInstance(capeKey,capeKey);
            Object model="slim".equals(pixels.type) ? slim : wide;
            Object custom=directRecord!=null
                    ? directRecord.newInstance(key,null,back,wings,model,false)
                    : makeSkin.invoke(null,body.newInstance(key,key),back,wings,model);
            selection=()->custom;
            resources=upload(key,pixels.pixels,pixels.width);
            try {
                if (info==null && capeKey!=null) {
                    // Vanilla's player widget draws only the body. The separate
                    // cape swatch shows the actual back panel (UV 1..11,1..17).
                    int[] panel=new int[10*16];
                    for (int y=0;y<16;y++) System.arraycopy(pixels.cape,(y+1)*64+1,panel,y*10,10);
                    capeResources=upload(capeKey,panel,10);
                } else capeResources=capeKey==null ? null : upload(capeKey,pixels.cape,pixels.capeWidth);
            } catch (ReflectiveOperationException | RuntimeException err) {
                free(key,resources);
                throw err;
            }
            try { if (info!=null) bind(); }
            catch (IllegalAccessException err) { releaseTexture(); throw err; }
        }

        private Object nextKey() throws ReflectiveOperationException {
            String path=(info==null?"wardrobe/":"player/")+(++serial);
            return id!=null ? id.invoke(null,"blockharbor",path) : oldKey.newInstance("blockharbor",path);
        }

        private Object upload(Object key,int[] pixels,int width) throws ReflectiveOperationException {
            Supplier<String> label=()->"BlockHarbor player skin";
            Object owned=image.newInstance(width,pixels.length/width,false);
            Object handle=null;
            try {
                Pixels.fill(setPixel,owned,width,pixels,abgr);
                if (fromImage!=null) {
                    // In 26.4 the provider borrows GPU resources. Minecraft's
                    // external texture manager does not close their owner.
                    handle=fromImage.invoke(null,label,owned);
                    register.invoke(tm,key,texture.newInstance(handle));
                    Object keeper=handle;
                    handle=null;
                    return keeper;
                } else {
                    // In 26.1 DynamicTexture owns the image, and the manager
                    // assumes ownership of that texture on registration.
                    handle=labelNeeded ? texture.newInstance(label,owned) : texture.newInstance(owned);
                    owned=null;
                    register.invoke(tm,key,handle);
                    handle=null;
                    return null;
                }
            } finally {
                dispose(owned);
                dispose(handle);
            }
        }

        Supplier<Object> preview() { return selection; }
        Object previewCape() { return capeKey; }
        void bind() throws IllegalAccessException {
            Object current=lookup.get(info);
            if (current!=selection) {
                previous=current;
                lookup.set(info,selection);
            }
        }
        private void releaseTexture() throws ReflectiveOperationException {
            try { free(key,resources); }
            finally { if (capeKey!=null) free(capeKey,capeResources); }
        }
        private void free(Object key,Object resources) throws ReflectiveOperationException {
            try { release.invoke(tm,key); }
            finally { dispose(resources); }
        }
        void close() throws ReflectiveOperationException {
            try { if (info!=null && lookup.get(info)==selection) lookup.set(info,previous); }
            finally { releaseTexture(); }
        }
    }
}
