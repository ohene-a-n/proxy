#ifndef HTTP_H
#define HTTP_H

#include <stdbool.h>
#include <openssl/ssl.h>

#define TRANS_BUF_SIZE 4096

typedef struct ReaderTools {
    int h_buf_size;
    int h_offset;
    int b_buf_size;
    int b_offset;
    int bytes_needed; // body bytes still to read, 0 at a chunk size line
    bool is_chunked;
    bool last_chunk;
    bool no_body;     // set by the caller before reading a response to HEAD
} ReaderTools;

typedef struct ConnectionInfo {
    int fd;
    int dest_fd;
    SSL *ssl;
    char *url; 
    char *header;
    char *body;
    ReaderTools tool;
    bool is_client;

} ConnectionInfo;

typedef struct HeaderInfo {
    char *host_url; 
    char *port;
    char *resource_path;
    char *method;
} HeaderInfo;

bool read_full_message(ConnectionInfo *conn);
HeaderInfo *parse_header(ConnectionInfo *conn);
void free_header_info(HeaderInfo *info);
int connect_to_server(HeaderInfo *info);
bool forward_request(ConnectionInfo *conn, HeaderInfo *info);
bool forward_tunnel_msg(ConnectionInfo *conn, ConnectionInfo *peer);
bool send_conn_est(int fd);
bool write_all(int fd, const char *buf, size_t len);
bool conn_write(ConnectionInfo *conn, const char *buf, size_t len);
int response_status(ConnectionInfo *conn);
void log_message(ConnectionInfo *from);
char *add_proxy_header(const char *header, int len, int *new_len);

#endif
