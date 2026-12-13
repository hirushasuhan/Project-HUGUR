/*
 * HUGUR AI / PAI Native Launcher - Strict JSON Manifest Parser & Signature Verifier
 *
 * Portable C99 module (no Windows-only APIs) used by launcher.c and cross-platform
 * negative-control / differential test harnesses.
 */

#ifndef PAI_MANIFEST_PARSER_H
#define PAI_MANIFEST_PARSER_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define PAI_MAX_MANIFEST_BYTES (1024u * 1024u) /* 1 MiB, matches core/src/updater.rs */
#define PAI_SHA256_HEX_LEN 64

typedef struct {
    const char *id;
    uint8_t public_key[32];
    int revoked;
} pai_trust_key_t;

/*
 * Parses raw signature bytes (64 raw bytes or 128 hex chars with optional trailing \n or \r\n).
 * Returns 1 on success, 0 on failure.
 */
int pai_parse_signature(const uint8_t *raw, size_t raw_len, uint8_t sig_out[64]);

/*
 * Validates all trust keys upfront (rejecting small-order / invalid curve points, including
 * revoked keys) and verifies manifest_bytes against sig_raw using non-revoked trust keys.
 * Returns 1 if signature verifies against a non-revoked key, 0 otherwise (fail-closed).
 */
int pai_verify_manifest_signature(const uint8_t *manifest_bytes, size_t manifest_len,
                                  const uint8_t *sig_raw, size_t sig_raw_len,
                                  const pai_trust_key_t *keys, size_t key_count);

/*
 * Validates manifest.json strictly using jsmn (JSMN_STRICT):
 *  - Rejects malformed JSON, non-object root, trailing tokens, and backslash escapes in keys.
 *  - Rejects duplicate keys at every object level.
 *  - Rejects unsafe path keys in "files" (leading '/', '\', ':', '..', '.', empty segments).
 *  - Rejects malformed "sha256" digests in "files" (must be 64 lowercase hex characters).
 * Returns 1 if valid, 0 otherwise.
 */
int pai_manifest_validate_strict(const char *json, size_t json_len);

/*
 * Extracts top-level "tag" (preferred) or "version" string from a strictly validated manifest.
 * Returns 1 on success, 0 on failure.
 */
int pai_manifest_extract_tag_or_version(const char *json, size_t json_len,
                                        char *out, size_t out_cap);

/*
 * Extracts the 64-char lowercase hex SHA-256 digest for `rel_path` inside top-level "files".
 * Performs full strict manifest validation before extraction.
 * Returns 1 on success, 0 on failure.
 */
int pai_manifest_extract_file_sha256(const char *json, size_t json_len,
                                     const char *rel_path, char sha256_out[65]);

#ifdef __cplusplus
}
#endif

#endif /* PAI_MANIFEST_PARSER_H */
