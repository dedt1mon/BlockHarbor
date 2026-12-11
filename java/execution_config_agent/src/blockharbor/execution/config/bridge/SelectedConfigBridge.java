package blockharbor.execution.config.bridge;

import java.lang.instrument.Instrumentation;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.security.ProtectionDomain;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.concurrent.locks.Lock;

/** Actual bounded FML registrations and successful selected acceptance, private only. */
public final class SelectedConfigBridge implements AutoCloseable {
    private static final String FML="net.neoforged.fml.", MOD_CONFIG=FML+"config.ModConfig";
    private static final String SPEC="net.neoforged.neoforge.common.ModConfigSpec";
    private static final String OWNER="net.neoforged.neoforge.common.NeoForgeConfig";
    private static final String LOAD="(Lnet/neoforged/fml/config/ModConfig;Ljava/nio/file/Path;Ljava/util/function/Function;)V";
    private static final long SAFE=9007199254740991L;
    private static final StackWalker WALK=StackWalker.getInstance(StackWalker.Option.RETAIN_CLASS_REFERENCE);
    private static volatile SelectedConfigBridge active;
    private final SelectedConfigDescriptor descriptor;
    private final SelectedConfigOrigins origins;
    private final IdentityHashMap<Object,Registration> registrations=new IdentityHashMap<>();
    private final List<Registration> order=new ArrayList<>();
    private final ThreadLocal<ArrayDeque<Token>> tokens=ThreadLocal.withInitial(ArrayDeque::new);
    private volatile boolean broken;
    private ClassLoader fmlLoader, gameLoader;
    private Object tracker, boundServer;
    private String worldSession;
    private long worldAt, generation=1, registryGeneration, sequence;
    private boolean closed;
    private Thread heartbeat;

    private static final class Registration {
        final int id; final Object config, spec, container; final String filename, scope, identity;
        final Integer entry, origin; final String role;
        long generation; String status="pending", digest, source="unavailable";
        Object loaded, server; Path path; boolean everRouted, publishedWorld;
        Registration(int id,Object config,Object spec,Object container,String filename,String scope,String identity,
                     Integer entry,Integer origin,String role) {
            this.id=id;this.config=config;this.spec=spec;this.container=container;this.filename=filename;
            this.scope=scope;this.identity=identity;this.entry=entry;this.origin=origin;this.role=role;
            if(!role.equals("selected")&&!role.equals("builtin-common-accepted"))status="unsupported";
        }
        boolean eligible() {return role.equals("selected")||role.equals("builtin-common-accepted");}
    }
    private static final class Token {
        final Registration row;final long generation;Capture capture;
        Token(Registration row,long generation) {this.row=row;this.generation=generation;}
    }
    private record Capture(Object loaded,Path path,String digest,Object server) { }
    // Busy is not evidence that an already accepted config changed. FML shares
    // this lock across every config of a mod, including other config scopes.
    private static final Capture LOCK_BUSY=new Capture(null,null,null,null);

    private SelectedConfigBridge(SelectedConfigDescriptor descriptor,Instrumentation instrumentation)throws Exception {
        this.descriptor=descriptor;this.origins=new SelectedConfigOrigins(descriptor,instrumentation);
    }
    static SelectedConfigBridge start(String option,Instrumentation instrumentation,Path agent)throws Exception {
        SelectedConfigDescriptor descriptor=SelectedConfigDescriptor.read(option);
        if(!agent.equals(descriptor.file().getParent().resolve("config-route.jar")) || active!=null)throw SelectedConfigDescriptor.invalid();
        SelectedConfigBridge result=new SelectedConfigBridge(descriptor,instrumentation);
        active=result;return result;
    }
    void beginHeartbeat() {
        heartbeat=Thread.ofPlatform().daemon().name("BlockHarbor selected config evidence").unstarted(() -> {
            while(!Thread.currentThread().isInterrupted()) {
                try {publish();}catch(Throwable ignored) {broken=true;}
                try {Thread.sleep(1000);}catch(InterruptedException stopped) {Thread.currentThread().interrupt();}
            }
        });
        heartbeat.start();
    }
    boolean interested(String name) {return origins.handles(name);}
    void defined(Module module,ClassLoader loader,String name,Class<?> redefined,ProtectionDomain domain,byte[] bytes) {
        if(broken)return;
        try {
            origins.accept(module,loader,name,redefined,domain,bytes);
            if(name.equals(ConfigBridge.TARGET))fmlLoader=loader;
            if(name.equals("net/neoforged/neoforge/common/ModConfigSpec"))gameLoader=loader;
        }catch(Throwable ignored) {broken=true;}
    }
    boolean usable() {return !broken;}
    void unavailable() {broken=true;}

