/* tilekern.c - "Native Tile Helpers": the per-tile worker kernels of tileset/weld.py (plan), seam_normals.py
 * (corner_normals), mesh_arrays.py (edges_of) and native_mesh.py (pixels_rgba) in plain C.
 *
 * Loaded by tileset/tile_native.py through ctypes.CDLL, which releases the GIL for the whole call: cesium-native's
 * load threads run these in parallel, where the numpy versions take turns on the GIL between array operations.
 *
 * Freestanding on purpose: no libc, no libm, no allocation. The caller passes every output and scratch buffer
 * (sizes from the tk_*_scratch functions), so the library has no undefined symbols on any platform and builds
 * from one machine for Linux, macOS and Windows without an SDK (scripts/build_tile_native.py). All functions are
 * pure (no globals): safe to call from any number of threads at once.
 *
 * Results: weld, edges and pixels are bit-identical to the numpy code; seam normals agree within one 1/32767
 * quantisation step (float32 sums in a different order), see tests/test_tile_native.py.
 */
#include <stddef.h>
#include <stdint.h>

#if defined(_WIN32)
#define TK_API __declspec(dllexport)
int _fltused = 0; /* the MSVC ABI expects it in any image that uses floating point */
#else
#define TK_API __attribute__((visibility("default")))
#endif

#define TK_VERSION 1

TK_API int tk_version(void) { return TK_VERSION; }

/* ---- helpers ------------------------------------------------------------------------------------------- */
static inline uint64_t mix64(uint64_t x) {
    x ^= x >> 33; x *= 0xff51afd7ed558ccdULL; x ^= x >> 33; x *= 0xc4ceb9fe1a85ec53ULL; x ^= x >> 33;
    return x;
}

static int64_t pow2_at_least(int64_t n) { int64_t c = 16; while (c < 2 * n) c <<= 1; return c; }

/* round half to even, like numpy.rint, for |x| < 2**52 (exact under the default rounding mode) */
static inline double rint_d(double x) {
    const double big = 4503599627370496.0;  /* 2**52 */
    if (x >= big || x <= -big) return x;
    volatile double t = x >= 0 ? x + big : x - big;  /* volatile: no re-association */
    return x >= 0 ? t - big : t + big;
}
static inline float rint_f(float x) {
    const float big = 8388608.0f;  /* 2**23 */
    if (x >= big || x <= -big) return x;
    volatile float t = x >= 0 ? x + big : x - big;
    return x >= 0 ? t - big : t + big;
}

static void fill_i32(int32_t *p, int64_t n, int32_t v) { for (int64_t i = 0; i < n; i++) p[i] = v; }
static void fill_f32(float *p, int64_t n, float v) { for (int64_t i = 0; i < n; i++) p[i] = v; }

static inline uint32_t unneg0(uint32_t b) { return b == 0x80000000u ? 0u : b; }

/* ---- weld (tileset/weld.plan without vertex colours) ----------------------------------------------------
 * One vertex per distinct float32 position (exact bits, -0 == +0). head[i] = first vertex with i's position;
 * rep = the vertices that are their own head (ascending) = numpy's unique(first copy); wid = rank of head in
 * rep. keep: faces whose three corners are on three distinct positions; wfaces: the kept faces on wid.
 * Returns n_rep; *n_keep_out = kept faces. */
TK_API int64_t tk_weld_scratch(int64_t n_v) { return pow2_at_least(n_v) + 2 * n_v; }   /* int32 elements */

