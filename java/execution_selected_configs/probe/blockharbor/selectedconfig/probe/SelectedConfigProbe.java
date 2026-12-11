package blockharbor.selectedconfig.probe;

import com.google.gson.GsonBuilder;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import com.electronwill.nightconfig.core.file.FileWatcher;
import cpw.mods.jarhandling.JarContents;
import cpw.mods.modlauncher.api.ServiceRunner;
import java.lang.reflect.Field;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.concurrent.locks.Lock;
import java.util.function.BooleanSupplier;
import java.util.function.Function;
import net.neoforged.bus.api.BusBuilder;
import net.neoforged.bus.api.IEventBus;
import net.neoforged.fml.ModContainer;
import net.neoforged.fml.ModList;
import net.neoforged.fml.config.ConfigTracker;
import net.neoforged.fml.config.ModConfig;
import net.neoforged.fml.event.config.ModConfigEvent;
import net.neoforged.fml.loading.FMLConfig;
import net.neoforged.fml.loading.FMLPaths;
import net.neoforged.fml.loading.moddiscovery.ModFile;
import net.neoforged.fml.loading.moddiscovery.ModInfo;
import net.neoforged.fml.loading.moddiscovery.readers.JarModsDotTomlModFileReader;
import net.neoforged.neoforge.common.ModConfigSpec;
import net.neoforged.neoforgespi.locating.ModFileDiscoveryAttributes;

/** Real FML/NightConfig engine; controlled registered specs and server identities. */
public final class SelectedConfigProbe {
    private static Path root,instance,receipt;private static ClassLoader loader;
    private static Object worldBridge;private static Method bind;private static Class<?> bindingClass;
    private static final List<String> checks=new ArrayList<>();
    private static final Map<String,JsonObject> snapshots=new LinkedHashMap<>();
    private SelectedConfigProbe() { }
    public static ServiceRunner supplier() {return SelectedConfigProbe::run;}

