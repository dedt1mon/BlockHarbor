// Hand-written behavioral doubles for the adapter lifecycle tests. This is not
// a Valve SDK header and does not implement or exercise any Steam service.
#pragma once
#include <cstdint>
#include <functional>
#include <map>
#include <set>
#include <string>
#include <utility>
#include <vector>

using uint64 = unsigned long long;
using uint32 = std::uint32_t;
using SteamAPICall_t = uint64;
constexpr SteamAPICall_t k_uAPICallInvalid = 0;
enum EResult { k_EResultOK = 1, k_EResultFail = 2, k_EResultLimitExceeded = 25 };
constexpr int k_ELobbyTypePrivate = 0, k_EFriendFlagImmediate = 4;
constexpr int k_EFriendRelationshipFriend = 3, k_EChatRoomEnterResponseSuccess = 1;
constexpr int k_nSteamNetworkingSend_Reliable = 8, k_nSteamNetworkingSend_ReliableNoNagle = 9;

class CSteamID {
    uint64 value_ = 0;
public:
    CSteamID() = default;
    explicit CSteamID(uint64 value) : value_(value) {}
    uint64 ConvertToUint64() const { return value_; }
    bool IsValid() const { return value_ != 0; }
    bool BIndividualAccount() const { return value_ != 0; }
    void Clear() { value_ = 0; }
    bool operator==(CSteamID other) const { return value_ == other.value_; }
    bool operator!=(CSteamID other) const { return !(*this == other); }
};
struct SteamNetworkingIdentity {
    CSteamID peer;
    void Clear() { peer.Clear(); }
    void SetSteamID(CSteamID value) { peer = value; }
    CSteamID GetSteamID() const { return peer; }
};
struct LobbyCreated_t { EResult m_eResult; uint64 m_ulSteamIDLobby; };
struct LobbyEnter_t { uint64 m_ulSteamIDLobby; int m_EChatRoomEnterResponse; };
struct GameLobbyJoinRequested_t { CSteamID m_steamIDFriend, m_steamIDLobby; };
struct SteamNetworkingMessagesSessionRequest_t { SteamNetworkingIdentity m_identityRemote; };
struct SteamNetConnectionInfo_t { SteamNetworkingIdentity m_identityRemote; };
struct SteamNetworkingMessagesSessionFailed_t { SteamNetConnectionInfo_t m_info; };
struct SteamNetworkingMessage_t {
    SteamNetworkingIdentity m_identityPeer;
    int m_cbSize = 0;
    void* m_pData = nullptr;
    void Release() {}
};

namespace fake_steam {
inline constexpr uint64 Self = 101, Friend = 202;
inline std::map<SteamAPICall_t, std::function<void(void*, bool)>> results;
inline std::vector<std::function<void()>> callbacks;
inline std::vector<uint64> left;
inline std::set<uint64> memberships;
inline std::map<uint64, uint64> owners;
inline std::map<std::pair<uint64, std::string>, std::string> metadata;
inline SteamAPICall_t nextCall = 1;
inline unsigned creates = 0, joins = 0;
inline bool rejectNext = false;
template<class P> inline std::function<void(P*)> notification;

inline void reset() {
    results.clear(); callbacks.clear(); left.clear(); memberships.clear();
    owners.clear(); metadata.clear(); nextCall = 1; creates = joins = 0;
    rejectNext = false;
}
inline SteamAPICall_t issue() {
    if (rejectNext) { rejectNext = false; return k_uAPICallInvalid; }
    return nextCall++;
}
template<class P> void deliver(SteamAPICall_t call, P value, bool failed) {
    const auto found = results.find(call);
    if (found == results.end()) return;
    auto callback = found->second;
    results.erase(found);
    callback(&value, failed);
}
inline void completeCreate(SteamAPICall_t call, uint64 lobby, bool success = true, bool failed = false) {
    callbacks.push_back([=] {
        // The service-side operation completes independently of whether its
        // CCallResult was cancelled. This is the behavior under regression.
        if (success && !failed) { memberships.insert(lobby); owners[lobby] = Self; }
        deliver(call, LobbyCreated_t{success ? k_EResultOK : k_EResultFail, lobby}, failed);
    });
}
inline void completeJoin(SteamAPICall_t call, uint64 lobby, bool success = true, bool failed = false) {
    callbacks.push_back([=] {
        if (success && !failed) { memberships.insert(lobby); owners[lobby] = Friend; }
        deliver(call, LobbyEnter_t{lobby, success ? k_EChatRoomEnterResponseSuccess : 2}, failed);
    });
}
inline void invite(uint64 lobby) {
    metadata[{lobby, "protocol"}] = "blockharbor-bridge-dev-v1";
    metadata[{lobby, "nonce"}] = std::string(64, '1');
    GameLobbyJoinRequested_t event{CSteamID(Friend), CSteamID(lobby)};
    notification<GameLobbyJoinRequested_t>(&event);
}
}

