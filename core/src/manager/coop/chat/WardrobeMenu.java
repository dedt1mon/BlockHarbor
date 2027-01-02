package org.blockharbor.widget;

import java.io.*;
import java.lang.reflect.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.*;
import java.util.concurrent.Executor;
import java.util.concurrent.atomic.*;
import java.util.function.Supplier;

/**
 * An optional side strip made of vanilla widgets. No screen replacement,
 * render hook or server component. Only the launcher's immutable compact
 * snapshot crosses the boundary. All file access is on the watcher and all
 * window / texture operations run on the Minecraft client executor.
 */
final class WardrobeMenu {
    private static final String GUI="net.minecraft.client.gui.";
    private static final String[] NAMED={
        "named", GUI+"screens.TitleScreen", GUI+"screens.PauseScreen",
        GUI+"components.PlayerSkinWidget", GUI+"components.AbstractWidget",
        GUI+"components.ImageWidget", "getEntityModels", "getOverlay", "height",
        "active", "getX","getY","getWidth","getHeight","setX","setY"
    };

    private static final String FAB="net.minecraft.class_";
    private static final String[] SRG={
        "srg", GUI+"screens.TitleScreen", GUI+"screens.PauseScreen", "-",
        GUI+"components.AbstractWidget", GUI+"components.ImageButton",
        "m_117985_", "m_91265_", "f_96544_", "f_93623_", "m_252754_", "m_252907_",
        "m_5711_", "m_93694_", "-", "-"
    };
    private static final String[] INTERMEDIARY={
        "intermediary", FAB+"442", FAB+"433", "-", FAB+"339", FAB+"344",
        "method_4524", "method_18506", "field_22790", "field_22763", "method_46426",
        "method_46427", "method_25368", "method_25364", "-", "-"
    };
    private static final String[] SRG_PIXELS={
        "srg","-","-","-","-","-","m_91097_","net.minecraft.client.renderer.texture.DynamicTexture",
        "com.mojang.blaze3d.platform.NativeImage","m_84988_","m_118490_","m_118513_"
    };
    private static final String[] FAB_PIXELS={
        "intermediary","-","-","-","-","-","method_1531",FAB+"1043",
        FAB+"1011","method_4305","method_4617","method_4615"
    };

    private static final String[] MOJ_PIXELS={
        "official","-","-","-","-","-","getTextureManager","net.minecraft.client.renderer.texture.DynamicTexture",
        "com.mojang.blaze3d.platform.NativeImage","setPixelRGBA","register","release"
    };

    private static void unavailable(Throwable problem) {
        while (problem instanceof InvocationTargetException && problem.getCause()!=null)
            problem=problem.getCause();
        System.err.println("[BlockHarbor] Wardrobe unavailable ("+problem.getClass().getSimpleName()+").");
        int count=0;
        for(StackTraceElement where:problem.getStackTrace()) {
            String type=where.getClassName();
            if (!(type.startsWith("org.blockharbor.widget.") || type.startsWith("net.minecraft."))) continue;
            System.err.println("[BlockHarbor] "+type+"."+where.getMethodName()+":"+where.getLineNumber());
            if (++count==4) break;
        }
        if (problem instanceof NoSuchFieldException || problem instanceof NoSuchMethodException
                || problem instanceof ClassNotFoundException)
            System.err.println("[BlockHarbor] Missing wardrobe API: "+problem.getMessage());
    }

    static final class Outfit {
        final byte[] nonce = new byte[16];
        final int index, size, mode;
        final String name;
        final LegacySkins.Pixels pixels;

        Outfit(DataInputStream in) throws IOException {
            if (in.readInt()!=0x42485731) throw new IOException();
            in.readFully(nonce);
            index=in.readInt();
            size=in.readInt();
            mode=in.readUnsignedByte();
            if (index<0 || index>size || size>4096 || mode>2 || (mode==1 && index==0))
                throw new IOException();
            byte[] text=new byte[in.readUnsignedByte()];
            in.readFully(text);
            name=new String(text,StandardCharsets.UTF_8).replaceAll("[\\p{Cntrl}§]","");
            pixels=new LegacySkins.Pixels(in,false,new int[]{0},new byte[4096]);
            if (in.read()!=-1) throw new IOException();
        }
    }

    static void start(Thread launch, String version, String folder) {
        Thread thread=new Thread(()->{
            try {
                watch(launch,version,Paths.get(folder));
            } catch (Exception | LinkageError error) { unavailable(error); }
        },"BlockHarbor wardrobe");
        thread.setDaemon(true);
        thread.start();
    }

