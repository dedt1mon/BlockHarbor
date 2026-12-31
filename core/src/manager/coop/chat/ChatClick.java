package org.blockharbor.chat.mixin;

import net.minecraft.class_437;
import net.minecraft.class_2583;
import org.blockharbor.chat.FabricInvite;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

@Mixin(value = class_437.class, remap = false)
abstract class ChatClick {
    @Inject(method = "method_25430(Lnet/minecraft/class_2583;)Z", at = @At("HEAD"), cancellable = true, require = 0)
    private void blockharbor$invite(class_2583 style, CallbackInfoReturnable<Boolean> result) {
        if (FabricInvite.click(style)) result.setReturnValue(true);
    }
}
