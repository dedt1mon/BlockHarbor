// Steamworks adapter with separate compile-time developer/production identities.
// SDK headers and redistributables are not vendored or downloaded here.
#if defined(_WIN32) && !defined(NOMINMAX)
#define NOMINMAX
#endif
#include "wire.hpp"
#include <steam/steam_api.h>
#include <algorithm>
#include <chrono>
#include <cstring>
#include <deque>
#include <iostream>
#include <map>
#include <set>
#include <thread>
#ifdef _WIN32
#include <windows.h>
#include <fcntl.h>
#include <io.h>
#else
#include <cerrno>
#include <csignal>
#include <fcntl.h>
#include <unistd.h>
#endif

using Clock = std::chrono::steady_clock;
using bh::Bytes;

static void emit(std::uint8_t kind, std::uint32_t request, const Bytes& data = {}) {
    auto packet = bh::envelope(kind, request, data);
    std::cout.write(reinterpret_cast<const char*>(packet.data()), static_cast<std::streamsize>(packet.size()));
    std::cout.flush();
    if (!std::cout) throw std::runtime_error("parent pipe closed");
}
static CSteamID peerId(std::uint64_t value) {
    CSteamID peer(static_cast<uint64>(value));
    if (!peer.IsValid() || !peer.BIndividualAccount()) throw std::runtime_error("invalid peer identity");
    return peer;
}

class Adapter {
    CSteamID lobby_;
    CSteamID owner_;
    bool hosting_ = false;
    enum class LobbyAction { None, Create, Join };
    struct LobbyRequest {
        LobbyAction action = LobbyAction::None;
        std::uint32_t request = 0;
        bool cancelled = false;
        Clock::time_point deadline;
    } pendingLobby_;
    bool lobbyTimedOut_ = false;
    using Now = Clock::time_point (*)();
    Now now_;
    Bytes nonce_;
    std::map<std::uint64_t, Clock::time_point> grants_;
    std::set<std::uint64_t> joinedPeers_;
    struct Pending { CSteamID peer; Bytes data; Clock::time_point deadline; };
    std::map<std::uint64_t, std::deque<Pending>> outgoing_;
    std::map<std::uint64_t, std::size_t> peerQueuedBytes_;
    std::size_t queuedBytes_ = 0;
    static constexpr std::size_t MaxQueuedBytes = 1024 * 1024;
    static constexpr std::size_t MaxPeerQueuedBytes = 128 * 1024;
    struct Invitation { CSteamID sender; Clock::time_point expires; };
    std::map<std::uint64_t, Invitation> invitations_;
    CCallResult<Adapter, LobbyCreated_t> createdResult_;
    CCallResult<Adapter, LobbyEnter_t> joinedResult_;
    CCallback<Adapter, GameLobbyJoinRequested_t> inviteCallback_;
#ifdef BLOCKHARBOR_PRODUCTION_APP_ID
    CCallback<Adapter, LobbyInvite_t> offeredCallback_;
    std::uint8_t relayStatus_ = 255;
    Clock::time_point nextRelayPoll_;
#endif
    CCallback<Adapter, SteamNetworkingMessagesSessionRequest_t> sessionCallback_;
    CCallback<Adapter, SteamNetworkingMessagesSessionFailed_t> failedCallback_;

