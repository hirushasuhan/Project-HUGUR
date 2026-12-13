/*
 * HUGUR AI / PAI Native Launcher - Strict JSON Manifest Parser & Signature Verifier
 */

#define JSMN_STRICT
#define JSMN_PARENT_LINKS
#define JSMN_STATIC
#include "jsmn.h"

#include "ed25519_verify.h"
#include "manifest_parser.h"

#include <stdlib.h>
#include <string.h>

#define PAI_MAX_JSON_TOKENS 262144u
#define PAI_MAX_JSON_DEPTH  64

static int hex_nibble(uint8_t c) {
    if (c >= '0' && c <= '9') return (int)(c - '0');
    if (c >= 'a' && c <= 'f') return (int)(c - 'a' + 10);
    if (c >= 'A' && c <= 'F') return (int)(c - 'A' + 10);
    return -1;
}

static int is_valid_lower_sha256(const char *s, size_t len) {
    if (len != PAI_SHA256_HEX_LEN) {
        return 0;
    }
    for (size_t i = 0; i < len; i++) {
        char c = s[i];
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) {
            return 0;
        }
    }
    return 1;
}

int pai_parse_signature(const uint8_t *raw, size_t raw_len, uint8_t sig_out[64]) {
    if (!raw || !sig_out) {
        return 0;
    }
    if (raw_len == 64) {
        memcpy(sig_out, raw, 64);
        return 1;
    }
    /* Strip optional trailing \r\n or \n */
    size_t trimmed_len = raw_len;
    if (trimmed_len >= 2 && raw[trimmed_len - 2] == '\r' && raw[trimmed_len - 1] == '\n') {
        trimmed_len -= 2;
    } else if (trimmed_len >= 1 && raw[trimmed_len - 1] == '\n') {
        trimmed_len -= 1;
    }

    if (trimmed_len != 128) {
        return 0;
    }
    for (size_t i = 0; i < 64; i++) {
        int hi = hex_nibble(raw[i * 2]);
        int lo = hex_nibble(raw[i * 2 + 1]);
        if (hi < 0 || lo < 0) {
            return 0;
        }
        sig_out[i] = (uint8_t)((hi << 4) | lo);
    }
    return 1;
}

int pai_verify_manifest_signature(const uint8_t *manifest_bytes, size_t manifest_len,
                                  const uint8_t *sig_raw, size_t sig_raw_len,
                                  const pai_trust_key_t *keys, size_t key_count) {
    if (!manifest_bytes || manifest_len == 0 || manifest_len > PAI_MAX_MANIFEST_BYTES) {
        return 0;
    }
    if (!keys || key_count == 0) {
        return 0;
    }

    /* Validate ALL trust keys upfront (including revoked keys) matching core/src/updater.rs */
    for (size_t i = 0; i < key_count; i++) {
        if (!ed25519_validate_trust_public_key(keys[i].public_key)) {
            return 0;
        }
    }

    uint8_t sig_bytes[64];
    if (!pai_parse_signature(sig_raw, sig_raw_len, sig_bytes)) {
        return 0;
    }

    for (size_t i = 0; i < key_count; i++) {
        if (keys[i].revoked) {
            continue;
        }
        if (ed25519_verify(keys[i].public_key, manifest_bytes, manifest_len, sig_bytes)) {
            return 1;
        }
    }
    return 0;
}

/* ========================================================================== */
/* Strict JSON Tokenization & Validation                                      */
/* ========================================================================== */

static int tok_len(const jsmntok_t *t) {
    return t->end - t->start;
}

static int tok_eq_str(const char *json, const jsmntok_t *t, const char *s) {
    if (t->type != JSMN_STRING) {
        return 0;
    }
    size_t slen = strlen(s);
    int tlen = tok_len(t);
    if (tlen < 0 || (size_t)tlen != slen) {
        return 0;
    }
    return memcmp(json + t->start, s, slen) == 0;
}

static int tok_eq_tok(const char *json, const jsmntok_t *a, const jsmntok_t *b) {
    int alen = tok_len(a);
    int blen = tok_len(b);
    if (alen != blen || alen < 0) {
        return 0;
    }
    return memcmp(json + a->start, json + b->start, (size_t)alen) == 0;
}

