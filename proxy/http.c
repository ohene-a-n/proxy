#define _GNU_SOURCE // for strcasestr and memmem on Linux
#include "http.h"
#include <openssl/err.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <errno.h>
#include <unistd.h>
#include <sys/types.h>
#include <sys/socket.h>
#include <stdio.h>
#include <stdbool.h>
#include <netinet/in.h>
#include <netdb.h>
#include <arpa/inet.h>
#include <limits.h>
#include <ctype.h>

static bool conn_closed(ssize_t n) {
    if (n == 0) return true;
    return n < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR;
}

static ssize_t conn_input(ConnectionInfo *conn, char *buf, size_t n, bool peek) {
    if (conn->ssl == NULL) {
        return peek ? recv(conn->fd, buf, n, MSG_PEEK) : read(conn->fd, buf, n);
    }
    while (1) {
        ERR_clear_error();
        int r = peek ? SSL_peek(conn->ssl, buf, (int)n) : SSL_read(conn->ssl, buf, (int)n);
        if (r > 0) return r;
        int err = SSL_get_error(conn->ssl, r);
        // got a non-data record (e.g. a session ticket): data is still coming, so
        // read again. Safe here because this thread is waiting for this message.
        if (err == SSL_ERROR_WANT_READ || err == SSL_ERROR_WANT_WRITE) continue;
        if (err == SSL_ERROR_ZERO_RETURN) return 0;  // clean TLS close
        errno = EIO;  // anything else: treat as a dead connection
        return -1;
    }
}

// Writes all len bytes to conn, encrypting through TLS if conn has it.
bool conn_write(ConnectionInfo *conn, const char *buf, size_t len) {
    if (conn->ssl == NULL) return write_all(conn->fd, buf, len);
    while (len > 0) {
        int n = SSL_write(conn->ssl, buf, len > INT_MAX ? INT_MAX : (int)len);
        if (n <= 0) return false;
        buf += n;
        len -= n;
    }
    return true;
}

// Status code of a response header ("HTTP/1.1 304 ..." -> 304), or -1 for a request.
static int status_of(const char *header) {
    if (strncmp(header, "HTTP/", 5) != 0) return -1;
    const char *space = strchr(header, ' ');
    return space != NULL ? atoi(space + 1) : -1;
}

int response_status(ConnectionInfo *conn) {
    return conn->header != NULL ? status_of(conn->header) : -1;
}

static void free_buffers(ConnectionInfo *conn) {
    free(conn->header);
    free(conn->body);
    conn->header = NULL;
    conn->body = NULL;
}

// True if the buffer ends with the blank line that ends HTTP headers.
static bool is_terminated(char *buffer, size_t size) {
    if(size < 4) return false;
    return buffer[size - 1] == '\n' &&
       buffer[size - 2] == '\r' &&
       buffer[size - 3] == '\n' &&
       buffer[size - 4] == '\r';
}

static bool read_header(ConnectionInfo *conn) {
    ReaderTools *tool = &conn->tool;
    char trans_buf[TRANS_BUF_SIZE];  // local: each thread gets its own copy
    ssize_t n = conn_input(conn, trans_buf, TRANS_BUF_SIZE, true);
    bool header_complete = false;
    int used = 0;
    if (conn_closed(n)) {
        free_buffers(conn);
        return false;
    }
    while (tool->h_offset + n + 1 > tool->h_buf_size) {
        tool->h_buf_size *= 2;
        char *new_header = realloc(conn->header, tool->h_buf_size);
        if (new_header == NULL) {
            free_buffers(conn);
            return false;
        }
        conn->header = new_header;
    }
    for(int i = 0; i < n; i++) {
        conn->header[tool->h_offset++] = trans_buf[i];
        used++;
        if (is_terminated(conn->header, tool->h_offset)) {
            header_complete = true;
            conn->header[tool->h_offset] = '\0';
            break;
        }
    }
    if (used > 0 && conn_input(conn, trans_buf, used, false) != used) {
        free_buffers(conn);
        return false;
    }
    return header_complete;
}

