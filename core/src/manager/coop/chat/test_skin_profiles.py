"""Render adapter contract, independent of networking and a Minecraft installation.

Run after widget.py with JDK 17+. Uses the shipping ZIP and Java fixtures,
including an integrated player's stale entity cache and both 26.x texture APIs.
No Minecraft classes or skin images are copied to the distribution.
BH_HD_SCALE=32 selects 2048px skins and capes with 1-pixel sentinels.
BH_HD_FULL=1 BH_HD_SCALE=32 python3 test_skin_profiles.py exercises all 70
declared version labels (the seven 26.x labels use two shared API shapes).
BH_HD_CLIENTS=1.8,1.19,1.21.11,26.4.1 selects individual fixtures.
These tests use generated client doubles, not Mojang clients or GPU captures.
"""
from pathlib import Path
import os
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
JAR = HERE / 'chat-button.zip'
BINDINGS = {r[0]: r[1:] for r in (row.split() for row in (HERE/'skins.tsv').read_text().splitlines())}
ASSET = 'com.mojang.authlib.minecraft.MinecraftProfileTexture'
IMAGE = 'com.mojang.blaze3d.platform.NativeImage'
MC = 'net.minecraft.client.Minecraft'
SCALE = int(os.environ.get('BH_HD_SCALE', '1'))
assert 1 <= SCALE <= 32
CLIENTS = set(filter(None, os.environ.get('BH_HD_CLIENTS','').split(',')))



# 1.8 stores skin and cape as individual fields. Newer clients expose a
# typed map and a separately named texture-manager inventory.
OLD = {}
for versions, row in (
    ('1.8', 'bsu z t N ctp'),
    ('1.8.1', 'bss z t O ctp'),
    ('1.8.2 1.8.3', 'avf A u P bma'),
    ('1.8.4 1.8.5 1.8.6 1.8.7 1.8.8 1.8.9', 'ave A u P blz'),
    ('1.9', 'bcf z v N bux b'),
    ('1.9.1 1.9.2', 'bcc z v N buu b'),
    ('1.9.3 1.9.4', 'bcd z v N buu b'),
    ('1.10 1.10.1 1.10.2', 'bcx z v N bvu b'),
    ('1.11', 'beq z v N bym b'),
    ('1.11.1 1.11.2', 'bes z v N byp b'),
    ('1.12', 'bhz z v N cde c'),
    ('1.12.1 1.12.2', 'bib z v N cdg c'),
):
    OLD.update({v:row.split() for v in versions.split()})
NAMED = ('26.1','26.1.1','26.1.2','26.2','26.3','26.4','26.4.1')


