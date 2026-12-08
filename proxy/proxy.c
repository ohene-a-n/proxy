#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <errno.h>
#include <stdbool.h>
#include <sys/types.h>
#include <sys/socket.h>
#include <poll.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <signal.h>
#include <pthread.h>
#include "http.h"
#include "cert.h"
#include "llm.h"

// What each client thread needs: its browser socket and the shared TLS setup
typedef struct ThreadArgs {
    int client_fd;
    ProxyTLS *tls;
} ThreadArgs;

void *communication_thread(void *arg);
void bind_and_listen(int fd, int port);
bool start_tls_tunnel(ConnectionInfo *client, ConnectionInfo *server,
                      const char *host, ProxyTLS *tls);

int main(int argc, char *argv[]) {

    if (argc != 4) {
        fprintf(stderr, "usage: %s <port> <ca_cert_path> <ca_key_path>\n", argv[0]);
        exit(EXIT_FAILURE);
    }

    // writing to a socket the other side closed would otherwise kill the proxy
    signal(SIGPIPE, SIG_IGN);
    llm_init();

    int port = atoi(argv[1]);
    char *cert_path = argv[2];
    char *cert_key = argv[3];

    int proxy_fd = socket(AF_INET, SOCK_STREAM, 0);

    if (proxy_fd < 0) {
        perror("ERROR opening socket");
        exit(EXIT_FAILURE);
    }

    bind_and_listen(proxy_fd, port);

    X509 *ca_cert = NULL;
    EVP_PKEY *ca_key = NULL;
    if (!load_ca(cert_path, cert_key, &ca_cert, &ca_key)) exit(EXIT_FAILURE);
    EVP_PKEY *leaf_key = make_leaf_key();
    if (leaf_key == NULL) exit(EXIT_FAILURE);
    SSL_CTX *server_ctx = SSL_CTX_new(TLS_server_method());
    SSL_CTX *client_ctx = SSL_CTX_new(TLS_client_method());
    if (server_ctx == NULL || client_ctx == NULL) {
        ERR_print_errors_fp(stderr);
        exit(EXIT_FAILURE);
    }

    SSL_CTX_set_verify(client_ctx, SSL_VERIFY_PEER, NULL);
    if (SSL_CTX_set_default_verify_paths(client_ctx) != 1) {
        ERR_print_errors_fp(stderr);
        exit(EXIT_FAILURE);
    }

    SSL_CTX_clear_mode(server_ctx, SSL_MODE_AUTO_RETRY);
    SSL_CTX_clear_mode(client_ctx, SSL_MODE_AUTO_RETRY);
    ProxyTLS proxy_tls;
    proxy_tls.ca_cert = ca_cert;
    proxy_tls.ca_key = ca_key;
    proxy_tls.leaf_key = leaf_key;
    proxy_tls.client_ctx = client_ctx;
    proxy_tls.server_ctx = server_ctx;

    while (1) {
        int client_fd = accept(proxy_fd, NULL, NULL);
        if (client_fd < 0) {
            perror("accept");
            continue;
        }

        ThreadArgs *args = malloc(sizeof(ThreadArgs));
        if (args == NULL) {
            close(client_fd);
            continue;
        }
        args->client_fd = client_fd;
        args->tls = &proxy_tls;

        pthread_t tid;
        int err = pthread_create(&tid, NULL, communication_thread, args);
        if (err != 0) {
            // returns an error number instead of setting errno
            fprintf(stderr, "pthread_create: %s\n", strerror(err));
            close(client_fd);
            free(args);
            continue;
        }
        pthread_detach(tid);  // no join: the thread frees its own resources when done
    }
}

ConnectionInfo *new_conn(int fd, bool is_client) {
    ConnectionInfo *conn = calloc(1, sizeof(ConnectionInfo));
    if (conn == NULL) return NULL;
    conn->fd = fd;
    conn->dest_fd = -1;
    conn->is_client = is_client;
    conn->header = malloc(1024);
    conn->body = malloc(1024);
    if (conn->header == NULL || conn->body == NULL) {
        free(conn->header);
        free(conn->body);
        free(conn);
        return NULL;
    }
    conn->tool.h_buf_size = 1024;
    conn->tool.b_buf_size = 1024;
    return conn;
}