    @SuppressWarnings("deprecation")
    private static void run()throws Throwable {
        root=Path.of(System.getProperty("proof.root")).toRealPath();instance=Path.of(System.getProperty("proof.instance")).toRealPath();
        receipt=root.resolve("selected-configs.receipt");loader=Thread.currentThread().getContextClassLoader();
        require("true".equals(System.getProperty("proof.official.at.loaded")),"genuine-official-at-before-game-classes");
        require(loader.getClass().getName().equals("cpw.mods.modlauncher.TransformingClassLoader"),"genuine-modlauncher-loader");
        FMLPaths.loadAbsolutePaths(instance);FMLConfig.load();
        Path universal=Path.of(System.getProperty("proof.selected.consumer")).toRealPath();
        ModFile file=(ModFile)JarModsDotTomlModFileReader.createModFile(JarContents.of(universal),ModFileDiscoveryAttributes.DEFAULT);
        if(file.getModFileInfo()==null)file.identifyMods();
        ModInfo info=(ModInfo)file.getModInfos().stream().filter(m->m.getModId().equals("neoforge")).findFirst().orElseThrow();
        Class.forName("net.neoforged.fml.loading.LoadingModList",true,loader)
                .getMethod("of",List.class,List.class,List.class,List.class,Map.class)
                .invoke(null,List.of(),List.of(file),List.of(info),List.of(),Map.of());
        ModList list=ModList.of(List.of(file),List.of(info));
        AtomicInteger loading=new AtomicInteger(),reloading=new AtomicInteger(),unloading=new AtomicInteger();
        IEventBus bus=BusBuilder.builder().build();
        bus.addListener(ModConfigEvent.Loading.class,e->loading.incrementAndGet());
        bus.addListener(ModConfigEvent.Reloading.class,e->reloading.incrementAndGet());
        bus.addListener(ModConfigEvent.Unloading.class,e->unloading.incrementAndGet());bus.start();
        ModContainer container=new ModContainer(info){@Override public IEventBus getEventBus(){return bus;}};
        Method setLoaded=ModList.class.getDeclaredMethod("setLoadedMods",List.class);setLoaded.setAccessible(true);setLoaded.invoke(list,List.of(container));
        require(list.getModFileById("neoforge")==file.getModFileInfo()&&list.getModContainerById("neoforge").orElseThrow()==container,"actual-modinfo-modfile-container-identity");
        ConfigTracker tracker=ConfigTracker.INSTANCE;
        Class<?> owner=Class.forName("net.neoforged.neoforge.common.NeoForgeConfig",true,loader);
        Field commonField=owner.getDeclaredField("commonSpec");commonField.setAccessible(true);
        ModConfig builtin=tracker.registerConfig(ModConfig.Type.COMMON,(ModConfigSpec)commonField.get(null),container,"neoforge-common.toml");
        ModConfig common=tracker.registerConfig(ModConfig.Type.COMMON,spec(),container,"owned-common.toml");
        ModConfig client=tracker.registerConfig(ModConfig.Type.CLIENT,spec(),container,"owned-client.toml");
        ModConfig startup=tracker.registerConfig(ModConfig.Type.STARTUP,spec(),container,"owned-startup.toml");
        ModConfig server=tracker.registerConfig(ModConfig.Type.SERVER,spec(),container,"owned-server.toml");
        ModConfig unselectedConfig=tracker.registerConfig(ModConfig.Type.CLIENT,spec(),container,"unselected-private.toml");
        // A different tracker cannot acquire the real registry's filename/spec authority.
        ConfigTracker foreign=new ConfigTracker();
        ModConfig foreignConfig=foreign.registerConfig(ModConfig.Type.CLIENT,spec(),container,"owned-client.toml");
        Path foreignBase=root.resolve("foreign-config");Files.createDirectories(foreignBase);
        Files.writeString(foreignBase.resolve("owned-client.toml"),"value = 99\n",StandardCharsets.UTF_8);
        foreign.loadConfigs(ModConfig.Type.CLIENT,foreignBase);
        require(foreignConfig.getFullPath().equals(foreignBase.resolve("owned-client.toml")),"foreign-tracker-same-name-not-routed");
        foreign.unloadConfigs(ModConfig.Type.CLIENT);drain();
        tracker.loadConfigs(ModConfig.Type.COMMON,instance.resolve("config"));
        tracker.loadConfigs(ModConfig.Type.CLIENT,instance.resolve("config"));
        await(()->observed(0)&&observed(1)&&observed(2)&&builtinObserved(),"actual selected and builtin acceptance");
        require(common.getFullPath().equals(work(0))&&client.getFullPath().equals(work(1))&&startup.getFullPath().equals(work(2)),"actual-common-client-startup-private-paths");
        require(number(common)==11&&number(client)==22&&number(startup)==33,"actual-selected-values-not-live-sources");
        boolean legacy=Boolean.getBoolean("proof.selected.commonRoute");
        Path builtinPath=legacy?root.resolve("config-work/neoforge-common.toml"):instance.resolve("config/neoforge-common.toml");
        require(builtin.getSpec()==commonField.get(null)&&builtin.getFullPath().equals(builtinPath),"builtin-common-current-acceptance-matches-actual-route");
        require(legacy==Files.isRegularFile(root.resolve("config-route.receipt")),"legacy-common-initial-receipt-coexists-only-when-configured");
        JsonObject first=report();require(first.getAsJsonArray("registrations").size()==6,"registry-counts-unselected-without-values");
        JsonObject unselected=first.getAsJsonArray("registrations").get(5).getAsJsonObject();
        require(unselected.get("role").getAsString().equals("unselected")&&unselected.get("valuesDigest").isJsonNull(),"unselected-values-never-captured");
        snapshots.put("initial",report());
        Map<String,Object> contention=sharedLockContention(List.of(builtin,common,client,startup,server,unselectedConfig));
        long commonFirst=generation(0);
        drain();common.getLoadedConfig().config().set("value",44);common.getLoadedConfig().save();
        await(()->number(common)==44&&observed(0)&&generation(0)>commonFirst,"actual selected save/watch acceptance");
        long saved=generation(0);
        require(Files.readString(work(0)).contains("44")&&!Files.readString(instance.resolve("config/owned-common.toml")).contains("44"),"original-save-and-watcher-stay-private");
        common.getLoadedConfig().config().set("value",45);
        await(()->status(0).equals("unavailable"),"silent accepted-tree mutation invalidation");
        common.getLoadedConfig().config().set("value",44);Thread.sleep(1200);
        require(status(0).equals("unavailable"),"same-generation-revert-cannot-revive");
        Files.writeString(work(0),"value = \"wrong-type\"\n",StandardCharsets.UTF_8);
        await(()->number(common)==7&&observed(0)&&generation(0)>saved,"genuine spec correction accepted");
        require(Files.readString(work(0)).contains("7"),"genuine-spec-correction-written-by-fml");
        long corrected=generation(0);
        Files.writeString(work(0),"value = [\n",StandardCharsets.UTF_8);
        await(()->number(common)==7&&observed(0)&&generation(0)>corrected,"genuine parser error recovery accepts corrected defaults");
        require(Files.readString(work(0)).contains("7"),"genuine-parser-recovery-correction-preserved");
        drain();Thread.sleep(1200);
        Method load=ConfigTracker.class.getDeclaredMethod("loadConfig",ModConfig.class,Path.class,Function.class);load.setAccessible(true);
        RuntimeException failure=new IllegalStateException("owned selected config event-factory failure");
        try {
            load.invoke(null,common,work(0),(Function<ModConfig,ModConfigEvent>) ignored->{throw failure;});
            throw new AssertionError("Expected original callback failure");
        }catch(InvocationTargetException error) {require(error.getCause()==failure,"original-fml-callback-exception-identity-preserved");}
        await(()->status(0).equals("unavailable"),"failed actual acceptance invalidated receipt");
        snapshots.put("failure",report());
        Files.writeString(work(0),"value = 55\n",StandardCharsets.UTF_8);
        await(()->number(common)==55&&observed(0)&&generation(0)>corrected,"new-success-recovers-after-callback-failure");
        require(reloading.get()>0&&loading.get()>=5,"original-loading-reloading-events-preserved");

        Class<?> lifecycle=Class.forName("net.neoforged.neoforge.server.ServerLifecycleHooks",true,loader);
        Field current=lifecycle.getDeclaredField("currentServer");current.setAccessible(true);
        Class.forName("net.minecraft.SharedConstants",true,loader).getMethod("tryDetectVersion").invoke(null);
        Class.forName("net.minecraft.server.Bootstrap",true,loader).getMethod("bootStrap").invoke(null);
        Class<?> integrated=Class.forName("net.minecraft.client.server.IntegratedServer",false,loader);
        Object a=allocate(integrated),b=allocate(integrated);current.set(null,a);
        setupBinding();bind(a,"a".repeat(32));
        Path override=instance.resolve("saves/selected-config-fixture/serverconfig");Files.createDirectories(override);
        tracker.loadConfigs(ModConfig.Type.SERVER,instance.resolve("config"),override);bind(a,"a".repeat(32));
        await(()->observed(3),"server accepted selected seed");
        require(server.getFullPath().equals(work(3))&&number(server)==66,"server-without-override-consumes-independent-seed");
        snapshots.put("serverSeed",report());
        long serverSeed=generation(3);
        tracker.unloadConfigs(ModConfig.Type.SERVER);drain();
        await(()->status(3).equals("unavailable"),"server-unload-invalidates-current-proof");
        Files.writeString(override.resolve("owned-server.toml"),"value = 77\n",StandardCharsets.UTF_8);
        tracker.loadConfigs(ModConfig.Type.SERVER,instance.resolve("config"),override);bind(a,"a".repeat(32));
        await(()->observed(3)&&generation(3)>serverSeed,"actual existing server override accepted");
        require(server.getFullPath().equals(override.resolve("owned-server.toml"))&&number(server)==77&&entry(3).get("sourceMode").getAsString().equals("world-override"),"server-override-choice-and-source-mode-preserved");
        snapshots.put("serverOverride",report());
        bind(b,"b".repeat(32));await(()->status(3).equals("unavailable"),"wrong-server-world-binding-rejected");
        snapshots.put("wrongWorld",report());
        bind(a,"a".repeat(32));Thread.sleep(1200);require(status(3).equals("unavailable"),"old-world-proof-cannot-revive");
        tracker.unloadConfigs(ModConfig.Type.SERVER);drain();current.set(null,b);
        tracker.loadConfigs(ModConfig.Type.SERVER,instance.resolve("config"),override);
        bind(null,null);bind(b,"b".repeat(32));
        await(()->observed(3),"future-server-candidate-survives-old-world-close");
        require(entry(3).get("worldSessionId").getAsString().equals("b".repeat(32)),"fresh-current-world-bound-server-receipt");
        snapshots.put("serverNext",report());
        current.set(null,null);tracker.unloadConfigs(ModConfig.Type.SERVER);drain();bind(null,null);
        await(()->status(3).equals("unavailable"),"closed-server-unavailable");
        snapshots.put("closed",report());
        require(stableSnapshots(),"unrelated-config-acceptance-survives-all-phases");
        tracker.unloadConfigs(ModConfig.Type.COMMON);tracker.unloadConfigs(ModConfig.Type.CLIENT);tracker.unloadConfigs(ModConfig.Type.STARTUP);drain();
        require(unloading.get()>=6,"original-unloading-events-preserved");
        Map<String,Object> result=new LinkedHashMap<>();result.put("status","passed");result.put("checks",checks);
        result.put("fullFmlLifecycle",false);result.put("controlledSpecRegistration",true);result.put("genuineModInfoAndModFile",true);
        result.put("manualConstructorFreeServerIdentity",true);result.put("manualWorldBinding",true);result.put("worldOpened",false);
        result.put("fmlModule",ConfigTracker.class.getModule().getName());result.put("consumerModule",owner.getModule().getName());
        result.put("commonGenerations",List.of(commonFirst,saved,corrected));result.put("serverSeedGeneration",serverSeed);
        result.put("registryCount",6);result.put("selectedCount",4);
        result.put("legacyCommonConfigured",legacy);result.put("receiptSnapshots",snapshots);result.put("lockContention",contention);
        Files.writeString(root.resolve("result.json"),new GsonBuilder().serializeNulls().create().toJson(result),StandardCharsets.UTF_8);
    }
    private static ModConfigSpec spec(){ModConfigSpec.Builder b=new ModConfigSpec.Builder();b.defineInRange("value",7,0,100);return b.build();}
    private static Path work(int i){return root.resolve(String.format(java.util.Locale.ROOT,"selected-config-work/%04d.toml",i));}
    private static long number(ModConfig c){return ((Number)c.getLoadedConfig().config().get("value")).longValue();}
    private static JsonObject report(){try{return JsonParser.parseString(Files.readString(receipt)).getAsJsonObject();}catch(Exception e){return new JsonObject();}}
    private static JsonObject entry(int i){return report().getAsJsonArray("entries").get(i).getAsJsonObject();}
    private static String status(int i){try{return entry(i).get("status").getAsString();}catch(Exception e){return "missing";}}
    private static boolean observed(int i){return status(i).equals("observed");}
    private static long generation(int i){try{return entry(i).get("generation").getAsLong();}catch(Exception e){return 0;}}
    private static boolean builtinObserved(){try{for(var row:report().getAsJsonArray("registrations")){var r=row.getAsJsonObject();if(r.get("role").getAsString().equals("builtin-common-accepted"))return r.get("status").getAsString().equals("observed");}return false;}catch(Exception e){return false;}}
    private static Map<String,Object> sharedLockContention(List<ModConfig> configs)throws Exception {
        Field lockField=ModConfig.class.getDeclaredField("lock");lockField.setAccessible(true);
        Lock lock=(Lock)lockField.get(configs.getFirst());boolean shared=true;
        for(ModConfig config:configs)shared&=lockField.get(config)==lock;
        require(shared,"genuine-config-lock-shared-across-scopes");
        Class<?> bridgeType=Class.forName("blockharbor.execution.config.bridge.SelectedConfigBridge",false,null);
        Field active=bridgeType.getDeclaredField("active");active.setAccessible(true);Object bridge=active.get(null);
        Method publish=bridgeType.getDeclaredMethod("publish");publish.setAccessible(true);
        Field sequence=bridgeType.getDeclaredField("sequence"),generation=bridgeType.getDeclaredField("generation");
        sequence.setAccessible(true);generation.setAccessible(true);
        drain();synchronized(bridge){publish.invoke(bridge);}
        CountDownLatch held=new CountDownLatch(1),release=new CountDownLatch(1);
        AtomicReference<Throwable> failed=new AtomicReference<>();
        Thread holder=Thread.ofPlatform().name("owned FML mod-lock holder").unstarted(()->{
            lock.lock();try {held.countDown();if(!release.await(10,TimeUnit.SECONDS))throw new AssertionError("lock test release timed out");}
            catch(Throwable error){failed.set(error);}finally{lock.unlock();}
        });
        holder.start();long beforeSequence,beforeGeneration;JsonObject before;
        try {
            if(!held.await(10,TimeUnit.SECONDS))throw new AssertionError("lock test did not acquire the genuine shared lock");
            synchronized(bridge) {
                beforeSequence=sequence.getLong(bridge);beforeGeneration=generation.getLong(bridge);before=report();
                byte[] original=Files.readAllBytes(receipt);List<Object> state=registrationState(bridgeType,bridge);
                publish.invoke(bridge);publish.invoke(bridge);
                require(sequence.getLong(bridge)==beforeSequence&&generation.getLong(bridge)==beforeGeneration
                        &&state.equals(registrationState(bridgeType,bridge))&&java.util.Arrays.equals(original,Files.readAllBytes(receipt)),
                        "shared-config-lock-defers-whole-heartbeat");
            }
        } finally {release.countDown();holder.join(10_000);}
        if(holder.isAlive()||failed.get()!=null)throw new AssertionError("owned lock holder failed",failed.get());
        JsonObject after;
        synchronized(bridge){publish.invoke(bridge);after=report();}
        require(after.get("sequence").getAsLong()>beforeSequence&&after.get("generation").getAsLong()==beforeGeneration
                &&before.getAsJsonArray("registrations").equals(after.getAsJsonArray("registrations")),
                "unchanged-configs-preserved-after-lock-release");
        Map<String,Object> result=new LinkedHashMap<>();result.put("sharedConfigCount",configs.size());
        result.put("heldByOtherThread",true);result.put("manualHeartbeatCalls",2);
        result.put("sequenceBefore",beforeSequence);result.put("sequenceAfterDeferred",beforeSequence);
        result.put("generationBefore",beforeGeneration);result.put("generationAfterDeferred",beforeGeneration);
        result.put("sequenceAfterRelease",after.get("sequence").getAsLong());result.put("generationAfterRelease",after.get("generation").getAsLong());
        result.put("acceptedGenerationsBefore",acceptedGenerations(before));result.put("acceptedGenerationsAfter",acceptedGenerations(after));
        result.put("registrationStateUnchanged",true);return result;
    }
    private static List<Object> registrationState(Class<?> bridgeType,Object bridge)throws Exception {
        Field field=bridgeType.getDeclaredField("order");field.setAccessible(true);List<Object> result=new ArrayList<>();
        for(Object row:(List<?>)field.get(bridge))for(String name:List.of("generation","status","digest","source","loaded","server","path","publishedWorld")) {
            Field member=row.getClass().getDeclaredField(name);member.setAccessible(true);result.add(member.get(row));
        }
        return result;
    }
    private static List<Long> acceptedGenerations(JsonObject value) {
        List<Long> result=new ArrayList<>();for(int index=0;index<4;index++)result.add(value.getAsJsonArray("registrations").get(index).getAsJsonObject().get("generation").getAsLong());return result;
    }
    private static boolean stableSnapshots() {
        JsonObject first=snapshots.get("initial");
        for(JsonObject value:snapshots.values())for(int index:new int[]{0,2,3}) {
            JsonObject before=first.getAsJsonArray("registrations").get(index).getAsJsonObject();
            JsonObject after=value.getAsJsonArray("registrations").get(index).getAsJsonObject();
            if(!after.get("status").getAsString().equals("observed")||!after.get("generation").equals(before.get("generation"))
                    ||!after.get("valuesDigest").equals(before.get("valuesDigest")))return false;
        }
        return true;
    }
    private static void setupBinding()throws Exception {
        Class<?> bridge=Class.forName("blockharbor.execution.world.bridge.WorldBridge",false,null);Field active=bridge.getDeclaredField("active");active.setAccessible(true);worldBridge=active.get(null);
        bindingClass=Class.forName("blockharbor.execution.world.bridge.WorldState$Binding",false,null);
        bind=bridge.getDeclaredMethod("selectedConfigWorld",bindingClass);bind.setAccessible(true);
    }
    private static void bind(Object server,String session)throws Exception {bind.invoke(worldBridge,bindingClass.getConstructor(Object.class,String.class).newInstance(server,session));}
    private static Object allocate(Class<?> type)throws Exception {
        Class<?> unsafe=Class.forName("sun.misc.Unsafe");Field field=unsafe.getDeclaredField("theUnsafe");field.setAccessible(true);
        return unsafe.getMethod("allocateInstance",Class.class).invoke(field.get(null),type);
    }
    private static void drain()throws Exception {Path barrier=root.resolve("watch-barrier");Files.writeString(barrier,"owned barrier");FileWatcher.defaultInstance().addWatchFuture(barrier,()->{}).get(10,TimeUnit.SECONDS);FileWatcher.defaultInstance().removeWatchFuture(barrier).get(10,TimeUnit.SECONDS);}
    private static void await(BooleanSupplier condition,String message)throws Exception {long end=System.nanoTime()+20_000_000_000L;while(!condition.getAsBoolean()){if(System.nanoTime()>end)throw new AssertionError(message+" receipt="+report());Thread.sleep(25);}}
    private static void require(boolean value,String check){if(!value)throw new AssertionError(check);checks.add(check);}
}
