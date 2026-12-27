/* Per-thread last-error storage for the Bloodhound C ABI.
 * Standard C11 only: zero heap allocations, safe across concurrent threads.
 * Also implements the Arrow C Data Interface (ArrowSchema / ArrowArray /
 * ArrowArrayStream) builders used by Blood's @export stream bridge. */
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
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

/* ── Arrow C Data Interface (ABI-stable standard layouts) ───────────────── */

struct ArrowSchema {
    const char *format;
    const char *name;
    const char *metadata;
    int64_t flags;
    int64_t n_children;
    struct ArrowSchema **children;
    struct ArrowSchema *dictionary;
    void (*release)(struct ArrowSchema *);
    void *private_data;
};

struct ArrowArray {
    int64_t length;
    int64_t null_count;
    int64_t offset;
    int64_t n_buffers;
    int64_t n_children;
    const void **buffers;
    struct ArrowArray **children;
    struct ArrowArray *dictionary;
    void (*release)(struct ArrowArray *);
    void *private_data;
};

struct ArrowArrayStream {
    int (*get_schema)(struct ArrowArrayStream *, struct ArrowSchema *);
    int (*get_next)(struct ArrowArrayStream *, struct ArrowArray *);
    const char *(*get_last_error)(struct ArrowArrayStream *);
    void (*release)(struct ArrowArrayStream *);
    void *private_data;
};

#define BH_ARROW_FLAG_NULLABLE 2

typedef struct {
    char *name;
    char *format;
    int nullable;
} BhArrowField;

typedef struct {
    int64_t n_fields;
    BhArrowField *fields;
    struct ArrowArray **cols;
    int64_t n_rows;
    int finalized;
    int emitted;
    char last_error[256];
} BhArrowStreamState;

static char *bh_c_strdup_n(const uint8_t *p, size_t n) {
    char *out = (char *)malloc(n + 1);
    if (!out) {
        return NULL;
    }
    if (n > 0 && p) {
        memcpy(out, p, n);
    }
    out[n] = 0;
    return out;
}

static void *bh_c_copy_bytes(const uint8_t *src, size_t n, int always_alloc) {
    if (!src || n == 0) {
        if (!always_alloc) {
            return NULL;
        }
        void *p = calloc(1, 1);
        return p;
    }
    void *p = malloc(n);
    if (p) {
        memcpy(p, src, n);
    }
    return p;
}

static void bh_release_schema_node(struct ArrowSchema *node) {
    if (!node || !node->release) {
        return;
    }
    if (node->format) {
        free((void *)node->format);
        node->format = NULL;
    }
    if (node->name) {
        free((void *)node->name);
        node->name = NULL;
    }
    if (node->metadata) {
        free((void *)node->metadata);
        node->metadata = NULL;
    }
    if (node->children) {
        for (int64_t i = 0; i < node->n_children; i++) {
            struct ArrowSchema *child = node->children[i];
            if (child) {
                if (child->release) {
                    child->release(child);
                }
                free(child);
            }
        }
        free(node->children);
        node->children = NULL;
    }
    if (node->dictionary) {
        struct ArrowSchema *dict = node->dictionary;
        if (dict->release) {
            dict->release(dict);
        }
        free(dict);
        node->dictionary = NULL;
    }
    node->n_children = 0;
    node->release = NULL;
}

static void bh_release_array_node(struct ArrowArray *node) {
    if (!node || !node->release) {
        return;
    }
    if (node->children) {
        for (int64_t i = 0; i < node->n_children; i++) {
            struct ArrowArray *child = node->children[i];
            if (child) {
                if (child->release) {
                    child->release(child);
                }
                free(child);
            }
        }
        free(node->children);
        node->children = NULL;
    }
    if (node->dictionary) {
        struct ArrowArray *dict = node->dictionary;
        if (dict->release) {
            dict->release(dict);
        }
        free(dict);
        node->dictionary = NULL;
    }
    if (node->private_data) {
        void **bufs = (void **)node->private_data;
        for (int64_t i = 0; i < node->n_buffers; i++) {
            if (bufs[i]) {
                free(bufs[i]);
            }
        }
        free(bufs);
        node->private_data = NULL;
    }
    node->n_buffers = 0;
    node->n_children = 0;
    node->release = NULL;
}

