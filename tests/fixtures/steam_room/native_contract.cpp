// The carrier and game bridge are compiled below. Only SDK calls, time and
// entropy are controlled; these contracts do not initialize or contact Steam.
#define BH_STEAM_ROOM_CONTRACT
#include "../../../tools/steam_room/steam_room.cpp"
#include "../../../tools/steam_room/overlay.cpp"
#include <memory>
#include <sstream>

namespace {
std::vector<std::string> checks;
Clock::time_point clockValue{};
unsigned randomValue = 0;
Clock::time_point clockNow() { return clockValue; }
Nonce fixedNonce(unsigned value) { Nonce result{}; result.fill(static_cast<std::uint8_t>(value)); return result; }
Nonce nextNonce() { return fixedNonce(++randomValue); }
void require(bool value, const char* reason) { if (!value) throw std::runtime_error(reason); }
template<typename Action> void rejected(Action action, const char* reason) {
    bool threw = false;
    try { action(); } catch (const std::exception&) { threw = true; }
    require(threw, reason);
}
void checked(const char* name) { checks.emplace_back(name); }
uint64 peerId(unsigned offset) { return controlled_sdk::Self + 100 + offset; }
CSteamID peer(unsigned offset) { return CSteamID(peerId(offset)); }
Bytes ipc(std::uint8_t kind, std::uint32_t request, const Bytes& body = {}) {
    auto raw = bhroom::envelope(kind, request, body);
    return {raw.begin() + 4, raw.end()};
}
struct Event { std::uint8_t kind; std::uint32_t request; Bytes body; };
struct Fixture {
    std::vector<Event> events;
    std::unique_ptr<SteamRoom> room;
    Fixture(unsigned count = 1) {
        controlled_sdk::reset(); clockValue = Clock::time_point{}; randomValue = 0;
        for (unsigned index = 0; index < count; ++index) controlled_sdk::friends.push_back({peer(index)});
        room = std::make_unique<SteamRoom>([this](auto kind, auto request, const Bytes& body) {
            events.push_back({kind, request, body});
        }, &clockNow, &nextNonce);
    }
    ~Fixture() { room->close(); room.reset(); controlled_sdk::clearIncoming(); }
    void init(std::uint32_t request = 17) {
        auto nonce = fixedNonce(200);
        room->command(ipc(1, request, Bytes(nonce.begin(), nonce.end())));
    }
    std::vector<Event> of(std::uint8_t kind) const {
        std::vector<Event> result;
        for (const auto& event : events) if (event.kind == kind) result.push_back(event);
        return result;
    }
    std::uint64_t generation(CSteamID id) const {
        for (auto at = events.rbegin(); at != events.rend(); ++at)
            if (at->kind == 129 && bhroom::number(at->body, 0, 8) == id.ConvertToUint64()) return bhroom::number(at->body, 8, 8);
        throw std::runtime_error("missing-generation");
    }
    bhroom::Packet hello(CSteamID id) {
        room->poll();
        for (auto at = controlled_sdk::sent.rbegin(); at != controlled_sdk::sent.rend(); ++at) {
            if (at->peer != id) continue;
            auto value = bhroom::decode(at->bytes);
            if (value.kind == bhroom::Kind::Hello) return value;
        }
        throw std::runtime_error("missing-hello");
    }
    bhroom::Packet handshake(CSteamID id, unsigned remote = 50) {
        auto local = hello(id);
        controlled_sdk::deliver(id, bhroom::packet({bhroom::Kind::Hello, fixedNonce(remote), fixedNonce(remote + 1), {}, {}, 0, {}}));
        room->poll();
        controlled_sdk::deliver(id, bhroom::packet({bhroom::Kind::Ready, fixedNonce(remote), fixedNonce(remote + 1), local.session, local.challenge, 0, {}}));
        room->poll();
        require(generation(id) > 0, "handshake-not-authenticated");
        return local;
    }
    void send(CSteamID id, std::uint64_t token, const Bytes& raw, std::uint64_t generationOverride = 0) {
        Bytes body;
        bhroom::append(body, id.ConvertToUint64(), 8);
        bhroom::append(body, generationOverride ? generationOverride : generation(id), 8);
        bhroom::append(body, token, 8);
        body.insert(body.end(), raw.begin(), raw.end());
        room->command(ipc(3, 0, body));
    }
};

void framing() {
    auto raw = bhroom::envelope(3, 0, Bytes(bhroom::MaxFrame + 24, 9));
    bhroom::InputFrames input;
    Bytes parsed;
    input.append(raw.data(), 3);
    require(!input.next(parsed), "partial-length-accepted");
    input.append(raw.data() + 3, raw.size() - 3);
    require(input.next(parsed) && parsed == Bytes(raw.begin() + 4, raw.end()), "ipc-roundtrip");
    require(!input.next(parsed), "ipc-replayed");
    rejected([] { bhroom::envelope(3, 0, Bytes(bhroom::MaxIpc, 1)); }, "oversized-ipc-accepted");
    Bytes bad; bhroom::append(bad, bhroom::MaxIpc + 1, 4);
    input.append(bad.data(), bad.size());
    rejected([&] { input.next(parsed); }, "oversized-length-accepted");
    auto value = bhroom::Packet{bhroom::Kind::Data, fixedNonce(1), fixedNonce(2), fixedNonce(3), fixedNonce(4), 1, Bytes(bhroom::MaxFrame, 7)};
    require(bhroom::decode(bhroom::packet(value)).body == value.body, "max-frame-roundtrip");
    value.body.push_back(7);
    rejected([&] { bhroom::packet(value); }, "oversized-frame-accepted");
    checked("bounded-binary-framing");
}
void entropy() {
    const auto first = secureNonce();
    const auto second = secureNonce();
    require(!bhroom::empty(first) && !bhroom::empty(second) && first != second, "native-random-nonce-failed");
    checked("native-os-session-challenge-entropy");
}
void initBinding() {
    Fixture fixture;
    require(fixture.events.empty(), "unsolicited-ready");
    rejected([&] { fixture.room->command(ipc(1, 0, Bytes(32, 1))); }, "zero-init-request");
    rejected([&] { fixture.room->command(ipc(1, 2, Bytes(32, 0))); }, "empty-init-nonce");
    fixture.init(23);
    auto ready = fixture.of(128);
    require(ready.size() == 1 && ready[0].request == 23 && ready[0].body.size() == 13
        && ready[0].body[0] == 1 && bhroom::number(ready[0].body, 1, 4) == 480
        && bhroom::number(ready[0].body, 5, 8) == controlled_sdk::Self, "ready-not-bound-to-init");
    require(fixture.of(133).empty(), "init-emitted-refresh");
    rejected([&] { fixture.init(); }, "duplicate-init");
    fixture.room->command(ipc(2, 24));
    require(fixture.of(133).size() == 1 && fixture.of(133)[0].request == 24, "refresh-request-binding");
    rejected([&] { fixture.room->command(ipc(99, 25)); }, "unknown-command");
    checked("init-and-refresh-request-binding");
}
void identityAndNonce() {
    Fixture fixture;
    fixture.init(); auto local = fixture.hello(peer(0));
    controlled_sdk::sessionRequest(peer(99));
    require(controlled_sdk::accepted.empty(), "nonfriend-session-accepted");
    controlled_sdk::sessionRequest(peer(0));
    require(controlled_sdk::accepted == std::vector<uint64>{peerId(0)}, "friend-session-not-accepted");
    auto hello = bhroom::packet({bhroom::Kind::Hello, fixedNonce(50), fixedNonce(51), {}, {}, 0, {}});
    controlled_sdk::deliver(peer(99), hello); fixture.room->poll();
    require(fixture.of(129).empty(), "body-authenticated-unknown-sdk-peer");
    controlled_sdk::deliver(peer(0), hello); fixture.room->poll();
    controlled_sdk::deliver(peer(0), bhroom::packet({bhroom::Kind::Ready, fixedNonce(50), fixedNonce(51), local.session, fixedNonce(99), 0, {}}));
    fixture.room->poll(); require(fixture.of(129).empty(), "wrong-challenge-authenticated");
    controlled_sdk::deliver(peer(0), bhroom::packet({bhroom::Kind::Ready, fixedNonce(50), fixedNonce(51), local.session, local.challenge, 0, {}}));
    fixture.room->poll();
    require(fixture.of(129).size() == 1 && bhroom::number(fixture.of(129)[0].body, 0, 8) == peerId(0), "sdk-identity-missing");
    checked("sdk-identity-and-mutual-nonce-authority");
}
void staleGeneration() {
    Fixture fixture;
    fixture.init(); auto oldLocal = fixture.handshake(peer(0)); const auto oldGeneration = fixture.generation(peer(0));
    controlled_sdk::deliver(peer(0), Bytes{'B','H','S','M',1}); fixture.room->poll();
    require(fixture.of(130).empty(), "foreign-protocol-revoked-current-peer");
    controlled_sdk::deliver(peer(0), bhroom::packet({bhroom::Kind::Hello, fixedNonce(60), fixedNonce(61), {}, {}, 0, {}}));
    fixture.room->poll();
    require(fixture.of(130).size() == 1 && bhroom::number(fixture.of(130)[0].body, 8, 8) == oldGeneration, "old-generation-not-retired");
    auto newLocal = fixture.hello(peer(0));
    require(newLocal.challenge != oldLocal.challenge, "connection-nonce-reused");
    controlled_sdk::deliver(peer(0), bhroom::packet({bhroom::Kind::Ready, fixedNonce(50), fixedNonce(51), oldLocal.session, oldLocal.challenge, 0, {}}));
    controlled_sdk::deliver(peer(0), bhroom::packet({bhroom::Kind::Data, fixedNonce(50), fixedNonce(51), oldLocal.session, oldLocal.challenge, 99, Bytes{1}}));
    fixture.room->poll(); require(fixture.of(129).size() == 1 && fixture.of(131).empty(), "old-epoch-revived");
    controlled_sdk::deliver(peer(0), bhroom::packet({bhroom::Kind::Ready, fixedNonce(60), fixedNonce(61), newLocal.session, newLocal.challenge, 0, {}}));
    fixture.room->poll(); require(fixture.generation(peer(0)) > oldGeneration, "new-generation-not-minted");
    fixture.send(peer(0), 1, Bytes{7}, oldGeneration); fixture.room->poll();
    require(fixture.of(132).empty(), "stale-generation-earned-credit");
    checked("stale-nonce-and-generation-rejection");
}
void delayedFailureKeepsReplacement() {
    for (const auto state : {k_ESteamNetworkingConnectionState_Connecting,
                            k_ESteamNetworkingConnectionState_FindingRoute,
                            k_ESteamNetworkingConnectionState_Connected}) {
        Fixture fixture; fixture.init(); fixture.handshake(peer(0));
        const auto oldGeneration = fixture.generation(peer(0));
        SteamNetworkingMessagesSessionFailed_t delayed;
        delayed.m_info.m_identityRemote.SetSteamID(peer(0));
        delayed.m_info.m_eState = k_ESteamNetworkingConnectionState_ProblemDetectedLocally;
        controlled_sdk::deliver(peer(0), bhroom::packet({bhroom::Kind::Hello,
            fixedNonce(60), fixedNonce(61), {}, {}, 0, {}}));
        fixture.room->poll();
        const auto replacement = fixture.hello(peer(0));
        controlled_sdk::deliver(peer(0), bhroom::packet({bhroom::Kind::Ready,
            fixedNonce(60), fixedNonce(61), replacement.session, replacement.challenge, 0, {}}));
        fixture.room->poll();
        const auto generation = fixture.generation(peer(0));
        require(generation > oldGeneration && fixture.of(130).size() == 1, "replacement-not-established");
        const auto closed = controlled_sdk::closed.size();
        controlled_sdk::sessions[peerId(0)] = state;
        controlled_sdk::failure(&delayed);
        require(fixture.of(130).size() == 1 && controlled_sdk::closed.size() == closed,
                "delayed-sdk-failure-revoked-replacement");
        require(fixture.of(129).size() == 2 && fixture.generation(peer(0)) == generation,
                "delayed-sdk-failure-changed-generation");
        controlled_sdk::deliver(peer(0), bhroom::packet({bhroom::Kind::Data,
            fixedNonce(60), fixedNonce(61), replacement.session, replacement.challenge, 1, Bytes{9}}));
        fixture.room->poll();
        require(fixture.of(131).size() == 1 && bhroom::number(fixture.of(131)[0].body, 8, 8) == generation,
                "replacement-data-lost-after-delayed-sdk-failure");
    }
    checked("stale-sdk-failure-current-session-fence");
}
void currentFailureRevokesAuthority() {
    for (const auto state : {k_ESteamNetworkingConnectionState_None,
                            k_ESteamNetworkingConnectionState_ClosedByPeer,
                            k_ESteamNetworkingConnectionState_ProblemDetectedLocally}) {
        Fixture fixture(2); fixture.init(); fixture.handshake(peer(0)); fixture.handshake(peer(1), 60);
        const auto generation = fixture.generation(peer(0));
        fixture.send(peer(0), 1, Bytes{1});
        if (state == k_ESteamNetworkingConnectionState_None) controlled_sdk::sessions.erase(peerId(0));
        else controlled_sdk::sessions[peerId(0)] = state;
        SteamNetworkingMessagesSessionFailed_t failure;
        failure.m_info.m_identityRemote.SetSteamID(peer(0));
        // The current SDK state must win over the queued event's snapshot.
        failure.m_info.m_eState = k_ESteamNetworkingConnectionState_Connected;
        controlled_sdk::failure(&failure);
        auto down = fixture.of(130);
        require(down.size() == 1 && bhroom::number(down[0].body, 0, 8) == peerId(0)
                && bhroom::number(down[0].body, 8, 8) == generation,
                "current-sdk-failure-did-not-revoke-exact-authority");
        const auto closed = controlled_sdk::closed.size();
        controlled_sdk::failure(&failure);
        require(controlled_sdk::closed.size() == closed && fixture.of(130).size() == 1,
                "repeated-sdk-failure-closed-retired-peer");
        fixture.send(peer(1), 2, Bytes{2}); fixture.room->poll();
        auto credits = fixture.of(132);
        require(credits.size() == 1 && bhroom::number(credits[0].body, 0, 8) == peerId(1),
                "current-sdk-failure-leaked-pending-send-or-harmed-other-peer");
    }
    {
        Fixture fixture; fixture.init(); fixture.handshake(peer(0));
        controlled_sdk::find(peer(0))->relationship = k_EFriendRelationshipNone;
        SteamNetworkingMessagesSessionFailed_t failure;
        failure.m_info.m_identityRemote.SetSteamID(peer(0));
        controlled_sdk::failure(&failure);
        require(fixture.of(130).size() == 1, "active-sdk-state-kept-removed-friend");
    }
    checked("terminal-sdk-failure-revokes-current-authority");
}
void emissionOrder() {
    Fixture fixture(2); fixture.init(); fixture.hello(peer(0));
    fixture.handshake(peer(1), 60); fixture.handshake(peer(0), 50);
    auto up = fixture.of(129);
    require(up.size() == 2 && bhroom::number(up[0].body, 0, 8) == peerId(1)
        && bhroom::number(up[0].body, 8, 8) < bhroom::number(up[1].body, 8, 8), "generation-follows-start-order");
    checked("global-generation-follows-emission-order");
}
void dataAndCredit() {
    Fixture fixture; fixture.init(); auto local = fixture.handshake(peer(0));
    Bytes raw{0, 1, 255, 7}; fixture.send(peer(0), 9, raw); fixture.room->poll();
    auto credits = fixture.of(132);
    require(credits.size() == 1 && credits[0].body.size() == 28 && bhroom::number(credits[0].body, 0, 8) == peerId(0)
        && bhroom::number(credits[0].body, 8, 8) == fixture.generation(peer(0))
        && bhroom::number(credits[0].body, 16, 8) == 9 && bhroom::number(credits[0].body, 24, 4) == raw.size(), "credit-binding");
    require(bhroom::decode(controlled_sdk::sent.back().bytes).body == raw, "sent-bytes-changed");
    auto packet = bhroom::packet({bhroom::Kind::Data, fixedNonce(50), fixedNonce(51), local.session, local.challenge, 1, raw});
    controlled_sdk::deliver(peer(0), packet); fixture.room->poll();
    auto frames = fixture.of(131);
    require(frames.size() == 1 && Bytes(frames[0].body.begin() + 16, frames[0].body.end()) == raw, "received-bytes-changed");
    controlled_sdk::deliver(peer(0), packet); fixture.room->poll();
    require(fixture.of(131).size() == 1 && fixture.of(130).size() == 1, "data-replay-not-terminal");
    checked("exact-data-credits-and-replay-rejection");
}
void backpressure() {
    Fixture fixture(2); fixture.init(); fixture.handshake(peer(0)); fixture.handshake(peer(1), 60);
    controlled_sdk::results[peerId(0)] = k_EResultLimitExceeded;
    fixture.send(peer(0), 1, Bytes{1}); fixture.send(peer(1), 2, Bytes{2}); fixture.room->poll();
    auto credits = fixture.of(132);
    require(credits.size() == 1 && bhroom::number(credits[0].body, 0, 8) == peerId(1), "slow-peer-earned-credit-or-blocked-other");
    controlled_sdk::results.erase(peerId(0)); clockValue += std::chrono::milliseconds(11); fixture.room->poll();
    require(fixture.of(132).size() == 2 && bhroom::number(fixture.of(132)[1].body, 16, 8) == 1, "refused-send-not-retried-exactly");
    controlled_sdk::results[peerId(0)] = k_EResultLimitExceeded;
    fixture.send(peer(0), 3, Bytes{3}); fixture.room->poll(); clockValue += std::chrono::seconds(10); fixture.room->poll();
    require(fixture.of(132).size() == 2 && fixture.of(130).size() == 1, "persistent-denial-not-bounded");
    fixture.send(peer(1), 4, Bytes{4}); fixture.room->poll(); require(fixture.of(132).size() == 3, "other-peer-lost-after-timeout");
    checked("sdk-backpressure-isolated-and-bounded");
}
void queueBound() {
    Fixture fixture; fixture.init(); fixture.handshake(peer(0));
    const auto generation = fixture.generation(peer(0));
    for (std::uint64_t token = 1; token <= 5; ++token) fixture.send(peer(0), token, Bytes(bhroom::MaxFrame, 7), generation);
    fixture.room->poll(); require(fixture.of(130).size() == 1 && fixture.of(132).empty(), "unbounded-peer-queue");
    checked("pending-native-send-quota");
}
void friendshipRevoked() {
    Fixture fixture; fixture.init(); fixture.handshake(peer(0)); fixture.send(peer(0), 1, Bytes{1});
    controlled_sdk::find(peer(0))->relationship = k_EFriendRelationshipNone;
    fixture.room->poll();
    require(fixture.of(130).size() == 1 && fixture.of(132).empty(), "removed-friend-retained-credit");
    controlled_sdk::sessionRequest(peer(0)); require(controlled_sdk::accepted.empty(), "removed-friend-session-accepted");
    checked("friendship-loss-revokes-pending-authority");
}
void localIdentityRevoked() {
    Fixture fixture; fixture.init(); fixture.handshake(peer(0)); fixture.send(peer(0), 1, Bytes{1});
    controlled_sdk::self = controlled_sdk::Self + 1;
    require(controlled_sdk::loggedOn && controlled_sdk::app == 480, "identity-change-fixture-invalid");
    rejected([&] { fixture.room->poll(); }, "changed-local-user-kept-session");
    require(fixture.of(130).size() == 1 && fixture.of(132).empty(), "old-identity-published-positive");
    controlled_sdk::self = controlled_sdk::Self;
    rejected([&] { fixture.room->command(ipc(2, 22)); }, "same-helper-identity-reversion-revived");
    checked("local-account-change-terminally-revokes-helper");
}
void contextDuringSend() {
    Fixture fixture; fixture.init(); fixture.handshake(peer(0)); fixture.send(peer(0), 1, Bytes{1});
    controlled_sdk::afterSend = [] { controlled_sdk::self = controlled_sdk::Self + 1; };
    rejected([&] { fixture.room->poll(); }, "sdk-send-context-swap-survived");
    require(fixture.of(132).empty() && fixture.of(130).size() == 1, "credit-after-context-loss");
    checked("post-sdk-send-context-fence");
}
void fairDiscovery() {
    Fixture fixture(9); fixture.init(); fixture.room->poll();
    require(controlled_sdk::sent.size() == 8, "discovery-peer-bound");
    clockValue += std::chrono::seconds(10); fixture.room->poll();
    fixture.room->command(ipc(2, 31)); fixture.room->poll();
    bool ninth = false;
    for (const auto& value : controlled_sdk::sent) if (value.peer == peer(8)) ninth = true;
    require(ninth, "unresponsive-first-eight-starved-ninth");
    checked("fair-discovery-after-unresponsive-peers");
}
void largeFriendList() {
    Fixture fixture(257);
    for (unsigned index = 0; index < 256; ++index) controlled_sdk::friends[index].app = 999;
    fixture.init(); fixture.room->poll();
    require(controlled_sdk::examined == 256 && controlled_sdk::sent.empty(), "first-discovery-scan-bound");
    fixture.room->command(ipc(2, 32)); fixture.room->poll();
    require(controlled_sdk::examined <= 512 && controlled_sdk::sent.size() == 1
        && controlled_sdk::sent[0].peer == peer(256), "friends-after-256-never-discovered");
    checked("bounded-discovery-across-entire-friend-list");
}
void names() {
    {
        Fixture fixture; controlled_sdk::friends[0].name.clear(); fixture.init(); fixture.handshake(peer(0));
        auto body = fixture.of(129)[0].body;
        require(bhroom::number(body, 16, 2) > 0 && body.size() >= 19, "empty-name-breaks-parent-schema");
    }
    {
        Fixture fixture; controlled_sdk::friends[0].name = std::string(127, 'x') + "\xe2\x82\xac";
        fixture.init(); fixture.handshake(peer(0)); auto body = fixture.of(129)[0].body;
        require(bhroom::number(body, 16, 2) == 127 && body.size() == 145, "utf8-name-split");
    }
    checked("bounded-nonempty-utf8-persona");
}
void malformedIsolated() {
    Fixture fixture(2); fixture.init(); fixture.handshake(peer(0)); auto local = fixture.handshake(peer(1), 60);
    const auto before = controlled_sdk::releases;
    controlled_sdk::deliver(peer(0), Bytes{'B','H','R','S',1});
    controlled_sdk::deliver(peer(1), bhroom::packet({bhroom::Kind::Data, fixedNonce(60), fixedNonce(61), local.session, local.challenge, 1, Bytes{9}}));
    fixture.room->poll();
    require(controlled_sdk::releases == before + 2 && fixture.of(130).size() == 1 && fixture.of(131).size() == 1
        && bhroom::number(fixture.of(131)[0].body, 0, 8) == peerId(1), "malformed-peer-leaked-or-harmed-other");
    checked("malformed-packet-release-and-peer-isolation");
}
void closeBinding() {
    Fixture fixture; fixture.init(); fixture.handshake(peer(0));
    Bytes body; bhroom::append(body, peerId(0), 8); bhroom::append(body, fixture.generation(peer(0)) + 1, 8);
    fixture.room->command(ipc(4, 0, body)); require(fixture.of(130).empty(), "stale-close-retired-current");
    body.resize(8); bhroom::append(body, fixture.generation(peer(0)), 8);
    fixture.room->command(ipc(4, 0, body)); require(fixture.of(130).size() == 1, "exact-close-not-applied");
    require(!fixture.room->command(ipc(5, 33)), "stop-not-terminal-to-parent-loop");
    checked("exact-generation-close-and-stop");
}
Bytes inviteBody(std::uint64_t id, const std::string& version) {
    Bytes body;
    bhroom::append(body, id, 8);
    body.insert(body.end(), version.begin(), version.end());
    return body;
}
void validateInviteIPC() {
    Fixture fixture(0);
    auto send = [&](const std::string& version) { fixture.room->command(ipc(8, 1, inviteBody(peerId(0), version))); };
    rejected([&] { send("1.12"); }, "invite-before-ready");
    rejected([&] { fixture.room->command(ipc(7, 1)); }, "roster-before-ready");
    fixture.init();
    for (const auto* version : {"", "0.12", "1", "1.2.", "1.2.3.4", "1.2-9", "1.2\\3", "1.12 --x", "1..3", "1.9999", "1000.1"}) {
        rejected([&] { send(version); }, "invite-untrusted-marker");
    }
    rejected([&] { send(std::string("1.2\0a",5)); }, "invite-trailing-data");
    rejected([&] { fixture.room->command(ipc(8, 0, inviteBody(peerId(0), "1.12"))); }, "invite-without-request");
    rejected([&] { fixture.room->command(ipc(7, 3, Bytes{1})); }, "roster-arguments");
    rejected([&] { fixture.room->command(ipc(6, 2, Bytes{'1','.','1','2'})); }, "legacy-overlay-accepted");
    rejected([&] { fixture.room->command(ipc(9, 3)); }, "legacy-cancel-accepted");
    require(!controlled_sdk::overlayOwner, "overlay-owned-by-helper");
    require(controlled_sdk::dialogs.empty() && controlled_sdk::invitations.empty(), "malformed-invite-ui");
    checked("invite-ipc-version-and-request-isolation");
}
void friendRoster() {
    {
        Fixture fixture(4);
        auto& rows = controlled_sdk::friends;
        rows[0].app = 0; rows[0].name = "Idle";
        rows[1].state = k_EPersonaStateOffline; rows[1].name = "";
        rows[2].relationship = k_EFriendRelationshipNone;
        rows[3].app = 99; rows[3].name = "Elsewhere";
        rows.push_back(rows[3]);
        rows.push_back({CSteamID(controlled_sdk::Self)});
        fixture.init();
        fixture.room->command(ipc(7, 18));
        auto events = fixture.of(135);
        require(events.size() == 1 && events[0].request == 18, "roster-not-bound");
        const auto& body = events[0].body;
        require(bhroom::number(body, 0, 2) == 3, "roster-wrong-count");
        std::size_t offset = 2;
        for (unsigned index : {0, 3, 1}) {
            require(bhroom::number(body, offset, 8) == peerId(index), "roster-wrong-friend");
            require(bhroom::number(body, offset + 8, 1) == (index != 1), "roster-online-status");
            auto length = bhroom::number(body, offset + 9, 2);
            offset += 11;
            require(length && offset + length <= body.size(), "roster-overrun");
            auto name = std::string(body.begin() + offset, body.begin() + offset + length);
            require(name == (index == 1 ? "Steam friend" : rows[index].name), "roster-wrong-name");
            offset += length;
        }
        require(offset == body.size() && fixture.of(129).empty() && controlled_sdk::invitations.empty(), "roster-object-leak");
        fixture.room->poll();
        require(controlled_sdk::sent.empty(), "roster-started-connection");
    }
    {
        Fixture fixture(503);
        for (auto& row : controlled_sdk::friends) {
            row.state = k_EPersonaStateOffline;
            row.name = std::string(128, 'a');
        }
        controlled_sdk::friends.back().state = k_EPersonaStateOnline;
        controlled_sdk::friends.back().app = 0;
        fixture.init();
        fixture.room->command(ipc(7, 19));
        const auto body = fixture.of(135)[0].body;
        require(bhroom::number(body, 0, 2) == 500 && bhroom::number(body, 2, 8) == peerId(502), "roster-priority");
        require(body.size() == 2 + 500 * (128 + 11) && body.size() + 5 <= bhroom::MaxIpc, "roster-size");
    }
    checked("bounded-steam-roster-independent-of-game-and-peers");
}
void overlayDialog() {
    using namespace controlled_sdk;
    reset();
    clockValue = Clock::time_point{};
    bh_overlay::now = clockNow;
    auto state = [](bool active, unsigned game = 480) {
        GameOverlayActivated_t event;
        event.m_bActive = active ? 1 : 0; event.m_nAppID = game;
        activations.push_back(event);
    };
    auto init = [] { return Java_blockharbor_lan_GameOverlay_init(nullptr, nullptr); };
    auto step = [](int major = 0, int minor = 0, int patch = 0) {
        return Java_blockharbor_lan_GameOverlay_step(nullptr, nullptr, major, minor, patch);
    };
    auto stop = [] { Java_blockharbor_lan_GameOverlay_shutdown(nullptr, nullptr); };
    hasClient = true;
    require(!init() && inits == 0, "overlay-claimed-other-client");
    stop();
    require(hasClient && !shutdowns && step() == -1 && !pumps, "overlay-shutdown-other-client");
    hasClient = false;
    canInit = false;
    require(!init() && !overlayEvent && !shutdowns, "overlay-init-failure");
    canInit = true;
    app = 999;
    require(!init() && shutdowns == 1 && !overlayEvent, "overlay-wrong-app");
    app = 480;
    require(init() && init() && inits == 3 && overlayEvent && !joinEvent && !request && !failure, "overlay-ownership");
    require(!pumps && step() == 0 && pumps == 1 && dialogs.empty(), "overlay-idle");
    checked("game-overlay-single-owner-and-app-id");

    require(step(0, 1, -1) == -1 && step(-1, 2, 3) == -1 && step(1, -1, 2) == -1
            && step(1, 2, -2) == -1 && step(1000, 1, 2) == -1 && step(1, 1000, 2) == -1
            && step(1, 2, 1000) == -1 && step() == 0 && dialogs.empty(), "overlay-bad-version");
    require(step(1, 12, -1) == 1, "overlay-pre-cancel");
    overlay = true;
    require(step(0, 0, -1) == 0 && step() == 0 && dialogs.empty(), "overlay-opened-after-world-loss");
    require(step(1, 12, -1) == 1 && dialogs.size() == 1, "overlay-post-cancel-retry");
    state(true);
    require(step(0, 0, -1) == 0 && step() == 0, "overlay-stale-callback-after-world-loss");
    clockValue += std::chrono::seconds(2);
    require(step() == 0 && dialogs.size() == 1, "overlay-world-loss-fallback");
    dialogs.clear();
    overlay = false;
    checked("game-overlay-world-loss-cancels-queued-request");

    require(step(1, 12, -1) == 1, "overlay-warming");
    clockValue += std::chrono::milliseconds(1500);
    require(step() == -1 && step() == 0 && dialogs.empty(), "overlay-readiness-timeout");
    require(step(1, 16, 2) == 1, "overlay-retry");
    clockValue += std::chrono::milliseconds(1200);
    overlay = true;
    require(step() == 1 && dialogs == std::vector<std::string>{"blockharbor-r17-1.16.2"}, "overlay-wrong-marker");
    state(true, 999);
    require(step(1, 16, 2) == 1 && dialogs.size() == 1, "overlay-false-confirmation");
    clockValue += std::chrono::milliseconds(1500);
    require(step() == -1 && step() == 0, "overlay-activation-timeout");
    state(true);
    require(step(1, 12, -1) == 1 && dialogs.back() == "blockharbor-r17-1.12", "overlay-stale-activation");
    state(true);
    require(step() == 2, "overlay-in-game-not-active");
    require(step(0, 0, -1) == 0 && step() == 2, "overlay-closed-users-ui");
    clockValue += std::chrono::seconds(10);
    state(false, 999);
    require(step(1, 12, -1) == 2 && dialogs.size() == 2, "overlay-duplicate-or-expired");
    state(false);
    require(step() == 0 && step(1, 12, 0) == 1 && dialogs.back() == "blockharbor-r17-1.12.0", "overlay-not-closed");
    loggedOn = false;
    require(step() == -1 && step() == 0, "overlay-lost-login");
    loggedOn = true;
    require(step(999, 999, 999) == 1 && dialogs.back() == "blockharbor-r17-999.999.999", "overlay-max-version");
    app = 999;
    state(true);
    require(step() == -1 && step() == 0, "overlay-changed-app");
    app = 480;
    require(step(1, 12, -1) == 1, "overlay-stop-pending");
    stop(); stop();
    require(!overlayEvent && !hasClient && shutdowns == 2 && step() == -1, "overlay-shutdown");
    require(invitations.empty() && sent.empty() && accepted.empty() && !examined, "overlay-touched-friends-or-sessions");
    checked("game-overlay-activation-timeouts-retry-and-close");
}
void selectedInvite() {
    Fixture fixture(2);
    auto& rows = controlled_sdk::friends;
    rows[0].app = rows[1].app = 0;
    fixture.init();
    auto invite = [&](unsigned index, unsigned request, bool expected) {
        fixture.room->command(ipc(8, request, inviteBody(peerId(index), "1.12")));
        auto event = fixture.of(136).back();
        require(event.request == request && event.body.size() == 9 && bhroom::number(event.body, 0, 8) == peerId(index)
                && event.body[8] == expected, "send-result-not-bound-to-selected-friend");
    };
    fixture.room->command(ipc(7, 18));
    rows[1].relationship = k_EFriendRelationshipNone;
    invite(1, 19, false);
    invite(3, 20, false);
    rows[0].state = k_EPersonaStateOffline;
    invite(0, 23, false);
    rows[0].state = k_EPersonaStateOnline;
    require(controlled_sdk::invitations.empty(), "nonfriend-invite-sent");
    controlled_sdk::inviteOK = false;
    invite(0, 21, false);
    controlled_sdk::inviteOK = true;
    invite(0, 22, true);
    require(controlled_sdk::invitations.size() == 2, "unexpected-invite-volume");
    for (const auto& row : controlled_sdk::invitations)
        require(row.first == peerId(0) && row.second == "blockharbor-r17-1.12", "invite-wrong-target-or-payload");
    require(controlled_sdk::sent.empty() && fixture.of(129).empty(), "invitation-granted-transport");
    checked("selected-steam-invite-friendship-and-sdk-result");
}
void richJoin() {
    Fixture fixture(1);
    controlled_sdk::friends[0].app = 0;
    auto join = [](unsigned index, const std::string& text) {
        GameRichPresenceJoinRequested_t event;
        event.m_steamIDFriend = peer(index);
        require(text.size() <= sizeof(event.m_rgchConnect), "fixture-marker-size");
        std::memcpy(event.m_rgchConnect, text.data(), text.size());
        controlled_sdk::joinEvent(&event);
    };
    const std::string valid = "blockharbor-r17-1.16.2";
    join(0, valid);
    fixture.init();
    join(1, valid);
    join(0, "other-1.16.2");
    join(0, valid + ";x");
    join(0, std::string(256, 'x'));
    fixture.room->poll();
    require(fixture.of(138).empty() && controlled_sdk::sent.empty(), "join-trusted-unknown-data");
    join(0, valid);
    auto results = fixture.of(138);
    require(results.size() == 1 && !results[0].request && results[0].body == inviteBody(peerId(0), "1.16.2"), "join-wrong-invite");
    auto local = fixture.hello(peer(0));
    require(local.kind == bhroom::Kind::Hello && fixture.of(129).empty() && fixture.of(131).empty(),
            "steam-join-bypassed-mutual-handshake");
    checked("rich-presence-join-starts-only-friend-handshake");
}
#ifdef _WIN32
bool childMutex(const wchar_t* executable, unsigned expected) {
    std::wstring command = L"\"" + std::wstring(executable) + L"\" --mutex-probe";
    STARTUPINFOW startup{}; startup.cb = sizeof(startup);
    PROCESS_INFORMATION process{};
    if (!CreateProcessW(executable, command.data(), nullptr, nullptr, FALSE, CREATE_NO_WINDOW, nullptr, nullptr, &startup, &process)) return false;
    CloseHandle(process.hThread);
    const auto wait = WaitForSingleObject(process.hProcess, 5000);
    if (wait != WAIT_OBJECT_0) { TerminateProcess(process.hProcess, 98); WaitForSingleObject(process.hProcess, 5000); }
    DWORD code = 99; const auto read = GetExitCodeProcess(process.hProcess, &code); CloseHandle(process.hProcess);
    return wait == WAIT_OBJECT_0 && read && code == expected;
}
void singleInstance() {
    wchar_t executable[32768]; auto length = GetModuleFileNameW(nullptr, executable, 32768);
    require(length > 0 && length < 32768, "mutex-test-executable");
    {
        SingleNativeInstance owner; require(static_cast<bool>(owner), "first-helper-mutex-denied");
        require(childMutex(executable, 23), "second-helper-not-refused");
        SingleNativeInstance another; require(!another, "second-instance-handle-refused-incorrectly");
    }
    require(childMutex(executable, 0), "mutex-not-released-by-owner");
}
#endif
}

