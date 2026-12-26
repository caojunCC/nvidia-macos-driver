#pragma once
#include <pthread.h>
#include <stdlib.h>
#include <string.h>

static inline uint32_t nvmtl_vk_view_layers_of(const nvk_image *img)
{
    return img->mtl_type == 7 ? 1u : (img->layers ? img->layers : 1u);
}

static inline int nvmtl_layout_valid_range(const nvk_image *img, uint32_t mip, uint32_t levels,
                                            uint32_t layer, uint32_t count)
{
    const uint32_t layers = nvmtl_vk_view_layers_of(img), mips = img->mips ? img->mips : 1;
    return levels && mip < mips && levels <= mips - mip &&
           count && layer < layers && count <= layers - layer && layers <= UINT32_MAX / mips;
}

// Nested locks are taken in submit -> layout -> grace order.
// Commands store backing IDs, never pointers into movable texture/park records.
static pthread_mutex_t g_img_layout_lock = PTHREAD_MUTEX_INITIALIZER;
static uint64_t g_layout_serial;
static nvk_image *g_layout_owners[4096];

static inline nvk_image **nvmtl_layout_slot(uint64_t id)
{
    nvk_image **slot = &g_layout_owners[id % 4096];
    while (*slot && (*slot)->layout_id != id) slot = &(*slot)->layout_next;
    return slot;
}

static inline uint64_t nvmtl_layout_register_locked(nvk_image *img)
{
    if (!img->layout_id) {
        img->layout_id = ++g_layout_serial;
        nvk_image **head = &g_layout_owners[img->layout_id % 4096];
        img->layout_next = *head;
        *head = img;
    }
    return img->layout_id;
}

static void nvmtl_layout_detach_locked(nvk_image *img)
{
    if (!img->layout_id) return;
    nvk_image **slot = nvmtl_layout_slot(img->layout_id);
    if (*slot == img) *slot = img->layout_next;
    img->layout_id = 0;
    img->layout_next = NULL;
}

// One byte per quantized location, in Vulkan raster coordinates.
static uint64_t nvmtl_pack_locations(const nvmtl_sample_pattern *p)
{
    uint64_t packed = 0;
    for (uint32_t i = 0; i < p->count; ++i) {
        uint32_t x = (uint32_t)(p->position[i].x * 16) & 15;
        uint32_t y = (uint32_t)(p->position[i].y * 16) & 15;
        packed |= (uint64_t)(x | (y << 4)) << (8 * i);
    }
    return packed;
}

static void nvmtl_unpack_locations(uint64_t packed, uint32_t count, nvmtl_sample_pattern *p)
{
    p->count = count;
    for (uint32_t i = 0; i < count; ++i, packed >>= 8) {
        p->position[i].x = (packed & 15) / 16.0f;
        p->position[i].y = ((packed >> 4) & 15) / 16.0f;
    }
}

static uint64_t nvmtl_locations_locked(const nvk_image *img, uint32_t sub)
{
    if (!(img->vkflags & VK_IMAGE_CREATE_SAMPLE_LOCATIONS_COMPATIBLE_DEPTH_BIT_EXT)) return 0;
    if (img->layer_locations) return img->layer_locations[sub];
    if (img->layout != VK_IMAGE_LAYOUT_UNDEFINED || img->layout_mixed) return img->sample_locations;
    nvmtl_sample_pattern standard;
    nvmtl_sample_default(img->samples, &standard);
    return nvmtl_pack_locations(&standard);
}

static inline void nvmtl_layout_uniform_locked(nvk_image *img, uint32_t layout)
{
    img->layout = layout;
    img->layout_mixed = 0;
}

static void nvmtl_layout_release_locked(nvk_image *img)
{
    nvmtl_layout_detach_locked(img);
    free(img->layer_locations);
    img->layer_locations = NULL;
    img->sample_locations = img->last_submit = img->layout_pending = 0;
    img->grace_seq = NULL;
    free(img->sub_layouts_heap);
    img->sub_layouts_heap = NULL;
    img->sub_layouts_cap = 0;
    nvmtl_layout_uniform_locked(img, 0);
}