    bool member(CSteamID peer) const {
        if (!lobby_.IsValid()) return false;
        int count = SteamMatchmaking()->GetNumLobbyMembers(lobby_);
        if (count < 1 || count > 9) return false;
        for (int i = 0; i < count; ++i)
            if (SteamMatchmaking()->GetLobbyMemberByIndex(lobby_, i) == peer) return true;
        return false;
    }
    bool allowed(CSteamID peer) const {
        if (!peer.IsValid() || !peer.BIndividualAccount() || !member(peer)) return false;
#ifdef BLOCKHARBOR_PRODUCTION_APP_ID
        if (SteamFriends()->GetFriendRelationship(peer) != k_EFriendRelationshipFriend) return false;
#endif
        if (!hosting_) return peer == owner_;
        auto grant = grants_.find(peer.ConvertToUint64());
        return grant != grants_.end() && (grant->second > Clock::now()
            || joinedPeers_.find(peer.ConvertToUint64()) != joinedPeers_.end());
    }
    static SteamNetworkingIdentity identity(CSteamID peer) {
        SteamNetworkingIdentity result;
        result.Clear();
        result.SetSteamID(peer);
        return result;
    }
    void error(std::uint32_t request, const char* code) {
        emit(255, request, Bytes(code, code + std::strlen(code)));
    }
    std::uint32_t finishLobby(LobbyAction action, CSteamID lobby, bool entered) {
        if (pendingLobby_.action != action || !pendingLobby_.request)
            throw std::runtime_error("unexpected lobby result");
        auto pending = pendingLobby_;
        pendingLobby_ = {};
        const bool expired = now_() >= pending.deadline;
        if (pending.cancelled || expired) {
            // Cancelling CCallResult only unregisters the callback. Steam may
            // still enter this lobby, so retain the callback until it can leave.
            if (entered) SteamMatchmaking()->LeaveLobby(lobby);
            // Expected timeout handling must not unwind through the binary SDK
            // callback stack. poll() fails closed after RunCallbacks returns.
            if (expired) lobbyTimedOut_ = true;
            return 0;
        }
        return pending.request;
    }
    void closePeer(CSteamID peer, std::uint32_t request = 0) {
        auto value = peer.ConvertToUint64();
        grants_.erase(value); joinedPeers_.erase(value);
        auto queued = peerQueuedBytes_.find(value);
        if (queued != peerQueuedBytes_.end()) { queuedBytes_ -= queued->second; peerQueuedBytes_.erase(queued); }
        outgoing_.erase(value);
        SteamNetworkingMessages()->CloseSessionWithUser(identity(peer));
        Bytes data; bh::append(data, value, 8); emit(136, request, data);
    }
    void sendPending() {
        unsigned sent = 0;
        std::set<std::uint64_t> blocked;
        bool progress = true;
        while (sent < 64 && progress) {
            progress = false;
            for (auto it = outgoing_.begin(); it != outgoing_.end() && sent < 64;) {
                auto current = it++; auto value = current->first;
                if (blocked.find(value) != blocked.end()) continue;
                auto& fifo = current->second; const auto& next = fifo.front(); auto peer = next.peer;
                if (!allowed(peer)) { closePeer(peer); continue; }
                const int flags = (fifo.size() == 1 || sent == 63)
                    ? k_nSteamNetworkingSend_ReliableNoNagle : k_nSteamNetworkingSend_Reliable;
                auto result = SteamNetworkingMessages()->SendMessageToUser(identity(peer), next.data.data(),
                    static_cast<uint32>(next.data.size()), flags, bh::Channel);
                if (result == k_EResultLimitExceeded && next.deadline > Clock::now()) { blocked.insert(value); continue; }
                if (result != k_EResultOK) { closePeer(peer); continue; }
                // Return credit only after the SDK has accepted this frame.
                // The parent limits in-flight bytes per peer before reading
                // further TCP data; a slow peer does not fill another's queue.
                Bytes credit; bh::append(credit, value, 8);
                credit.insert(credit.end(), next.data.begin() + 6, next.data.begin() + 46);
                bh::append(credit, next.data.size(), 4); emit(137, 0, credit);
                queuedBytes_ -= next.data.size(); peerQueuedBytes_[value] -= next.data.size();
                fifo.pop_front(); ++sent; progress = true;
                if (fifo.empty()) { outgoing_.erase(current); peerQueuedBytes_.erase(value); }
            }
        }
    }
    void onCreated(LobbyCreated_t* result, bool failed) {
        const bool entered = !failed && result->m_eResult == k_EResultOK;
        auto request = finishLobby(LobbyAction::Create, entered ? CSteamID(result->m_ulSteamIDLobby) : CSteamID(), entered);
        if (!request) return;
        if (!entered) { close(); error(request, "lobby-create-failed"); return; }
        lobby_ = CSteamID(result->m_ulSteamIDLobby);
        owner_ = SteamUser()->GetSteamID();
        hosting_ = true;
        auto token = bh::hex(nonce_);
        if (!SteamMatchmaking()->SetLobbyData(lobby_, "protocol", bh::Namespace)
            || !SteamMatchmaking()->SetLobbyData(lobby_, "nonce", token.c_str())) {
            close(); error(request, "lobby-metadata-failed"); return;
        }
        Bytes payload; bh::append(payload, lobby_.ConvertToUint64(), 8); emit(130, request, payload);
    }
    void onJoined(LobbyEnter_t* result, bool failed) {
        const bool entered = !failed && result->m_EChatRoomEnterResponse == k_EChatRoomEnterResponseSuccess;
        auto request = finishLobby(LobbyAction::Join, entered ? CSteamID(result->m_ulSteamIDLobby) : CSteamID(), entered);
        if (!request) return;
        if (!entered) {
            close(); error(request, "lobby-join-failed"); return;
        }
        lobby_ = CSteamID(result->m_ulSteamIDLobby);
        auto found = invitations_.find(lobby_.ConvertToUint64());
        owner_ = SteamMatchmaking()->GetLobbyOwner(lobby_);
        if (found == invitations_.end() || found->second.expires <= now_()
            || owner_ != found->second.sender || !member(owner_) || !member(SteamUser()->GetSteamID())
            || SteamFriends()->GetFriendRelationship(owner_) != k_EFriendRelationshipFriend
            || std::strcmp(SteamMatchmaking()->GetLobbyData(lobby_, "protocol"), bh::Namespace) != 0) {
            close(); error(request, "invitation-no-longer-valid"); return;
        }
        try { nonce_ = bh::nonce(SteamMatchmaking()->GetLobbyData(lobby_, "nonce")); }
        catch (const std::exception&) { close(); error(request, "invalid-room-metadata"); return; }
        Bytes payload; bh::append(payload, owner_.ConvertToUint64(), 8);
        bh::append(payload, lobby_.ConvertToUint64(), 8);
        payload.insert(payload.end(), nonce_.begin(), nonce_.end()); emit(132, request, payload);
    }
    void rememberInvitation(CSteamID sender, CSteamID lobby, std::uint8_t kind) {
        if (!sender.IsValid() || !sender.BIndividualAccount() || sender == SteamUser()->GetSteamID()
            || !lobby.IsValid() || SteamFriends()->GetFriendRelationship(sender) != k_EFriendRelationshipFriend) return;
#ifdef BLOCKHARBOR_PRODUCTION_APP_ID
        if (!lobby.IsLobby()) return;
#endif
        if (invitations_.size() >= 8) invitations_.erase(invitations_.begin());
        invitations_[lobby.ConvertToUint64()] = {sender, now_() + std::chrono::minutes(10)};
        Bytes payload; bh::append(payload, sender.ConvertToUint64(), 8);
        bh::append(payload, lobby.ConvertToUint64(), 8); emit(kind, 0, payload);
    }
    void onInvite(GameLobbyJoinRequested_t* invitation) {
        // Steam already received the user's join action. The parent still
        // validates and explicitly dispatches a join; callbacks never autojoin.
        rememberInvitation(invitation->m_steamIDFriend, invitation->m_steamIDLobby, 131);
    }
#ifdef BLOCKHARBOR_PRODUCTION_APP_ID
    void onOffered(LobbyInvite_t* invitation) {
        CGameID game(invitation->m_ulGameID);
        if (!game.IsSteamApp() || game.AppID() != bh::AppId) return;
        // Metadata/owner may not yet be cached for an incoming notification.
        // onJoined verifies the current owner, namespace and membership before
        // the parent can expose a TCP endpoint or exchange game data.
        rememberInvitation(CSteamID(invitation->m_ulSteamIDUser), CSteamID(invitation->m_ulSteamIDLobby), 139);
    }
#endif
    void onSession(SteamNetworkingMessagesSessionRequest_t* request) {
        auto peer = request->m_identityRemote.GetSteamID();
        if (allowed(peer)) SteamNetworkingMessages()->AcceptSessionWithUser(request->m_identityRemote);
    }
    void onFailed(SteamNetworkingMessagesSessionFailed_t* failed) {
        auto peer = failed->m_info.m_identityRemote.GetSteamID();
        closePeer(peer);
    }
public:
    explicit Adapter(Now now = &Clock::now) : now_(now),
                inviteCallback_(this, &Adapter::onInvite),
#ifdef BLOCKHARBOR_PRODUCTION_APP_ID
                offeredCallback_(this, &Adapter::onOffered),
#endif
                sessionCallback_(this, &Adapter::onSession),
                failedCallback_(this, &Adapter::onFailed) {
#ifdef BLOCKHARBOR_PRODUCTION_APP_ID
        // Starts asynchronous relay preparation; neither this call nor the
        // initial Steam-context handshake proves a usable peer connection.
        SteamNetworkingUtils()->InitRelayNetworkAccess();
#endif
    }

