#pragma once
#include <cstdint>
#include <stdexcept>
#include <string>
#include <vector>

namespace bh {
using Bytes = std::vector<std::uint8_t>;
constexpr std::size_t MaxIpc = 65536;
constexpr std::size_t MaxPacket = 16432;
constexpr std::uint32_t DevelopmentAppId = 480;
#ifdef BLOCKHARBOR_PRODUCTION_APP_ID
static_assert(BLOCKHARBOR_PRODUCTION_APP_ID > 0 && BLOCKHARBOR_PRODUCTION_APP_ID < 0x100000000ULL
              && BLOCKHARBOR_PRODUCTION_APP_ID != DevelopmentAppId,
              "A production build requires a distinct assigned App ID");
constexpr bool Production = true;
constexpr std::uint32_t AppId = BLOCKHARBOR_PRODUCTION_APP_ID;
constexpr std::uint16_t ProductionProtocol = 1;
constexpr int Channel = 37382;
inline const std::string NamespaceValue = "blockharbor-bridge-production-v1:" + std::to_string(AppId);
inline const char* Namespace = NamespaceValue.c_str();
constexpr const char* RequiredArgument = "--production";
#else
constexpr bool Production = false;
constexpr std::uint32_t AppId = DevelopmentAppId;
constexpr int Channel = 37381;
constexpr const char* Namespace = "blockharbor-bridge-dev-v1";
constexpr const char* RequiredArgument = "--development-480";
#endif

inline std::uint64_t number(const Bytes& b, std::size_t at, std::size_t count) {
    if (count > 8 || at > b.size() || count > b.size() - at) throw std::runtime_error("invalid IPC field");
    std::uint64_t value = 0;
    for (std::size_t i = 0; i < count; ++i) value = (value << 8) | b[at + i];
    return value;
}
inline void append(Bytes& b, std::uint64_t value, std::size_t count) {
    if (count > 8) throw std::runtime_error("invalid integer width");
    for (std::size_t i = count; i; --i) b.push_back(static_cast<std::uint8_t>(value >> ((i - 1) * 8)));
}
inline Bytes envelope(std::uint8_t kind, std::uint32_t request, const Bytes& payload = {}) {
    if (payload.size() > MaxIpc - 5) throw std::runtime_error("IPC payload too large");
    Bytes out;
    append(out, payload.size() + 5, 4);
    out.push_back(kind);
    append(out, request, 4);
    out.insert(out.end(), payload.begin(), payload.end());
    return out;
}
class InputFrames {
    Bytes input_;
public:
    std::size_t capacity() const { return MaxIpc + 4 - input_.size(); }
    void append(const std::uint8_t* data, std::size_t count) {
        if (count > capacity()) throw std::runtime_error("IPC buffer limit");
        input_.insert(input_.end(), data, data + count);
    }
    bool next(Bytes& output) {
        if (input_.size() < 4) return false;
        auto size = static_cast<std::size_t>(number(input_, 0, 4));
        if (size < 5 || size > MaxIpc) throw std::runtime_error("invalid IPC frame size");
        if (input_.size() < size + 4) return false;
        auto end = input_.begin() + static_cast<std::ptrdiff_t>(size + 4);
        output.assign(input_.begin() + 4, end); input_.erase(input_.begin(), end);
        return true;
    }
};
inline std::string hex(const Bytes& bytes) {
    const char* alphabet = "0123456789abcdef";
    std::string out;
    for (auto value : bytes) { out += alphabet[value >> 4]; out += alphabet[value & 15]; }
    return out;
}
inline Bytes nonce(const char* text) {
    if (!text || std::char_traits<char>::length(text) != 64) throw std::runtime_error("invalid room nonce");
    auto digit = [](char ch) -> unsigned {
        if (ch >= '0' && ch <= '9') return static_cast<unsigned>(ch - '0');
        if (ch >= 'a' && ch <= 'f') return static_cast<unsigned>(ch - 'a' + 10);
        throw std::runtime_error("invalid room nonce");
    };
    Bytes out;
    for (unsigned i = 0; i < 64; i += 2) out.push_back(static_cast<std::uint8_t>(digit(text[i]) * 16 + digit(text[i + 1])));
    return out;
}
}