    /** Called only by the exact wrapped global ConfigTracker.trackConfig. */
    public static void tracked(Object tracker,Object config) {
        SelectedConfigBridge bridge=active;if(bridge==null||bridge.broken)return;
        try {
            if(!bridge.caller("trackConfig",SelectedConfigPatcher.TRACK,7))return;
            bridge.track(tracker,config);
        }catch(Throwable ignored) {bridge.broken=true;}
    }
    private synchronized void track(Object owner,Object config)throws Exception {
        Class<?> type=checked(config,MOD_CONFIG);Class<?> trackerType=type(FML+"config.ConfigTracker",fmlLoader);
        if(owner!=trackerType.getField("INSTANCE").get(null) || owner.getClass()!=trackerType) return;
        if(tracker!=null && tracker!=owner)throw SelectedConfigDescriptor.invalid();tracker=owner;
        if(registrations.containsKey(config)||order.size()>=512)throw SelectedConfigDescriptor.invalid();
        String filename=(String)field(type,"fileName").get(config);
        Object enumValue=field(type,"type").get(config);
        String scope=enumValue instanceof Enum<?> e ? e.name():"UNKNOWN";
        if(!Set.of("COMMON","CLIENT","STARTUP","SERVER").contains(scope))scope="UNKNOWN";
        Object spec=field(type,"spec").get(config), container=field(type,"container").get(config);
        Integer entry=null;
        for(var candidate:descriptor.entries())if(candidate.relative().equals("config/"+filename)) {
            if(order.stream().anyMatch(r->Objects.equals(r.entry,candidate.index())))throw SelectedConfigDescriptor.invalid();
            entry=candidate.index();
        }
        Integer origin=null;String role=entry==null?"unselected":"unsupported", mod="unrecognized";
        try {
            Class<?> containerType=type(FML+"ModContainer",fmlLoader);
            if(!containerType.isInstance(container))throw SelectedConfigDescriptor.invalid();
            Object info=field(containerType,"modInfo").get(container);
            checked(info,FML+"loading.moddiscovery.ModInfo");
            mod=(String)call(info,"getModId");
            if(!mod.equals(field(containerType,"modId").get(container)))throw SelectedConfigDescriptor.invalid();
            Object fileInfo=call(info,"getOwningFile");checked(fileInfo,FML+"loading.moddiscovery.ModFileInfo");
            Object file=call(fileInfo,"getFile");checked(file,FML+"loading.moddiscovery.ModFile");
            if(call(file,"getModFileInfo")!=fileInfo || !identityList(call(fileInfo,"getMods"),info)
                    || !identityList(call(file,"getModInfos"),info))throw SelectedConfigDescriptor.invalid();
            Class<?> listType=type(FML+"ModList",fmlLoader);Object list=listType.getMethod("get").invoke(null);
            if(list==null || listType.getMethod("getModFileById",String.class).invoke(list,mod)!=fileInfo
                    || !identityList(call(list,"getMods"),info))throw SelectedConfigDescriptor.invalid();
            Object path=call(file,"getFilePath");if(!(path instanceof Path p))throw SelectedConfigDescriptor.invalid();
            int selectedOrigin=origins.origin(p);if(selectedOrigin<0)throw SelectedConfigDescriptor.invalid();
            Object secure=call(file,"getSecureJar");
            Class<?> secureApi=Class.forName("cpw.mods.jarhandling.SecureJar",false,file.getClass().getClassLoader());
            Object root=secureApi.getMethod("getRootPath").invoke(secure);
            if(!(root instanceof Path rootPath))throw SelectedConfigDescriptor.invalid();origins.union(rootPath.getFileSystem(),descriptor.origins().get(selectedOrigin).path());
            origin=selectedOrigin;
            checked(spec,SPEC);
            if(gameLoader!=spec.getClass().getClassLoader())throw SelectedConfigDescriptor.invalid();
            if(entry!=null && descriptor.entries().get(entry).supported() && !scope.equals("UNKNOWN"))role="selected";
            if(origin==0 && mod.equals("neoforge")) {
                Class<?> neo=type(OWNER,gameLoader);
                if(scope.equals("COMMON") && filename.equals("neoforge-common.toml") && field(neo,"commonSpec").get(null)==spec && entry==null)role="builtin-common-accepted";
                else if(scope.equals("SERVER") && filename.equals("neoforge-server.toml") && field(neo,"serverSpec").get(null)==spec && entry==null)role="builtin-server-accepted";
            }
        } catch(Exception failure) {role=entry==null?"unsupported":"unsupported";origin=null;}
        String identity=ConfigBridge.sha256(("FML-registered/1\n"+order.size()+"\n"+mod+"\n"+scope+"\n"+filename+"\n"
                +(origin==null?"unknown":descriptor.origins().get(origin).sha256())+"\n"+role).getBytes(StandardCharsets.UTF_8));
        Registration row=new Registration(order.size(),config,spec,container,filename,scope,identity,entry,origin,role);
        registrations.put(config,row);order.add(row);registryGeneration++;next();
    }

