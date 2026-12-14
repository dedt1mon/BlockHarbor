"""Private content comparison after both M1 observations have been authenticated.

This module grants no file access, sharing permission or launch authorization.
Its fingerprints omit only named transport identities; the world service must
still fence the original live process, receipt tokens and generations around
the comparison. Public results never contain the private fingerprints.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import hashlib
import json
import re
from types import MappingProxyType

from . import run_composition


FORMAT = "BlockHarborCurrentComparison/1"
POLICY = "minecraft-1.21.1-neoforge-21.1.267-current-content-v1"
COMPONENTS = run_composition.COMPONENTS
_HASH = re.compile(r"[a-f0-9]{64}\Z")
_HASH512 = re.compile(r"[a-f0-9]{128}\Z")
_ID = re.compile(r"[a-f0-9]{32}\Z")
_PRIVATE_STATES = frozenset({"observed", "not-required", "partial", "unavailable"})
_MATCHES = frozenset({"exact", "different", "unknown", "unavailable"})
_IDENTITY = frozenset({"runId", "profileId", "slot", "snapshotId"})


def _require(condition):
    if not condition:
        raise ValueError("Unsupported current-comparison evidence.")


def _hash(value):
    _require(isinstance(value, str) and _HASH.fullmatch(value) is not None)
    return value


def _count(value, maximum=131072):
    _require(type(value) is int and 0 <= value <= maximum)
    return value


def _keys(value, keys):
    _require(isinstance(value, dict) and set(value) == set(keys))
    return value


def _fingerprint(component, payload):
    raw = json.dumps({"policy": POLICY, "component": component, "content": payload},
                     sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class Component:
    status: str
    fingerprint: str | None = field(default=None, repr=False)

    def __post_init__(self):
        _require(isinstance(self.status, str) and self.status in _PRIVATE_STATES)
        if self.status in {"observed", "not-required"}:
            _hash(self.fingerprint)
        else:
            _require(self.fingerprint is None)


@dataclass(frozen=True)
class Projection:
    components: Mapping[str, Component] = field(repr=False)

    def __post_init__(self):
        _require(isinstance(self.components, Mapping) and set(self.components) == set(COMPONENTS))
        values = dict(self.components)
        for name, value in values.items():
            _require(type(value) is Component and (value.status != "not-required" or name == "scripts"))
        object.__setattr__(self, "components", MappingProxyType(values))


def unavailable_component():
    return Component("unavailable")


def _public(components):
    states = tuple(components.values())
    match = ("different" if "different" in states else "exact" if all(s == "exact" for s in states)
             else "unavailable" if all(s == "unavailable" for s in states) else "unknown")
    return {"format": FORMAT, "policy": POLICY, "compositionMatch": match,
            "components": dict(components),
            "reasons": sorted(name + "-" + state for name, state in components.items() if state != "exact"),
            "compatibility": "unconfirmed", "shareable": False}


def unavailable():
    return _public({name: "unavailable" for name in COMPONENTS})


def compare(left, right):
    _require(type(left) is Projection and type(right) is Projection)
    result = {}
    for name in COMPONENTS:
        first, second = left.components[name], right.components[name]
        if "unavailable" in {first.status, second.status}:
            result[name] = "unavailable"
        elif "partial" in {first.status, second.status}:
            result[name] = "unknown"
        else:
            result[name] = "exact" if (first.status, first.fingerprint) == (second.status, second.fingerprint) else "different"
    return _public(result)


def validate_public(value):
    _keys(value, {"format", "policy", "compositionMatch", "components", "reasons", "compatibility", "shareable"})
    components = _keys(value["components"], COMPONENTS)
    _require(all(isinstance(state, str) and state in _MATCHES for state in components.values()))
    expected = _public({name: components[name] for name in COMPONENTS})
    _require(type(value["shareable"]) is bool and value == expected)
    return expected


def configs_fingerprint(selected_digest, common_digest):
    return _fingerprint("sharedConfigs", {"policy": run_composition.COMPONENT_POLICIES["sharedConfigs"],
                        "selected": _hash(selected_digest), "common": _hash(common_digest)})


def server_fingerprint(values_digest):
    return _fingerprint("serverConfig", {"policy": run_composition.COMPONENT_POLICIES["serverConfig"],
                        "acceptedValues": _hash(values_digest)})


_SCRIPT_POLICY_FIELDS = {"format", "policy", "status", "complete", "selectedCount", "routableCount", "engineCount",
                         "unknownCount", "inventoryPolicy", "checkedArchives", "sourceInventoryDigest", "reasons"}
_SCRIPT_FIELDS = {"policy", "agent", "configuration", "receipt", "descriptorSha256", "nonce", "producer",
                  "producerSha256", "dependency", "dependencySha256", "runId", "profileId", "slot", "snapshotId",
                  "files", "selectedCount", "unsupportedCount", "runtimeConsumption", "worldAssociation",
                  "worldAgent", "worldAgentSha256"}


def _identity(value, *, nonce_length=None):
    for name in ("runId", "profileId"):
        _require(isinstance(value[name], str) and _ID.fullmatch(value[name]) is not None)
    _count(value["slot"], 127)
    _hash(value["snapshotId"])
    if nonce_length is not None:
        _require(isinstance(value["nonce"], str)
                 and re.fullmatch(r"[a-f0-9]{" + str(nonce_length) + r"}", value["nonce"]) is not None)


def _script_recipe(value):
    from . import execution_script_policy as policy, execution_script_route as route
    _keys(value, _SCRIPT_FIELDS)
    _identity(value, nonce_length=32)
    _require(value["policy"] == policy.POLICY and value["agent"] == route.AGENT
             and value["configuration"] == route.CONFIG and value["receipt"] == route.RECEIPT
             and value["producerSha256"] == policy.KUBEJS["sha256"]
             and value["dependencySha256"] == policy.RHINO["sha256"]
             and value["runtimeConsumption"] == value["worldAssociation"] == "unconfirmed")
    _hash(value["descriptorSha256"])
    _count(value["selectedCount"], policy.MAX_FILES)
    _count(value["unsupportedCount"], 4096)
    _require(value["files"] == [f"s/{i:04d}.script" for i in range(value["selectedCount"])])
    for name in ("producer", "dependency"):
        _require(isinstance(value[name], str) and re.fullmatch(r"m/[^/]+\.(?:jar|zip)", value[name]) is not None)
    _require(value["worldAgent"] in {None, "a/world-observer.jar"}
             and (value["worldAgent"] is None) == (value["worldAgentSha256"] is None))
    if value["worldAgent"] is not None:
        _hash(value["worldAgentSha256"])
    return {key: item for key, item in value.items() if key not in _IDENTITY | {"nonce", "descriptorSha256"}}


def scripts_fingerprint(scopes, *, engine_recipe):
    from . import execution_script_policy as policy
    recipe = _script_recipe(engine_recipe)
    _require(recipe["unsupportedCount"] == 0)
    _keys(scopes, policy.SCOPES)
    normalized = {}
    count_fields = {"selectedCount", "readCount", "evaluatedCount", "ignoredCount", "unknownCount", "failedCount"}
    for name in policy.SCOPES:
        scope = _keys(scopes[name], {"status", "generation", "digest", *count_fields})
        _require(scope["status"] == "observed" and type(scope["generation"]) is int
                 and 1 <= scope["generation"] <= run_composition.MAX_SEQUENCE)
        _hash(scope["digest"])
        for key in count_fields:
            _count(scope[key], 4096)
        _require(scope["readCount"] == scope["selectedCount"] == scope["evaluatedCount"] + scope["ignoredCount"]
                 and scope["unknownCount"] == scope["failedCount"] == 0)
        normalized[name] = {key: item for key, item in scope.items() if key != "generation"}
    _require(sum(value["selectedCount"] for value in normalized.values()) == recipe["selectedCount"])
    return _fingerprint("scripts", {"recipe": recipe, "scopes": normalized})


def _script_inventory(value):
    from . import execution_script_policy as policy
    _keys(value, _SCRIPT_POLICY_FIELDS)
    _require(value["format"] == policy.FORMAT and value["policy"] == policy.POLICY
             and value["status"] in {"not-required", "partial"} and value["complete"] is False
             and value["inventoryPolicy"] == "retained-stock-engine-declarations-v1")
    for name in ("selectedCount", "routableCount", "engineCount", "unknownCount", "checkedArchives"):
        _count(value[name])
    _hash(value["sourceInventoryDigest"])
    _require(isinstance(value["reasons"], list) and len(value["reasons"]) <= 8
             and all(reason in {"unsupported-script-path", "unsupported-script-engine", "script-inventory-unavailable",
                                "additional-script-plugin", "script-consumer-unconfirmed"} for reason in value["reasons"]))
    return value


def no_scripts_fingerprint(policy_inventory):
    value = _script_inventory(policy_inventory)
    _require(value["status"] == "not-required" and not value["reasons"]
             and all(value[key] == 0 for key in ("selectedCount", "routableCount", "engineCount", "unknownCount")))
    return _fingerprint("scripts", {"recipe": "authenticated-stock-engine-absence-v1", "inventory": value})


def execution_fingerprint(revision):
    """Normalize one already authenticated, finite production execution recipe.

    Generated route files encode local roots, nonces and lease identities. Only
    their exact path/kind/source triples are replaced by their separately
    normalized recipe sections. Every other retained byte and every functional
    ordered list remains in the fingerprint. Unknown fields/kinds fail closed.
    """
    return _fingerprint("execution", _execution_content(revision))


def _execution_content(revision):
    from . import execution_revision as revisions, execution_neoforge as neoforge
    from . import execution_java as java, execution_mod_route as mods, execution_mods
    from . import execution_world_route as world, execution_config_route as common, execution_configs
    from . import execution_selected_config_route as configs, execution_datapack_route as packs
    from . import execution_script_route as scripts, run_manifest
    from . import execution_join_route as joins
    from . import execution_appearance_route as appearance

    required = {"format", "scope", "runtime", "shareable", "compatibility", "coverage", "mainClass", "classpath",
                "logging", "files", "modulePath", "libraryDirectory", "loaderInputs", "javaRuntime", "modInputs",
                "worldObservation", "selectedScriptPolicy"}
    optional = {"configurationInputs", "selectedConfigurationInputs", "selectedScriptInputs", "datapackInputs",
                "worldJoin", "roomAppearance"}
    _require(isinstance(revision, dict) and required <= set(revision) <= required | optional)
    _require(revision["format"] == revisions.FORMAT and revision["scope"] == "independent-classpath-java-and-mods"
             and revision["runtime"] == neoforge.RUNTIME and revision["mainClass"] == neoforge.MAIN_CLASS
             and revision["shareable"] is False and revision["compatibility"] == "unconfirmed"
             and revision["libraryDirectory"] == "l")
    coverage = {**revisions._COVERAGE, "modulePath": "independent-copies", "libraryDirectory": "selected-maven-inputs-only",
                "loaderGeneratedFiles": "selected-inputs-only", "java": "independent-managed-image",
                "mods": "independent-neoforge-folder"}
    if "configurationInputs" in revision:
        coverage["initialConfigs"] = "projected-neoforge-common-values"
    _require(revision["coverage"] == coverage)
    rows = revision["files"]
    _require(isinstance(rows, list) and 1 <= len(rows) <= revisions.MAX_FILES)
    fields = {"path", "sourcePath", "kind", "size", "sha256", "sha512"}
    generated = {
        "mod-route-config": (mods.CONFIG, "generated/mod-route.conf", "modInputs"),
        "config-route-config": (common.CONFIG, "generated/config-route.conf", "configurationInputs"),
        "world-observer-config": (world.CONFIG, world.CONFIG_SOURCE, "worldObservation"),
        "selected-config-route-config": (configs.CONFIG, "generated/selected-configs.conf", "selectedConfigurationInputs"),
        "script-route-config": (scripts.CONFIG, "generated/script-route.conf", "selectedScriptInputs"),
        "datapack-route-config": (packs.CONFIG, "generated/datapack-route.conf", "datapackInputs"),
        "world-join-config": (joins.CONFIG, joins.CONFIG_SOURCE, "worldJoin"),
        "room-appearance-config": (appearance.CONFIG, appearance.CONFIG_SOURCE, "roomAppearance"),
    }
    kinds = {"version-metadata", "client", "library", "logging-config", "java-runtime", "mod", "mod-adapter",
             "initial-config-seed", "config-adapter", "world-observer-agent", "world-resource-sources",
             "selected-config-seed", "selected-kubejs-script", "script-adapter", "selected-paxi-zip",
             "selected-paxi-order-input", "datapack-adapter", "world-join-agent", *generated}
    by_path, normalized = {}, []
    for row in rows:
        _keys(row, fields)
        _require(isinstance(row["kind"], str) and row["kind"] in kinds)
        run_manifest._path(row["path"])
        run_manifest._path(row["sourcePath"])
        _count(row["size"], revisions.MAX_FILE)
        _hash(row["sha256"])
        _require(isinstance(row["sha512"], str) and _HASH512.fullmatch(row["sha512"]) is not None
                 and row["path"] not in by_path)
        by_path[row["path"]] = row
        if row["kind"] in generated:
            path, source, section = generated[row["kind"]]
            _require(row["path"] == path and row["sourcePath"] == source and section in revision)
            normalized.append({"path": path, "sourcePath": source, "kind": row["kind"], "recipe": section})
        else:
            normalized.append(dict(row))
    _require([row["path"] for row in rows] == sorted(by_path)
             and sum(row["size"] for row in rows) <= revisions.MAX_TOTAL)
    run_manifest._validate_paths(by_path)
    for kind, (path, _, section) in generated.items():
        _require((section in revision) == (path in by_path))
        if section in revision:
            _require(by_path[path]["kind"] == kind)

    def member(path, *, kind=None, digest=None):
        _require(isinstance(path, str) and path in by_path)
        row = by_path[path]
        _require((kind is None or row["kind"] == kind) and (digest is None or row["sha256"] == digest))
        return row

    for name in ("classpath", "modulePath", "loaderInputs"):
        paths = revision[name]
        _require(isinstance(paths, list) and 1 <= len(paths) <= revisions.MAX_FILES and len(paths) == len(set(paths)))
        for path in paths:
            _require(member(path)["kind"] in {"library", "client"})
    if revision["logging"] is not None:
        member(revision["logging"], kind="logging-config")
    j = _keys(revision["javaRuntime"], {"component", "platform", "version", "root", "executable", "publisherManifest",
                                      "catalogSha256", "fileCount", "totalBytes"})
    _require((j["component"], j["platform"], j["version"], j["root"], j["executable"], j["catalogSha256"])
             == (java.COMPONENT, java.PLATFORM, java.VERSION, "r", "r/" + java.EXECUTABLE, java.CATALOG_SHA256))
    _keys(j["publisherManifest"], {"url", "sha1", "sha256", "size"})
    _require(j["publisherManifest"] == {
        "url": "https://piston-meta.mojang.com/v1/packages/24da0f69072f1c2a97918923d89e78ff75e0d6d6/manifest.json",
        "size": 148566, "sha1": "24da0f69072f1c2a97918923d89e78ff75e0d6d6",
        "sha256": java.PUBLISHER_SHA256,
    })
    java_rows = [row for row in rows if row["kind"] == "java-runtime"]
    _require(type(j["fileCount"]) is int and j["fileCount"] == len(java_rows) > 0
             and type(j["totalBytes"]) is int and j["totalBytes"] == sum(row["size"] for row in java_rows))
    member(j["executable"], kind="java-runtime")

    result = {key: value for key, value in revision.items() if key not in {"files", *optional, "modInputs", "worldObservation"}}
    result["files"] = normalized
    m = _keys(revision["modInputs"], {"format", "policy", "snapshotId", "directory", "files", "adapterId", "agent",
                                    "configuration", "receipt", "loader", "loaderSha256", "classSha256"})
    _require(m["format"] == execution_mods.FORMAT and m["policy"] == execution_mods.POLICY
             and m["directory"] == "m" and m["adapterId"] == mods.ADAPTER and m["agent"] == mods.AGENT
             and m["configuration"] == mods.CONFIG and m["receipt"] == mods.RECEIPT
             and m["loaderSha256"] == mods.LOADER_SHA256 and m["classSha256"] == mods.CLASS_SHA256
             and m["files"] == [row["path"] for row in rows if row["kind"] == "mod"])
    _hash(m["snapshotId"])
    member(m["agent"], kind="mod-adapter")
    member(m["loader"], digest=m["loaderSha256"])
    result["modInputs"] = {key: value for key, value in m.items() if key != "snapshotId"}

    w = world._info(revision["worldObservation"])
    _require(w["policy"] == world.EFFECTIVE_POLICY and w["snapshotId"] == m["snapshotId"])
    member(w["agent"], kind="world-observer-agent")
    for name, digest in (("producer", "producerSha256"), ("client", "clientSha256"), ("clientSrg", "clientSrgSha256"),
                         ("clientExtra", "clientExtraSha256"), ("fmlLoader", "fmlLoaderSha256")):
        member(w[name], digest=w[digest])
    member(w["resourceSources"], kind="world-resource-sources", digest=w["resourceSourcesSha256"])
    if "datapackInputs" in revision:
        member(packs.AGENT, kind="datapack-adapter", digest=w["datapackAgentSha256"])
        member(packs.CONFIG, kind="datapack-route-config", digest=w["datapackConfigSha256"])
    else:
        _require(w["datapackAgentSha256"] is None and w["datapackConfigSha256"] is None)
    result["worldObservation"] = {key: value for key, value in w.items() if key not in _IDENTITY | {"datapackConfigSha256"}}
    if "worldJoin" in revision:
        join = joins.validate_info(revision["worldJoin"])
        _require(all(join[key] == w[key] for key in _IDENTITY))
        member(join["agent"], kind="world-join-agent")
        member(join["configuration"], kind="world-join-config", digest=join["descriptorSha256"])
        member(join["e4steam"], kind="mod", digest=join["e4steamSha256"])
        member(join["worldAgent"], kind="world-observer-agent", digest=join["worldAgentSha256"])
        result["worldJoin"] = {key: value for key, value in join.items()
            if key not in _IDENTITY | {"nonce", "expectedSteamId", "descriptorSha256"}}
    else:
        _require(not any(row["kind"] == "world-join-agent" for row in rows))
    if "roomAppearance" in revision:
        look = appearance.validate_info(revision["roomAppearance"])
        _require("worldJoin" in revision and all(look[key] == w[key] for key in _IDENTITY))
        member(look["configuration"], kind="room-appearance-config", digest=look["descriptorSha256"])
        member(look["quickSkin"], kind="mod", digest=look["quickSkinSha256"])
        # A skin/session choice does not change gameplay compatibility. The
        # producer bytes, adapter and recipe still remain exact inputs.
        result["roomAppearance"] = {key: value for key, value in look.items()
            if key not in _IDENTITY | {"nonce", "sessionId", "descriptorSha256"}}
    _script_inventory(revision["selectedScriptPolicy"])

    if "configurationInputs" in revision:
        c = _keys(revision["configurationInputs"], {"policy", "seed", "snapshotId", "agent", "configuration", "receipt",
                  "working", "consumer", "consumerSha256", "loader", "initialValuesOnly", "outputDescriptorSha256"})
        _require(c["policy"] == execution_configs.POLICY and c["seed"] == execution_configs.SEED_PATH
                 and c["agent"] == common.AGENT and c["configuration"] == common.CONFIG and c["receipt"] == common.RECEIPT
                 and c["working"] == common.WORK and c["initialValuesOnly"] is True and c["snapshotId"] == m["snapshotId"])
        _hash(c["outputDescriptorSha256"])
        member(c["seed"], kind="initial-config-seed")
        member(c["agent"], kind="config-adapter")
        member(c["consumer"], digest=_hash(c["consumerSha256"]))
        member(c["loader"])
        result["configurationInputs"] = {key: value for key, value in c.items() if key not in {"snapshotId", "outputDescriptorSha256"}}
    if "selectedConfigurationInputs" in revision:
        c = configs.validate_info(revision["selectedConfigurationInputs"])
        _require(all(c[key] == w[key] for key in _IDENTITY))
        member(c["configuration"], digest=c["descriptorSha256"])
        member(c["agent"], kind="config-adapter")
        for entry in c["entries"]:
            row = member(entry["seed"], kind="selected-config-seed", digest=entry["sha256"])
            _require(row["sourcePath"] == entry["path"] and row["size"] == entry["size"])
        for origin in c["origins"]:
            member(origin["path"], digest=origin["sha256"])
        result["selectedConfigurationInputs"] = {key: value for key, value in c.items()
            if key not in _IDENTITY | {"nonce", "descriptorSha256", "instanceIdentity"}}
    if "selectedScriptInputs" in revision:
        s = revision["selectedScriptInputs"]
        result["selectedScriptInputs"] = _script_recipe(s)
        _require(all(s[key] == w[key] for key in _IDENTITY))
        member(s["configuration"], digest=s["descriptorSha256"])
        member(s["agent"], kind="script-adapter")
        member(s["producer"], kind="mod", digest=s["producerSha256"])
        member(s["dependency"], kind="mod", digest=s["dependencySha256"])
        for path in s["files"]:
            member(path, kind="selected-kubejs-script")
    if "datapackInputs" in revision:
        p = revision["datapackInputs"]
        fields = {"policy", "agent", "configuration", "producer", "producerSha256", "dependency", "dependencySha256",
                  "runId", "profileId", "slot", "snapshotId", "files", "runtimeConsumption", "discovery", "order"}
        _keys(p, fields | ({"orderInput"} if p.get("policy") == packs.ORDER_POLICY else set()))
        _identity(p)
        _require(p["policy"] in {packs.POLICY, packs.ORDER_POLICY} and p["agent"] == packs.AGENT
                 and p["configuration"] == packs.CONFIG and all(p[key] == w[key] for key in _IDENTITY)
                 and p["producerSha256"] == packs.PAXI["sha256"] and p["dependencySha256"] == packs.YUNG["sha256"]
                 and p["runtimeConsumption"] == "unconfirmed" and p["discovery"] == p["order"] == "outside-revision"
                 and isinstance(p["files"], list) and p["files"] == [row["path"] for row in rows if row["kind"] == "selected-paxi-zip"])
        member(p["agent"], kind="datapack-adapter")
        member(p["producer"], kind="mod", digest=p["producerSha256"])
        member(p["dependency"], kind="mod", digest=p["dependencySha256"])
        if "orderInput" in p:
            order = _keys(p["orderInput"], {"path", "sourcePath", "scope", "size", "sha256", "sha512"})
            row = member(order["path"], kind="selected-paxi-order-input")
            _require(order == {key: row[key] for key in order if key != "scope"} | {"scope": "selected-input-only"})
        result["datapackInputs"] = {key: value for key, value in p.items() if key not in _IDENTITY}
    return result