def run(version, classes, exercise):
    classes['org.blockharbor.widget.Run'] = """
        import java.util.*;
        import java.util.concurrent.*;
        import java.io.*;
        import java.nio.file.*;
        public class Run {
            public static final BlockingQueue<Runnable> jobs = new LinkedBlockingQueue<>();
            public static final int BLUE=0xff1234ab, RED=0xffaa4411, CAPE=0xff779944, OTHER=0xffef5350;
            public static Path dir;
            public static final int SCALE=HD_SCALE;
            public static void verifySize(int w,int h) {
                assert w==64*SCALE && (h==w || h*2==w);
            }
            static void texture(DataOutputStream out, int color, boolean cape) throws IOException {
                int width=64*SCALE;
                int height=cape ? width/2 : width;
                if(SCALE>1) out.writeByte(SCALE);
                // Only the first and last texels contain the test colour. A
                // compact intermediate would sample neither at HD scales.
                int filler=SCALE==1 ? color : 0x30112233;
                out.writeInt(color);
                for(int i=1;i<width*height-1;i++) out.writeInt(filler);
                out.writeInt(color);
            }
            public static void settle(java.util.function.BooleanSupplier success) throws Exception {
                long end=System.nanoTime()+5000000000L;
                while (System.nanoTime()<end) {
                    Runnable cmd=jobs.poll(200, TimeUnit.MILLISECONDS);
                    if (cmd!=null) cmd.run();
                    if (success.getAsBoolean()) return;
                }
                throw new AssertionError("skins did not settle");
            }
            public static void publish(int alice, int bob) throws Exception {
                publish(alice,bob,false);
            }
            public static void publish(int alice,int bob,boolean cape) throws Exception {
                publish(alice,bob,cape,false);
            }
            public static void publish(int alice,int bob,boolean cape, boolean second) throws Exception {
                Path tmp=dir.resolve("write");
                try(DataOutputStream out=new DataOutputStream(new BufferedOutputStream(Files.newOutputStream(tmp)))) {
                    out.writeInt(SCALE==1 ? 0x42485331 : 0x42485332);
                    out.writeByte((alice!=0?1:0)+(bob!=0?1:0));
                    for(String name:Arrays.asList("Alice","Bobby")) {
                        int color=name.equals("Alice") ? alice : bob;
                        if (color==0) continue;
                        out.writeByte(name.length()); out.writeBytes(name);
                        boolean wear=name.equals("Alice") ? cape : second;
                        out.writeByte((wear ? 2 : 0) | (name.equals("Alice") ? 1 : 0));
                        texture(out,color,false);
                        if (wear) texture(out,name.equals("Alice") ? CAPE : OTHER,true);
                    }
                }
                Files.move(tmp,dir.resolve("skins"),StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING);
            }
            public static void main(String[] args) throws Exception {
                dir=Paths.get(args[0]);
                publish(BLUE,RED);
                LegacySkins.start(Thread.currentThread(),args[1],args[0]);
                Class.forName("Exercise").getMethod("go").invoke(null);
            }
        }"""
    classes['org.blockharbor.widget.Run']=classes['org.blockharbor.widget.Run'].replace('HD_SCALE',str(SCALE))
    classes['Exercise'] = """
        import static org.blockharbor.widget.Run.*;
        import java.util.*;
        public class Exercise {public static void go() throws Exception {
    """ + exercise + "}}"
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp)
        files = []
        for full, code in classes.items():
            package, _, name = full.rpartition('.')
            # Distinct packages may have identically named public classes.
            path = dest / (full.replace('.', '/')+'.java')
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text((f'package {package};' if package else '')+code)
            files.append(path)
        subprocess.run(['javac','-proc:none','--release','8','-Xlint:-options','-d',dest,
                        '-cp',JAR,*files],check=True)
        subprocess.run(['java','-ea','-cp',os.pathsep.join([str(dest),str(JAR)]),
                        'org.blockharbor.widget.Run',tmp,version],timeout=32,check=True)


def original(v):
    row = OLD[v]
    game, getter, conn, manager, dynamic = row[:5]
    mapped = len(row) == 6
    field = row[5] if mapped else 'b'
    fields = 'public java.util.Map<Object,Object> a = new java.util.HashMap<>();public String f;' if mapped else 'public Key e,f;public String g;'
    back = f'((Key)a.get({ASSET}.Type.CAPE))' if mapped else 'f'
    current = f'((Key)a.get({ASSET}.Type.SKIN))' if mapped else 'e'
    classes = {
        ASSET: 'public class MinecraftProfileTexture {public enum Type {SKIN,CAPE}}',
        game: f"""public class {game} {{
            static final {game} game=new {game}();
            public static {game} {getter}() {{return game;}}
            public Local h = new Local();
            public void a(Runnable r) {{org.blockharbor.widget.Run.jobs.add(r);}}
            public Net {conn}() {{return Net.live;}}
            public Manager {manager}() {{return Manager.tm;}}
        }}""",
        'Local': 'public class Local extends Body {}',
        'Body': 'public class Body {Info cached=new Info("Alice"); protected Info b(){return cached;}}',
        'Profile': 'public class Profile {String n; public String getName(){return n;}}',
        'Info': f"""public class Info {{
            final Profile profile=new Profile();
            public Profile a() {{return profile;}}
            Info(String name){{profile.n=name;}}
            {fields}
            public int cape(){{Key k={back}; return k==null ? 0 : k.color;}}
            public int read(){{Key k={current}; return k==null ? 0 : k.color;}}
        }}""",
        'Net': """public class Net {
            static Net live=new Net();Info alice=new Info("Alice"),bob=new Info("Bobby");
            public Info a(String s){return s.equals("Alice")?alice:bob;}
        }""",
        'Key': 'public class Key {int color;}',
        dynamic: f'public class {dynamic} {{int color;public {dynamic}(java.awt.image.BufferedImage img){{org.blockharbor.widget.Run.verifySize(img.getWidth(),img.getHeight());color=img.getRGB(0,0);}}}}',
        'Manager': f"""public class Manager {{
            static Manager tm=new Manager();
            public java.util.Map<Key,Object> {field}=new java.util.HashMap<>();
            public Key a(String s,{dynamic} tex) {{
                Key k=new Key();k.color=tex.color;{field}.put(k,tex);return k;
            }}
            public void c(Key k){{}}
        }}"""
    }
    run(v,classes,f"""Local self={game}.game.h;
        settle(()->self.cached.read()==BLUE && Net.live.alice.read()==BLUE && Net.live.bob.read()==RED);
        publish(BLUE,RED,true);
        // An HD upload can require a second scheduled render task. Wait for
        // all rows to settle before checking that the cape stayed private.
        settle(()->self.cached.cape()==CAPE && Net.live.alice.cape()==CAPE &&
                Net.live.bob.read()==RED);
        assert Net.live.bob.cape()==0;
        publish(BLUE,RED,true,true);
        settle(()->self.cached.cape()==CAPE && Net.live.bob.cape()==OTHER);
        Info first=Net.live.alice;
        Net.live.alice=new Info("Alice");
        settle(()->self.cached.read()==BLUE && Net.live.alice.read()==BLUE && first.read()==0);
        self.cached=Net.live.alice;
        publish(RED,0);
        settle(()->self.cached.read()==RED && self.cached.cape()==0 && Net.live.bob.read()==0);
        publish(0,0);
        settle(()->Net.live.alice.read()==0 && Manager.tm.{field}.isEmpty());""")
    print('PASS',v,'stale host cache, distinct roster, replacement and revocation', flush=True)


