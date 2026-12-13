/*
 * HUGUR AI / PAI Native Launcher - RFC 8032 Ed25519 Verifier & FIPS 180-4 SHA-512
 *
 * Portable C99 implementation (GCC, Clang, MSVC) matching core/src/ed25519.rs.
 * Verification operates exclusively on public inputs (public key, manifest bytes, signature).
 */

#include "ed25519_verify.h"
#include <stdlib.h>
#include <string.h>

/* ========================================================================== */
/* 1. SHA-512 (FIPS 180-4)                                                    */
/* ========================================================================== */

static const uint64_t SHA512_K[80] = {
    0x428a2f98d728ae22ULL, 0x7137449123ef65cdULL, 0xb5c0fbcfec4d3b2fULL, 0xe9b5dba58189dbbcULL,
    0x3956c25bf348b538ULL, 0x59f111f1b605d019ULL, 0x923f82a4af194f9bULL, 0xab1c5ed5da6d8118ULL,
    0xd807aa98a3030242ULL, 0x12835b0145706fbeULL, 0x243185be4ee4b28cULL, 0x550c7dc3d5ffb4e2ULL,
    0x72be5d74f27b896fULL, 0x80deb1fe3b1696b1ULL, 0x9bdc06a725c71235ULL, 0xc19bf174cf692694ULL,
    0xe49b69c19ef14ad2ULL, 0xefbe4786384f25e3ULL, 0x0fc19dc68b8cd5b5ULL, 0x240ca1cc77ac9c65ULL,
    0x2de92c6f592b0275ULL, 0x4a7484aa6ea6e483ULL, 0x5cb0a9dcbd41fbd4ULL, 0x76f988da831153b5ULL,
    0x983e5152ee66dfabULL, 0xa831c66d2db43210ULL, 0xb00327c898fb213fULL, 0xbf597fc7beef0ee4ULL,
    0xc6e00bf33da88fc2ULL, 0xd5a79147930aa725ULL, 0x06ca6351e003826fULL, 0x142929670a0e6e70ULL,
    0x27b70a8546d22ffcULL, 0x2e1b21385c26c926ULL, 0x4d2c6dfc5ac42aedULL, 0x53380d139d95b3dfULL,
    0x650a73548baf63deULL, 0x766a0abb3c77b2a8ULL, 0x81c2c92e47edaee6ULL, 0x92722c851482353bULL,
    0xa2bfe8a14cf10364ULL, 0xa81a664bbc423001ULL, 0xc24b8b70d0f89791ULL, 0xc76c51a30654be30ULL,
    0xd192e819d6ef5218ULL, 0xd69906245565a910ULL, 0xf40e35855771202aULL, 0x106aa07032bbd1b8ULL,
    0x19a4c116b8d2d0c8ULL, 0x1e376c085141ab53ULL, 0x2748774cdf8eeb99ULL, 0x34b0bcb5e19b48a8ULL,
    0x391c0cb3c5c95a63ULL, 0x4ed8aa4ae3418acbULL, 0x5b9cca4f7763e373ULL, 0x682e6ff3d6b2b8a3ULL,
    0x748f82ee5defb2fcULL, 0x78a5636f43172f60ULL, 0x84c87814a1f0ab72ULL, 0x8cc702081a6439ecULL,
    0x90befffa23631e28ULL, 0xa4506cebde82bde9ULL, 0xbef9a3f7b2c67915ULL, 0xc67178f2e372532bULL,
    0xca273eceea26619cULL, 0xd186b8c721c0c207ULL, 0xeada7dd6cde0eb1eULL, 0xf57d4f7fee6ed178ULL,
    0x06f067aa72176fbaULL, 0x0a637dc5a2c898a6ULL, 0x113f9804bef90daeULL, 0x1b710b35131c471bULL,
    0x28db77f523047d84ULL, 0x32caab7b40c72493ULL, 0x3c9ebe0a15c9bebcULL, 0x431d67c49c100d4cULL,
    0x4cc5d4becb3e42b6ULL, 0x597f299cfc657e2aULL, 0x5fcb6fab3ad6faecULL, 0x6c44198c4a475817ULL
};