static int is_valid_primitive(const char *json, const jsmntok_t *t) {
    int len = tok_len(t);
    if (len <= 0) {
        return 0;
    }
    const char *s = json + t->start;
    if ((len == 4 && memcmp(s, "true", 4) == 0) ||
        (len == 5 && memcmp(s, "false", 5) == 0) ||
        (len == 4 && memcmp(s, "null", 4) == 0)) {
        return 1;
    }
    /* Strict JSON number check */
    int i = 0;
    if (s[i] == '-') {
        i++;
        if (i >= len) return 0;
    }
    if (s[i] == '0') {
        i++;
    } else if (s[i] >= '1' && s[i] <= '9') {
        while (i < len && s[i] >= '0' && s[i] <= '9') i++;
    } else {
        return 0;
    }
    if (i < len && s[i] == '.') {
        i++;
        if (i >= len || s[i] < '0' || s[i] > '9') return 0;
        while (i < len && s[i] >= '0' && s[i] <= '9') i++;
    }
    if (i < len && (s[i] == 'e' || s[i] == 'E')) {
        i++;
        if (i < len && (s[i] == '+' || s[i] == '-')) i++;
        if (i >= len || s[i] < '0' || s[i] > '9') return 0;
        while (i < len && s[i] >= '0' && s[i] <= '9') i++;
    }
    return i == len;
}

/* Rejects backslash escapes and control chars in JSON object keys. */
static int is_clean_json_key(const char *json, const jsmntok_t *t) {
    if (t->type != JSMN_STRING || t->size != 1) {
        return 0;
    }
    int len = tok_len(t);
    if (len <= 0) {
        return 0;
    }
    const char *s = json + t->start;
    for (int i = 0; i < len; i++) {
        unsigned char c = (unsigned char)s[i];
        if (c < 0x20 || c == '\\') {
            return 0;
        }
    }
    return 1;
}

/* Validates a POSIX relative path key inside "files", matching core/src/updater.rs. */
static int is_safe_manifest_rel_path(const char *s, int len) {
    if (len <= 0) {
        return 0;
    }
    if (s[0] == '/' || s[0] == '\\') {
        return 0;
    }
    int seg_start = 0;
    for (int i = 0; i <= len; i++) {
        if (i < len) {
            unsigned char c = (unsigned char)s[i];
            if (c < 0x20 || c == '\\' || c == ':') {
                return 0;
            }
        }
        if (i == len || s[i] == '/') {
            int seg_len = i - seg_start;
            if (seg_len == 0) {
                return 0; /* empty segment or trailing '/' */
            }
            if ((seg_len == 1 && s[seg_start] == '.') ||
                (seg_len == 2 && s[seg_start] == '.' && s[seg_start + 1] == '.')) {
                return 0;
            }
            seg_start = i + 1;
        }
    }
    return 1;
}

/* Returns the index immediately after the subtree rooted at idx, or -1 on error. */
static int skip_token_subtree(const jsmntok_t *tokens, int count, int idx, int depth) {
    if (idx < 0 || idx >= count || depth > PAI_MAX_JSON_DEPTH) {
        return -1;
    }
    const jsmntok_t *t = &tokens[idx];
    if (t->type == JSMN_STRING || t->type == JSMN_PRIMITIVE) {
        if (t->size == 0) {
            return idx + 1;
        }
        /* Object key token has size == 1 (its value follows immediately) */
        if (t->type == JSMN_STRING && t->size == 1) {
            return skip_token_subtree(tokens, count, idx + 1, depth + 1);
        }
        return -1;
    }
    if (t->type == JSMN_ARRAY) {
        int cur = idx + 1;
        for (int i = 0; i < t->size; i++) {
            cur = skip_token_subtree(tokens, count, cur, depth + 1);
            if (cur < 0) return -1;
        }
        return cur;
    }
    if (t->type == JSMN_OBJECT) {
        int cur = idx + 1;
        for (int i = 0; i < t->size; i++) {
            if (cur >= count || tokens[cur].type != JSMN_STRING || tokens[cur].size != 1) {
                return -1;
            }
            cur = skip_token_subtree(tokens, count, cur + 1, depth + 1);
            if (cur < 0) return -1;
        }
        return cur;
    }
    return -1;
}

/*
 * Recursively validates every JSON node:
 *  - Strict primitives (true/false/null/valid JSON numbers)
 *  - No backslash escapes in keys
 *  - No duplicate keys in any object
 * Returns next token index on success, or -1 on error.
 */