    private static void watch(Thread launch,String version,Path dir) throws Exception {
        Path file=dir.resolve("outfit");
        for (int i=0;!Files.isRegularFile(file,LinkOption.NOFOLLOW_LINKS);i++) {
            if (!launch.isAlive() || i>=120) return;
            Thread.sleep(250);
        }
        boolean named="named".equals(version);
        String[] n=named ? ChatButton.NAMED : ChatButton.vanilla("screen.tsv",version);
        String[] keys=named ? NAMED : ChatButton.vanilla("wardrobe.tsv",version);
        String[] map=LegacySkins.mapping(version);
        WardrobeMenu ui=null;
        while (launch.isAlive() && ui==null) {
            Thread.sleep(250);
            // Do not be the thread which initializes Minecraft or its loader.
            StackTraceElement[] frames=launch.getStackTrace();
            boolean constructing=false;
            for (StackTraceElement f:frames) {
                if ((n[1].equals(f.getClassName()) || (named && f.getClassName().equals(FAB+"310")))
                        && f.getMethodName().startsWith("<")) constructing=true;
            }
            if (constructing) continue;
            for (StackTraceElement frame:frames) {
                String target=frame.getClassName();
                if (!target.equals(n[1]) && !(named && target.equals(FAB+"310"))) continue;
                ClassLoader cl=ChatButton.clientLoader(launch);
                Class<?> game=cl.loadClass(target);
                if (named && target.equals(FAB+"310")) {
                    n=ChatButton.INTERMEDIARY; keys=INTERMEDIARY; map=FAB_PIXELS;
                } else if (named && n==ChatButton.NAMED) {
                    try {
                        game.getMethod("getInstance");
                        // NeoForge named classes before the Identifier rename
                        // have a different player record from 26.x.
                        try {
                            cl.loadClass("net.minecraft.resources.ResourceLocation");
                            keys=NAMED.clone();
                            keys[3]="-";
                            keys[5]=GUI+"components.ImageButton";
                            keys[6]="upload";
                            map=MOJ_PIXELS;
                        } catch(ClassNotFoundException renamed) { /* use native 26.x widget */ }
                    }
                    catch (NoSuchMethodException e) {
                        n=ChatButton.SRG; keys=SRG; map=SRG_PIXELS;
                    }
                }
                Object instance=game.getMethod(n[2]).invoke(null);
                if(instance==null) break;
                // The singleton is visible before the entity model set exists.
                // Do not call through Minecraft's transient resource supplier
                // until the first resource reload has actually completed.
                if (n==ChatButton.NAMED) {
                    try {
                        if (!Boolean.TRUE.equals(game.getMethod("isGameLoadFinished").invoke(instance))) break;
                    } catch (NoSuchMethodException earlier) { /* older named clients */ }
                }
                try {
                    if(game.getMethod("-".equals(keys[3])?map[6]:keys[6]).invoke(instance)==null) break;
                } catch (InvocationTargetException early) {
                    if (early.getCause() instanceof NullPointerException) break;
                    throw early;
                }
                ui=new WardrobeMenu(game,(Executor)instance,n,keys,map);
                break;
            }
        }
        BasicFileAttributes before=null;
        Outfit snapshot=null;
        while (launch.isAlive() && ui!=null && !ui.failed) {
            try {
                byte[] command=ui.outbound.getAndSet(null);
                if (command!=null) {
                    Path temp=Files.createTempFile(dir,"pick-",".tmp");
                    try {
                        Files.write(temp,command,StandardOpenOption.WRITE,LinkOption.NOFOLLOW_LINKS);
                        Files.move(temp,dir.resolve("outfit.pick"));
                    } finally { Files.deleteIfExists(temp); }
                }
                BasicFileAttributes a=Files.readAttributes(file,BasicFileAttributes.class,LinkOption.NOFOLLOW_LINKS);
                if (!a.isRegularFile() || a.size()>25000) throw new IOException();
                if (before==null || a.size()!=before.size()
                        || !a.lastModifiedTime().equals(before.lastModifiedTime())
                        || !Objects.equals(a.fileKey(),before.fileKey())) {
                    try (DataInputStream in=new DataInputStream(new BufferedInputStream(
                            Files.newInputStream(file,LinkOption.NOFOLLOW_LINKS)))) {
                        snapshot=new Outfit(in);
                    }
                    before=a;
                }
            } catch (IOException | RuntimeException error) {
                ui.submit(null);
                return;
            }
            ui.submit(snapshot);
            Thread.sleep(85);
        }
    }

