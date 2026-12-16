// Controlled SDK surface for actual-source contract tests. This is not Valve's
// SDK and never connects to Steam or supplies live identity evidence.
#pragma once
#include <algorithm>
#include <cstdint>
#include <deque>
#include <functional>
#include <map>
#include <stdexcept>
#include <string>
#include <type_traits>
#include <utility>
#include <vector>

using uint64 = std::uint64_t;
using uint32 = std::uint32_t;

class CSteamID {
    uint64 value_ = 0;
public:
    CSteamID() = default;
    explicit CSteamID(uint64 value) : value_(value) {}
    bool IsValid() const { return value_ != 0; }
    bool BIndividualAccount() const { return ((value_ >> 52) & 15) == 1; }
    uint64 ConvertToUint64() const { return value_; }
    bool operator==(CSteamID other) const { return value_ == other.value_; }
    bool operator!=(CSteamID other) const { return !(*this == other); }
};

struct SteamNetworkingIdentity {
    CSteamID value;
    void Clear() { value = CSteamID(); }
    void SetSteamID(CSteamID id) { value = id; }
    CSteamID GetSteamID() const { return value; }
};
enum ESteamNetworkingConnectionState {
    k_ESteamNetworkingConnectionState_None = 0,
    k_ESteamNetworkingConnectionState_Connecting = 1,
    k_ESteamNetworkingConnectionState_FindingRoute = 2,
    k_ESteamNetworkingConnectionState_Connected = 3,
    k_ESteamNetworkingConnectionState_ClosedByPeer = 4,
    k_ESteamNetworkingConnectionState_ProblemDetectedLocally = 5,
};
struct SteamNetConnectionInfo_t {
    SteamNetworkingIdentity m_identityRemote;
    ESteamNetworkingConnectionState m_eState = k_ESteamNetworkingConnectionState_None;
};
struct SteamNetConnectionRealTimeStatus_t {};
struct SteamNetworkingMessagesSessionRequest_t { SteamNetworkingIdentity m_identityRemote; };
struct SteamNetworkingMessagesSessionFailed_t {
    SteamNetConnectionInfo_t m_info;
};
struct GameOverlayActivated_t {
    std::uint8_t m_bActive = 0;
    bool m_bUserInitiated = false;
    uint32 m_nAppID = 480;
    uint32 m_dwOverlayPID = 0;
};
struct GameRichPresenceJoinRequested_t {
    CSteamID m_steamIDFriend;
    char m_rgchConnect[256]{};
};
enum EFriendRelationship { k_EFriendRelationshipNone, k_EFriendRelationshipFriend };
enum EPersonaState { k_EPersonaStateOffline, k_EPersonaStateOnline };
enum EResult { k_EResultOK = 1, k_EResultFail = 2, k_EResultLimitExceeded = 25 };
constexpr int k_EFriendFlagImmediate = 4;
constexpr int k_nSteamNetworkingSend_ReliableNoNagle = 9;
struct FriendGameInfo_t { struct { uint32 value = 0; uint32 AppID() const { return value; } } m_gameID; };

namespace controlled_sdk {
inline std::size_t releases = 0;
inline std::function<void(SteamNetworkingMessagesSessionRequest_t*)> request;
inline std::function<void(SteamNetworkingMessagesSessionFailed_t*)> failure;
inline void* requestOwner = nullptr;
inline void* failureOwner = nullptr;
inline std::function<void(GameOverlayActivated_t*)> overlayEvent;
inline std::function<void(GameRichPresenceJoinRequested_t*)> joinEvent;
inline void* overlayOwner = nullptr;
inline void* joinOwner = nullptr;
inline bool overlay = false, inviteOK = true, canInit = true, hasClient = false;
inline unsigned inits = 0, shutdowns = 0, pumps = 0;
inline std::deque<GameOverlayActivated_t> activations;
inline std::vector<std::string> dialogs;
inline std::vector<std::pair<uint64, std::string>> invitations;
}

struct SteamNetworkingMessage_t {
    SteamNetworkingIdentity m_identityPeer;
    int m_cbSize = 0;
    void* m_pData = nullptr;
    std::vector<std::uint8_t> bytes;
    explicit SteamNetworkingMessage_t(CSteamID peer, std::vector<std::uint8_t> raw) : bytes(std::move(raw)) {
        m_identityPeer.SetSteamID(peer);
        m_cbSize = static_cast<int>(bytes.size());
        m_pData = bytes.data();
    }
    void Release() { ++controlled_sdk::releases; delete this; }
};

