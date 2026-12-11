module blockharbor.discovery.service {
    requires cpw.mods.modlauncher;
    requires cpw.mods.securejarhandler;
    provides cpw.mods.modlauncher.api.ITransformationService with blockharbor.discovery.service.DiscoveryResources;
}