static int read_into_body(ConnectionInfo *conn, int count) {
    ReaderTools *tool = &conn->tool;
    while (tool->b_offset + count > tool->b_buf_size) {
        tool->b_buf_size *= 2;
        char *new_body = realloc(conn->body, tool->b_buf_size);
        if (new_body == NULL) {
            free_buffers(conn);
            return -1;
        }
        conn->body = new_body;
    }
    ssize_t n = conn_input(conn, conn->body + tool->b_offset, count, false);
    if (conn_closed(n)) {
        free_buffers(conn);
        return -1;
    }
    if (n < 0) {
        return 0;
    }
    tool->b_offset += n;
    return n;
}

static void read_chunk_size(ConnectionInfo *conn) {
    ReaderTools *tool = &conn->tool;
    char trans_buf[TRANS_BUF_SIZE];  // local: each thread gets its own copy
    ssize_t n = conn_input(conn, trans_buf, TRANS_BUF_SIZE, true);
    bool line_complete = false;
    int used = n;
    if (conn_closed(n)) {
        free_buffers(conn);
        return;
    }
    if (n < 0) {
        return;
    }
    for (int i = 0; i < n; i++) {
        if (trans_buf[i] == '\n') {
            used = i + 1;
            line_complete = true;
            break;
        }
    }
    if (read_into_body(conn, used) <= 0 || !line_complete) {
        return;
    }

    // the line may have come in over several reads, so find where it starts
    int line_start = tool->b_offset - 1;
    while (line_start > 0 && conn->body[line_start - 1] != '\n') {
        line_start--;
    }
    char *end;
    long size = strtol(conn->body + line_start, &end, 16);
    if (end == conn->body + line_start || size < 0 || size > TRANS_BUF_SIZE * 100000L) {
        free_buffers(conn);
        return;
    }
    tool->bytes_needed = size + 2;
    tool->last_chunk = size == 0;
} 

static bool read_message(ConnectionInfo *conn) {
    ReaderTools *tool = &conn->tool;

    if (memmem(conn->header, tool->h_offset, "\r\n\r\n", 4) == NULL) {
        if (!read_header(conn)) {
            return false;
        }
        tool->is_chunked = strcasestr(conn->header, "\r\nTransfer-Encoding: chunked") != NULL;
        tool->last_chunk = false;
        tool->bytes_needed = 0;
        char *length = strcasestr(conn->header, "\r\nContent-Length:");
        if (!tool->is_chunked && length != NULL) {
            tool->bytes_needed = atoi(length + 17);
        }
        if (tool->bytes_needed < 0) {
            free_buffers(conn);
            return false;
        }

        int status = status_of(conn->header);
        if (tool->no_body || (status >= 100 && status < 200) ||
            status == 204 || status == 304) {
            tool->is_chunked = false;
            tool->bytes_needed = 0;
        }
        return !tool->is_chunked && tool->bytes_needed == 0;
    }

    if (tool->is_chunked && tool->bytes_needed == 0) {
        read_chunk_size(conn);
        return false;
    }

    int to_read = tool->bytes_needed < TRANS_BUF_SIZE ? tool->bytes_needed : TRANS_BUF_SIZE;
    int n = read_into_body(conn, to_read);
    if (n <= 0) {
        return false;
    }
    tool->bytes_needed -= n;
    return tool->bytes_needed == 0 && (!tool->is_chunked || tool->last_chunk);
}

bool read_full_message(ConnectionInfo *conn) {
    conn->tool.h_offset = 0;
    conn->tool.b_offset = 0;
    while(!read_message(conn)) {
        if(conn->header == NULL) return false;
    }
    return true;
}

void free_header_info(HeaderInfo *info) {
    if (info == NULL) return;
    free(info->method);
    free(info->host_url);
    free(info->port);
    free(info->resource_path);
    free(info);
}

