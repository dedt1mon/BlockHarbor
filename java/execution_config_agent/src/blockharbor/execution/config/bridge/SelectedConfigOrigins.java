package blockharbor.execution.config.bridge;

import java.lang.instrument.Instrumentation;
import java.nio.file.FileSystem;
import java.nio.file.Path;
import java.security.ProtectionDomain;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/** Retained archive authority plus exact observed definitions, separate from routing. */
final class SelectedConfigOrigins implements AutoCloseable {
    static final String FML="net/neoforged/fml/", NEO="net/neoforged/neoforge/";
    static final Map<String,String> PINS=Map.ofEntries(
        Map.entry(FML+"config/ConfigTracker",ConfigBridge.TARGET_SHA),
        Map.entry(FML+"config/ModConfig","f808464e312f83e2548c728c21b8911a188e8c9f1457f4aed8177d84ae4a15eb"),
        Map.entry(FML+"config/LoadedConfig","3826338c5a0c5b001e78da258600610e1f0f05761a96b4054509d1409b4c8451"),
        Map.entry(FML+"config/IConfigSpec$ILoadedConfig","382eb119d89be3605a7541a7937740065ce1462bdf68bb388875a1cb0d2cc586"),
        Map.entry(FML+"ModContainer","b21b0e39461ab25162e3963e2c7fe26a72b42dda193a8d26ec5dd8c0aa2d3e55"),
        Map.entry(FML+"ModList","8c00f6c48eb4ab4ec3ecc5e65db8d95d30aae6ddd43b8a8b064001e386acc88f"),
        Map.entry(FML+"loading/moddiscovery/ModInfo","58b2bca36bc98b96ab09c88699a0aeeca767b17adb2fc98ed79f14478296c68b"),
        Map.entry(FML+"loading/moddiscovery/ModFileInfo","d599b9d380db4fddd250c48c12b2fa13855847a095baf0788aa95897678d550b"),
        Map.entry(FML+"loading/moddiscovery/ModFile","e1fcf32e78e15c631ab22ff466a85d4f54d310ab44b9f490ca364e2fe83ef784"),
        Map.entry(NEO+"common/ModConfigSpec","7edd46a6754ef61d80804bb4a239883dd5c53bc0173cf3ba545f0e42770e0d36"),
        Map.entry(NEO+"common/NeoForgeConfig","dc6eb1c536846294d6ee8e986a85491f93d4d241b6166ff014f54c6ba259e23c"),
        Map.entry(NEO+"server/ServerLifecycleHooks","8e5b9a6cd4af5b98bff2106b03dd2386090718026ca7f5bc959167246a634549"),
        Map.entry("cpw/mods/niofs/union/UnionFileSystem","f08bb177b6950b7a6c47a8db5a0a814293d180b01bfbbdf28eeffe546f66645f"),
        Map.entry("cpw/mods/niofs/union/UnionFileSystemProvider","7d007396baf8b4576d281926451dcf540d7c452997483d340d2c8ecaa5020bb1"),
        Map.entry("cpw/mods/niofs/union/UnionPath","dcf7c552e2f3a59ad0d3bab64ed5d91717a49087ea7042f859415b2bbf8fcdcf"));
    final SelectedConfigDescriptor descriptor; final Instrumentation instrumentation;
    private final Map<Path,GuardedRead> guards=new LinkedHashMap<>();
    private final Map<String,Definition> definitions=new HashMap<>();
    private static final String WORLD="blockharbor/execution/world/bridge/WorldBridge";
    private final String worldSHA;
    private record Definition(Module module,ClassLoader loader) { }

