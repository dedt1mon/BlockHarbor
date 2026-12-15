package blockharbor.execution.config.bridge;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/** Owned descriptor and canonical-value contracts; no pretend FML consumer. */
public final class SelectedConfigHarness {
    private static int checks;
    private SelectedConfigHarness() { }
    public static int run(Path base)throws Exception {
        Map<String,Object> left=new LinkedHashMap<>();left.put("z",List.of(1,2,"secret selected value"));left.put("a",Map.of("enabled",true));
        Map<String,Object> right=new LinkedHashMap<>();right.put("a",Map.of("enabled",true));right.put("z",List.of(1L,2L,"secret selected value"));
        check(digest(left).equals(digest(right)));
        check(!digest(Map.of("a",1)).equals(digest(Map.of("a","1"))));
        check(!digest(List.of(1,2)).equals(digest(List.of(2,1))));
        check(!digest(1).equals(digest(1.0)));
        check(!digest(false).equals(digest("false")));
        check(!digest(0.0).equals(digest(-0.0)));
        check(digest(Map.of()).matches("[0-9a-f]{64}"));
        check(digest("Unicode 😀").matches("[0-9a-f]{64}"));
        for(Object value:new Object[]{new Object(),Double.NaN,Double.POSITIVE_INFINITY,Float.NEGATIVE_INFINITY,new java.util.Date()})reject(()->digest(value));
        reject(()->digest(null));reject(()->digest("a".repeat(65537)));reject(()->digest("\ud800"));
        reject(()->digest(Map.of(1,"unknown key")));
        List<Object> cycle=new ArrayList<>();cycle.add(cycle);reject(()->digest(cycle));
        Map<String,Object> cyclicMap=new LinkedHashMap<>();cyclicMap.put("recursive",cyclicMap);reject(()->digest(cyclicMap));
        List<Object> wide=new ArrayList<>();for(int i=0;i<4097;i++)wide.add(i);reject(()->digest(wide));
        Object nested=1;for(int i=0;i<18;i++)nested=List.of(nested);Object deep=nested;reject(()->digest(deep));
        reject(()->SelectedConfigPatcher.rewrite(new byte[]{1,2,3}));

        Path root=base.resolve("selected Д 😀"),instance=root.resolve("instance"),lease=root.resolve("lease"),inputs=lease.resolve("inputs");
        Path config=inputs.resolve("a/selected-configs.conf"),seed=inputs.resolve("qs/0000.toml"),work=lease.resolve("selected-config-work/0000.toml");
        Files.createDirectories(instance.resolve("config"));Files.createDirectories(config.getParent());Files.createDirectories(seed.getParent());Files.createDirectories(work.getParent());
        byte[] raw="value = 7\n".getBytes(StandardCharsets.UTF_8);Files.write(seed,raw);Files.write(work,raw);
        Path consumer=inputs.resolve("l/neoforge.jar");String sha=ConfigBridge.sha256(raw);
        String text="BlockHarborSelectedConfigRoute/1\nrun="+"a".repeat(32)+"\nprofile="+"b".repeat(32)+"\nslot=127\nsnapshot="+"c".repeat(64)+"\nnonce="+"d".repeat(64)
                +"\ninstance="+b64(instance)+"\nloader="+b64(inputs.resolve("j/0000/loader-4.0.45.jar"))+"\nloaderSHA="+ConfigBridge.LOADER_SHA
                +"\nconsumer="+b64(consumer)+"\nconsumerSHA="+"e".repeat(64)+"\nsecure="+b64(inputs.resolve("j/0001/securejarhandler-3.0.8.jar"))
                +"\nsecureSHA="+SelectedConfigDescriptor.SECURE_SHA+"\nworldAgent=-\nworldSHA=-\nreceipt="+b64(lease.resolve("selected-configs.receipt"))
                +"\norigins=1\norigin="+b64(consumer)+"\t"+"e".repeat(64)+"\nentries=1\nentry=0\t"+b64("config/owned.toml")+"\t"+raw.length+"\t"+sha+"\ttoml\t"+b64(seed)+"\t"+b64(work)+"\n";
        Files.writeString(config,text,StandardCharsets.US_ASCII);String option="selected64/1:"+b64(config);
        var descriptor=SelectedConfigDescriptor.read(option);check(descriptor.slot()==127);check(descriptor.entries().getFirst().supported());
        check(descriptor.entries().getFirst().seed().equals(seed));check(descriptor.origins().size()==1);
        for(String invalid:List.of(text+"\n",text.replace("slot=127","slot=128"),text.replace("slot=127","slot=true"),
                text.replace("run="+"a".repeat(32),"run="+"a".repeat(31)),text.replace("origins=1","origins=0"),
                text.replace("entries=1","entries=129"),text.replace("entry=0\t","entry=1\t"),
                text.replace("\ttoml\t","\tunsupported\t"),text.replace("worldSHA=-","worldSHA="+"f".repeat(64)),
                text.replace("\nloaderSHA="+ConfigBridge.LOADER_SHA,"\nloaderSHA="+"0".repeat(64)),
                text.replace(b64("config/owned.toml"),b64("saves/world/private.toml")),
                text.replace(b64("config/owned.toml"),b64("config/../private.toml")),
                text.replace(b64(work),b64(root.resolve("outside.toml"))))) {
            Files.writeString(config,invalid,StandardCharsets.US_ASCII);reject(()->SelectedConfigDescriptor.read(option));
        }
        Files.writeString(config,text,StandardCharsets.US_ASCII);
        reject(()->SelectedConfigDescriptor.read(config.toString()));reject(()->SelectedConfigDescriptor.read(option+"="));
        Files.writeString(work,"changed");reject(()->SelectedConfigDescriptor.read(option));Files.write(work,raw);
        Files.writeString(lease.resolve("selected-configs.receipt"),"unexpected stale receipt");reject(()->SelectedConfigDescriptor.read(option));Files.delete(lease.resolve("selected-configs.receipt"));
        Files.delete(work);Files.createLink(work,seed);reject(()->SelectedConfigDescriptor.read(option));Files.delete(work);Files.write(work,raw);
        check(SelectedConfigDescriptor.read(option).digest().equals(ConfigBridge.sha256(text.getBytes(StandardCharsets.US_ASCII))));
        return checks;
    }
    private static String digest(Object value)throws Exception {return SelectedConfigValues.digest(value,null);}
    private static String b64(Object value){return Base64.getEncoder().encodeToString(value.toString().getBytes(StandardCharsets.UTF_8));}
    private static void check(boolean value){if(!value)throw new AssertionError("Selected config contract failed");checks++;}
    private static void reject(Throwing action)throws Exception {try{action.run();}catch(Exception expected){checks++;return;}throw new AssertionError("Unsupported selected config accepted");}
    @FunctionalInterface private interface Throwing {void run()throws Exception;}
}