static void nvmtl_img_release_layouts(nvk_image *img)
{
    pthread_mutex_lock(&g_img_layout_lock);
    nvmtl_layout_release_locked(img);
    pthread_mutex_unlock(&g_img_layout_lock);
}

static inline uint32_t nvmtl_layout_get_locked(const nvk_image *img, uint32_t sub)
{
    if (!img->layout_mixed) return img->layout;
    return (img->sub_layouts_heap ? img->sub_layouts_heap : img->sub_layouts_inline)[sub];
}

static inline uint32_t nvmtl_img_get_layout(const nvk_image *img, uint32_t mip, uint32_t layer)
{
    if (img->mtl_type == 7) layer = 0;
    if (!nvmtl_layout_valid_range(img, mip, 1, layer, 1)) return VK_IMAGE_LAYOUT_UNDEFINED;
    pthread_mutex_lock(&g_img_layout_lock);
    uint32_t value = nvmtl_layout_get_locked(img, mip * nvmtl_vk_view_layers_of(img) + layer);
    pthread_mutex_unlock(&g_img_layout_lock);
    return value;
}

static inline nvk_layout_delta *nvmtl_layout_data(nvk_layout_log *log)
{
    return log->heap ? log->heap : log->local;
}

static void nvmtl_layout_discard(nvk_layout_log *log)
{
    if (log->count) {
        pthread_mutex_lock(&g_img_layout_lock);
        nvk_layout_delta *data = nvmtl_layout_data(log);
        for (uint32_t i = 0; i < log->count;) {
            uint32_t end = i + 1;
            while (end < log->count && data[end].id == data[i].id) ++end;
            nvk_image *img = *nvmtl_layout_slot(data[i].id);
            if (img) img->layout_pending -= end - i;
            i = end;
        }
        pthread_mutex_unlock(&g_img_layout_lock);
    }
    free(log->heap);
    log->heap = NULL;
    log->count = log->capacity = 0;
    log->failed = 0;
}

// Sorted by backing then row-major subresource. Consecutive entries of an
// image can be reconciled and committed together without a second allocation.
static nvk_layout_delta *nvmtl_layout_find(nvk_layout_log *log, uint64_t id, uint32_t sub, int insert)
{
    nvk_layout_delta *data = nvmtl_layout_data(log);
    uint32_t lo = 0, hi = log->count;
    while (lo < hi) {
        uint32_t mid = lo + (hi - lo) / 2;
        if (data[mid].id < id || (data[mid].id == id && data[mid].sub < sub)) lo = mid + 1;
        else hi = mid;
    }
    if (lo < log->count && data[lo].id == id && data[lo].sub == sub) return data + lo;
    if (!insert) return NULL;
    uint32_t cap = log->heap ? log->capacity : 32;
    if (log->count == cap) {
        if (cap > UINT32_MAX / 2) return NULL;
        nvk_layout_delta *grown = realloc(log->heap, 2 * sizeof *grown * cap);
        if (!grown) return NULL;
        if (!log->heap) memcpy(grown, log->local, sizeof log->local);
        data = log->heap = grown;
        log->capacity = cap * 2;
    }
    memmove(data + lo + 1, data + lo, (log->count - lo) * sizeof *data);
    data[lo] = (nvk_layout_delta){ .id = id, .sub = sub };
    ++log->count;
    return data + lo;
}