void free_conn(ConnectionInfo *conn) {
    if (conn == NULL) return;
    if (conn->ssl != NULL) {
        SSL_shutdown(conn->ssl);
        SSL_free(conn->ssl);
    }
    close(conn->fd);
    free(conn->url);
    free(conn->header);
    free(conn->body);
    free(conn);
}

bool send_response(ConnectionInfo *server, ConnectionInfo *client) {
    int new_len;
    char *header = add_proxy_header(server->header, server->tool.h_offset, &new_len);
    if (header == NULL) return false;
    bool ok = conn_write(client, header, new_len) &&
              conn_write(client, server->body, server->tool.b_offset);
    free(header);
    return ok;
}

// Tells the client the proxy couldn't reach the server, rather than closing
// the connection with no reply (which clients report as a confusing
// "connection closed without response").
static void send_bad_gateway(int fd, HeaderInfo *info) {
    char body[512];
    int body_len = snprintf(body, sizeof(body),
                            "Proxy could not connect to %s:%s\n",
                            info->host_url, info->port);
    if (body_len < 0 || body_len >= (int)sizeof(body)) body_len = (int)sizeof(body) - 1;
    char head[256];
    int head_len = snprintf(head, sizeof(head),
                            "HTTP/1.1 502 Bad Gateway\r\n"
                            "Content-Type: text/plain\r\n"
                            "Content-Length: %d\r\n"
                            "Connection: close\r\n\r\n", body_len);
    write_all(fd, head, head_len) && write_all(fd, body, body_len);
}

bool handle_http(ConnectionInfo *client, HeaderInfo *info) {
    int server_fd = connect_to_server(info);
    if (server_fd < 0) {
        send_bad_gateway(client->fd, info);
        return false;
    }
    ConnectionInfo *server = new_conn(server_fd, false);
    if (server == NULL) {
        close(server_fd);
        return false;
    }

    client->dest_fd = server_fd;  // forward_request writes to dest_fd
    server->tool.no_body = strcmp(info->method, "HEAD") == 0;  // HEAD: never a body
    llm_maybe_compress(client, info->host_url);  // may replace the body
    bool ok = forward_request(client, info) &&
              read_full_message(server) &&
              send_response(server, client);

    free_conn(server);
    client->dest_fd = -1;
    return ok; 
}

void relay_tunnel(ConnectionInfo *client, ConnectionInfo *server) {
    struct pollfd fds[2] = {
        { .fd = client->fd, .events = POLLIN },
        { .fd = server->fd, .events = POLLIN },
    };

    const short ready = POLLIN | POLLHUP | POLLERR;

    if (SSL_pending(server->ssl) > 0 && !forward_tunnel_msg(server, client)) return;
    if (SSL_pending(client->ssl) > 0 && !forward_tunnel_msg(client, server)) return;

    while (1) {
        if (poll(fds, 2, -1) < 0) {
            if (errno == EINTR) continue;  // interrupted by a signal: retry
            return;
        }
        if ((fds[0].revents & ready) && !forward_tunnel_msg(client, server)) return;
        if ((fds[1].revents & ready) && !forward_tunnel_msg(server, client)) return;
    }
}


void relay_http(ConnectionInfo *client, ConnectionInfo *server) {
    while (read_full_message(client)) {
        llm_maybe_compress(client, client->url);  // may replace the body
        if (getenv("PROXY_LOG_BODIES") && strcmp(getenv("PROXY_LOG_BODIES"), "1") == 0) log_message(client);
        if (!conn_write(server, client->header, client->tool.h_offset) ||
            !conn_write(server, client->body, client->tool.b_offset)) return;

        server->tool.no_body = strncmp(client->header, "HEAD ", 5) == 0;
        if (!read_full_message(server)) return; 
        if (getenv("PROXY_LOG_BODIES") && strcmp(getenv("PROXY_LOG_BODIES"), "1") == 0) log_message(server);
        if (!send_response(server, client)) return;

        if (response_status(server) == 101) {
            relay_tunnel(client, server);
            return;
        }
    }
}