static uint64_t rotr64(uint64_t x, unsigned int n) {
    return (x >> n) | (x << (64u - n));
}

static uint64_t load_be64(const uint8_t *p) {
    return ((uint64_t)p[0] << 56) | ((uint64_t)p[1] << 48) |
           ((uint64_t)p[2] << 40) | ((uint64_t)p[3] << 32) |
           ((uint64_t)p[4] << 24) | ((uint64_t)p[5] << 16) |
           ((uint64_t)p[6] << 8)  | ((uint64_t)p[7]);
}

static void store_be64(uint8_t *p, uint64_t v) {
    p[0] = (uint8_t)(v >> 56);
    p[1] = (uint8_t)(v >> 48);
    p[2] = (uint8_t)(v >> 40);
    p[3] = (uint8_t)(v >> 32);
    p[4] = (uint8_t)(v >> 24);
    p[5] = (uint8_t)(v >> 16);
    p[6] = (uint8_t)(v >> 8);
    p[7] = (uint8_t)(v);
}

static uint64_t load_le64(const uint8_t *p) {
    return ((uint64_t)p[0])       | ((uint64_t)p[1] << 8)  |
           ((uint64_t)p[2] << 16) | ((uint64_t)p[3] << 24) |
           ((uint64_t)p[4] << 32) | ((uint64_t)p[5] << 40) |
           ((uint64_t)p[6] << 48) | ((uint64_t)p[7] << 56);
}

static void sha512_compress(uint64_t state[8], const uint8_t block[128]) {
    uint64_t w[80];
    int i;
    for (i = 0; i < 16; i++) {
        w[i] = load_be64(block + i * 8);
    }
    for (i = 16; i < 80; i++) {
        uint64_t s0 = rotr64(w[i - 15], 1) ^ rotr64(w[i - 15], 8) ^ (w[i - 15] >> 7);
        uint64_t s1 = rotr64(w[i - 2], 19) ^ rotr64(w[i - 2], 61) ^ (w[i - 2] >> 6);
        w[i] = s1 + w[i - 7] + s0 + w[i - 16];
    }

    uint64_t a = state[0], b = state[1], c = state[2], d = state[3];
    uint64_t e = state[4], f = state[5], g = state[6], h = state[7];

    for (i = 0; i < 80; i++) {
        uint64_t S1 = rotr64(e, 14) ^ rotr64(e, 18) ^ rotr64(e, 41);
        uint64_t ch = (e & f) ^ ((~e) & g);
        uint64_t t1 = h + S1 + ch + SHA512_K[i] + w[i];
        uint64_t S0 = rotr64(a, 28) ^ rotr64(a, 34) ^ rotr64(a, 39);
        uint64_t maj = (a & b) ^ (a & c) ^ (b & c);
        uint64_t t2 = S0 + maj;

        h = g;
        g = f;
        f = e;
        e = d + t1;
        d = c;
        c = b;
        b = a;
        a = t1 + t2;
    }

    state[0] += a;
    state[1] += b;
    state[2] += c;
    state[3] += d;
    state[4] += e;
    state[5] += f;
    state[6] += g;
    state[7] += h;
}

typedef struct {
    uint64_t state[8];
    uint8_t buf[128];
    size_t buf_len;
    uint64_t total_lo;
    uint64_t total_hi;
} sha512_ctx_t;

static void sha512_init(sha512_ctx_t *ctx) {
    ctx->state[0] = 0x6a09e667f3bcc908ULL;
    ctx->state[1] = 0xbb67ae8584caa73bULL;
    ctx->state[2] = 0x3c6ef372fe94f82bULL;
    ctx->state[3] = 0xa54ff53a5f1d36f1ULL;
    ctx->state[4] = 0x510e527fade682d1ULL;
    ctx->state[5] = 0x9b05688c2b3e6c1fULL;
    ctx->state[6] = 0x1f83d9abfb41bd6bULL;
    ctx->state[7] = 0x5be0cd19137e2179ULL;
    ctx->buf_len = 0;
    ctx->total_lo = 0;
    ctx->total_hi = 0;
}