    private final String[] names;
    private final Executor client;
    private final Class<?> title, pause, widget, button, click, component, image;
    private final Constructor<?> model;
    private final Field screen, width, height, active;
    private final Method screenGetter, models, overlay, manager, children, add, remove;
    private final Method getX, getY, getWidth, getHeight, setX, setY;
    private final NamedSkins skins;
    private final OutfitCanvas canvas;
    private final Field oldX,oldY,oldButtons;
    private final AtomicLong queued=new AtomicLong();
    private long serial,posted;
    private boolean emptyPanel;
    private final AtomicReference<byte[]> outbound=new AtomicReference<>();
    private volatile boolean failed;
    private final List<Object> owned=new ArrayList<>();
    private NamedSkins.Entry texture;
    private Outfit shown, pending;
    private Object owner;
    private int anchor, oldWidth, oldHeight, oldSpan, oldSpace;
    private boolean leaving;

    WardrobeMenu(Class<?> game,Executor instance,String[] n,String[] key,String[] map)
            throws ReflectiveOperationException {
        names=n;
        client=instance;
        ClassLoader cl=game.getClassLoader();
        Class<?> base=cl.loadClass(n[5]);
        title=cl.loadClass(key[1]);
        pause=cl.loadClass(key[2]);
        widget=cl.loadClass(key[4]);
        image=cl.loadClass(key[5]);
        boolean projected="-".equals(key[3]);
        models=projected ? null : game.getMethod(key[6]);
        model=projected ? null : cl.loadClass(key[3]).getConstructor(int.class,int.class,models.getReturnType(),Supplier.class);
        Field f;
        Method via=null;
        try { f=game.getField(n[4]); }
        catch (NoSuchFieldException e) {
            f=game.getField("gui");
            via=f.getType().getMethod("screen");
        }
        screen=f;
        screenGetter=via;
        Method block;
        try { block=game.getMethod(key[7]); }
        catch (NoSuchMethodException e) { block=null; }
        overlay=block;
        width=base.getField(n[7]);
        height=base.getField(key[8]);
        children=base.getMethod(n[8]);
        add=base.getDeclaredMethod(n[9],cl.loadClass(n[10]));
        add.setAccessible(true);
        if(n[0].matches("1[.](14|15|16)([.][0-9]+)?")) {
            oldButtons=base.getDeclaredField(n[11]);
            oldButtons.setAccessible(true);
            remove=null;
        } else {
            remove=base.getDeclaredMethod(n[11],cl.loadClass(n[10]));
            remove.setAccessible(true);
            oldButtons=null;
        }
        active=widget.getField(key[9]);
        boolean fields="field".equals(key[14]);
        oldX=fields?widget.getField(key[10]):null;
        oldY=fields?widget.getField(key[11]):null;
        getX=fields?null:widget.getMethod(key[10]);
        getY=fields?null:widget.getMethod(key[11]);
        getWidth=widget.getMethod(key[12]);
        getHeight="-".equals(key[13])?null:widget.getMethod(key[13]);
        setX=projected?null:widget.getMethod(key[14],int.class);
        setY=projected?null:widget.getMethod(key[15],int.class);
        button=cl.loadClass(n[12]);
        click=cl.loadClass(n[13]);
        component=cl.loadClass(n[14]);
        boolean named=map.length==3;
        manager=game.getMethod(named?"getTextureManager":map[6]);
        if (projected) {
            skins=null;
            canvas=new OutfitCanvas(manager.invoke(client),image,click,map,key[6]);
            return;
        }
        canvas=null;
        Class<?> info=game.getMethod(named?"getConnection":map[2]).getReturnType()
                .getMethod(named?"getPlayerInfo":map[3],String.class).getReturnType();
        skins=new NamedSkins(info,manager.getReturnType(),map);
    }

    private void send(Outfit state,int action) {
        if (state==null || pending!=null || failed) return;
        byte[] command=Arrays.copyOf(state.nonce,17);
        command[16]=(byte)action;
        pending=state;
        outbound.set(command);
    }

    private void append(Object element) throws ReflectiveOperationException {
        owned.add(element);
        add.invoke(owner,element);
    }

    private void position(Object element,int x,int y) throws ReflectiveOperationException {
        setX.invoke(element,x);
        setY.invoke(element,y);
        append(element);
    }

