#pragma once

#include <array>
#include <cstdint>
#include <stdexcept>
#include <string>
#include <vector>

namespace bhroom {
using Bytes = std::vector<std::uint8_t>;
using Nonce = std::array<std::uint8_t, 32>;
constexpr std::uint8_t Protocol = 1;
constexpr std::uint32_t AppId = 480;
// The Steam connect string is an inert version marker shared by the dialog
// and manual picker. Never accept or relay arbitrary launch arguments.
constexpr char InvitePrefix[] = "blockharbor-r17-";
constexpr int Channel = 37382;
constexpr std::size_t MaxIpc = 70 * 1024;
constexpr std::size_t MaxFrame = 65536;
constexpr std::size_t Header = 146;
constexpr std::size_t MaxPacket = Header + MaxFrame;
constexpr std::size_t MaxPeers = 8;
constexpr std::size_t MaxFriends = 256;

inline std::uint64_t number(const Bytes& data, std::size_t at, std::size_t size) {
    if (!size || size > 8 || at > data.size() || size > data.size() - at)
        throw std::runtime_error("invalid-integer");
    std::uint64_t value = 0;
    for (std::size_t index = 0; index < size; ++index) value = (value << 8) | data[at + index];
    return value;
}

inline void append(Bytes& data, std::uint64_t value, std::size_t size) {
    if (!size || size > 8) throw std::runtime_error("invalid-integer");
    for (std::size_t index = size; index; --index)
        data.push_back(static_cast<std::uint8_t>(value >> ((index - 1) * 8)));
}

inline bool empty(const Nonce& value) {
    for (auto byte : value) if (byte) return false;
    return true;
}

inline Nonce nonce(const Bytes& data, std::size_t at) {
    if (at > data.size() || 32 > data.size() - at) throw std::runtime_error("invalid-nonce");
    Nonce value{};
    for (std::size_t index = 0; index < value.size(); ++index) value[index] = data[at + index];
    return value;
}

inline void append(Bytes& data, const Nonce& value) { data.insert(data.end(), value.begin(), value.end()); }

inline Bytes envelope(std::uint8_t kind, std::uint32_t request, const Bytes& body = {}) {
    if (body.size() > MaxIpc - 5) throw std::runtime_error("ipc-size");
    Bytes result;
    append(result, body.size() + 5, 4);
    result.push_back(kind);
    append(result, request, 4);
    result.insert(result.end(), body.begin(), body.end());
    return result;
}

class InputFrames {
    Bytes bytes_;
public:
    std::size_t capacity() const { return MaxIpc + 4 - bytes_.size(); }
    void append(const std::uint8_t* data, std::size_t size) {
        if (size > capacity()) throw std::runtime_error("ipc-capacity");
        bytes_.insert(bytes_.end(), data, data + size);
    }
    bool next(Bytes& packet) {
        if (bytes_.size() < 4) return false;
        auto size = static_cast<std::size_t>(number(bytes_, 0, 4));
        if (size < 5 || size > MaxIpc) throw std::runtime_error("ipc-size");
        if (bytes_.size() < size + 4) return false;
        auto last = bytes_.begin() + static_cast<std::ptrdiff_t>(size + 4);
        packet.assign(bytes_.begin() + 4, last);
        bytes_.erase(bytes_.begin(), last);
        return true;
    }
};

enum class Kind : std::uint8_t { Hello = 1, Ready = 2, Data = 3, Close = 4 };

struct Packet {
    Kind kind;
    Nonce session;
    Nonce challenge;
    Nonce targetSession;
    Nonce targetChallenge;
    std::uint64_t token;
    Bytes body;
};

inline Bytes packet(const Packet& value) {
    const bool data = value.kind == Kind::Data;
    if (empty(value.session) || empty(value.challenge)
            || (data ? (!value.token || value.body.empty() || value.body.size() > MaxFrame) : (value.token || !value.body.empty())))
        throw std::runtime_error("packet-fields");
    if (value.kind == Kind::Hello) {
        if (!empty(value.targetSession) || !empty(value.targetChallenge)) throw std::runtime_error("hello-target");
    } else if (value.kind == Kind::Ready || value.kind == Kind::Data || value.kind == Kind::Close) {
        if (empty(value.targetSession) || empty(value.targetChallenge)) throw std::runtime_error("packet-target");
    } else throw std::runtime_error("packet-kind");
    Bytes result{'B', 'H', 'R', 'S', Protocol, static_cast<std::uint8_t>(value.kind)};
    append(result, value.session);
    append(result, value.challenge);
    append(result, value.targetSession);
    append(result, value.targetChallenge);
    append(result, value.token, 8);
    append(result, value.body.size(), 4);
    result.insert(result.end(), value.body.begin(), value.body.end());
    return result;
}

inline bool namespaceMatches(const Bytes& value) {
    return value.size() >= 5 && value[0] == 'B' && value[1] == 'H' && value[2] == 'R'
        && value[3] == 'S' && value[4] == Protocol;
}

inline Packet decode(const Bytes& value) {
    if (!namespaceMatches(value) || value.size() < Header || value.size() > MaxPacket)
        throw std::runtime_error("packet-size");
    auto size = static_cast<std::size_t>(number(value, Header - 4, 4));
    if (size > MaxFrame || value.size() != Header + size) throw std::runtime_error("packet-size");
    Packet result{static_cast<Kind>(value[5]), nonce(value, 6), nonce(value, 38), nonce(value, 70), nonce(value, 102),
                  number(value, 134, 8), Bytes(value.begin() + static_cast<std::ptrdiff_t>(Header), value.end())};
    packet(result); // One validation contract for incoming and outgoing fields.
    return result;
}
}