static void sha512_update(sha512_ctx_t *ctx, const uint8_t *data, size_t len) {
    uint64_t prev_lo = ctx->total_lo;
    ctx->total_lo += (uint64_t)len;
    if (ctx->total_lo < prev_lo) {
        ctx->total_hi++;
    }

    if (ctx->buf_len > 0) {
        size_t take = 128 - ctx->buf_len;
        if (take > len) {
            take = len;
        }
        memcpy(ctx->buf + ctx->buf_len, data, take);
        ctx->buf_len += take;
        data += take;
        len -= take;
        if (ctx->buf_len == 128) {
            sha512_compress(ctx->state, ctx->buf);
            ctx->buf_len = 0;
        }
    }

    while (len >= 128) {
        sha512_compress(ctx->state, data);
        data += 128;
        len -= 128;
    }

    if (len > 0) {
        memcpy(ctx->buf, data, len);
        ctx->buf_len = len;
    }
}

static void sha512_final(sha512_ctx_t *ctx, uint8_t out[64]) {
    uint8_t pad[128];
    memset(pad, 0, sizeof(pad));
    if (ctx->buf_len > 0) {
        memcpy(pad, ctx->buf, ctx->buf_len);
    }
    pad[ctx->buf_len] = 0x80;

    if (ctx->buf_len + 1 + 16 > 128) {
        sha512_compress(ctx->state, pad);
        memset(pad, 0, sizeof(pad));
    }

    uint64_t bit_hi = (ctx->total_hi << 3) | (ctx->total_lo >> 61);
    uint64_t bit_lo = ctx->total_lo << 3;
    store_be64(pad + 112, bit_hi);
    store_be64(pad + 120, bit_lo);
    sha512_compress(ctx->state, pad);

    for (int i = 0; i < 8; i++) {
        store_be64(out + i * 8, ctx->state[i]);
    }
}

void ed25519_sha512(const uint8_t *msg, size_t len, uint8_t out[64]) {
    sha512_ctx_t ctx;
    sha512_init(&ctx);
    if (len > 0 && msg != NULL) {
        sha512_update(&ctx, msg, len);
    }
    sha512_final(&ctx, out);
}

/* ========================================================================== */
/* 2. Portable 64x64 -> 128-bit arithmetic (MSVC/GCC/Clang compatible)        */
/* ========================================================================== */

static void mul64_128(uint64_t a, uint64_t b, uint64_t *hi, uint64_t *lo) {
    uint64_t a_lo = (uint32_t)a;
    uint64_t a_hi = a >> 32;
    uint64_t b_lo = (uint32_t)b;
    uint64_t b_hi = b >> 32;

    uint64_t p0 = a_lo * b_lo;
    uint64_t p1 = a_lo * b_hi;
    uint64_t p2 = a_hi * b_lo;
    uint64_t p3 = a_hi * b_hi;

    uint64_t mid = (p0 >> 32) + (uint32_t)p1 + (uint32_t)p2;
    *lo = (p0 & 0xffffffffULL) | (mid << 32);
    *hi = p3 + (p1 >> 32) + (p2 >> 32) + (mid >> 32);
}

/* ========================================================================== */
/* 3. Curve25519 Field Arithmetic Modulo p = 2^255 - 19                       */
/* ========================================================================== */

typedef struct {
    uint64_t v[4];
} fe_t;

static const uint64_t FE_P[4] = {
    0xffffffffffffffedULL, 0xffffffffffffffffULL,
    0xffffffffffffffffULL, 0x7fffffffffffffffULL
};

static const fe_t FE_ZERO = {{0, 0, 0, 0}};
static const fe_t FE_ONE  = {{1, 0, 0, 0}};
static const fe_t FE_TWO  = {{2, 0, 0, 0}};

static const fe_t FE_D = {{
    0x75eb4dca135978a3ULL, 0x00700a4d4141d8abULL,
    0x8cc740797779e898ULL, 0x52036cee2b6ffe73ULL
}};