static int validate_node_recursive(const char *json, const jsmntok_t *tokens, int count,
                                   int idx, int depth) {
    if (idx < 0 || idx >= count || depth > PAI_MAX_JSON_DEPTH) {
        return -1;
    }
    const jsmntok_t *t = &tokens[idx];
    if (t->type == JSMN_PRIMITIVE) {
        if (t->size != 0 || !is_valid_primitive(json, t)) {
            return -1;
        }
        return idx + 1;
    }
    if (t->type == JSMN_STRING) {
        if (t->size != 0) {
            return -1;
        }
        return idx + 1;
    }
    if (t->type == JSMN_ARRAY) {
        int cur = idx + 1;
        for (int i = 0; i < t->size; i++) {
            cur = validate_node_recursive(json, tokens, count, cur, depth + 1);
            if (cur < 0) return -1;
        }
        return cur;
    }
    if (t->type == JSMN_OBJECT) {
        int nkeys = t->size;
        int *key_indices = NULL;
        if (nkeys > 0) {
            key_indices = (int *)malloc((size_t)nkeys * sizeof(int));
            if (!key_indices) return -1;
        }
        int cur = idx + 1;
        for (int i = 0; i < nkeys; i++) {
            if (cur >= count || !is_clean_json_key(json, &tokens[cur])) {
                free(key_indices);
                return -1;
            }
            /* Reject duplicate keys within this object */
            for (int j = 0; j < i; j++) {
                if (tok_eq_tok(json, &tokens[key_indices[j]], &tokens[cur])) {
                    free(key_indices);
                    return -1;
                }
            }
            key_indices[i] = cur;
            cur = validate_node_recursive(json, tokens, count, cur + 1, depth + 1);
            if (cur < 0) {
                free(key_indices);
                return -1;
            }
        }
        free(key_indices);
        return cur;
    }
    return -1;
}

/* Finds a direct child value token index for `key` inside object at `obj_idx`, or -1. */
static int find_object_key(const char *json, const jsmntok_t *tokens, int count,
                           int obj_idx, const char *key) {
    if (obj_idx < 0 || obj_idx >= count || tokens[obj_idx].type != JSMN_OBJECT) {
        return -1;
    }
    int cur = obj_idx + 1;
    for (int i = 0; i < tokens[obj_idx].size; i++) {
        if (cur >= count || tokens[cur].type != JSMN_STRING || tokens[cur].size != 1) {
            return -1;
        }
        int val_idx = cur + 1;
        if (val_idx >= count) {
            return -1;
        }
        if (tok_eq_str(json, &tokens[cur], key)) {
            return val_idx;
        }
        cur = skip_token_subtree(tokens, count, val_idx, 1);
        if (cur < 0) {
            return -1;
        }
    }
    return -1;
}

/* Tokenizes and strictly validates the entire manifest JSON. Caller frees *tokens_out. */
static int parse_and_validate_manifest(const char *json, size_t json_len,
                                       jsmntok_t **tokens_out, int *count_out) {
    if (!json || json_len == 0 || json_len > PAI_MAX_MANIFEST_BYTES) {
        return 0;
    }
    /* Reject embedded NUL bytes */
    if (memchr(json, '\0', json_len) != NULL) {
        return 0;
    }

    jsmn_parser p;
    jsmn_init(&p);
    int needed = jsmn_parse(&p, json, json_len, NULL, 0);
    if (needed <= 0 || (unsigned int)needed > PAI_MAX_JSON_TOKENS) {
        return 0;
    }

    jsmntok_t *tokens = (jsmntok_t *)malloc((size_t)needed * sizeof(jsmntok_t));
    if (!tokens) {
        return 0;
    }

    jsmn_init(&p);
    int parsed = jsmn_parse(&p, json, json_len, tokens, (unsigned int)needed);
    if (parsed != needed || tokens[0].type != JSMN_OBJECT) {
        free(tokens);
        return 0;
    }

    /* Validate entire root object recursively and ensure zero trailing tokens */
    int end_idx = validate_node_recursive(json, tokens, parsed, 0, 0);
    if (end_idx != parsed) {
        free(tokens);
        return 0;
    }

    /* Ensure only JSON whitespace follows the root object */
    for (size_t pos = (size_t)tokens[0].end; pos < json_len; pos++) {
        char c = json[pos];
        if (c != ' ' && c != '\t' && c != '\r' && c != '\n') {
            free(tokens);
            return 0;
        }
    }

    /* Validate "files" object if present (required for manifests) */
    int files_idx = find_object_key(json, tokens, parsed, 0, "files");
    if (files_idx < 0 || tokens[files_idx].type != JSMN_OBJECT || tokens[files_idx].size <= 0) {
        free(tokens);
        return 0;
    }

    int cur = files_idx + 1;
    for (int i = 0; i < tokens[files_idx].size; i++) {
        const jsmntok_t *path_tok = &tokens[cur];
        if (!is_safe_manifest_rel_path(json + path_tok->start, tok_len(path_tok))) {
            free(tokens);
            return 0;
        }
        int entry_idx = cur + 1;
        if (entry_idx >= parsed || tokens[entry_idx].type != JSMN_OBJECT) {
            free(tokens);
            return 0;
        }
        int sha_idx = find_object_key(json, tokens, parsed, entry_idx, "sha256");
        if (sha_idx < 0 || tokens[sha_idx].type != JSMN_STRING) {
            free(tokens);
            return 0;
        }
        if (!is_valid_lower_sha256(json + tokens[sha_idx].start, (size_t)tok_len(&tokens[sha_idx]))) {
            free(tokens);
            return 0;
        }
        cur = skip_token_subtree(tokens, parsed, entry_idx, 1);
        if (cur < 0) {
            free(tokens);
            return 0;
        }
    }

    *tokens_out = tokens;
    *count_out = parsed;
    return 1;
}

