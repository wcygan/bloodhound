/* Per-thread last-error storage for the Bloodhound C ABI.
 * Standard C11 only: zero heap allocations, safe across concurrent threads. */
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#if defined(_MSC_VER)
#define BH_TLS __declspec(thread)
#else
#define BH_TLS _Thread_local
#endif

static BH_TLS uint8_t bh_err_buf[1024];
static BH_TLS size_t bh_err_len = 0;

void bh_err_clear(void) {
    bh_err_len = 0;
}

void bh_err_set(const uint8_t *msg, size_t len) {
    if (!msg || len == 0) {
        bh_err_len = 0;
        return;
    }
    if (len >= sizeof(bh_err_buf)) {
        len = sizeof(bh_err_buf) - 1;
    }
    memcpy(bh_err_buf, msg, len);
    bh_err_buf[len] = 0;
    bh_err_len = len;
}

size_t bh_err_copy(uint8_t *out, size_t cap) {
    if (out && cap > 0 && bh_err_len > 0) {
        size_t n = bh_err_len < cap ? bh_err_len : cap;
        memcpy(out, bh_err_buf, n);
    }
    return bh_err_len;
}

void bh_copy_at(uint8_t *dst, size_t dst_cap, size_t offset,
                const uint8_t *src, size_t len) {
    if (!dst || !src || len == 0 || offset > dst_cap || len > dst_cap - offset) {
        return;
    }
    memcpy(dst + offset, src, len);
}

void bh_zero_at(uint8_t *dst, size_t dst_cap, size_t offset, size_t len) {
    if (!dst || len == 0 || offset > dst_cap || len > dst_cap - offset) {
        return;
    }
    memset(dst + offset, 0, len);
}