    void close() {
        // Keep the one outstanding SDK result registered. New room requests
        // cannot replace it until the cancelled result is drained. A missing
        // result expires in poll(), terminating the helper and its SDK session.
        if (pendingLobby_.request) pendingLobby_.cancelled = true;
        for (const auto& grant : grants_) SteamNetworkingMessages()->CloseSessionWithUser(identity(CSteamID(static_cast<uint64>(grant.first))));
        if (owner_.IsValid() && owner_ != SteamUser()->GetSteamID()) SteamNetworkingMessages()->CloseSessionWithUser(identity(owner_));
        if (lobby_.IsValid()) SteamMatchmaking()->LeaveLobby(lobby_);
        lobby_.Clear(); owner_.Clear(); hosting_ = false; grants_.clear(); nonce_.clear();
        outgoing_.clear(); peerQueuedBytes_.clear(); queuedBytes_ = 0; joinedPeers_.clear();
#ifdef BLOCKHARBOR_PRODUCTION_APP_ID
        invitations_.clear();
#endif
    }

    bool acceptsInput() const { return queuedBytes_ < MaxQueuedBytes / 2; }

    bool command(const Bytes& packet) {
        if (packet.size() < 5) throw std::runtime_error("short command");
        auto command = packet[0];
        auto request = static_cast<std::uint32_t>(bh::number(packet, 1, 4));
        Bytes body(packet.begin() + 5, packet.end());
        if (command != 5 && !request) throw std::runtime_error("control request identity required");
        switch (command) {
        case 1: { // Enumerate only when explicitly requested by the parent.
            if (!body.empty()) throw std::runtime_error("invalid friends command");
            int count = SteamFriends()->GetFriendCount(k_EFriendFlagImmediate);
            count = std::max(0, std::min(count, 256));
            Bytes rows; bh::append(rows, static_cast<unsigned>(count), 2);
            for (int i = 0; i < count; ++i) {
                auto peer = SteamFriends()->GetFriendByIndex(i, k_EFriendFlagImmediate);
                const char* name = SteamFriends()->GetFriendPersonaName(peer);
                std::size_t length = 0; while (name && name[length] && length < 128) ++length;
                bh::append(rows, peer.ConvertToUint64(), 8); bh::append(rows, length, 2);
                if (name) rows.insert(rows.end(), name, name + length);
            }
            emit(129, request, rows); break;
        }
        case 2: {
            if (body.size() != 32 || lobby_.IsValid()) throw std::runtime_error("invalid create state");
            if (pendingLobby_.request) { error(request, "lobby-operation-pending"); break; }
            nonce_ = body;
            pendingLobby_ = {LobbyAction::Create, request, false, now_() + std::chrono::seconds(15)};
            auto call = SteamMatchmaking()->CreateLobby(k_ELobbyTypePrivate, 9);
            if (call == k_uAPICallInvalid) {
                pendingLobby_ = {}; close(); error(request, "lobby-create-failed"); break;
            }
            createdResult_.Set(call, this, &Adapter::onCreated);
            break;
        }
        case 3: {
            if (body.size() != 8 || !hosting_ || !lobby_.IsValid()) throw std::runtime_error("invalid invite state");
            auto peer = peerId(bh::number(body, 0, 8));
            if (SteamFriends()->GetFriendRelationship(peer) != k_EFriendRelationshipFriend
                || (grants_.find(peer.ConvertToUint64()) == grants_.end() && grants_.size() >= 8)) {
                error(request, "friend-or-room-limit"); break;
            }
            if (!SteamMatchmaking()->InviteUserToLobby(lobby_, peer)) { error(request, "invite-not-sent"); break; }
            grants_[peer.ConvertToUint64()] = Clock::now() + std::chrono::minutes(10);
            emit(134, request, body); break;
        }
        case 4: {
            if (body.size() != 8 || lobby_.IsValid()) throw std::runtime_error("invalid join state");
            if (pendingLobby_.request) { error(request, "lobby-operation-pending"); break; }
            auto value = bh::number(body, 0, 8); auto invitation = invitations_.find(value);
            if (invitation == invitations_.end() || invitation->second.expires <= now_()
                || SteamFriends()->GetFriendRelationship(invitation->second.sender) != k_EFriendRelationshipFriend) {
                error(request, "invitation-expired"); break;
            }
            pendingLobby_ = {LobbyAction::Join, request, false, now_() + std::chrono::seconds(15)};
            auto call = SteamMatchmaking()->JoinLobby(CSteamID(static_cast<uint64>(value)));
            if (call == k_uAPICallInvalid) {
                pendingLobby_ = {}; close(); error(request, "lobby-join-failed"); break;
            }
            joinedResult_.Set(call, this, &Adapter::onJoined);
            break;
        }
        case 5: {
            if (request || body.size() < 8 + 48 || body.size() > 8 + bh::MaxPacket) throw std::runtime_error("invalid packet");
            auto peer = peerId(bh::number(body, 0, 8));
            if (!allowed(peer)) { closePeer(peer); break; }
            auto value = peer.ConvertToUint64(); auto size = body.size() - 8;
            if (size > MaxQueuedBytes - queuedBytes_ || size > MaxPeerQueuedBytes - peerQueuedBytes_[value]) { closePeer(peer); break; }
            Bytes data(body.begin() + 8, body.end());
            queuedBytes_ += data.size(); peerQueuedBytes_[value] += data.size();
            outgoing_[value].push_back({peer, std::move(data), Clock::now() + std::chrono::seconds(10)});
            break;
        }
        case 6:
            if (!body.empty()) throw std::runtime_error("invalid close command");
            close(); emit(135, request); break;
        case 7:
            if (!body.empty()) throw std::runtime_error("invalid stop command");
            close(); return false;
        case 8: {
            if (body.size() != 8 || !hosting_) throw std::runtime_error("invalid revoke state");
            auto peer = peerId(bh::number(body, 0, 8));
            closePeer(peer, request); break;
        }
#ifdef BLOCKHARBOR_PRODUCTION_APP_ID
        case 9: {
            if (body.size() != 8) throw std::runtime_error("invalid dismiss command");
            invitations_.erase(bh::number(body, 0, 8));
            emit(140, request, body); break;
        }
#endif
        default: throw std::runtime_error("unknown IPC command");
        }
        return true;
    }
    void poll() {
#ifdef BLOCKHARBOR_PRODUCTION_APP_ID
        if (now_() >= nextRelayPoll_) {
            nextRelayPoll_ = now_() + std::chrono::seconds(1);
            std::uint8_t status = 0; // Unknown, checking, available, unavailable.
            switch (SteamNetworkingUtils()->GetRelayNetworkStatus(nullptr)) {
            case k_ESteamNetworkingAvailability_Current: status = 2; break;
            case k_ESteamNetworkingAvailability_NeverTried:
            case k_ESteamNetworkingAvailability_Waiting:
            case k_ESteamNetworkingAvailability_Attempting:
            case k_ESteamNetworkingAvailability_Retrying: status = 1; break;
            case k_ESteamNetworkingAvailability_CannotTry:
            case k_ESteamNetworkingAvailability_Failed:
            case k_ESteamNetworkingAvailability_Previously: status = 3; break;
            default: break;
            }
            if (status != relayStatus_) { relayStatus_ = status; emit(141, 0, Bytes{status}); }
        }
#endif
        if (lobbyTimedOut_ || (pendingLobby_.request && now_() >= pendingLobby_.deadline))
            throw std::runtime_error("lobby operation timed out");
        bool ownerChanged = lobby_.IsValid() && !hosting_ && (!member(owner_) || !member(SteamUser()->GetSteamID())
            || SteamMatchmaking()->GetLobbyOwner(lobby_) != owner_);
#ifdef BLOCKHARBOR_PRODUCTION_APP_ID
        ownerChanged = ownerChanged || (lobby_.IsValid() && !hosting_
            && SteamFriends()->GetFriendRelationship(owner_) != k_EFriendRelationshipFriend);
#endif
        if (ownerChanged) {
            auto peer = owner_; close(); Bytes data; bh::append(data, peer.ConvertToUint64(), 8); emit(136, 0, data);
        }
        for (auto it = grants_.begin(); it != grants_.end();) {
            auto value = it->first; auto peer = CSteamID(static_cast<uint64>(value));
            bool present = member(peer);
#ifdef BLOCKHARBOR_PRODUCTION_APP_ID
            present = present && SteamFriends()->GetFriendRelationship(peer) == k_EFriendRelationshipFriend;
#endif
            const bool active = joinedPeers_.find(value) != joinedPeers_.end();
            if (present && (active || it->second > Clock::now())) joinedPeers_.insert(value);
            if ((!present && active) || (!active && it->second <= Clock::now())) {
                ++it; closePeer(peer);
            } else ++it;
        }
        sendPending();
        SteamNetworkingMessage_t* messages[32];
        int count = SteamNetworkingMessages()->ReceiveMessagesOnChannel(bh::Channel, messages, 32);
        for (int i = 0; i < count; ++i) {
            auto* message = messages[i]; auto peer = message->m_identityPeer.GetSteamID();
            if (allowed(peer) && message->m_cbSize >= 48 && message->m_cbSize <= static_cast<int>(bh::MaxPacket)) {
                Bytes data; bh::append(data, peer.ConvertToUint64(), 8);
                auto* first = static_cast<const std::uint8_t*>(message->m_pData);
                data.insert(data.end(), first, first + message->m_cbSize);
                message->Release(); emit(133, 0, data);
            } else {
                const bool authorized = allowed(peer);
                message->Release();
                if (authorized) closePeer(peer);
                else SteamNetworkingMessages()->CloseSessionWithUser(identity(peer));
            }
        }
    }
};

