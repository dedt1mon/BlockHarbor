package org.blockharbor.chat.mixin;

import net.minecraft.class_310;
import org.blockharbor.chat.FabricInvite;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

@Mixin(value = class_310.class, remap = false)
abstract class ChatTick {
    @Inject(method = "method_1574()V", at = @At("TAIL"), require = 0)
    private void blockharbor$publish(CallbackInfo result) {
        FabricInvite.tick();
    }
}