static const char *bh_arrow_stream_last_error(struct ArrowArrayStream *st) {
    if (!st || !st->private_data) {
        return "";
    }
    BhArrowStreamState *s = (BhArrowStreamState *)st->private_data;
    return s->last_error;
}

static int bh_arrow_stream_get_schema(struct ArrowArrayStream *st, struct ArrowSchema *out) {
    if (!st || !out || !st->private_data || !st->release) {
        return 22; /* EINVAL */
    }
    memset(out, 0, sizeof(*out));
    BhArrowStreamState *s = (BhArrowStreamState *)st->private_data;
    struct ArrowSchema **kids = NULL;
    if (s->n_fields > 0) {
        kids = (struct ArrowSchema **)calloc((size_t)s->n_fields, sizeof(struct ArrowSchema *));
        if (!kids) {
            snprintf(s->last_error, sizeof(s->last_error), "out of memory building arrow schema");
            return 12; /* ENOMEM */
        }
        for (int64_t i = 0; i < s->n_fields; i++) {
            struct ArrowSchema *child = (struct ArrowSchema *)calloc(1, sizeof(struct ArrowSchema));
            char *fmt = child ? bh_c_strdup_n((const uint8_t *)s->fields[i].format,
                                              strlen(s->fields[i].format)) : NULL;
            char *nm = child ? bh_c_strdup_n((const uint8_t *)s->fields[i].name,
                                             strlen(s->fields[i].name)) : NULL;
            if (!child || !fmt || !nm) {
                free(fmt);
                free(nm);
                free(child);
                for (int64_t j = 0; j < i; j++) {
                    if (kids[j]) {
                        if (kids[j]->release) {
                            kids[j]->release(kids[j]);
                        }
                        free(kids[j]);
                    }
                }
                free(kids);
                snprintf(s->last_error, sizeof(s->last_error), "out of memory building arrow schema field");
                return 12;
            }
            child->format = fmt;
            child->name = nm;
            child->flags = s->fields[i].nullable ? BH_ARROW_FLAG_NULLABLE : 0;
            child->n_children = 0;
            child->release = bh_release_schema_node;
            kids[i] = child;
        }
    }
    char *root_fmt = bh_c_strdup_n((const uint8_t *)"+s", 2);
    char *root_nm = bh_c_strdup_n((const uint8_t *)"", 0);
    if (!root_fmt || !root_nm) {
        free(root_fmt);
        free(root_nm);
        if (kids) {
            for (int64_t j = 0; j < s->n_fields; j++) {
                if (kids[j]) {
                    if (kids[j]->release) {
                        kids[j]->release(kids[j]);
                    }
                    free(kids[j]);
                }
            }
            free(kids);
        }
        snprintf(s->last_error, sizeof(s->last_error), "out of memory building arrow root schema");
        return 12;
    }
    out->format = root_fmt;
    out->name = root_nm;
    out->metadata = NULL;
    out->flags = 0;
    out->n_children = s->n_fields;
    out->children = kids;
    out->dictionary = NULL;
    out->release = bh_release_schema_node;
    out->private_data = NULL;
    return 0;
}

static int bh_arrow_stream_get_next(struct ArrowArrayStream *st, struct ArrowArray *out) {
    if (!st || !out || !st->private_data || !st->release) {
        return 22;
    }
    memset(out, 0, sizeof(*out));
    BhArrowStreamState *s = (BhArrowStreamState *)st->private_data;
    if (!s->finalized) {
        snprintf(s->last_error, sizeof(s->last_error), "arrow stream not finalized");
        return 22;
    }
    if (s->emitted) {
        return 0; /* end of stream: out->release remains NULL */
    }
    s->emitted = 1;
    void **bufs = (void **)calloc(1, sizeof(void *));
    if (!bufs) {
        snprintf(s->last_error, sizeof(s->last_error), "out of memory building arrow batch");
        return 12;
    }
    out->length = s->n_rows;
    out->null_count = 0;
    out->offset = 0;
    out->n_buffers = 1;
    out->buffers = (const void **)bufs;
    out->n_children = s->n_fields;
    out->children = s->cols;
    out->dictionary = NULL;
    out->release = bh_release_array_node;
    out->private_data = bufs;
    s->cols = NULL;
    return 0;
}