// UNDEFINED and PREINITIALIZED cannot be destinations. For a first use of
// either, request the actual destination in the prologue, preserving writes
// from any command buffer that gets submitted before this one.
static int nvmtl_layout_record(nvk_layout_log *log, nvk_image *img, uint32_t mip, uint32_t levels,
                               uint32_t layer, uint32_t count, uint32_t to, int initialize,
                               uint32_t *start, nvk_image *snapshot)
{
    pthread_mutex_lock(&g_img_layout_lock);
    if (img->mtl_type == 7) { layer = 0; count = 1; }
    if (!img->img || img->migrating || !nvmtl_layout_valid_range(img, mip, levels, layer, count)) {
        pthread_mutex_unlock(&g_img_layout_lock);
        return -1;
    }
    snapshot->img = img->img;
    snapshot->fmt = img->fmt;
    snapshot->layers = img->layers;
    snapshot->mtl_type = img->mtl_type;
    snapshot->samples = img->samples;
    snapshot->vkflags = img->vkflags;
    const uint32_t layers = nvmtl_vk_view_layers_of(img);
    const uint64_t id = nvmtl_layout_register_locked(img);
    for (uint32_t m = mip; m < mip + levels; ++m) {
        for (uint32_t l = layer; l < layer + count; ++l) {
            uint32_t sub = m * layers + l;
            nvk_layout_delta *d = nvmtl_layout_find(log, id, sub, 1);
            if (!d) {
                log->failed = 1;
                pthread_mutex_unlock(&g_img_layout_lock);
                return -1;
            }
            if (!d->first) {
                ++img->layout_pending;
                d->initialize = initialize;
                d->locations = nvmtl_locations_locked(img, sub);
                // Only the queue knows the producing depth pattern on first use.
                d->deferred = !!(img->vkflags & VK_IMAGE_CREATE_SAMPLE_LOCATIONS_COMPATIBLE_DEPTH_BIT_EXT);
                uint32_t old = nvmtl_layout_get_locked(img, sub);
                d->first = d->final = d->deferred || old == VK_IMAGE_LAYOUT_UNDEFINED || old == VK_IMAGE_LAYOUT_PREINITIALIZED ? to : old;
            }
        }
    }
    *start = nvmtl_layout_find(log, id, mip * layers + layer, 0) - nvmtl_layout_data(log);
    pthread_mutex_unlock(&g_img_layout_lock);
    return 0;
}

static int nvmtl_layout_range_is(nvk_layout_log *log, const nvk_image *img, uint32_t mip, uint32_t levels,
                                 uint32_t layer, uint32_t count, uint32_t expected, int local_only)
{
    int match = 1;
    if (img->mtl_type == 7) { layer = 0; count = 1; }
    if (!count) count = 1;
    if (!nvmtl_layout_valid_range(img, mip, levels, layer, count)) return 0;
    pthread_mutex_lock(&g_img_layout_lock);
    for (uint32_t m = mip; match && m < mip + levels; ++m) {
        for (uint32_t l = layer; l < layer + count; ++l) {
            uint32_t sub = m * nvmtl_vk_view_layers_of(img) + l;
            nvk_layout_delta *d = nvmtl_layout_find(log, img->layout_id, sub, 0);
            if (d ? d->final != expected : local_only || nvmtl_layout_get_locked(img, sub) != expected) {
                match = 0;
                break;
            }
        }
    }
    pthread_mutex_unlock(&g_img_layout_lock);
    return match;
}

static inline uint32_t nvmtl_layout_total(const nvk_image *img)
{
    return (img->mips ? img->mips : 1) * nvmtl_vk_view_layers_of(img);
}

static int nvmtl_layout_ensure_table_locked(nvk_image *img, uint32_t total)
{
    if (total <= 16 || img->sub_layouts_heap) return 0;
    img->sub_layouts_heap = malloc(total * sizeof(uint32_t));
    if (!img->sub_layouts_heap) return -1;
    img->sub_layouts_cap = total;
    return 0;
}

static uint32_t *nvmtl_layout_expand_locked(nvk_image *img, uint32_t total)
{
    uint32_t *table = img->sub_layouts_heap ? img->sub_layouts_heap : img->sub_layouts_inline;
    if (!img->layout_mixed)
        for (uint32_t j = 0; j < total; ++j) table[j] = img->layout;
    return table;
}

static void nvmtl_layout_collapse_locked(nvk_image *img, const uint32_t *table, uint32_t total)
{
    nvmtl_layout_uniform_locked(img, table[0]);
    for (uint32_t j = 1; j < total; ++j)
        if (table[j] != table[0]) { img->layout_mixed = 1; break; }
}

