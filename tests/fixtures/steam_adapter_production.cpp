// Offline compile identity only. Handwritten doubles exercise no Steam service.
#define BLOCKHARBOR_PRODUCTION_APP_ID 424242
#define main blockharbor_unused_steam_main
#include "../../tools/steam_bridge/steam_helper.cpp"
#undef main
#include <memory>
#include <sstream>

static Clock::time_point current;
static Clock::time_point now() { return current; }
static void check(bool value, const char* message) {
    if (!value) throw std::runtime_error(message);
}
struct Harness {
    std::ostringstream output;
    std::streambuf* original;
    std::unique_ptr<Adapter> adapter;
    Harness() : original(std::cout.rdbuf(output.rdbuf())) {
        fake_steam::reset(); fake_steam::appId = bh::AppId; current = Clock::now();
        adapter = std::make_unique<Adapter>(&now);
    }
    ~Harness() { adapter.reset(); std::cout.rdbuf(original); }
    bool command(std::uint8_t kind, std::uint32_t request, const Bytes& body = {}) {
        auto data = bh::envelope(kind, request, body);
        data.erase(data.begin(), data.begin() + 4);
        return adapter->command(data);
    }
    void idCommand(std::uint8_t kind, std::uint32_t request, uint64 id) {
        Bytes body; bh::append(body, id, 8); command(kind, request, body);
    }
    void offer(uint64 lobby, uint64 sender = fake_steam::Friend, uint64 game = bh::AppId) {
        fake_steam::metadata[{lobby, "protocol"}] = bh::Namespace;
        fake_steam::metadata[{lobby, "nonce"}] = std::string(64, '1');
        LobbyInvite_t event{sender, lobby, game};
        fake_steam::notification<LobbyInvite_t>(&event);
    }
    std::vector<Bytes> messages(std::uint8_t kind, std::uint32_t request) {
        const auto raw = output.str(); bh::InputFrames frames;
        frames.append(reinterpret_cast<const std::uint8_t*>(raw.data()), raw.size());
        Bytes data; std::vector<Bytes> found;
        while (frames.next(data))
            if (data[0] == kind && bh::number(data, 1, 4) == request) found.push_back(data);
        return found;
    }
};

static void compile_identity_context_and_handshake() {
    Harness test;
    check(bh::Production && bh::AppId == 424242 && bh::AppId != bh::DevelopmentAppId, "production identity missing");
    check(bh::Channel == 37382 && std::string(bh::Namespace) == "blockharbor-bridge-production-v1:424242", "namespace not isolated");
    char name[] = "offline-fixture", bad[] = "--development-480";
    char* args[] = {name, bad};
    check(blockharbor_unused_steam_main(2, args) == 64 && fake_steam::initializationCalls == 0, "development mode entered production SDK path");
    check(steamContextReady(), "fixture valid context was rejected");
    fake_steam::appId = 480; check(!steamContextReady(), "wrong App ID was accepted");
    fake_steam::appId = bh::AppId; fake_steam::subscribed = false;
    check(!steamContextReady(), "unlicensed account was accepted");
    fake_steam::subscribed = true; fake_steam::loggedOn = false;
    check(!steamContextReady(), "logged-out account was accepted");
    fake_steam::loggedOn = true; fake_steam::userId = 0;
    check(!steamContextReady(), "invalid self identity was accepted");
    fake_steam::userId = fake_steam::Self; emitReady();
    auto rows = test.messages(138, 0);
    check(rows.size() == 1 && rows[0].size() == 23, "production hello shape invalid");
    check(bh::number(rows[0], 5, 2) == 1 && bh::number(rows[0], 7, 4) == bh::AppId
        && bh::number(rows[0], 11, 4) == bh::AppId && bh::number(rows[0], 15, 8) == fake_steam::Self,
        "production hello did not prove protocol/compiled/runtime/self identities");
    check(test.messages(128, 0).empty(), "production emitted development hello");
}

static void notifications_are_filtered_and_never_auto_join() {
    Harness test;
    test.offer(900, fake_steam::Friend, 480);
    test.offer(900, fake_steam::Friend, (1ULL << 32) | bh::AppId);
    test.offer(0); test.offer(100); test.offer(900, fake_steam::Self); test.offer(900, 0);
    fake_steam::friendship = false; test.offer(900); fake_steam::friendship = true;
    check(test.messages(139, 0).empty() && fake_steam::joins == 0, "invalid notification was forwarded");
    test.offer(900);
    check(test.messages(139, 0).size() == 1 && fake_steam::joins == 0, "incoming notification autojoined");
    GameLobbyJoinRequested_t action{CSteamID(fake_steam::Friend), CSteamID(900)};
    fake_steam::notification<GameLobbyJoinRequested_t>(&action);
    check(test.messages(131, 0).size() == 1 && fake_steam::joins == 0, "Steam user action skipped parent join validation");
}