TK_API int64_t tk_weld(const float *V, int64_t n_v, const int32_t *F, int64_t n_f, uint8_t *keep,
                       int32_t *rep, int32_t *wfaces, int64_t *n_keep_out, int32_t *scratch) {
    int64_t cap = pow2_at_least(n_v), mask = cap - 1;
    int32_t *tab = scratch, *head = scratch + cap, *wid = head + n_v;
    fill_i32(tab, cap, -1);
    const uint32_t *B = (const uint32_t *)V;
    for (int64_t i = 0; i < n_v; i++) {
        uint32_t b0 = unneg0(B[3 * i]), b1 = unneg0(B[3 * i + 1]), b2 = unneg0(B[3 * i + 2]);
        uint64_t h = mix64(((uint64_t)b0 << 32 | b1) ^ mix64(b2)) & (uint64_t)mask;
        for (;;) {
            int32_t j = tab[h];
            if (j < 0) { tab[h] = (int32_t)i; head[i] = (int32_t)i; break; }
            if (unneg0(B[3 * j]) == b0 && unneg0(B[3 * j + 1]) == b1 && unneg0(B[3 * j + 2]) == b2) {
                head[i] = j; break;
            }
            h = (h + 1) & (uint64_t)mask;
        }
    }
    int64_t n_rep = 0;
    for (int64_t i = 0; i < n_v; i++)
        if (head[i] == i) { wid[i] = (int32_t)n_rep; rep[n_rep++] = (int32_t)i; }
    for (int64_t i = 0; i < n_v; i++) wid[i] = wid[head[i]];
    int64_t nk = 0;
    for (int64_t f = 0; f < n_f; f++) {
        int32_t a = head[F[3 * f]], b = head[F[3 * f + 1]], c = head[F[3 * f + 2]];
        int k = (a != b) && (b != c) && (a != c);
        keep[f] = (uint8_t)k;
        if (k) {
            wfaces[3 * nk] = wid[F[3 * f]]; wfaces[3 * nk + 1] = wid[F[3 * f + 1]]; wfaces[3 * nk + 2] = wid[F[3 * f + 2]];
            nk++;
        }
    }
    *n_keep_out = nk;
    return n_rep;
}

/* ---- seam normals (tileset/seam_normals.corner_normals) ------------------------------------------------- */
#define GROUP_CAP 64

static inline size_t align16(size_t x) { return (x + 15) & ~(size_t)15; }

TK_API int64_t tk_seam_scratch(int64_t n_v, int64_t n_f) {   /* bytes */
    int64_t cap = pow2_at_least(n_v), n_c = 3 * n_f;
    return (int64_t)(align16(8 * cap) + align16(4 * cap) + align16(4 * n_v) + 2 * align16(12 * n_f) +
                     2 * align16(4 * (n_v + 1)) + align16(4 * n_c) + align16(n_c) + 64);
}

