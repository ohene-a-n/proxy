#define _GNU_SOURCE // for strcasestr and memmem on Linux
#include "llm.h"
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <errno.h>
#include <unistd.h>
#include <sys/socket.h>
#include <sys/time.h>

#define MAX_LIST 16
#define MAX_SUMMARIZER_REPLY (64L * 1024 * 1024)  // refuse anything bigger

// Set once by llm_init before threads start, then only read: thread-safe.
static char *summ_host;
static char *summ_port;
static int summ_timeout;
static char *llm_hosts[MAX_LIST];
static int n_hosts;
static char *llm_paths[MAX_LIST];
static int n_paths;

static const char *env_or(const char *name, const char *fallback) {
    const char *v = getenv(name);
    return v != NULL && *v != '\0' ? v : fallback;
}

// Splits "a,b,c" into out[], trimming spaces and skipping empty items.
static int split_list(const char *s, char **out) {
    int n = 0;
    char *copy = strdup(s);
    if (copy == NULL) return 0;
    char *save = NULL;
    for (char *item = strtok_r(copy, ",", &save); item != NULL && n < MAX_LIST;
         item = strtok_r(NULL, ",", &save)) {
        while (*item == ' ') item++;
        char *end = item + strlen(item);
        while (end > item && end[-1] == ' ') *--end = '\0';
        if (*item != '\0') out[n++] = strdup(item);
    }
    free(copy);
    return n;
}

void llm_init(void) {
    const char *addr = env_or("SUMMARIZER_ADDR", "127.0.0.1:8090");
    const char *colon = strrchr(addr, ':');
    if (colon != NULL) {
        summ_host = strndup(addr, colon - addr);
        summ_port = strdup(colon + 1);
    } else {
        summ_host = strdup(addr);
        summ_port = strdup("8090");
    }
    summ_timeout = atoi(env_or("SUMMARIZER_TIMEOUT", "30"));
    if (summ_timeout <= 0) summ_timeout = 30;
    n_hosts = split_list(env_or("LLM_HOSTS", "api.openai.com,api.anthropic.com"), llm_hosts);
    n_paths = split_list(env_or("LLM_PATHS",
                                "/v1/chat/completions,/v1/messages,/v1/responses"),
                         llm_paths);

    printf("[llm] summarizer at %s:%s (timeout %ds), watching %d host(s), %d path(s)\n",
           summ_host, summ_port, summ_timeout, n_hosts, n_paths);
    fflush(stdout);
}

static void llm_log(const char *host, const char *path, const char *fmt, ...)
    __attribute__((format(printf, 3, 4)));

static void llm_log(const char *host, const char *path, const char *fmt, ...) {
    flockfile(stdout);
    printf("[llm] %s%s: ", host, path);
    va_list ap;
    va_start(ap, fmt);
    vprintf(fmt, ap);
    va_end(ap);
    printf("\n");
    fflush(stdout);
    funlockfile(stdout);
}

static bool in_list(const char *s, size_t len, char **list, int n) {
    for (int i = 0; i < n; i++) {
        if (strlen(list[i]) == len && strncasecmp(s, list[i], len) == 0) return true;
    }
    return false;
}

// Pulls the path out of the request line, for both origin-form
// ("POST /v1/messages HTTP/1.1") and absolute-form
// ("POST http://host:port/v1/messages HTTP/1.1"). Returns a malloc'd string
// without the query, or NULL if this is not a POST.
static char *post_path(const char *header) {
    if (strncmp(header, "POST ", 5) != 0) return NULL;
    const char *target = header + 5;
    const char *end = strpbrk(target, " \r\n");
    if (end == NULL) return NULL;

    if (strncasecmp(target, "http://", 7) == 0) {
        const char *slash = memchr(target + 7, '/', end - (target + 7));
        if (slash == NULL) return strdup("/");
        target = slash;
    }
    const char *query = memchr(target, '?', end - target);
    if (query != NULL) end = query;
    return strndup(target, end - target);
}

// Has the request got a header (case-insensitive name, e.g. "Content-Encoding")?
static bool has_header(const char *header, const char *name) {
    char needle[64];
    snprintf(needle, sizeof(needle), "\r\n%s:", name);
    return strcasestr(header, needle) != NULL;
}

static int connect_summarizer(void) {
    HeaderInfo info = { .host_url = summ_host, .port = summ_port };
    int fd = connect_to_server(&info);
    if (fd < 0) return -1;
    struct timeval tv = { .tv_sec = summ_timeout, .tv_usec = 0 };
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
    return fd;
}

static bool send_to_summarizer(int fd, const char *host, const char *path,
                               const char *body, size_t len) {
    char head[1024];
    int n = snprintf(head, sizeof(head),
                     "POST /compress HTTP/1.0\r\n"
                     "Host: %s:%s\r\n"
                     "Content-Type: application/json\r\n"
                     "X-LLM-Host: %s\r\n"
                     "X-LLM-Path: %s\r\n"
                     "Content-Length: %zu\r\n"
                     "Connection: close\r\n\r\n",
                     summ_host, summ_port, host, path, len);
    if (n < 0 || n >= (int)sizeof(head)) return false;  // absurdly long host/path
    return write_all(fd, head, n) && write_all(fd, body, len);
}