static bool readInput(bh::InputFrames& buffer) {
    std::uint8_t chunk[65536];
    auto capacity = std::min(sizeof(chunk), buffer.capacity());
    if (!capacity) return true;
#ifdef _WIN32
    DWORD available = 0, read = 0; HANDLE input = GetStdHandle(STD_INPUT_HANDLE);
    if (!PeekNamedPipe(input, nullptr, 0, nullptr, &available, nullptr)) return false;
    if (!available) return true;
    if (!ReadFile(input, chunk, static_cast<DWORD>(std::min<std::size_t>(capacity, available)), &read, nullptr) || !read) return false;
    buffer.append(chunk, read);
#else
    auto count = ::read(STDIN_FILENO, chunk, capacity);
    if (!count) return false;
    if (count < 0) { if (errno == EAGAIN || errno == EINTR) return true; return false; }
    buffer.append(chunk, static_cast<std::size_t>(count));
#endif
    return true;
}

static bool steamContextReady() {
    if (!SteamUser()->BLoggedOn() || SteamUtils()->GetAppID() != bh::AppId) return false;
    const auto self = SteamUser()->GetSteamID();
    if (!self.IsValid() || !self.BIndividualAccount()) return false;
#ifdef BLOCKHARBOR_PRODUCTION_APP_ID
    if (!SteamApps()->BIsSubscribedApp(bh::AppId)) return false;
#endif
    return true;
}

