"""Generate deterministic local-only import fixtures. No user files, API or server."""
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_STORED
from hashlib import sha512
import gzip
import json
import struct
import sys


def archive(entries):
    buf = BytesIO()
    with ZipFile(buf, "w", compression=ZIP_STORED) as z:
        for name, data in entries.items():
            assert not name.startswith(("/", ".")) and ".." not in name
            z.writestr(ZipInfo(name, (2027, 1, 1, 0, 0, 0)), data)
    return buf.getvalue()


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def mod(mod_id, requires=None):
    return archive({"fabric.mod.json": encode({
        "schemaVersion": 1, "id": mod_id, "version": "1.0.0",
        "name": "D1 fixture " + mod_id, "environment": "*",
        "depends": requires or {}, "suggests": {"bh_optional_absent": "*"},
    })})


def fml(loader, requires=""):
    name = "META-INF/" + ("neoforge." if loader == "neoforge" else "") + "mods.toml"
    descriptor = 'modLoader="lowcodefml"\nloaderVersion="[1,)"\nlicense="CC0-1.0"\n[[mods]]\nmodId="bh_fixture"\nversion="1.0.0"\ndisplayName="D1 fixture"\n'
    if requires:
        descriptor += '[[dependencies.bh_fixture]]\nmodId="minecraft"\ntype="required"\nmandatory=true\nversionRange="' + requires + '"\n'
    return archive({name: descriptor})


def resource(mark):
    return archive({"pack.mcmeta": encode({"pack": {"pack_format": 34, "description": "D1 " + mark}}),
                    "assets/bh_fixture/lang/en_us.json": encode({"bh_fixture.label": mark})})


def shader(mark):
    return archive({"shaders/final.fsh": ("// D1 " + mark + "\nvoid main(){}\n").encode()})


def world():
    def string(text):
        return struct.pack(">H", len(text)) + text.encode("ascii")
    def label(key, text):
        return b"\x08" + string(key) + string(text)
    # Minimal synthetic level metadata, no personal save chunks.
    nbt = (b"\x0a\x00\x00\x0a" + string("Data") + label("LevelName", "BH D1 Test") +
           b"\x0a" + string("Version") + label("Name", "1.21.1") +
           b"\x00\x00\x00")
    return archive({
        "BH-D1-Synthetic/level.dat": gzip.compress(nbt, mtime=0),
        "BH-D1-Synthetic/region/r.0.0.mca": bytes(8192)
    })


GUIDE = """# Контрольные файлы BlockHarbor Development D1

Используй отдельный тестовый профиль с пустой папкой. Распакуй этот внешний ZIP один раз. Внутренние архивы импортируй через соответствующее дополнение сборки. Подготовленные JAR содержат только описания, без классов Java. Мир содержит минимальный level.dat и пустой заголовок региона. Используй их только для проверки импорта и отображения. Для настоящего запуска создай другой профиль и новый мир в игре.

1. В Fabric 1.21.1 отключи сеть. Добавь fabric/local.jar. Ожидается один активный файл, отсутствие сообщений о неизвестном источнике. При повторе с fabric/same-bytes.jar число файлов остаётся прежним.
2. В пустом Fabric 1.21.1 импортируй fabric/dependency-set.zip. Внутри три описания. Зависимость первого от второго и второго от третьего должна удовлетвориться независимо от порядка. Внешняя необязательная библиотека не нужна.
3. В том же профиле отдельно выбери fabric/wrong-game.jar, затем fabric/broken.jar. Первый требует 1.20.1, у второго повреждена структура. Проверь разные причины и неизменность ранее добавленных файлов. Для проверки прокрутки можно отдельно импортировать fabric/40-items.zip.
4. В отдельных Forge 1.20.1 и NeoForge 26.1.2 импортируй соответствующий local.jar из forge либо neoforge. Отсутствие маркировки на Modrinth само по себе не создаёт ошибку. На чистом NeoForge 26.1.2 отдельно проверь neoforge/wrong-game.jar. У него явное требование Minecraft 1.20.1. Ни один пример не является реальным модом Villages Revamped.
5. На 1.21.1 в шейдерах и ресурс-паках отдельно проверь три архива каждой категории. Сначала добавь A/sample.zip, потом copy/renamed.zip, затем B/sample.zip. Вторая копия совпадает побайтно и не дублируется. Последний файл имеет такой же размер и имя, другое содержимое, сохраняется отдельно. Для шейдера без провайдера допустима подсказка об Iris.
6. В картах профиля 1.21.1 импортируй maps/test.zip. В датапаках выбери этот синтетический мир и добавь data/test.zip. Проверь список и повторный импорт. На новый профиль со своими игровыми мирами эти данные переносить не нужно.

Контрольные суммы SHA-512 и размеры находятся в files.json. Сетевую установку, запуск игры, реальные сохранения и работу Steam нужно проверять отдельно.
"""