static bool split_host_port(HeaderInfo *info, char *start, size_t len, const char *default_port) {
    char *colon = memchr(start, ':', len);
    size_t host_len = colon != NULL ? (size_t)(colon - start) : len;
    if (host_len == 0) return false;

    info->host_url = strndup(start, host_len);
    if (colon != NULL) {
        size_t port_len = len - host_len - 1;
        if (port_len == 0) return false;
        info->port = strndup(colon + 1, port_len);
    } else {
        info->port = strdup(default_port);
    }
    return info->host_url != NULL && info->port != NULL;
}

HeaderInfo *parse_header(ConnectionInfo *conn) {
    char *line = conn->header;
    char *line_end = strstr(line, "\r\n");
    if (line_end == NULL) return NULL;

    char *space1 = memchr(line, ' ', line_end - line);
    if (space1 == NULL) return NULL;
    char *target = space1 + 1;
    char *space2 = memchr(target, ' ', line_end - target);
    if (space2 == NULL || space2 == target) return NULL;

    HeaderInfo *info = calloc(1, sizeof(HeaderInfo));
    if (info == NULL) return NULL;
    info->method = strndup(line, space1 - line);
    if (info->method == NULL) {
        free_header_info(info);
        return NULL;
    }

    if (strcmp(info->method, "CONNECT") == 0) {
        if (!split_host_port(info, target, space2 - target, "443")) {
            free_header_info(info);
            return NULL;
        }
        return info;
    }

    if (strncasecmp(target, "http://", 7) != 0) {
        free_header_info(info);
        return NULL;
    }
    char *host = target + 7;
    char *slash = memchr(host, '/', space2 - host);
    char *host_end = slash != NULL ? slash : space2;

    if (slash != NULL) {
        info->resource_path = strndup(slash, space2 - slash);
    } else {
        info->resource_path = strdup("/");
    }
    if (info->resource_path == NULL || !split_host_port(info, host, host_end - host, "80")) {
        free_header_info(info);
        return NULL;
    }
    return info;
}

int connect_to_server(HeaderInfo *info) {

    struct addrinfo hints;
    struct addrinfo *result;

    memset(&hints, 0, sizeof(hints));

    hints.ai_family = AF_INET;
    hints.ai_socktype = SOCK_STREAM;

    int status = getaddrinfo(info->host_url, info->port, &hints, &result);

    if (status != 0) {
        perror("Error looking up server IP");
        return -1;
    }

    int server_fd = socket(result->ai_family, result->ai_socktype, result->ai_protocol);

    if (server_fd < 0) {
        perror("ERROR opening socket");
        freeaddrinfo(result);
        return -1;
    }

    if (connect(server_fd, result->ai_addr, result->ai_addrlen) < 0) {
        perror("connect");
        close(server_fd);
        freeaddrinfo(result);
        return -1;
    }

    freeaddrinfo(result);

    return server_fd;
}

bool forward_request(ConnectionInfo *conn, HeaderInfo *info) {
    char *line_end = strstr(conn->header, "\r\n");
    char *version = line_end;
    while (*(version - 1) != ' ') {
        version--;
    }
    size_t rest_len = conn->header + conn->tool.h_offset - version;

    return write_all(conn->dest_fd, info->method, strlen(info->method)) &&
           write_all(conn->dest_fd, " ", 1) &&
           write_all(conn->dest_fd, info->resource_path, strlen(info->resource_path)) &&
           write_all(conn->dest_fd, " ", 1) &&
           write_all(conn->dest_fd, version, rest_len) &&
           write_all(conn->dest_fd, conn->body, conn->tool.b_offset);
}
 
bool send_conn_est(int fd) {
    const char *msg = "HTTP/1.1 200 Connection Established\r\n\r\n";
    return write_all(fd, msg, strlen(msg));
}