static void bh_arrow_stream_release(struct ArrowArrayStream *st) {
    if (!st || !st->release) {
        return;
    }
    st->release = NULL;
    BhArrowStreamState *s = (BhArrowStreamState *)st->private_data;
    st->private_data = NULL;
    if (!s) {
        return;
    }
    if (s->fields) {
        for (int64_t i = 0; i < s->n_fields; i++) {
            free(s->fields[i].name);
            free(s->fields[i].format);
        }
        free(s->fields);
        s->fields = NULL;
    }
    if (s->cols) {
        for (int64_t i = 0; i < s->n_fields; i++) {
            struct ArrowArray *col = s->cols[i];
            if (col) {
                if (col->release) {
                    col->release(col);
                }
                free(col);
            }
        }
        free(s->cols);
        s->cols = NULL;
    }
    free(s);
}

static BhArrowStreamState *bh_arrow_stream_state(uint64_t ptr) {
    struct ArrowArrayStream *st = (struct ArrowArrayStream *)(uintptr_t)ptr;
    if (!st || !st->release) {
        return NULL;
    }
    return (BhArrowStreamState *)st->private_data;
}

uint64_t bh_c_arrow_stream_alloc(void) {
    struct ArrowArrayStream *pub = (struct ArrowArrayStream *)calloc(1, sizeof(struct ArrowArrayStream));
    BhArrowStreamState *s = (BhArrowStreamState *)calloc(1, sizeof(BhArrowStreamState));
    if (!pub || !s) {
        free(pub);
        free(s);
        return 0;
    }
    pub->get_schema = bh_arrow_stream_get_schema;
    pub->get_next = bh_arrow_stream_get_next;
    pub->get_last_error = bh_arrow_stream_last_error;
    pub->release = bh_arrow_stream_release;
    pub->private_data = s;
    return (uint64_t)(uintptr_t)pub;
}

uint8_t bh_c_arrow_stream_add_field(uint64_t ptr, const uint8_t *name, size_t name_len,
                                    const uint8_t *format, size_t format_len, uint8_t nullable) {
    BhArrowStreamState *s = bh_arrow_stream_state(ptr);
    if (!s || s->finalized) {
        return 0;
    }
    BhArrowField *nf = (BhArrowField *)realloc(s->fields, (size_t)(s->n_fields + 1) * sizeof(BhArrowField));
    if (!nf) {
        return 0;
    }
    s->fields = nf;
    struct ArrowArray **nc = (struct ArrowArray **)realloc(s->cols, (size_t)(s->n_fields + 1) * sizeof(struct ArrowArray *));
    if (!nc) {
        return 0;
    }
    s->cols = nc;
    s->cols[s->n_fields] = NULL;
    BhArrowField *f = &s->fields[s->n_fields];
    f->name = bh_c_strdup_n(name, name_len);
    f->format = bh_c_strdup_n(format, format_len);
    f->nullable = nullable ? 1 : 0;
    if (!f->name || !f->format) {
        free(f->name);
        free(f->format);
        return 0;
    }
    s->n_fields += 1;
    return 1;
}

