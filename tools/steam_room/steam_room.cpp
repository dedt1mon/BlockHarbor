// Steam-authenticated carrier. An invitation can only be sent through Steam
// after a local selection. Accepting one never grants access to a game socket.
#if defined(_WIN32) && !defined(NOMINMAX)
#define NOMINMAX
#endif
#include "wire.hpp"
#include <steam/steam_api.h>
#if defined(_WIN32) && !defined(BH_STEAM_ROOM_CONTRACT)
#include <steam/steam_api_flat.h>
#endif
#include <algorithm>
#include <chrono>
#include <cstring>
#include <deque>
#include <functional>
#include <iostream>
#include <limits>
#include <map>
#include <set>
#include <thread>
#ifdef _WIN32
#include <windows.h>
#include <bcrypt.h>
#include <fcntl.h>
#include <io.h>
#else
#include <cerrno>
#include <csignal>
#include <dlfcn.h>
#include <fcntl.h>
#include <sys/random.h>
#include <unistd.h>
#endif

using bhroom::Bytes;
using bhroom::Nonce;
using Clock = std::chrono::steady_clock;
using Emit = std::function<void(std::uint8_t, std::uint32_t, const Bytes&)>;

static Nonce secureNonce() {
    Nonce result{};
#ifdef _WIN32
    if (BCryptGenRandom(nullptr, result.data(), static_cast<ULONG>(result.size()), BCRYPT_USE_SYSTEM_PREFERRED_RNG) != 0)
        throw std::runtime_error("random-failed");
#else
    std::size_t offset = 0;
    while (offset < result.size()) {
        auto count = getrandom(result.data() + offset, result.size() - offset, 0);
        if (count < 0 && errno == EINTR) continue;
        if (count <= 0) throw std::runtime_error("random-failed");
        offset += static_cast<std::size_t>(count);
    }
#endif
    if (bhroom::empty(result)) throw std::runtime_error("random-failed");
    return result;
}

static CSteamID steamId(std::uint64_t value) {
    CSteamID result(static_cast<uint64>(value));
    if (!result.IsValid() || !result.BIndividualAccount()) throw std::runtime_error("invalid-peer");
    return result;
}

// Steam's Windows client uses the MSVC virtual-call ABI. For CSteamID
// return values that ABI expects a hidden result pointer, whereas MinGW
// expects an integer in RAX. Cross the DLL boundary as uint64 instead.
static CSteamID localId() {
#if defined(_WIN32) && !defined(BH_STEAM_ROOM_CONTRACT)
    return CSteamID(SteamAPI_ISteamUser_GetSteamID(SteamUser()));
#else
    return SteamUser()->GetSteamID();
#endif
}

static CSteamID friendAt(int index) {
#if defined(_WIN32) && !defined(BH_STEAM_ROOM_CONTRACT)
    return CSteamID(SteamAPI_ISteamFriends_GetFriendByIndex(SteamFriends(), index, k_EFriendFlagImmediate));
#else
    return SteamFriends()->GetFriendByIndex(index, k_EFriendFlagImmediate);
#endif
}

static bool sendGameInvite(CSteamID id, const char* connect) {
#if defined(_WIN32) && !defined(BH_STEAM_ROOM_CONTRACT)
    return SteamAPI_ISteamFriends_InviteUserToGame(SteamFriends(), id.ConvertToUint64(), connect);
#else
    return SteamFriends()->InviteUserToGame(id, connect);
#endif
}

using bhroom::InvitePrefix;
static bool releaseVersion(const std::string& version) {
    if (version.size() < 3 || version.size() > 11 || version.front() == '0') return false;
    unsigned dots = 0, digits = 0;
    for (char ch : version) {
        if (ch == '.') {
            if (!digits || ++dots > 2) return false;
            digits = 0;
        } else if (ch < '0' || ch > '9' || ++digits > 3) return false;
    }
    return dots && digits;
}

