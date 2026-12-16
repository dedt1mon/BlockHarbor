// Loaded by the launcher Java agent before Minecraft creates its graphics
// device. Steam draws in that device. Room transport stays in the helper.
#include "wire.hpp"
#include <steam/steam_api.h>
#ifndef BH_STEAM_ROOM_CONTRACT
#include <steam/steam_api_flat.h>
#endif
#include <chrono>
#include <cstdio>
#include <mutex>
#include <new>

namespace bh_overlay {
using Clock = std::chrono::steady_clock;
constexpr auto Grace = std::chrono::milliseconds(1500);
#ifdef BH_STEAM_ROOM_CONTRACT
static Clock::time_point (*now)() = Clock::now;
#else
static Clock::time_point now() { return Clock::now(); }
#endif

static bool correctApp() {
    return SteamUtils() && SteamUtils()->GetAppID() == bhroom::AppId && SteamFriends() && SteamUser();
}

static bool enabled() {
#ifdef BH_STEAM_ROOM_CONTRACT
    return SteamUtils()->IsOverlayEnabled();
#else
    return SteamAPI_ISteamUtils_IsOverlayEnabled(SteamUtils());
#endif
}

class Overlay {
    enum class State { Idle, Warming, Requested, Active };
    State state_ = State::Idle;
    Clock::time_point deadline_{};
    char connect_[sizeof(bhroom::InvitePrefix) + 11]{};
    CCallback<Overlay, GameOverlayActivated_t> changed_;

    void changed(GameOverlayActivated_t* event) {
        if (!event || event->m_nAppID != bhroom::AppId) return;
        if (event->m_bActive && state_ == State::Requested) state_ = State::Active;
        if (!event->m_bActive && state_ == State::Active) state_ = State::Idle;
    }

    int unavailable() {
        state_ = State::Idle;
        return -1;
    }

public:
    Overlay() : changed_(this, &Overlay::changed) {}

    int step(int major, int minor, int patch) {
        // World / lease lost. Drop a queued request before the SDK can
        // become ready. Already visible Steam UI belongs to the user.
        const bool cancel = major == 0 && minor == 0 && patch == -1;
        if (cancel && state_ != State::Active) state_ = State::Idle;
        // Drain old events before issuing a request. A successful void SDK
        // call does not establish visibility, only the callback does.
        SteamAPI_RunCallbacks();
        if (cancel) return 0;
        if (major || minor || patch) {
            if (major < 1 || major > 999 || minor < 0 || minor > 999 || patch < -1 || patch > 999) return -1;
            if (state_ == State::Idle) {
                if (patch == -1)
                    std::snprintf(connect_, sizeof(connect_), "%s%d.%d", bhroom::InvitePrefix, major, minor);
                else
                    std::snprintf(connect_, sizeof(connect_), "%s%d.%d.%d", bhroom::InvitePrefix, major, minor, patch);
                state_ = State::Warming;
                deadline_ = now() + Grace;
            }
        }
        if (state_ == State::Idle) return 0;
        if (!correctApp() || !SteamUser()->BLoggedOn()) return unavailable();
        if (state_ == State::Active) return enabled() ? 2 : unavailable();
        if (now() >= deadline_) return unavailable();
        if (state_ == State::Warming && enabled()) {
            state_ = State::Requested;
            deadline_ = now() + Grace;
#ifdef BH_STEAM_ROOM_CONTRACT
            SteamFriends()->ActivateGameOverlayInviteDialogConnectString(connect_);
#else
            SteamAPI_ISteamFriends_ActivateGameOverlayInviteDialogConnectString(SteamFriends(), connect_);
#endif
        }
        return 1;
    }
};

// The shutdown hook can race a final game tick. Never register a static
// callback or call Steamworks during DLL startup / loader teardown.
static std::mutex gate;
static Overlay* owner = nullptr;
}

// Fixed JNI primitive ABI for the x64 target. Neither JNIEnv nor jclass is
// accessed or retained, all callbacks stay native on the game thread.
#ifdef _WIN32
#define BH_JNI extern "C" __declspec(dllexport)
#else
#define BH_JNI extern "C"
#endif

BH_JNI std::uint8_t Java_blockharbor_lan_GameOverlay_init(void*, void*) noexcept {
    using namespace bh_overlay;
    std::lock_guard<std::mutex> guard(gate);
    if (owner) return 1;
    // Leave a Steam client already owned by another component untouched.
    if (SteamAPI_GetHSteamPipe() || !SteamAPI_Init()) return 0;
    if (correctApp()) owner = new (std::nothrow) Overlay;
    if (!owner) SteamAPI_Shutdown();
    return owner ? 1 : 0;
}

BH_JNI std::int32_t Java_blockharbor_lan_GameOverlay_step(
        void*, void*, std::int32_t major, std::int32_t minor, std::int32_t patch) noexcept {
    using namespace bh_overlay;
    std::lock_guard<std::mutex> guard(gate);
    return owner ? owner->step(major, minor, patch) : -1;
}

BH_JNI void Java_blockharbor_lan_GameOverlay_shutdown(void*, void*) noexcept {
    using namespace bh_overlay;
    std::lock_guard<std::mutex> guard(gate);
    if (!owner) return;
    delete owner;  // unregister while Steam is still initialized
    owner = nullptr;
    SteamAPI_Shutdown();
}