def make():
    cases = {
        "fabric/local.jar": mod("bh_fixture_local"),
        "fabric/dependency-set.zip": archive({
            "01-parent.jar": mod("bh_parent", {"bh_middle": ">=1.0.0"}),
            "02-middle.jar": mod("bh_middle", {"bh_base": "*"}),
            "03-base.jar": mod("bh_base")}),
        "fabric/40-items.zip": archive({f"item-{i:02d}.jar": mod(f"bh_item_{i:02d}") for i in range(40)}),
        "fabric/wrong-game.jar": mod("bh_fixture_wrong", {"minecraft": "1.20.1"}),
        "fabric/broken.jar": b"BH D1 test invalid ZIP",
        "forge/local.jar": fml("forge"),
        "neoforge/local.jar": fml("neoforge"),
        "neoforge/wrong-game.jar": fml("neoforge", "[1.20.1]"),
        "maps/test.zip": world(),
        "data/test.zip": archive({
            "pack.mcmeta": encode({"pack": {"pack_format": 48, "description": "D1 Data"}}),
            "data/bh_fixture/function/probe.mcfunction": b"# D1 metadata only\n",
        }),
    }
    cases["fabric/same-bytes.jar"] = cases["fabric/local.jar"]
    for kind, produce in [("shaders", shader), ("resources", resource)]:
        a, b = produce("A"), produce("B")
        assert len(a) == len(b) and a != b
        cases[kind + "/A/sample.zip"] = cases[kind + "/copy/renamed.zip"] = a
        cases[kind + "/B/sample.zip"] = b
    manifest = {name: {"size": len(raw), "sha512": sha512(raw).hexdigest()} for name, raw in cases.items()}
    data = archive({"README.md": GUIDE.encode("utf-8"), "files.json": encode(manifest), **cases})
    with ZipFile(BytesIO(data)) as outer:
        assert outer.testzip() is None
        for name, row in manifest.items():
            raw = outer.read(name)
            assert sha512(raw).hexdigest() == row["sha512"] and len(raw) == row["size"]
            if name != "fabric/broken.jar":
                with ZipFile(BytesIO(raw)) as inner:
                    assert inner.testzip() is None
                    assert not any(s.endswith((".class", ".dll", ".exe")) for s in inner.namelist())
                    if "level.dat" in "".join(inner.namelist()):
                        assert b"BH D1 Test" in gzip.decompress(inner.read("BH-D1-Synthetic/level.dat"))
                    for leaf in inner.namelist():
                        if leaf.endswith(".jar"):
                            with ZipFile(BytesIO(inner.read(leaf))) as desc:
                                assert desc.namelist() == ["fabric.mod.json"] and desc.testzip() is None
                                assert json.loads(desc.read("fabric.mod.json"))["id"].startswith("bh_")
    return data, len(cases)


if __name__ == "__main__":
    result, count = make()
    if len(sys.argv) == 2:
        with Path(sys.argv[1]).open("xb") as out:
            out.write(result)
    print(f"PASS {count} synthetic cases, nested CRC, sizes, SHA-512, no Java classes")
