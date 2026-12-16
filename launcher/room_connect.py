"""One friend action over the existing authenticated offer, CAS and guest preparation.

A room click is never an authorization to fetch new executable content. Only a
short-lived second click bound to the exact offer and file list authorizes it.
The normal join service still checks the live permission and the game identity.
"""
from __future__ import annotations

import secrets
import time

from . import lifecycle, room_join, run_candidates, run_guest_preparation, run_manifest

CHANGED = "Приглашение изменилось. Нажми «Подключиться» заново."


def invite(service, joins, params):
    """The host explicitly elected to share the selected manifest with one peer."""
    if not joins.capability["supported"]:
        raise ValueError("Для этой сборки вход через лаунчер пока недоступен.")
    preview = service.preview_host(params["runId"], params["snapshotId"])
    identifier = service.grant(preview["previewId"], preview["revision"], params["peerId"],
                               content_ids=sorted({item["contentId"] for item in preview["files"]}))
    try:
        joins.grant(identifier, preview["revision"])
    except BaseException:
        service.revoke(identifier, preview["revision"])
        raise
    return identifier


def _offer(service, params):
    peer = service._peer(params["peerId"])

    def current():
        with service._lock:
            matches = [offer for offer in service._offers.values() if
                       offer["peer"] is peer and offer["roomId"] == params["roomId"]
                       and offer["revision"] == params["revision"] and service._offer_current(offer, time.monotonic())]
            if len(matches) > 1:
                raise ValueError(CHANGED)
            return matches[0] if matches else None

    offer = current()
    if offer is None and "approvalId" not in params:
        service.fetch_offer(params["peerId"], params["roomId"], params["revision"])
        until = time.monotonic() + 8
        while not offer and time.monotonic() < until:
            lifecycle.check()
            if service._stop.wait(.05):
                break
            offer = current()
    if not offer:
        raise ValueError(CHANGED)
    return offer


def _missing(report, manifest, selected):
    """Pick the closest compatible installation. A truncated row cannot hide files."""
    rows = report["rows"]
    exact = [row for row in rows if row["compositionMatch"] == "exact"]
    if exact:
        return next((row for row in exact if row["profileId"] == selected), exact[0]), []
    candidates = [row for row in rows if row["counts"] is not None and not row["detailsTruncated"]
                  and row["runtime"]["minecraft"] == manifest["runtime"]["minecraft"]
                  and row["runtime"]["loader"] == manifest["runtime"]["loader"]]
    if not candidates:
        return None, list(manifest["files"])
    best = min(candidates, key=lambda row: (row["counts"]["missing"] + row["counts"]["changed"],
                                            row["profileId"] != selected, row["counts"]["extra"]))
    missing = set(best["differences"]["missing"] + best["differences"]["changed"])
    return None, [entry for entry in manifest["files"] if entry["path"] in missing]


def _authorize(service, offer, missing, approval):
    signature = tuple((row["path"], row["sha256"]) for row in missing)
    now = time.monotonic()
    with service._lock:
        if not service._offer_current(offer, now) or service._offers.get(offer["id"]) is not offer:
            raise ValueError(CHANGED)
        check = offer.pop("pendingInstall", None)
        if approval is not None:
            if not check or check[0] != approval or check[1] < now or check[2] != signature:
                raise ValueError(CHANGED)
        elif missing:
            key = secrets.token_hex(16)
            offer["pendingInstall"] = (key, now + 180, signature)
            return {"approvalId": key, "files": [row["path"] for row in missing],
                    "bytes": sum(row["size"] for row in missing)}
    return None


def _prepare(app, manifest, selected, status):
    workflow = app.guest_preparations
    digest = run_manifest.manifest_id(manifest)
    prior = [row for row in workflow.state()["items"] if row["sourceSnapshotId"] == digest]
    if selected is not None:
        pid = selected["profileId"]
        existing = next((row for row in prior if row["profileId"] == pid and (row["canLaunch"] or row["canResume"])), None)
        args = {"mode": "existing", "profile_id": pid}
    else:
        existing = next((row for row in prior if row["mode"] == "copy" and row["canResume"]), None)
        args = {"mode": "copy", "name": "Minecraft " + manifest["runtime"]["minecraft"] + " · " + digest[:6]}
    if not existing:
        lifecycle.check()
        existing = workflow.reserve(secrets.token_hex(5), digest, manifest, **args)
    result = workflow.run(existing["operationId"], status=status, busy=app._snapshot_preparation_busy,
                          require_idle=app.require_profile_idle)
    return {"operationId": result["operationId"], "profileId": result["profileId"]}


def connect(app, service, params, status):
    lifecycle.check()
    joins = app.room_join_service()
    if not joins.capability["supported"]:
        raise ValueError("Для этой сборки вход через лаунчер пока недоступен.")
    offer = _offer(service, params)
    manifest = run_manifest.validate_manifest(offer["descriptor"]["manifest"])
    if not room_join.supports_manifest(manifest):
        raise ValueError("Для этой сборки вход через лаунчер пока недоступен.")
    support = run_guest_preparation.capability(manifest, mode=app.store.get("mode", "local"))
    if not support["available"]:
        raise ValueError(support["message"])
    report = run_candidates.find(app.store, manifest, busy=app._snapshot_preparation_busy, status=status)
    selected, missing = _missing(report, manifest, app.store.get("active"))
    prompt = _authorize(service, offer, missing, params.get("approvalId"))
    if prompt:
        return {"ok": True, "message": "Для подключения нужны дополнительные файлы.", "friendConnect": prompt}
    # The durable receiver authorizes the recipe, while this request additionally
    # pins which hashes may cross the network if a local donor changes mid-read.
    allowed = frozenset(entry["sha256"] for entry in missing)
    # Preserve an existing permission scope when reusing an M7/R1 target.
    retained = next((row for row in service.cached_state()["receives"]
                     if row["offerId"] == offer["id"] and row["revision"] == params["revision"]), None)
    if retained:
        target = retained["id"]
    else:
        target = service.accept(offer["id"], params["revision"], allow_executable=True,
                                allow_catalog=bool(allowed - set(offer["descriptor"]["peerContentIds"])))
    service.receive(target, status=status, external_hashes=allowed)
    if service.resolve_received_target(target, params["revision"]) != manifest:
        raise ValueError(CHANGED)
    context = service.guest_join_context(target, params["revision"])
    if context.entry is not offer:
        raise ValueError(CHANGED)
    prepared = _prepare(app, manifest, selected, status)
    service.check_join_context(context)
    lifecycle.check()
    joins.refresh()
    return {"ok": True, "message": "Подключаемся к выбранному миру…",
            "friendConnect": {"targetId": target, "roomId": params["roomId"],
                              "revision": params["revision"], **prepared}}


def host_identity(joins):
    """Attach the optional host adapter at Play even if Friends has never opened.

    Waiting until the first invitation would require a JVM restart. Initializing
    the native identity does not publish a world, grant access or send files.
    """
    transport = joins.exchange.transport
    identity = transport.local_identity()
    if identity is not None or not joins.capability["supported"]:
        return identity
    if transport.capability().get("provider") != "steam-native-480":
        return None
    try:
        transport.start()
        return transport.local_identity()
    except lifecycle.OperationCancelled:
        raise
    except (OSError, ValueError, RuntimeError):
        return None