// Reads the summarizer's whole reply (it closes the connection when done).
// Returns a malloc'd, NUL-terminated buffer, or NULL on error or timeout.
static char *read_reply(int fd, size_t *out_len) {
    size_t cap = 8192, len = 0;
    char *buf = malloc(cap);
    if (buf == NULL) return NULL;
    while (1) {
        if (len + 1 >= cap) {
            if (cap >= MAX_SUMMARIZER_REPLY) break;
            cap *= 2;
            char *bigger = realloc(buf, cap);
            if (bigger == NULL) break;
            buf = bigger;
        }
        ssize_t n = read(fd, buf + len, cap - len - 1);
        if (n == 0) {  // summarizer closed: reply complete
            buf[len] = '\0';
            *out_len = len;
            return buf;
        }
        if (n < 0) {
            if (errno == EINTR) continue;
            break;  // includes EAGAIN: the timeout ran out
        }
        len += n;
    }
    free(buf);
    return NULL;
}

// Parses the summarizer's reply. On 200 with a usable body, returns a malloc'd
// copy of the body and sets *new_len; otherwise NULL (sets *why for the log).
static char *parse_reply(char *reply, size_t len, size_t *new_len, const char **why) {
    int status = -1;
    if (strncmp(reply, "HTTP/", 5) == 0) {
        const char *space = strchr(reply, ' ');
        if (space != NULL) status = atoi(space + 1);
    }
    if (status == 204) { *why = "summarizer left it unchanged"; return NULL; }
    if (status != 200) { *why = "summarizer returned an error"; return NULL; }

    char *end = memmem(reply, len, "\r\n\r\n", 4);
    if (end == NULL) { *why = "summarizer reply has no header end"; return NULL; }
    char *body = end + 4;
    size_t body_len = reply + len - body;

    // If it gave a Content-Length, make sure we got all of it.
    *end = '\0';  // limit the header search to the headers
    char *cl = strcasestr(reply, "\r\nContent-Length:");
    bool short_read = cl != NULL && strtoul(cl + 17, NULL, 10) != body_len;
    *end = '\r';
    if (short_read) { *why = "summarizer reply was cut short"; return NULL; }
    if (body_len == 0) { *why = "summarizer returned an empty body"; return NULL; }

    char *copy = malloc(body_len);
    if (copy == NULL) { *why = "out of memory"; return NULL; }
    memcpy(copy, body, body_len);
    *new_len = body_len;
    return copy;
}

// Rewrites the Content-Length value in conn's header to len. Leaves the header
// untouched and returns false if it has no Content-Length or memory runs out.
static bool set_content_length(ConnectionInfo *conn, size_t len) {
    char *h = conn->header;
    char *field = strcasestr(h, "\r\nContent-Length:");
    if (field == NULL) return false;
    char *value = field + 17;  // just past the colon
    char *eol = strstr(value, "\r\n");
    if (eol == NULL) return false;

    char num[32];
    int num_len = snprintf(num, sizeof(num), " %zu", len);
    size_t before = value - h;
    size_t after = conn->tool.h_offset - (eol - h);  // from eol to end of headers
    size_t total = before + num_len + after;

    char *out = malloc(total + 1);
    if (out == NULL) return false;
    memcpy(out, h, before);
    memcpy(out + before, num, num_len);
    memcpy(out + before + num_len, eol, after);
    out[total] = '\0';

    free(conn->header);
    conn->header = out;
    conn->tool.h_offset = total;
    conn->tool.h_buf_size = total + 1;
    return true;
}

void llm_maybe_compress(ConnectionInfo *client, const char *host) {
    if (host == NULL || client->header == NULL || n_hosts == 0) return;
    if (!in_list(host, strlen(host), llm_hosts, n_hosts)) return;

    char *path = post_path(client->header);
    if (path == NULL) return;
    if (!in_list(path, strlen(path), llm_paths, n_paths)) {
        free(path);
        return;
    }

    size_t old_len = client->tool.b_offset;
    // Only plain Content-Length JSON bodies: a chunked or compressed body
    // would need decoding first, so let those through untouched.
    if (old_len == 0 || client->tool.is_chunked ||
        has_header(client->header, "Content-Encoding")) {
        llm_log(host, path, "body is empty, chunked or encoded; forwarding unchanged");
        free(path);
        return;
    }

    const char *why = NULL;
    char *new_body = NULL;
    size_t new_len = 0;

    int fd = connect_summarizer();
    if (fd < 0) {
        why = "summarizer unreachable";
    } else {
        size_t reply_len = 0;
        char *reply = NULL;
        if (!send_to_summarizer(fd, host, path, client->body, old_len)) {
            why = "could not send to summarizer";
        } else if ((reply = read_reply(fd, &reply_len)) == NULL) {
            why = "no reply from summarizer (timeout or error)";
        } else {
            new_body = parse_reply(reply, reply_len, &new_len, &why);
        }
        free(reply);
        close(fd);
    }

    if (new_body != NULL && !set_content_length(client, new_len)) {
        why = "request has no Content-Length to rewrite";
        free(new_body);
        new_body = NULL;
    }

    if (new_body == NULL) {
        llm_log(host, path, "%s; forwarding %zu bytes unchanged", why, old_len);
        free(path);
        return;
    }

    free(client->body);
    client->body = new_body;
    client->tool.b_offset = new_len;
    client->tool.b_buf_size = new_len;
    llm_log(host, path, "compressed %zu -> %zu bytes (%.1f%% of original)",
            old_len, new_len, 100.0 * new_len / old_len);
    free(path);
}