static void emitReady() {
    Bytes ready;
#ifdef BLOCKHARBOR_PRODUCTION_APP_ID
    bh::append(ready, bh::ProductionProtocol, 2);
    bh::append(ready, bh::AppId, 4);
    bh::append(ready, SteamUtils()->GetAppID(), 4);
    bh::append(ready, SteamUser()->GetSteamID().ConvertToUint64(), 8);
    emit(138, 0, ready);
#else
    bh::append(ready, SteamUser()->GetSteamID().ConvertToUint64(), 8);
    emit(128, 0, ready);
#endif
}

int main(int argc, char** argv) {
    if (argc != 2 || std::strcmp(argv[1], bh::RequiredArgument) != 0) return 64;
#ifdef _WIN32
    if (GetFileType(GetStdHandle(STD_INPUT_HANDLE)) != FILE_TYPE_PIPE || GetFileType(GetStdHandle(STD_OUTPUT_HANDLE)) != FILE_TYPE_PIPE) return 64;
    _setmode(_fileno(stdin), _O_BINARY); _setmode(_fileno(stdout), _O_BINARY);
#else
    if (isatty(STDIN_FILENO) || isatty(STDOUT_FILENO)) return 64;
    signal(SIGPIPE, SIG_IGN);
    if (fcntl(STDIN_FILENO, F_SETFL, fcntl(STDIN_FILENO, F_GETFL) | O_NONBLOCK) < 0) return 70;
#endif
    if (!SteamAPI_Init()) { std::cerr << "Steamworks initialization failed.\n"; return 69; }
    if (!steamContextReady()) {
        SteamAPI_Shutdown(); return 69;
    }
    int result = 0;
    try {
        Adapter adapter;
        const auto initialUser = SteamUser()->GetSteamID();
        emitReady();
        bh::InputFrames input; bool running = true;
        while (running) {
            if (adapter.acceptsInput() && !readInput(input)) break;
            for (unsigned i = 0; adapter.acceptsInput() && i < 64; ++i) {
                Bytes packet;
                if (!input.next(packet)) break;
                running = adapter.command(packet);
                if (!running) break;
            }
            if (!steamContextReady() || SteamUser()->GetSteamID() != initialUser)
                throw std::runtime_error("Steam session ended");
            SteamAPI_RunCallbacks(); adapter.poll();
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        adapter.close();
    } catch (const std::exception&) {
        // Never emit raw SDK messages, peer data, tickets or invitation tokens.
        std::cerr << "Steam bridge stopped after a transport or IPC failure.\n";
        result = 70;
    }
    SteamAPI_Shutdown(); return result;
}