    /** Resolves only an accepted exact registration, after native world override selection. */
    static Path resolve(Path base,String name,Object config)throws Exception {
        SelectedConfigBridge bridge=active;if(bridge==null)return null;
        if(!bridge.caller("openConfig","(Lnet/neoforged/fml/config/ModConfig;Ljava/nio/file/Path;Ljava/nio/file/Path;)V",76))return null;
        synchronized(bridge) {
            Registration row=bridge.registrations.get(config);
            if(row==null||!row.role.equals("selected"))return null;
            if(bridge.broken || !row.filename.equals(name))throw SelectedConfigDescriptor.invalid();
            bridge.identity(row);bridge.origins.verify();
            var entry=bridge.descriptor.entries().get(row.entry);
            Path result;
            if(base.equals(bridge.descriptor.instance().resolve("config"))) {
                SelectedConfigDescriptor.verifySeed(entry);SelectedConfigDescriptor.verifyWorking(entry,!row.everRouted);
                row.source="private-seed";row.everRouted=true;result=entry.working();
            } else if(row.scope.equals("SERVER")) {
                // The exact upstream resolver already selected an existing
                // world override. Keep that path, watcher and save behavior.
                result=base.resolve(name);ConfigBridge.ordinary(result,false);row.source="world-override";
            } else throw SelectedConfigDescriptor.invalid();
            row.path=result;return result;
        }
    }
    public static Object enter(Object config) {
        SelectedConfigBridge bridge=active;if(bridge==null||bridge.broken)return null;
        try {
            if(!bridge.caller("loadConfig",LOAD,1))return null;
            synchronized(bridge) {
                Registration row=bridge.registrations.get(config);if(row==null||!row.eligible())return null;
                bridge.identity(row);row.generation=bridge.next();row.status="pending";row.digest=null;row.loaded=null;row.server=null;row.publishedWorld=false;
                if(row.role.equals("builtin-common-accepted"))row.source="builtin-common";
                Token token=new Token(row,row.generation);bridge.tokens.get().push(token);return token;
            }
        }catch(Throwable ignored) {bridge.broken=true;return null;}
    }
    static void accepted(Object config,Object loaded) {
        SelectedConfigBridge bridge=active;if(bridge==null||bridge.broken)return;
        try {
            if(!bridge.caller(SelectedConfigPatcher.DELEGATE,LOAD,199))return;
            synchronized(bridge) {
                Token token=bridge.tokens.get().peek();
                if(token==null||token.row.config!=config||token.row.generation!=token.generation)return;
                Capture capture=bridge.capture(token.row);
                if(capture==null||capture==LOCK_BUSY||capture.loaded()!=loaded)throw SelectedConfigDescriptor.invalid();token.capture=capture;
            }
        }catch(Throwable ignored) { /* wrapper return commits failure explicitly */ }
    }
    public static void returned(Object value) {finish(value,false);}
    public static void failed(Object value) {finish(value,true);}
    private static void finish(Object value,boolean failure) {
        SelectedConfigBridge bridge=active;if(bridge==null||!(value instanceof Token token))return;
        try {
            if(!bridge.caller("loadConfig",LOAD,failure?19:12))return;
            synchronized(bridge) {
                if(bridge.tokens.get().peek()!=token)throw SelectedConfigDescriptor.invalid();bridge.tokens.get().pop();
                Registration row=token.row;if(row.generation!=token.generation)return;
                Capture capture=failure?null:token.capture;
                if(capture==null||bridge.broken) {bridge.invalidate(row);return;}
                row.loaded=capture.loaded();row.path=capture.path();row.digest=capture.digest();row.server=capture.server();
                row.status="observed";
            }
        }catch(Throwable ignored) {bridge.broken=true;}
    }
    private Capture capture(Registration row)throws Exception {
        identity(row);Lock lock=(Lock)field(row.config.getClass(),"lock").get(row.config);
        if(!lock.tryLock())return LOCK_BUSY;
        try {
            Object loaded=field(row.config.getClass(),"loadedConfig").get(row.config);
            if(loaded==null)return null;checked(loaded,FML+"config.LoadedConfig");
            Class<?> api=type(FML+"config.IConfigSpec$ILoadedConfig",fmlLoader);
            Object raw=api.getMethod("config").invoke(loaded);
            Class<?> night=Class.forName("com.electronwill.nightconfig.core.UnmodifiableConfig",false,fmlLoader);
            String digest;
            if(row.role.equals("builtin-common-accepted")) {
                Object map=night.getMethod("valueMap").invoke(raw);if(!(map instanceof Map<?,?> values))return null;
                digest=ConfigBridge.sha256(ConfigBridge.canonical(values));
            } else digest=SelectedConfigValues.digest(raw,night);
            Object path=call(row.config,"getFullPath");if(!(path instanceof Path actual))return null;
            if(row.role.equals("selected") && (row.path==null||!actual.equals(row.path)))return null;
            if(row.role.equals("builtin-common-accepted") && !actual.equals(descriptor.instance().resolve("config/neoforge-common.toml"))
                    && !actual.equals(descriptor.inputs().getParent().resolve("config-work/neoforge-common.toml")))return null;
            Object server=null;
            if(row.scope.equals("SERVER")) {
                Class<?> hooks=type("net.neoforged.neoforge.server.ServerLifecycleHooks",gameLoader);
                server=hooks.getMethod("getCurrentServer").invoke(null);if(server==null)return null;
            }
            return new Capture(loaded,actual,digest,server);
        } finally {lock.unlock();}
    }
    private void identity(Registration row)throws Exception {
        Class<?> type=checked(row.config,MOD_CONFIG);
        if(field(type,"spec").get(row.config)!=row.spec || field(type,"container").get(row.config)!=row.container
                || !row.filename.equals(field(type,"fileName").get(row.config)) || !row.scope.equals(((Enum<?>)field(type,"type").get(row.config)).name()))throw SelectedConfigDescriptor.invalid();
        checked(row.spec,SPEC);
    }