TK_API void tk_seam_normals(const float *V, int64_t n_v, const int32_t *F, int64_t n_f, float cosv, float *out,
                            uint8_t *scratch) {
    int64_t n_c = 3 * n_f;
    if (!n_c || !n_v) return;
    double lo[3], hi[3];
    for (int d = 0; d < 3; d++) { lo[d] = V[d]; hi[d] = V[d]; }
    for (int64_t i = 1; i < n_v; i++)
        for (int d = 0; d < 3; d++) {
            double v = V[3 * i + d];
            if (v < lo[d]) lo[d] = v;
            if (v > hi[d]) hi[d] = v;
        }
    double ext = 0;
    for (int d = 0; d < 3; d++) if (hi[d] - lo[d] > ext) ext = hi[d] - lo[d];
    double q = ext > 0 ? ext * (1.0 / 524288.0) : 1.0;   /* extent * 2**-19 */
    int64_t cap = pow2_at_least(n_v), mask = cap - 1;
    uint8_t *p = (uint8_t *)(((uintptr_t)scratch + 15) & ~(uintptr_t)15);
    int64_t *tkey = (int64_t *)p; p += align16(8 * cap);
    int32_t *tid = (int32_t *)p; p += align16(4 * cap);
    int32_t *pidv = (int32_t *)p; p += align16(4 * n_v);
    float *fr = (float *)p; p += align16(12 * n_f);
    float *fn = (float *)p; p += align16(12 * n_f);
    int32_t *cnt = (int32_t *)p; p += align16(4 * (n_v + 1));
    int32_t *pos = (int32_t *)p; p += align16(4 * (n_v + 1));
    int32_t *order = (int32_t *)p; p += align16(4 * n_c);
    uint8_t *nr = p;
    fill_i32(tid, cap, -1);
    int32_t n_pos = 0;
    for (int64_t i = 0; i < n_v; i++) {
        int64_t K0 = (int64_t)rint_d(((double)V[3 * i] - lo[0]) / q), K1 = (int64_t)rint_d(((double)V[3 * i + 1] - lo[1]) / q),
                K2 = (int64_t)rint_d(((double)V[3 * i + 2] - lo[2]) / q);
        int64_t key = (K0 << 42) | (K1 << 21) | K2;
        uint64_t h = mix64((uint64_t)key) & (uint64_t)mask;
        for (;;) {
            if (tid[h] < 0) { tid[h] = n_pos; tkey[h] = key; pidv[i] = n_pos++; break; }
            if (tkey[h] == key) { pidv[i] = tid[h]; break; }
            h = (h + 1) & (uint64_t)mask;
        }
    }
    for (int64_t f = 0; f < n_f; f++) {
        const float *a = V + 3 * (int64_t)F[3 * f], *b = V + 3 * (int64_t)F[3 * f + 1], *c = V + 3 * (int64_t)F[3 * f + 2];
        double e1x = (double)b[0] - a[0], e1y = (double)b[1] - a[1], e1z = (double)b[2] - a[2];
        double e2x = (double)c[0] - a[0], e2y = (double)c[1] - a[1], e2z = (double)c[2] - a[2];
        double x = e1y * e2z - e1z * e2y, y = e1z * e2x - e1x * e2z, z = e1x * e2y - e1y * e2x;
        double ln = __builtin_sqrt(x * x + y * y + z * z), il = ln > 0 ? 1.0 / ln : 0.0;
        fr[3 * f] = (float)x; fr[3 * f + 1] = (float)y; fr[3 * f + 2] = (float)z;
        fn[3 * f] = (float)(x * il); fn[3 * f + 1] = (float)(y * il); fn[3 * f + 2] = (float)(z * il);
    }
    fill_i32(cnt, n_pos + 1, 0);
    for (int64_t c = 0; c < n_c; c++) cnt[pidv[F[c]] + 1]++;
    for (int32_t g = 0; g < n_pos; g++) cnt[g + 1] += cnt[g];
    for (int32_t g = 0; g <= n_pos; g++) pos[g] = cnt[g];
    for (int64_t c = 0; c < n_c; c++) order[pos[pidv[F[c]]]++] = (int32_t)c;   /* stable by corner index */
    for (int32_t g = 0; g < n_pos; g++) {
        int32_t s = cnt[g], k = cnt[g + 1] - s;
        if (k == 0) continue;
        const int32_t *idx = order + s;
        if (k <= GROUP_CAP) {
            for (int32_t i = 0; i < k; i++) {
                const float *ni = fn + 3 * (idx[i] / 3);
                float sx = 0, sy = 0, sz = 0;
                for (int32_t j = 0; j < k; j++) {
                    int32_t fj = idx[j] / 3;
                    const float *nj = fn + 3 * fj;
                    if (ni[0] * nj[0] + ni[1] * nj[1] + ni[2] * nj[2] > cosv) {
                        sx += fr[3 * fj]; sy += fr[3 * fj + 1]; sz += fr[3 * fj + 2];
                    }
                }
                float *o = out + 3 * (int64_t)idx[i];
                o[0] = sx; o[1] = sy; o[2] = sz;
            }
        } else {      /* fans, degenerate tiles: the faces near the position's dominant direction share their sum */
            double gx = 0, gy = 0, gz = 0;
            for (int32_t i = 0; i < k; i++) { int32_t f = idx[i] / 3; gx += fr[3 * f]; gy += fr[3 * f + 1]; gz += fr[3 * f + 2]; }
            double gl = __builtin_sqrt(gx * gx + gy * gy + gz * gz);
            if (gl < 1e-300) gl = 1e-300;
            gx /= gl; gy /= gl; gz /= gl;
            double sx = 0, sy = 0, sz = 0;
            for (int32_t i = 0; i < k; i++) {
                int32_t f = idx[i] / 3;
                nr[i] = (fn[3 * f] * gx + fn[3 * f + 1] * gy + fn[3 * f + 2] * gz) > cosv;
                if (nr[i]) { sx += fr[3 * f]; sy += fr[3 * f + 1]; sz += fr[3 * f + 2]; }
            }
            for (int32_t i = 0; i < k; i++) {
                int32_t f = idx[i] / 3;
                float *o = out + 3 * (int64_t)idx[i];
                if (nr[i]) { o[0] = (float)sx; o[1] = (float)sy; o[2] = (float)sz; }
                else { o[0] = fr[3 * f]; o[1] = fr[3 * f + 1]; o[2] = fr[3 * f + 2]; }
            }
        }
        /* zero-length corners: the position's area-weighted sum, else +Z; then unit length, quantised */
        int have = 0;
        double ax = 0, ay = 0, az = 0;
        for (int32_t i = 0; i < k; i++) {
            float *o = out + 3 * (int64_t)idx[i];
            float l = o[0] * o[0] + o[1] * o[1] + o[2] * o[2];
            if (l <= 1e-30f) {
                if (!have) {
                    for (int32_t j = 0; j < k; j++) { int32_t f = idx[j] / 3; ax += fr[3 * f]; ay += fr[3 * f + 1]; az += fr[3 * f + 2]; }
                    have = 1;
                }
                o[0] = (float)ax; o[1] = (float)ay; o[2] = (float)az;
                l = o[0] * o[0] + o[1] * o[1] + o[2] * o[2];
                if (l <= 1e-30f) { o[0] = 0; o[1] = 0; o[2] = 1; l = 1; }
            }
            float ln = __builtin_sqrtf(l);
            for (int d = 0; d < 3; d++) o[d] = rint_f((o[d] / ln) * 32767.0f) / 32767.0f;
        }
    }
}