int main(int argc, char** argv) {
#ifdef _WIN32
    if (argc == 2 && std::strcmp(argv[1], "--mutex-probe") == 0) { SingleNativeInstance instance; return instance ? 0 : 23; }
#else
    (void)argv;
#endif
    if (argc != 1) return 64;
    try {
        framing(); entropy(); initBinding(); identityAndNonce(); staleGeneration();
        delayedFailureKeepsReplacement(); currentFailureRevokesAuthority(); emissionOrder(); dataAndCredit();
        backpressure(); queueBound(); friendshipRevoked(); localIdentityRevoked(); contextDuringSend();
        fairDiscovery(); largeFriendList(); names(); malformedIsolated(); closeBinding();
        validateInviteIPC(); friendRoster(); overlayDialog(); selectedInvite(); richJoin();
#ifdef _WIN32
        singleInstance();
        const char* native = "passed";
#else
        const char* native = "not-applicable";
#endif
        std::cout << "{\"format\":\"BlockHarborSteamRoomNativeContracts/1\",\"scope\":\"actual-carrier-controlled-sdk\",\"liveSteam\":\"NOT_RUN\",\"nativeWindowsSingleInstance\":\"" << native << "\",\"checks\":[";
        for (std::size_t index = 0; index < checks.size(); ++index) { if (index) std::cout << ','; std::cout << '"' << checks[index] << '"'; }
        std::cout << "]}\n";
        return 0;
    } catch (const std::exception& error) { std::cerr << error.what() << '\n'; return 1; }
}