#ifdef _WIN32
// Keep the named object alive for this helper's lifetime. No mutex ownership is
// acquired from another process, and --check-runtime never creates this object.
class SingleNativeInstance {
    HANDLE handle_ = nullptr;
public:
    SingleNativeInstance() {
        auto handle = CreateMutexW(nullptr, FALSE, L"Local\\BlockHarbor.Development.SteamRoom.480");
        if (!handle) return;
        if (GetLastError() == ERROR_ALREADY_EXISTS) CloseHandle(handle);
        else handle_ = handle;
    }
    SingleNativeInstance(const SingleNativeInstance&) = delete;
    SingleNativeInstance& operator=(const SingleNativeInstance&) = delete;
    ~SingleNativeInstance() { if (handle_) CloseHandle(handle_); }
    explicit operator bool() const { return handle_ != nullptr; }
};
#endif

class SteamRoom {
    using Now = Clock::time_point (*)();
    using Random = Nonce (*)();
    struct Outgoing {
        Bytes packet;
        std::uint64_t token;
        std::uint32_t size;
        Clock::time_point deadline;
    };
    struct Peer {
        CSteamID id;
        Nonce challenge;
        Nonce remoteSession{};
        Nonce remoteChallenge{};
        std::uint64_t generation = 0;
        std::uint64_t incoming = 0;
        std::uint64_t outgoing = 0;
        std::size_t queued = 0;
        Clock::time_point started;
        Clock::time_point activity;
        Clock::time_point retry;
        std::deque<Outgoing> packets;
    };
    static constexpr std::size_t PeerQueue = 4 * bhroom::MaxPacket;
    static constexpr std::size_t GlobalQueue = bhroom::MaxPeers * PeerQueue;
    Emit emit_;
    Now now_;
    Random random_;
    const CSteamID self_;
    Nonce session_{};
    std::uint64_t generation_ = 0;
    std::size_t discoveryCursor_ = 0;
    std::size_t queued_ = 0;
    std::map<std::uint64_t, Peer> peers_;
    bool initialized_ = false;
    bool callbackFailed_ = false;
    bool contextLost_ = false;
    CCallback<SteamRoom, GameRichPresenceJoinRequested_t> joinRequested_;
    CCallback<SteamRoom, SteamNetworkingMessagesSessionRequest_t> requested_;
    CCallback<SteamRoom, SteamNetworkingMessagesSessionFailed_t> failed_;

