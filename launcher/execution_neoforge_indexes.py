"""Exact unmodified indexed artifacts reviewed for the NeoForge 21.1.267 recipe.

JAR Index was removed in Java 21 (JDK-8302819). Each reviewed index has one
plain archive basename and no external directory/URL. No artifact has a
manifest Class-Path. All other indexed artifacts remain unsupported.

Mojang entries were authenticated against the immutable Minecraft 1.21.1
version metadata below: SHA-1 and size checked before recording full SHA-256.
The sole NeoForge bundle entry is additionally pinned by neoforge_bundle.json.
Both SHA-256 and the exact source path select an exception; bytes are retained.
"""

MINECRAFT_METADATA_URL = (
    "https://piston-meta.mojang.com/v1/packages/"
    "3db6737517608bbcc32910cb67f8c0db02d3e688/1.21.1.json"
)
MINECRAFT_METADATA_SHA1 = "3db6737517608bbcc32910cb67f8c0db02d3e688"

# Source path -> (official metadata SHA-1, byte size, observed SHA-256).
MOJANG_INDEXES = {
    "libraries/io/netty/netty-buffer/4.1.97.Final/netty-buffer-4.1.97.Final.jar":
        ("f8f3d8644afa5e6e1a40a3a6aeb9d9aa970ecb4f", 306590,
         "a4393f5b395486cc74d0325c9b41311abb9513ba0fd7ef8cf46e9345c3bffbea"),
    "libraries/io/netty/netty-codec/4.1.97.Final/netty-codec-4.1.97.Final.jar":
        ("384ba4d75670befbedb45c4d3b497a93639c206d", 345274,
         "bcc96737a0f912fcf031cf8c45ebda352a90a40437db0832caad3d5a63618b38"),
    "libraries/io/netty/netty-handler/4.1.97.Final/netty-handler-4.1.97.Final.jar":
        ("abb86c6906bf512bf2b797a41cd7d2e8d3cd7c36", 560040,
         "bd4771d19149cbc9c7464ed2d58035d79cdfed7adb59d38718b0d8e7a3dcc2de"),
    "libraries/io/netty/netty-resolver/4.1.97.Final/netty-resolver-4.1.97.Final.jar":
        ("cec8348108dc76c47cf87c669d514be52c922144", 37792,
         "38a018c6d9fb2cb11b72881354782b45080bbd20b9a0ad6cde28b80d431ed0b1"),
    "libraries/io/netty/netty-transport-classes-epoll/4.1.97.Final/netty-transport-classes-epoll-4.1.97.Final.jar":
        ("795da37ded759e862457a82d9d92c4d39ce8ecee", 147139,
         "ee65fa17fe65f18fd22269f92bddad85bfb3a263cf65eba01e116a2f30b86ff5"),
    "libraries/io/netty/netty-transport-native-epoll/4.1.97.Final/netty-transport-native-epoll-4.1.97.Final-linux-aarch_64.jar":
        ("5514744c588190ffda076b35a9b8c9f24946a960", 40427,
         "93b5fe8f3829dcb5e033d8d40d59159366ff4cf8266c903bbd6a4aeed9e59bac"),
    "libraries/io/netty/netty-transport-native-epoll/4.1.97.Final/netty-transport-native-epoll-4.1.97.Final-linux-x86_64.jar":
        ("54188f271e388e7f313aea995e82f58ce2cdb809", 38954,
         "1e83fc9f82e5415cdbb688c6a5c6bbbd7d198e9fdd6fdf64b3dc5d54dd1acfd0"),
    "libraries/io/netty/netty-transport-native-unix-common/4.1.97.Final/netty-transport-native-unix-common-4.1.97.Final.jar":
        ("d469d84265ab70095b01b40886cabdd433b6e664", 43897,
         "412fe140257c2dda5a5e15bee911298bd61928d03ee6be4db588e82c196c5dc6"),
    "libraries/io/netty/netty-transport/4.1.97.Final/netty-transport-4.1.97.Final.jar":
        ("f37380d23c9bb079bc702910833b2fd532c9abd0", 489624,
         "197fd2d6c6b4afe677d9e95bf2e36b49a0bcabdfce0583683fb73f29a3f5a407"),
    "libraries/org/lwjgl/lwjgl-freetype/3.3.3/lwjgl-freetype-3.3.3-natives-linux.jar":
        ("149070a5480900347071b7074779531f25a6e3dc", 1245129,
         "9fc63518a27b8ff1ab78196343710ce28e8000ce88f60be851a2d3db5beab8e9"),
    "libraries/org/lwjgl/lwjgl-freetype/3.3.3/lwjgl-freetype-3.3.3-natives-windows-arm64.jar":
        ("82028265a0a2ff33523ca75137ada7dc176e5210", 886068,
         "b589983ec143ff09acd8d9a215b4ef3f80750855646c1b96279066ea5e44f40c"),
    "libraries/org/lwjgl/lwjgl-freetype/3.3.3/lwjgl-freetype-3.3.3-natives-windows-x86.jar":
        ("15a8c1de7f51d07a92eae7ce1222557073a0c0c3", 877480,
         "75a798a5f492e1376d05dc637a9105198e71d06f38a11e9bce1c5072e0d60b3a"),
    "libraries/org/lwjgl/lwjgl-freetype/3.3.3/lwjgl-freetype-3.3.3-natives-windows.jar":
        ("81091b006dbb43fab04c8c638e9ac87c51b4096d", 1035586,
         "022e59514b1ecb45249413ae62ad094971d7ac88c0dce9a32c627d06a3c01a1f"),
    "libraries/org/lwjgl/lwjgl-freetype/3.3.3/lwjgl-freetype-3.3.3.jar":
        ("a0db6c84a8becc8ca05f9dbfa985edc348a824c7", 450896,
         "e1a7ab07106349d9a8a68f6860b7b73b353c502b81e662aca77f931c6fdd3de8"),
    "libraries/org/lwjgl/lwjgl-glfw/3.3.3/lwjgl-glfw-3.3.3-natives-linux.jar":
        ("a03684c5e4b1b1dbbe0d29dbbdc27b985b6840f2", 118478,
         "b8306062b17741f34269088751421f1ac21a597bfbbd0c6c61226301cde744b8"),
    "libraries/org/lwjgl/lwjgl-glfw/3.3.3/lwjgl-glfw-3.3.3-natives-windows-arm64.jar":
        ("f27018dc74f6289574502b46cce55d52817554e2", 141970,
         "70ca9db0d2764cb9dbc8fb5fd425318c5af597173b134d03259e2030652e94b5"),
    "libraries/org/lwjgl/lwjgl-glfw/3.3.3/lwjgl-glfw-3.3.3-natives-windows-x86.jar":
        ("32334f3fd5270a59bad9939a93115acb6de36dcf", 157123,
         "9646555d405f0d2a3a9576b506f57c1632af64f69a8ae58cb0448ae04a9c7824"),
    "libraries/org/lwjgl/lwjgl-glfw/3.3.3/lwjgl-glfw-3.3.3-natives-windows.jar":
        ("e449e28b4891fc423c54c85fbc5bb0b9efece67a", 166368,
         "98155b451dfc6f585089dec77a12f9c05789c4dceb8da472f9d308160101a70d"),
    "libraries/org/lwjgl/lwjgl-glfw/3.3.3/lwjgl-glfw-3.3.3.jar":
        ("efa1eb78c5ccd840e9f329717109b5e892d72f8e", 135546,
         "bedc757fd2b1b255146db26b74b9cbd1fcf5644b89b47b104fa721c741604259"),
    "libraries/org/lwjgl/lwjgl-jemalloc/3.3.3/lwjgl-jemalloc-3.3.3-natives-linux.jar":
        ("4f86728bf449b1dd61251c4e0ac01df1389cb51e", 206779,
         "4e4a13d7015d42605bbcf7ef9faead46deac6409e4377a8ed4aea815f14634b3"),
    "libraries/org/lwjgl/lwjgl-jemalloc/3.3.3/lwjgl-jemalloc-3.3.3-natives-windows-arm64.jar":
        ("ba1f3fed0ee4be0217eaa41c5bbfb4b9b1383c33", 154415,
         "1f204ace18e3512765003d83b9a853856f65dda70b63b9722638483f2d5d34c2"),
    "libraries/org/lwjgl/lwjgl-jemalloc/3.3.3/lwjgl-jemalloc-3.3.3-natives-windows-x86.jar":
        ("f6063b6e0f23be483c5c88d84ce51b39dc69126c", 148612,
         "d9b4e06e2a84205583fb05440d2238385a91cb01a060ddb1d376223ae225f14a"),
    "libraries/org/lwjgl/lwjgl-jemalloc/3.3.3/lwjgl-jemalloc-3.3.3-natives-windows.jar":
        ("426222fc027602a5f21b9c0fe79cde6a4c7a011f", 180344,
         "9949c8e49998bd0c878d842884011f1383e2851005091e0b2bcf7b7671b848eb"),
    "libraries/org/lwjgl/lwjgl-jemalloc/3.3.3/lwjgl-jemalloc-3.3.3.jar":
        ("b543467b7ff3c6920539a88ee602d34098628be5", 43896,
         "e99e31269e6678a4bfc62ef24c50a481c01cbdd004861ece9a59ba12768c6516"),
    "libraries/org/lwjgl/lwjgl-openal/3.3.3/lwjgl-openal-3.3.3-natives-linux.jar":
        ("3037360cc4595079bea240af250b6d1a527e0905", 573224,
         "9030fed928a71eac2fdf4ce1643cc4ec724d8710e3b437bdce750bdc9e982b2a"),
    "libraries/org/lwjgl/lwjgl-openal/3.3.3/lwjgl-openal-3.3.3-natives-windows-arm64.jar":
        ("8e0615235116b9e4160dfe87bec90f5f6378bf72", 630410,
         "875f81451731df2cac48bbe3c4559834a94d36fc15f461c933e4d4acdd2f1f26"),
    "libraries/org/lwjgl/lwjgl-openal/3.3.3/lwjgl-openal-3.3.3-natives-windows-x86.jar":
        ("87b8d5050e3adb46bb58fe1cb2669a4a48fce10d", 638424,
         "852ca4e36b1fdfdd3efb6ce42f08b7d0f957b04c4bcfbd78057b0c799f399231"),
    "libraries/org/lwjgl/lwjgl-openal/3.3.3/lwjgl-openal-3.3.3-natives-windows.jar":
        ("cf83862ae95d98496b26915024c7e666d8ab1c8f", 698720,
         "e3da7c3db25c81db8d425ef1e3dbfa15000b040d669f008b0813c94333ac96c8"),
    "libraries/org/lwjgl/lwjgl-openal/3.3.3/lwjgl-openal-3.3.3.jar":
        ("daada81ceb5fc0c291fbfdd4433cb8d9423577f2", 110586,
         "ae0e82767cacf08921f578fba9d84753ddeb00ceada0510a2b4a882be28fbf95"),
    "libraries/org/lwjgl/lwjgl-opengl/3.3.3/lwjgl-opengl-3.3.3-natives-linux.jar":
        ("62c70a4b00ca5391882b0f4b787c1588d24f1c86", 80463,
         "d823a92c6a2810b5112da304dcc6abcd4cb102706f74f7e934a223cea2051250"),
    "libraries/org/lwjgl/lwjgl-opengl/3.3.3/lwjgl-opengl-3.3.3-natives-windows-arm64.jar":
        ("65e956d3735a1abdc82eff4baec1b61174697d4b", 83095,
         "68c8dbc41436e421ff0b3927e62d2aa533552d8f02d73de3fd928d7a51fd797a"),
    "libraries/org/lwjgl/lwjgl-opengl/3.3.3/lwjgl-opengl-3.3.3-natives-windows-x86.jar":
        ("0d32d833dcaa2f355a886eaf21f0408b5f03241d", 88612,
         "9d99d203de4e31286cae753a1dfb981367c93734f1944644ba71be521b3af2cc"),
    "libraries/org/lwjgl/lwjgl-opengl/3.3.3/lwjgl-opengl-3.3.3-natives-windows.jar":
        ("e6c1eec8be8a71951b830a4d69efc01c6531900c", 101535,
         "f45e5f60596b03b2e3d8b98a123c855ebd0b5154c8155dc2a56b890ccc907477"),
    "libraries/org/lwjgl/lwjgl-opengl/3.3.3/lwjgl-opengl-3.3.3.jar":
        ("02f6b0147078396a58979125a4c947664e98293a", 929192,
         "5062da750e5f7ec89e27e8b67b7d40fa8c4b16890159e35f828116ce6c8eca1e"),
    "libraries/org/lwjgl/lwjgl-stb/3.3.3/lwjgl-stb-3.3.3-natives-linux.jar":
        ("fd1271ccd9d85eff2fa31f3fd543e02ccfaf5041", 231820,
         "c4489068ddc6dc44b103071943f801a2d076634d4b74db470927f84a308219e1"),
    "libraries/org/lwjgl/lwjgl-stb/3.3.3/lwjgl-stb-3.3.3-natives-windows-arm64.jar":
        ("a584ab44de569708871f0a79561f4d8c37487f2c", 219511,
         "3d1454dfbad9e1b8a7da25e2928c16a4a63a14050b27da1912c3be0c60b02e7c"),
    "libraries/org/lwjgl/lwjgl-stb/3.3.3/lwjgl-stb-3.3.3-natives-windows-x86.jar":
        ("b5c874687b9aac1a936501d4ed2c49567fd1b575", 227800,
         "46424e45459733b26c4a7b0dd2695209cb6938dafa3a9012c6a5682c94a2c40e"),
    "libraries/org/lwjgl/lwjgl-stb/3.3.3/lwjgl-stb-3.3.3-natives-windows.jar":
        ("1d9facdf6541de114b0f963be33505b7679c78cb", 261297,
         "d12ab866fe1169e924ac5b4d6bb7767ae7842a9fc8652798682c0069bb73fcf2"),
    "libraries/org/lwjgl/lwjgl-stb/3.3.3/lwjgl-stb-3.3.3.jar":
        ("25dd6161988d7e65f71d5065c99902402ee32746", 120283,
         "0cff7aa46ea9d70fcc20857015293ea80fbf21adcac34600c84da9b81a44ca93"),
    "libraries/org/lwjgl/lwjgl-tinyfd/3.3.3/lwjgl-tinyfd-3.3.3-natives-linux.jar":
        ("d8d58daa0c3e5fd906fee96f5fddbcbc07cc308b", 44192,
         "a076fa05a4d174762eab5852ee72c29d14ab10a5654f27fb00664ef1b52c0c05"),
    "libraries/org/lwjgl/lwjgl-tinyfd/3.3.3/lwjgl-tinyfd-3.3.3-natives-windows-arm64.jar":
        ("a88c494f3006eb91a7433b12a3a55a9a6c20788b", 110867,
         "71076fc5c01788577719f4b1983473026b2eb8cbb02d3dc736f8b5724a49fd8c"),
    "libraries/org/lwjgl/lwjgl-tinyfd/3.3.3/lwjgl-tinyfd-3.3.3-natives-windows-x86.jar":
        ("c336c84ee88cccb495c6ffa112395509e7378e8a", 111797,
         "43c9264f0661087b06ae29d78aab98121dfad69efe3202424e3419738d5e9994"),
    "libraries/org/lwjgl/lwjgl-tinyfd/3.3.3/lwjgl-tinyfd-3.3.3-natives-windows.jar":
        ("a6697981b0449a5087c1d546fc08b4f73e8f98c9", 130253,
         "02285911f1c881735fa4d0eb141ffeaafd9a2bb9349d98f7c1fb8a9cb49c0f58"),
    "libraries/org/lwjgl/lwjgl-tinyfd/3.3.3/lwjgl-tinyfd-3.3.3.jar":
        ("82d755ca94b102e9ca77283b9e2dc46d1b15fbe5", 13400,
         "ee0515054ee19a3f4088426fee9d879eb2ee657b07e5064e4e2c851f6adcf14b"),
    "libraries/org/lwjgl/lwjgl/3.3.3/lwjgl-3.3.3-natives-linux.jar":
        ("1713758e3660ba66e1e954396fd18126038b33c0", 114627,
         "e663738c519a06f6d659882fa8e4e09af7f10e921929ee5cc54a7587f62ed4c9"),
    "libraries/org/lwjgl/lwjgl/3.3.3/lwjgl-3.3.3-natives-windows-arm64.jar":
        ("e9aca8c5479b520a2a7f0d542a118140e812c5e8", 133378,
         "d35582ca7edff59d4a5c8f4a0edec779caea4ca8e26c9aff8244710049bb4350"),
    "libraries/org/lwjgl/lwjgl/3.3.3/lwjgl-3.3.3-natives-windows-x86.jar":
        ("9e670718e050aeaeea0c2d5b907cffb142f2e58f", 139653,
         "22a22338262554eb5e133c8441deeedac84da082eb3bac84d032da4faf369749"),
    "libraries/org/lwjgl/lwjgl/3.3.3/lwjgl-3.3.3-natives-windows.jar":
        ("a5ed18a2b82fc91b81f40d717cb1f64c9dcb0540", 165442,
         "5ee63a19187efe5bb8747fd24f7b13257db348df5ad641113a3695e43f213959"),
    "libraries/org/lwjgl/lwjgl/3.3.3/lwjgl-3.3.3.jar":
        ("29589b5f87ed335a6c7e7ee6a5775f81f97ecb84", 785029,
         "dc9c7b2d48e8396d68895f8902ffa01e46253de44dfe927533ff09457ebfeec4"),
}

# Source path -> full SHA-256 from the existing NeoForge vendor lock.
BUNDLED_INDEXES = {
    "libraries/org/openjdk/nashorn/nashorn-core/15.4/nashorn-core-15.4.jar":
        "6f816e84dfd63a81d4eaa7829c08337bbaff3ec683ff3bf6bbd90d017a00dc6f",
}

INDEX_EXCEPTIONS = {**BUNDLED_INDEXES, **{source: item[2] for source, item in MOJANG_INDEXES.items()}}
