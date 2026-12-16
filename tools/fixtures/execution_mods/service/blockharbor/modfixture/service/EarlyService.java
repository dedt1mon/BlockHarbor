package blockharbor.modfixture.service;

import cpw.mods.modlauncher.api.IEnvironment;
import cpw.mods.modlauncher.api.ITransformationService;
import cpw.mods.modlauncher.api.ITransformer;
import java.util.List;
import java.util.Set;

/** Harmless owned transformation service; it supplies no extra mod locations. */
public final class EarlyService implements ITransformationService {
    @Override public String name() { return "blockharbor_owned_early"; }
    @Override public void initialize(IEnvironment environment) {}
    @Override public void onLoad(IEnvironment environment, Set<String> others) {}
    @Override public List<? extends ITransformer<?>> transformers() { return List.of(); }
}