    static SteamNetworkingIdentity identity(CSteamID peer) {
        SteamNetworkingIdentity result;
        result.Clear();
        result.SetSteamID(peer);
        return result;
    }
    bool localNow() const {
        return !contextLost_ && SteamUser() && SteamFriends() && SteamUtils() && SteamNetworkingMessages()
            && SteamUser()->BLoggedOn() && SteamUtils()->GetAppID() == bhroom::AppId
            && localId() == self_;
    }
    void requireLocal() {
        if (localNow()) return;
        contextLost_ = true;
        close();
        throw std::runtime_error("context-lost");
    }
    bool friendNow(CSteamID peer) const {
        return initialized_ && localNow() && peer.IsValid() && peer.BIndividualAccount() && peer != self_
            && SteamFriends()->GetFriendRelationship(peer) == k_EFriendRelationshipFriend;
    }
    bool inviteFriend(CSteamID id) const {
        const auto bits = id.ConvertToUint64();
        return (bits >> 32) == 0x01100001 && (bits & 0xffffffffu) && friendNow(id);
    }
    Bytes binding(const Peer& peer) const {
        Bytes body;
        bhroom::append(body, peer.id.ConvertToUint64(), 8);
        bhroom::append(body, peer.generation, 8);
        return body;
    }
    void drop(std::uint64_t value, bool sdkClose = true) {
        auto found = peers_.find(value);
        if (found == peers_.end()) return;
        auto peer = std::move(found->second);
        queued_ -= peer.queued;
        peers_.erase(found);
        if (sdkClose) SteamNetworkingMessages()->CloseSessionWithUser(identity(peer.id));
        if (peer.generation) emit_(130, 0, binding(peer));
    }
    void enqueue(Peer& peer, bhroom::Kind kind, std::uint64_t token = 0, const Bytes& raw = {}) {
        bhroom::Packet value{kind, session_, peer.challenge,
            kind == bhroom::Kind::Hello ? Nonce{} : peer.remoteSession,
            kind == bhroom::Kind::Hello ? Nonce{} : peer.remoteChallenge, token, raw};
        auto bytes = bhroom::packet(value);
        if (peer.packets.size() >= 8 || bytes.size() > PeerQueue - peer.queued || bytes.size() > GlobalQueue - queued_)
            throw std::runtime_error("queue-limit");
        peer.queued += bytes.size();
        queued_ += bytes.size();
        peer.packets.push_back({std::move(bytes), token, static_cast<std::uint32_t>(raw.size()), now_() + std::chrono::seconds(10)});
    }
    Peer& create(CSteamID id) {
        if (!friendNow(id) || peers_.size() >= bhroom::MaxPeers) throw std::runtime_error("peer-limit");
        auto now = now_();
        auto created = peers_.emplace(id.ConvertToUint64(), Peer{id, random_(), {}, {}, 0, 0, 0, 0, now, now, now, {}});
        if (!created.second) throw std::runtime_error("peer-exists");
        try { enqueue(created.first->second, bhroom::Kind::Hello); }
        catch (...) { drop(id.ConvertToUint64()); throw; }
        return created.first->second;
    }
    static void appendPersona(Bytes& body, CSteamID id) {
        const char* name = SteamFriends()->GetFriendPersonaName(id);
        if (!name || !*name) name = "Steam friend";
        std::size_t length = 0;
        while (name && name[length] && length < 128) ++length;
        // A byte-bounded UTF-8 prefix must not end inside a multibyte codepoint.
        if (name && length == 128 && name[length])
            while (length && (static_cast<unsigned char>(name[length]) & 0xc0) == 0x80) --length;
        bhroom::append(body, length, 2);
        if (name) body.insert(body.end(), name, name + length);
    }

    // The roster is separate from authenticated transport peers. Do not
    // create a session just to display a friend's name in the local picker.
    void roster(std::uint32_t request) {
        constexpr std::size_t limit = 500;
        static_assert(2 + limit * (8 + 1 + 2 + 128) <= bhroom::MaxIpc - 5);
        std::vector<CSteamID> online, offline;
        std::set<std::uint64_t> seen;
        const int count = std::min(4096, SteamFriends()->GetFriendCount(k_EFriendFlagImmediate));
        for (int index = 0; index < count && online.size() < limit; ++index) {
            const auto id = friendAt(index);
            if (!inviteFriend(id) || !seen.insert(id.ConvertToUint64()).second) continue;
            auto& group = SteamFriends()->GetFriendPersonaState(id) == k_EPersonaStateOffline ? offline : online;
            if (group.size() < limit) group.push_back(id);
        }
        Bytes rows(2);
        unsigned total = 0;
        for (const auto* group : {&online, &offline}) {
            for (const auto id : *group) {
                if (total >= limit) break;
                if (!inviteFriend(id)) continue;
                bhroom::append(rows, id.ConvertToUint64(), 8);
                rows.push_back(group == &online ? 1 : 0);
                appendPersona(rows, id);
                ++total;
            }
        }
        rows[0] = static_cast<std::uint8_t>(total >> 8);
        rows[1] = static_cast<std::uint8_t>(total);
        requireLocal();
        emit_(135, request, rows);
    }