/* ---- edges (tileset/mesh_arrays.edges_of) ----------------------------------------------------------------
 * Unique (lo, hi) vertex pairs of the corner -> next-corner edges, sorted by (lo, hi) (= numpy.unique of
 * lo * n + hi), and each corner's edge rank. Returns the edge count. */
TK_API int64_t tk_edges_scratch(int64_t n_v, int64_t n_f) { return 2 * (n_v + 1) + 3 * (3 * n_f); }  /* int32 */

TK_API int64_t tk_edges(const int32_t *cv, int64_t n_f, int64_t n_v, int32_t *ev, int32_t *ce, int32_t *scratch) {
    int64_t n_c = 3 * n_f;
    int32_t *cnt = scratch, *fill = cnt + (n_v + 1), *lo = fill + (n_v + 1), *hi = lo + n_c, *bucket = hi + n_c;
    fill_i32(cnt, n_v + 1, 0);
    for (int64_t f = 0; f < n_f; f++)
        for (int k = 0; k < 3; k++) {
            int32_t a = cv[3 * f + k], b = cv[3 * f + (k + 1) % 3];
            int64_t c = 3 * f + k;
            lo[c] = a < b ? a : b; hi[c] = a < b ? b : a;
            cnt[lo[c] + 1]++;
        }
    for (int64_t v = 0; v < n_v; v++) cnt[v + 1] += cnt[v];
    for (int64_t v = 0; v <= n_v; v++) fill[v] = cnt[v];
    for (int64_t c = 0; c < n_c; c++) bucket[fill[lo[c]]++] = (int32_t)c;
    int64_t ne = 0;
    for (int64_t v = 0; v < n_v; v++) {
        int32_t s = cnt[v], e = cnt[v + 1], len = e - s;
        /* sort this vertex's corners by hi: shell sort (a fan centre can have thousands) */
        for (int32_t gap = len / 2; gap > 0; gap /= 2)
            for (int32_t i = s + gap; i < e; i++) {
                int32_t x = bucket[i], j = i;
                while (j - gap >= s && hi[bucket[j - gap]] > hi[x]) { bucket[j] = bucket[j - gap]; j -= gap; }
                bucket[j] = x;
            }
        int32_t prev = -1;
        for (int32_t i = s; i < e; i++) {
            int32_t c = bucket[i];
            if (hi[c] != prev) { ev[2 * ne] = (int32_t)v; ev[2 * ne + 1] = hi[c]; ne++; prev = hi[c]; }
            ce[c] = (int32_t)(ne - 1);
        }
    }
    return ne;
}

/* ---- pixels (tileset/native_mesh.pixels_rgba) --------------------------------------------------------------
 * (h, w, c) uint8, top row first -> float32 RGBA, bottom row first, value / 255 (float32 multiply by
 * float32(1/255), as numpy does). */
TK_API void tk_pixels(const uint8_t *px, int64_t w, int64_t h, int64_t c, float *out) {
    const float s = 1.0f / 255.0f;
    for (int64_t y = 0; y < h; y++) {
        const uint8_t *row = px + (h - 1 - y) * w * c;
        float *o = out + y * w * 4;
        for (int64_t x = 0; x < w; x++) {
            const uint8_t *q = row + x * c;
            float r, g, b, a;
            if (c >= 3) { r = q[0]; g = q[1]; b = q[2]; } else { r = g = b = q[0]; }
            a = c == 4 ? q[3] : (c == 2 ? q[1] : 255.0f);
            o[4 * x] = r * s; o[4 * x + 1] = g * s; o[4 * x + 2] = b * s; o[4 * x + 3] = a * s;
        }
    }
}

/* unused helper so the linker never needs memset/memcpy: keep the fill loops from being turned into calls */
TK_API void tk_fill_f32(float *p, int64_t n, float v) { fill_f32(p, n, v); }