    private void control(String label,int action,int x,int y,int w,int h) throws ReflectiveOperationException {
        Outfit state=shown;
        Object target=owner;
        Object handler=Proxy.newProxyInstance(click.getClassLoader(),new Class<?>[]{click},(proxy,m,args)->{
            if (m.getDeclaringClass()==Object.class) {
                if ("equals".equals(m.getName())) return proxy==args[0];
                if ("hashCode".equals(m.getName())) return System.identityHashCode(proxy);
                return "BlockHarbor wardrobe";
            }
            if (action>=0 && m.getReturnType()==void.class && args!=null && args.length==1
                    && owner==target && shown==state && owned.contains(args[0])) {
                // An empty collection is a view of the current player. It is
                // never a fabricated wardrobe item or a request to change it.
                if (action==5 || action==6) {
                    emptyPanel=action==5;
                    oldWidth=-1;
                } else send(state,action);
            }
            return null;
        });
        Object view;
        Class<?> i=int.class;
        if(names[0].startsWith("1.14") || names[0].startsWith("1.15")) {
            view=button.getConstructor(i,i,i,i,String.class,click).newInstance(x,y,w,h,label,handler);
        } else {
            Object text="-".equals(names[16])?component.getMethod(names[15],String.class).invoke(null,label)
                    : component.getClassLoader().loadClass(names[16]).getConstructor(String.class).newInstance(label);
            if("-".equals(names[17])) {
                view=button.getConstructor(i,i,i,i,component,click).newInstance(x,y,w,h,text,handler);
            } else {
                Method make=button.getMethod(names[17],component,click);
                Object builder=make.invoke(null,text,handler);
                Class<?> b=make.getReturnType();
                b.getMethod(names[18],i,i,i,i).invoke(builder,x,y,w,h);
                view=b.getMethod(names[19]).invoke(builder);
            }
        }
        if (action<0) active.setBoolean(view,false);
        append(view);
    }

    private void clean() {
        for (Object element:owned) {
            try {
                if (remove!=null) remove.invoke(owner,element);
                else {
                    ((List<?>)oldButtons.get(owner)).remove(element);
                    ((List<?>)children.invoke(owner)).remove(element);
                }
            }
            catch (Exception | LinkageError ignored) { }
        }
        owned.clear();
        owner=null;
        shown=null;
        if (canvas!=null) {
            try { canvas.close(); }
            catch(Exception | LinkageError ignored) { }
        }
        if (texture!=null) {
            try { texture.close(); }
            catch (Exception | LinkageError ignored) { }
            texture=null;
        }
    }

    private int space(List<?> views,int x,int y,int w,int h) throws ReflectiveOperationException {
        for (Object e:views) {
            if (owned.contains(e) || !widget.isInstance(e)) continue;
            int left=getX==null?oldX.getInt(e):(int)getX.invoke(e);
            int top=getY==null?oldY.getInt(e):(int)getY.invoke(e);
            int eh=getHeight==null?20:(int)getHeight.invoke(e);
            if (left<x+w && left+(int)getWidth.invoke(e)>x && top<y+h && top+eh>y)
                h=Math.min(h,top-y-3);
        }
        return h;
    }