static const fe_t FE_SQRT_M1 = {{
    0xc4ee1b274a0ea0b0ULL, 0x2f431806ad2fe478ULL,
    0x2b4d00993dfbd7a7ULL, 0x2b8324804fc1df0bULL
}};

static const uint64_t FE_P_MINUS_2[4] = {
    0xffffffffffffffebULL, 0xffffffffffffffffULL,
    0xffffffffffffffffULL, 0x7fffffffffffffffULL
};

static const uint64_t FE_P_PLUS_3_DIV_8[4] = {
    0xfffffffffffffffeULL, 0xffffffffffffffffULL,
    0xffffffffffffffffULL, 0x0fffffffffffffffULL
};

static int limbs_ge(const uint64_t a[4], const uint64_t b[4]) {
    for (int i = 3; i >= 0; i--) {
        if (a[i] > b[i]) return 1;
        if (a[i] < b[i]) return 0;
    }
    return 1;
}

static uint64_t limbs_add(const uint64_t a[4], const uint64_t b[4], uint64_t out[4]) {
    uint64_t carry = 0;
    for (int i = 0; i < 4; i++) {
        uint64_t s1 = a[i] + b[i];
        uint64_t c1 = (s1 < a[i]) ? 1ULL : 0ULL;
        uint64_t s2 = s1 + carry;
        uint64_t c2 = (s2 < s1) ? 1ULL : 0ULL;
        out[i] = s2;
        carry = c1 + c2;
    }
    return carry;
}

static void limbs_sub(const uint64_t a[4], const uint64_t b[4], uint64_t out[4]) {
    uint64_t borrow = 0;
    for (int i = 0; i < 4; i++) {
        uint64_t d1 = a[i] - b[i];
        uint64_t b1 = (a[i] < b[i]) ? 1ULL : 0ULL;
        uint64_t d2 = d1 - borrow;
        uint64_t b2 = (d1 < borrow) ? 1ULL : 0ULL;
        out[i] = d2;
        borrow = b1 + b2;
    }
}

static int fe_is_zero(const fe_t *a) {
    return (a->v[0] | a->v[1] | a->v[2] | a->v[3]) == 0;
}

static int fe_eq(const fe_t *a, const fe_t *b) {
    return ((a->v[0] ^ b->v[0]) | (a->v[1] ^ b->v[1]) |
            (a->v[2] ^ b->v[2]) | (a->v[3] ^ b->v[3])) == 0;
}

static fe_t fe_add(const fe_t *a, const fe_t *b) {
    fe_t sum;
    uint64_t carry = limbs_add(a->v, b->v, sum.v);
    if (carry > 0 || limbs_ge(sum.v, FE_P)) {
        fe_t reduced;
        limbs_sub(sum.v, FE_P, reduced.v);
        return reduced;
    }
    return sum;
}

static fe_t fe_sub(const fe_t *a, const fe_t *b) {
    fe_t out;
    if (limbs_ge(a->v, b->v)) {
        limbs_sub(a->v, b->v, out.v);
    } else {
        uint64_t added[4];
        limbs_add(a->v, FE_P, added);
        limbs_sub(added, b->v, out.v);
    }
    return out;
}