def standard(v):
    game,getter,conn,lookup,skins,model,manager,dynamic,img,pixel,register,release=BINDINGS[v]
    classes = {
        ASSET:'public class MinecraftProfileTexture {public enum Type {SKIN,CAPE}}',
        game:f"""public class {game} implements java.util.concurrent.Executor {{
          public static {game} {getter}() {{return instance;}}
          static final {game} instance=new {game}();
          public Net {conn}(){{return Net.current;}}
          public Manager {manager}(){{return Manager.tm;}}
          public void execute(Runnable task) {{org.blockharbor.widget.Run.jobs.add(task);}}
        }}""",
        'Net': f"""public class Net {{static Net current=new Net();
          Info own=new Info(), other=new Info();
          public Info {lookup}(String n){{return n.equals("Alice")?own:other;}}
        }}""",
        'Info': f"""public class Info {{private final java.util.Map<Object,Object> {skins}=new java.util.HashMap<>();
          private String {model}="before";
          String model(){{return {model};}}
          int cape(){{return (Integer){skins}.getOrDefault({ASSET}.Type.CAPE,0);}}
          int read(){{return (Integer){skins}.getOrDefault({ASSET}.Type.SKIN,0);}}
        }}""",
        dynamic:f'public class {dynamic} {{int color; public {dynamic}({img} p){{color=p.color;}}}}',
        img:f"""public class {img} {{int color;
          public {img}(int x,int y,boolean b){{org.blockharbor.widget.Run.verifySize(x,y);}}
          public void {pixel}(int x,int y,int abgr){{color=Integer.reverseBytes(Integer.rotateLeft(abgr,8));}}
        }}""",
        'Manager': f"""public class Manager {{static Manager tm=new Manager();
          public Integer {register}(String key,{dynamic} tex){{return tex.color;}}
          public void {release}(Integer key){{}}
        }}"""
    }
    run(v,classes,"""settle(()->Net.current.own.read()==BLUE && Net.current.other.read()==RED);
         assert Net.current.own.model().equals("slim") && Net.current.other.model().equals("default");
         publish(BLUE,RED,true);
         settle(()->Net.current.own.cape()==CAPE);
         assert Net.current.other.cape()==0 && Net.current.own.read()==BLUE;
        publish(BLUE,RED,true,true);
        settle(()->Net.current.own.cape()==CAPE && Net.current.other.cape()==OTHER);
         Net first=Net.current;
         Net.current=new Net();
         settle(()->first.own.read()==0 && first.own.cape()==0 && Net.current.own.read()==BLUE && Net.current.other.read()==RED);
         publish(0,0);
         settle(()->Net.current.own.read()==0 && Net.current.own.cape()==0 && Net.current.other.read()==0);
         assert Net.current.own.model().equals("before");""")
    print('PASS',v,'distinct textures and arms, new world and clear',flush=True)