// For initialized or recycled backing only. Recording always uses the command log.
static inline int nvmtl_img_set_layout_range(nvk_image *img, uint32_t mip, uint32_t levels,
                                              uint32_t layer, uint32_t count, uint32_t layout)
{
    if (img->mtl_type == 7) { layer = 0; count = 1; }
    if (!nvmtl_layout_valid_range(img, mip, levels, layer, count)) return -1;
    uint32_t total = nvmtl_layout_total(img), layers = nvmtl_vk_view_layers_of(img);
    int result = 0;
    pthread_mutex_lock(&g_img_layout_lock);
    if (levels * count == total) {
        nvmtl_layout_uniform_locked(img, layout);
    } else if (img->layout_mixed || img->layout != layout) {
        result = nvmtl_layout_ensure_table_locked(img, total);
        if (!result) {
            uint32_t *table = nvmtl_layout_expand_locked(img, total);
            for (uint32_t m = mip; m < mip + levels; ++m)
                for (uint32_t l = layer; l < layer + count; ++l) table[m * layers + l] = layout;
            nvmtl_layout_collapse_locked(img, table, total);
        }
    }
    pthread_mutex_unlock(&g_img_layout_lock);
    return result;
}

void nvmtl_img_reset_layout(nvk_image *img, uint32_t layout)
{
    nvmtl_img_set_layout_range(img, 0, img->mips ? img->mips : 1, 0, nvmtl_vk_view_layers_of(img), layout);
}

// Reserve before vkQueueSubmit. Publication after success cannot fail.
static int nvmtl_layout_reserve_locked(nvk_layout_log *log)
{
    if (log->failed) return -1;
    nvk_layout_delta *data = nvmtl_layout_data(log);
    for (uint32_t i = 0; i < log->count;) {
        nvk_image *img = *nvmtl_layout_slot(data[i].id);
        if (!img) return -1;
        uint32_t total = nvmtl_layout_total(img), end = i;
        int uniform = 1;
        while (end < log->count && data[end].id == data[i].id) {
            if (data[end].final != data[i].final) uniform = 0;
            ++end;
        }
        if (total > 1 && !img->layer_locations &&
            (img->vkflags & VK_IMAGE_CREATE_SAMPLE_LOCATIONS_COMPATIBLE_DEPTH_BIT_EXT)) {
            uint64_t locations = nvmtl_locations_locked(img, 0);
            img->layer_locations = malloc(total * sizeof *img->layer_locations);
            if (!img->layer_locations) return -1;
            for (uint32_t j = 0; j < total; ++j) img->layer_locations[j] = locations;
        }
        if ((!uniform || (end - i != total && data[i].final != img->layout)) &&
            nvmtl_layout_ensure_table_locked(img, total)) return -1;
        i = end;
    }
    return 0;
}

static void nvmtl_layout_commit_locked(nvk_layout_log *log, uint64_t seq)
{
    nvk_layout_delta *data = nvmtl_layout_data(log);
    for (uint32_t i = 0; i < log->count;) {
        nvk_image *img = *nvmtl_layout_slot(data[i].id);
        uint32_t total = nvmtl_layout_total(img), end = i;
        int uniform = 1;
        while (end < log->count && data[end].id == data[i].id) {
            if (data[end].final != data[i].final) uniform = 0;
            ++end;
        }
        img->last_submit = seq;
        if (img->grace_seq && *img->grace_seq < seq) *img->grace_seq = seq;
        if (img->vkflags & VK_IMAGE_CREATE_SAMPLE_LOCATIONS_COMPATIBLE_DEPTH_BIT_EXT) {
            for (uint32_t j = i; j < end; ++j) {
                uint32_t sub = data[j].sub;
                uint64_t locations = data[j].wrote_locations ? data[j].locations : nvmtl_locations_locked(img, sub);
                if (img->layer_locations) img->layer_locations[sub] = locations;
                else img->sample_locations = locations;
            }
        }
        if (uniform && (end - i == total || (!img->layout_mixed && data[i].final == img->layout))) {
            nvmtl_layout_uniform_locked(img, data[i].final);
        } else {
            uint32_t *table = nvmtl_layout_expand_locked(img, total);
            for (uint32_t j = i; j < end; ++j) table[data[j].sub] = data[j].final;
            nvmtl_layout_collapse_locked(img, table, total);
        }
        i = end;
    }
}