static fe_t fe_mul(const fe_t *a, const fe_t *b) {
    uint64_t res[8] = {0, 0, 0, 0, 0, 0, 0, 0};

    for (int i = 0; i < 4; i++) {
        uint64_t carry = 0;
        for (int j = 0; j < 4; j++) {
            uint64_t hi, lo;
            mul64_128(a->v[i], b->v[j], &hi, &lo);

            uint64_t s1 = lo + res[i + j];
            uint64_t c1 = (s1 < lo) ? 1ULL : 0ULL;
            uint64_t s2 = s1 + carry;
            uint64_t c2 = (s2 < s1) ? 1ULL : 0ULL;

            res[i + j] = s2;
            carry = hi + c1 + c2;
        }
        int k = i + 4;
        while (carry > 0 && k < 8) {
            uint64_t s = res[k] + carry;
            carry = (s < res[k]) ? 1ULL : 0ULL;
            res[k] = s;
            k++;
        }
    }

    /* Reduce modulo 2^255 - 19 */
    uint64_t lo[4] = {res[0], res[1], res[2], res[3] & 0x7fffffffffffffffULL};
    uint64_t hi[5] = {
        (res[3] >> 63) | (res[4] << 1),
        (res[4] >> 63) | (res[5] << 1),
        (res[5] >> 63) | (res[6] << 1),
        (res[6] >> 63) | (res[7] << 1),
        res[7] >> 63
    };

    /* 19 * hi */
    uint64_t hi_mul[5];
    uint64_t carry = 0;
    for (int i = 0; i < 5; i++) {
        uint64_t p_hi, p_lo;
        mul64_128(hi[i], 19ULL, &p_hi, &p_lo);
        uint64_t s = p_lo + carry;
        uint64_t c = (s < p_lo) ? 1ULL : 0ULL;
        hi_mul[i] = s;
        carry = p_hi + c;
    }

    /* lo + 19 * hi */
    uint64_t r[5];
    uint64_t add_carry = limbs_add(lo, hi_mul, r);
    r[4] = hi_mul[4] + add_carry;

    /* Second reduction */
    uint64_t r_lo[4] = {r[0], r[1], r[2], r[3] & 0x7fffffffffffffffULL};
    uint64_t r_hi = (r[3] >> 63) | (r[4] << 1);
    uint64_t rh_hi, rh_lo;
    mul64_128(r_hi, 19ULL, &rh_hi, &rh_lo);

    uint64_t out[4];
    uint64_t c_lo = rh_lo;
    uint64_t c_hi = rh_hi;
    for (int i = 0; i < 4; i++) {
        uint64_t s = r_lo[i] + c_lo;
        uint64_t c = (s < r_lo[i]) ? 1ULL : 0ULL;
        out[i] = s;
        c_lo = c_hi + c;
        c_hi = 0;
    }

    uint64_t final_hi = (out[3] >> 63) | (c_lo << 1);
    out[3] &= 0x7fffffffffffffffULL;
    uint64_t f_hi, f_lo;
    mul64_128(final_hi, 19ULL, &f_hi, &f_lo);
    uint64_t fc_lo = f_lo;
    uint64_t fc_hi = f_hi;
    for (int i = 0; i < 4; i++) {
        uint64_t s = out[i] + fc_lo;
        uint64_t c = (s < out[i]) ? 1ULL : 0ULL;
        out[i] = s;
        fc_lo = fc_hi + c;
        fc_hi = 0;
    }

    fe_t result;
    if (limbs_ge(out, FE_P)) {
        limbs_sub(out, FE_P, result.v);
    } else {
        memcpy(result.v, out, sizeof(out));
    }
    return result;
}

static fe_t fe_pow(const fe_t *base_in, const uint64_t exp[4]) {
    fe_t res = FE_ONE;
    fe_t base = *base_in;
    for (int i = 0; i < 4; i++) {
        uint64_t l = exp[i];
        for (int b = 0; b < 64; b++) {
            if (l & 1ULL) {
                res = fe_mul(&res, &base);
            }
            base = fe_mul(&base, &base);
            l >>= 1;
        }
    }
    return res;
}

static fe_t fe_invert(const fe_t *a) {
    return fe_pow(a, FE_P_MINUS_2);
}

/* ========================================================================== */
/* 4. Scalar Modulo L (q = 2^252 + 27742317777372353535851937790883648493)    */
/* ========================================================================== */

static const uint64_t SCALAR_Q[4] = {
    0x5812631a5cf5d3edULL, 0x14def9dea2f79cd6ULL,
    0x0000000000000000ULL, 0x1000000000000000ULL
};