    void onJoin(GameRichPresenceJoinRequested_t* event) {
        try {
            if (!initialized_ || !inviteFriend(event->m_steamIDFriend)) return;
            const char* data = event->m_rgchConnect;
            const char* end = data + sizeof(event->m_rgchConnect);
            const char* stop = std::find(data, end, '\0');
            constexpr auto size = sizeof(InvitePrefix) - 1;
            if (stop == end || static_cast<std::size_t>(stop - data) <= size
                    || std::memcmp(data, InvitePrefix, size)) return;
            const std::string version(data + size, stop);
            if (!releaseVersion(version)) return;
            const auto id = event->m_steamIDFriend.ConvertToUint64();
            // Start the ordinary nonce handshake for a friend hidden by game
            // privacy settings. No arbitrary IP, port, token or auto-join.
            if (peers_.size() < bhroom::MaxPeers && peers_.find(id) == peers_.end())
                create(event->m_steamIDFriend);
            if (!inviteFriend(event->m_steamIDFriend)) return;
            Bytes body;
            bhroom::append(body, id, 8);
            body.insert(body.end(), version.begin(), version.end());
            emit_(138, 0, body);
        } catch (...) { callbackFailed_ = true; }
    }

    void authenticated(Peer& peer) {
        if (peer.generation) return;
        if (!friendNow(peer.id)) throw std::runtime_error("friend-lost");
        if (generation_ == std::numeric_limits<std::uint64_t>::max()) throw std::runtime_error("generation-limit");
        peer.generation = ++generation_; // Emission order, not handshake start order.
        auto body = binding(peer);
        appendPersona(body, peer.id);
        if (!friendNow(peer.id)) throw std::runtime_error("friend-lost");
        emit_(129, 0, body);
    }
    void receive(CSteamID id, const Bytes& raw) {
        if (!friendNow(id)) { SteamNetworkingMessages()->CloseSessionWithUser(identity(id)); drop(id.ConvertToUint64(), false); return; }
        if (!bhroom::namespaceMatches(raw)) return; // Other protocols cannot grant or revoke authority.
        bhroom::Packet packet = bhroom::decode(raw);
        const auto value = id.ConvertToUint64();
        auto found = peers_.find(value);
        if (packet.kind == bhroom::Kind::Hello) {
            if (found == peers_.end()) {
                if (peers_.size() >= bhroom::MaxPeers) return;
                create(id);
                found = peers_.find(value);
            }
            bool changed = found->second.remoteSession != packet.session || found->second.remoteChallenge != packet.challenge;
            if (found->second.generation && changed) {
                // Retire the exact old generation. A newly sampled local
                // challenge makes captured old READY/DATA insufficient.
                drop(value, false);
                create(id);
                found = peers_.find(value);
            }
            auto& peer = found->second;
            peer.remoteSession = packet.session;
            peer.remoteChallenge = packet.challenge;
            peer.activity = now_();
            enqueue(peer, bhroom::Kind::Ready);
            return;
        }
        if (found == peers_.end()) return;
        auto& peer = found->second;
        if (packet.targetSession != session_ || packet.targetChallenge != peer.challenge
                || packet.session != peer.remoteSession || packet.challenge != peer.remoteChallenge) return;
        peer.activity = now_();
        if (packet.kind == bhroom::Kind::Ready) {
            authenticated(peer);
        } else if (packet.kind == bhroom::Kind::Close) {
            drop(value);
        } else if (packet.kind == bhroom::Kind::Data) {
            if (!peer.generation || packet.token <= peer.incoming) throw std::runtime_error("data-before-auth-or-replay");
            peer.incoming = packet.token;
            auto body = binding(peer);
            body.insert(body.end(), packet.body.begin(), packet.body.end());
            if (!friendNow(peer.id)) throw std::runtime_error("friend-lost");
            emit_(131, 0, body);
        }
    }
    void onRequested(SteamNetworkingMessagesSessionRequest_t* event) {
        try {
            auto id = event->m_identityRemote.GetSteamID();
            if (!friendNow(id)) return;
            if (peers_.find(id.ConvertToUint64()) == peers_.end()) {
                if (peers_.size() >= bhroom::MaxPeers) return;
                create(id);
            }
            if (!SteamNetworkingMessages()->AcceptSessionWithUser(event->m_identityRemote)) drop(id.ConvertToUint64());
        } catch (...) { callbackFailed_ = true; }
    }
    void onFailed(SteamNetworkingMessagesSessionFailed_t* event) {
        try {
            const auto id = event->m_info.m_identityRemote.GetSteamID();
            const auto value = id.ConvertToUint64();
            if (peers_.find(value) == peers_.end()) return;
            // This callback can describe a retired SDK session. Its identity
            // alone cannot revoke a replacement that is already connecting
            // or connected. Query the current session, not the queued event's
            // state; an absent/failed current session still revokes authority.
            const auto current = SteamNetworkingMessages()->GetSessionConnectionInfo(
                event->m_info.m_identityRemote, nullptr, nullptr);
            if (friendNow(id) && (current == k_ESteamNetworkingConnectionState_Connecting
                    || current == k_ESteamNetworkingConnectionState_FindingRoute
                    || current == k_ESteamNetworkingConnectionState_Connected)) return;
            drop(value);
        }
        catch (...) { callbackFailed_ = true; }
    }
    void discover() {
        if (!initialized_) throw std::runtime_error("not-initialized");
        int count = SteamFriends()->GetFriendCount(k_EFriendFlagImmediate);
        count = std::max(0, count);
        const int limit = std::min(count, static_cast<int>(bhroom::MaxFriends));
        for (int visited = 0; visited < limit && peers_.size() < bhroom::MaxPeers; ++visited) {
            const auto index = discoveryCursor_ % static_cast<std::size_t>(count);
            discoveryCursor_ = (index + 1) % static_cast<std::size_t>(count);
            auto id = friendAt(static_cast<int>(index));
            if (!friendNow(id) || peers_.find(id.ConvertToUint64()) != peers_.end()) continue;
            FriendGameInfo_t game{};
            if (SteamFriends()->GetFriendPersonaState(id) == k_EPersonaStateOffline
                    || !SteamFriends()->GetFriendGamePlayed(id, &game) || game.m_gameID.AppID() != bhroom::AppId) continue;
            create(id);
        }
    }
    void sendQueued() {
        unsigned sent = 0;
        bool progress = true;
        while (progress && sent < 64) {
            progress = false;
            for (auto at = peers_.begin(); at != peers_.end() && sent < 64;) {
                auto current = at++;
                auto& peer = current->second;
                if (peer.packets.empty() || now_() < peer.retry) continue;
                if (!friendNow(peer.id)) { drop(current->first); continue; }
                const auto& next = peer.packets.front();
                if (now_() >= next.deadline) { drop(current->first); continue; }
                auto result = SteamNetworkingMessages()->SendMessageToUser(identity(peer.id), next.packet.data(),
                    static_cast<uint32>(next.packet.size()), k_nSteamNetworkingSend_ReliableNoNagle, bhroom::Channel);
                requireLocal();
                if (!friendNow(peer.id)) { drop(current->first); continue; }
                if (result == k_EResultLimitExceeded) { peer.retry = now_() + std::chrono::milliseconds(10); continue; }
                if (result != k_EResultOK) { drop(current->first); continue; }
                if (next.token) {
                    auto body = binding(peer);
                    bhroom::append(body, next.token, 8);
                    bhroom::append(body, next.size, 4);
                    emit_(132, 0, body); // Credit only after the SDK accepted it.
                }
                peer.queued -= next.packet.size();
                queued_ -= next.packet.size();
                peer.packets.pop_front();
                ++sent;
                progress = true;
            }
        }
    }
public:
    explicit SteamRoom(Emit emit, Now now = &Clock::now, Random random = &secureNonce)
        : emit_(std::move(emit)), now_(now), random_(random), self_(steamId(localId().ConvertToUint64())),
          joinRequested_(this, &SteamRoom::onJoin),
          requested_(this, &SteamRoom::onRequested), failed_(this, &SteamRoom::onFailed) { requireLocal(); }

