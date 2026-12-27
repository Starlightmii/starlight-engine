// starlight_asr_native.cpp — Zero-dependency C++20 drop-in HTTP server for Starlight ASR (:8780)
// Replaces engines/asr_service Python FastAPI wrapper (~146 MiB RSS) with a <2 MiB native binary.
// Routes:
//   GET  /health/live
//   GET  /health/ready
//   POST /v1/audio/transcriptions  (multipart/form-data "file" or raw WAV body)
//
// Build: g++ -O3 -std=c++20 -pthread -Wall -Wextra starlight_asr_native.cpp -o starlight-asr-native

#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

#include <atomic>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>
#include <thread>
#include <vector>

static std::atomic<bool> g_stop{false};
static std::string g_bin_path;
static std::string g_model_path;
static int g_threads = 4;

static void on_signal(int) { g_stop = true; }

static std::string json_escape(const std::string &s) {
    std::string out;
    out.reserve(s.size() + 16);
    for (unsigned char c : s) {
        switch (c) {
            case '"':  out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\n': out += "\\n";  break;
            case '\r': out += "\\r";  break;
            case '\t': out += "\\t";  break;
            default:
                if (c >= 0x20) out.push_back(static_cast<char>(c));
        }
    }
    return out;
}

static std::string trim(const std::string &s) {
    size_t a = s.find_first_not_of(" \t\r\n");
    if (a == std::string::npos) return "";
    size_t b = s.find_last_not_of(" \t\r\n");
    return s.substr(a, b - a + 1);
}

static void send_http(int fd, int code, const char *status, const std::string &body) {
    std::ostringstream oss;
    oss << "HTTP/1.1 " << code << " " << status << "\r\n"
        << "Content-Type: application/json\r\n"
        << "Content-Length: " << body.size() << "\r\n"
        << "Connection: close\r\n\r\n"
        << body;
    std::string resp = oss.str();
    const char *p = resp.data();
    size_t left = resp.size();
    while (left > 0) {
        ssize_t n = send(fd, p, left, MSG_NOSIGNAL);
        if (n <= 0) break;
        p += n;
        left -= static_cast<size_t>(n);
    }
}

static std::string extract_multipart_file(const std::string &headers, const std::string &body) {
    auto pos = headers.find("boundary=");
    if (pos == std::string::npos) return body;
    pos += 9;
    size_t end = headers.find_first_of(";\r\n ", pos);
    std::string boundary = "--" + headers.substr(pos, end - pos);
    if (boundary.size() >= 2 && boundary[2] == '"') {
        boundary.erase(2, 1);
        if (!boundary.empty() && boundary.back() == '"') boundary.pop_back();
    }
    size_t p = body.find(boundary);
    while (p != std::string::npos) {
        size_t part_start = p + boundary.size();
        if (body.compare(part_start, 2, "--") == 0) break;
        if (body.compare(part_start, 2, "\r\n") == 0) part_start += 2;
        size_t hdr_end = body.find("\r\n\r\n", part_start);
        if (hdr_end == std::string::npos) break;
        std::string part_hdr = body.substr(part_start, hdr_end - part_start);
        size_t data_start = hdr_end + 4;
        size_t next_b = body.find("\r\n" + boundary, data_start);
        if (next_b == std::string::npos) break;
        if (part_hdr.find("name=\"file\"") != std::string::npos ||
            part_hdr.find("filename=") != std::string::npos) {
            return body.substr(data_start, next_b - data_start);
        }
        p = next_b + 2;
    }
    return body;
}

static std::string run_transcribe(const std::string &wav_path, double &elapsed_ms) {
    auto t0 = std::chrono::steady_clock::now();
    std::string cmd = "\"" + g_bin_path + "\" -m \"" + g_model_path + "\" \"" + wav_path + "\" 2>/dev/null";
    FILE *pipe = popen(cmd.c_str(), "r");
    if (!pipe) return "";
    std::string out;
    char buf[4096];
    while (size_t n = fread(buf, 1, sizeof(buf), pipe)) {
        out.append(buf, n);
    }
    pclose(pipe);
    auto t1 = std::chrono::steady_clock::now();
    elapsed_ms = std::chrono::duration<double, std::milli>(t1 - t0).count();

    // Parse "text: ..." line if transcribe-cli prints structured output, else raw trimmed stdout
    std::istringstream iss(out);
    std::string line, text_line;
    while (std::getline(iss, line)) {
        auto pos = line.find("text:");
        if (pos != std::string::npos) {
            text_line = trim(line.substr(pos + 5));
        }
    }
    return text_line.empty() ? trim(out) : text_line;
}

