"""Official NeoForge Maven installer digests for Minecraft 26.1.

Checked 2026-12-17 against each exact HTTPS .sha1, .sha256, JAR and its
version.json. Older pinned builds must also work on a fresh machine when
the sidecar endpoint is unavailable. Never infer an unlisted coordinate.
"""

INSTALLERS = {
    f"net/neoforged/neoforge/{version}/neoforge-{version}-installer.jar": hashes
    for version, hashes in {
        "26.1.0.19-beta": ("7d9f928b8d34fcbb1ea7bad30f6c4849bab4aef7",
                           "8fba9309b78ffb14a3791ed64a42b28a4bc924bb38942046949d8b0c7ebd6cc0"),
        "26.1.0.18-beta": ("d40733372e84f5902f553592974c10baa814ca7b",
                           "1adbb420f40730c1db76ee3ce5c8fb8879ed1eef54df233750cd9afb0df28c3c"),
        "26.1.0.17-beta": ("8f610e130b840371f6660390c9d1ac33ded45c82",
                           "82379fe8ccced478a31d3447355d009cb65c80c813c3a4d64098896eb62a5238"),
        "26.1.0.16-beta": ("1e21535ba6ad53af7480fb9bd493aef15458e1b5",
                           "7a9c920c958b520cd9462a142948899608938ab88ef24687d48e2ba0b2f1b7fb"),
        "26.1.0.15-beta": ("5259753f198fd29a9ae7672775b509e5020cfd37",
                           "cc115e57fd94618c2fd3b1c3c3a5b6fc26576f2d6d97cf03a23f1bcc95796388"),
        "26.1.0.14-beta": ("03aaa736dc27e3a0c06201206b7a3d714bcea594",
                           "c29623e95ac005f8aa290a35f08815ff3a343435b3a9b02485ca9485ababdc23"),
        "26.1.0.13-beta": ("07458ce64db57a63ae5ade55f3656a6e8396a9da",
                           "111ce6db9eaaabc0b5afd30e0dda752c30e687cc6f3a0d3196f9858dd9b2e46c"),
        "26.1.0.12-beta": ("5abfe3ff26de23d9f2351e24e66a813fe20a3398",
                           "0453b104c361489c2b539148c3bdd40c95f7b5f337f7a2f80d4158e233520abe"),
        "26.1.0.11-beta": ("b27d50ba562ceb3bc36fa1301fe22a2335146d7c",
                           "3dbc1348b4573c421b6346f75a8c9e11e9f03c94e9a93457fa494bb341f84812"),
        "26.1.0.10-beta": ("cce0825199afa74019a9c2d88bf18011dc2864f9",
                           "695b46110a72aa818818ff297710cedffd117d720fc07fc1fe2d895311d0c456"),
        "26.1.0.8-beta": ("2ab080b7cbc5bf895f863c9c054d14527861347d",
                          "b4d2a3b42dd4d557f73a8e2a88a96f81a610ad846457265b13f2bfde1af4ffde"),
        "26.1.0.7-beta": ("5a250dbf47b6c744c627f5b3a96e69f3f469242d",
                          "64bf0047d9494c618a6fa52e8952ddca2b2bc4c213216604a1e78d113963e585"),
        "26.1.0.6-beta": ("778da084ea4725d39cc41e485906c32c647e8de8",
                          "ac7d7950e3bed054f9b7e4f23e25ccf3b0a1f1f0ae603dc04bc8a173d0118f46"),
        "26.1.0.5-beta": ("77cbc70224f359181f18cfcb847a69838256adf0",
                          "294420720401687cd012bfe8d8a574d4620781c17000888b395897030315b748"),
        "26.1.0.4-beta": ("3e2e98104341e57194eceb4dad5f3a6b2d29e167",
                          "cf0bcf7b303b95e15fdf2deda5902b38bebfb00a4247467f8dcca50befe80735"),
        "26.1.0.3-beta": ("679f8da18527f170e1958a479874c18a9bf04e19",
                          "93cfeacd3b9888d693bf101af1cc737bfef44935ac3002caca6a621575c483d4"),
        "26.1.0.2-beta": ("832bfc91b4e37020c89826f28dbd62bf332cf6da",
                          "944954a309e84123871b6db56c49979a448a02370fb552c2864f93b03aa06203"),
        "26.1.0.1-beta": ("7d38f2fbcc4cf60bdd81886a45a84b9c576cf50a",
                          "93c1322fd5bc6071cb79ccc10fcbacab70e9bbea504dcf2f28f6c4e29eea5301"),
    }.items()
}