    private void render(Outfit current) throws ReflectiveOperationException {
        if (current==null) { clean(); failed=true; return; }
        if (current!=pending) pending=null;
        Object target=screen.get(client);
        if (screenGetter!=null) target=screenGetter.invoke(target);
        if (owner!=target || shown!=current || current.size!=0) emptyPanel=false;
        if (overlay!=null && overlay.invoke(client)!=null) { clean(); return; }
        if (!title.isInstance(target) && !pause.isInstance(target)) {
            if (owner!=null) leaving=true;
            clean();
            if (leaving && current.mode==1) send(current,0);
            if (pending==null && current.mode!=1) leaving=false;
            return;
        }
        if ((leaving || (owner!=null && owner!=target)) && current.mode==1) {
            leaving=true; clean(); send(current,0); return;
        }
        leaving=false;
        List<?> others=(List<?>)children.invoke(target);
        int sx=width.getInt(target), sy=height.getInt(target);
        int w=Math.min(116,(sx-200)/2-10), h=Math.min(sy-92,226);
        if (others.size()<=owned.size() && others.containsAll(owned) || w<48 || h<140) {
            clean(); return;
        }
        int y=Math.max(58,(sy-h)/2+12);
        // The small language/accessibility buttons protrude into the
        // gutters on compact windows. Prefer a full side, then fit above
        // those buttons or beside them. Never move a native control.
        int x=0, best=0, span=0, room=0;
        for (int candidate=w; candidate>=48; candidate-=25) {
            int side=(sx-200)/2;
            int inset=Math.max(5,(side-candidate)/2-12);
            for (int left:new int[]{sx-candidate-inset,inset,sx-candidate-5,5}) {
                int available=space(others,left,y,candidate,h);
                int score=available*Math.min(candidate,90);
                if (available>=124 && score>best) {
                    x=left; span=candidate; room=available; best=score;
                }
            }
            if (room==h) break;
        }
        if (best==0) { clean(); return; }
        w=span;
        h=room;
        if (owner==target && shown==current && oldWidth==sx && oldHeight==sy
                && oldSpan==w && oldSpace==h && x==anchor && others.containsAll(owned)) {
            if(canvas!=null) canvas.applyTurn();
            return;
        }
        clean();
        owner=target;
        shown=current;
        oldWidth=sx; oldHeight=sy; oldSpan=w; oldSpace=h; anchor=x;
        if(skins!=null) texture=skins.new Entry(null,manager.invoke(client),current.pixels);
        boolean narrow=w<84;
        int controls=emptyPanel?66:current.mode==1?88:22;
        int bodyW=texture==null || texture.previewCape()==null ? w : w-12;
        int bodyH=Math.min(h-controls,2*bodyW);
        int bodyY=y+(h-controls-bodyH)/2;
        if (canvas!=null) {
            append(canvas.open(x,bodyY,bodyW,bodyH,current.pixels,click));
        } else {
            Object body=model.newInstance(bodyW,bodyH,models.invoke(client),texture.preview());
            position(body,x,bodyY);
        }
        if (texture!=null && texture.previewCape()!=null) {
            int scale=w>=88 ? 2 : 1;
            Object id=texture.previewCape();
            Object panel=image.getMethod(names==ChatButton.NAMED?"texture":"a",
                    int.class,int.class,id.getClass(),int.class,int.class)
                    .invoke(null,10*scale,16*scale,id,10*scale,16*scale);
            position(panel,x+w-10*scale,bodyY+2);
        }
        int row=bodyY+bodyH+2;
        String hands="slim".equals(current.pixels.type)?"Slim":"Classic";
        if (!narrow && current.pixels.cape!=null) hands+=" + плащ";
        if (emptyPanel) {
            control(hands,-1,x,row,w,20);
            control(narrow?"Пусто":"Гардероб пуст",-1,x,row+22,w,20);
            control("Назад",6,x,row+44,w,20);
            return;
        }
        if (current.mode!=1) {
            // Legacy buttons don't scroll long captions. Current builds use
            // Minecraft's own scrolling text for the full button name.
            boolean shortLabel=w<76 && "-".equals(names[17]);
            String label=current.mode==2?(shortLabel?"Ещё":"Повторить"):(shortLabel?"Скин":"Сменить скин");
            control(label,current.size==0?5:1,x,row,w,20);
            return;
        }
        int limit=Math.max(3,(w-6)/8);
        String caption=current.name;
        if(caption.codePointCount(0,caption.length())>limit)
            caption=caption.substring(0,caption.offsetByCodePoints(0,limit-1))+"…";
        control(caption,-1,x,row,w,20);
        if (!narrow) {
            control(hands,-1,x,row+22,w,20);
            row+=22;
        }
        int edge=Math.min(21,(w-22)/2);
        String page=current.index+"/"+current.size;
        if(page.length()*6>w-2*edge-2) page=Integer.toString(current.index);
        control("<",current.size>1?2:-1,x,row+22,edge,20);
        control(page,-1,x+edge,row+22,w-2*edge,20);
        control(">",current.size>1?3:-1,x+w-edge,row+22,edge,20);
        if(narrow) {
            control("Надеть",4,x,row+44,w,20);
            control("Назад",0,x,row+66,w,20);
        } else {
            int half=(w-2)/2;
            control("Надеть",4,x,row+44,half,20);
            control("Назад",0,x+half+2,row+44,w-half-2,20);
        }
    }

    void submit(Outfit current) {
        // Minecraft may discard queued work on world exit. Retire a lost
        // ticket after two seconds, ignoring any late callback. Never retire
        // a running draw. Only the watcher publishes new tickets.
        long now=System.nanoTime(), previous=queued.get();
        if (current!=null && (previous<0 || (previous>0 && now-posted<2_000_000_000L))) return;
        long ticket=++serial;
        if (current==null) queued.set(ticket);
        else if (!queued.compareAndSet(previous,ticket)) return;
        posted=now;
        client.execute(()->{
            if (!queued.compareAndSet(ticket,-ticket)) return;
            try { render(current); }
            catch (Exception | LinkageError error) { clean(); failed=true; unavailable(error); }
            finally { queued.compareAndSet(-ticket,0); }
        });
    }
}