void handle_connect(ConnectionInfo *client, HeaderInfo *info, ProxyTLS *tls) {
    int server_fd = connect_to_server(info);
    if (server_fd < 0) {
        send_bad_gateway(client->fd, info);  // instead of "200 Connection Established"
        return;
    }
    ConnectionInfo *server = new_conn(server_fd, false);
    if (server == NULL) {
        close(server_fd);
        return;
    }

    if (send_conn_est(client->fd) &&
        start_tls_tunnel(client, server, info->host_url, tls)) {
        relay_http(client, server);
    }
    free_conn(server);
}

// Runs one browser connection from start to finish: reads requests one at a
// time until the browser closes or something fails.
void *communication_thread(void *arg) {
    ThreadArgs *args = arg;
    int client_fd = args->client_fd;
    ProxyTLS *tls = args->tls;
    free(args);

    ConnectionInfo *client = new_conn(client_fd, true);
    if (client == NULL) {
        close(client_fd);
        return NULL;
    }

    while (read_full_message(client)) {
        HeaderInfo *info = parse_header(client);
        if (info == NULL) break;

        bool keep_going;
        if (strcmp(info->method, "CONNECT") == 0) {
            handle_connect(client, info, tls);
            keep_going = false;  // after a tunnel, this browser connection is done
        } else {
            keep_going = handle_http(client, info);
        }
        free_header_info(info);
        if (!keep_going) break;
    }

    free_conn(client);
    return NULL;
}

static bool tls_fail(const char *step, const char *host) {
    fprintf(stderr, "TLS: %s failed for %s\n", step, host);
    ERR_print_errors_fp(stderr);
    return false;
}

bool start_tls_tunnel(ConnectionInfo *client, ConnectionInfo *server,
                      const char *host, ProxyTLS *tls) {
    client->url = strdup(host);
    server->url = strdup(host);

    /* Browser side: proxy acts as the server */
    X509 *cert = make_cert(host, tls->leaf_key, tls->ca_cert, tls->ca_key);
    if (cert == NULL) return false;

    client->ssl = SSL_new(tls->server_ctx);
    if (client->ssl == NULL) {
        X509_free(cert);
        return tls_fail("SSL_new (browser side)", host);
    }
    bool ok = SSL_set_fd(client->ssl, client->fd) == 1 &&
              SSL_use_certificate(client->ssl, cert) == 1 &&
              SSL_use_PrivateKey(client->ssl, tls->leaf_key) == 1;
    X509_free(cert);  // client->ssl holds its own reference now
    if (!ok) return tls_fail("setting cert/key", host);
    if (SSL_accept(client->ssl) != 1) return tls_fail("handshake with browser", host);

    /* Server side: proxy acts as the client */
    server->ssl = SSL_new(tls->client_ctx);
    if (server->ssl == NULL) return tls_fail("SSL_new (server side)", host);
    if (SSL_set_fd(server->ssl, server->fd) != 1 ||
        SSL_set_tlsext_host_name(server->ssl, host) != 1)  // SNI
        return tls_fail("setting up server connection", host);
    unsigned char ip[16];
    if (inet_pton(AF_INET, host, ip) == 1 || inet_pton(AF_INET6, host, ip) == 1) {
        if (X509_VERIFY_PARAM_set1_ip_asc(SSL_get0_param(server->ssl), host) != 1)
            return tls_fail("setting IP verification", host);
    } else if (SSL_set1_host(server->ssl, host) != 1) {
        return tls_fail("setting hostname verification", host);
    }
    if (SSL_connect(server->ssl) != 1) return tls_fail("handshake with server", host);

    return true;
}

void bind_and_listen(int fd, int port) {
    struct sockaddr_in addr;

    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_ANY);
    addr.sin_port = htons((unsigned short)port);

    int reuse = 1;
    if (setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &reuse, sizeof(reuse)) < 0) {
        perror("ERROR setting SO_REUSEADDR");
    }

    if (bind(fd,
             (struct sockaddr *)&addr,
             sizeof(addr)) < 0) {

        perror("ERROR binding socket to port");
        close(fd);
        exit(EXIT_FAILURE);
    }

    if (listen(fd, 10) < 0) {
        perror("ERROR on listen");
        close(fd);
        exit(EXIT_FAILURE);
    }
}