static void stale_dismissed_closed_and_unfriended_offers_do_not_join() {
    Harness test;
    test.offer(900); test.idCommand(9, 1, 900); test.idCommand(4, 2, 900);
    check(test.messages(140, 1).size() == 1 && test.messages(255, 2).size() == 1, "dismissal retained join permission");
    test.offer(901); current += std::chrono::minutes(10); test.idCommand(4, 3, 901);
    check(test.messages(255, 3).size() == 1, "expired offer joined");
    test.offer(902); test.command(6, 4); test.idCommand(4, 5, 902);
    check(test.messages(255, 5).size() == 1, "close retained stale invitations");
    test.offer(903); fake_steam::friendship = false; test.idCommand(4, 6, 903);
    check(test.messages(255, 6).size() == 1 && fake_steam::joins == 0, "unfriended sender reached SDK JoinLobby");
}

static void join_result_rechecks_namespace_owner_and_membership() {
    for (int condition = 0; condition < 4; ++condition) {
        Harness test;
        test.offer(900, condition == 1 ? 303 : fake_steam::Friend);
        if (condition == 0) fake_steam::metadata[{900, "protocol"}] = "blockharbor-bridge-dev-v1";
        if (condition == 2) fake_steam::excludeFriend = true;
        if (condition == 3) fake_steam::excludeSelf = true;
        test.idCommand(4, 1, 900); fake_steam::completeJoin(1, 900); SteamAPI_RunCallbacks();
        check(test.messages(132, 1).empty() && test.messages(255, 1).size() == 1, "untrusted room result exposed a TCP endpoint");
        check(fake_steam::memberships.empty() && fake_steam::left == std::vector<uint64>{900}, "rejected join leaked membership");
    }
}

static void valid_join_closes_when_current_friendship_is_lost() {
    Harness test;
    test.offer(900); test.idCommand(4, 1, 900); fake_steam::completeJoin(1, 900); SteamAPI_RunCallbacks();
    check(test.messages(132, 1).size() == 1, "valid explicit join failed");
    fake_steam::friendship = false; test.adapter->poll();
    check(fake_steam::memberships.empty() && test.messages(136, 0).size() == 1, "guest stayed connected after friendship was removed");
}

static void close_during_join_drains_late_sdk_success() {
    Harness test;
    test.offer(900); test.idCommand(4, 1, 900); test.command(6, 2);
    fake_steam::completeJoin(1, 900); SteamAPI_RunCallbacks();
    check(test.messages(132, 1).empty() && fake_steam::memberships.empty(), "cancelled production join revived membership");
    test.idCommand(4, 3, 900);
    check(test.messages(255, 3).size() == 1 && fake_steam::joins == 1, "cancelled invitation could be reused");
}

static void host_revokes_a_former_friend_without_waiting_for_traffic() {
    Harness test;
    test.command(2, 1, Bytes(32, 7)); fake_steam::completeCreate(1, 900); SteamAPI_RunCallbacks();
    test.idCommand(3, 2, fake_steam::Friend); test.adapter->poll();
    check(test.messages(134, 2).size() == 1, "valid host invitation failed");
    fake_steam::friendship = false; test.adapter->poll();
    check(test.messages(136, 0).size() == 1, "host retained an active former friend");
}

static void relay_availability_is_asynchronous_bounded_and_separate() {
    Harness test;
    check(fake_steam::relayInitializationCalls == 1, "relay preparation was not initiated");
    test.adapter->poll();
    auto rows = test.messages(141, 0);
    check(rows.size() == 1 && rows.back().back() == 0, "unknown relay state was invented as ready");
    for (unsigned i = 0; i < 100; ++i) test.adapter->poll();
    check(fake_steam::relayPolls == 1, "relay status was polled without a bound");
    for (auto state : {k_ESteamNetworkingAvailability_Attempting, k_ESteamNetworkingAvailability_Current,
                       k_ESteamNetworkingAvailability_Failed}) {
        current += std::chrono::seconds(1); fake_steam::relay = state; test.adapter->poll();
    }
    rows = test.messages(141, 0);
    check(rows.size() == 4 && rows[1].back() == 1 && rows[2].back() == 2 && rows[3].back() == 3,
        "SDK availability was not mapped into the bounded relay status");
    check(fake_steam::joins == 0 && fake_steam::creates == 0, "relay availability implied peer connectivity");
}

int main() {
    try {
        compile_identity_context_and_handshake();
        notifications_are_filtered_and_never_auto_join();
        stale_dismissed_closed_and_unfriended_offers_do_not_join();
        join_result_rechecks_namespace_owner_and_membership();
        valid_join_closes_when_current_friendship_is_lost();
        close_during_join_drains_late_sdk_success();
        host_revokes_a_former_friend_without_waiting_for_traffic();
        relay_availability_is_asynchronous_bounded_and_separate();
        std::cout << "{\"scope\":\"SDK-free production adapter contracts\",\"scenarios\":8,\"steamTwoClientAcceptance\":\"NOT_RUN\"}\n";
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n'; return 1;
    }
    return 0;
}
