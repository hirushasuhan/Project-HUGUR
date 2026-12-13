/*
 * HUGUR AI / PAI Native Launcher - RFC 8032 Ed25519 Verifier & FIPS 180-4 SHA-512
 *
 * Pure C99 implementation with zero external dependencies, matching core/src/ed25519.rs:
 *  - Canonical Curve25519 field arithmetic modulo p = 2^255 - 19
 *  - Point decompression rejecting non-canonical y >= p
 *  - Small-order public key rejection ([8]P == IDENTITY)
 *  - Strict scalar verification rejecting malleated s >= L signatures
 */

#ifndef PAI_ED25519_VERIFY_H
#define PAI_ED25519_VERIFY_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Computes FIPS 180-4 SHA-512 digest over msg[0..len). */
void ed25519_sha512(const uint8_t *msg, size_t len, uint8_t out[64]);

/*
 * Validates a 32-byte Ed25519 public key for trust-root inclusion.
 * Returns 1 if pk decompresses to a valid canonical curve point AND is not small-order.
 * Returns 0 otherwise.
 */
int ed25519_validate_trust_public_key(const uint8_t pk[32]);

/*
 * Verifies an RFC 8032 Ed25519 signature over msg[0..msg_len) using 32-byte public_key.
 * Returns 1 if valid (canonical A, canonical R, s < L, [s]B == R + [h]A), 0 otherwise.
 */
int ed25519_verify(const uint8_t public_key[32], const uint8_t *msg, size_t msg_len,
                   const uint8_t signature[64]);

#ifdef __cplusplus
}
#endif

#endif /* PAI_ED25519_VERIFY_H */