static struct ArrowArray *bh_c_arrow_make_column(BhArrowStreamState *s, uint64_t col,
                                                 int64_t n_buffers, int64_t length,
                                                 int64_t null_count, int64_t offset,
                                                 uint8_t has_validity, const uint8_t *validity,
                                                 size_t validity_len, const uint8_t *b1, size_t b1_len,
                                                 const uint8_t *b2, size_t b2_len) {
    if (!s || s->finalized || col >= (uint64_t)s->n_fields || s->cols[col] != NULL) {
        return NULL;
    }
    struct ArrowArray *arr = (struct ArrowArray *)calloc(1, sizeof(struct ArrowArray));
    void **bufs = (void **)calloc((size_t)n_buffers, sizeof(void *));
    if (!arr || !bufs) {
        free(arr);
        free(bufs);
        return NULL;
    }
    if (has_validity) {
        bufs[0] = bh_c_copy_bytes(validity, validity_len, 1);
    } else {
        bufs[0] = NULL;
    }
    if (n_buffers >= 2) {
        bufs[1] = bh_c_copy_bytes(b1, b1_len, 1);
    }
    if (n_buffers >= 3) {
        bufs[2] = bh_c_copy_bytes(b2, b2_len, 1);
    }
    if ((has_validity && !bufs[0]) || !bufs[1] || (n_buffers >= 3 && !bufs[2])) {
        for (int64_t i = 0; i < n_buffers; i++) {
            free(bufs[i]);
        }
        free(bufs);
        free(arr);
        return NULL;
    }
    arr->length = length;
    arr->null_count = null_count;
    arr->offset = offset;
    arr->n_buffers = n_buffers;
    arr->n_children = 0;
    arr->buffers = (const void **)bufs;
    arr->children = NULL;
    arr->dictionary = NULL;
    arr->release = bh_release_array_node;
    arr->private_data = bufs;
    s->cols[col] = arr;
    return arr;
}

uint8_t bh_c_arrow_stream_set_fixed(uint64_t ptr, uint64_t col, uint64_t length,
                                    uint64_t null_count, uint64_t offset, uint8_t has_validity,
                                    const uint8_t *validity, size_t validity_len,
                                    const uint8_t *values, size_t values_len) {
    BhArrowStreamState *s = bh_arrow_stream_state(ptr);
    struct ArrowArray *arr = bh_c_arrow_make_column(
        s, col, 2, (int64_t)length, (int64_t)null_count, (int64_t)offset,
        has_validity, validity, validity_len, values, values_len, NULL, 0);
    return arr ? 1 : 0;
}

uint8_t bh_c_arrow_stream_set_binary(uint64_t ptr, uint64_t col, uint64_t length,
                                     uint64_t null_count, uint64_t offset, uint8_t has_validity,
                                     const uint8_t *validity, size_t validity_len,
                                     const uint8_t *offsets, size_t offsets_len,
                                     const uint8_t *data, size_t data_len) {
    BhArrowStreamState *s = bh_arrow_stream_state(ptr);
    struct ArrowArray *arr = bh_c_arrow_make_column(
        s, col, 3, (int64_t)length, (int64_t)null_count, (int64_t)offset,
        has_validity, validity, validity_len, offsets, offsets_len, data, data_len);
    return arr ? 1 : 0;
}

uint8_t bh_c_arrow_stream_finalize(uint64_t ptr) {
    BhArrowStreamState *s = bh_arrow_stream_state(ptr);
    if (!s || s->finalized) {
        return 0;
    }
    int64_t rows = 0;
    for (int64_t i = 0; i < s->n_fields; i++) {
        if (!s->cols || !s->cols[i]) {
            snprintf(s->last_error, sizeof(s->last_error), "arrow stream column %lld not set", (long long)i);
            return 0;
        }
        if (i == 0) {
            rows = s->cols[i]->length;
        } else if (s->cols[i]->length != rows) {
            snprintf(s->last_error, sizeof(s->last_error), "arrow stream column length mismatch");
            return 0;
        }
    }
    s->n_rows = rows;
    s->finalized = 1;
    return 1;
}

void bh_c_arrow_stream_destroy(uint64_t ptr) {
    struct ArrowArrayStream *st = (struct ArrowArrayStream *)(uintptr_t)ptr;
    if (!st) {
        return;
    }
    if (st->release) {
        st->release(st);
    }
    free(st);
}