template<typename Owner, typename Event> class CCallback {
public:
    CCallback(Owner* owner, void (Owner::*method)(Event*)) {
        if constexpr (std::is_same_v<Event, SteamNetworkingMessagesSessionRequest_t>) {
            controlled_sdk::requestOwner = this;
            controlled_sdk::request = [owner, method](Event* event) { (owner->*method)(event); };
        } else if constexpr (std::is_same_v<Event, GameOverlayActivated_t>) {
            controlled_sdk::overlayOwner = this;
            controlled_sdk::overlayEvent = [owner, method](Event* event) { (owner->*method)(event); };
        } else if constexpr (std::is_same_v<Event, GameRichPresenceJoinRequested_t>) {
            controlled_sdk::joinOwner = this;
            controlled_sdk::joinEvent = [owner, method](Event* event) { (owner->*method)(event); };
        } else {
            controlled_sdk::failureOwner = this;
            controlled_sdk::failure = [owner, method](Event* event) { (owner->*method)(event); };
        }
    }
    ~CCallback() {
        if constexpr (std::is_same_v<Event, SteamNetworkingMessagesSessionRequest_t>) {
            if (controlled_sdk::requestOwner == this) { controlled_sdk::request = {}; controlled_sdk::requestOwner = nullptr; }
        } else if constexpr (std::is_same_v<Event, GameOverlayActivated_t>) {
            if (controlled_sdk::overlayOwner == this) { controlled_sdk::overlayEvent = {}; controlled_sdk::overlayOwner = nullptr; }
        } else if constexpr (std::is_same_v<Event, GameRichPresenceJoinRequested_t>) {
            if (controlled_sdk::joinOwner == this) { controlled_sdk::joinEvent = {}; controlled_sdk::joinOwner = nullptr; }
        } else {
            if (controlled_sdk::failureOwner == this) { controlled_sdk::failure = {}; controlled_sdk::failureOwner = nullptr; }
        }
    }
};

namespace controlled_sdk {
constexpr uint64 Self = 76561198000000001ULL;
struct Friend {
    CSteamID id;
    EFriendRelationship relationship = k_EFriendRelationshipFriend;
    EPersonaState state = k_EPersonaStateOnline;
    uint32 app = 480;
    std::string name = "Fixture friend";
};
struct Sent { CSteamID peer; std::vector<std::uint8_t> bytes; EResult result; };
inline uint64 self = Self;
inline bool loggedOn = true;
inline uint32 app = 480;
inline std::vector<Friend> friends;
inline std::vector<Sent> sent;
inline std::vector<uint64> accepted;
inline std::vector<uint64> closed;
inline std::deque<SteamNetworkingMessage_t*> incoming;
inline std::map<uint64, EResult> results;
inline std::map<uint64, ESteamNetworkingConnectionState> sessions;
inline std::size_t examined = 0;
inline std::function<void()> afterSend;

inline Friend* find(CSteamID peer) {
    for (auto& value : friends) if (value.id == peer) return &value;
    return nullptr;
}
inline void clearIncoming() {
    while (!incoming.empty()) { incoming.front()->Release(); incoming.pop_front(); }
}
inline void reset() {
    clearIncoming();
    self = Self; loggedOn = true; app = 480; friends.clear(); sent.clear();
    overlay = hasClient = false; canInit = inviteOK = true; inits = shutdowns = pumps = 0;
    activations.clear();
    dialogs.clear(); invitations.clear();
    accepted.clear(); closed.clear(); results.clear(); sessions.clear(); examined = 0; releases = 0; afterSend = {};
}
inline void deliver(CSteamID peer, const std::vector<std::uint8_t>& raw) {
    sessions[peer.ConvertToUint64()] = k_ESteamNetworkingConnectionState_Connected;
    incoming.push_back(new SteamNetworkingMessage_t(peer, raw));
}
inline void sessionRequest(CSteamID peer) {
    SteamNetworkingMessagesSessionRequest_t value;
    value.m_identityRemote.SetSteamID(peer);
    if (request) request(&value);
}
}