bool write_all(int fd, const char *buf, size_t len) {
    size_t total_sent = 0;
    while (total_sent < len) {
        ssize_t sent = write(fd, buf + total_sent, len - total_sent);
        if (sent <= 0) {
            return false;
        }
        total_sent += sent;
    }
    return true;
}

static bool starts_http_message(const char *buf, int n) {
    const char *eol = memmem(buf, n, "\r\n", 2);
    if (eol == NULL) return false;
    int len = eol - buf;
    if (len >= 5 && memcmp(buf, "HTTP/", 5) == 0) return true;
    return len >= 9 && memcmp(eol - 9, " HTTP/1.", 8) == 0; 
}


static void log_tunnel_data(ConnectionInfo *from, const char *buf, int n) {
    const char *logging = getenv("PROXY_LOG_BODIES");
    if (logging == NULL || strcmp(logging, "1") != 0) return;
    const char *dir = from->is_client ? "browser -> server" : "server -> browser";
    const char *host = from->url != NULL ? from->url : "?";
    flockfile(stdout);
    if (!starts_http_message(buf, n)) {
        printf("[%s] %s: %d bytes of body\n", host, dir, n);
        fflush(stdout);
        funlockfile(stdout);
        return;
    }

    const char *end = memmem(buf, n, "\r\n\r\n", 4);  // end of the headers
    const char *stop = end != NULL ? end : buf + n;
    printf("\n[%s] %s\n", host, dir);
    for (const char *line = buf; line < stop; ) {
        const char *eol = memmem(line, stop - line, "\r\n", 2);
        if (eol == NULL) eol = stop;
        printf("    %.*s\n", (int)(eol - line), line);
        line = eol + 2;
    }
    if (end == NULL) {
        printf("    [headers continue in next chunk]\n");
    } else if (buf + n > end + 4) {
        printf("    [+ %d bytes of body]\n", (int)(buf + n - (end + 4)));
    }
    fflush(stdout);
    funlockfile(stdout);
}

#define PROXY_HEADER "X-Proxy: CS112\r\n"

char *add_proxy_header(const char *header, int len, int *new_len) {
    if (len < 4) return NULL;  
    int extra = strlen(PROXY_HEADER);
    char *out = malloc(len + extra);
    if (out == NULL) return NULL;

    memcpy(out, header, len - 2); 
    memcpy(out + len - 2, PROXY_HEADER, extra);
    memcpy(out + len - 2 + extra, "\r\n", 2); 
    *new_len = len + extra;
    return out;
}

// Logs one complete message: its headers, then its body.
// Bytes that aren't printable text (images, gzip) are shown as '.' so they
// don't scramble the terminal.
void log_message(ConnectionInfo *from) {
    flockfile(stdout);  // keep headers and body together (the lock is recursive)
    log_tunnel_data(from, from->header, from->tool.h_offset);
    if (from->tool.b_offset > 0) {
        printf("    --- body (%d bytes) ---\n", from->tool.b_offset);
        for (int i = 0; i < from->tool.b_offset; i++) {
            unsigned char c = from->body[i];
            bool text = isprint(c) || c == '\n' || c == '\r' || c == '\t';
            putchar(text ? c : '.');
        }
        printf("\n    --- end body ---\n");
    }
    fflush(stdout);
    funlockfile(stdout);
}

bool forward_tunnel_msg(ConnectionInfo *conn, ConnectionInfo *peer) {
    char trans_buf[TRANS_BUF_SIZE];
    do {
        ERR_clear_error();
        int n = SSL_read(conn->ssl, trans_buf, TRANS_BUF_SIZE);
        if (n <= 0) {
            int err = SSL_get_error(conn->ssl, n);
            return err == SSL_ERROR_WANT_READ || err == SSL_ERROR_WANT_WRITE;
        }
        log_tunnel_data(conn, trans_buf, n);
        if (SSL_write(peer->ssl, trans_buf, n) <= 0) return false;
    } while (SSL_pending(conn->ssl) > 0);
    return true;
}