int pai_manifest_validate_strict(const char *json, size_t json_len) {
    jsmntok_t *tokens = NULL;
    int count = 0;
    if (!parse_and_validate_manifest(json, json_len, &tokens, &count)) {
        return 0;
    }
    free(tokens);
    return 1;
}

int pai_manifest_extract_tag_or_version(const char *json, size_t json_len,
                                        char *out, size_t out_cap) {
    if (!out || out_cap < 2) {
        return 0;
    }
    jsmntok_t *tokens = NULL;
    int count = 0;
    if (!parse_and_validate_manifest(json, json_len, &tokens, &count)) {
        return 0;
    }

    int val_idx = find_object_key(json, tokens, count, 0, "tag");
    if (val_idx < 0 || tokens[val_idx].type != JSMN_STRING) {
        val_idx = find_object_key(json, tokens, count, 0, "version");
    }
    if (val_idx < 0 || tokens[val_idx].type != JSMN_STRING) {
        free(tokens);
        return 0;
    }

    int vlen = tok_len(&tokens[val_idx]);
    if (vlen <= 0 || (size_t)vlen >= out_cap) {
        free(tokens);
        return 0;
    }

    const char *src = json + tokens[val_idx].start;
    for (int i = 0; i < vlen; i++) {
        unsigned char c = (unsigned char)src[i];
        if (c < 0x20 || c >= 0x7f || c == '\\') {
            free(tokens);
            return 0;
        }
    }

    memcpy(out, src, (size_t)vlen);
    out[vlen] = '\0';
    free(tokens);
    return 1;
}

int pai_manifest_extract_file_sha256(const char *json, size_t json_len,
                                     const char *rel_path, char sha256_out[65]) {
    if (!rel_path || !sha256_out) {
        return 0;
    }
    jsmntok_t *tokens = NULL;
    int count = 0;
    if (!parse_and_validate_manifest(json, json_len, &tokens, &count)) {
        return 0;
    }

    int files_idx = find_object_key(json, tokens, count, 0, "files");
    if (files_idx < 0) {
        free(tokens);
        return 0;
    }
    int entry_idx = find_object_key(json, tokens, count, files_idx, rel_path);
    if (entry_idx < 0 || tokens[entry_idx].type != JSMN_OBJECT) {
        free(tokens);
        return 0;
    }
    int sha_idx = find_object_key(json, tokens, count, entry_idx, "sha256");
    if (sha_idx < 0 || tokens[sha_idx].type != JSMN_STRING) {
        free(tokens);
        return 0;
    }

    const char *src = json + tokens[sha_idx].start;
    int slen = tok_len(&tokens[sha_idx]);
    if (!is_valid_lower_sha256(src, (size_t)slen)) {
        free(tokens);
        return 0;
    }

    memcpy(sha256_out, src, PAI_SHA256_HEX_LEN);
    sha256_out[PAI_SHA256_HEX_LEN] = '\0';
    free(tokens);
    return 1;
}
