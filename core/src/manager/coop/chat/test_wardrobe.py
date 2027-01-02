"""Isolated API doubles, both 26.x texture providers. Does not launch Minecraft."""
from pathlib import Path
import tempfile
import subprocess
import os
from unittest.mock import patch
import test_skin_profiles as skin

GUI="net.minecraft.client.gui."
W=GUI+"components."
S=GUI+"screens."

def exercise(v, classes, _):
    classes[skin.IMAGE]=classes[skin.IMAGE].replace("org.blockharbor.widget.Run.verifySize(x,y);",
        "assert (x==64 && y==64) || (x==10 && y==16);")
    classes[skin.MC]=classes[skin.MC].replace("org.blockharbor.widget.Run.jobs.add(r);","r.run();").replace(
        "static final Minecraft instance=", """
        public volatile net.minecraft.client.gui.screens.Screen screen;
        public volatile boolean loaded;
        public volatile ClassLoader expected;
        public boolean isGameLoadFinished(){
            if(Thread.currentThread().getContextClassLoader()!=expected)
                throw new AssertionError("Wrong game class loader");
            return loaded;
        }
        public Object getEntityModels(){
            if(!loaded)throw new NullPointerException("resources not loaded");
            return this;
        }
        public Object getOverlay(){return null;}
        public void loop() throws Exception { org.blockharbor.widget.Run.test(this); }
        static final Minecraft instance=""")
    classes.update({
        W+'events.GuiEventListener':'public interface GuiEventListener {}',
        W+'AbstractWidget':"""public class AbstractWidget implements net.minecraft.client.gui.components.events.GuiEventListener {
            public boolean active=true;
            int x,y,w,h;
            public int getX(){return x;} public int getY(){return y;}
            public int getWidth(){return w;} public int getHeight(){return h;}
            public void setX(int v){x=v;} public void setY(int v){y=v;}
        }""",
        W+'Button':"""import net.minecraft.network.chat.Component;
        public class Button extends AbstractWidget {
            public interface OnPress {void apply(Button b);}
            public OnPress hit;
            public String label;
            public static Builder builder(Component label,OnPress handler){
                Builder b=new Builder();b.value.hit=handler;b.value.label=label.text;return b;
            }
            public static class Builder {
                Button value=new Button();
                public Builder bounds(int x,int y,int w,int h) {
                    value.x=x;value.y=y;value.w=w;value.h=h;return this;
                }
                public Button build(){return value;}
            }
        }""",
        'net.minecraft.network.chat.Component':"""public class Component {
            public String text;
            public static Component literal(String label){Component c=new Component();c.text=label;return c;}
        }""",
        W+'PlayerSkinWidget':"""public class PlayerSkinWidget extends AbstractWidget {
            public net.minecraft.world.entity.player.PlayerSkin worn;
            public PlayerSkinWidget(int a,int b,Object models,java.util.function.Supplier<?> skin){
                w=a;h=b;worn=(net.minecraft.world.entity.player.PlayerSkin)skin.get();
            }
        }""",
        W+'ImageWidget':"""public class ImageWidget extends AbstractWidget {
            public static ImageWidget texture(int w,int h,net.minecraft.resources.Identifier key,int iw,int ih){
                ImageWidget view=new ImageWidget();view.w=w;view.h=h;return view;
            }
        }""",
        S+'Screen':"""
            import net.minecraft.client.gui.components.events.GuiEventListener;
            import net.minecraft.client.gui.components.*;
            public class Screen {
                public volatile int width=540,height=320;
                java.util.List<GuiEventListener> controls=new java.util.concurrent.CopyOnWriteArrayList<>();
                public Screen(){controls.add(new Button());}
                public java.util.List<GuiEventListener> children(){return controls;}
                protected void addRenderableWidget(GuiEventListener e){controls.add(e);}
                protected void removeWidget(GuiEventListener e){controls.remove(e);}
            }
        """,
        S+'TitleScreen':'public class TitleScreen extends Screen {}',
        S+'PauseScreen':'public class PauseScreen extends Screen {}',
        'org.blockharbor.widget.Run':"""
            import java.io.*;
            import java.util.*;
            import java.nio.file.*;
            import net.minecraft.client.Minecraft;
            import net.minecraft.client.gui.components.*;
            import net.minecraft.client.gui.screens.*;
            import net.minecraft.client.renderer.texture.TextureManager;
            public class Run {
                static Path dir; static int serial;
                static void publish(int mode,int pos,int count,boolean cape) throws Exception {
                    Path f=dir.resolve("tmp");
                    try(DataOutputStream out=new DataOutputStream(new BufferedOutputStream(Files.newOutputStream(f)))){
                        out.writeInt(0x42485731);out.writeLong(0);out.writeLong(++serial);
                        out.writeInt(pos);out.writeInt(count);out.writeByte(mode);
                        out.writeByte(5);out.writeBytes("Alice");out.writeByte(cape?3:0);
                        for (int i=0;i<(cape?6144:4096);i++) out.writeInt(0xff001100 + serial);
                    }
                    Files.move(f,dir.resolve("outfit"),StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING);
                }
                static void waitFor(java.util.function.BooleanSupplier check) throws Exception {
                    for(int i=0;i<100;i++){ if (check.getAsBoolean()) return; Thread.sleep(25);}
                    throw new AssertionError("timed out at step "+serial);
                }
                static Button find(Screen screen,String s){
                    for(Object o:screen.children()) if(o instanceof Button && s.equals(((Button)o).label)) return (Button)o;
                    return null;
                }
                static void click(Screen screen,String label,int expected) throws Exception {
                    waitFor(()->find(screen,label)!=null);
                    Button b=find(screen,label);assert b.active;
                    b.hit.apply(b);b.hit.apply(b);
                    Path req=dir.resolve("outfit.pick");
                    waitFor(()->Files.exists(req));
                    byte[] data=Files.readAllBytes(req);
                    assert data.length==17 && data[15]==serial && data[16]==expected;
                    Files.delete(req);
                }
                static void check(Screen screen,boolean cape){
                    int images=0,models=0;
                    for(Object o:screen.children()){
                        AbstractWidget w=(AbstractWidget)o;
                        assert w.getX()>=0 && w.getY()>=0 && w.getX()+w.getWidth()<=screen.width && w.getY()+w.getHeight()<=screen.height;
                        if (screen.width==320 && (!(o instanceof Button) || !"reserved".equals(((Button)o).label)))
                            assert w.getY()+w.getHeight()<192;
                        if(o instanceof ImageWidget)images++;
                        if(o instanceof PlayerSkinWidget){
                            models++;
                            net.minecraft.world.entity.player.PlayerSkin skin=((PlayerSkinWidget)o).worn;
                            assert (skin.cape()!=null)==cape && skin.model().name().equals(cape?"SLIM":"WIDE");
                            assert skin.read()==0xff001100+serial;
                        }
                    }
                    assert images==(cape?1:0) && models==1;
                    assert TextureManager.tm.colors.size()==1+images;
                }
                public static void test(Minecraft game)throws Exception{
                    Screen s=new TitleScreen();game.screen=s;
                    publish(0,0,2,false);
                    Thread gameThread=Thread.currentThread();
                    ClassLoader initial=gameThread.getContextClassLoader();
                    WardrobeMenu.start(gameThread,"named",dir.toString());
                    game.expected=new ClassLoader(initial){};
                    gameThread.setContextClassLoader(game.expected);
                    Thread.sleep(530);
                    assert find(s,"Сменить скин")==null && gameThread.getContextClassLoader()==game.expected;
                    game.loaded=true;
                    waitFor(()->find(s,"Сменить скин")!=null);check(s,false);
                    click(s,"Сменить скин",1);publish(1,1,2,true);
                    waitFor(()->find(s,"Надеть")!=null);check(s,true);
                    click(s,">",3);publish(1,2,2,false);
                    waitFor(()->find(s,"2/2")!=null);check(s,false);
                    click(s,"<",2);publish(1,1,2,true);
                    waitFor(()->find(s,"1/2")!=null);
                    click(s,"Надеть",4);publish(0,1,2,true);
                    waitFor(()->find(s,"Сменить скин")!=null);check(s,true);
                    game.screen=null;waitFor(()->s.children().size()==1 && TextureManager.tm.colors.isEmpty());
                    Screen p=new PauseScreen();p.width=320;p.height=240;
                    for(int offset:new int[]{36,264}){
                        p.children().add(Button.builder(net.minecraft.network.chat.Component.literal("reserved"),b->{})
                            .bounds(offset,192,20,20).build());
                    }
                    game.screen=p;
                    waitFor(()->find(p,"Сменить скин")!=null);check(p,true);
                    click(p,"Сменить скин",1);publish(1,1,2,true);
                    waitFor(()->find(p,"Надеть")!=null);check(p,true);
                    click(p,"Назад",0);publish(0,1,2,true);
                    waitFor(()->find(p,"Сменить скин")!=null);check(p,true);
                    p.width=290;waitFor(()->p.children().size()==3);
                    p.width=800;waitFor(()->find(p,"Сменить скин")!=null);check(p,true);
                    publish(0,0,0,false);
                    waitFor(()->find(p,"Сменить скин")!=null && TextureManager.tm.colors.size()==1);
                    Button open=find(p,"Сменить скин");assert open.active;
                    open.hit.apply(open);
                    waitFor(()->find(p,"Назад")!=null);
                    check(p,false);assert !find(p,"Гардероб пуст").active;
                    assert find(p,"Надеть")==null && !Files.exists(dir.resolve("outfit.pick"));
                    Button back=find(p,"Назад");back.hit.apply(back);
                    waitFor(()->find(p,"Сменить скин")!=null);
                    assert !Files.exists(dir.resolve("outfit.pick"));
                    Files.write(dir.resolve("outfit"),new byte[]{0,0,0,0});
                    waitFor(()->p.children().size()==3 && TextureManager.tm.colors.isEmpty());
                }
                public static void main(String[] args)throws Exception{
                    dir=Paths.get(args[0]);Minecraft.getInstance().loop();
                }
            }"""
    })
    with tempfile.TemporaryDirectory() as tmp:
        dest=Path(tmp)
        files=[]
        for full,code in classes.items():
            package,_,name=full.rpartition('.')
            path=dest/(full.replace('.','/')+'.java')
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text((f'package {package};' if package else '')+code,encoding='utf-8')
            files.append(path)
        subprocess.run(['javac','-proc:none','-encoding','UTF-8','--release','8','-Xlint:-options','-d',dest,
                        '-cp',skin.JAR,*files],check=True)
        subprocess.run(['java','-ea','-cp',os.pathsep.join([str(dest),str(skin.JAR)]),
                        'org.blockharbor.widget.Run',tmp],timeout=18,check=True)
    print("PASS wardrobe",v,"menu/pause, skin, model, cape, selection, cancel, resize, malformed input, cleanup")

if __name__=='__main__':
    with patch.object(skin,'run',exercise):
        skin.named(False,'26.1.2')
        skin.named(True,'26.4.1')