    /** Non-throwing fanout from the pinned bootstrap world observer only. */
    public static void bindWorld(Object server,String session) {
        SelectedConfigBridge bridge=active;if(bridge==null||bridge.broken||bridge.descriptor.world()==null)return;
        try {
            Class<?> caller=WALK.walk(frames->frames.skip(1).findFirst().orElseThrow().getDeclaringClass());
            if(!bridge.origins.world(caller))return;
            if((server==null)!=(session==null)||session!=null&&!session.matches("[0-9a-f]{32}"))return;
            synchronized(bridge) {
                Object prior=bridge.boundServer;String priorSession=bridge.worldSession;
                if(!Objects.equals(session,priorSession)||server!=prior) {
                    for(Registration row:bridge.order)if(row.scope.equals("SERVER")&&row.status.equals("observed")) {
                        if(row.server==prior && (server!=prior || !Objects.equals(priorSession,session))
                                || server!=null && row.server!=server)bridge.invalidate(row);
                    }
                    bridge.boundServer=server;bridge.worldSession=session;bridge.next();
                }
                bridge.worldAt=System.nanoTime();
            }
        }catch(Throwable ignored) {bridge.broken=true;}
    }

    private synchronized void publish()throws Exception {
        if(closed)return;
        boolean registryReady=false;
        if(!broken && fmlLoader!=null) {
            origins.verify();
            Class<?> trackerType=type(FML+"config.ConfigTracker",fmlLoader);
            Object global=trackerType.getField("INSTANCE").get(null);
            if(tracker==null)tracker=global;
            Object map=field(trackerType,"fileMap").get(global);
            if(global!=tracker || !(map instanceof Map<?,?> configs) || configs.size()>512)throw SelectedConfigDescriptor.invalid();
            registryReady=configs.size()==order.size();
            if(registryReady)for(Object config:configs.values())if(!registrations.containsKey(config)){registryReady=false;break;}
            boolean deferred=false;
            for(Registration row:order)if(row.status.equals("observed")) {
                Capture current=capture(row);
                // Never wait for FML while holding this monitor: an FML
                // callback may hold the shared mod lock and need our monitor.
                // Busy alone changes no row. Defer the complete publication;
                // the receiver's ordinary freshness limit still applies.
                if(current==LOCK_BUSY){deferred=true;continue;}
                // Do retain a real invalidation observed for another mod even
                // if publication is deferred. Its later revert cannot recover
                // the same accepted generation.
                if(current==null||current.loaded()!=row.loaded||!current.path().equals(row.path)||!current.digest().equals(row.digest)||current.server()!=row.server)invalidate(row);
            }
            if(deferred)return;
        }
        if(sequence==SAFE)throw SelectedConfigDescriptor.invalid();sequence++;
        String currentWorld=worldSession;
        boolean freshWorld=currentWorld!=null && System.nanoTime()-worldAt>=0 && System.nanoTime()-worldAt<=5_000_000_000L;
        if(!freshWorld)currentWorld=null;
        if(!freshWorld)for(Registration row:order)if(row.scope.equals("SERVER")&&row.publishedWorld&&row.status.equals("observed"))invalidate(row);
        Map<String,Object> value=new LinkedHashMap<>();
        value.put("format","BlockHarborSelectedConfigReceipt/1");value.put("policy",SelectedConfigDescriptor.POLICY);
        value.put("config",descriptor.digest());value.put("runId",descriptor.run());value.put("profileId",descriptor.profile());
        value.put("slot",descriptor.slot());value.put("snapshotId",descriptor.snapshot());value.put("nonce",descriptor.nonce());
        value.put("pid",ProcessHandle.current().pid());value.put("sequence",sequence);value.put("registryGeneration",registryGeneration);
        value.put("generation",generation);value.put("state",broken?"unavailable":"ready");value.put("registryReady",registryReady&&!broken);
        value.put("worldSessionId",currentWorld);
        List<Map<String,Object>> rows=new ArrayList<>(),entries=new ArrayList<>();
        for(Registration row:order)rows.add(row(row,currentWorld));value.put("registrations",rows);
        for(var entry:descriptor.entries()) {
            Registration registered=null;for(Registration row:order)if(Objects.equals(row.entry,entry.index()))registered=row;
            Map<String,Object> item=new LinkedHashMap<>();item.put("index",entry.index());item.put("registration",registered==null?null:registered.id);
            if(registered==null) {item.put("status",entry.supported()?"pending":"unsupported");item.put("generation",null);item.put("valuesDigest",null);
                item.put("scope","UNKNOWN");item.put("sourceMode","unavailable");item.put("worldSessionId",null);
            } else for(String key:List.of("status","generation","valuesDigest","scope","sourceMode","worldSessionId"))item.put(key,rows.get(registered.id).get(key));
            entries.add(item);
        }
        value.put("entries",entries);write(json(value).getBytes(StandardCharsets.UTF_8));
    }
    private Map<String,Object> row(Registration row,String currentWorld) {
        boolean observed=!broken && row.status.equals("observed") && (!row.scope.equals("SERVER") || currentWorld!=null&&row.server==boundServer);
        if(observed&&row.scope.equals("SERVER"))row.publishedWorld=true;
        Map<String,Object> value=new LinkedHashMap<>();value.put("id",row.id);value.put("identity",row.identity);value.put("entry",row.entry);
        value.put("scope",row.scope);value.put("origin",row.origin);value.put("role",row.role);
        value.put("status",observed?"observed":row.status.equals("observed")?"pending":row.status);
        value.put("generation",row.generation==0?null:row.generation);value.put("valuesDigest",observed?row.digest:null);
        value.put("sourceMode",row.source);value.put("worldSessionId",observed&&row.scope.equals("SERVER")?currentWorld:null);return value;
    }
    private void write(byte[] raw)throws Exception {
        if(raw.length>SelectedConfigDescriptor.MAX_REPORT)throw SelectedConfigDescriptor.invalid();
        Path receipt=descriptor.receipt(),temp=receipt.resolveSibling(receipt.getFileName()+"."+java.util.UUID.randomUUID().toString().replace("-","")+".tmp");
        ConfigBridge.ordinary(receipt.getParent(),true);
        if(Files.exists(receipt,LinkOption.NOFOLLOW_LINKS))ConfigBridge.ordinary(receipt,false);
        try {
            try(FileChannel channel=FileChannel.open(temp,StandardOpenOption.CREATE_NEW,StandardOpenOption.WRITE,LinkOption.NOFOLLOW_LINKS)) {
                ByteBuffer buffer=ByteBuffer.wrap(raw);while(buffer.hasRemaining())channel.write(buffer);channel.force(true);
            }
            Files.move(temp,receipt,StandardCopyOption.ATOMIC_MOVE,StandardCopyOption.REPLACE_EXISTING);
        } finally {Files.deleteIfExists(temp);}
    }
    private void invalidate(Registration row) {if(!row.status.equals("unavailable"))next();row.status="unavailable";row.digest=null;row.loaded=null;row.server=null;}
    private long next() {if(generation==SAFE)throw SelectedConfigDescriptor.invalid();return ++generation;}
    private boolean caller(String method,String descriptor,int offset) {
        return WALK.walk(frames->frames.filter(frame->frame.getDeclaringClass()!=SelectedConfigBridge.class&&frame.getDeclaringClass()!=ConfigBridge.class)
                .findFirst().map(frame->frame.getClassName().equals(FML+"config.ConfigTracker")&&frame.getMethodName().equals(method)
                &&frame.getDescriptor().equals(descriptor)&&frame.getByteCodeIndex()==offset&&origins.observed(frame.getDeclaringClass())).orElse(false));
    }
    private Class<?> type(String name,ClassLoader loader)throws Exception {Class<?> type=Class.forName(name,false,loader);if(!origins.observed(type))throw SelectedConfigDescriptor.invalid();return type;}
    private Class<?> checked(Object value,String name)throws Exception {if(value==null||!value.getClass().getName().equals(name)||!origins.observed(value.getClass()))throw SelectedConfigDescriptor.invalid();return value.getClass();}
    private static Field field(Class<?> type,String name)throws Exception {Field field=type.getDeclaredField(name);field.setAccessible(true);return field;}
    private static Object call(Object object,String name)throws Exception {return object.getClass().getMethod(name).invoke(object);}
    private static boolean identityList(Object raw,Object wanted) {return raw instanceof List<?> list && list.stream().anyMatch(item->item==wanted);}
    private static String json(Object value) {
        if(value==null)return "null";
        if(value instanceof String text) {StringBuilder result=new StringBuilder("\"");for(int i=0;i<text.length();i++){char c=text.charAt(i);if(c=='"'||c=='\\')result.append('\\').append(c);else if(c<32)result.append(String.format(java.util.Locale.ROOT,"\\u%04x",(int)c));else result.append(c);}return result.append('"').toString();}
        if(value instanceof Number||value instanceof Boolean)return value.toString();
        if(value instanceof List<?> list)return "["+String.join(",",list.stream().map(SelectedConfigBridge::json).toList())+"]";
        if(value instanceof Map<?,?> map){List<String> pairs=new ArrayList<>();for(var e:map.entrySet())pairs.add(json(e.getKey())+":"+json(e.getValue()));return "{"+String.join(",",pairs)+"}";}
        throw SelectedConfigDescriptor.invalid();
    }
    @Override public synchronized void close() {closed=true;if(heartbeat!=null)heartbeat.interrupt();origins.close();}
}