inline int SteamAPI_GetHSteamPipe() { return controlled_sdk::hasClient ? 1 : 0; }
inline bool SteamAPI_Init() {
    ++controlled_sdk::inits;
    controlled_sdk::hasClient = controlled_sdk::canInit;
    return controlled_sdk::hasClient;
}
inline void SteamAPI_RunCallbacks() {
    using namespace controlled_sdk;
    ++pumps;
    while (!activations.empty()) {
        if (overlayEvent) overlayEvent(&activations.front());
        activations.pop_front();
    }
}
inline void SteamAPI_Shutdown() {
    using namespace controlled_sdk;
    if (!hasClient || overlayOwner) throw std::runtime_error("shutdown-before-callback-release");
    ++shutdowns;
    hasClient = false;
}
class ControlledUser {
public:
    bool BLoggedOn() const { return controlled_sdk::loggedOn; }
    CSteamID GetSteamID() const { return CSteamID(controlled_sdk::self); }
};
class ControlledUtils {
public:
    bool IsOverlayEnabled() const { return controlled_sdk::overlay; }
    uint32 GetAppID() const { return controlled_sdk::app; }
};
class ControlledFriends {
public:
    void ActivateGameOverlayInviteDialogConnectString(const char* connect) {
        controlled_sdk::dialogs.emplace_back(connect);
    }
    bool InviteUserToGame(CSteamID id, const char* connect) {
        controlled_sdk::invitations.emplace_back(id.ConvertToUint64(), connect);
        return controlled_sdk::inviteOK;
    }
    int GetFriendCount(int) const { return static_cast<int>(controlled_sdk::friends.size()); }
    CSteamID GetFriendByIndex(int index, int) const {
        ++controlled_sdk::examined;
        if (index < 0 || static_cast<std::size_t>(index) >= controlled_sdk::friends.size()) throw std::runtime_error("friend-index");
        return controlled_sdk::friends[static_cast<std::size_t>(index)].id;
    }
    EFriendRelationship GetFriendRelationship(CSteamID peer) const {
        auto* value = controlled_sdk::find(peer);
        return value ? value->relationship : k_EFriendRelationshipNone;
    }
    EPersonaState GetFriendPersonaState(CSteamID peer) const {
        auto* value = controlled_sdk::find(peer);
        return value ? value->state : k_EPersonaStateOffline;
    }
    bool GetFriendGamePlayed(CSteamID peer, FriendGameInfo_t* game) const {
        auto* value = controlled_sdk::find(peer);
        if (!value) return false;
        game->m_gameID.value = value->app;
        return true;
    }
    const char* GetFriendPersonaName(CSteamID peer) const {
        auto* value = controlled_sdk::find(peer);
        return value ? value->name.c_str() : "";
    }
};
class ControlledMessages {
public:
    EResult SendMessageToUser(const SteamNetworkingIdentity& peer, const void* data, uint32 size, int flags, int channel) {
        if (flags != k_nSteamNetworkingSend_ReliableNoNagle || channel != 37382) throw std::runtime_error("wrong-sdk-route");
        const auto id = peer.GetSteamID().ConvertToUint64();
        const auto result = controlled_sdk::results.count(id) ? controlled_sdk::results.at(id) : k_EResultOK;
        if (result == k_EResultOK)
            controlled_sdk::sessions.emplace(id, k_ESteamNetworkingConnectionState_Connecting);
        const auto* bytes = static_cast<const std::uint8_t*>(data);
        controlled_sdk::sent.push_back({peer.GetSteamID(), {bytes, bytes + size}, result});
        if (controlled_sdk::afterSend) controlled_sdk::afterSend();
        return result;
    }
    bool CloseSessionWithUser(const SteamNetworkingIdentity& peer) {
        controlled_sdk::sessions.erase(peer.GetSteamID().ConvertToUint64());
        controlled_sdk::closed.push_back(peer.GetSteamID().ConvertToUint64()); return true;
    }
    bool AcceptSessionWithUser(const SteamNetworkingIdentity& peer) {
        controlled_sdk::sessions.emplace(peer.GetSteamID().ConvertToUint64(), k_ESteamNetworkingConnectionState_Connecting);
        controlled_sdk::accepted.push_back(peer.GetSteamID().ConvertToUint64()); return true;
    }
    ESteamNetworkingConnectionState GetSessionConnectionInfo(const SteamNetworkingIdentity& peer,
            SteamNetConnectionInfo_t* information, SteamNetConnectionRealTimeStatus_t*) {
        const auto found = controlled_sdk::sessions.find(peer.GetSteamID().ConvertToUint64());
        const auto state = found == controlled_sdk::sessions.end()
            ? k_ESteamNetworkingConnectionState_None : found->second;
        if (information) { information->m_identityRemote = peer; information->m_eState = state; }
        return state;
    }
    int ReceiveMessagesOnChannel(int channel, SteamNetworkingMessage_t** output, int maximum) {
        if (channel != 37382 || maximum != 32) throw std::runtime_error("wrong-sdk-receive");
        int count = 0;
        while (!controlled_sdk::incoming.empty() && count < maximum) {
            output[count++] = controlled_sdk::incoming.front(); controlled_sdk::incoming.pop_front();
        }
        return count;
    }
};
inline ControlledUser* SteamUser() { static ControlledUser value; return &value; }
inline ControlledUtils* SteamUtils() { static ControlledUtils value; return &value; }
inline ControlledFriends* SteamFriends() { static ControlledFriends value; return &value; }
inline ControlledMessages* SteamNetworkingMessages() { static ControlledMessages value; return &value; }