static void sha512_modq_parts(const uint8_t r_bytes[32], const uint8_t pk[32],
                              const uint8_t *msg, size_t msg_len, uint64_t rem[4]) {
    sha512_ctx_t ctx;
    uint8_t digest[64];
    sha512_init(&ctx);
    sha512_update(&ctx, r_bytes, 32);
    sha512_update(&ctx, pk, 32);
    if (msg_len > 0 && msg != NULL) {
        sha512_update(&ctx, msg, msg_len);
    }
    sha512_final(&ctx, digest);

    uint64_t h[8];
    for (int i = 0; i < 8; i++) {
        h[i] = load_le64(digest + i * 8);
    }

    rem[0] = rem[1] = rem[2] = rem[3] = 0;
    for (int bit_pos = 511; bit_pos >= 0; bit_pos--) {
        int limb_idx = bit_pos / 64;
        int bit_idx = bit_pos % 64;
        uint64_t carry = (h[limb_idx] >> bit_idx) & 1ULL;
        for (int i = 0; i < 4; i++) {
            uint64_t next_carry = rem[i] >> 63;
            rem[i] = (rem[i] << 1) | carry;
            carry = next_carry;
        }
        if (limbs_ge(rem, SCALAR_Q)) {
            uint64_t subbed[4];
            limbs_sub(rem, SCALAR_Q, subbed);
            memcpy(rem, subbed, sizeof(subbed));
        }
    }
}

/* ========================================================================== */
/* 5. Extended Twisted Edwards Point Operations                               */
/* ========================================================================== */

typedef struct {
    fe_t x, y, z, t;
} point_t;

static const point_t POINT_IDENTITY = {
    {{0, 0, 0, 0}},
    {{1, 0, 0, 0}},
    {{1, 0, 0, 0}},
    {{0, 0, 0, 0}}
};

static const point_t BASE_POINT_G = {
    {{0xc9562d608f25d51aULL, 0x692cc7609525a7b2ULL,
      0xc0a4e231fdd6dc5cULL, 0x216936d3cd6e53feULL}},
    {{0x6666666666666658ULL, 0x6666666666666666ULL,
      0x6666666666666666ULL, 0x6666666666666666ULL}},
    {{1, 0, 0, 0}},
    {{0x6dde8ab3a5b7dda3ULL, 0x20f09f80775152f5ULL,
      0x66ea4e8e64abe37dULL, 0x67875f0fd78b7665ULL}}
};

static point_t point_add(const point_t *p, const point_t *q) {
    fe_t py_sub_px = fe_sub(&p->y, &p->x);
    fe_t qy_sub_qx = fe_sub(&q->y, &q->x);
    fe_t a = fe_mul(&py_sub_px, &qy_sub_qx);

    fe_t py_add_px = fe_add(&p->y, &p->x);
    fe_t qy_add_qx = fe_add(&q->y, &q->x);
    fe_t b = fe_mul(&py_add_px, &qy_add_qx);

    fe_t t1 = fe_mul(&FE_TWO, &p->t);
    fe_t t2 = fe_mul(&t1, &q->t);
    fe_t c = fe_mul(&t2, &FE_D);

    fe_t z1 = fe_mul(&FE_TWO, &p->z);
    fe_t d = fe_mul(&z1, &q->z);

    fe_t e = fe_sub(&b, &a);
    fe_t f = fe_sub(&d, &c);
    fe_t g = fe_add(&d, &c);
    fe_t h = fe_add(&b, &a);

    point_t out;
    out.x = fe_mul(&e, &f);
    out.y = fe_mul(&g, &h);
    out.z = fe_mul(&f, &g);
    out.t = fe_mul(&e, &h);
    return out;
}

static int point_equal(const point_t *p, const point_t *q) {
    fe_t lhs_x = fe_mul(&p->x, &q->z);
    fe_t rhs_x = fe_mul(&q->x, &p->z);
    fe_t lhs_y = fe_mul(&p->y, &q->z);
    fe_t rhs_y = fe_mul(&q->y, &p->z);
    return fe_eq(&lhs_x, &rhs_x) && fe_eq(&lhs_y, &rhs_y);
}