    bool command(const Bytes& packet) {
        requireLocal();
        if (packet.size() < 5) throw std::runtime_error("ipc-short");
        const auto kind = packet[0];
        const auto request = static_cast<std::uint32_t>(bhroom::number(packet, 1, 4));
        Bytes body(packet.begin() + 5, packet.end());
        if ((kind == 3 || kind == 4) ? request != 0 : request == 0) throw std::runtime_error("ipc-request");
        if (kind == 1) {
            if (initialized_ || body.size() != 32 || bhroom::empty(bhroom::nonce(body, 0))) throw std::runtime_error("init-state");
            session_ = bhroom::nonce(body, 0);
            initialized_ = true;
            discover();
            Bytes ready{bhroom::Protocol};
            bhroom::append(ready, bhroom::AppId, 4);
            bhroom::append(ready, self_.ConvertToUint64(), 8);
            requireLocal();
            emit_(128, request, ready);
        } else if (kind == 2) {
            if (!body.empty()) throw std::runtime_error("refresh-size");
            discover();
            requireLocal();
            emit_(133, request, {});
        } else if (kind == 3) {
            if (!initialized_ || body.size() <= 24 || body.size() > 24 + bhroom::MaxFrame) throw std::runtime_error("send-size");
            auto id = steamId(bhroom::number(body, 0, 8));
            auto generation = bhroom::number(body, 8, 8);
            auto token = bhroom::number(body, 16, 8);
            auto found = peers_.find(id.ConvertToUint64());
            if (found == peers_.end() || !found->second.generation || found->second.generation != generation) return true;
            if (!friendNow(id) || !token || token <= found->second.outgoing) { drop(id.ConvertToUint64()); return true; }
            auto& peer = found->second;
            try { enqueue(peer, bhroom::Kind::Data, token, Bytes(body.begin() + 24, body.end())); peer.outgoing = token; }
            catch (const std::exception&) { drop(id.ConvertToUint64()); }
        } else if (kind == 4) {
            if (!initialized_ || body.size() != 16) throw std::runtime_error("close-size");
            auto id = bhroom::number(body, 0, 8);
            auto found = peers_.find(id);
            if (found != peers_.end() && found->second.generation == bhroom::number(body, 8, 8)) drop(id);
        } else if (kind == 5) {
            if (!body.empty()) throw std::runtime_error("stop-size");
            close();
            return false;
        } else if (kind == 8) {
            constexpr std::size_t offset = 8;
            if (!initialized_ || body.size() <= offset || body.size() > offset + 11)
                throw std::runtime_error("invite-size");
            const std::string version(body.begin() + offset, body.end());
            if (!releaseVersion(version)) throw std::runtime_error("invite-version");
            const auto connect = InvitePrefix + version;
            const auto id = steamId(bhroom::number(body, 0, 8));
            const bool accepted = inviteFriend(id)
                && SteamFriends()->GetFriendPersonaState(id) != k_EPersonaStateOffline
                && sendGameInvite(id, connect.c_str());
            requireLocal();
            Bytes result(body.begin(), body.begin() + 8);
            result.push_back(accepted ? 1 : 0);
            emit_(136, request, result);
        } else if (kind == 7) {
            if (!initialized_ || !body.empty()) throw std::runtime_error("roster-size");
            roster(request);
        } else throw std::runtime_error("ipc-kind");
        return true;
    }