def record(v):
    game,get,conn,by_name,lookup,skin_get,manager,dynamic,image,pixel,register,release,base,ident,factory,fmt,label,asset=BINDINGS[v]
    direct=asset=='-'
    optional_label='java.util.function.Supplier<String> s,' if label=='label' else ''
    convert = 'Integer.reverseBytes(Integer.rotateLeft(c,8))' if fmt=='abgr' else 'c'
    classes={
        game:f"""public class {game} implements java.util.concurrent.Executor {{
            static final {game} game=new {game}();
            public static {game} {get}(){{return game;}}
            public Net {conn}(){{return Net.net;}}
            public Manager {manager}(){{return Manager.tm;}}
            public void execute(Runnable r){{org.blockharbor.widget.Run.jobs.add(r);}}
        }}""",
        'Net':f"""public class Net {{
            static Net net=new Net(); Info alice=new Info(),bob=new Info();
            public Info {by_name}(String n){{return n.equals("Alice")?alice:bob;}}
        }}""",
        'Info':f"""public class Info {{
            private final java.util.function.Supplier<Skin> {lookup}=()->new Skin();
            public Skin {skin_get}(){{return {lookup}.get();}}
            public int read(){{return {skin_get}().read();}}
        }}""",
        'Model':'public enum Model {a,b}',
        ident: f"""public class {ident} {{
            public {ident}(String n,String p){{assert n.equals("blockharbor");}}
        """+('' if factory=='-' else f'public static {ident} {factory}(String n,String p){{return new {ident}(n,p);}}')+'}',
        image:f"""public class {image} {{
            int color;
            public {image}(int x,int y,boolean b){{org.blockharbor.widget.Run.verifySize(x,y);}}
            public void {pixel}(int x,int y,int c){{color={convert};}}
            public void close(){{}}
        }}""",
        base:f'public class {base} {{int color; public void close(){{}}}}',
        dynamic:f"""public class {dynamic} extends {base} {{
            public {dynamic}({optional_label}{image} img){{color=img.color;}}
        }}""",
        'Manager': f"""public class Manager {{
            static Manager tm=new Manager();
            java.util.Map<{ident},Integer> colors=new java.util.HashMap<>();
            public void {register}({ident} key,{base} tex){{colors.put(key,tex.color);}}
            public void {release}({ident} key){{colors.remove(key);}}
        }}""",
    }
    skin=f"""public class Skin {{
            {ident} id,cloak;
            int capeColor(){{return Manager.tm.colors.getOrDefault(cloak,0);}}
            Model type;
            public Skin(){{}}
            int read(){{return Manager.tm.colors.getOrDefault(id,0);}}
    """
    if direct:
        skin+=f"""
            public {ident} c(){{return null;}}
            public {ident} d(){{return null;}}
            public Model e(){{return type;}}
            public Skin({ident} k,String url,{ident} cape,{ident} elytra,Model m,boolean signed){{
                assert !signed && url==null;
                id=k;cloak=cape;type=m;
            }}
        """
    else:
        classes['Body']=f'public class Body {{{ident} id;}}'
        classes[asset]=f'public class {asset} extends Body {{public {asset}({ident} k,{ident} path){{id=k;}}}}'
        skin+="""
            public Body a(){return null;}
            public Body b(){return null;}
            public Body c(){return null;}
            public Model d(){return type;}
            public static Skin a(Body k,Body cape,Body elytra,Model m){
                Skin s=new Skin();s.id=k.id;s.type=m;s.cloak=cape==null?null:cape.id;return s;
            }
        """
    classes['Skin']=skin+'}'
    run(v,classes,f"""
        Net n=Net.net;
        settle(()->n.alice.read()==BLUE && n.bob.read()==RED);
        assert n.alice.{skin_get}().type==Model.a && n.bob.{skin_get}().type==Model.b;
        publish(BLUE,RED,true);
        settle(()->n.alice.{skin_get}().capeColor()==CAPE);
        assert n.bob.{skin_get}().capeColor()==0 && Manager.tm.colors.size()==3;
        publish(BLUE,RED,true,true);
        settle(()->n.alice.{skin_get}().capeColor()==CAPE && n.bob.{skin_get}().capeColor()==OTHER && Manager.tm.colors.size()==4);
        publish(RED,0);
        settle(()->n.alice.read()==RED && n.bob.read()==0);
        assert Manager.tm.colors.size()==1;
        publish(0,0);
        settle(()->n.alice.read()==0 && Manager.tm.colors.isEmpty());
    """)
    print('PASS',v,fmt,label,'two distinct models, swap and release',flush=True)


