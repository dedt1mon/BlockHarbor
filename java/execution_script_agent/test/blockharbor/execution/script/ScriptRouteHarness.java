package blockharbor.execution.script;

import java.nio.file.Path;
import blockharbor.execution.script.bridge.ReadGuardHarness;
import blockharbor.execution.script.bridge.ScriptStateHarness;

/** Owned descriptor/state/native handle contracts; original KubeJS is a separate verifier. */
public final class ScriptRouteHarness {
    private ScriptRouteHarness() { }
    public static void main(String[] args) throws Exception {
        var guard = ReadGuardHarness.run(Path.of(args[0]));
        int checks = guard.checks() + ScriptStateHarness.run(Path.of(args[0]));
        System.out.println("PASS: " + checks + " owned script-agent contracts; nativeWindowsReadGuard=" + guard.nativeWindowsReadGuard());
    }
}
