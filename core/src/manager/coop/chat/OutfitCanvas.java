package org.blockharbor.widget;

import java.lang.reflect.*;
import java.util.function.Supplier;
import org.blockharbor.widget.LegacySkins.Pixels;

/** A single temporary dynamic texture. Bounded by 128x224, client-thread only.
 * Re-upload when the model moves, never replace a player's real game texture. */
final class OutfitCanvas {
    private final Constructor<?> image,texture,canvas;
    private final Method setPixel,register,release,upload;
    private final Object tm;
    private final boolean label,abgr;
    private final Method createView,xPos,yPos;
    private final Object resource;
    private Object key,handle,frame;
    private OutfitModel player;
    // Use fixed orientations, including the original front pose. No timer or
    // interpolation between frames: the low-resolution UV edges must not wobble.
    private int orientation, requested;

    OutfitCanvas(Object manager,Class<?> view,Class<?> click,String[] map,String method)
            throws ReflectiveOperationException {
        tm=manager;
        ClassLoader cl=view.getClassLoader();
        Class<?> raw=cl.loadClass(map[8]);
        Class<?> dynamic=cl.loadClass(map[7]);
        Class<?> i=int.class;
        image=raw.getConstructor(i,i,boolean.class);
        Constructor<?> ctor;
        try { ctor=dynamic.getConstructor(raw); }
        catch (NoSuchMethodException e) { ctor=dynamic.getConstructor(Supplier.class,raw); }
        texture=ctor;
        label=texture.getParameterCount()==2;
        upload=dynamic.getMethod(method);
        boolean fabric="intermediary".equals(map[0]), srg="srg".equals(map[0]);
        Method put;
        try { put=raw.getMethod(map[9],i,i,i); }
        catch (NoSuchMethodException e) {
            put=raw.getMethod(fabric?"method_61941":srg?"m_355487_":"setPixel",i,i,i);
        }
        setPixel=put;
        abgr=put.getName().equals(map[9]);
        Method old=null;
        try { old=tm.getClass().getMethod(map[10],String.class,dynamic); }
        catch(NoSuchMethodException e) { /* ResourceLocation registration from 1.21.2 */ }
        Class<?> id;
        if(old!=null) {
            register=old;
            id=register.getReturnType();
            resource=null;
        } else {
            Class<?> type;
            try { type=cl.loadClass(fabric?"net.minecraft.class_2960":"net.minecraft.resources.ResourceLocation"); }
            catch(ClassNotFoundException e) { type=cl.loadClass("net.minecraft.resources.Identifier"); }
            id=type;
            Method make=id.getMethod(fabric?"method_60655":srg?(id.getName().endsWith("Identifier")?
                    "m_445280_":"m_339182_"):"fromNamespaceAndPath",String.class,String.class);
            resource=make.invoke(null,"blockharbor","wardrobe/"+java.util.UUID.randomUUID().toString());
            Class<?> parent=cl.loadClass(fabric?"net.minecraft.class_1044":"net.minecraft.client.renderer.texture.AbstractTexture");
            register=tm.getClass().getMethod(fabric?"method_4616":srg?"m_118495_":"register",id,parent);
        }
        release=tm.getClass().getMethod(map[11],id);
        Constructor<?> oldView=null;
        try { oldView=view.getConstructor(i,i,i,i,i,i,i,id,i,i,click); }
        catch(NoSuchMethodException e) { /* 1.20.2 changed ImageButton to use a sprite atlas. */ }
        canvas=oldView;
        if(canvas==null) {
            Class<?> imageView=cl.loadClass(fabric?"net.minecraft.class_8208":"net.minecraft.client.gui.components.ImageWidget");
            createView=imageView.getMethod(fabric?"method_52721":srg?"m_295223_":"texture",i,i,id,i,i);
            xPos=imageView.getMethod(fabric?"method_46421":srg?"m_252865_":"setX",i);
            yPos=imageView.getMethod(fabric?"method_46419":srg?"m_253211_":"setY",i);
        } else {
            createView=xPos=yPos=null;
        }
    }

    private void repaint() throws ReflectiveOperationException {
        player.draw(-.41+orientation*(Math.PI/2.),0.);
        Pixels.fill(setPixel,frame,player.width,player.rgba,abgr);
    }

    // Only the native ImageButton callback can request a new view. Sprite-only
    // widgets just keep their first frame. Upload on the client thread.
    void applyTurn() throws ReflectiveOperationException {
        if (handle==null || orientation==requested) return;
        orientation=requested;
        repaint();
        upload.invoke(handle);
    }

    Object open(int x,int y,int w,int h,Pixels pixels,Class<?> click) throws ReflectiveOperationException {
        player=new OutfitModel(w,h,pixels);
        orientation=requested=0;
        frame=image.newInstance(w,h,false);
        repaint();
        Supplier<String> name=()->"BlockHarbor wardrobe";
        handle=label?texture.newInstance(name,frame):texture.newInstance(frame);
        if(resource==null) {
            key=register.invoke(tm,"blockharbor_wardrobe",handle);
        } else {
            register.invoke(tm,resource,handle);
            key=resource;
        }
        if(canvas==null) {
            Object view=createView.invoke(null,w,h,key,w,h);
            xPos.invoke(view,x);
            yPos.invoke(view,y);
            return view;
        }
        Object instance=handle;
        Object press=Proxy.newProxyInstance(click.getClassLoader(),new Class<?>[]{click},(proxy,m,args)->{
            if(m.getDeclaringClass()==Object.class) {
                if("equals".equals(m.getName())) return proxy==args[0];
                if("hashCode".equals(m.getName())) return System.identityHashCode(proxy);
                return "BlockHarbor model";
            }
            if(handle==instance && m.getReturnType()==void.class && args!=null && args.length==1)
                requested=(requested+1)&3;
            return null;
        });
        return canvas.newInstance(x,y,w,h,0,0,0,key,w,h,press);
    }

    void close() throws ReflectiveOperationException {
        try {
            if(key!=null) release.invoke(tm,key);
            else if(handle!=null) handle.getClass().getMethod("close").invoke(handle);
            else if(frame!=null) frame.getClass().getMethod("close").invoke(frame);
        } finally {
            frame=null;
            handle=null;
            player=null;
            key=null;
        }
    }
}
