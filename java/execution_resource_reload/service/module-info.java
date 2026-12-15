module blockharbor.reload.service {
    requires cpw.mods.modlauncher;
    requires cpw.mods.securejarhandler;
    provides cpw.mods.modlauncher.api.ITransformationService with blockharbor.reload.service.ReloadResources;
}