static void handle_client(int fd) {
    struct timeval tv{15, 0};
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));

    std::string req;
    req.reserve(65536);
    char buf[8192];
    size_t hdr_end = std::string::npos;
    size_t content_len = 0;

    while (true) {
        ssize_t n = recv(fd, buf, sizeof(buf), 0);
        if (n <= 0) break;
        req.append(buf, static_cast<size_t>(n));
        if (hdr_end == std::string::npos) {
            hdr_end = req.find("\r\n\r\n");
            if (hdr_end != std::string::npos) {
                std::string hdrs = req.substr(0, hdr_end);
                for (auto &c : hdrs) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
                auto cl = hdrs.find("content-length:");
                if (cl != std::string::npos) {
                    content_len = std::strtoull(hdrs.c_str() + cl + 15, nullptr, 10);
                }
            }
        }
        if (hdr_end != std::string::npos && req.size() >= hdr_end + 4 + content_len) break;
        if (req.size() > 64 * 1024 * 1024) break;
    }

    if (hdr_end == std::string::npos) {
        close(fd);
        return;
    }

    std::string headers = req.substr(0, hdr_end);
    std::string body = req.substr(hdr_end + 4, content_len);
    std::istringstream first_line(headers.substr(0, headers.find("\r\n")));
    std::string method, path;
    first_line >> method >> path;

    if (method == "GET" && path == "/health/live") {
        send_http(fd, 200, "OK", "{\"status\":\"ok\",\"runtime\":\"cpp20-native\"}");
    } else if (method == "GET" && path == "/health/ready") {
        bool ready = (access(g_bin_path.c_str(), X_OK) == 0 && access(g_model_path.c_str(), R_OK) == 0);
        std::ostringstream oss;
        oss << "{\"state\":\"" << (ready ? "ready" : "not_ready")
            << "\",\"engine\":\"granite-native\",\"device\":\"cpu\",\"vram_mib\":0.0}";
        send_http(fd, ready ? 200 : 503, ready ? "OK" : "Service Unavailable", oss.str());
    } else if (method == "POST" && path.rfind("/v1/audio/transcriptions", 0) == 0) {
        std::string audio = extract_multipart_file(headers, body);
        char tmpl[] = "/tmp/starlight_asr_XXXXXX.wav";
        int tmpfd = mkstemps(tmpl, 4);
        if (tmpfd < 0) {
            send_http(fd, 500, "Internal Server Error", "{\"error\":\"mkstemps failed\"}");
            close(fd);
            return;
        }
        ssize_t written = write(tmpfd, audio.data(), audio.size());
        close(tmpfd);
        (void)written;

        double elapsed_ms = 0.0;
        std::string text = run_transcribe(tmpl, elapsed_ms);
        unlink(tmpl);

        std::ostringstream oss;
        oss << "{\"text\":\"" << json_escape(text)
            << "\",\"elapsed_ms\":" << elapsed_ms << ",\"engine\":\"granite-native\"}";
        send_http(fd, 200, "OK", oss.str());
    } else {
        send_http(fd, 404, "Not Found", "{\"error\":\"not_found\"}");
    }
    close(fd);
}

int main(int argc, char **argv) {
    int port = 8780;
    const char *home = std::getenv("HOME");
    std::string base = home ? std::string(home) + "/.local/share/starlight-asr" : ".";
    g_bin_path = base + "/bin/transcribe-cli";
    g_model_path = base + "/models/granite-speech-5.0-470m-turboctc-Q4_K_M.gguf";

    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--port" && i + 1 < argc) port = std::atoi(argv[++i]);
        else if (a == "--bin" && i + 1 < argc) g_bin_path = argv[++i];
        else if (a == "--model" && i + 1 < argc) g_model_path = argv[++i];
        else if (a == "--threads" && i + 1 < argc) g_threads = std::atoi(argv[++i]);
    }

    std::signal(SIGINT, on_signal);
    std::signal(SIGTERM, on_signal);

    int srv = socket(AF_INET, SOCK_STREAM, 0);
    int yes = 1;
    setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = htons(static_cast<uint16_t>(port));
    if (bind(srv, reinterpret_cast<sockaddr *>(&addr), sizeof(addr)) != 0 || listen(srv, 32) != 0) {
        std::perror("bind/listen");
        return 1;
    }

    std::cout << "[starlight-asr-native] listening on 127.0.0.1:" << port
              << " bin=" << g_bin_path << " threads=" << g_threads << std::endl;

    while (!g_stop) {
        fd_set rfds;
        FD_ZERO(&rfds);
        FD_SET(srv, &rfds);
        timeval tv{0, 250000};
        if (select(srv + 1, &rfds, nullptr, nullptr, &tv) > 0) {
            int cfd = accept(srv, nullptr, nullptr);
            if (cfd >= 0) std::thread(handle_client, cfd).detach();
        }
    }
    close(srv);
    return 0;
}