template<class T, class P> class CCallResult {
    SteamAPICall_t call_ = 0;
public:
    ~CCallResult() { Cancel(); }
    void Cancel() {
        fake_steam::results.erase(call_);
        call_ = 0;
    }
    void Set(SteamAPICall_t call, T* target, void (T::*method)(P*, bool)) {
        Cancel();
        call_ = call;
        if (call) fake_steam::results[call] = [this, target, method](void* value, bool failed) {
            call_ = 0;
            (target->*method)(static_cast<P*>(value), failed);
        };
    }
};
template<class T, class P> class CCallback {
public:
    CCallback(T* target, void (T::*method)(P*)) {
        fake_steam::notification<P> = [target, method](P* value) { (target->*method)(value); };
    }
    ~CCallback() { fake_steam::notification<P> = {}; }
};

struct FakeUser {
    CSteamID GetSteamID() { return CSteamID(fake_steam::Self); }
    bool BLoggedOn() { return true; }
};
struct FakeFriends {
    int GetFriendRelationship(CSteamID) { return k_EFriendRelationshipFriend; }
    int GetFriendCount(int) { return 1; }
    CSteamID GetFriendByIndex(int, int) { return CSteamID(fake_steam::Friend); }
    const char* GetFriendPersonaName(CSteamID) { return "Fixture friend"; }
};
struct FakeMatchmaking {
    int GetNumLobbyMembers(CSteamID lobby) { return fake_steam::memberships.count(lobby.ConvertToUint64()) ? 2 : 0; }
    CSteamID GetLobbyMemberByIndex(CSteamID, int index) {
        return CSteamID(index == 0 ? fake_steam::Self : fake_steam::Friend);
    }
    CSteamID GetLobbyOwner(CSteamID lobby) { return CSteamID(fake_steam::owners[lobby.ConvertToUint64()]); }
    SteamAPICall_t CreateLobby(int, int) { ++fake_steam::creates; return fake_steam::issue(); }
    SteamAPICall_t JoinLobby(CSteamID) { ++fake_steam::joins; return fake_steam::issue(); }
    void LeaveLobby(CSteamID lobby) {
        fake_steam::left.push_back(lobby.ConvertToUint64());
        fake_steam::memberships.erase(lobby.ConvertToUint64());
    }
    bool SetLobbyData(CSteamID lobby, const char* key, const char* value) {
        fake_steam::metadata[{lobby.ConvertToUint64(), key}] = value;
        return true;
    }
    const char* GetLobbyData(CSteamID lobby, const char* key) {
        return fake_steam::metadata[{lobby.ConvertToUint64(), key}].c_str();
    }
    bool InviteUserToLobby(CSteamID, CSteamID) { return true; }
};
struct FakeMessages {
    bool CloseSessionWithUser(SteamNetworkingIdentity) { return true; }
    bool AcceptSessionWithUser(SteamNetworkingIdentity) { return true; }
    EResult SendMessageToUser(SteamNetworkingIdentity, const void*, uint32, int, int) { return k_EResultOK; }
    int ReceiveMessagesOnChannel(int, SteamNetworkingMessage_t**, int) { return 0; }
};
struct FakeUtils { uint32 GetAppID() { return 480; } };
inline FakeUser* SteamUser() { static FakeUser value; return &value; }
inline FakeFriends* SteamFriends() { static FakeFriends value; return &value; }
inline FakeMatchmaking* SteamMatchmaking() { static FakeMatchmaking value; return &value; }
inline FakeMessages* SteamNetworkingMessages() { static FakeMessages value; return &value; }
inline FakeUtils* SteamUtils() { static FakeUtils value; return &value; }
inline bool SteamAPI_Init() { return true; }
inline void SteamAPI_Shutdown() { fake_steam::memberships.clear(); }
inline void SteamAPI_RunCallbacks() {
    auto pending = std::move(fake_steam::callbacks);
    fake_steam::callbacks.clear();
    for (const auto& callback : pending) callback();
}
