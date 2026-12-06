# Minecraft 1.21.1: evidence for the Quick Play receipt

Inspected on 2026-12-06. This is an implementation check of Mojang's shipped
client, not a launch of Minecraft and not a multiplayer acceptance result.

## Primary inputs

The official version manifest selected release `1.21.1`. Both downloads were
checked against the size and SHA-1 in the verified version metadata before
inspection with the JDK 21 bytecode disassembler. No client or decompiled
Mojang source is included in this repository.

| Input | Official URL | Verified digest |
| --- | --- | --- |
| Version metadata | https://piston-meta.mojang.com/v1/packages/c2edce3f2e7ea75b0bb0cdf778c6876aa00f2b14/1.21.1.json | SHA-1 `c2edce3f2e7ea75b0bb0cdf778c6876aa00f2b14` |
| Client, 26,836,906 bytes | https://piston-data.mojang.com/v1/objects/30c73b1c5da787909b2f73340419fdf13b9def88/client.jar | SHA-256 `499f6897d1837516680f3114072d8106e11c9adcd933fe5cf051b551089b0c99` |
| Official client mappings, 9,598,610 bytes | https://piston-data.mojang.com/v1/objects/2244b6f072256667bcd9a73df124d6c58de77992/client.txt | SHA-256 `140c47931cccc8fc9e4c22d7603e2d714d1a953a146f51ea7397d95c955536ec` |

## Observed format and write point

`QuickPlayLog` maps to `gej`. Its `QuickPlayEntry` codec embeds the
`QuickPlayWorld` map codec directly, so world fields are flat. The writer encodes
a one-entry list. The following example is constructed from that schema; it is
not a captured gameplay result:

```json
[
  {
    "type": "multiplayer",
    "id": "127.0.0.1:51234",
    "name": "Example",
    "lastPlayedTime": "2026-12-06T17:00:00Z",
    "gamemode": "survival"
  }
]
```

The fields are `type`, `id`, `name`, `lastPlayedTime` and `gamemode`. There is no
separate `port`, `identifier` or nested `quickPlayWorld` field in this version.
The timestamp codec is `ExtraCodecs.INSTANT_ISO8601`. The multiplayer ID comes
from `ServerData.ip`, including the port in the supplied address.

`ConnectScreen` records the multiplayer world data. The call to
`QuickPlayLog.log` occurs inside
`ClientPacketListener.handleLogin(ClientboundLoginPacket)`, after creation of
the client world and game mode. The write is asynchronous: the previous path is
deleted, then a new one-entry JSON list is written. A reader must tolerate a
temporarily absent or incomplete file without calling it a successful join.

## Launcher interpretation

Use a new unpredictable path for each owned guest launch. Validate the current
process/run binding, a bounded regular file with no redirected components,
the exact loopback destination, a fresh ISO timestamp and the expected schema.
A matching receipt is evidence that this client handled the server login for
that destination. It does not prove that terrain is fully rendered, that a
second human sees the player, or that gameplay and reconnection work.

The user must still check the shared world, visible changes, disconnection and
reconnection through the ordinary published installer. Until the user's report,
Steam two-client and Minecraft acceptance remain **NOT_RUN**.

The original introduction of the launch options is documented in
[Mojang's 23w14a notes](https://feedback.minecraft.net/hc/en-us/articles/14594878948237-Minecraft-Java-Edition-Snapshot-23w14a).
Those older notes are not used as the exact JSON schema for 1.21.1.

## LAN log hint for the same supported client

The same verified client maps `IntegratedServer` to `guo`. Its LAN publication
method writes the INFO template `Started serving on {}` with the selected port
as an integer after opening the listener. The version metadata also pins
[the client logging configuration](https://piston-data.mojang.com/v1/objects/bd65e7d2e3c237be76cfbef4c2405033d7f91521/client-1.12.xml):
888 bytes, SHA-1 `bd65e7d2e3c237be76cfbef4c2405033d7f91521`, independently
verified SHA-256 `03e30ee5bd5c1fc723d1049e2e4e8b3ad4c4992514f3206fc4b54637488b83e4`.
Its layout contains the time, thread, level and message in the form consumed by
the fresh-log observer.

This log line is only a discovery hint. The launcher still requires the current
owned process/run binding and operating-system evidence that the listener
belongs to that process. Old log entries or an arbitrary user-supplied port do
not authorize a Steam room. Inspecting these artifacts does not execute the
game or change live acceptance from NOT_RUN.