    SelectedConfigOrigins(SelectedConfigDescriptor d,Instrumentation instrumentation)throws Exception {
        this.descriptor=d;this.instrumentation=instrumentation;
        retain(d.loader(),ConfigBridge.LOADER_SHA,4*1024*1024L);
        retain(d.secure(),SelectedConfigDescriptor.SECURE_SHA,1024*1024L);
        retain(d.consumer(),d.consumerSHA(),512*1024*1024L);
        if(d.world()!=null)retain(d.world(),d.worldSHA(),4*1024*1024L);
        worldSHA=d.world()==null?null:ConfigBridge.sha256(entry(d.world(),WORLD+".class"));
        for(Class<?> type:instrumentation.getAllLoadedClasses())if(type.getName().equals(WORLD.replace('/','.')))throw SelectedConfigDescriptor.invalid();
    }
    boolean handles(String name) {return PINS.containsKey(name)||worldSHA!=null&&WORLD.equals(name);}
    synchronized boolean observed(Class<?> type) {
        Definition definition=definitions.get(type.getName().replace('.','/'));
        return definition!=null && definition.loader()==type.getClassLoader() && definition.module()==type.getModule();
    }
    void accept(Module module,ClassLoader loader,String name,Class<?> redefined,ProtectionDomain domain,byte[] bytes)throws Exception {
        String pin=WORLD.equals(name)?worldSHA:PINS.get(name);if(pin==null)return;
        String actual=ConfigBridge.sha256(bytes);
        if(redefined!=null || !pin.equals(actual))throw SelectedConfigDescriptor.invalid();
        if(WORLD.equals(name)) {
            // Appended bootstrap classes intentionally have no CodeSource.
            // Require their actual first definition against the complete
            // retained owned JAR, before its own premain can initialize it.
            if(loader!=null||module==null||module.isNamed()||module.getClassLoader()!=null
                    ||domain!=null&&domain.getCodeSource()!=null)throw SelectedConfigDescriptor.invalid();
        } else if(name.startsWith("cpw/")) {
            if(module==null || !"cpw.mods.securejarhandler".equals(module.getName()) || !source(domain).equals(descriptor.secure()))throw SelectedConfigDescriptor.invalid();
        } else {
            String expected=name.startsWith(FML)?"fml_loader":"neoforge";
            Path path=name.startsWith(FML)?descriptor.loader():descriptor.consumer();
            if(module==null || !expected.equals(module.getName()))throw SelectedConfigDescriptor.invalid();
            union(domain,path);
        }
        synchronized(this) {
            if(definitions.putIfAbsent(name,new Definition(module,loader))!=null)throw SelectedConfigDescriptor.invalid();
        }
        if(module.isNamed())open(module,name.substring(0,name.lastIndexOf('/')).replace('/','.'));
    }
    boolean world(Class<?> type)throws Exception {
        if(worldSHA==null||!type.getName().equals(WORLD.replace('/','.'))||type.getClassLoader()!=null||!observed(type))return false;
        var resource=type.getResource("/"+WORLD+".class");
        if(resource==null||!resource.getProtocol().equals("jar"))return false;
        var connection=resource.openConnection();connection.setUseCaches(false);
        if(!(connection instanceof java.net.JarURLConnection jar)||!jar.getEntryName().equals(WORLD+".class")
                ||!jar.getJarFileURL().getProtocol().equals("file")
                ||!canonical(Path.of(jar.getJarFileURL().toURI())).equals(descriptor.world()))return false;
        try(var stream=connection.getInputStream()) {
            return ConfigBridge.sha256(stream.readNBytes(1024*1024+1)).equals(worldSHA);
        }
    }
    void open(Module module,String pkg) {
        Module helper=SelectedConfigBridge.class.getModule();
        instrumentation.redefineModule(module,Set.of(helper),Map.of(pkg,Set.of(helper)),Map.of(pkg,Set.of(helper)),Set.of(),Map.of());
    }
    void union(ProtectionDomain domain,Path expected)throws Exception {
        var location=domain.getCodeSource().getLocation().toURI();
        if(!"union".equals(location.getScheme()))throw SelectedConfigDescriptor.invalid();
        Path path=Path.of(location); union(path.getFileSystem(),expected);
    }
    void union(FileSystem fs,Path expected)throws Exception {
        Class<?> type=fs.getClass(),provider=fs.provider().getClass(),path=fs.getPath("/").getClass();
        if(!type.getName().equals("cpw.mods.niofs.union.UnionFileSystem") || !provider.getName().equals("cpw.mods.niofs.union.UnionFileSystemProvider")
                || !path.getName().equals("cpw.mods.niofs.union.UnionPath") || !observed(type)||!observed(provider)||!observed(path))throw SelectedConfigDescriptor.invalid();
        Object primary=type.getMethod("getPrimaryPath").invoke(fs);
        var method=type.getDeclaredMethod("getBasePaths");method.setAccessible(true);
        Object raw=method.invoke(fs);
        if(!(primary instanceof Path p) || !canonical(p).equals(expected) || !(raw instanceof List<?> list) || list.size()!=1
                || !(list.getFirst() instanceof Path member) || !canonical(member).equals(expected))throw SelectedConfigDescriptor.invalid();
    }
    int origin(Path path)throws Exception {
        path=canonical(path);
        for(int i=0;i<descriptor.origins().size();i++) {
            var row=descriptor.origins().get(i);
            if(path.equals(row.path())) {retain(path,row.sha256(),512*1024*1024L);return i;}
        }
        return -1;
    }
    synchronized void retain(Path path,String sha,long maximum)throws Exception {
        if(guards.containsKey(path)) {guards.get(path).verifyUnchanged();return;}
        GuardedRead guard=GuardedRead.open(path);
        try {
            if(guard.before().size()<=0 || guard.before().size()>maximum)throw SelectedConfigDescriptor.invalid();
            var digest=java.security.MessageDigest.getInstance("SHA-256");byte[] buffer=new byte[16384];int n;long size=0;
            while((n=guard.input().read(buffer))>=0) {size+=n;if(size>maximum)throw SelectedConfigDescriptor.invalid();digest.update(buffer,0,n);}
            guard.verifyUnchanged();
            if(size!=guard.before().size() || !java.util.HexFormat.of().formatHex(digest.digest()).equals(sha))throw SelectedConfigDescriptor.invalid();
            guards.put(path,guard);
        } catch(Exception|Error error) {guard.close();throw error;}
    }
    synchronized void verify()throws Exception {for(GuardedRead guard:guards.values())guard.verifyUnchanged();}
    static Path source(ProtectionDomain domain)throws Exception {
        if(domain==null||domain.getCodeSource()==null||domain.getCodeSource().getLocation()==null)throw SelectedConfigDescriptor.invalid();
        var uri=domain.getCodeSource().getLocation().toURI();
        if(!uri.getScheme().equals("file"))throw SelectedConfigDescriptor.invalid();return canonical(Path.of(uri));
    }
    static Path canonical(Path path)throws Exception {
        if(!path.isAbsolute()||!path.normalize().equals(path))throw SelectedConfigDescriptor.invalid();
        ConfigBridge.ordinary(path.toRealPath(java.nio.file.LinkOption.NOFOLLOW_LINKS),false);
        if(!path.toRealPath().equals(path.toRealPath(java.nio.file.LinkOption.NOFOLLOW_LINKS)))throw SelectedConfigDescriptor.invalid();
        return path.toRealPath();
    }
    private static byte[] entry(Path jar,String name)throws Exception {
        try(var zip=new java.util.zip.ZipFile(jar.toFile())) {
            var item=zip.getEntry(name);if(item==null||item.getSize()>1024*1024)throw SelectedConfigDescriptor.invalid();
            try(var in=zip.getInputStream(item)) {byte[] raw=in.readNBytes(1024*1024+1);if(raw.length!=item.getSize())throw SelectedConfigDescriptor.invalid();return raw;}
        }
    }
    @Override public synchronized void close() {
        for(GuardedRead guard:guards.values())try {guard.close();}catch(Exception ignored) { }
        guards.clear();
    }
}