    void poll() {
        requireLocal();
        if (callbackFailed_) throw std::runtime_error("callback-failed");
        for (auto at = peers_.begin(); at != peers_.end();) {
            auto current = at++;
            auto& peer = current->second;
            if (!friendNow(peer.id) || (!peer.generation && now_() - peer.started >= std::chrono::seconds(10))
                    || now_() - peer.activity >= std::chrono::seconds(120)) drop(current->first);
        }
        sendQueued();
        struct Batch {
            SteamNetworkingMessage_t* values[32]{};
            ~Batch() { for (auto* value : values) if (value) value->Release(); }
            void release(int index) { auto* value = values[index]; values[index] = nullptr; value->Release(); }
        } incoming;
        const int count = SteamNetworkingMessages()->ReceiveMessagesOnChannel(bhroom::Channel, incoming.values, 32);
        if (count < 0 || count > 32) throw std::runtime_error("receive-count");
        for (int index = 0; index < count; ++index) {
            auto* message = incoming.values[index];
            if (!message) throw std::runtime_error("null-message");
            const auto id = message->m_identityPeer.GetSteamID();
            if (message->m_cbSize < 0 || message->m_cbSize > static_cast<int>(bhroom::MaxPacket)
                    || (message->m_cbSize && !message->m_pData)) {
                incoming.release(index);
                drop(id.ConvertToUint64());
                continue;
            }
            const auto* first = static_cast<const std::uint8_t*>(message->m_pData);
            Bytes raw;
            if (message->m_cbSize) raw.assign(first, first + message->m_cbSize);
            incoming.release(index);
            try { receive(id, raw); }
            catch (const std::exception&) { drop(id.ConvertToUint64()); }
        }
        requireLocal();
    }

