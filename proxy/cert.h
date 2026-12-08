#ifndef CERT_H
#define CERT_H

#include <openssl/pem.h>
#include <openssl/x509.h>
#include <openssl/x509v3.h>
#include <openssl/evp.h>
#include <openssl/err.h>
#include <openssl/ssl.h>
#include <stdbool.h>

typedef struct ProxyTLS {
    X509     *ca_cert;
    EVP_PKEY *ca_key;
    EVP_PKEY *leaf_key;   
    SSL_CTX  *server_ctx;  
    SSL_CTX  *client_ctx; 
} ProxyTLS;

bool load_ca(const char *cert_path, const char *key_path, X509 **ca_cert, EVP_PKEY **ca_key);

EVP_PKEY *make_leaf_key(void);

X509 *make_cert(const char *host, EVP_PKEY *leaf_key, X509 *ca_cert, EVP_PKEY *ca_key);


#endif
