// SDK-free tests of the exact framing code used by the native helper.
#include "wire.hpp"
#include <algorithm>
#include <chrono>
#include <iostream>

static void require(bool value) { if (!value) throw std::runtime_error("wire self-test failed"); }

int main() {
    try {
        auto frame = bh::envelope(5, 17, bh::Bytes{0, 1, 255});
        bh::InputFrames input; bh::Bytes packet;
        for (std::size_t i = 0; i < frame.size(); ++i) {
            input.append(frame.data() + i, 1);
            if (i + 1 < frame.size()) require(!input.next(packet));
        }
        require(input.next(packet)); require(packet[0] == 5 && bh::number(packet, 1, 4) == 17);
        require(packet[5] == 0 && packet[6] == 1 && packet[7] == 255 && !input.next(packet));
        for (auto length : {0u, 4u, 65537u, 0xffffffffu}) {
            bh::InputFrames invalid; bh::Bytes header; bh::append(header, length, 4);
            invalid.append(header.data(), header.size()); bool rejected = false;
            try { invalid.next(packet); } catch (const std::runtime_error&) { rejected = true; }
            require(rejected);
        }
        bh::Bytes token(32, 171); require(bh::nonce(bh::hex(token).c_str()) == token);
        bool rejected = false;
        try { bh::nonce("short"); } catch (const std::runtime_error&) { rejected = true; }
        require(rejected);
        // Exercise the real parser with bounded 64 KiB reads, fragmented frame
        // boundaries and many packets. This is not a Steam/network benchmark.
        auto payload = bh::Bytes(16432, 9); auto large = bh::envelope(5, 0, payload);
        bh::Bytes source;
        for (unsigned i = 0; i < 1024; ++i) source.insert(source.end(), large.begin(), large.end());
        auto started = std::chrono::steady_clock::now(); std::size_t at = 0, count = 0, iterations = 0;
        while (at < source.size()) {
            auto size = std::min({std::size_t{65536}, input.capacity(), source.size() - at});
            require(size > 0); input.append(source.data() + at, size); at += size; ++iterations;
            for (unsigned budget = 0; budget < 64 && input.next(packet); ++budget) {
                require(packet.size() == payload.size() + 5 && packet.back() == 9); ++count;
            }
        }
        while (input.next(packet)) ++count;
        require(count == 1024 && iterations < 400 && input.capacity() == bh::MaxIpc + 4);
        auto milliseconds = std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::steady_clock::now() - started).count() / 1000.0;
        std::cout << "{\"scope\":\"SDK-free wire parser\",\"frames\":" << count
                  << ",\"bytes\":" << source.size() << ",\"readIterations\":" << iterations
                  << ",\"milliseconds\":" << milliseconds << "}\n";
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n'; return 1;
    }
}
