// Exercise the actual adapter with delayed SDK test doubles, including the
// service-side success after cancellation. No Steam SDK or client is used.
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
        fake_steam::reset(); current = Clock::now();
        adapter = std::make_unique<Adapter>(&now);
    }
    ~Harness() { adapter.reset(); std::cout.rdbuf(original); }
    bool command(std::uint8_t kind, std::uint32_t request, const Bytes& body = {}) {
        auto data = bh::envelope(kind, request, body);
        data.erase(data.begin(), data.begin() + 4);
        return adapter->command(data);
    }
    void create(std::uint32_t request) { command(2, request, Bytes(32, 7)); }
    void join(std::uint32_t request, uint64 lobby) {
        Bytes body; bh::append(body, lobby, 8); command(4, request, body);
    }
    unsigned count(std::uint8_t kind, std::uint32_t request) {
        const auto raw = output.str(); bh::InputFrames frames;
        frames.append(reinterpret_cast<const std::uint8_t*>(raw.data()), raw.size());
        Bytes data; unsigned found = 0;
        while (frames.next(data))
            if (data[0] == kind && bh::number(data, 1, 4) == request) ++found;
        return found;
    }
    void busy(std::uint32_t request) { check(count(255, request) == 1, "pending room was not rejected"); }
};

static void cancelled_create_is_drained() {
    Harness test;
    test.create(1);
    fake_steam::completeCreate(1, 900); // Success is queued, not delivered yet.
    test.command(6, 2);
    check(fake_steam::results.size() == 1, "close unregistered the outstanding create callback");
    test.create(3); test.busy(3);
    fake_steam::invite(901); test.join(4, 901); test.busy(4);
    check(fake_steam::creates == 1 && fake_steam::joins == 0, "busy request reached Steam");
    SteamAPI_RunCallbacks();
    check(fake_steam::left == std::vector<uint64>{900}, "cancelled create did not leave the late lobby");
    check(fake_steam::memberships.empty(), "cancelled create leaked membership");
    check(test.count(130, 1) == 0 && test.count(255, 1) == 0, "cancelled create emitted a late result");
    test.create(5); fake_steam::completeCreate(2, 902); SteamAPI_RunCallbacks();
    check(test.count(130, 5) == 1 && fake_steam::memberships.count(902) == 1, "new create failed after drain");
    test.command(6, 6);
    check(fake_steam::memberships.empty(), "normal close did not leave the new room");
}

static void cancelled_join_is_drained() {
    Harness test;
    fake_steam::invite(900); test.join(1, 900);
    test.command(6, 2);
    check(fake_steam::results.size() == 1, "close unregistered the outstanding join callback");
    test.join(3, 900); test.busy(3); test.create(4); test.busy(4);
    check(fake_steam::joins == 1 && fake_steam::creates == 0, "busy request replaced a join");
    fake_steam::completeJoin(1, 900); SteamAPI_RunCallbacks();
    check(fake_steam::left == std::vector<uint64>{900}, "cancelled join did not leave the late lobby");
    check(test.count(132, 1) == 0, "cancelled join opened a listener");
    test.join(5, 900); fake_steam::completeJoin(2, 900); SteamAPI_RunCallbacks();
    check(test.count(132, 5) == 1, "new join failed after drain");
    test.command(6, 6);
    check(fake_steam::memberships.empty(), "joined room was not left on close");
}

static void cancelled_failures_are_silent() {
    for (bool create : {false, true}) for (bool transportFailure : {false, true}) {
        Harness test;
        if (create) test.create(1);
        else { fake_steam::invite(900); test.join(1, 900); }
        test.command(6, 2);
        if (create) fake_steam::completeCreate(1, 900, false, transportFailure);
        else fake_steam::completeJoin(1, 900, false, transportFailure);
        SteamAPI_RunCallbacks();
        check(fake_steam::left.empty(), "failed operation left an unknown lobby");
        check(test.count(255, 1) == 0, "cancelled failure affected the new UI state");
        test.create(3); check(fake_steam::results.size() == 1, "failed operation did not drain");
    }
}

static void normal_failures_report_the_request() {
    for (bool create : {false, true}) {
        Harness test;
        if (create) test.create(1);
        else { fake_steam::invite(900); test.join(1, 900); }
        if (create) fake_steam::completeCreate(1, 900, false);
        else fake_steam::completeJoin(1, 900, false);
        SteamAPI_RunCallbacks();
        check(test.count(255, 1) == 1, "normal failure lost its error response");
        check(fake_steam::left.empty(), "normal failure left an unknown lobby");
        test.create(2); check(fake_steam::results.size() == 1, "normal failure did not drain");
    }
}

static void cancellation_cannot_extend_the_deadline() {
    Harness test;
    test.create(1);
    current += std::chrono::seconds(14);
    test.command(6, 2); test.command(6, 3); test.adapter->poll();
    current += std::chrono::seconds(1);
    bool stopped = false;
    try { test.adapter->poll(); } catch (const std::runtime_error&) { stopped = true; }
    check(stopped, "cancelled operation waited without a bound");
    check(fake_steam::results.size() == 1, "deadline test lost the cleanup callback");
}

static void success_at_deadline_is_left_before_failure() {
    for (bool create : {false, true}) for (bool cancel : {false, true}) {
        Harness test;
        if (create) test.create(1);
        else { fake_steam::invite(900); test.join(1, 900); }
        if (cancel) test.command(6, 2);
        current += std::chrono::seconds(15);
        if (create) fake_steam::completeCreate(1, 900);
        else fake_steam::completeJoin(1, 900);
        // SDK dispatch must return normally; expected timeout handling belongs
        // to our own loop, after the foreign callback stack has unwound.
        SteamAPI_RunCallbacks();
        bool stopped = false;
        try { test.adapter->poll(); } catch (const std::runtime_error&) { stopped = true; }
        check(stopped, "result beyond the deadline revived the room");
        check(fake_steam::left == std::vector<uint64>{900}, "expired success was not left");
        check(fake_steam::memberships.empty(), "expired result leaked membership");
        check(test.count(130, 1) == 0 && test.count(132, 1) == 0, "expired result was reported as ready");
    }
}

static void invalid_calls_fail_without_pending_state() {
    for (bool create : {false, true}) {
        Harness test;
        fake_steam::rejectNext = true;
        if (create) test.create(1);
        else { fake_steam::invite(900); test.join(1, 900); }
        check(test.count(255, 1) == 1 && fake_steam::results.empty(), "invalid call left pending state");
        test.create(2); fake_steam::completeCreate(1, 900); SteamAPI_RunCallbacks();
        check(test.count(130, 2) == 1, "invalid call blocked the next request");
        test.command(6, 3);
    }
}

int main() {
    try {
        cancelled_create_is_drained();
        cancelled_join_is_drained();
        cancelled_failures_are_silent();
        normal_failures_report_the_request();
        cancellation_cannot_extend_the_deadline();
        success_at_deadline_is_left_before_failure();
        invalid_calls_fail_without_pending_state();
        std::cout << "{\"scenarios\":7,\"scope\":\"SDK-free actual adapter with delayed call results\"}\n";
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