def named(with_provider, variant=None):
    render = 'net.minecraft.client.renderer.texture.'
    common = """
        import com.mojang.blaze3d.platform.NativeImage;
        import net.minecraft.resources.Identifier;
        import net.minecraft.core.ClientAsset;
        import net.minecraft.world.entity.player.*;
        import net.minecraft.client.multiplayer.*;
        import net.minecraft.client.renderer.texture.*;
        import java.util.function.Supplier;
        import java.util.*;
    """
    classes = {
        MC:common+"""public class Minecraft implements java.util.concurrent.Executor {
            static final Minecraft instance=new Minecraft();
            public static Minecraft getInstance(){return instance;}
            public TextureManager getTextureManager(){return TextureManager.tm;}
            public ClientPacketListener getConnection(){return ClientPacketListener.net;}
            public void execute(Runnable r){org.blockharbor.widget.Run.jobs.add(r);}
        }""",
        'net.minecraft.client.multiplayer.ClientPacketListener':common+"""
            public class ClientPacketListener {
                public static ClientPacketListener net=new ClientPacketListener();
                public final PlayerInfo alice=new PlayerInfo(), bob=new PlayerInfo();
                public PlayerInfo getPlayerInfo(String name){return name.equals("Alice") ? alice : bob;}
            }""",
        'net.minecraft.client.multiplayer.PlayerInfo':common+"""
            public class PlayerInfo {
                private Supplier<PlayerSkin> skinLookup=()->new PlayerSkin();
                public PlayerSkin getSkin(){return skinLookup.get();}
            }""",
        'net.minecraft.world.entity.player.PlayerSkin':common+"""
            public class PlayerSkin {
                private ClientAsset.Texture texture, cloak;
                private PlayerModelType type;
                public ClientAsset.Texture body(){return texture;}
                public ClientAsset.Texture cape(){return cloak;}
                public ClientAsset.Texture elytra(){return null;}
                public PlayerModelType model(){return type;}
                public static PlayerSkin insecure(ClientAsset.Texture body, ClientAsset.Texture cape,
                        ClientAsset.Texture elytra, PlayerModelType model){
                    PlayerSkin s=new PlayerSkin();s.texture=body;s.cloak=cape;s.type=model;return s;
                }
                public int read(){return texture==null?0:TextureManager.tm.colors.get(texture.key());}
            }""",
        'net.minecraft.world.entity.player.PlayerModelType':'public enum PlayerModelType{SLIM,WIDE}',
        'net.minecraft.resources.Identifier':"""
            public class Identifier {
                public static Identifier fromNamespaceAndPath(String namespace,String path) {
                    if (!namespace.equals("blockharbor")) throw new AssertionError();
                    return new Identifier();
                }
            }""",
        'net.minecraft.core.ClientAsset':common+"""
            public class ClientAsset {
                public interface Texture {Identifier key();}
                public static class ResourceTexture implements Texture {
                    private Identifier id;
                    public ResourceTexture(Identifier id,Identifier path){assert id==path; this.id=id;}
                    public Identifier key(){return id;}
                }
            }""",
        IMAGE:"""public class NativeImage {
            public int color;
            public static int live;
            public NativeImage(int x,int y,boolean b){org.blockharbor.widget.Run.verifySize(x,y);live++;}
            public void setPixel(int x,int y,int color){this.color=color;}
            public void close(){live--;}
        }""",
        render+'TextureManager':common+"""
            public class TextureManager {
                public static final TextureManager tm=new TextureManager();
                public Map<Identifier,Integer> colors=new HashMap<>();
                public void release(Identifier key){colors.remove(key);}
            """ + ("""
                public void registerProvider(Identifier key,TextureProvider provider){
                    colors.put(key,provider.color);
                }
            """ if with_provider else """
                public void register(Identifier key,AbstractTexture texture){
                    colors.put(key,texture.color);texture.close();
                }
            """) + '}'
    }
    if with_provider:
        classes.update({
            render+'TextureResources':common+"""
                public class TextureResources {
                    public static int live;
                    public int color;
                    public static TextureResources from2dImage(Supplier<String> description,NativeImage image) {
                        live++;
                        TextureResources r=new TextureResources();r.color=image.color;return r;
                    }
                    public void close(){live--;}
                }""",
            render+'TextureProvider':'public class TextureProvider {int color;}',
            render+'ExternalTextureProvider':"""
                public class ExternalTextureProvider extends TextureProvider {
                    public ExternalTextureProvider(TextureResources r){color=r.color;}
                }"""
        })
    else:
        classes.update({
            render+'AbstractTexture':common+"""
                public class AbstractTexture {
                    int color; NativeImage pixels;
                    public void close(){pixels.close();}
                }""",
            render+'DynamicTexture':common+"""
                public class DynamicTexture extends AbstractTexture {
                    public DynamicTexture(Supplier<String> desc, NativeImage img){color=img.color;pixels=img;}
                }"""
        })
    run('named',classes,"""
        net.minecraft.client.multiplayer.ClientPacketListener n=net.minecraft.client.multiplayer.ClientPacketListener.net;
        settle(()->n.alice.getSkin().read()==BLUE && n.bob.getSkin().read()==RED);
        assert n.alice.getSkin().model().name().equals("SLIM");
        assert n.bob.getSkin().model().name().equals("WIDE");
        publish(BLUE,RED,true);
        settle(()->n.alice.getSkin().cape()!=null);
        assert n.bob.getSkin().cape()==null;
        assert net.minecraft.client.renderer.texture.TextureManager.tm.colors.get(n.alice.getSkin().cape().key())==CAPE;
        publish(BLUE,RED,true,true);
        settle(()->n.alice.getSkin().cape()!=null && n.bob.getSkin().cape()!=null && net.minecraft.client.renderer.texture.TextureManager.tm.colors.get(n.bob.getSkin().cape().key())==OTHER);
        publish(RED,BLUE);
        settle(()->n.alice.getSkin().read()==RED && n.bob.getSkin().read()==BLUE);
        assert n.alice.getSkin().cape()==null;
        assert net.minecraft.client.renderer.texture.TextureManager.tm.colors.size()==2;
        publish(BLUE,0);
        settle(()->n.alice.getSkin().read()==BLUE && n.bob.getSkin().read()==0);
        publish(0,0);
        settle(()->n.alice.getSkin().read()==0);
        assert com.mojang.blaze3d.platform.NativeImage.live==0;
        assert net.minecraft.client.renderer.texture.TextureManager.tm.colors.isEmpty();
    """+('assert net.minecraft.client.renderer.texture.TextureResources.live==0;' if with_provider else ''))
    print('PASS', variant or ('26.4.1' if with_provider else '26.1.2'),
          'provider' if with_provider else 'dynamic',
          'skin pair, texture swap, model, exit and disposal',flush=True)


if __name__ == '__main__':
    all_versions = [*OLD, *BINDINGS, *NAMED]
    assert len(set(all_versions)) == len(all_versions) == 70
    selected = ('1.8','1.8.9','1.12.2','1.14.4','1.16.5','1.17','1.18.2','1.19',
                '1.19.1','1.19.2','1.19.3','1.19.4','1.20.1','1.20.2','1.21.1',
                '1.21.2','1.21.5','1.21.9','1.21.11','26.1.2','26.4.1')
    if CLIENTS:
        assert CLIENTS.issubset(all_versions), sorted(CLIENTS-set(all_versions))
        selected = [v for v in all_versions if v in CLIENTS]
    elif os.environ.get('BH_HD_FULL') == '1':
        selected = all_versions
    for v in selected:
        if v in OLD:
            original(v)
        elif v in NAMED:
            named(v in ('26.4','26.4.1'), v)
        elif len(BINDINGS[v]) == 18:
            record(v)
        else:
            standard(v)
    print('PASS skin and cape fixtures at', SCALE*64, 'pixels,', len(selected), 'version labels')