static point_t point_mul(const uint64_t scalar[4], const point_t *p) {
    point_t q = POINT_IDENTITY;
    point_t base = *p;
    for (int i = 0; i < 4; i++) {
        uint64_t l = scalar[i];
        for (int b = 0; b < 64; b++) {
            if (l & 1ULL) {
                q = point_add(&q, &base);
            }
            base = point_add(&base, &base);
            l >>= 1;
        }
    }
    return q;
}

static int recover_x(const fe_t *y, int sign, fe_t *x_out) {
    fe_t y2 = fe_mul(y, y);
    fe_t num = fe_sub(&y2, &FE_ONE);
    fe_t dy2 = fe_mul(&FE_D, &y2);
    fe_t den = fe_add(&dy2, &FE_ONE);
    fe_t den_inv = fe_invert(&den);
    fe_t x2 = fe_mul(&num, &den_inv);

    if (fe_is_zero(&x2)) {
        if (sign) {
            return 0;
        }
        *x_out = FE_ZERO;
        return 1;
    }

    fe_t x = fe_pow(&x2, FE_P_PLUS_3_DIV_8);
    fe_t x_sq = fe_mul(&x, &x);
    if (!fe_eq(&x_sq, &x2)) {
        x = fe_mul(&x, &FE_SQRT_M1);
        x_sq = fe_mul(&x, &x);
    }
    if (!fe_eq(&x_sq, &x2)) {
        return 0;
    }

    int is_odd = (x.v[0] & 1ULL) != 0;
    if (is_odd != sign) {
        fe_t p_fe;
        memcpy(p_fe.v, FE_P, sizeof(FE_P));
        x = fe_sub(&p_fe, &x);
    }
    *x_out = x;
    return 1;
}

static int decompress_point(const uint8_t s[32], point_t *pt_out) {
    uint64_t limbs[4];
    for (int i = 0; i < 4; i++) {
        limbs[i] = load_le64(s + i * 8);
    }
    int sign = (limbs[3] >> 63) != 0;
    limbs[3] &= 0x7fffffffffffffffULL;

    /* Reject non-canonical y >= p */
    if (limbs_ge(limbs, FE_P)) {
        return 0;
    }

    fe_t y;
    memcpy(y.v, limbs, sizeof(limbs));
    fe_t x;
    if (!recover_x(&y, sign, &x)) {
        return 0;
    }

    pt_out->x = x;
    pt_out->y = y;
    pt_out->z = FE_ONE;
    pt_out->t = fe_mul(&x, &y);
    return 1;
}

static int is_small_order_point(const point_t *p) {
    point_t p2 = point_add(p, p);
    point_t p4 = point_add(&p2, &p2);
    point_t p8 = point_add(&p4, &p4);
    return point_equal(&p8, &POINT_IDENTITY);
}

/* ========================================================================== */
/* 6. Public Verification API                                                 */
/* ========================================================================== */

int ed25519_validate_trust_public_key(const uint8_t pk[32]) {
    point_t p;
    if (!decompress_point(pk, &p)) {
        return 0;
    }
    return is_small_order_point(&p) ? 0 : 1;
}

int ed25519_verify(const uint8_t public_key[32], const uint8_t *msg, size_t msg_len,
                   const uint8_t signature[64]) {
    point_t a_point;
    if (!decompress_point(public_key, &a_point)) {
        return 0;
    }

    point_t r_point;
    if (!decompress_point(signature, &r_point)) {
        return 0;
    }

    uint64_t s_limbs[4];
    for (int i = 0; i < 4; i++) {
        s_limbs[i] = load_le64(signature + 32 + i * 8);
    }

    /* Reject malleated s >= L (RFC 8032 Section 5.1.7) */
    if (limbs_ge(s_limbs, SCALAR_Q)) {
        return 0;
    }

    uint64_t h_scalar[4];
    sha512_modq_parts(signature, public_key, msg, msg_len, h_scalar);

    point_t left = point_mul(s_limbs, &BASE_POINT_G);
    point_t h_a = point_mul(h_scalar, &a_point);
    point_t right = point_add(&r_point, &h_a);
    return point_equal(&left, &right) ? 1 : 0;
}
