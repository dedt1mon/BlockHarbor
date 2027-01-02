"""Isolated test for the production widget jar, including both native image APIs.
No game files, game accounts, texture assets or network access are needed.
"""
from pathlib import Path
import tempfile, subprocess, os
from test_widget import LAYOUTS, HERE
JAR=HERE/'chat-button.zip'

def table(name,v):
    return next(row.split() for row in (HERE/(name+'.tsv')).read_text().splitlines() if row.startswith(v+'\t'))

def test(v, generation):
    bind,mc,get,_,screen,base,_,width,kids,add,listener,remove,btn,click,text,literal,txtclass,builder,bounds,build=LAYOUTS[v]
    g='net.minecraft.client.gui.'
    tx='net.minecraft.client.renderer.texture.'
    if v=='srg':
        title,pause,widget,view=g+'screens.TitleScreen',g+'screens.PauseScreen',g+'components.AbstractWidget',g+'components.ImageButton'
        image,dynamic,raw,manager=g+'components.ImageWidget',tx+'DynamicTexture','com.mojang.blaze3d.platform.NativeImage',tx+'TextureManager'
        height,active,x,y,w,h,access,upload,put,reg,release='f_96544_ f_93623_ m_252754_ m_252907_ m_5711_ m_93694_ m_91097_ m_117985_ m_84988_ m_118490_ m_118513_'.split()
        factory,sx,sy,put2,reg2,make='m_295223_ m_252865_ m_253211_ m_355487_ m_118495_ m_339182_'.split()
        idt,parent='net.minecraft.resources.ResourceLocation',tx+'AbstractTexture'
    elif v=='fabric':
        title,pause,widget,view,image,dynamic,raw,manager,idt,parent=['net.minecraft.class_'+c for c in '442 433 339 344 8208 1043 1011 1060 2960 1044'.split()]
        height,active='field_22790','field_22763'
        x,y,w,h,access,upload,put,reg,release,factory,sx,sy,put2,reg2,make=['method_'+c for c in '46426 46427 25368 25364 1531 4524 4305 4617 4615 52721 46421 46419 61941 4616 60655'.split()]
    elif v=='named':
        title,pause,widget,view=g+'screens.TitleScreen',g+'screens.PauseScreen',g+'components.AbstractWidget',g+'components.ImageButton'
        image,dynamic,raw,manager=g+'components.ImageWidget',tx+'DynamicTexture','com.mojang.blaze3d.platform.NativeImage',tx+'TextureManager'
        height,active,x,y,w,h,access,upload,put,reg,release='height active getX getY getWidth getHeight getTextureManager upload setPixelRGBA register release'.split()
        factory,sx,sy,put2,reg2,make='texture setX setY setPixel register fromNamespaceAndPath'.split()
        idt,parent='net.minecraft.resources.ResourceLocation',tx+'AbstractTexture'
    else:
        _,title,pause,_,widget,view,upload,overlay,height,active,x,y,w,h,_,_=table('wardrobe',v)
        access,dynamic,raw,put,reg,release=table('skins',v)[7:]
        image,manager,idt,parent='Image','Manager','Id','Texture'
        factory,sx,sy,put2,reg2,make='texture setX setY setPixel register fromNamespaceAndPath'.split()
        if v.startswith(('1.14','1.15','1.16','1.17','1.18','1.19.2')):
            oldx,oldy=x,y
            x,y='oldX','oldY'
    if h=='-':h='oldHeight'
    if generation>=2:
        put=put2
        reg=reg2
    aliases=(f'public int {oldx},{oldy};' if 'oldx' in locals() else '')
    old=v.startswith(('1.14','1.15','1.16'))
    useString=v.startswith(('1.14','1.15'))
    label='String' if useString else text
    ctor=f'public {btn.split(".")[-1]}(int left,int top,int ww,int hh,{label} s,{click} hit){{aX=left;aY=top;aW=ww;aH=hh;msg={"s" if useString else "s.msg"};action=hit;}}'
    classes={
      'org.blockharbor.widget.TestLauncher':'class TestLauncher{ public static void start(String v,String path){WardrobeMenu.start(Thread.currentThread(),v,path);} }',
      mc:f"""class {mc.split('.')[-1]} implements java.util.concurrent.Executor {{
          public volatile {base} {screen};
          public static final {mc} one=new {mc}();
          public static {mc} {get}(){{return one;}}
          public final {manager} tm=new {manager}();
          public {manager} {access}(){{return tm;}}
          public volatile int tasks;
          public volatile long cpu;
          public void execute(Runnable r){{
             java.lang.management.ThreadMXBean stats=java.lang.management.ManagementFactory.getThreadMXBean();
             long start=stats.getCurrentThreadCpuTime();
             r.run();
             cpu+=stats.getCurrentThreadCpuTime()-start;
             tasks++;
          }}
          public void run(Runnable task){{task.run();}}
      }}""",
      base:f"""class {base.split('.')[-1]} {{
          public int {width}=640,{height}=336;
          public java.util.List<{listener}> all=new java.util.concurrent.CopyOnWriteArrayList<>();
          public java.util.List<{listener}> {kids}(){{return all;}}
          {"private final java.util.List<Object> "+remove+"=new java.util.ArrayList<>();" if old else "protected void "+remove+"("+listener+" obj){all.remove(obj);}"}
          protected void {add}({listener} obj){{all.add(obj);}}
      }}""",
      title:f'class {title.split(".")[-1]} extends {base}{{}}',
      pause:f'class {pause.split(".")[-1]} extends {base}{{}}',
      widget:f"""class {widget.split('.')[-1]} {"implements "+listener if listener!=widget else ""}{{
          public int aX,aY,aW,aH;
          public boolean {active}=true;
          public int {x}(){{return aX;}} public int {y}(){{return aY;}}
          public int {w}(){{return aW;}} public int {h}(){{return aH;}}
          {aliases}
      }}""",
      click:f'interface {click.split(".")[-1]} {{ void apply({btn} button); }}',
      btn:f"""class {btn.split('.')[-1]} extends {widget} {{
          public String msg;public {click} action;
          public {btn.split('.')[-1]}(){{}}
          {ctor}
      """,
      text:f'class {text.split(".")[-1]} {{ public String msg;',
      raw:f"""class {raw.split('.')[-1]} {{
        public int[] pix;public int w;
        public {raw.split('.')[-1]}(int a,int b,boolean z){{w=a;pix=new int[a*b];}}
        public void {put}(int x,int y,int c){{pix[y*w+x]=c;}}
        public void close(){{pix=null;}}
      }}""",
      parent:'class '+parent.split('.')[-1]+' {}',
      dynamic:f"""class {dynamic.split('.')[-1]} extends {parent}{{
        public {raw} pixels;public volatile int updates=0;
        public {dynamic.split('.')[-1]}({"java.util.function.Supplier<String> label," if generation>=3 else ""}{raw} p){{pixels=p;}}
        public void {upload}(){{updates++;}}
        public void close(){{pixels.close();}}
      }}""",
      idt:f'class {idt.split(".")[-1]} {{public static {idt} {make}(String a,String b){{return new {idt}();}}}}',
      manager:f"""class {manager.split('.')[-1]} {{
        public {dynamic} handle;
        public void {release}({idt} id){{handle.close();handle=null;}}
        {"public void "+reg+"("+idt+" key,"+parent+" value){assert handle==null;handle=("+dynamic+")value;}" if generation>=2 else "public "+idt+" "+reg+"(String key,"+dynamic+" value){assert handle==null;handle=value; return new "+idt+"();}"}
      }}""",
      view:f'class {view.split(".")[-1]} extends {btn} {{',
    }
    if listener!=widget:classes[listener]='interface '+listener.split('.')[-1]+' {}'
    if txtclass!='-':classes[txtclass]=f'class {txtclass} extends {text} {{public {txtclass}(String s){{msg=s;}}}}'
    if literal!='-':classes[text]+=f'public static {text} {literal}(String s){{{text} a=new {text}();a.msg=s;return a;}}'
    classes[text]+='}'
    if builder!='-':classes[btn]+=f"""
       public static Builder {builder}({text} s,{click} cb){{Builder b=new Builder();b.value.msg=s.msg;b.value.action=cb;return b;}}
       public static class Builder {{
         public {btn} value=new {btn}();
         public Builder {bounds}(int px,int py,int ww,int hh){{value.aX=px;value.aY=py;value.aW=ww;value.aH=hh;return this;}}
         public {btn} {build}(){{return value;}}
       }}
    """
    classes[btn]+='}'
    if generation:
        classes[image]=f"""class {image.split('.')[-1]} extends {widget} {{
          public static {image} {factory}(int w,int h,{idt} id,int tw,int th){{assert tw==w && th==h;{image} b=new {image}();b.aW=w;b.aH=h;return b;}}
          public void {sx}(int x){{aX=x;}} public void {sy}(int y){{aY=y;}}
        }}"""
    else:
        classes[view]+=f"""public {view.split('.')[-1]}(int x,int y,int w,int h,int u,int v,int dy,{idt} id,int tw,int th,{click} cb){{
          assert tw==w && th==h && dy==0;aX=x;aY=y;aW=w;aH=h;action=cb;
        }}"""
    classes[view]+='}'
    classes['Run']=f"""class Run {{
      static java.nio.file.Path dir;
      static int serial=0;
      static void publish(int mode,int position) throws Exception {{
        java.nio.file.Path f=dir.resolve("temp");
        try(java.io.DataOutputStream out=new java.io.DataOutputStream(new java.io.BufferedOutputStream(java.nio.file.Files.newOutputStream(f)))){{
          out.writeInt(0x42485731);out.writeLong(0);out.writeLong(++serial);out.writeInt(position);out.writeInt(2);out.writeByte(mode);
          out.writeByte(3);out.writeBytes("Fox");out.writeByte(position==1?3:0);
          for(int i=0;i<(position==1?6144:4096);i++)out.writeInt(i>=4096?0xff00ff00:position==1?0xff008800:0xff550088);
        }}
        java.nio.file.Files.move(f,dir.resolve("outfit"),java.nio.file.StandardCopyOption.ATOMIC_MOVE,java.nio.file.StandardCopyOption.REPLACE_EXISTING);
      }}
      static {btn} await({base} s,String msg) throws Exception {{
        for(int i=0;i<200;i++){{
          for(Object e:s.all) if(e instanceof {btn} && msg.equals((({btn})e).msg)) return ({btn})e;
          Thread.sleep(25);
        }}
        throw new AssertionError("waiting for "+msg+" serial="+serial);
      }}
      static void request({base} s,String label,int cmd) throws Exception {{
        {btn} b=await(s,label);assert b.{active};b.action.apply(b);b.action.apply(b);
        java.nio.file.Path p=dir.resolve("outfit.pick");
        for(int i=0;i<100&&!java.nio.file.Files.exists(p);i++)Thread.sleep(25);
        byte[] response=java.nio.file.Files.readAllBytes(p);assert response.length==17 && response[15]==serial && response[16]==cmd;
        java.nio.file.Files.delete(p);
      }}
      static void check({base} s) throws Exception {{
        Thread.sleep(190);
        int n=0;
        for(Object obj:s.all){{
          {widget} e=({widget})obj;
          assert e.aX>=0 && e.aY>=0 && e.aX+e.aW<=s.{width} && e.aY+e.aH<=s.{height};
          if(e instanceof {image if generation else view}) n++;
        }}
        assert n==1;
        {dynamic} dyn={mc}.one.tm.handle;
        assert dyn!=null;
        int count=0;
        for(int p:dyn.pixels.pix)if(p!=0)count++;
        assert count>350 && count<dyn.pixels.pix.length;
      }}
      static void idle({base} window) throws Exception {{
        {mc} game={mc}.one;
        {dynamic} view=game.tm.handle;
        int[] pixels=view.pixels.pix.clone();
        int n=game.tasks,changes=view.updates;
        long before=game.cpu;
        int cycles=Integer.getInteger("test.idleCycles",5);
        for(int i=0;i<2000 && game.tasks<n+cycles;i++)Thread.sleep(5);
        assert game.tasks>=n+cycles;
        System.out.println("idle {v} generation={generation} ticks="+(game.tasks-n)
             +" uploads="+(view.updates-changes)+" cpu_ns="+(game.cpu-before));
        assert view==game.tm.handle;
        assert view.updates==changes && changes==0;
        assert java.util.Arrays.equals(pixels,view.pixels.pix);
      }}
      static void exercise() throws Exception {{
        {mc} game={mc}.one;
        {base} main=new {title}();
        main.all.add(new {btn}());game.{screen}=main;
        publish(0,2);
        org.blockharbor.widget.TestLauncher.start("{bind}",dir.toString());
        await(main,"Сменить скин");check(main);idle(main);
        {"" if generation else f'''
        {view} model=null;
        for(Object obj:main.all) if(obj instanceof {view}) model=({view})obj;
        assert model!=null;
        {dynamic} handle=game.tm.handle;
        int[] start=handle.pixels.pix.clone();
        for(int step=1;step<=4;step++) {{
          model.action.apply(model);
          for(int i=0;i<200 && handle.updates!=step;i++)Thread.sleep(5);
          assert handle.updates==step;
          assert java.util.Arrays.equals(start,handle.pixels.pix)==(step==4);
        }}
        Thread.sleep(270);
        assert handle.updates==4;
        '''}
        request(main,"Сменить скин",1);publish(1,2);
        request(main,"<",2);publish(1,1);
        await(main,"1/2");check(main);
        request(main,"Надеть",4);publish(0,1);
        await(main,"Сменить скин");
        {base} pause=new {pause}();pause.all.add(new {btn}());pause.{width}=320;pause.{height}=240;
        String label="{"Скин" if builder=="-" else "Сменить скин"}";
        game.{screen}=pause;await(pause,label);check(pause);idle(pause);
        assert main.all.size()==1;
        request(pause,label,1);publish(1,1);request(pause,"Назад",0);publish(0,1);
        await(pause,label);game.{screen}=null;
        Thread.sleep(450);assert pause.all.size()==1 && game.tm.handle==null;
      }}
      public static void main(String[] args) throws Exception {{
        dir=java.nio.file.Paths.get(args[0]);{mc}.one.run(()->{{try {{exercise();}} catch(Exception err){{throw new RuntimeException(err);}}}});
      }}
    }}"""
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        files=[]
        for full,body in classes.items():
            package,_,name=full.rpartition('.')
            path=root/(full.replace('.','/')+'.java')
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text((f'package {package}; ' if package else '')+'public '+body,encoding='utf-8')
            files.append(path)
        subprocess.run(['javac','-proc:none','-encoding','UTF-8','--release','8','-Xlint:-options','-d',root,'-cp',JAR,*files],check=True)
        subprocess.run(['java','-ea','-cp',os.pathsep.join([str(root),str(JAR)]),'Run',tmp],check=True,timeout=22)
    print('PASS',v,generation,'title, pause, Classic/Slim, cape, preview, confirm, double press, cancel and release',flush=True)

if __name__=='__main__':
    for v,n in [('srg',0),('fabric',0),('named',1),('srg',2),('fabric',3),('1.14.4',0),('1.16.5',0),('1.19.2',0),('1.19.3',0),('1.20.1',0)]:
        test(v,n)