    void close() {
        while (!peers_.empty()) drop(peers_.begin()->first);
        initialized_ = false;
        session_ = {};
    }
};

#ifndef BH_STEAM_ROOM_CONTRACT
#ifdef _WIN32
// Reserve a private, binary copy of the parent pipe *before* loading
// Steam's client. Its own CRT and Win32 diagnostics must never be parsed
// as IPC frames. The launcher supplies NUL for stderr.
static int outputPipe = -1;
static bool reserveOutputPipe() {
    outputPipe = _dup(_fileno(stdout));
    if (outputPipe < 0 || _setmode(outputPipe, _O_BINARY) < 0) return false;
    const auto handle = reinterpret_cast<HANDLE>(_get_osfhandle(outputPipe));
    if (!SetHandleInformation(handle, HANDLE_FLAG_INHERIT, 0)) return false;
    if (_dup2(_fileno(stderr), _fileno(stdout)) != 0) return false;
    return SetStdHandle(STD_OUTPUT_HANDLE, reinterpret_cast<HANDLE>(_get_osfhandle(_fileno(stdout)))) != 0;
}
#endif
static void emitPipe(std::uint8_t kind, std::uint32_t request, const Bytes& body) {
    auto packet = bhroom::envelope(kind, request, body);
#ifdef _WIN32
    std::size_t offset = 0;
    while (offset < packet.size()) {
        const int count = _write(outputPipe, packet.data() + offset, static_cast<unsigned>(packet.size() - offset));
        if (count <= 0) throw std::runtime_error("parent-closed");
        offset += static_cast<std::size_t>(count);
    }
#else
    std::cout.write(reinterpret_cast<const char*>(packet.data()), static_cast<std::streamsize>(packet.size()));
    std::cout.flush();
    if (!std::cout) throw std::runtime_error("parent-closed");
#endif
}

static bool readInput(bhroom::InputFrames& frames) {
    std::uint8_t buffer[65536];
    const auto capacity = std::min(sizeof(buffer), frames.capacity());
    if (!capacity) return true;
#ifdef _WIN32
    DWORD available = 0, count = 0;
    const auto handle = GetStdHandle(STD_INPUT_HANDLE);
    if (!PeekNamedPipe(handle, nullptr, 0, nullptr, &available, nullptr)) return false;
    if (!available) return true;
    if (!ReadFile(handle, buffer, static_cast<DWORD>(std::min<std::size_t>(available, capacity)), &count, nullptr) || !count) return false;
    frames.append(buffer, count);
#else
    const auto count = ::read(STDIN_FILENO, buffer, capacity);
    if (!count) return false;
    if (count < 0) return errno == EAGAIN || errno == EINTR;
    frames.append(buffer, static_cast<std::size_t>(count));
#endif
    return true;
}

