#include "cert.h"
#include <openssl/rand.h>
#include <arpa/inet.h>
#include <stdint.h>
#include <string.h>

bool load_ca(const char *cert_path, const char *key_path, X509 **ca_cert, EVP_PKEY **ca_key) {
    X509 *cert = NULL;
    EVP_PKEY *key = NULL;
    FILE *fp = NULL;

    fp = fopen(cert_path, "r");
    if (fp == NULL) {
        perror(cert_path);
        return false;
    }
    cert = PEM_read_X509(fp, NULL, NULL, NULL);
    fclose(fp);
    if (cert == NULL) {
        fprintf(stderr, "load_ca: could not parse certificate %s\n", cert_path);
        ERR_print_errors_fp(stderr);
        return false;
    }

    fp = fopen(key_path, "r");
    if (fp == NULL) {
        perror(key_path);
        X509_free(cert);
        return false;
    }
    key = PEM_read_PrivateKey(fp, NULL, NULL, NULL);
    fclose(fp);
    if (key == NULL) {
        fprintf(stderr, "load_ca: could not parse private key %s\n", key_path);
        ERR_print_errors_fp(stderr);
        X509_free(cert);
        return false;
    }

    if (X509_check_private_key(cert, key) != 1) {
        fprintf(stderr, "load_ca: private key does not match certificate\n");
        ERR_print_errors_fp(stderr);
        X509_free(cert);
        EVP_PKEY_free(key);
        return false;
    }

    // make_cert needs the CA's key ID, and strict clients (Python 3.13+) also
    // require Key Usage on the CA. Catch an old-style CA here, once, rather
    // than failing on every connection.
    if (X509_get0_subject_key_id(cert) == NULL ||
        (X509_get_extension_flags(cert) & EXFLAG_KUSAGE) == 0) {
        fprintf(stderr, "load_ca: %s lacks a Subject Key Identifier or Key Usage.\n"
                        "Make a new CA with the command in README.md (step 3).\n",
                cert_path);
        X509_free(cert);
        EVP_PKEY_free(key);
        return false;
    }

    *ca_cert = cert;
    *ca_key = key;
    return true;
}

EVP_PKEY *make_leaf_key(void) {
    EVP_PKEY *key = EVP_RSA_gen(2048);
    if (key == NULL) {
        fprintf(stderr, "make_leaf_key: RSA key generation failed\n");
        ERR_print_errors_fp(stderr);
    }
    return key;
}

static bool add_ext(X509 *cert, X509 *issuer, int nid, const char *value) {
    X509V3_CTX ctx;
    X509V3_set_ctx(&ctx, issuer, cert, NULL, NULL, 0);
    X509_EXTENSION *ext = X509V3_EXT_conf_nid(NULL, &ctx, nid, value);
    if (ext == NULL) return false;
    int ok = X509_add_ext(cert, ext, -1);
    X509_EXTENSION_free(ext);
    return ok == 1;
}

X509 *make_cert(const char *host, EVP_PKEY *leaf_key, X509 *ca_cert, EVP_PKEY *ca_key) {
    X509 *cert = X509_new();
    if (cert == NULL) return NULL;

    if (!X509_set_version(cert, X509_VERSION_3)) goto fail;

    uint64_t serial;
    if (RAND_bytes((unsigned char *)&serial, sizeof serial) != 1) goto fail;
    serial |= 1;  /* serial must not be zero */
    if (!ASN1_INTEGER_set_uint64(X509_get_serialNumber(cert), serial)) goto fail;

    if (!X509_gmtime_adj(X509_getm_notBefore(cert), -60L * 60 * 24)) goto fail;
    if (!X509_gmtime_adj(X509_getm_notAfter(cert), 60L * 60 * 24 * 365)) goto fail;

    if (!X509_set_pubkey(cert, leaf_key)) goto fail;

    X509_NAME *subject = X509_get_subject_name(cert);
    if (strlen(host) <= 64 &&
        !X509_NAME_add_entry_by_txt(subject, "CN", MBSTRING_ASC,
                                    (const unsigned char *)host, -1, -1, 0))
        goto fail;

    if (!X509_set_issuer_name(cert, X509_get_subject_name(ca_cert))) goto fail;

    unsigned char ipbuf[16];
    bool is_ip = inet_pton(AF_INET, host, ipbuf) == 1 ||
                 inet_pton(AF_INET6, host, ipbuf) == 1;
    char san[300];
    int n = snprintf(san, sizeof san, "%s:%s", is_ip ? "IP" : "DNS", host);
    if (n < 0 || (size_t)n >= sizeof san) goto fail;
    if (!add_ext(cert, ca_cert, NID_subject_alt_name, san)) goto fail;
    if (!add_ext(cert, ca_cert, NID_basic_constraints, "critical,CA:FALSE")) goto fail;
    // Key identifiers link this cert to the CA. Strict verifiers (Python 3.13+,
    // so httpx and the OpenAI SDK) reject a leaf without an Authority Key
    // Identifier. "keyid:always" copies the CA's Subject Key Identifier, which
    // load_ca has checked is there.
    if (!add_ext(cert, ca_cert, NID_subject_key_identifier, "hash")) goto fail;
    if (!add_ext(cert, ca_cert, NID_authority_key_identifier, "keyid:always")) goto fail;

    if (X509_sign(cert, ca_key, EVP_sha256()) <= 0) goto fail;

    return cert;

fail:
    fprintf(stderr, "make_cert: failed to build certificate for %s\n", host);
    ERR_print_errors_fp(stderr);
    X509_free(cert);
    return NULL;
}