static bool checkRuntime() {
    const char* exports[] = {"SteamAPI_InitFlat", "SteamAPI_Shutdown", "SteamAPI_RunCallbacks",
        "SteamAPI_SteamUser_v023", "SteamAPI_SteamFriends_v018", "SteamAPI_SteamUtils_v011",
        "SteamAPI_SteamNetworkingMessages_SteamAPI_v002",
        "SteamAPI_ISteamUser_GetSteamID", "SteamAPI_ISteamFriends_GetFriendByIndex",
        "SteamAPI_ISteamFriends_InviteUserToGame"};
#ifdef _WIN32
    auto module = GetModuleHandleW(L"steam_api64.dll");
    if (!module) return false;
    for (const auto* name : exports) if (!GetProcAddress(module, name)) return false;
#else
    for (const auto* name : exports) if (!dlsym(RTLD_DEFAULT, name)) return false;
#endif
    return true;
}

int main(int argc, char** argv) {
    if (argc == 2 && std::strcmp(argv[1], "--check-runtime") == 0) {
        if (!checkRuntime()) return 70;
        std::cout << "{\"format\":\"BlockHarborSteamRoomRuntime/1\",\"protocol\":1,\"appId\":480,\"runtimeLoaded\":true,\"steamInitialized\":false}\n";
        return std::cout ? 0 : 70;
    }
    if (argc != 2 || std::strcmp(argv[1], "--room-exchange") != 0) return 64;
#ifdef _WIN32
    if (GetFileType(GetStdHandle(STD_INPUT_HANDLE)) != FILE_TYPE_PIPE || GetFileType(GetStdHandle(STD_OUTPUT_HANDLE)) != FILE_TYPE_PIPE) return 64;
    if (_setmode(_fileno(stdin), _O_BINARY) < 0 || !reserveOutputPipe()) return 65;
#else
    if (isatty(STDIN_FILENO) || isatty(STDOUT_FILENO)) return 64;
    signal(SIGPIPE, SIG_IGN);
    if (fcntl(STDIN_FILENO, F_SETFL, fcntl(STDIN_FILENO, F_GETFL) | O_NONBLOCK) < 0) return 70;
#endif
#ifdef _WIN32
    SingleNativeInstance instance;
    if (!instance) {
        const char* error = "initialization-failed";
        try { emitPipe(255, 0, Bytes(error, error + std::strlen(error))); } catch (...) {}
        return 66;
    }
#endif
    SteamErrMsg message{};
    auto initialized = SteamAPI_InitEx(&message);
    if (initialized != k_ESteamAPIInitResult_OK) {
        const char* error = initialized == k_ESteamAPIInitResult_NoSteamClient ? "steam-client-not-running" : "initialization-failed";
        emitPipe(255, 0, Bytes(error, error + std::strlen(error)));
        return 67;
    }
    int result = 0;
    try {
        const char* problem = nullptr;
        if (!SteamUser() || !SteamFriends() || !SteamUtils() || !SteamNetworkingMessages()) problem = "initialization-failed";
        else if (!SteamUser()->BLoggedOn()) problem = "login-required";
        else {
            const auto self = localId();
            if (SteamUtils()->GetAppID() != bhroom::AppId || !self.IsValid()
                    || !self.BIndividualAccount()) problem = "integrity-error";
        }
        if (problem) { emitPipe(255, 0, Bytes(problem, problem + std::strlen(problem))); SteamAPI_Shutdown(); return 69; }
        SteamRoom room(emitPipe);
        bhroom::InputFrames input;
        bool running = true;
        while (running) {
            if (!readInput(input)) break;
            for (unsigned index = 0; index < 64; ++index) {
                Bytes packet;
                if (!input.next(packet)) break;
                if (!room.command(packet)) { running = false; break; }
            }
            if (!running) break;
            if (!SteamUser()->BLoggedOn() || SteamUtils()->GetAppID() != bhroom::AppId) throw std::runtime_error("context-lost");
            SteamAPI_RunCallbacks();
            room.poll();
            std::this_thread::sleep_for(std::chrono::milliseconds(2));
        }
        room.close();
    } catch (const std::exception&) {
        try { const char* error = "disconnected"; emitPipe(255, 0, Bytes(error, error + std::strlen(error))); }
        catch (...) {}
        result = 70;
    }
    SteamAPI_Shutdown();
    return result;
}
#endif
